"""Seed a node with DEMO reports around the University of Manchester.

    python -m going_dark.demo --node-dir nodes/demo

Creates a handful of clearly labelled ``DEMO:`` reports (help, hazard,
resource) at real campus locations from the bundled offline map, so the map,
markers and route guidance can be shown without typing coordinates.

These are ordinary reports: if this node's relay (`run`) is connected to
peers, they are relayed like any other report until they expire (default
6 hours). Use a dedicated demo node directory.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .node import db_path, load_label
from .relay import RelayNode
from .storage import ReportStore

DEMO_TTL_SECONDS = 6 * 60 * 60

# (category, text, lat, lon). Positions are taken from the bundled
# OpenStreetMap data (building centroids / road midpoints).
DEMO_REPORTS = [
    ("resource", "DEMO: Drinking water, first aid and phone charging at the Alan Gilbert "
                 "Learning Commons", 53.46482, -2.23325),
    ("resource", "DEMO: Warm shelter with blankets at the Students' Union", 53.46438, -2.23236),
    ("help", "DEMO: 3 students need help leaving the Kilburn Building, one with a leg injury",
     53.46760, -2.23384),
    ("hazard", "DEMO: Oxford Road blocked by debris near Booth Street East, do not walk this way",
     53.46905, -2.23610),
    ("hazard", "DEMO: Gas smell reported at the north entrance of Whitworth Park", 53.46000, -2.23050),
]

# A start point for the demo route (Oxford Road station forecourt).
DEMO_START = (53.47410, -2.24230)


def seed(node_dir: Path, ttl_seconds: int = DEMO_TTL_SECONDS) -> list[str]:
    label = load_label(node_dir)
    store = ReportStore(db_path(node_dir))
    try:
        node = RelayNode(label, store, None, reset_inflight=False)
        return [node.create_report(cat, text, lat=lat, lon=lon, ttl_seconds=ttl_seconds).id
                for cat, text, lat, lon in DEMO_REPORTS]
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node-dir", required=True)
    p.add_argument("--ttl", type=int, default=DEMO_TTL_SECONDS, help="lifetime in seconds (default 6 h)")
    args = p.parse_args(argv)
    ids = seed(Path(args.node_dir), args.ttl)
    for (cat, text, _lat, _lon), rid in zip(DEMO_REPORTS, ids):
        print(f"{cat:8} {rid}  {text}")
    print(f"\nDemo route start (Oxford Road station): {DEMO_START[0]},{DEMO_START[1]}")
    print("These are real reports on this node and are relayed if its relay is running.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
