"""Regression tests for the second round of review findings.

1. A report reusing a stored UUID with different immutable content must be
   rejected (only hop_trail may differ between copies).
2. Legacy databases (pre application-ACK) must be migrated once so their
   "delivered" rows, which were set on a bare LXMF proof, become retryable.
3. ACK timeouts use one shared deadline scheduler, not a thread per send.
4. When receiver storage fails, the *actual* outbound LXMF message built by
   ``LxmfTransport._send_lxmf`` is exercised: firing the LXMF delivery-proof
   callback must not mark the report delivered.

Fake RNS/LXMF modules stand in for the network so these run without
Reticulum; the real stack is covered by tests/test_lxmf_simulation.py.
"""

import json
import sqlite3
import threading
import time

import pytest

import going_dark.lxmf_transport as lxmf_transport
from going_dark.lxmf_transport import ACK_TITLE, TITLE, LxmfTransport, shared_ack_scheduler
from going_dark.relay import RelayNode
from going_dark.report import Report
from going_dark.scheduler import DeadlineScheduler
from going_dark.storage import (
    _SCHEMA,
    DELIVERED,
    FAILED,
    INFLIGHT,
    RECEIVED,
    SCHEMA_VERSION,
    ReportConflict,
    ReportStore,
)

NOW = 1_800_000_000
A_HASH = "aa" * 16
B_HASH = "bb" * 16


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def wait_until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


# ---------------------------------------------------------------------- #
# Fake RNS / LXMF modules. ``LxmfTransport._send_lxmf`` and
# ``_on_lxmf_message`` run unmodified on top of them.
# ---------------------------------------------------------------------- #
class FakeIdentity:
    def __init__(self, dest_hash):
        self.dest_hash = dest_hash


class FakeRNS:
    class Identity:
        known: set = set()

        @classmethod
        def recall(cls, dest_hash):
            return FakeIdentity(dest_hash) if dest_hash in cls.known else None

    class Transport:
        path_requests: list = []

        @classmethod
        def request_path(cls, dest_hash):
            cls.path_requests.append(dest_hash)

    class Destination:
        OUT, SINGLE = "OUT", "SINGLE"

        def __init__(self, identity, direction, kind, *aspects):
            assert (direction, kind, aspects) == ("OUT", "SINGLE", ("lxmf", "delivery"))
            self.hash = identity.dest_hash


class FakeLXMessage:
    """Mirrors the LXMF.LXMessage surface the transport uses."""

    DIRECT = "DIRECT"
    OUTBOUND, SENT, DELIVERED, FAILED = "outbound", "sent", "delivered", "failed"

    def __init__(self, destination, source, content, title, desired_method=None):
        self.destination = destination
        self.source = source
        self.content = content
        self.title = title
        self.desired_method = desired_method
        self.state = self.OUTBOUND
        self.delivery_callback = None
        self.failed_callback = None

    def register_delivery_callback(self, cb):
        self.delivery_callback = cb

    def register_failed_callback(self, cb):
        self.failed_callback = cb

    # What LXMF does when the link-level delivery proof arrives.
    def lxmf_delivery_proof(self):
        self.state = self.DELIVERED
        if callable(self.delivery_callback):
            self.delivery_callback(self)

    # What LXMF does when it gives up on the message.
    def lxmf_fail(self):
        self.state = self.FAILED
        if callable(self.failed_callback):
            self.failed_callback(self)


class FakeLXMF:
    LXMessage = FakeLXMessage


class FakeRouter:
    def __init__(self):
        self.outbound = []

    def handle_outbound(self, message):
        message.state = FakeLXMessage.SENT
        self.outbound.append(message)


class FakeDestination:
    def __init__(self, hex_hash):
        self.hash = bytes.fromhex(hex_hash)


class InboundMessage:
    """What the receiving LXMRouter hands to the delivery callback."""

    def __init__(self, outbound: FakeLXMessage, *, validated=True):
        self.content = outbound.content.encode("utf-8")
        self._title = outbound.title
        self.source_hash = outbound.source.hash
        self.signature_validated = validated

    def title_as_string(self):
        return self._title


