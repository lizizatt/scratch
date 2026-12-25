# address_to_stl

Turn an address or a point on a map into a solid, printable terrain model using
public USGS 3DEP and NOAA coastal lidar (including the 2025 NOAA SF Bay & Delta
EPT). No API key is needed. California is a good starting point; coverage
elsewhere in the contiguous US varies.

## Web app — Terrain press

Requires Python 3.10+, Node 20.19+ (or 22.12+), and internet access.

```bash
cd address_to_stl
bash setup.sh
.venv/bin/gunicorn --workers 1 --threads 4 --timeout 180 --bind 0.0.0.0:8080 web:app
```

Open <http://localhost:8080>. Search for a place, click a search result, or click
the map / drag its pin. The initial footprint is square; drag each corner
independently to make a convex or concave four-sided shape. Drag the center pin
to move the whole footprint without changing its shape. Area size scales the
edited shape uniformly. Crossing edges or collapsed footprints need correcting
before generation. Choose surface detail, print size, and whether to keep trees.
Generate the model, orbit the 3D preview, and download the same binary STL mesh.
Right-drag pans, scrolling zooms, and Reset view restores the camera.
The STL always uses **+Y north, +X east, +Z up**, regardless of the preview's
camera angle or the lidar survey's coordinate system. A local meter projection
keeps ground distances consistent with the map. The STL follows the exact
footprint boundary, including angled edges and concave corners, with closed
sides and a flat bottom. Print size sets the longer east/west or north/south
dimension; the other dimension keeps its proportions.

The initial mountain is **illustrative, not lidar**, and cannot be downloaded.
Only a successful USGS generation enables Download STL. If settings change after
generation, the app labels the preview/download as the previous model until a
new generation finishes. A failed generation preserves the previous download.

Generation can take several minutes and depends on third-party service availability.
Buildings and hills are included; lidar surveys are historical, not live imagery.
Partial coverage is rendered from available returns; missing cells are estimated
from their nearest valid neighbor and labeled in the preview. If a survey has no
usable returns, the app tries other intersecting surveys (up to three, within the
same tile budget). With no usable lidar, it exports a clearly labeled **flat base
only**, not invented terrain. Service outages still show an error and preserve
the previous model.

### Limits and operation

- One process is required: job state and geocoder throttling are process-local.
  Use the command above, not multiple gunicorn workers.
- One background generation runs at a time; a second may wait in the queue.
- Area half-width: 25–2,000 m; resolution: 1–10 m; at most 400 cells per side.
  The page offers 1, 2, 4, or 10 m detail and 80–240 mm prints. Growing the
  footprint automatically selects compatible detail: at 4 km across, 10 m.
- Edited footprints can be up to 4 km across. The API accepts four
  `[longitude, latitude]` pairs as `footprint`; omitting it preserves the
  center/half-width square API. Validation happens before queueing work.
- Print width: 50–250 mm; height scale: 0.5–5×; base thickness: 2 mm.
- Downloads are limited to 256 intersecting EPT nodes per job. A too-large request
  asks for a smaller footprint or coarser detail instead of running indefinitely.
  Large regions trade small buildings/trees for terrain coverage. At a 120 mm
  print size, a 4 km region's 10 m cells are 0.3 mm wide on the print. A 1 m grid
  over the same region would have 16 million cells, beyond the current budget.
- Withheld/classified noise points are excluded. A conservative eight-neighbor
  3D filter rejects isolated returns far from other data; removed counts appear
  by the source link. Supported roofs/trees and sparse selections are retained,
  but very isolated real features can be removed and clustered noise can remain.
- Model files live in `.data/` (ignored by git), not in the frontend build. Set
  `STL_DATA_DIR` to a durable writable directory if needed. Keep the latest 24
  results; older download URLs expire. Do not place private files in this directory.
- Address search uses Nominatim on explicit form submission only (no autocomplete),
  cached and throttled to one upstream request per 1.1 seconds. Map tiles use
  OpenStreetMap. Attribution stays visible. Lidar uses the USGS Entwine index and
  public EPT data. Heavy/public deployments should arrange their own map/geocoding
  services rather than depending on community-operated endpoints.
- Frontend dependencies are bundled locally by Vite; no runtime CDN scripts or
  service worker. `npm ci && npm run build` rebuilds `dist/`.

```bash
.venv/bin/python -m unittest discover -s tests -v
npm run build
```

## Original command line

```bash
pip install -r requirements.txt
python address_to_stl.py "Oakland City Hall, Oakland CA" -r 200 -o city_hall.stl
```

`-r` is half-width in meters (square area). Also: `--res` (meter grid spacing),
`--size` (millimeter print width), `--vscale` (height exaggeration), `--veg` (keep
vegetation). The shared pipeline now includes both footprint boundaries, so the
exported width matches `--size` exactly. STL coordinates are in millimeters.
Unlike the web preview's labeled flat-base fallback, the CLI exits without
writing when no usable lidar returns exist, preserving any previous output file.
