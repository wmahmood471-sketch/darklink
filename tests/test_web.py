"""Integration tests for the Phase 2 web interface (``going_dark.web``).

A real ``http.server`` is started on a free localhost port for each test and
driven with ``urllib``, so routing, headers, JSON validation and the shared
SQLite database are all exercised end to end. Browser rendering itself is not
covered here (see README: manual Safari check).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from going_dark.node import main as cli_main, write_runtime
from going_dark.relay import RelayNode
from going_dark.report import Report
from going_dark.storage import DELIVERED, FAILED, INFLIGHT, ReportStore
from going_dark.web import STATIC_DIR, STATIC_FILES, WebApp, make_server


# ---------------------------------------------------------------------- #
# Fixtures / helpers
# ---------------------------------------------------------------------- #
def init_node(path: Path, label: str, *args: str) -> Path:
    argv = ["init", "--node-dir", str(path), "--label", label, *args]
    if not args:
        argv += ["--listen", "127.0.0.1:42999"]
    assert cli_main(argv) == 0
    return path


class Client:
    def __init__(self, base: str):
        self.base = base

    def request(self, method: str, path: str, body=None, *, headers=None, raw: bytes | None = None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        hdrs = {"Content-Type": "application/json"} if data is not None else {}
        hdrs.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def get_json(self, path):
        status, _, body = self.get(path)
        return status, json.loads(body)

    def post_json(self, path, body=None, **kw):
        status, _, out = self.request("POST", path, body, **kw)
        return status, json.loads(out)


@pytest.fixture
def serve():
    """serve(node_dir) -> Client; servers are shut down after the test."""
    servers = []

    def _serve(node_dir: Path, clock=time.time) -> Client:
        server = make_server(node_dir, "127.0.0.1", 0, clock=clock)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                                  daemon=True)
        thread.start()
        servers.append((server, thread))
        host, port = server.server_address[:2]
        client = Client(f"http://{host}:{port}")
        client.app = server.app
        return client

    yield _serve
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        server.app.close()
        thread.join(timeout=5)


@pytest.fixture
def node_a(tmp_path):
    return init_node(tmp_path / "node_a", "A", "--listen", "127.0.0.1:42001", "--connect", "10.0.0.7:42002")


# ---------------------------------------------------------------------- #
# Static shell
# ---------------------------------------------------------------------- #
def test_every_whitelisted_static_file_exists():
    for name in [*STATIC_FILES, "index.html", "sw.js"]:
        assert (STATIC_DIR / name).is_file(), name


def test_app_shell_served_with_security_headers(serve, node_a):
    c = serve(node_a)
    status, headers, body = c.get("/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    html = body.decode()
    for asset in ("/static/app.css", "/static/app.js", "/static/manifest.webmanifest"):
        assert asset in html
        assert c.get(asset)[0] == 200
    # CSP forbids inline script/style, so the shell must not rely on them.
    assert "<script>" not in html and "style=" not in html

    status, headers, _ = c.get("/static/app.js")
    assert headers["Content-Type"].startswith("text/javascript")
    status, headers, body = c.get("/sw.js")
    assert status == 200 and b"going-dark-shell" in body
    manifest = json.loads(c.get("/static/manifest.webmanifest")[2])
    assert manifest["start_url"].startswith("/")


def test_service_worker_precaches_only_existing_files(serve, node_a):
    c = serve(node_a)
    sw = c.get("/sw.js")[2].decode()
    shell = sw.split("const SHELL = [", 1)[1].split("]", 1)[0]
    paths = [p.strip().strip("',") for p in shell.splitlines() if p.strip()]
    assert paths and all(c.get(p)[0] == 200 for p in paths)  # addAll() fails on any 404


@pytest.mark.parametrize("path", [
    "/static/../web.py", "/static/%2e%2e/web.py", "/static/index.html/..", "/static/nope.js",
    "/etc/passwd", "/map/../node.json",
])
def test_no_path_traversal(serve, node_a, path):
    c = serve(node_a)
    status, _, body = c.get(path)
    assert status == 404
    assert b"def " not in body and b"label" not in body


def test_unknown_api_endpoint_is_json_404(serve, node_a):
    status, data = serve(node_a).get_json("/api/nope")
    assert status == 404 and "error" in data


# ---------------------------------------------------------------------- #
# Status / connectivity (real local state only)
# ---------------------------------------------------------------------- #
def test_status_without_relay_process(serve, node_a):
    status, s = serve(node_a).get_json("/api/status")
    assert status == 200
    assert s["node"]["label"] == "A"
    assert s["relay_process"]["state"] == "not_running"
    assert s["relay_process"]["heartbeat_age_s"] is None
    assert s["peers"] == {"heard_total": 0, "heard_recently": 0, "recent_window_s": 300, "list": []}
    assert s["interfaces"] == {"listen": ["127.0.0.1:42001"], "connect": ["10.0.0.7:42002"], "configured": True}
    assert "unverified" in s["disclaimer"].lower()
    assert any(v["status"] == "not verified" for v in s["verification"])


def test_status_uses_relay_heartbeat(serve, node_a):
    now = time.time()
    write_runtime(node_a, {"pid": 1, "label": "A", "lxmf_address": "ab" * 16,
                           "announce_interval": 30, "started_at": int(now) - 100, "heartbeat_at": now - 2})
    c = serve(node_a)
    _, s = c.get_json("/api/status")
    assert s["relay_process"]["state"] == "running"
    assert s["relay_process"]["lxmf_address"] == "ab" * 16
    assert s["peers"]["recent_window_s"] == 90

    write_runtime(node_a, {"pid": 1, "label": "A", "heartbeat_at": now - 60})  # stale heartbeat
    _, s = c.get_json("/api/status")
    assert s["relay_process"]["state"] == "not_running"


def test_status_reflects_peers_and_deliveries(serve, node_a):
    now = time.time()
    store = ReportStore(node_a / "reports.sqlite3")
    r1 = Report.create("help", "Trapped", "A")
    r2 = Report.create("resource", "Water here", "A")
    store.add_report(r1)
    store.add_report(r2)
    store.upsert_peer("p" * 32, "B", now=now - 10)
    store.upsert_peer("q" * 32, "C", now=now - 3600)
    store.mark_delivery(r1.id, "p" * 32, DELIVERED)
    store.mark_delivery(r2.id, "p" * 32, FAILED)
    store.mark_delivery(r1.id, "q" * 32, INFLIGHT)
    store.close()

    c = serve(node_a)
    _, s = c.get_json("/api/status")
    assert s["peers"]["heard_total"] == 2
    assert s["peers"]["heard_recently"] == 1
    assert {p["label"]: p["recent"] for p in s["peers"]["list"]} == {"B": True, "C": False}
    assert s["reports"] == {"active": 2, "by_category": {"help": 1, "hazard": 0, "resource": 1}}
    assert s["deliveries"] == {"acknowledged": 1, "in_flight": 1, "failed_retrying": 1, "received_from_peer": 0}

    _, detail = c.get_json(f"/api/reports/{r1.id}")
    assert {d["peer_label"]: d["status"] for d in detail["deliveries"]} == {"B": "delivered", "C": "inflight"}


def test_web_process_does_not_reset_relay_inflight_sends(node_a):
    store = ReportStore(node_a / "reports.sqlite3")
    r = Report.create("hazard", "Gas leak", "A")
    store.add_report(r)
    store.upsert_peer("p" * 32, "B")
    store.mark_delivery(r.id, "p" * 32, INFLIGHT)
    app = WebApp(node_a)  # opening the UI must not disturb the running relay
    app.close()
    assert store.delivery_status(r.id, "p" * 32) == INFLIGHT
    store.close()


# ---------------------------------------------------------------------- #
# Emergency reports
# ---------------------------------------------------------------------- #
def test_create_list_and_get_report(serve, node_a):
    c = serve(node_a)
    status, r = c.post_json("/api/reports", {"category": "help", "text": "  2 people trapped, need water ",
                                             "lat": 51.5007, "lon": -0.1246, "ttl_seconds": 3600})
    assert status == 201
    assert r["text"] == "2 people trapped, need water"
    assert r["hop_trail"] == ["A"] and r["origin"] == "A" and r["created_here"] is True
    assert r["verified"] is False and r["relay_hops"] == 0
    assert r["expires_at"] - r["created_at"] == 3600

    c.post_json("/api/reports", {"category": "resource", "text": "Generator at school"})
    c.post_json("/api/reports", {"category": "hazard", "text": "Bridge down"})
    _, listing = c.get_json("/api/reports")
    assert [x["category"] for x in listing["reports"]] == ["help", "hazard", "resource"]  # urgency order
    assert "unverified" in listing["disclaimer"].lower()

    status, got = c.get_json(f"/api/reports/{r['id']}")
    assert status == 200 and got["lat"] == 51.5007

    # Same database the CLI and relay process use.
    assert cli_main(["list", "--node-dir", str(node_a), "--json"]) == 0


@pytest.mark.parametrize("body,fragment", [
    ({"category": "help", "text": "x" * 281}, "280"),
    ({"category": "help", "text": "   "}, ""),
    ({"category": "rescue", "text": "hi"}, "category"),
    ({"category": "help", "text": "hi", "lat": 10}, "lat"),
    ({"category": "help", "text": "hi", "lat": 91, "lon": 0}, ""),
    ({"category": "help", "text": "hi", "ttl_seconds": 5}, "ttl_seconds"),
    ({"category": "help", "text": "hi", "ttl_seconds": "3600"}, "integer"),
    ({"category": "help", "text": "hi", "id": "x"}, "unknown"),
    ({"text": "hi"}, "required"),
    (["help", "hi"], "object"),
])
def test_create_report_validation(serve, node_a, body, fragment):
    c = serve(node_a)
    status, data = c.post_json("/api/reports", body)
    assert status == 400
    assert fragment in data["error"]
    assert c.get_json("/api/reports")[1]["reports"] == []


def test_post_requires_json_same_origin_and_small_body(serve, node_a):
    c = serve(node_a)
    ok = json.dumps({"category": "help", "text": "hi"}).encode()
    status, _, _ = c.request("POST", "/api/reports", raw=ok, headers={"Content-Type": "text/plain"})
    assert status == 415  # blocks simple cross-site form posts
    status, _, _ = c.request("POST", "/api/reports", raw=ok, headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _, _ = c.request("POST", "/api/reports", raw=ok, headers={"Origin": c.base})
    assert status == 201
    status, _, _ = c.request("POST", "/api/reports", raw=b"{" + b" " * 20000 + b"}")
    assert status == 413
    status, _, _ = c.request("POST", "/api/reports", raw=b"{not json")
    assert status == 400


def test_unknown_and_expired_reports_are_404(serve, node_a):
    clock = [time.time()]
    c = serve(node_a, clock=lambda: clock[0])
    assert c.get_json("/api/reports/00000000-0000-4000-8000-000000000000")[0] == 404
    assert c.get("/api/reports/not-a-uuid")[0] == 404
    _, r = c.post_json("/api/reports", {"category": "hazard", "text": "Flooding", "ttl_seconds": 60})
    clock[0] += 61
    assert c.get_json("/api/reports")[1]["reports"] == []
    for suffix in ("", "/qr.svg", "/payload"):
        assert c.get(f"/api/reports/{r['id']}{suffix}")[0] == 404


def test_report_created_in_ui_is_forwarded_by_relay_engine(serve, node_a):
    """The UI only stores; the (unchanged) relay engine picks the report up."""
    c = serve(node_a)
    _, r = c.post_json("/api/reports", {"category": "help", "text": "Need insulin"})

    sent = []

    class AckingTransport:
        def send(self, peer_hash, payload, on_delivered, on_failed):
            sent.append((peer_hash, json.loads(payload)))
            on_delivered()

    store = ReportStore(node_a / "reports.sqlite3")
    relay = RelayNode("A", store, AckingTransport())
    relay.peer_seen("b" * 32, "B")
    assert [(p, m["id"]) for p, m in sent] == [("b" * 32, r["id"])]
    store.close()

    _, detail = c.get_json(f"/api/reports/{r['id']}")
    assert detail["deliveries"][0]["status"] == "delivered"
    assert detail["deliveries"][0]["peer_label"] == "B"
    assert c.get_json("/api/status")[1]["deliveries"]["acknowledged"] == 1


# ---------------------------------------------------------------------- #
# QR fallback: share on node A, import on node B
# ---------------------------------------------------------------------- #
def test_qr_and_payload_round_trip_between_nodes(serve, tmp_path, node_a):
    node_b = init_node(tmp_path / "node_b", "B")
    a, b = serve(node_a), serve(node_b)
    _, r = a.post_json("/api/reports", {"category": "help", "text": "Café closed — 3 injured ✚",
                                        "lat": -33.8688, "lon": 151.2093})

    status, headers, svg = a.get(f"/api/reports/{r['id']}/qr.svg")
    assert status == 200 and headers["Content-Type"].startswith("image/svg+xml")
    assert svg.startswith(b"<?xml") and b"<svg" in svg and r["id"].encode() in svg

    status, _, payload = a.get(f"/api/reports/{r['id']}/payload")
    assert status == 200
    wire = json.loads(payload)
    assert wire["hop_trail"] == ["A"] and wire["text"] == r["text"]

    status, out = b.post_json("/api/import", {"payload": payload.decode()})
    assert status == 200 and out["status"] == "stored"
    assert out["report"]["hop_trail"] == ["A", "B"]
    assert out["report"]["created_here"] is False and out["report"]["relay_hops"] == 1

    status, out = b.post_json("/api/import", {"payload": payload.decode()})
    assert status == 200 and out["status"] == "duplicate"

    forged = dict(wire, text="Different content, same id")
    status, out = b.post_json("/api/import", {"payload": json.dumps(forged)})
    assert status == 422 and "conflict" in out["reason"]
    assert b.get_json(f"/api/reports/{r['id']}")[1]["text"] == r["text"]


def test_served_qr_decodes_to_the_report_payload(serve, node_a):
    """Decode the module grid drawn in the served SVG back to the payload."""
    import re
    from test_qr import decode_modules

    c = serve(node_a)
    _, r = c.post_json("/api/reports", {"category": "resource", "text": "Water point, bring containers " * 9,
                                        "lat": 1.0, "lon": 2.0})
    payload = c.get(f"/api/reports/{r['id']}/payload")[2]
    svg = c.get(f"/api/reports/{r['id']}/qr.svg")[2].decode()
    dim = int(re.search(r'viewBox="0 0 (\d+) \d+"', svg).group(1))
    size = dim - 8  # 4-module quiet zone on each side
    modules = [[False] * size for _ in range(size)]
    for x, y in re.findall(r"M(\d+),(\d+)h1v1h-1z", svg):
        modules[int(y) - 4][int(x) - 4] = True
    assert decode_modules(modules) == payload


@pytest.mark.parametrize("payload,status_word", [
    ("not json at all", "rejected"),
    ('{"v": 1}', "rejected"),
])
def test_import_rejects_invalid_payloads(serve, node_a, payload, status_word):
    status, out = serve(node_a).post_json("/api/import", {"payload": payload})
    assert status == 422 and out["status"] == status_word and out["reason"]


def test_import_requires_payload_string(serve, node_a):
    c = serve(node_a)
    assert c.post_json("/api/import", {"text": "x"})[0] == 400
    assert c.post_json("/api/import", {"payload": "x" * 3000})[0] == 400


def test_import_rejects_loop_back_to_origin(serve, node_a):
    report = Report.create("hazard", "Fire", "Z").with_hop("A").with_hop("B")
    status, out = serve(node_a).post_json("/api/import", {"payload": report.to_bytes().decode()})
    assert status == 422 and "loop" in out["reason"]


# ---------------------------------------------------------------------- #
# Offline map
# ---------------------------------------------------------------------- #
PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def test_map_without_basemap(serve, node_a):
    c = serve(node_a)
    status, cfg = c.get_json("/api/map")
    assert status == 200
    assert cfg == {"basemap": None, "problem": None, "projection": "web-mercator"}
    assert c.get("/map/basemap")[0] == 404


def test_map_with_operator_basemap(serve, node_a):
    (node_a / "map").mkdir()
    (node_a / "map" / "area.png").write_bytes(PNG_1PX)
    (node_a / "map" / "basemap.json").write_text(json.dumps(
        {"image": "area.png", "north": 51.52, "south": 51.49, "east": -0.10, "west": -0.15,
         "attribution": "© OpenStreetMap contributors"}))
    c = serve(node_a)
    _, cfg = c.get_json("/api/map")
    assert cfg["problem"] is None
    assert cfg["basemap"] == {"url": "/map/basemap", "north": 51.52, "south": 51.49, "east": -0.10,
                              "west": -0.15, "attribution": "© OpenStreetMap contributors"}
    status, headers, body = c.get("/map/basemap")
    assert status == 200 and headers["Content-Type"] == "image/png" and body == PNG_1PX


@pytest.mark.parametrize("cfg,problem", [
    ({"image": "../node.json", "north": 1, "south": 0, "east": 1, "west": 0}, "file name"),
    ({"image": "a.png", "north": 0, "south": 1, "east": 1, "west": 0}, "bounds"),
    ({"image": "missing.png", "north": 1, "south": 0, "east": 1, "west": 0}, "not found"),
    ({"image": "a.png"}, "invalid"),
])
def test_map_rejects_bad_basemap(serve, node_a, cfg, problem):
    (node_a / "map").mkdir()
    (node_a / "map" / "a.png").write_bytes(PNG_1PX)
    (node_a / "map" / "basemap.json").write_text(json.dumps(cfg))
    c = serve(node_a)
    _, out = c.get_json("/api/map")
    assert out["basemap"] is None and problem in out["problem"]
    assert c.get("/map/basemap")[0] == 404


# ---------------------------------------------------------------------- #
# CLI wiring
# ---------------------------------------------------------------------- #
def test_serve_subcommand_is_registered():
    from going_dark.node import build_parser

    args = build_parser().parse_args(["serve", "--node-dir", "x"])
    assert args.host == "127.0.0.1" and args.port == 8080
    assert args.func.__name__ == "cmd_serve"


def test_serve_refuses_uninitialised_node(tmp_path):
    with pytest.raises(SystemExit):
        make_server(tmp_path / "missing", "127.0.0.1", 0)
