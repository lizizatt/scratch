"""Address (California) -> STL from USGS 3DEP and NOAA coastal lidar (public AWS EPT).

pip install requests numpy scipy "laspy[lazrs]" pyproj shapely
python address_to_stl.py "Oakland City Hall, Oakland CA" -r 200 -o city_hall.stl
"""
import argparse
import io
import logging
import re
import struct
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import laspy
import numpy as np
import requests
import shapely
from pyproj import CRS, Transformer
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely.geometry import Point, Polygon, box, shape
from shapely.ops import transform as shapely_transform

UA = {"User-Agent": "address-to-stl/2.0"}
BOUNDARIES = "https://usgs.entwine.io/boundaries/resources.geojson"
NOAA_BAY_DELTA = {
    "name": "NOAA_CA_2025_SFBayDelta",
    "label": "NOAA 2025 SF Bay & Delta",
    "year": 2025,
    "count": 103_504_750_038,
    "url": "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/entwine/geoid18/14673",
    "bounds_wgs84": (-122.67, 37.36, -121.16, 38.80),
}
VEG = {3, 4, 5}
NOISE = {7, 18}


def get(url, **kw):
    r = requests.get(url, headers=UA, timeout=60, **kw)
    r.raise_for_status()
    return r


def geocode(address):
    r = get("https://nominatim.openstreetmap.org/search",
            params={"q": address, "format": "json", "limit": 1}).json()
    if not r:
        raise SystemExit(f"Address not found: {address}")
    return float(r[0]["lat"]), float(r[0]["lon"])


@lru_cache(maxsize=1)
def project_boundaries():
    return get(BOUNDARIES).json()["features"]


def square_crs(lat, lon):
    """Local meter grid: X is east and Y is true north at the square's center."""
    return CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m")


def footprint_polygon(lat, lon, radius, footprint=None):
    """Validate four [longitude, latitude] corners and project them to local meters."""
    if footprint is None:
        return box(-radius, -radius, radius, radius)
    if not isinstance(footprint, (list, tuple)) or len(footprint) != 4:
        raise ValueError("Choose exactly four footprint corners.")
    for point in footprint:
        if not isinstance(point, (list, tuple)) or len(point) != 2 or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value) for value in point
        ) or not (-125 <= point[0] <= -66 and 24 <= point[1] <= 50):
            raise ValueError("Footprint corners must be longitude/latitude pairs within the contiguous US.")
    lon_values, lat_values = np.asarray(footprint).T
    x, y = Transformer.from_crs(4326, square_crs(lat, lon), always_xy=True).transform(lon_values, lat_values)
    polygon = Polygon(np.column_stack([x, y]))
    if not polygon.is_valid or polygon.area < 1:
        raise ValueError("Move the corners to form a non-crossing shape with some area.")
    return polygon


def survey_year(name):
    """Extract 4-digit survey year from USGS 3DEP naming conventions.

    Handles trailing 4-digit years (e.g. CA_AlamedaCo_2_2021, _LAS_2017),
    USGS work-unit year codes (e.g. _B23, _A23, _B22, _D24, _C17_1),
    and embedded 4-digit years as a fallback.
    """
    m = re.search(r"(?:^|[^0-9])(19\d\d|20\d\d)$", name)
    if m:
        return int(m.group(1))
    m = re.search(r"_[A-Z](\d\d)(?:_\d+)?$", name)
    if m:
        yy = int(m.group(1))
        return (1900 if yy >= 90 else 2000) + yy
    years = [int(y) for y in re.findall(r"(?:^|[^0-9])(19\d\d|20\d\d)(?=$|[^0-9])", name)]
    return max(years) if years else 0


@lru_cache(maxsize=1)
def noaa_index():
    """Load NOAA 2025 SF Bay & Delta EPT CRS, bounds, and coarse 2D octree cells."""
    ept = Ept(NOAA_BAY_DELTA["url"])
    ept.load_hier("0-0-0-0")
    max_d = max(int(k.split("-")[0]) for k in ept.hier)
    cells = set()
    for k, v in ept.hier.items():
        d, x, y, z = map(int, k.split("-"))
        if d == max_d:
            cells.add((d, x, y))
        elif v > 0 and not any(
            f"{d + 1}-{2 * x + dx}-{2 * y + dy}-{2 * z + dz}" in ept.hier
            for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)
        ):
            cells.add((d, x, y))
    return ept.crs, ept.bounds, tuple(cells)


