"""Regression tests for four defects found in review of Phase 1.

1. The simulation deleted an existing --work-dir.
2. Unverified LXMF senders reached ingestion.
3. A transport delivery proof was recorded as DELIVERED even when the
   receiver rejected the report or failed to store it.
4. Lone surrogates / huge coordinates crashed validation.

The transport tests drive ``LxmfTransport``'s callbacks directly with fake
LXMF messages, so they run without Reticulum.
"""

import json
import sqlite3
import threading

import pytest

from going_dark.lxmf_transport import ACK_TITLE, TITLE, LxmfTransport
from going_dark.relay import RelayNode
from going_dark.report import Report, ValidationError
from going_dark.scheduler import DeadlineScheduler
from going_dark.simulation import main as sim_main
from going_dark.simulation import run_simulation
from going_dark.storage import DELIVERED, FAILED, INFLIGHT, ReportStore

NOW = 1_800_000_000
A_HASH = "aa" * 16
B_HASH = "bb" * 16
EVIL_HASH = "ee" * 16


# ---------------------------------------------------------------------- #
# 1. Simulation must never delete an existing directory
# ---------------------------------------------------------------------- #
def _tree(root):
    return {p.relative_to(root): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_simulation_refuses_existing_work_dir(tmp_path, monkeypatch):
    import going_dark.simulation as sim

    work = tmp_path / "precious"
    (work / "nested").mkdir(parents=True)
    (work / "nested" / "sentinel.txt").write_bytes(b"do not delete \x00\xff")
    (work / "top.txt").write_text("keep me")
    before = _tree(work)

    calls = []
    monkeypatch.setattr(sim, "_init", lambda *a, **k: calls.append(a))

    with pytest.raises(FileExistsError):
        run_simulation(work, 1, verbose=False)
    assert sim_main(["--work-dir", str(work), "--port", "1"]) == 2
    assert calls == []  # refused before any node was initialised
    assert _tree(work) == before


def test_simulation_refuses_existing_file_as_work_dir(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("unrelated")
    assert sim_main(["--work-dir", str(f), "--port", "1"]) == 2
    assert f.read_text() == "unrelated"


# ---------------------------------------------------------------------- #
# Fake LXMF plumbing for transport tests
# ---------------------------------------------------------------------- #
class FakeMessage:
    def __init__(self, title, content, source_hex, *, validated=True, missing=False):
        self._title = title
        self.content = content
        self.source_hash = bytes.fromhex(source_hex)
        if not missing:
            self.signature_validated = validated

    def title_as_string(self):
        return self._title


def make_transport(label, node, *, ack_timeout=60.0):
    """An LxmfTransport without RNS: outbound LXMF messages are recorded."""
    t = LxmfTransport.__new__(LxmfTransport)
    t.label = label
    t.on_message = node.receive if node is not None else None
    t.on_peer = None
    t.ack_timeout = ack_timeout
    t._pending = {}
    t._pending_lock = threading.Lock()
    t._scheduler = DeadlineScheduler()
    t.outbox = []  # (peer_hash, content, title, on_failed)
    t.proofs = []  # on_proof callbacks, in send order

    def _send_lxmf(peer_hash, content, title, *, on_failed=None, on_proof=None):
        t.outbox.append((peer_hash, content, title, on_failed))
        t.proofs.append(on_proof)

    t._send_lxmf = _send_lxmf
    return t


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def pair(tmp_path):
    """Sender A and receiver B, each with a RelayNode and a fake-LXMF transport."""
    clock = Clock()
    a_store = ReportStore(tmp_path / "a.sqlite3")
    b_store = ReportStore(tmp_path / "b.sqlite3")
    a = RelayNode("A", a_store, None, clock=clock)
    b = RelayNode("B", b_store, None, clock=clock)
    ta, tb = make_transport("A", a), make_transport("B", b)
    a.transport = ta
    yield a, b, ta, tb
    for t in (ta, tb):
        for key in list(t._pending):
            t._take_pending(key)
        t._scheduler.close()
    a_store.close()
    b_store.close()


def _sent_reports(t):
    return [o for o in t.outbox if o[2] == TITLE]


def _sent_acks(t):
    return [o for o in t.outbox if o[2] == ACK_TITLE]


# ---------------------------------------------------------------------- #
# 2. Unverified senders are rejected
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "kwargs, stored",
    [({"validated": False}, False), ({"missing": True}, False), ({"validated": True}, True)],
    ids=["false", "missing", "true"],
)
def test_unverified_sender_not_ingested(pair, kwargs, stored):
    _, b, _, tb = pair
    r = Report.create("help", "x", "A", now=NOW)
    tb._on_lxmf_message(FakeMessage(TITLE, r.to_bytes().decode(), A_HASH, **kwargs))
    assert b.store.has_report(r.id) is stored
    assert b.store.count() == (1 if stored else 0)
    assert len(_sent_acks(tb)) == (1 if stored else 0)


def test_unverified_ack_does_not_complete_delivery(pair):
    a, _, ta, _ = pair
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    for kw in ({"validated": False}, {"missing": True}):
        ta._on_lxmf_message(FakeMessage(ACK_TITLE, r.id, B_HASH, **kw))
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT


# ---------------------------------------------------------------------- #
# 3. DELIVERED only after the receiver committed the report and ACKed it
# ---------------------------------------------------------------------- #
def _deliver(src_transport, dst_transport, src_hash):
    """Simulate LXMF delivering every queued report from src to dst."""
    reports = _sent_reports(src_transport)
    src_transport.outbox[:] = [o for o in src_transport.outbox if o[2] != TITLE]
    for _peer, content, title, _f in reports:
        dst_transport._on_lxmf_message(FakeMessage(title, content, src_hash))


def _return_acks(dst_transport, src_transport, dst_hash):
    acks = _sent_acks(dst_transport)
    dst_transport.outbox[:] = [o for o in dst_transport.outbox if o[2] != ACK_TITLE]
    for _peer, content, title, _f in acks:
        src_transport._on_lxmf_message(FakeMessage(title, content, dst_hash))
    return acks


def test_no_delivered_when_receiver_storage_fails(pair, monkeypatch):
    a, b, ta, tb = pair
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "Trapped")

    real_add = b.store.add_report

    def broken_add(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(b.store, "add_report", broken_add)
    assert a.flush() == 1
    _deliver(ta, tb, A_HASH)  # LXMF says "delivered" at the transport level
    assert _sent_acks(tb) == []
    assert not b.store.has_report(r.id)
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT  # not DELIVERED

    # No ACK arrives -> the ACK timeout returns the report to the retry path.
    key = (B_HASH, r.id)
    assert key in ta._pending
    ta._take_pending(key)[2]()  # what the timer does on expiry
    assert a.store.delivery_status(r.id, B_HASH) == FAILED

    # Storage recovers; retry. The row is committed before the ACK is sent.
    monkeypatch.setattr(b.store, "add_report", real_add)
    assert a.flush() == 1
    _deliver(ta, tb, A_HASH)
    acks = _sent_acks(tb)
    assert [(p, c) for p, c, _t, _f in acks] == [(A_HASH, r.id)]
    assert b.store.has_report(r.id)
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT

    # An ACK from some other peer, or for another id, does not count.
    ta._on_lxmf_message(FakeMessage(ACK_TITLE, r.id, EVIL_HASH))
    ta._on_lxmf_message(FakeMessage(ACK_TITLE, "00000000-0000-4000-8000-000000000000", B_HASH))
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT

    _return_acks(tb, ta, B_HASH)
    assert a.store.delivery_status(r.id, B_HASH) == DELIVERED


def test_lost_ack_retry_reacks_without_duplicate_row(pair):
    a, b, ta, tb = pair
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("hazard", "Bridge out")
    a.flush()
    _deliver(ta, tb, A_HASH)
    assert len(_sent_acks(tb)) == 1
    tb.outbox.clear()  # first ACK lost in transit
    ta._take_pending((B_HASH, r.id))[2]()  # ACK timeout
    assert a.store.delivery_status(r.id, B_HASH) == FAILED

    assert a.flush() == 1
    _deliver(ta, tb, A_HASH)
    assert b.store.count() == 1  # duplicate, not a second row
    assert len(_sent_acks(tb)) == 1  # ...but ACKed again
    _return_acks(tb, ta, B_HASH)
    assert a.store.delivery_status(r.id, B_HASH) == DELIVERED


def test_rejected_report_not_acked(pair):
    _, b, _, tb = pair
    tb._on_lxmf_message(FakeMessage(TITLE, '{"v": 1}', A_HASH))
    assert _sent_acks(tb) == []
    assert b.store.count() == 0


def test_lxmf_failure_and_stale_timer_are_exactly_once(pair):
    a, _, ta, _ = pair
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    first_fail = _sent_reports(ta)[0][3]
    first_fail(None)  # LXMF gives up on attempt 1
    assert a.store.delivery_status(r.id, B_HASH) == FAILED
    ta.outbox.clear()
    a.flush()  # attempt 2
    first_fail(None)  # stale callback/timer from attempt 1 must not touch attempt 2
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT
    assert (B_HASH, r.id) in ta._pending


def test_ack_timeout_marks_failed(tmp_path):
    import time

    a = RelayNode("A", ReportStore(tmp_path / "a.db"), None, clock=Clock())
    ta = make_transport("A", a, ack_timeout=0.05)
    a.transport = ta
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    deadline = time.monotonic() + 5
    while a.store.delivery_status(r.id, B_HASH) != FAILED and time.monotonic() < deadline:
        time.sleep(0.02)
    assert a.store.delivery_status(r.id, B_HASH) == FAILED
    ta._scheduler.close()
    a.store.close()


# ---------------------------------------------------------------------- #
# 4. Malformed Unicode and oversized coordinates are rejected, not raised
# ---------------------------------------------------------------------- #
def _payload(**overrides):
    d = Report.create("help", "x", "A", now=NOW).to_dict()
    d.update(overrides)
    return d


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(_payload(text="\ud800")),  # json.dumps escapes it as "\ud800"
        json.dumps(_payload(text="ok \udfff tail")),
        json.dumps(_payload(lat=10**400, lon=0)),
        json.dumps(_payload(lat=0, lon=-(10**400))),
        '{"v":1,"id":"%s","category":"help","text":"x","lat":%s,"lon":0,'
        '"created_at":%d,"expires_at":%d,"hop_trail":["A"]}'
        % (_payload()["id"], "9" * 401, NOW, NOW + 3600),
    ],
    ids=["lone-high-surrogate", "lone-low-surrogate", "huge-lat", "huge-lon", "401-digit-lat"],
)
def test_malformed_unicode_and_huge_coords_rejected(tmp_path, raw):
    b = RelayNode("B", ReportStore(tmp_path / "b.db"), None, clock=Clock())
    result = b.receive(raw.encode("ascii"), "A")
    assert result.status == "rejected"
    assert result.reason
    assert b.store.count() == 0
    good = Report.create("help", "Wasser benötigt — 水が必要 🚑", "A", lat=-33.9, lon=151.2, now=NOW)
    assert b.receive(good.to_bytes(), "A").status == "stored"
    assert b.store.get_report(good.id).text == "Wasser benötigt — 水が必要 🚑"
    b.store.close()


def test_report_create_with_surrogate_raises_validation_error():
    with pytest.raises(ValidationError):
        Report.create("help", "bad \ud800", "A", now=NOW)
    with pytest.raises(ValidationError):
        Report.create("help", "x", "A", lat=float("nan"), lon=0.0, now=NOW)


def test_transport_drops_str_content_with_surrogate(pair):
    _, b, _, tb = pair
    bad = json.dumps(_payload(text="\ud800"), ensure_ascii=False)  # str with a raw lone surrogate
    assert "\ud800" in bad
    tb._on_lxmf_message(FakeMessage(TITLE, bad, A_HASH))  # must not raise
    assert b.store.count() == 0
    assert _sent_acks(tb) == []
