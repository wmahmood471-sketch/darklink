"""Offline map data and route guidance (``going_dark.routing``, ``/api/route``)."""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from going_dark import demo
from going_dark.node import main as cli_main
from going_dark.routing import (GRAPH_PATH, Hazard, RouteError, RouteGraph, WARNINGS, load_graph,
                                plan_routes)
from going_dark.web import STATIC_DIR, STATIC_FILES, make_server

BASEMAP = STATIC_DIR / "map" / "uom-basemap.json"
OXFORD_ROAD_STATION = (53.47410, -2.24230)
LEARNING_COMMONS = (53.46482, -2.23325)
OXFORD_ROAD_HAZARD = (53.46905, -2.23610)


def metres(a, b):
    k = 111_320 * math.cos(math.radians(53.467))
    return math.hypot((a[1] - b[1]) * k, (a[0] - b[0]) * 110_540)


@pytest.fixture(scope="module")
def graph() -> RouteGraph:
    g = load_graph()
    assert g is not None, "bundled route data missing: run tools/build_offline_map.py"
    return g


# ---------------------------------------------------------------------- #
# Bundled data
# ---------------------------------------------------------------------- #
def test_bundled_map_files_have_attribution_and_cover_campus():
    for path in (BASEMAP, GRAPH_PATH):
        data = json.loads(path.read_text())
        assert "OpenStreetMap contributors" in data["attribution"]
        assert data["source"]["licence"].startswith("ODbL")
        b = data["bounds"]
        for lat, lon in (OXFORD_ROAD_STATION, LEARNING_COMMONS, (53.46026, -2.22939)):
            assert b["south"] < lat < b["north"] and b["west"] < lon < b["east"]
    base = json.loads(BASEMAP.read_text())
    assert {"buildings", "road_major", "road_path", "green"} <= set(base["layers"])
    names = {label[0] for label in base["labels"]}
    assert {"Kilburn Building", "Oxford Road"} <= names


def test_graph_is_connected_and_plausible(graph):
    assert len(graph.lat) > 10_000 and len(graph.edges) > len(graph.lat)
    # One connected component (the builder keeps only the largest).
    seen, todo = {0}, [0]
    while todo:
        for u, _ in graph.adj[todo.pop()]:
            if u not in seen:
                seen.add(u)
                todo.append(u)
    assert len(seen) == len(graph.lat)


# ---------------------------------------------------------------------- #
# Route planning
# ---------------------------------------------------------------------- #
def test_shortest_route_is_plausible(graph):
    plan = plan_routes(graph, OXFORD_ROAD_STATION, LEARNING_COMMONS, [])
    assert [r["id"] for r in plan["routes"]] == ["shortest"]
    route = plan["routes"][0]
    direct = metres(OXFORD_ROAD_STATION, LEARNING_COMMONS)
    assert direct < route["length_m"] < direct * 1.6
    assert route["walk_minutes"] == round(route["length_m"] / 1.3 / 60)
    assert metres(route["coords"][0], OXFORD_ROAD_STATION) < 50
    assert metres(route["coords"][-1], LEARNING_COMMONS) < 50
    assert plan["verified"] is False and plan["warnings"] == WARNINGS
    assert any("UNVERIFIED" in w for w in plan["warnings"])


def test_hazard_on_route_gives_an_alternative_that_keeps_its_distance(graph):
    hz = Hazard("h", "Oxford Road blocked", *OXFORD_ROAD_HAZARD)
    plan = plan_routes(graph, OXFORD_ROAD_STATION, LEARNING_COMMONS, [hz], radius_m=75)
    shortest, avoid = plan["routes"]
    assert shortest["near_hazards"] and shortest["near_hazards"][0]["id"] == "h"
    assert avoid["id"] == "avoid_hazards" and avoid["near_hazards"] == []
    assert avoid["length_m"] > shortest["length_m"]
    # Every vertex of the alternative is outside the hazard radius.
    assert min(metres(c, OXFORD_ROAD_HAZARD) for c in avoid["coords"]) > 70


def test_hazard_off_route_keeps_single_route(graph):
    far = Hazard("far", "Far away", 53.4560, -2.2180)
    plan = plan_routes(graph, OXFORD_ROAD_STATION, LEARNING_COMMONS, [far])
    assert len(plan["routes"]) == 1 and plan["routes"][0]["avoids_hazards"]
    assert "stays at least" in plan["notes"][0]


def test_unavoidable_hazard_falls_back_and_says_so(graph):
    # Hazard on the destination itself: no route can keep 75 m away.
    hz = Hazard("at-dest", "At the destination", *LEARNING_COMMONS)
    plan = plan_routes(graph, OXFORD_ROAD_STATION, LEARNING_COMMONS, [hz])
    assert plan["routes"][0]["near_hazards"]
    assert all(r["id"] != "avoid_hazards" for r in plan["routes"])
    assert any("No route keeps" in n for n in plan["notes"])


