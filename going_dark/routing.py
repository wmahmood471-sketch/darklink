"""Offline walking routes on the bundled OpenStreetMap path graph.

Standard library only. The graph (``mapdata/uom-routes.json``) is built by
``tools/build_offline_map.py`` from OpenStreetMap data (© OpenStreetMap
contributors, ODbL) and covers the University of Manchester area.

``plan_routes`` returns the shortest walking route and, when that route passes
near a reported hazard, an alternative that avoids every path within
``radius_m`` of any reported hazard. If no such route exists it falls back to
a route that only *prefers* to stay away from hazards, and says so.

Safety: routes use map data from a fixed date. They know nothing about
closures, crowds, flooding, fire, or anything not reported, and reports
themselves are unverified. The API and UI repeat this warning with every route.
"""

from __future__ import annotations

import heapq
import json
import math
import threading
from dataclasses import dataclass
from pathlib import Path

GRAPH_PATH = Path(__file__).with_name("mapdata") / "uom-routes.json"
WALK_SPEED_MPS = 1.3          # ~4.7 km/h
DEFAULT_HAZARD_RADIUS_M = 75.0
MAX_SNAP_M = 250.0            # start/end must be this close to a mapped path
SOFT_HAZARD_PENALTY = 25.0    # cost multiplier near hazards when they cannot be avoided
_CELL_M = 60.0

WARNINGS = [
    "Routes and reports are UNVERIFIED. A route is not a guarantee that the way is safe or open.",
    "Map and paths are OpenStreetMap data from a fixed date. Closures, crowds, flooding, fire and "
    "anything not reported are unknown to the route planner.",
    "Hazard positions are as reported by senders. Use your own judgement and follow instructions "
    "from emergency services.",
]


class RouteError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Hazard:
    id: str
    text: str
    lat: float
    lon: float


class RouteGraph:
    def __init__(self, data: dict):
        self.meta = {k: data[k] for k in ("name", "bounds", "attribution", "source")}
        scale = data["scale"]
        ox, oy = round(data["origin"]["lon"] * scale), round(data["origin"]["lat"] * scale)
        b = data["bounds"]
        self.lat0 = (b["south"] + b["north"]) / 2
        self.lon0 = (b["west"] + b["east"]) / 2
        self._kx = 111_320.0 * math.cos(math.radians(self.lat0))
        self._ky = 110_540.0

        flat = data["nodes"]
        lats, lons, xs, ys = [], [], [], []
        x, y = ox, oy
        for i in range(0, len(flat), 2):
            x += flat[i]
            y += flat[i + 1]
            lon, lat = x / scale, y / scale
            lons.append(lon)
            lats.append(lat)
            px, py = self.to_xy(lat, lon)
            xs.append(px)
            ys.append(py)
        self.lat, self.lon, self.x, self.y = lats, lons, xs, ys

        e = data["edges"]
        self.edges: list[tuple[int, int, float]] = []
        self.adj: list[list[tuple[int, int]]] = [[] for _ in lats]  # (neighbour, edge id)
        for k in range(0, len(e), 2):
            a, b2 = e[k], e[k + 1]
            eid = len(self.edges)
            self.edges.append((a, b2, math.hypot(xs[a] - xs[b2], ys[a] - ys[b2])))
            self.adj[a].append((b2, eid))
            self.adj[b2].append((a, eid))

        self._grid: dict[tuple[int, int], list[int]] = {}
        for i in range(len(xs)):
            self._grid.setdefault(self._cell(xs[i], ys[i]), []).append(i)

    # ------------------------------------------------------------------ #
    def to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        """Local metres east/north of the area centre (accurate to <0.1% here)."""
        return (lon - self.lon0) * self._kx, (lat - self.lat0) * self._ky

    def _cell(self, x: float, y: float) -> tuple[int, int]:
        return int(math.floor(x / _CELL_M)), int(math.floor(y / _CELL_M))

    def contains(self, lat: float, lon: float) -> bool:
        b = self.meta["bounds"]
        return b["south"] <= lat <= b["north"] and b["west"] <= lon <= b["east"]

    def nearest(self, lat: float, lon: float, max_m: float = MAX_SNAP_M) -> tuple[int, float] | None:
        x, y = self.to_xy(lat, lon)
        cx, cy = self._cell(x, y)
        reach = int(math.ceil(max_m / _CELL_M))
        best, best_d = None, max_m
        for gx in range(cx - reach, cx + reach + 1):
            for gy in range(cy - reach, cy + reach + 1):
                for i in self._grid.get((gx, gy), ()):
                    d = math.hypot(self.x[i] - x, self.y[i] - y)
                    if d <= best_d:
                        best, best_d = i, d
        return None if best is None else (best, best_d)

    def edges_near(self, points: list[tuple[float, float]], radius_m: float) -> set[int]:
        """Edge ids with any part within ``radius_m`` of any (x, y) point."""
        out = set()
        if not points:
            return out
        for eid, (a, b, _length) in enumerate(self.edges):
            ax, ay, bx, by = self.x[a], self.y[a], self.x[b], self.y[b]
            for px, py in points:
                if _seg_dist(px, py, ax, ay, bx, by) < radius_m:
                    out.add(eid)
                    break
        return out

    def astar(self, start: int, goal: int, *, blocked: set[int] = frozenset(),
              penalised: set[int] = frozenset(), penalty: float = 1.0) -> list[int] | None:
        """Node indices of the cheapest path, or None if unreachable."""
        gx, gy = self.x[goal], self.y[goal]
        dist = {start: 0.0}
        prev: dict[int, int] = {}
        heap = [(math.hypot(self.x[start] - gx, self.y[start] - gy), 0.0, start)]
        done = set()
        while heap:
            _f, g, v = heapq.heappop(heap)
            if v in done:
                continue
            if v == goal:
                path = [v]
                while v in prev:
                    v = prev[v]
                    path.append(v)
                return path[::-1]
            done.add(v)
            for u, eid in self.adj[v]:
                if eid in blocked or u in done:
                    continue
                cost = self.edges[eid][2] * (penalty if eid in penalised else 1.0)
                ng = g + cost
                if ng < dist.get(u, math.inf):
                    dist[u] = ng
                    prev[u] = v
                    heapq.heappush(heap, (ng + math.hypot(self.x[u] - gx, self.y[u] - gy), ng, u))
        return None

    def path_length(self, path: list[int]) -> float:
        return sum(math.hypot(self.x[a] - self.x[b], self.y[a] - self.y[b]) for a, b in zip(path, path[1:]))

    def path_hazard_distance(self, path: list[int], hz: tuple[float, float]) -> float:
        px, py = hz
        if len(path) == 1:
            return math.hypot(self.x[path[0]] - px, self.y[path[0]] - py)
        return min(_seg_dist(px, py, self.x[a], self.y[a], self.x[b], self.y[b])
                   for a, b in zip(path, path[1:]))


