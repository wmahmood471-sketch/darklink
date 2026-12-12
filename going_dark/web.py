"""Offline web interface and JSON API for one DarkLink node.

Standard library only (``http.server``). The server shares the node's SQLite
database with the relay process (``python -m going_dark run``) exactly like
the ``report``/``list`` CLI commands do; it never talks to Reticulum itself
and never changes the networking engine. A report created here is picked up
and forwarded by the running relay process on its next flush.

Everything the UI shows about connectivity comes from real local state:

* relay process: the heartbeat file written by ``run`` (``runtime.json``);
* peers: LXMF announces the relay process actually heard (``peers`` table);
* delivery: per-peer rows in ``deliveries``; ``delivered`` only after a
  signed application ACK from that peer;
* interfaces: what is *configured* in ``reticulum/config`` (not proof of a
  live link).

Nothing is invented. Where data does not exist the API says so.

Security model: no accounts. Bind to 127.0.0.1 (default) unless you mean to
share the node on a local hotspot. POST requests must be JSON and same-origin,
which blocks drive-by form posts from other web pages.
"""

from __future__ import annotations

import json
import logging
import re
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .node import DISCLAIMER, db_path, load_label, read_runtime
from .qr import payload_svg
from .relay import RelayNode
from .routing import DEFAULT_HAZARD_RADIUS_M, Hazard, RouteError, load_graph, plan_routes
from .report import (
    CATEGORIES, DEFAULT_TTL_SECONDS, MAX_ENCODED_BYTES, MAX_TEXT_CHARS, MAX_TTL_SECONDS,
    MIN_TTL_SECONDS, Report, ValidationError,
)
from .storage import DELIVERED, FAILED, INFLIGHT, RECEIVED, ReportStore

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).with_name("static")
# Only these files are ever served from STATIC_DIR (no path traversal possible).
STATIC_FILES = {
    "app.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "icon.svg": "image/svg+xml",
    "manifest.webmanifest": "application/manifest+json",
    # Bundled offline map (OpenStreetMap data, ODbL; see docs/MAP_DATA.md)
    "map/uom-basemap.json": "application/json; charset=utf-8",
}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}

HEARTBEAT_FRESH_SECONDS = 15
MAX_BODY_BYTES = 16 * 1024
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
MAP_DIR = "map"
MAP_CONFIG = "basemap.json"
_BASEMAP_IMAGE_RE = re.compile(r"^[A-Za-z0-9_.\-]+\.(png|jpe?g|webp)$", re.IGNORECASE)

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
    "connect-src 'self'; media-src 'self' blob:; worker-src 'self'; manifest-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