@pytest.mark.parametrize("start", [(53.50, -2.23), (53.466, -2.30), (51.5, -0.12)])
def test_outside_map_area_is_rejected(graph, start):
    with pytest.raises(RouteError) as exc:
        plan_routes(graph, start, LEARNING_COMMONS, [])
    assert exc.value.status == 422 and "outside" in exc.value.message


def test_nearest_respects_snap_limit(graph):
    _i, d = graph.nearest(*LEARNING_COMMONS)
    assert 0 < d < 50
    assert graph.nearest(*LEARNING_COMMONS, max_m=d / 2) is None


# ---------------------------------------------------------------------- #
# Web API
# ---------------------------------------------------------------------- #
@pytest.fixture
def server(tmp_path):
    node = tmp_path / "n"
    assert cli_main(["init", "--node-dir", str(node), "--label", "MAP", "--listen", "127.0.0.1:42999"]) == 0
    srv = make_server(node, "127.0.0.1", 0)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    host, port = srv.server_address[:2]
    yield node, f"http://{host}:{port}"
    srv.shutdown()
    srv.server_close()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def test_basemap_is_served_locally(server):
    _node, base = server
    assert "map/uom-basemap.json" in STATIC_FILES
    status, headers, body = get(base + "/static/map/uom-basemap.json")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert "OpenStreetMap contributors" in json.loads(body)["attribution"]
    sw = get(base + "/sw.js")[2].decode()
    assert "/static/map/uom-basemap.json" in sw


def test_route_api(server):
    _node, base = server
    water = post(base + "/api/reports", {"category": "resource", "text": "Water here",
                                          "lat": LEARNING_COMMONS[0], "lon": LEARNING_COMMONS[1]})
    hz = post(base + "/api/reports", {"category": "hazard", "text": "Road blocked",
                                       "lat": OXFORD_ROAD_HAZARD[0], "lon": OXFORD_ROAD_HAZARD[1]})
    frm = f"{OXFORD_ROAD_STATION[0]},{OXFORD_ROAD_STATION[1]}"
    status, _, body = get(f"{base}/api/route?from={frm}&to={water['id']}")
    assert status == 200
    plan = json.loads(body)
    assert [r["id"] for r in plan["routes"]] == ["shortest", "avoid_hazards"]
    assert plan["routes"][0]["near_hazards"][0]["id"] == hz["id"]
    assert plan["destination"]["id"] == water["id"] and plan["verified"] is False
    assert "OpenStreetMap" in plan["map"]["attribution"]

    # Errors
    assert get(f"{base}/api/route?from=nonsense&to={water['id']}")[0] == 400
    assert get(f"{base}/api/route?to={water['id']}")[0] == 400
    assert get(f"{base}/api/route?from={frm}&to=not-a-uuid")[0] == 400
    assert get(f"{base}/api/route?from={frm}&to=00000000-0000-4000-8000-000000000000")[0] == 404
    assert get(f"{base}/api/route?from=51.5,-0.12&to={water['id']}")[0] == 422
    assert get(f"{base}/api/route?from={frm}&to={hz['id']}")[0] == 422  # no routing *to* hazards
    noloc = post(base + "/api/reports", {"category": "resource", "text": "Somewhere"})
    assert get(f"{base}/api/route?from={frm}&to={noloc['id']}")[0] == 422


# ---------------------------------------------------------------------- #
# Demo seed
# ---------------------------------------------------------------------- #
def test_demo_seed_creates_labelled_reports_inside_map(tmp_path, graph):
    node = tmp_path / "d"
    assert cli_main(["init", "--node-dir", str(node), "--label", "DEMO", "--listen", "127.0.0.1:42999"]) == 0
    ids = demo.seed(node)
    assert len(ids) == len(demo.DEMO_REPORTS) == len(set(ids))
    cats = {c for c, *_ in demo.DEMO_REPORTS}
    assert cats == {"help", "hazard", "resource"}
    for _cat, text, lat, lon in demo.DEMO_REPORTS:
        assert text.startswith("DEMO:") and graph.contains(lat, lon)
    hazards = [Hazard(str(i), t, la, lo) for i, (c, t, la, lo) in enumerate(demo.DEMO_REPORTS) if c == "hazard"]
    resource = next((la, lo) for c, _t, la, lo in demo.DEMO_REPORTS if c == "resource")
    plan = plan_routes(graph, demo.DEMO_START, resource, hazards)
    assert len(plan["routes"]) == 2  # the demo shows an alternative route
