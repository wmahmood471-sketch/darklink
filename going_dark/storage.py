"""SQLite storage for reports, known peers and per-peer delivery state.

* Duplicate prevention: ``reports.id`` is the primary key; inserting a report
  that already exists is a no-op that returns ``False``.
* Expiration: expired reports are never accepted, never listed, never
  forwarded, and are physically removed by :meth:`ReportStore.purge_expired`.
* Store-and-forward: the ``deliveries`` table records, per report and peer,
  whether the report was received from that peer, is in flight, was delivered
  or failed. It survives process restarts, so a relay that was switched off
  resumes forwarding when it comes back.
* Conflicts: a report reusing a stored id with different immutable content
  (anything except ``hop_trail``) raises :class:`ReportConflict` and changes
  nothing; it is neither stored nor treated as a duplicate.
* Migrations: ``PRAGMA user_version`` records the schema version. Databases
  from before application ACKs (version 0) had ``delivered`` rows set on a
  bare LXMF delivery proof; migration 1 turns those back into retryable
  ``failed`` rows exactly once.

The store is safe to share between threads (one connection guarded by a lock)
and between processes on the same machine (SQLite WAL + busy timeout), which
is how the CLI adds reports to a running node.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .report import MAX_HOPS, Report, ValidationError, sort_reports

log = logging.getLogger(__name__)

# Delivery states
RECEIVED = "received"    # we got the report from this peer: never send it back
INFLIGHT = "inflight"    # handed to the transport, awaiting result
DELIVERED = "delivered"  # peer ACKed that it committed the report to its store
FAILED = "failed"        # transport gave up; eligible for retry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id            TEXT PRIMARY KEY,
    category      TEXT    NOT NULL,
    text          TEXT    NOT NULL,
    lat           REAL,
    lon           REAL,
    created_at    INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL,
    hop_trail     TEXT    NOT NULL,
    stored_at     INTEGER NOT NULL,
    received_from TEXT
);
CREATE INDEX IF NOT EXISTS reports_expires ON reports (expires_at);

CREATE TABLE IF NOT EXISTS peers (
    peer_hash  TEXT PRIMARY KEY,
    label      TEXT    NOT NULL,
    last_seen  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS deliveries (
    report_id  TEXT    NOT NULL REFERENCES reports (id) ON DELETE CASCADE,
    peer_hash  TEXT    NOT NULL,
    status     TEXT    NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (report_id, peer_hash)
);
"""

# Bump when adding a migration to _migrate().
SCHEMA_VERSION = 1


class ReportConflict(ValidationError):
    """A report reuses an existing id but differs in immutable content."""


class ReportStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Autocommit mode + explicit write transactions (see _tx). Reads then
        # always see the latest committed data, including rows written by
        # another process (e.g. the CLI adding a report to a running node).
        mode = {"autocommit": True} if sys.version_info >= (3, 12) else {"isolation_level": None}
        self._db = sqlite3.connect(self.path, timeout=10, check_same_thread=False, **mode)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode = WAL")
            with self._tx():
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                fresh = self._db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reports'"
                ).fetchone() is None
                for stmt in filter(str.strip, _SCHEMA.split(";")):
                    self._db.execute(stmt)
                if not fresh:
                    self._migrate(version)
                # PRAGMA user_version is part of this transaction, so a crash
                # mid-migration leaves the old version and it simply reruns.
                self._db.execute(f"PRAGMA user_version = {max(version, SCHEMA_VERSION)}")

    def schema_version(self) -> int:
        with self._lock:
            return self._db.execute("PRAGMA user_version").fetchone()[0]

    def _migrate(self, version: int) -> None:
        """Upgrade an existing database from ``version``. Runs inside _tx."""
        if version < 1:
            # Pre-ACK databases marked a report "delivered" on a transport-level
            # LXMF proof, even when the receiver rejected it or failed to store
            # it. Those rows cannot be trusted: make them retryable with a fresh
            # attempt budget. A retry to a peer that does have the report is a
            # harmless duplicate that the peer simply re-ACKs.
            cur = self._db.execute(
                "UPDATE deliveries SET status = ?, attempts = 0 WHERE status = ?",
                (FAILED, DELIVERED),
            )
            if cur.rowcount:
                log.info("migration 1: %d legacy delivered row(s) made retryable", cur.rowcount)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            else:
                self._db.execute("COMMIT")

    # ------------------------------------------------------------------ #
    # Reports
    # ------------------------------------------------------------------ #
    def add_report(
        self,
        report: Report,
        *,
        received_from: str | None = None,
        now: float | None = None,
    ) -> bool:
        """Store ``report``. Returns ``True`` if new, ``False`` if duplicate.

        Raises :class:`ValidationError` if the report has already expired, and
        :class:`ReportConflict` (storing nothing, recording no delivery) if a
        report with the same id but different immutable content is stored.
        Only ``hop_trail`` may differ between copies of the same report.
        If ``received_from`` is given, the report is marked as received from
        that peer so it is never echoed back.
        """
        now_i = int(time.time() if now is None else now)
        if report.is_expired(now_i):
            raise ValidationError("report has expired")
        with self._tx():
            row = self._db.execute("SELECT * FROM reports WHERE id = ?", (report.id,)).fetchone()
            if row is not None and not same_content(_row_to_report(row), report):
                raise ReportConflict(f"report id {report.id} already stored with different content")
            cur = self._db.execute(
                "INSERT OR IGNORE INTO reports (id, category, text, lat, lon, created_at,"
                " expires_at, hop_trail, stored_at, received_from)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    report.id,
                    report.category,
                    report.text,
                    report.lat,
                    report.lon,
                    report.created_at,
                    report.expires_at,
                    json.dumps(list(report.hop_trail)),
                    now_i,
                    received_from,
                ),
            )
            inserted = cur.rowcount == 1
            if received_from is not None:
                # Even for duplicates: this peer evidently has it already.
                self._set_delivery(report.id, received_from, RECEIVED, now_i)
            return inserted

    def has_report(self, report_id: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT 1 FROM reports WHERE id = ?", (report_id,)).fetchone()
            return row is not None

    def get_report(self, report_id: str) -> Report | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        return _row_to_report(row) if row else None

    def list_active(self, now: float | None = None) -> list[Report]:
        """Unexpired reports, Help/Hazard first then Resource, newest first."""
        now_i = int(time.time() if now is None else now)
        with self._lock:
            rows = self._db.execute("SELECT * FROM reports WHERE expires_at > ?", (now_i,)).fetchall()
        return sort_reports(_row_to_report(r) for r in rows)

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM reports").fetchone()[0]

    def purge_expired(self, now: float | None = None) -> int:
        """Delete expired reports (and their delivery rows). Returns count."""
        now_i = int(time.time() if now is None else now)
        with self._tx():
            cur = self._db.execute("DELETE FROM reports WHERE expires_at <= ?", (now_i,))
            return cur.rowcount

    # ------------------------------------------------------------------ #
    # Peers
    # ------------------------------------------------------------------ #
    def upsert_peer(self, peer_hash: str, label: str, now: float | None = None) -> bool:
        """Record a peer sighting. Returns ``True`` if the peer is new."""
        now_i = int(time.time() if now is None else now)
        with self._tx():
            existed = self._db.execute(
                "SELECT 1 FROM peers WHERE peer_hash = ?", (peer_hash,)
            ).fetchone()
            self._db.execute(
                "INSERT INTO peers (peer_hash, label, last_seen) VALUES (?, ?, ?)"
                " ON CONFLICT (peer_hash) DO UPDATE SET label = excluded.label,"
                " last_seen = excluded.last_seen",
                (peer_hash, label, now_i),
            )
            return existed is None

    def list_peers(self) -> list[tuple[str, str, int]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT peer_hash, label, last_seen FROM peers ORDER BY last_seen DESC"
            ).fetchall()
        return [(r["peer_hash"], r["label"], r["last_seen"]) for r in rows]

    def peer_label(self, peer_hash: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT label FROM peers WHERE peer_hash = ?", (peer_hash,)
            ).fetchone()
        return row["label"] if row else None

    # ------------------------------------------------------------------ #
    # Deliveries (store-and-forward bookkeeping)
    # ------------------------------------------------------------------ #
    def pending_for_peer(
        self,
        peer_hash: str,
        peer_label: str,
        *,
        max_attempts: int = 10,
        now: float | None = None,
    ) -> list[Report]:
        """Reports that should be forwarded to this peer, highest priority first.

        Excludes reports that are expired, already received from / in flight to /
        delivered to this peer, that already passed through a node with this
        peer's label, that hit the hop limit, or that exhausted their attempts.
        """
        now_i = int(time.time() if now is None else now)
        with self._lock:
            rows = self._db.execute(
                "SELECT r.* FROM reports r"
                " LEFT JOIN deliveries d ON d.report_id = r.id AND d.peer_hash = ?"
                " WHERE r.expires_at > ?"
                "   AND (d.status IS NULL OR (d.status = ? AND d.attempts < ?))",
                (peer_hash, now_i, FAILED, max_attempts),
            ).fetchall()
        out = []
        for row in rows:
            report = _row_to_report(row)
            if peer_label in report.hop_trail or len(report.hop_trail) >= MAX_HOPS:
                continue
            out.append(report)
        return sort_reports(out)

    def mark_delivery(self, report_id: str, peer_hash: str, status: str, now: float | None = None) -> None:
        now_i = int(time.time() if now is None else now)
        with self._tx():
            if not self._db.execute("SELECT 1 FROM reports WHERE id = ?", (report_id,)).fetchone():
                return  # report purged meanwhile
            self._set_delivery(report_id, peer_hash, status, now_i)

    def delivery_status(self, report_id: str, peer_hash: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT status FROM deliveries WHERE report_id = ? AND peer_hash = ?",
                (report_id, peer_hash),
            ).fetchone()
        return row["status"] if row else None

    def list_deliveries(self, now: float | None = None) -> list[dict]:
        """Read-only view of delivery rows for unexpired reports (for the UI).

        Each row: report_id, peer_hash, peer_label (None if unknown), status,
        attempts, updated_at. ``delivered`` means the peer sent a signed
        application ACK after committing the report; nothing else does.
        """
        now_i = int(time.time() if now is None else now)
        with self._lock:
            rows = self._db.execute(
                "SELECT d.report_id, d.peer_hash, p.label AS peer_label, d.status,"
                " d.attempts, d.updated_at"
                " FROM deliveries d JOIN reports r ON r.id = d.report_id"
                " LEFT JOIN peers p ON p.peer_hash = d.peer_hash"
                " WHERE r.expires_at > ? ORDER BY d.updated_at DESC",
                (now_i,),
            ).fetchall()
        return [dict(r) for r in rows]

    def reset_inflight(self) -> int:
        """Call at startup: sends interrupted by a crash/restart become retryable."""
        with self._tx():
            cur = self._db.execute(
                "UPDATE deliveries SET status = ? WHERE status = ?", (FAILED, INFLIGHT)
            )
            return cur.rowcount

    def reset_failed(self, peer_hash: str) -> int:
        """Give failed deliveries to ``peer_hash`` a fresh attempt budget."""
        with self._tx():
            cur = self._db.execute(
                "UPDATE deliveries SET attempts = 0 WHERE peer_hash = ? AND status = ?",
                (peer_hash, FAILED),
            )
            return cur.rowcount

    def _set_delivery(self, report_id: str, peer_hash: str, status: str, now_i: int) -> None:
        bump = 1 if status == INFLIGHT else 0
        self._db.execute(
            "INSERT INTO deliveries (report_id, peer_hash, status, attempts, updated_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (report_id, peer_hash) DO UPDATE SET"
            "   status = CASE WHEN deliveries.status IN (?, ?) THEN deliveries.status"
            "                 ELSE excluded.status END,"
            "   attempts = deliveries.attempts + ?,"
            "   updated_at = excluded.updated_at",
            (report_id, peer_hash, status, bump, now_i, RECEIVED, DELIVERED, bump),
        )


def same_content(a: Report, b: Report) -> bool:
    """True if ``a`` and ``b`` agree on every immutable field (all but hop_trail)."""
    return (a.id, a.v, a.category, a.text, a.lat, a.lon, a.created_at, a.expires_at) == (
        b.id, b.v, b.category, b.text, b.lat, b.lon, b.created_at, b.expires_at
    )


def _row_to_report(row: sqlite3.Row) -> Report:
    return Report(
        id=row["id"],
        category=row["category"],
        text=row["text"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        hop_trail=tuple(json.loads(row["hop_trail"])),
        lat=row["lat"],
        lon=row["lon"],
    )