def noaa_coverage(area):
    """Fraction of WGS84 `area` covered by the NOAA 2025 SF Bay & Delta EPT."""
    if not box(*NOAA_BAY_DELTA["bounds_wgs84"]).intersects(area):
        return 0.0
    try:
        crs, bounds, cells = noaa_index()
    except requests.RequestException:
        logging.warning("NOAA lidar index unavailable; falling back to USGS 3DEP")
        return 0.0
    to_noaa = Transformer.from_crs(4326, crs, always_xy=True).transform
    area_proj = shapely_transform(to_noaa, area)
    ax0, ay0, ax1, ay1 = area_proj.bounds
    width = bounds[3] - bounds[0]
    hit_boxes = []
    for d, x, y in cells:
        size = width / (2 ** d)
        nx0, ny0 = bounds[0] + x * size, bounds[1] + y * size
        if nx0 <= ax1 and nx0 + size >= ax0 and ny0 <= ay1 and ny0 + size >= ay0:
            hit_boxes.append(box(nx0, ny0, nx0 + size, ny0 + size))
    if not hit_boxes:
        return 0.0
    covered = shapely.union_all(hit_boxes)
    if not covered.intersects(area_proj):
        return 0.0
    if covered.covers(area_proj) or area_proj.area == 0:
        return 1.0
    return covered.intersection(area_proj).area / area_proj.area


def project_source_info(url):
    """Return (provider, display_label) for a lidar EPT base URL."""
    if url is None:
        return None, None
    if url == NOAA_BAY_DELTA["url"]:
        return "NOAA", NOAA_BAY_DELTA["label"]
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return "USGS", f"USGS 3DEP · {name}" if name else "USGS 3DEP"


def project_candidates(lat, lon, radius=0, footprint=None):
    """Prefer recent, dense surveys intersecting any part of the footprint."""
    if footprint is not None:
        area = Polygon(footprint)
    elif radius:
        bounds = Transformer.from_crs(square_crs(lat, lon), 4326, always_xy=True).transform_bounds(-radius, -radius, radius, radius)
        area = box(*bounds)
    else:
        area = Point(lon, lat)
    hits = []
    usgs_error = None
    try:
        features = project_boundaries()
    except requests.RequestException as error:
        features = []
        usgs_error = error
    for f in features:
        name = f["properties"]["name"]
        survey_footprint = shape(f["geometry"])
        if survey_footprint.intersects(area):
            coverage = 1.0 if survey_footprint.covers(area) else survey_footprint.intersection(area).area / area.area
            hits.append((coverage, survey_year(name), f["properties"]["count"], name, f["properties"]["url"]))
    noaa_cov = noaa_coverage(area)
    if noaa_cov > 0:
        hits.append((
            noaa_cov,
            NOAA_BAY_DELTA["year"],
            NOAA_BAY_DELTA["count"],
            NOAA_BAY_DELTA["name"],
            f"{NOAA_BAY_DELTA['url']}/ept.json",
        ))
    if not hits and usgs_error is not None:
        raise usgs_error
    hits.sort(key=lambda h: (h[0], h[2] > 1_000_000, h[1], h[2], h[3]), reverse=True)
    return list(dict.fromkeys(h[4].rsplit("/", 1)[0] for h in hits))


def pick_project(lat, lon):
    projects = project_candidates(lat, lon)
    if not projects:
        raise SystemExit("No lidar coverage at this location")
    return projects[0]


class Ept:
    def __init__(self, base):
        self.base = base
        self.info = get(f"{base}/ept.json").json()
        self.span = self.info["span"]
        self.bounds = self.info["bounds"]
        srs = self.info["srs"]
        self.crs = CRS.from_wkt(srs["wkt"]) if srs.get("wkt") else CRS.from_epsg(int(srs["horizontal"]))
        self.unit = self.crs.axis_info[0].unit_conversion_factor  # native unit -> meters
        self.hier = {}

    def load_hier(self, key):
        self.hier.update(get(f"{self.base}/ept-hierarchy/{key}.json").json())

    def nodes(self, bbox, spacing_target, max_nodes=None):
        """Octree keys intersecting bbox (native units), descending to the needed density."""
        b = self.bounds
        width = b[3] - b[0]
        self.load_hier("0-0-0-0")
        out, stack = [], [(0, 0, 0, 0)]
        while stack:
            d, x, y, z = stack.pop()
            key = f"{d}-{x}-{y}-{z}"
            n = self.hier.get(key)
            if n is None:
                continue
            size = width / 2 ** d
            nx0, ny0 = b[0] + x * size, b[1] + y * size
            if nx0 > bbox[2] or nx0 + size < bbox[0] or ny0 > bbox[3] or ny0 + size < bbox[1]:
                continue
            if n == -1:
                self.load_hier(key)
                n = self.hier.get(key, 0)
            if n > 0:
                out.append(key)
                if max_nodes and len(out) > max_nodes:
                    raise ValueError("This area needs too much lidar data. Try a smaller area or coarser detail.")
            if size / self.span * self.unit > spacing_target:
                for dx in (0, 1):
                    for dy in (0, 1):
                        for dz in (0, 1):
                            stack.append((d + 1, 2 * x + dx, 2 * y + dy, 2 * z + dz))
        return out

    def points(self, key, bbox, keep_veg):
        raw = get(f"{self.base}/ept-data/{key}.laz").content
        las = laspy.read(io.BytesIO(raw))
        x, y, z = np.asarray(las.x), np.asarray(las.y), np.asarray(las.z)
        cls = np.asarray(las.classification)
        m = (x >= bbox[0]) & (x <= bbox[2]) & (y >= bbox[1]) & (y <= bbox[3])
        m &= ~np.isin(cls, list(NOISE | (set() if keep_veg else VEG)))
        m &= ~np.asarray(las.withheld).astype(bool)
        return x[m], y[m], z[m]


