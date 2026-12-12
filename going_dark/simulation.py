"""LOCALHOST SIMULATION of A -> B -> C store-and-forward relaying.

    python -m going_dark.simulation [--work-dir sim] [--port 42420]

THIS IS A SIMULATION. Three independent OS processes, each with its own
Reticulum instance, identity, LXMF router and SQLite database, talk over TCP
on 127.0.0.1 of ONE computer. It exercises the real Reticulum/LXMF stack and
the real relay code, but it is NOT a verification of device-to-device radio,
Wi-Fi hotspot, Bluetooth or LoRa communication between physical devices.

Topology (Reticulum transport disabled on every node, so Reticulum cannot
route A <-> C by itself; only B's application-level relay can carry data):

    A (TCP client) ---> B (TCP server 127.0.0.1:PORT) <--- C (TCP client)

Scenario:
  1. Start B and A.  Create a HELP report on A.  Wait until B stores it.
  2. Stop A completely (A is now offline for the rest of the run).
  3. Restart B (proves the report persisted in B's SQLite store).
  4. Start C, which has never been in contact with A.
  5. Wait until C stores the report; check hop trail == [A, B, C].
  6. Wait a few more announce cycles; check C still holds exactly 1 copy.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .node import db_path
from .storage import DELIVERED, ReportStore

BANNER = "*** LOCALHOST SIMULATION — not physical device verification ***"
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _python_cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", "going_dark", *args]


def _env() -> dict[str, str]:
    """Make ``python -m going_dark`` importable in child processes."""
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(_REPO_ROOT), env.get("PYTHONPATH")]))
    # Node output goes to a log file. Without this it is block-buffered and
    # lost when the node is stopped with SIGTERM, leaving the logs empty.
    env["PYTHONUNBUFFERED"] = "1"
    return env


@dataclass
class SimResult:
    report_id: str = ""
    hop_trail: list[str] = field(default_factory=list)
    copies_on_c: int = 0
    a_marked_delivered_to_b: bool = False
    steps: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (
            self.hop_trail == ["A", "B", "C"]
            and self.copies_on_c == 1
            and self.a_marked_delivered_to_b
        )


class _Proc:
    def __init__(self, label: str, node_dir: Path, announce_interval: float, log_dir: Path):
        self.label = label
        self.node_dir = node_dir
        self.announce_interval = announce_interval
        self.log_path = log_dir / f"node_{label.lower()}.log"
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        log = open(self.log_path, "ab")
        self.proc = subprocess.Popen(
            _python_cmd("-v", "run", "--node-dir", str(self.node_dir),
                        "--announce-interval", str(self.announce_interval)),
            stdout=log,
            stderr=subprocess.STDOUT,
            env=_env(),
        )
        log.close()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.proc = None

    def assert_alive(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            raise RuntimeError(f"node {self.label} exited; see {self.log_path}")


def _init(node_dir: Path, label: str, *, listen: str | None = None, connect: str | None = None,
          rns_loglevel: int = 3) -> None:
    cmd = _python_cmd("init", "--node-dir", str(node_dir), "--label", label,
                      "--rns-loglevel", str(rns_loglevel))
    if listen:
        cmd += ["--listen", listen]
    if connect:
        cmd += ["--connect", connect]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, env=_env())


def _wait_for(predicate, timeout: float, what: str, procs: list[_Proc]) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for p in procs:
            p.assert_alive()
        if predicate():
            return
        time.sleep(0.5)
    raise TimeoutError(f"timed out after {timeout:.0f}s waiting for: {what}")


def _store_has(node_dir: Path, report_id: str) -> bool:
    store = ReportStore(db_path(node_dir))
    try:
        return store.has_report(report_id)
    finally:
        store.close()


def run_simulation(work_dir: Path, port: int = 42420, *, announce_interval: float = 3.0,
                   timeout: float = 90.0, verbose: bool = True, rns_loglevel: int = 3) -> SimResult:
    def say(msg: str) -> None:
        result.steps.append(msg)
        if verbose:
            print(msg, flush=True)

    result = SimResult()
    work_dir = Path(work_dir)
    # Never delete anything: the work dir must be a fresh path. mkdir() without
    # exist_ok is the exclusive creation step and raises FileExistsError.
    work_dir.mkdir(parents=True)
    endpoint = f"127.0.0.1:{port}"
    dirs = {n: work_dir / f"node_{n.lower()}" for n in "ABC"}

    say(BANNER)
    _init(dirs["B"], "B", listen=endpoint, rns_loglevel=rns_loglevel)
    _init(dirs["A"], "A", connect=endpoint, rns_loglevel=rns_loglevel)
    _init(dirs["C"], "C", connect=endpoint, rns_loglevel=rns_loglevel)
    procs = {n: _Proc(n, dirs[n], announce_interval, work_dir) for n in "ABC"}

    try:
        say(f"[1] starting B (TCP server {endpoint}) and A (client)")
        procs["B"].start()
        time.sleep(2)
        procs["A"].start()

        out = subprocess.run(
            _python_cmd("report", "--node-dir", str(dirs["A"]),
                        "--category", "help", "--text", "SIMULATION: 2 people trapped, need water"),
            check=True, capture_output=True, text=True, env=_env(),
        )
        result.report_id = out.stdout.strip()
        say(f"    created HELP report {result.report_id} on A")

        _wait_for(lambda: _store_has(dirs["B"], result.report_id), timeout, "B to store the report",
                  [procs["A"], procs["B"]])
        say("    B stored the report")

        def a_delivered() -> bool:
            store = ReportStore(db_path(dirs["A"]))
            try:
                # B is the only node A can hear (transport disabled everywhere).
                return any(store.delivery_status(result.report_id, h) == DELIVERED
                           for h, _label, _ in store.list_peers())
            finally:
                store.close()

        _wait_for(a_delivered, timeout, "A to receive B's application ACK", [procs["A"], procs["B"]])
        result.a_marked_delivered_to_b = True
        say("    A recorded B's signed application ACK (B committed the report)")

        say("[2] stopping A (A stays offline from now on)")
        procs["A"].stop()

        say("[3] restarting B (report must survive in B's SQLite store)")
        procs["B"].stop()
        if not _store_has(dirs["B"], result.report_id):
            raise RuntimeError("report missing from B after B stopped")
        procs["B"].start()
        time.sleep(2)

        say("[4] starting C (has never been connected to A)")
        procs["C"].start()
        _wait_for(lambda: _store_has(dirs["C"], result.report_id), timeout, "C to store the report",
                  [procs["B"], procs["C"]])

        say(f"[5] C stored the report; waiting {announce_interval * 3:.0f}s to check for duplicates")
        time.sleep(announce_interval * 3)
        store_c = ReportStore(db_path(dirs["C"]))
        try:
            report = store_c.get_report(result.report_id)
            result.hop_trail = list(report.hop_trail) if report else []
            result.copies_on_c = store_c.count()
        finally:
            store_c.close()
        say(f"    hop trail on C: {' -> '.join(result.hop_trail)}")
        say(f"    reports stored on C: {result.copies_on_c}")
    finally:
        for p in procs.values():
            p.stop()

    say(("PASS" if result.ok else "FAIL") + " (localhost simulation only)")
    say(f"node logs: {work_dir}/node_*.log")
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--work-dir", default="sim",
                   help="scratch directory; must not exist yet (it is created, never deleted)")
    p.add_argument("--port", type=int, default=42420)
    p.add_argument("--announce-interval", type=float, default=3.0)
    p.add_argument("--timeout", type=float, default=90.0)
    p.add_argument("--rns-loglevel", type=int, default=3)
    args = p.parse_args(argv)
    try:
        result = run_simulation(Path(args.work_dir), args.port, announce_interval=args.announce_interval,
                                timeout=args.timeout, rns_loglevel=args.rns_loglevel)
    except FileExistsError:
        print(f"error: --work-dir {args.work_dir} already exists; choose a fresh path "
              "(the simulation never deletes existing files)", file=sys.stderr)
        return 2
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
