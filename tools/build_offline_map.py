"""Build Going Dark's bundled offline map from an OpenStreetMap extract.

    # 1. download the extract once (needs internet; ~19 MB, one request)
    python tools/build_offline_map.py fetch --out /tmp/uom-osm.json
    # 2. convert it into the two bundled files
    python tools/build_offline_map.py build /tmp/uom-osm.json

Outputs (both committed, so nodes need no internet at all):

* ``going_dark/static/map/uom-basemap.json``: drawing data for the browser
  (roads, paths, buildings, green space, water, rail, labels).
* ``going_dark/mapdata/uom-routes.json``: the walkable path graph used by
  ``going_dark/routing.py``. Never sent to the browser.

Map data © OpenStreetMap contributors, available under the Open Database
Licence (ODbL) 1.0: https://www.openstreetmap.org/copyright. The bundled files
are a derived database and carry that attribution; see docs/MAP_DATA.md.

Coordinates are stored as integers in units of 1e-5 degrees (~1 m),
delta-encoded per geometry: [x0, y0, dx1, dy1, ...] with x = lon, y = lat,
relative to ``origin``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BASEMAP_OUT = REPO / "going_dark" / "static" / "map" / "uom-basemap.json"
ROUTES_OUT = REPO / "going_dark" / "mapdata" / "uom-routes.json"

NAME = "University of Manchester and surrounding area"
# south, west, north, east: Oxford Road corridor from Piccadilly/Oxford Road
# station down to Whitworth Park and the Royal Infirmary, Hulme to Ardwick.
BBOX = (53.4540, -2.2520, 53.4800, -2.2130)
SCALE = 100_000  # integer units per degree
ATTRIBUTION = "© OpenStreetMap contributors (ODbL)"

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
QUERY = (
    "[out:json][timeout:90][bbox:{s},{w},{n},{e}];("
    'way["highway"];way["building"];'
    'way["leisure"~"park|garden|pitch|playground"];'
    'way["landuse"~"grass|recreation_ground|cemetery|forest"];'
    'way["natural"~"water|wood|scrub"];'
    'way["waterway"~"canal|river"];'
    'way["railway"~"rail|light_rail|tram"];'
    ");out geom qt;"
).format(s=BBOX[0], w=BBOX[1], n=BBOX[2], e=BBOX[3])

ROAD_CLASS = {
    **dict.fromkeys(["motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
                     "secondary", "secondary_link"], "major"),
    **dict.fromkeys(["tertiary", "tertiary_link", "unclassified", "residential", "road", "busway",
                     "living_street"], "minor"),
    "service": "service",
    **dict.fromkeys(["footway", "path", "pedestrian", "cycleway", "steps", "corridor", "track",
                     "bridleway"], "path"),
}
# Ways a person on foot can use. Motorways are excluded; access tags below.
NOT_WALKABLE = {"motorway", "motorway_link", "construction", "proposed", "platform", "elevator",
                "raceway", "abandoned"}
GREEN = {("leisure", "park"), ("leisure", "garden"), ("leisure", "pitch"), ("leisure", "playground"),
         ("landuse", "grass"), ("landuse", "recreation_ground"), ("landuse", "cemetery"),
         ("landuse", "forest"), ("natural", "wood"), ("natural", "scrub")}


# ---------------------------------------------------------------------- #
def fetch(out: Path) -> None:
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    req = urllib.request.Request(OVERPASS_URL, data=data,
                                 headers={"User-Agent": "going-dark-offline-map-builder/0.1"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        body = resp.read()
    if not body.lstrip().startswith(b"{"):
        raise SystemExit("Overpass did not return JSON (server busy?); retry later")
    out.write_bytes(body)
    print(f"wrote {out} ({len(body) / 1e6:.1f} MB)")


def q(v: float) -> int:
    return int(round(v * SCALE))


def simplify(points: list[tuple[int, int]], tol: float) -> list[tuple[int, int]]:
    """Douglas-Peucker on integer coordinates (tolerance in the same units)."""
    if len(points) <= 2:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = points[a], points[b]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy)
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            x, y = points[i]
            # Closed rings (buildings, parks) start and end on the same point:
            # then measure distance to that point, not to a zero-length line.
            d = (abs(dy * (x - x1) - dx * (y - y1)) / norm) if norm else math.hypot(x - x1, y - y1)
            if d > best:
                best, idx = d, i
        if best > tol:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(points, keep) if k]


def encode(points, origin) -> list[int]:
    ox, oy = origin
    out, px, py = [], ox, oy
    for x, y in points:
        out += [x - px, y - py]
        px, py = x, y
    return out


def classify(tags: dict) -> str | None:
    if "building" in tags:
        return "buildings"
    if tags.get("natural") == "water":
        return "water"
    if tags.get("waterway") in ("canal", "river"):
        return "waterway"
    if any((k, tags.get(k)) in GREEN for k in ("leisure", "landuse", "natural")):
        return "green"
    if tags.get("railway") in ("rail", "light_rail", "tram"):
        return "rail"
    hw = tags.get("highway")
    if hw in ROAD_CLASS:
        return "road_" + ROAD_CLASS[hw]
    return None


def walkable(tags: dict) -> bool:
    hw = tags.get("highway")
    if not hw or hw in NOT_WALKABLE:
        return False
    if tags.get("area") == "yes" and hw != "pedestrian":
        return False
    foot = tags.get("foot")
    if foot in ("no", "private"):
        return False
    if tags.get("access") in ("no", "private") and foot not in ("yes", "designated", "permissive"):
        return False
    return True


def build(raw_path: Path) -> None:
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    elements = [e for e in raw["elements"] if e.get("type") == "way" and e.get("geometry")]
    s, w, n, e = BBOX
    origin = (q(w), q(s))

    layers: dict[str, list] = defaultdict(list)
    labels = []
    road_names: dict[str, tuple[int, tuple[int, int]]] = {}
    for el in elements:
        tags = el.get("tags", {})
        layer = classify(tags)
        if layer is None:
            continue
        pts = [(q(p["lon"]), q(p["lat"])) for p in el["geometry"]]
        tol = 1.2 if layer == "buildings" else 0.8
        pts = simplify(pts, tol)
        if len(pts) < 2:
            continue
        layers[layer].append(encode(pts, origin))
        name = tags.get("name")
        if not name:
            continue
        if layer in ("buildings", "green", "water"):
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            area = (max(xs) - min(xs)) * (max(ys) - min(ys))
            if area >= 30 * 30 or (layer == "buildings" and area >= 12 * 12):
                cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
                labels.append([name, round(cy - origin[1]), round(cx - origin[0]), layer, area])
        elif layer in ("road_major", "road_minor"):
            length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
            if length > road_names.get(name, (0,))[0]:
                mid = pts[len(pts) // 2]
                road_names[name] = (length, mid)
    # Areas and roads are ranked separately (area vs length are not comparable).
    labels.sort(key=lambda l: -l[4])
    roads = sorted(((length, name, x, y) for name, (length, (x, y)) in road_names.items()
                    if length > 60), reverse=True)
    labels = [l[:4] for l in labels[:400]] + [[name, y - origin[1], x - origin[0], "road"]
                                              for _length, name, x, y in roads[:200]]

    basemap = {
        "format": 1,
        "name": NAME,
        "bounds": {"south": s, "west": w, "north": n, "east": e},
        "origin": {"lon": origin[0] / SCALE, "lat": origin[1] / SCALE},
        "scale": SCALE,
        "attribution": ATTRIBUTION,
        "source": {"provider": "OpenStreetMap via Overpass API",
                   "osm_timestamp": raw.get("osm3s", {}).get("timestamp_osm_base"),
                   "licence": "ODbL 1.0", "url": "https://www.openstreetmap.org/copyright"},
        "layers": {k: layers[k] for k in sorted(layers)},
        "labels": labels,
    }

    # ---- routing graph: every node of every walkable way ----------------- #
    index: dict[int, int] = {}
    coords: list[tuple[int, int]] = []
    edges: set[tuple[int, int]] = set()
    for el in elements:
        tags = el.get("tags", {})
        if not walkable(tags) or len(el.get("nodes", [])) != len(el["geometry"]):
            continue
        prev = None
        for nid, p in zip(el["nodes"], el["geometry"]):
            if nid not in index:
                index[nid] = len(coords)
                coords.append((q(p["lon"]), q(p["lat"])))
            cur = index[nid]
            if prev is not None and prev != cur:
                edges.add((min(prev, cur), max(prev, cur)))
            prev = cur
    # keep only the largest connected component, so every snap is routable
    adj = defaultdict(list)
    for a, b in edges:
        adj[a].append(b)
        adj[b].append(a)
    seen, best = set(), []
    for start in range(len(coords)):
        if start in seen or start not in adj:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            v = stack.pop()
            comp.append(v)
            for u in adj[v]:
                if u not in seen:
                    seen.add(u)
                    stack.append(u)
        if len(comp) > len(best):
            best = comp
    keep = sorted(best)
    remap = {old: new for new, old in enumerate(keep)}
    node_flat = encode([coords[i] for i in keep], origin)
    edge_flat = []
    for a, b in sorted(edges):
        if a in remap and b in remap:
            edge_flat += [remap[a], remap[b]]
    routes = {
        "format": 1,
        "name": NAME,
        "bounds": basemap["bounds"],
        "origin": basemap["origin"],
        "scale": SCALE,
        "attribution": ATTRIBUTION,
        "source": basemap["source"],
        "nodes": node_flat,
        "edges": edge_flat,
    }

    for path, obj in ((BASEMAP_OUT, basemap), (ROUTES_OUT, routes)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        print(f"wrote {path.relative_to(REPO)} ({path.stat().st_size / 1e6:.2f} MB)")
    print(f"layers: { {k: len(v) for k, v in basemap['layers'].items()} }, labels: {len(labels)}")
    print(f"routing graph: {len(keep)} nodes, {len(edge_flat) // 2} edges "
          f"(largest component of {len(coords)} nodes)")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", type=Path, required=True)
    b = sub.add_parser("build")
    b.add_argument("raw", type=Path)
    args = p.parse_args(argv)
    if args.cmd == "fetch":
        fetch(args.out)
    else:
        build(args.raw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