def make_lxmf_transport(label, own_hash, node, scheduler, *, ack_timeout=60.0):
    t = LxmfTransport.__new__(LxmfTransport)
    t._RNS, t._LXMF = FakeRNS, FakeLXMF
    t.label = label
    t.on_message = node.receive
    t.on_peer = None
    t.ack_timeout = ack_timeout
    t._pending = {}
    t._pending_lock = threading.Lock()
    t._scheduler = scheduler
    t.router = FakeRouter()
    t.destination = FakeDestination(own_hash)
    return t


def carry(src, dst):
    """LXMF moves every not-yet-carried outbound message from ``src`` to
    ``dst`` (dst's router invokes its delivery callback). Returns them."""
    msgs = [m for m in src.router.outbound if not getattr(m, "carried", False)]
    for m in msgs:
        m.carried = True
        assert m.destination.hash == dst.destination.hash
        dst._on_lxmf_message(InboundMessage(m))
    return msgs


@pytest.fixture
def lxmf_pair(tmp_path):
    FakeRNS.Identity.known = {bytes.fromhex(A_HASH), bytes.fromhex(B_HASH)}
    clock = Clock()
    sched = DeadlineScheduler()
    a = RelayNode("A", ReportStore(tmp_path / "a.db"), None, clock=clock)
    b = RelayNode("B", ReportStore(tmp_path / "b.db"), None, clock=clock)
    ta = make_lxmf_transport("A", A_HASH, a, sched)
    tb = make_lxmf_transport("B", B_HASH, b, sched)
    a.transport, b.transport = ta, tb
    yield a, b, ta, tb, sched
    sched.close()
    a.store.close()
    b.store.close()


# ---------------------------------------------------------------------- #
# 4. Real outbound LXMF delivery callback when receiver storage fails
# ---------------------------------------------------------------------- #
def test_lxmf_delivery_proof_does_not_mark_delivered_when_receiver_storage_fails(lxmf_pair, monkeypatch):
    a, b, ta, tb, sched = lxmf_pair
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "Trapped on roof")

    real_add = b.store.add_report

    def broken_add(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(b.store, "add_report", broken_add)

    assert a.flush() == 1
    [msg] = ta.router.outbound
    # The message really built by _send_lxmf: right peer, title, content, method.
    assert msg.destination.hash == bytes.fromhex(B_HASH)
    assert msg.source is ta.destination
    assert msg.title == TITLE
    assert json.loads(msg.content)["id"] == r.id
    assert msg.desired_method == FakeLXMessage.DIRECT
    assert callable(msg.failed_callback)

    carry(ta, tb)  # B's ingestion raises inside the LXMF delivery callback...
    assert not b.store.has_report(r.id)
    assert tb.router.outbound == []  # ...so B sends nothing back (no ACK)

    # LXMF on A now gets the link-level delivery proof and fires whatever
    # delivery callback the transport registered on the real message.
    msg.lxmf_delivery_proof()
    assert msg.state == FakeLXMessage.DELIVERED
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT  # NOT delivered
    assert (B_HASH, r.id) in ta._pending
    assert sched.pending() == 1  # the ACK deadline is still armed

    # A late LXMF failure on the same message returns it to the retry path,
    # and disarms the deadline.
    msg.lxmf_fail()
    assert a.store.delivery_status(r.id, B_HASH) == FAILED
    assert sched.pending() == 0

    # Storage recovers; the retry is stored, and B's real ACK message goes out.
    monkeypatch.setattr(b.store, "add_report", real_add)
    assert a.flush() == 1
    retry = ta.router.outbound[-1]
    assert retry is not msg
    carry(ta, tb)
    assert b.store.has_report(r.id)
    [ack] = tb.router.outbound
    assert (ack.title, ack.content) == (ACK_TITLE, r.id)
    assert ack.destination.hash == bytes.fromhex(A_HASH)

    retry.lxmf_delivery_proof()  # proof alone still is not delivery
    msg.lxmf_delivery_proof()  # nor is a stale proof from attempt 1
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT

    carry(tb, ta)  # the signed ACK reaches A
    assert a.store.delivery_status(r.id, B_HASH) == DELIVERED
    assert ta._pending == {}
    assert sched.pending() == 0


def test_lxmf_deadline_fires_via_shared_scheduler_when_receiver_storage_fails(lxmf_pair, monkeypatch):
    a, b, ta, tb, sched = lxmf_pair
    ta.ack_timeout = 0.05
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    monkeypatch.setattr(b.store, "add_report",
                        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("full")))
    a.flush()
    [msg] = ta.router.outbound
    carry(ta, tb)
    msg.lxmf_delivery_proof()
    assert wait_until(lambda: a.store.delivery_status(r.id, B_HASH) == FAILED)
    assert ta._pending == {}