def _seg_dist(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


_graph: RouteGraph | None = None
_graph_lock = threading.Lock()


def load_graph(path: Path = GRAPH_PATH) -> RouteGraph | None:
    """The bundled graph (cached), or None if it is not installed."""
    global _graph
    with _graph_lock:
        if _graph is None and path.is_file():
            _graph = RouteGraph(json.loads(path.read_text(encoding="utf-8")))
        return _graph


# ---------------------------------------------------------------------- #
def plan_routes(graph: RouteGraph, start: tuple[float, float], goal: tuple[float, float],
                hazards: list[Hazard], *, radius_m: float = DEFAULT_HAZARD_RADIUS_M) -> dict:
    """Shortest route and (if it passes near a hazard) a hazard-avoiding one."""
    for name, (lat, lon) in (("start", start), ("destination", goal)):
        if not graph.contains(lat, lon):
            raise RouteError(422, f"the {name} is outside the offline map area ({graph.meta['name']})")
    s = graph.nearest(*start)
    t = graph.nearest(*goal)
    if s is None:
        raise RouteError(422, f"no mapped path within {MAX_SNAP_M:.0f} m of the start")
    if t is None:
        raise RouteError(422, f"no mapped path within {MAX_SNAP_M:.0f} m of the destination")

    hz_xy = [graph.to_xy(h.lat, h.lon) for h in hazards]

    def describe(kind: str, label: str, path: list[int], note: str = "") -> dict:
        length = graph.path_length(path)
        near = []
        for h, xy in zip(hazards, hz_xy):
            d = graph.path_hazard_distance(path, xy)
            if d < radius_m:
                near.append({"id": h.id, "text": h.text, "distance_m": round(d)})
        near.sort(key=lambda n: n["distance_m"])
        return {
            "id": kind, "label": label,
            "coords": [[round(graph.lat[i], 6), round(graph.lon[i], 6)] for i in path],
            "length_m": round(length), "walk_minutes": max(1, round(length / WALK_SPEED_MPS / 60)),
            "near_hazards": near, "avoids_hazards": not near, "note": note,
        }

    shortest = graph.astar(s[0], t[0])
    if shortest is None:  # cannot happen on one connected component; kept for safety
        raise RouteError(422, "no route found between these points")
    routes = [describe("shortest", "Shortest route", shortest)]
    notes = []

    if routes[0]["near_hazards"]:
        blocked = graph.edges_near(hz_xy, radius_m)
        avoid = graph.astar(s[0], t[0], blocked=blocked)
        if avoid is not None:
            routes.append(describe("avoid_hazards", "Avoids reported hazards", avoid,
                                   f"Keeps at least {radius_m:.0f} m from every reported hazard on the map."))
        else:
            soft = graph.astar(s[0], t[0], penalised=blocked, penalty=SOFT_HAZARD_PENALTY)
            if soft is not None and soft != shortest:
                routes.append(describe("fewer_hazards", "Stays away from hazards where possible", soft,
                                       "No route avoids every hazard zone; this one passes near fewer."))
            notes.append(f"No route keeps {radius_m:.0f} m from every reported hazard "
                         "(the start or destination may be inside a hazard zone).")
    elif hazards:
        notes.append(f"The shortest route stays at least {radius_m:.0f} m from all "
                     f"{len(hazards)} reported hazard(s) with a location.")
    else:
        notes.append("No hazard with a location has been reported.")

    return {
        "start": {"lat": start[0], "lon": start[1], "snap_m": round(s[1])},
        "destination": {"lat": goal[0], "lon": goal[1], "snap_m": round(t[1])},
        "hazard_radius_m": radius_m,
        "hazards_considered": len(hazards),
        "routes": routes,
        "notes": notes,
        "warnings": WARNINGS,
        "map": {"name": graph.meta["name"], "attribution": graph.meta["attribution"],
                "osm_timestamp": graph.meta["source"].get("osm_timestamp")},
        "verified": False,
    }