def supported_returns(x, y, z, res):
    """Conservatively reject isolated 3D noise without flattening supported roofs.

    Compare eight-neighbor 3D distances with local horizontal spacing, so dense
    data elsewhere cannot cause a genuinely sparse terrain patch to be removed.
    Small/sparse selections are retained. Query in batches to bound temporary
    memory even for Fine jobs with millions of returns.
    """
    if len(x) < 9:
        return np.ones(len(x), dtype=bool)
    cloud = np.column_stack([x, y, z])
    tree = cKDTree(cloud)
    horizontal = cKDTree(cloud[:, :2])
    distances = np.empty(len(cloud))
    spacing = np.empty(len(cloud))
    for start in range(0, len(cloud), 50_000):
        stop = start + 50_000
        near, _ = tree.query(cloud[start:stop], k=9, workers=2)
        distances[start:stop] = near[:, 1:].mean(axis=1)
        near_xy, _ = horizontal.query(cloud[start:stop, :2], k=9, workers=2)
        spacing[start:stop] = near_xy[:, 1:].mean(axis=1)
    threshold = np.maximum(max(3 * res, 30), 6 * spacing)
    return distances <= threshold


def build_dsm(x, y, z, x0, y0, nx, ny, res, *, with_coverage=False, coverage_mask=None):
    # Heights are mesh vertices, not lower-left cell corners: boundary vertices
    # collect nearby returns rather than needing a return exactly on the edge.
    dx, dy = np.broadcast_to(res, (2,))
    ix = np.clip(np.floor((x - x0) / dx + 0.5).astype(int), 0, nx - 1)
    iy = np.clip(np.floor((y - y0) / dy + 0.5).astype(int), 0, ny - 1)
    grid = np.full((ny, nx), -np.inf)
    np.maximum.at(grid, (iy, ix), z)
    empty = ~np.isfinite(grid)
    measured = empty if coverage_mask is None else empty[coverage_mask]
    filled_fraction = float(measured.mean()) if measured.size else 1.0
    if empty.all():
        grid.fill(0)  # Honest empty result: a flat printable base, not invented terrain.
    elif empty.any():  # fill holes (water, shadows, removed trees) from nearest cell
        idx = ndimage.distance_transform_edt(empty, return_distances=False, return_indices=True)
        grid = grid[tuple(idx)]
    return (grid, filled_fraction) if with_coverage else grid


