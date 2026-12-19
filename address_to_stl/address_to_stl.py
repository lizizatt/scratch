"""Address (California) -> STL from USGS 3DEP lidar (public AWS EPT).

pip install requests numpy scipy "laspy[lazrs]" pyproj shapely
python address_to_stl.py "Oakland City Hall, Oakland CA" -r 200 -o city_hall.stl
"""
import argparse
import io
import re
import struct
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import laspy
import numpy as np
import requests
from pyproj import CRS, Transformer
from scipy import ndimage
from shapely.geometry import Point, box, shape

UA = {"User-Agent": "address-to-stl/2.0"}
BOUNDARIES = "https://usgs.entwine.io/boundaries/resources.geojson"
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


def project_candidates(lat, lon, radius=0):
    """Prefer recent, dense surveys intersecting any part of the footprint."""
    if radius:
        bounds = Transformer.from_crs(square_crs(lat, lon), 4326, always_xy=True).transform_bounds(-radius, -radius, radius, radius)
        area = box(*bounds)
    else:
        area = Point(lon, lat)
    hits = []
    for f in project_boundaries():
        name = f["properties"]["name"]
        footprint = shape(f["geometry"])
        if footprint.intersects(area):
            m = re.search(r"(20\d\d|19\d\d)$", name)
            coverage = 1.0 if footprint.covers(area) else footprint.intersection(area).area / area.area
            hits.append((coverage, int(m.group(1)) if m else 0, f["properties"]["count"], name, f["properties"]["url"]))
    hits.sort(key=lambda h: (h[0], h[2] > 1_000_000, h[1], h[2], h[3]), reverse=True)
    return list(dict.fromkeys(h[4].rsplit("/", 1)[0] for h in hits))


def pick_project(lat, lon):
    projects = project_candidates(lat, lon)
    if not projects:
        raise SystemExit("No USGS 3DEP lidar coverage at this location")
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
        return x[m], y[m], z[m]


def build_dsm(x, y, z, x0, y0, nx, ny, res, *, with_coverage=False):
    # Heights are mesh vertices, not lower-left cell corners: boundary vertices
    # collect nearby returns rather than needing a return exactly on the edge.
    ix = np.clip(np.floor((x - x0) / res + 0.5).astype(int), 0, nx - 1)
    iy = np.clip(np.floor((y - y0) / res + 0.5).astype(int), 0, ny - 1)
    grid = np.full((ny, nx), -np.inf)
    np.maximum.at(grid, (iy, ix), z)
    empty = ~np.isfinite(grid)
    filled_fraction = float(empty.mean())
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


def generate_model(lat, lon, radius=200, res=2, size=120, vscale=1.5,
                   keep_veg=False, progress=print, max_nodes=None):
    """Use available lidar, estimate gaps, and label a flat base if none is found."""
    progress("Finding USGS lidar coverage…")
    # Include both boundaries so the exported model is exactly `size` mm wide.
    n = max(2, int(np.ceil(2 * radius / res)) + 1)
    step = 2 * radius / (n - 1)
    h = np.zeros((n, n))
    filled_fraction, points, attempted, failed_tiles = 1.0, 0, 0, 0
    project, last_error = None, None
    local = square_crs(lat, lon)
    for candidate in project_candidates(lat, lon, radius)[:3]:
        remaining = None if max_nodes is None else max_nodes - attempted
        if remaining is not None and remaining <= 0:
            break
        try:
            ept = Ept(candidate)
            bbox = Transformer.from_crs(local, ept.crs, always_xy=True).transform_bounds(-radius, -radius, radius, radius)
            keys = ept.nodes(bbox, res * 0.5, max_nodes=remaining)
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
            keep = (np.abs(x) <= radius + 1e-5) & (np.abs(y) <= radius + 1e-5) & np.isfinite(z)
            x, y, z = x[keep], y[keep], z[keep] * ept.unit
            if not len(x):
                progress("No usable returns in this survey; trying another…")
                continue
            progress(f"Building surface from {len(x):,} points…")
            h, filled_fraction = build_dsm(x, y, z, -radius, -radius, n, n, step, with_coverage=True)
            h = h - h.min()
            project, points = candidate, len(x)
            break
        except requests.RequestException as error:
            last_error = error
    if not points:
        if last_error is not None:
            raise ValueError("Lidar service unavailable. Try again in a moment.") from last_error
        progress("No usable lidar found; creating a flat base…")
    scale = size / (2 * radius)
    tris = heightfield_solid(h * vscale * scale, step * scale, 2.0)
    return tris, {"points": points, "triangles": len(tris), "width_mm": size,
                  "height_mm": float(h.max() * vscale * scale + 2),
                  "relief_m": float(h.max()), "project": project,
                  "radius": radius, "resolution": res, "size": size,
                  "vscale": vscale, "vegetation": keep_veg, "lat": lat, "lon": lon,
                  "filled_fraction": filled_fraction, "failed_tiles": failed_tiles,
                  "north_axis": "+Y"}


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
    write_stl(a.output, tris)
    print(f"Wrote {a.output}: {len(tris):,} triangles, {a.size:.0f} mm wide, "
          f"{info['height_mm']:.1f} mm tall")


if __name__ == "__main__":
    main()