def test_unknown_peer_identity_requests_path_and_fails(lxmf_pair):
    a, _, ta, _, sched = lxmf_pair
    FakeRNS.Identity.known = set()
    FakeRNS.Transport.path_requests = []
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    assert FakeRNS.Transport.path_requests == [bytes.fromhex(B_HASH)]
    assert a.store.delivery_status(r.id, B_HASH) == FAILED
    assert ta._pending == {}
    assert sched.pending() == 0


# ---------------------------------------------------------------------- #
# 1. Same UUID, different immutable content -> rejected
# ---------------------------------------------------------------------- #
def _base(**over):
    d = {
        "v": 1,
        "id": "3f2504e0-4f89-41d3-9a0c-0305e82c3301",
        "category": "help",
        "text": "Two people trapped",
        "lat": 51.5,
        "lon": -0.1,
        "created_at": NOW,
        "expires_at": NOW + 3600,
        "hop_trail": ["A"],
    }
    d.update(over)
    return d


def _bytes(d):
    return json.dumps(d).encode("utf-8")


CONFLICTS = {
    "category": {"category": "resource"},
    "text": {"text": "All clear, nobody trapped"},
    "lat": {"lat": 48.85},
    "lon": {"lon": 2.35},
    "no-coords": {"lat": None, "lon": None},
    "created_at": {"created_at": NOW - 60},
    "expires_at": {"expires_at": NOW + 7200},
}


@pytest.mark.parametrize("override", CONFLICTS.values(), ids=CONFLICTS.keys())
def test_store_rejects_conflicting_reuse_of_id(tmp_path, override):
    store = ReportStore(tmp_path / "s.db")
    original = Report.from_dict(_base(), now=NOW)
    assert store.add_report(original, now=NOW) is True
    forged = Report.from_dict(_base(**override, hop_trail=["X"]), now=NOW)
    with pytest.raises(ReportConflict):
        store.add_report(forged, received_from="peer-x", now=NOW)
    assert store.get_report(original.id) == original
    assert store.count() == 1
    assert store.delivery_status(original.id, "peer-x") is None  # nothing recorded
    store.close()


def test_store_accepts_same_id_with_different_hop_trail(tmp_path):
    store = ReportStore(tmp_path / "s.db")
    original = Report.from_dict(_base(), now=NOW)
    store.add_report(original, now=NOW)
    other_path = Report.from_dict(_base(hop_trail=["A", "Q", "R"]), now=NOW)
    assert store.add_report(other_path, received_from="peer-q", now=NOW) is False
    assert store.get_report(original.id).hop_trail == ("A",)
    assert store.delivery_status(original.id, "peer-q") == RECEIVED
    store.close()


@pytest.mark.parametrize("override", CONFLICTS.values(), ids=CONFLICTS.keys())
def test_relay_rejects_and_does_not_ack_conflicting_report(lxmf_pair, override):
    _, b, _, tb, _ = lxmf_pair
    assert b.receive(_bytes(_base()), A_HASH).status == "stored"
    before = b.store.get_report(_base()["id"])
    tb._on_lxmf_message(InboundMessage(FakeLXMessage(
        FakeDestination(B_HASH), FakeDestination(A_HASH), _bytes(_base(**override)).decode(), TITLE)))
    assert tb.router.outbound == []  # no ACK for a conflicting report
    result = b.receive(_bytes(_base(**override)), A_HASH)
    assert result.status == "rejected"
    assert "conflict" in result.reason
    assert not result.committed
    assert b.store.get_report(before.id) == before
    assert b.store.count() == 1


def test_relay_conflict_detected_even_if_own_label_in_trail(tmp_path):
    b = RelayNode("B", ReportStore(tmp_path / "b.db"), None, clock=Clock())
    assert b.receive(_bytes(_base()), "A").status == "stored"
    result = b.receive(_bytes(_base(text="forged", hop_trail=["A", "B", "C"])), "C")
    assert result.status == "rejected" and "conflict" in result.reason
    b.store.close()


