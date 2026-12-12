"""Transport-agnostic store-and-forward relay logic.

``RelayNode`` owns the rules (validate, de-duplicate, append hop, persist,
forward to every known peer that does not have the report yet). It talks to
the network only through the small :class:`Transport` protocol, so the same
logic runs over Reticulum/LXMF (``lxmf_transport.py``) or over the in-memory
transport used by the unit tests.

Forwarding is application-level: a node re-sends reports it has *stored*, so
reports survive the original sender going offline and the relay restarting.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .report import DEFAULT_TTL_SECONDS, Report, ValidationError, validate_label
from .storage import DELIVERED, FAILED, INFLIGHT, ReportConflict, ReportStore, same_content

log = logging.getLogger(__name__)


class Transport(Protocol):
    def send(
        self,
        peer_hash: str,
        payload: bytes,
        on_delivered: Callable[[], None],
        on_failed: Callable[[], None],
    ) -> None:
        """Send ``payload`` to ``peer_hash``. Exactly one callback should fire
        eventually; it may fire synchronously or from another thread.

        ``on_delivered`` must only fire once the receiving node has confirmed
        that it committed the report to its store (an application-level ACK),
        not merely on a transport-level delivery proof."""


@dataclass(frozen=True)
class IngestResult:
    status: str  # "stored" | "duplicate" | "rejected"
    report: Report | None = None
    reason: str = ""

    @property
    def committed(self) -> bool:
        """True when the report is durably in the local store (newly inserted
        or already present), i.e. the sender may be told it was delivered."""
        return self.status in ("stored", "duplicate") and self.report is not None


class RelayNode:
    def __init__(
        self,
        label: str,
        store: ReportStore,
        transport: Transport | None = None,
        *,
        clock: Callable[[], float] = time.time,
        max_attempts: int = 10,
        on_report: Callable[[Report], None] | None = None,
        reset_inflight: bool = True,
    ):
        self.label = validate_label(label)
        self.store = store
        self.transport = transport
        self.clock = clock
        self.max_attempts = max_attempts
        self.on_report = on_report
        self._flush_lock = threading.Lock()
        # The relay process resets interrupted sends at startup. Processes that
        # only share the database (e.g. the web UI) must pass False so they do
        # not disturb a running node's in-flight deliveries.
        if reset_inflight:
            self.store.reset_inflight()

    # ------------------------------------------------------------------ #
    def create_report(
        self,
        category: str,
        text: str,
        *,
        lat: float | None = None,
        lon: float | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> Report:
        report = Report.create(
            category, text, self.label, lat=lat, lon=lon, ttl_seconds=ttl_seconds, now=self.clock()
        )
        self.store.add_report(report, now=self.clock())
        return report

    def receive(self, payload: bytes, from_peer: str | None) -> IngestResult:
        """Handle an inbound payload from ``from_peer`` (a peer hash)."""
        now = self.clock()
        try:
            incoming = Report.from_bytes(payload, now=now)
            if incoming.is_expired(now):
                raise ValidationError("report has expired")
        except ValidationError as exc:
            log.warning("[%s] rejected payload from %s: %s", self.label, from_peer, exc)
            return IngestResult("rejected", reason=str(exc))

        existing = self.store.get_report(incoming.id)
        if existing is not None:
            # Same id: only a genuine copy (differing at most in hop_trail) is a
            # duplicate. Anything else is a conflicting report reusing the id;
            # it is rejected and not acknowledged.
            if not same_content(existing, incoming):
                return self._conflict(incoming, from_peer)
            if from_peer is not None:
                try:
                    self.store.add_report(incoming, received_from=from_peer, now=now)
                except ReportConflict:
                    return self._conflict(incoming, from_peer)
            return IngestResult("duplicate", existing)

        if self.label in incoming.hop_trail:
            # We relayed it before but have since purged it; do not loop.
            return IngestResult("rejected", incoming, "loop: own label already in hop_trail")
        try:
            local = incoming.with_hop(self.label)
        except ValidationError as exc:
            return IngestResult("rejected", incoming, str(exc))

        try:
            inserted = self.store.add_report(local, received_from=from_peer, now=now)
        except ReportConflict:  # a different report with this id won a race
            return self._conflict(incoming, from_peer)
        if not inserted:
            return IngestResult("duplicate", local)  # lost a race with another thread
        log.info("[%s] stored %s %s via %s", self.label, local.category, local.id, list(local.hop_trail))
        if self.on_report:
            self.on_report(local)
        return IngestResult("stored", local)

    def _conflict(self, incoming: Report, from_peer: str | None) -> IngestResult:
        log.warning("[%s] rejected report %s from %s: id reused with different content",
                    self.label, incoming.id, from_peer)
        return IngestResult("rejected", incoming, "conflict: id already used by a different report")

    def peer_seen(self, peer_hash: str, label: str) -> None:
        """Record a peer announce and immediately try to forward to it.

        A fresh announce means the peer is reachable again, so reports whose
        earlier attempts to this peer were exhausted become eligible again.
        """
        self.store.upsert_peer(peer_hash, label, now=self.clock())
        self.store.reset_failed(peer_hash)
        self.flush(only_peer=peer_hash)

    def flush(self, only_peer: str | None = None) -> int:
        """Send every pending report to every known peer. Returns sends started."""
        if self.transport is None:
            return 0
        ready = getattr(self.transport, "ready", None)
        if callable(ready) and not ready():
            # Our identity is not announced yet, so peers would drop what we
            # send. Nothing is marked failed; the run loop flushes again in 1 s.
            return 0
        started = 0
        with self._flush_lock:
            for peer_hash, peer_label, _ in self.store.list_peers():
                if only_peer is not None and peer_hash != only_peer:
                    continue
                pending = self.store.pending_for_peer(
                    peer_hash, peer_label, max_attempts=self.max_attempts, now=self.clock()
                )
                for report in pending:
                    self.store.mark_delivery(report.id, peer_hash, INFLIGHT, now=self.clock())
                    self._send(peer_hash, report)
                    started += 1
        return started

    def purge_expired(self) -> int:
        return self.store.purge_expired(now=self.clock())

    # ------------------------------------------------------------------ #
    def _send(self, peer_hash: str, report: Report) -> None:
        def delivered() -> None:
            self.store.mark_delivery(report.id, peer_hash, DELIVERED, now=self.clock())
            log.info("[%s] delivered %s to %s", self.label, report.id, peer_hash)

        def failed() -> None:
            self.store.mark_delivery(report.id, peer_hash, FAILED, now=self.clock())
            log.info("[%s] delivery of %s to %s failed (will retry)", self.label, report.id, peer_hash)

        try:
            self.transport.send(peer_hash, report.to_bytes(), delivered, failed)
        except Exception:  # transport bug or peer unknown: keep the report for retry
            log.exception("[%s] transport error sending to %s", self.label, peer_hash)
            failed()