def write_stl(path, tris):
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    rec = np.zeros(len(tris), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = normals, tris
    with open(path, "wb") as f:
        f.write(b"address_to_stl".ljust(80, b"\0"))
        f.write(struct.pack("<I", len(tris)))
        f.write(rec.tobytes())


def heightfield_solid(h, cell, base):
    """Watertight solid: top surface from heights h (ny, nx), side walls, flat bottom at z=0."""
    ny, nx = h.shape
    X, Y = np.meshgrid(np.arange(nx) * cell, np.arange(ny) * cell)
    V = np.stack([X, Y, h + base], -1)
    a, b, c, d = V[:-1, :-1], V[:-1, 1:], V[1:, 1:], V[1:, :-1]
    tris = [np.stack([a, b, c], 2).reshape(-1, 3, 3), np.stack([a, c, d], 2).reshape(-1, 3, 3)]
    ctr = np.array([(nx - 1) * cell / 2, (ny - 1) * cell / 2, 0.0])

    def wall(edge):  # edge ordered counter-clockwise seen from above
        lo = edge.copy()
        lo[:, 2] = 0
        t1 = np.stack([edge[:-1], lo[:-1], lo[1:]], 1)
        t2 = np.stack([edge[:-1], lo[1:], edge[1:]], 1)
        fan = np.stack([np.broadcast_to(ctr, lo[:-1].shape), lo[1:], lo[:-1]], 1)
        return [t1, t2, fan]

    for edge in (V[0, :], V[:, -1], V[-1, ::-1], V[::-1, 0]):
        tris += wall(edge)
    return np.concatenate(tris)


def clipped_heightfield_solid(h, polygon, xs, ys, scale, base=2):
    """Clip grid triangles to the exact footprint, then close its sides and bottom."""
    X, Y = np.meshgrid(xs, ys)
    grid = np.stack([X, Y], -1)
    a, b, c, d = grid[:-1, :-1], grid[:-1, 1:], grid[1:, 1:], grid[1:, :-1]
    cells = np.concatenate([np.stack([a, b, c], 2).reshape(-1, 3, 2), np.stack([a, c, d], 2).reshape(-1, 3, 2)])
    triangles = shapely.polygons(cells)
    inside = shapely.covers(polygon, triangles)
    boundary = ~inside & shapely.intersects(polygon, triangles)
    clipped = shapely.get_parts(shapely.intersection(triangles[boundary], polygon))
    parts = shapely.get_parts(shapely.constrained_delaunay_triangles(clipped))
    edge_triangles = shapely.get_coordinates(parts).reshape(-1, 4, 2)[:, :3]
    xy = np.concatenate([cells[inside], edge_triangles])
    # Weld in the STL's actual float32 XY precision before sampling heights or
    # finding walls. Otherwise near-identical intersections can collapse only
    # on export, leaving vertical/zero-area top faces and unmatched boundaries.
    printed = ((xy.reshape(-1, 2) - [xs[0], ys[0]]) * scale).astype(np.float32)
    xy, indices = np.unique(printed, axis=0, return_inverse=True)
    xy = xy.astype(float)
    indices = indices.reshape(-1, 3)
    edge1, edge2 = xy[indices[:, 1]] - xy[indices[:, 0]], xy[indices[:, 2]] - xy[indices[:, 0]]
    area = edge1[:, 0] * edge2[:, 1] - edge1[:, 1] * edge2[:, 0]
    indices = indices[area != 0]
    sample = ndimage.map_coordinates(h, [xy[:, 1] / scale / (ys[1] - ys[0]), xy[:, 0] / scale / (xs[1] - xs[0])], order=1, mode='nearest')
    vertices = np.column_stack([xy, sample + base]).astype(np.float32).astype(float)
    top = vertices[indices]
    clockwise = np.cross(top[:, 1] - top[:, 0], top[:, 2] - top[:, 0])[:, 2] < 0
    indices[clockwise] = indices[clockwise, ::-1]
    top = vertices[indices]
    edges = np.concatenate([indices[:, [0, 1]], indices[:, [1, 2]], indices[:, [2, 0]]])
    _, first, counts = np.unique(np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True)
    edge = vertices[edges[first[counts == 1]]]
    low = edge.copy()
    low[:, :, 2] = 0
    walls = [np.stack([edge[:, 0], low[:, 0], low[:, 1]], 1), np.stack([edge[:, 0], low[:, 1], edge[:, 1]], 1)]
    bottom = top[:, ::-1].copy()
    bottom[:, :, 2] = 0
    return np.concatenate([top, bottom, *walls])


def generate_model(lat, lon, radius=200, res=2, size=120, vscale=1.5,
                   keep_veg=False, progress=print, max_nodes=None, footprint=None):
    """Use available lidar, estimate gaps, and label a flat base if none is found."""
    progress("Finding lidar coverage…")
    # Include both boundaries so the exported model is exactly `size` mm wide.
    polygon = footprint_polygon(lat, lon, radius, footprint)
    x0, y0, x1, y1 = polygon.bounds
    width, depth = x1 - x0, y1 - y0
    nx, ny = (max(2, int(np.ceil(span / res)) + 1) for span in (width, depth))
    if footprint is not None:
        nx, ny = min(nx, 401), min(ny, 401)
    xs, ys = np.linspace(x0, x1, nx), np.linspace(y0, y1, ny)
    dx, dy = xs[1] - xs[0], ys[1] - ys[0]
    coverage_mask = shapely.intersects_xy(polygon, *np.meshgrid(xs, ys))
    h = np.zeros((ny, nx))
    filled_fraction, points, attempted, failed_tiles, outlier_points = 1.0, 0, 0, 0, 0
    project, last_error, too_large_error = None, None, None
    local = square_crs(lat, lon)
    for candidate in project_candidates(lat, lon, radius, footprint)[:3]:
        remaining = None if max_nodes is None else max_nodes - attempted
        if remaining is not None and remaining <= 0:
            break
        try:
            ept = Ept(candidate)
            bbox = Transformer.from_crs(local, ept.crs, always_xy=True).transform_bounds(x0, y0, x1, y1)
            try:
                keys = ept.nodes(bbox, res * 0.5, max_nodes=remaining)
            except ValueError as error:
                too_large_error = error
                progress("Survey exceeds tile budget; trying another…")
                continue
            attempted += len(keys)
            if not keys:
                continue
            progress(f"Downloading {len(keys)} lidar tiles…")
            parts = []
            # One unavailable tile must not discard the usable part of a survey.
            def read_tile(key):
                try:
                    return ept.points(key, bbox, keep_veg), None
                except requests.RequestException as error:
                    return None, error
            with ThreadPoolExecutor(8) as ex:
                for index, (part, error) in enumerate(ex.map(read_tile, keys)):
                    if error is None:
                        parts.append(part)
                    else:
                        failed_tiles += 1
                        last_error = error
                    progress(f"Reading lidar tiles: {index + 1} / {len(keys)}")
            if not parts:
                continue
            x, y, z = (np.concatenate([p[i] for p in parts]) for i in range(3))
            x, y = Transformer.from_crs(ept.crs, local, always_xy=True).transform(x, y)
            keep = shapely.intersects_xy(polygon.buffer(1e-5), x, y) & np.isfinite(z)
            x, y, z = x[keep], y[keep], z[keep] * ept.unit
            if not len(x):
                progress("No usable returns in this survey; trying another…")
                continue
            progress("Filtering isolated lidar returns…")
            supported = supported_returns(x, y, z, res)
            outlier_points = int((~supported).sum())
            x, y, z = x[supported], y[supported], z[supported]
            progress(f"Building surface from {len(x):,} points…")
            h, filled_fraction = build_dsm(x, y, z, x0, y0, nx, ny, (dx, dy), with_coverage=True, coverage_mask=coverage_mask)
            h = h - h.min()
            project, points = candidate, len(x)
            break
        except requests.RequestException as error:
            last_error = error
    if not points:
        if last_error is not None:
            raise ValueError("Lidar service unavailable. Try again in a moment.") from last_error
        if too_large_error is not None:
            raise too_large_error
        progress("No usable lidar found; creating a flat base…")
    scale = size / max(width, depth)
    if footprint is None:
        tris = heightfield_solid(h * vscale * scale, dx * scale, 2.0)
    else:
        tris = clipped_heightfield_solid(h * vscale * scale, polygon, xs, ys, scale)
    provider, source_label = project_source_info(project)
    return tris, {"points": points, "triangles": len(tris), "width_mm": width * scale, "depth_mm": depth * scale,
                  "height_mm": float(tris[:, :, 2].max()),
                  "relief_m": float(h.max()), "project": project,
                  "provider": provider, "source_label": source_label,
                  "radius": radius, "resolution": res, "size": size,
                  "vscale": vscale, "vegetation": keep_veg, "lat": lat, "lon": lon,
                  "filled_fraction": filled_fraction, "failed_tiles": failed_tiles,
                  "outlier_points": outlier_points,
                  "north_axis": "+Y", "footprint": footprint}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("address")
    ap.add_argument("-r", "--radius", type=float, default=200, help="half-width in meters")
    ap.add_argument("-o", "--output", default="model.stl")
    ap.add_argument("--res", type=float, default=1.0, help="grid cell size in meters")
    ap.add_argument("--size", type=float, default=120, help="printed width in mm")
    ap.add_argument("--vscale", type=float, default=1.5, help="height exaggeration")
    ap.add_argument("--veg", action="store_true", help="keep trees/vegetation")
    a = ap.parse_args()

    lat, lon = geocode(a.address)
    print(f"Geocoded: {lat:.6f}, {lon:.6f}")
    if min(a.radius, a.res, a.size, a.vscale) <= 0:
        ap.error("radius, resolution, size, and vertical scale must be positive")
    tris, info = generate_model(lat, lon, a.radius, a.res, a.size, a.vscale, a.veg)
    if not info["points"]:
        raise SystemExit("No usable lidar returns. Output file left unchanged.")
    if info.get("source_label"):
        print(f"Using lidar source: {info['source_label']}")
    write_stl(a.output, tris)
    print(f"Wrote {a.output}: {len(tris):,} triangles, {a.size:.0f} mm wide, "
          f"{info['height_mm']:.1f} mm tall")


if __name__ == "__main__":
    main()