def test_relay_hop_trail_difference_is_duplicate_and_acked(lxmf_pair):
    _, b, _, tb, _ = lxmf_pair
    assert b.receive(_bytes(_base()), A_HASH).status == "stored"
    other = _bytes(_base(hop_trail=["A", "D"])).decode()
    tb._on_lxmf_message(InboundMessage(FakeLXMessage(
        FakeDestination(B_HASH), FakeDestination(A_HASH), other, TITLE)))
    [ack] = tb.router.outbound
    assert (ack.title, ack.content) == (ACK_TITLE, _base()["id"])
    assert b.store.get_report(_base()["id"]).hop_trail == ("A", "B")
    assert b.store.count() == 1


def test_conflict_lost_race_in_store_is_rejected(tmp_path, monkeypatch):
    """A conflicting row inserted between the pre-check and the insert."""
    b = RelayNode("B", ReportStore(tmp_path / "b.db"), None, clock=Clock())
    real_get = b.store.get_report
    monkeypatch.setattr(b.store, "get_report", lambda rid: None)  # pre-check misses it
    b.store.add_report(Report.from_dict(_base(text="first writer"), now=NOW), now=NOW)
    result = b.receive(_bytes(_base()), "A")
    assert result.status == "rejected" and "conflict" in result.reason
    assert real_get(_base()["id"]).text == "first writer"
    b.store.close()


# ---------------------------------------------------------------------- #
# 2. One-time migration of legacy delivery records
# ---------------------------------------------------------------------- #
def make_legacy_db(path):
    """A database as written by the pre-ACK code: same tables, user_version 0,
    'delivered' rows set from bare LXMF delivery proofs."""
    db = sqlite3.connect(path)
    for stmt in filter(str.strip, _SCHEMA.split(";")):
        db.execute(stmt)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 0
    r1 = Report.from_dict(_base(), now=NOW)
    r2 = Report.from_dict(_base(id="3f2504e0-4f89-41d3-9a0c-0305e82c3302", category="hazard"), now=NOW)
    for r in (r1, r2):
        db.execute(
            "INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (r.id, r.category, r.text, r.lat, r.lon, r.created_at, r.expires_at,
             json.dumps(list(r.hop_trail)), NOW, None),
        )
    db.execute("INSERT INTO peers VALUES (?, ?, ?)", (B_HASH, "B", NOW))
    db.execute("INSERT INTO peers VALUES (?, ?, ?)", ("cc" * 16, "C", NOW))
    rows = [
        (r1.id, B_HASH, DELIVERED, 10),  # legacy: exhausted budget, proof-only "delivered"
        (r2.id, B_HASH, DELIVERED, 1),
        (r1.id, "cc" * 16, RECEIVED, 0),  # must stay: never echo back
        (r2.id, "cc" * 16, FAILED, 4),
    ]
    db.executemany(
        "INSERT INTO deliveries (report_id, peer_hash, status, attempts, updated_at)"
        " VALUES (?, ?, ?, ?, ?)",
        [(*row, NOW) for row in rows],
    )
    db.commit()
    db.close()
    return r1, r2


def _rows(path):
    db = sqlite3.connect(path)
    out = dict(((r, p), (s, n)) for r, p, s, n in db.execute(
        "SELECT report_id, peer_hash, status, attempts FROM deliveries"))
    db.close()
    return out


