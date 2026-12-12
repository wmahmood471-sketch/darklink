# Offline map data

Going Dark ships an offline map of the **University of Manchester and the
surrounding area**. Nothing is downloaded when the app runs.

| | |
|---|---|
| Area | 53.4540 to 53.4800 N, 2.2520 to 2.2130 W (about 2.6 km × 2.9 km): Oxford Road station and the Oxford Road corridor to Whitworth Park and the Royal Infirmary, Hulme to Ardwick |
| Source | OpenStreetMap, via the Overpass API (`overpass-api.de`) |
| Data date | OSM snapshot `2026-12-12T15:51:51Z` (stored in each file's `source.osm_timestamp`) |
| Licence | Open Database Licence (ODbL) 1.0. Attribution: **© OpenStreetMap contributors** (https://www.openstreetmap.org/copyright) |
| Builder | `tools/build_offline_map.py` (standard library only) |

## Files

| File | Size | Used by | Content |
|---|---|---|---|
| `going_dark/static/map/uom-basemap.json` | 0.87 MB | browser (served by `serve`, cached by the service worker) | Simplified buildings, green space, water, waterways, rail and five road classes, plus 600 labels |
| `going_dark/mapdata/uom-routes.json` | 0.66 MB | Python (`going_dark/routing.py`) only | Walking graph: 34,704 nodes and 40,250 edges (the largest connected component) |

Both files are a derived database under the ODbL and carry the attribution in
their `attribution` field. The UI shows it in the corner of the map and under
every route.

Coordinates are integers in units of 1e-5° (about 1 m), delta-encoded per
geometry relative to `origin`. Basemap shapes are simplified with
Douglas–Peucker (about 1 m tolerance). The routing graph is **not** simplified.

## What counts as walkable

Every OSM `highway=*` way, **except**:

* `motorway` and `motorway_link`,
* `foot=no` or `foot=private`,
* `access=no` or `access=private` (unless also tagged `foot=yes`),
* construction or proposed ways.

Footpaths, pedestrian streets, steps, service roads and ordinary roads are
included. One-way restrictions are ignored, because pedestrians can walk
either way. Building interiors and indoor corridors are not included.

## Rebuilding or updating

This needs internet once. The download is about 19 MB in one request.

```bash
python tools/build_offline_map.py fetch --out /tmp/uom-osm.json
python tools/build_offline_map.py build /tmp/uom-osm.json
GOING_DARK_SKIP_RNS=1 python -m pytest -q tests/test_routing.py
```

The fetch uses a generic User-Agent and sends nothing about the user. To cover
a different area, change `BBOX` and `NAME` in the builder. The tests use
University of Manchester landmarks, so they would need new coordinates. Keep
the area small: the browser decodes the whole basemap at once.

## Limitations

* The data is a **snapshot**. Road works, closures, locked gates, building
  access and opening hours are not known.
* OSM coverage is community-mapped and may be incomplete or wrong.
* Routes know nothing about live conditions. The only safety information they
  use is *reported* hazards, and those are unverified. See
  `docs/LIMITATIONS.md`.