VERIFICATION = [
    {"item": "Report storage, validation and relay rules", "status": "unit-tested"},
    {"item": "A -> B -> C relay over real Reticulum/LXMF", "status": "localhost simulation only; 42/42 runs passed after reliability fixes"},
    {"item": "Offline use on a MacBook (Wi-Fi off, localhost)", "status": "manually tested by the team"},
    {"item": "iPhone Safari as a browser client of a laptop node (report, map, routing, QR import)", "status": "manually tested by the team on one iPhone"},
    {"item": "Relay between separate physical devices", "status": "not verified"},
    {"item": "Android / Windows", "status": "not tested"},
]


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class WebApp:
    """Request-independent application logic (also used directly by tests)."""

    def __init__(self, node_dir: str | Path, *, clock=time.time):
        self.node_dir = Path(node_dir)
        self.label = load_label(self.node_dir)
        self.clock = clock
        self.store = ReportStore(db_path(self.node_dir))
        # No transport: this process only stores. reset_inflight=False so the
        # running relay process's in-flight sends are left alone.
        self.relay = RelayNode(self.label, self.store, None, clock=clock, reset_inflight=False)

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ #
    # Status
    # ------------------------------------------------------------------ #
    def status(self) -> dict:
        now = self.clock()
        runtime = read_runtime(self.node_dir)
        process: dict = {"state": "not_running", "heartbeat_age_s": None, "lxmf_address": None,
                         "announce_interval": None, "started_at": None}
        if runtime and isinstance(runtime.get("heartbeat_at"), (int, float)):
            age = max(0.0, now - float(runtime["heartbeat_at"]))
            process.update(
                state="running" if age <= HEARTBEAT_FRESH_SECONDS else "not_running",
                heartbeat_age_s=round(age, 1),
                lxmf_address=runtime.get("lxmf_address"),
                announce_interval=runtime.get("announce_interval"),
                started_at=runtime.get("started_at"),
            )

        interval = process["announce_interval"]
        recent_window = max(90, int(3 * interval)) if isinstance(interval, (int, float)) else 300
        peers = []
        for peer_hash, label, last_seen in self.store.list_peers():
            age = max(0, int(now - last_seen))
            peers.append({"hash": peer_hash, "label": label, "last_seen": last_seen,
                          "age_s": age, "recent": age <= recent_window})

        reports = self.store.list_active(now=now)
        by_category = {c: 0 for c in CATEGORIES}
        for r in reports:
            by_category[r.category] += 1

        counts = {DELIVERED: 0, INFLIGHT: 0, FAILED: 0, RECEIVED: 0}
        for row in self.store.list_deliveries(now=now):
            if row["status"] in counts:
                counts[row["status"]] += 1

        return {
            "node": {"label": self.label, "version": __version__},
            "server_time": int(now),
            "relay_process": process,
            "interfaces": self.interfaces(),
            "peers": {"heard_total": len(peers),
                      "heard_recently": sum(p["recent"] for p in peers),
                      "recent_window_s": recent_window,
                      "list": peers},
            "reports": {"active": len(reports), "by_category": by_category},
            "deliveries": {"acknowledged": counts[DELIVERED], "in_flight": counts[INFLIGHT],
                           "failed_retrying": counts[FAILED], "received_from_peer": counts[RECEIVED]},
            "verification": VERIFICATION,
            "limits": {"max_text_chars": MAX_TEXT_CHARS, "min_ttl_seconds": MIN_TTL_SECONDS,
                       "max_ttl_seconds": MAX_TTL_SECONDS},
            "disclaimer": DISCLAIMER,
        }

    def interfaces(self) -> dict:
        """Interfaces configured in reticulum/config. Not proof of a live link."""
        listen, connect = [], []
        try:
            text = (self.node_dir / "reticulum" / "config").read_text(encoding="utf-8")
        except OSError:
            return {"listen": [], "connect": [], "configured": False}
        listen_ip = target_host = None
        for raw in text.splitlines():
            line = raw.strip()
            key, sep, value = line.partition("=")
            if not sep:
                continue
            key, value = key.strip(), value.strip()
            if key == "listen_ip":
                listen_ip = value
            elif key == "listen_port" and listen_ip is not None:
                listen.append(f"{listen_ip}:{value}")
                listen_ip = None
            elif key == "target_host":
                target_host = value
            elif key == "target_port" and target_host is not None:
                connect.append(f"{target_host}:{value}")
                target_host = None
        return {"listen": listen, "connect": connect, "configured": True}

    # ------------------------------------------------------------------ #
    # Reports
    # ------------------------------------------------------------------ #
    def report_view(self, report: Report, deliveries: list[dict]) -> dict:
        d = report.to_dict()
        d.update(
            origin=report.origin,
            created_here=report.origin == self.label,
            relay_hops=len(report.hop_trail) - 1,
            verified=False,  # reports are never verified; content is a community claim
            deliveries=[
                {k: row[k] for k in ("peer_hash", "peer_label", "status", "attempts", "updated_at")}
                for row in deliveries
            ],
        )
        return d

    def list_reports(self) -> dict:
        now = self.clock()
        by_report: dict[str, list[dict]] = {}
        for row in self.store.list_deliveries(now=now):
            by_report.setdefault(row["report_id"], []).append(row)
        reports = [self.report_view(r, by_report.get(r.id, [])) for r in self.store.list_active(now=now)]
        return {"node": self.label, "server_time": int(now), "reports": reports,
                "disclaimer": DISCLAIMER}

    def get_report(self, report_id: str) -> dict:
        report = self.store.get_report(report_id)
        if report is None or report.is_expired(self.clock()):
            raise ApiError(404, "report not found (it may have expired)")
        rows = [r for r in self.store.list_deliveries(now=self.clock()) if r["report_id"] == report_id]
        return self.report_view(report, rows)

    def create_report(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "request body must be a JSON object")
        unknown = set(body) - {"category", "text", "lat", "lon", "ttl_seconds"}
        if unknown:
            raise ApiError(400, f"unknown field(s): {sorted(unknown)}")
        category = body.get("category")
        text = body.get("text")
        if not isinstance(category, str) or not isinstance(text, str):
            raise ApiError(400, "category and text are required strings")
        ttl = body.get("ttl_seconds", DEFAULT_TTL_SECONDS)
        if isinstance(ttl, bool) or not isinstance(ttl, int):
            raise ApiError(400, "ttl_seconds must be an integer")
        if not MIN_TTL_SECONDS <= ttl <= MAX_TTL_SECONDS:
            raise ApiError(400, f"ttl_seconds must be between {MIN_TTL_SECONDS} and {MAX_TTL_SECONDS}")
        try:
            report = self.relay.create_report(
                category, text, lat=body.get("lat"), lon=body.get("lon"), ttl_seconds=ttl
            )
        except ValidationError as exc:
            raise ApiError(400, str(exc)) from exc
        return self.report_view(report, [])

    def import_payload(self, body: dict) -> tuple[int, dict]:
        """Ingest a report received out of band (QR code, pasted text, file)."""
        if not isinstance(body, dict) or not isinstance(body.get("payload"), str):
            raise ApiError(400, 'expected {"payload": "<report JSON text>"}')
        raw = body["payload"].strip().encode("utf-8")
        if len(raw) > MAX_ENCODED_BYTES:
            raise ApiError(400, f"payload larger than {MAX_ENCODED_BYTES} bytes")
        result = self.relay.receive(raw, None)
        out = {"status": result.status, "reason": result.reason,
               "report": self.report_view(result.report, []) if result.report else None}
        return (200 if result.committed else 422), out

    def report_qr_svg(self, report_id: str) -> str:
        report = self.store.get_report(report_id)
        if report is None or report.is_expired(self.clock()):
            raise ApiError(404, "report not found (it may have expired)")
        return payload_svg(report.to_bytes(), title=f"DarkLink {report.category} report {report.id}")

    def report_payload(self, report_id: str) -> str:
        report = self.store.get_report(report_id)
        if report is None or report.is_expired(self.clock()):
            raise ApiError(404, "report not found (it may have expired)")
        return report.to_bytes().decode("utf-8")

    # ------------------------------------------------------------------ #
    # Offline map
    # ------------------------------------------------------------------ #
    def basemap(self) -> tuple[dict | None, Path | None, str]:
        """Optional operator-supplied basemap in <node_dir>/map/basemap.json.

        Returns (public config, image path, problem). Problem is "" when OK or
        when no basemap is configured.
        """
        cfg_path = self.node_dir / MAP_DIR / MAP_CONFIG
        if not cfg_path.exists():
            return None, None, ""
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            image = cfg["image"]
            north, south, east, west = (float(cfg[k]) for k in ("north", "south", "east", "west"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return None, None, f"invalid {MAP_CONFIG}: {exc}"
        if not isinstance(image, str) or not _BASEMAP_IMAGE_RE.match(image):
            return None, None, "basemap image must be a .png, .jpg or .webp file name"
        if not (-85 <= south < north <= 85 and -180 <= west < east <= 180):
            return None, None, "basemap bounds are invalid (need south < north, west < east)"
        path = self.node_dir / MAP_DIR / image
        if not path.is_file():
            return None, None, f"basemap image {image} not found"
        attribution = cfg.get("attribution")
        public = {"url": "/map/basemap", "north": north, "south": south, "east": east, "west": west,
                  "attribution": attribution if isinstance(attribution, str) else ""}
        return public, path, ""

    # ------------------------------------------------------------------ #
    # Offline route guidance
    # ------------------------------------------------------------------ #
    def route(self, query: str) -> dict:
        """Walking routes from a point to an active report, avoiding reported
        hazards where possible. Everything here is unverified guidance."""
        graph = load_graph()
        if graph is None:
            raise ApiError(404, "no offline route data is installed")
        params = parse_qs(query)
        try:
            lat_s, lon_s = params["from"][0].split(",")
            start = (float(lat_s), float(lon_s))
            if not (-90 <= start[0] <= 90 and -180 <= start[1] <= 180):
                raise ValueError
        except (KeyError, ValueError, IndexError) as exc:
            raise ApiError(400, "from must be 'lat,lon'") from exc
        target_id = (params.get("to") or [""])[0]
        if not re.fullmatch(UUID_RE, target_id):
            raise ApiError(400, "to must be a report id")
        target = self.store.get_report(target_id)
        now = self.clock()
        if target is None or target.is_expired(now):
            raise ApiError(404, "report not found (it may have expired)")
        if target.lat is None:
            raise ApiError(422, "that report has no location")
        if target.category == "hazard":
            raise ApiError(422, "route guidance is offered to help and resource reports, not to hazards")
        hazards = [Hazard(r.id, r.text, r.lat, r.lon) for r in self.store.list_active(now=now)
                   if r.category == "hazard" and r.lat is not None]
        try:
            plan = plan_routes(graph, start, (target.lat, target.lon), hazards,
                               radius_m=DEFAULT_HAZARD_RADIUS_M)
        except RouteError as exc:
            raise ApiError(exc.status, exc.message) from exc
        plan["destination"].update(id=target.id, category=target.category, text=target.text)
        plan["disclaimer"] = DISCLAIMER
        return plan

    def map_config(self) -> dict:
        public, _, problem = self.basemap()
        return {"basemap": public, "problem": problem or None, "projection": "web-mercator"}


# ---------------------------------------------------------------------- #
# HTTP layer
# ---------------------------------------------------------------------- #
_ROUTES_GET = [
    (re.compile(r"^/api/status$"), "status"),
    (re.compile(r"^/api/reports$"), "reports"),
    (re.compile(rf"^/api/reports/({UUID_RE})$"), "report"),
    (re.compile(rf"^/api/reports/({UUID_RE})/qr\.svg$"), "qr"),
    (re.compile(rf"^/api/reports/({UUID_RE})/payload$"), "payload"),
    (re.compile(r"^/api/map$"), "map"),
    (re.compile(r"^/api/route$"), "route"),
]


def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"GoingDark/{__version__}"
        sys_version = ""

        def log_message(self, fmt, *args):  # route to logging instead of stderr
            log.info("%s %s", self.address_string(), fmt % args)

        # ---------------------------------------------------------- #
        def _send(self, status: int, body: bytes, content_type: str, *, cache: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data) -> None:
            self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": message})

        # ---------------------------------------------------------- #
        def do_GET(self):  # noqa: N802 — http.server API
            path = urlsplit(self.path).path
            try:
                if path in ("/", "/index.html"):
                    return self._static_file("index.html", "text/html; charset=utf-8")
                if path == "/sw.js":
                    return self._static_file("sw.js", "text/javascript; charset=utf-8")
                if path.startswith("/static/"):
                    name = path[len("/static/"):]
                    if name in STATIC_FILES:
                        return self._static_file(name, STATIC_FILES[name])
                    return self._send(404, b"not found", "text/plain; charset=utf-8")
                if path == "/map/basemap":
                    _, image, _ = app.basemap()
                    if image is None:
                        return self._send(404, b"no basemap configured", "text/plain; charset=utf-8")
                    ctype = IMAGE_TYPES.get(image.suffix.lower(), "application/octet-stream")
                    return self._send(200, image.read_bytes(), ctype, cache="no-cache")
                for pattern, name in _ROUTES_GET:
                    m = pattern.match(path)
                    if not m:
                        continue
                    if name == "status":
                        return self._json(200, app.status())
                    if name == "reports":
                        return self._json(200, app.list_reports())
                    if name == "report":
                        return self._json(200, app.get_report(m.group(1)))
                    if name == "qr":
                        svg = app.report_qr_svg(m.group(1)).encode("utf-8")
                        return self._send(200, svg, "image/svg+xml; charset=utf-8")
                    if name == "payload":
                        body = app.report_payload(m.group(1)).encode("utf-8")
                        return self._send(200, body, "text/plain; charset=utf-8")
                    if name == "map":
                        return self._json(200, app.map_config())
                    if name == "route":
                        return self._json(200, app.route(urlsplit(self.path).query))
                if path.startswith("/api/"):
                    return self._error(404, "unknown API endpoint")
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            except ApiError as exc:
                return self._error(exc.status, exc.message)
            except Exception:  # never leak a traceback to the client
                log.exception("GET %s failed", path)
                return self._error(500, "internal error")

        def do_POST(self):  # noqa: N802 — http.server API
            path = urlsplit(self.path).path
            try:
                body = self._read_json()
                if path == "/api/reports":
                    return self._json(201, app.create_report(body))
                if path == "/api/import":
                    status, out = app.import_payload(body)
                    return self._json(status, out)
                return self._error(404, "unknown API endpoint")
            except ApiError as exc:
                return self._error(exc.status, exc.message)
            except Exception:
                log.exception("POST %s failed", path)
                return self._error(500, "internal error")

        def _read_json(self):
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise ApiError(415, "Content-Type must be application/json")
            origin = self.headers.get("Origin")
            host = self.headers.get("Host")
            if origin is not None and (not host or urlsplit(origin).netloc != host):
                raise ApiError(403, "cross-origin requests are not allowed")
            try:
                length = int(self.headers.get("Content-Length") or "")
            except ValueError as exc:
                raise ApiError(411, "Content-Length required") from exc
            if length < 0 or length > MAX_BODY_BYTES:
                raise ApiError(413, f"request body larger than {MAX_BODY_BYTES} bytes")
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(400, "request body is not valid JSON") from exc

        def _static_file(self, name: str, ctype: str) -> None:
            try:
                body = (STATIC_DIR / name).read_bytes()
            except OSError:
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            # no-cache: always revalidate, so an updated UI is picked up; the
            # service worker provides the offline copy.
            return self._send(200, body, ctype, cache="no-cache")

    return Handler


class GoingDarkServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, app: WebApp):
        self.app = app
        super().__init__(address, make_handler(app))


def make_server(node_dir: str | Path, host: str = "127.0.0.1", port: int = 8080, *,
                clock=time.time) -> GoingDarkServer:
    """Create (but do not start) the HTTP server. ``port=0`` picks a free port."""
    app = WebApp(node_dir, clock=clock)
    try:
        return GoingDarkServer((host, port), app)
    except Exception:
        app.close()
        raise
