"""Command-line DarkLink node (Python package: going_dark).

    python -m going_dark init   --node-dir DIR --label B --listen 127.0.0.1:4242
    python -m going_dark init   --node-dir DIR --label A --connect 127.0.0.1:4242
    python -m going_dark run    --node-dir DIR
    python -m going_dark report --node-dir DIR --category help --text "..."
    python -m going_dark list   --node-dir DIR [--json]
    python -m going_dark peers  --node-dir DIR
    python -m going_dark serve  --node-dir DIR [--host 127.0.0.1] [--port 8080]

``report``/``list``/``peers``/``serve`` only touch the node's SQLite database, so they
work whether or not the node is running; a running node forwards new reports
on its next flush (about once per second).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

from .report import DEFAULT_TTL_SECONDS, Report, ValidationError, validate_label
from .rns_config import Endpoint, NodeNetConfig, write_config
from .storage import ReportStore

DB_NAME = "reports.sqlite3"
NODE_FILE = "node.json"
RUNTIME_FILE = "runtime.json"
HEARTBEAT_INTERVAL = 5.0

DISCLAIMER = (
    "Reports are unverified community information. Delivery is NOT guaranteed. "
    "Do not rely on this prototype for safety-critical decisions."
)


def db_path(node_dir: Path) -> Path:
    return Path(node_dir) / DB_NAME


def write_runtime(node_dir: Path, info: dict) -> None:
    """Atomically write the relay process heartbeat file (``runtime.json``).

    The web UI uses it to tell whether the relay process is actually running.
    It says nothing about whether any peer is reachable.
    """
    path = Path(node_dir) / RUNTIME_FILE
    tmp = path.with_name(f".{RUNTIME_FILE}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(info), encoding="utf-8")
    os.replace(tmp, path)


def read_runtime(node_dir: Path) -> dict | None:
    try:
        data = json.loads((Path(node_dir) / RUNTIME_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_label(node_dir: Path) -> str:
    path = Path(node_dir) / NODE_FILE
    if not path.exists():
        raise SystemExit(f"{node_dir} is not an initialised node (run `init` first)")
    return json.loads(path.read_text(encoding="utf-8"))["label"]


# ---------------------------------------------------------------------- #
# Commands
# ---------------------------------------------------------------------- #
def cmd_init(args) -> int:
    node_dir = Path(args.node_dir)
    validate_label(args.label)
    cfg = NodeNetConfig(
        listen=Endpoint.parse(args.listen) if args.listen else None,
        connect=[Endpoint.parse(c) for c in args.connect or []],
        enable_transport=args.enable_transport,
        loglevel=args.rns_loglevel,
    )
    node_dir.mkdir(parents=True, exist_ok=True)
    write_config(node_dir / "reticulum", cfg)
    (node_dir / NODE_FILE).write_text(json.dumps({"label": args.label}), encoding="utf-8")
    ReportStore(db_path(node_dir)).close()
    print(f"initialised node {args.label!r} in {node_dir}")
    return 0


def cmd_report(args) -> int:
    node_dir = Path(args.node_dir)
    label = load_label(node_dir)
    if (args.lat is None) != (args.lon is None):
        raise SystemExit("--lat and --lon must be given together")
    try:
        report = Report.create(
            args.category, args.text, label, lat=args.lat, lon=args.lon, ttl_seconds=args.ttl
        )
    except ValidationError as exc:
        print(f"invalid report: {exc}", file=sys.stderr)
        return 2
    store = ReportStore(db_path(node_dir))
    try:
        store.add_report(report)
    finally:
        store.close()
    print(report.id)
    return 0


def cmd_list(args) -> int:
    store = ReportStore(db_path(Path(args.node_dir)))
    try:
        reports = store.list_active()
    finally:
        store.close()
    if args.json:
        print(json.dumps([r.to_dict() for r in reports], indent=2))
        return 0
    print(DISCLAIMER)
    if not reports:
        print("(no active reports)")
    for r in reports:
        where = f" @ {r.lat:.5f},{r.lon:.5f}" if r.lat is not None else ""
        created = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(r.created_at))
        expires = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(r.expires_at))
        print(f"[{r.category.upper():8}] {r.text}{where}")
        print(f"           id={r.id} created={created} expires={expires}")
        print(f"           hops: {' -> '.join(r.hop_trail)}")
    return 0


def cmd_peers(args) -> int:
    store = ReportStore(db_path(Path(args.node_dir)))
    try:
        for peer_hash, label, last_seen in store.list_peers():
            seen = time.strftime("%H:%M:%S", time.localtime(last_seen))
            print(f"{label:16} {peer_hash}  last seen {seen}")
    finally:
        store.close()
    return 0


def warn_outdated_config(node_dir: Path) -> bool:
    """Warn if the node's Reticulum config predates the ``[stamps]`` section.

    Such a node needs minutes of proof-of-work before its first announce and
    rejects announces from up-to-date nodes. Returns True if it warned."""
    try:
        text = (Path(node_dir) / "reticulum" / "config").read_text(encoding="utf-8")
    except OSError:
        return False
    if "[stamps]" in text:
        return False
    print(f"WARNING: {node_dir}/reticulum/config was written by an older Going Dark version "
          "(no [stamps] section). This node may take minutes to become discoverable and "
          "will not hear up-to-date nodes. Re-run `init` with the same --label/--listen/"
          "--connect options; that rewrites only the Reticulum config and keeps the "
          "identity and reports.", file=sys.stderr, flush=True)
    return True


def cmd_run(args) -> int:  # pragma: no cover — needs RNS; exercised by the integration test
    from .lxmf_transport import LxmfTransport
    from .relay import RelayNode

    node_dir = Path(args.node_dir)
    label = load_label(node_dir)
    warn_outdated_config(node_dir)
    store = ReportStore(db_path(node_dir))
    transport = LxmfTransport(label, node_dir)
    node = RelayNode(label, store, transport)
    transport.on_message = node.receive
    transport.on_peer = node.peer_seen

    logging.getLogger(__name__).info("node %s running, LXMF address %s", label, transport.address)
    print(f"[{label}] running; LXMF address {transport.address}", flush=True)

    # A peer is "fresh" if heard within ~3 announce intervals; one that was
    # not gets an announce back before it is offered reports.
    transport.peer_fresh_seconds = max(90.0, 3 * args.announce_interval)
    transport.poll_interfaces()  # record which interfaces are up before the startup announce
    transport.announce()
    next_announce = time.monotonic() + args.announce_interval
    next_purge = time.monotonic()
    next_heartbeat = time.monotonic()
    runtime = {
        "pid": os.getpid(),
        "label": label,
        "lxmf_address": transport.address,
        "announce_interval": args.announce_interval,
        "started_at": int(time.time()),
    }
    while True:
        now = time.monotonic()
        if now >= next_heartbeat:
            try:
                write_runtime(node_dir, {**runtime, "heartbeat_at": time.time()})
            except OSError:
                logging.getLogger(__name__).exception("could not write heartbeat file")
            next_heartbeat = now + HEARTBEAT_INTERVAL
        if now >= next_purge:
            node.purge_expired()
            next_purge = now + 60
        if now >= next_announce:
            transport.announce()
            next_announce = now + args.announce_interval
        transport.poll_interfaces()  # announce on links that (re)connected since the last tick
        transport.retry_held()  # verify messages whose sender's identity has since arrived
        node.flush()
        time.sleep(1)


# ---------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="going_dark", description="DarkLink node: offline emergency reports over Reticulum/LXMF")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create a node directory and Reticulum config")
    s.add_argument("--node-dir", required=True)
    s.add_argument("--label", required=True, help="short node name, e.g. A")
    s.add_argument("--listen", help="HOST:PORT for a TCPServerInterface")
    s.add_argument("--connect", action="append", help="HOST:PORT of a peer's TCP server (repeatable)")
    s.add_argument("--enable-transport", action="store_true",
                   help="let Reticulum itself route packets (off by default; see README)")
    s.add_argument("--rns-loglevel", type=int, default=3)
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("run", help="run the node (Reticulum + LXMF)")
    s.add_argument("--node-dir", required=True)
    s.add_argument("--announce-interval", type=float, default=30.0, help="seconds between announces")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("report", help="create a new emergency report on this node")
    s.add_argument("--node-dir", required=True)
    s.add_argument("--category", required=True, choices=["help", "hazard", "resource"])
    s.add_argument("--text", required=True)
    s.add_argument("--lat", type=float)
    s.add_argument("--lon", type=float)
    s.add_argument("--ttl", type=int, default=DEFAULT_TTL_SECONDS, help="lifetime in seconds")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("list", help="list active reports stored on this node")
    s.add_argument("--node-dir", required=True)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("peers", help="list peers this node has heard")
    s.add_argument("--node-dir", required=True)
    s.set_defaults(func=cmd_peers)

    s = sub.add_parser("serve", help="serve the offline web interface for this node")
    s.add_argument("--node-dir", required=True)
    s.add_argument("--host", default="127.0.0.1",
                   help="address to listen on (default 127.0.0.1; use 0.0.0.0 to share on a hotspot)")
    s.add_argument("--port", type=int, default=8080)
    s.set_defaults(func=cmd_serve)
    return p


def cmd_serve(args) -> int:  # pragma: no cover — blocking server loop; covered via web.make_server
    from .web import make_server

    node_dir = Path(args.node_dir)
    load_label(node_dir)  # fail early on an uninitialised node
    server = make_server(node_dir, args.host, args.port)
    host, port = server.server_address[:2]
    print(f"DarkLink web interface: http://{host}:{port}/", flush=True)
    print(DISCLAIMER, flush=True)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: listening beyond this computer. Anyone on the same network can read and "
              "create reports; there is no login.", flush=True)
    print("Run `python -m going_dark run` separately to relay reports to peers.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.app.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        return args.func(args)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