def test_legacy_delivered_rows_become_retryable_once(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    r1, r2 = make_legacy_db(path)

    store = ReportStore(path)
    assert store.schema_version() == SCHEMA_VERSION == 1
    rows = _rows(path)
    assert rows[(r1.id, B_HASH)] == (FAILED, 0)
    assert rows[(r2.id, B_HASH)] == (FAILED, 0)
    assert rows[(r1.id, "cc" * 16)] == (RECEIVED, 0)
    assert rows[(r2.id, "cc" * 16)] == (FAILED, 4)
    assert [r.id for r in store.pending_for_peer(B_HASH, "B", now=NOW)] == [r1.id, r2.id]
    assert store.count() == 2  # reports untouched

    # A real ACK now marks it delivered; reopening must NOT migrate again.
    store.mark_delivery(r1.id, B_HASH, DELIVERED, now=NOW)
    store.close()
    store = ReportStore(path)
    assert store.delivery_status(r1.id, B_HASH) == DELIVERED
    assert store.schema_version() == 1
    store.close()


def test_migrated_legacy_db_is_resent_by_relay(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    r1, r2 = make_legacy_db(path)
    sent = []

    class Recorder:
        def send(self, peer_hash, payload, on_delivered, on_failed):
            sent.append((peer_hash, json.loads(payload)["id"]))

    node = RelayNode("A", ReportStore(path), Recorder(), clock=Clock())
    assert node.flush(only_peer=B_HASH) == 2
    assert sorted(sent) == sorted([(B_HASH, r1.id), (B_HASH, r2.id)])
    node.store.close()


def test_fresh_db_gets_current_version_and_keeps_delivered(tmp_path):
    path = tmp_path / "fresh.sqlite3"
    store = ReportStore(path)
    assert store.schema_version() == SCHEMA_VERSION
    r = Report.from_dict(_base(), now=NOW)
    store.add_report(r, now=NOW)
    store.mark_delivery(r.id, B_HASH, DELIVERED, now=NOW)
    store.close()
    store = ReportStore(path)
    assert store.delivery_status(r.id, B_HASH) == DELIVERED
    store.close()


def test_migration_runs_once_across_concurrent_openers(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    r1, _ = make_legacy_db(path)
    stores = []
    errors = []

    def open_store():
        try:
            stores.append(ReportStore(path))
        except Exception as exc:  # pragma: no cover — reported below
            errors.append(exc)

    first = ReportStore(path)
    first.mark_delivery(r1.id, B_HASH, DELIVERED, now=NOW)  # post-migration ACK
    threads = [threading.Thread(target=open_store) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert first.delivery_status(r1.id, B_HASH) == DELIVERED  # not reset by later openers
    for s in stores + [first]:
        s.close()


# ---------------------------------------------------------------------- #
# 3. Shared deadline scheduler instead of a Timer thread per send
# ---------------------------------------------------------------------- #
def test_many_sends_use_one_scheduler_thread_and_no_timers(lxmf_pair, monkeypatch):
    a, _, ta, _, sched = lxmf_pair

    def no_timers(*args, **kwargs):
        raise AssertionError("threading.Timer must not be used for ACK deadlines")

    monkeypatch.setattr(threading, "Timer", no_timers)
    monkeypatch.setattr(lxmf_transport.threading, "Timer", no_timers)
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    for i in range(200):
        a.create_report("resource", f"water point {i}")
    before = threading.active_count()
    assert a.flush() == 200
    assert sched.pending() == 200
    assert sched.thread_count == 1
    assert threading.active_count() <= before + 1


def test_acked_sends_cancel_their_deadlines(lxmf_pair):
    a, b, ta, tb, sched = lxmf_pair
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    ids = [a.create_report("help", f"h{i}").id for i in range(5)]
    a.flush()
    assert sched.pending() == 5
    carry(ta, tb)
    carry(tb, ta)
    assert all(a.store.delivery_status(i, B_HASH) == DELIVERED for i in ids)
    assert sched.pending() == 0
    assert ta._pending == {}


def test_transports_share_the_process_scheduler():
    assert shared_ack_scheduler() is shared_ack_scheduler()


def test_scheduler_runs_in_deadline_order_and_cancels():
    s = DeadlineScheduler()
    out = []
    done = threading.Event()
    s.schedule(0.15, lambda: (out.append("late"), done.set()))
    s.schedule(0.05, lambda: out.append("early"))
    h = s.schedule(0.10, lambda: out.append("cancelled"))
    s.cancel(h)
    s.cancel(h)  # idempotent
    assert done.wait(5)
    assert out == ["early", "late"]
    assert s.pending() == 0
    s.close()


def test_scheduler_survives_callback_errors_and_reschedules_earlier():
    s = DeadlineScheduler()
    hit = threading.Event()
    s.schedule(30, lambda: None)  # worker is waiting on a far deadline
    s.schedule(0.01, lambda: 1 / 0)
    s.schedule(0.02, hit.set)  # earlier deadline wakes the worker
    assert hit.wait(5)
    assert s.thread_count == 1
    s.close()
    assert wait_until(lambda: s.thread_count == 0)
    with pytest.raises(RuntimeError):
        s.schedule(1, lambda: None)
