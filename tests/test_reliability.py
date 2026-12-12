"""Communication reliability fixes, driven without a real Reticulum stack.

Each test pins down one failure seen in real per-node logs of the A -> B -> C
localhost simulation (see docs/LIMITATIONS.md):

* a report sent before the receiver knew the sender's identity was dropped
  ("LXMF signature not validated") and only retried after the full 60 s ACK
  timeout, although LXMF had proved delivery within milliseconds;
* a peer that (re)connected after our last announce could not validate our
  messages until our next periodic announce.

The fixes must never accept an unvalidated message: those are still dropped
and never acknowledged.
"""

from __future__ import annotations

import threading
import time

import pytest

from going_dark import lxmf_transport
from going_dark.lxmf_transport import ACK_TITLE, TITLE, LxmfTransport
from going_dark.relay import RelayNode
from going_dark.scheduler import DeadlineScheduler
from going_dark.storage import DELIVERED, FAILED, INFLIGHT, ReportStore

A_HASH = "aa" * 16
B_HASH = "bb" * 16
NOW = 1_800_000_000.0


class Clock:
    def __call__(self):
        return NOW


class FakeLXMessage:
    DIRECT = "DIRECT"
    SOURCE_UNKNOWN, SIGNATURE_INVALID = 0x01, 0x02

    def __init__(self, destination, source, content, title, desired_method=None):
        self.destination, self.source = destination, source
        self.content, self.title = content, title
        self.delivery_callback = self.failed_callback = None

    def register_delivery_callback(self, cb):
        self.delivery_callback = cb

    def register_failed_callback(self, cb):
        self.failed_callback = cb

    def prove(self):  # what LXMF does on the link-level delivery proof
        self.delivery_callback(self)

    # packed bytes -> the message LXMF's unpack (with its signature check)
    # would produce at that moment. Tests set the outcome explicitly.
    unpack_results: dict = {}

    @classmethod
    def unpack_from_bytes(cls, packed):
        return cls.unpack_results[packed]()


class FakeIdentity:
    def __init__(self, dest_hash):
        self.dest_hash = dest_hash


class FakeTransportNS:
    path_requests: list = []
    interfaces: list = []

    @classmethod
    def request_path(cls, dest_hash):
        cls.path_requests.append(dest_hash)


class FakeRNS:
    Transport = FakeTransportNS

    class Identity:
        known = None  # None: every identity is known; else a set of hashes

        @classmethod
        def recall(cls, dest_hash):
            if cls.known is None or dest_hash in cls.known:
                return FakeIdentity(dest_hash)
            return None

    class Destination:
        OUT, SINGLE = "OUT", "SINGLE"

        def __init__(self, identity, *_):
            self.hash = identity.dest_hash


class FakeLXMF:
    LXMessage = FakeLXMessage


class FakeRouter:
    def __init__(self):
        self.outbound, self.announces = [], []

    def handle_outbound(self, message):
        self.outbound.append(message)

    def announce(self, dest_hash, attached_interface=None):
        self.announces.append(attached_interface)


class FakeDest:
    def __init__(self, hex_hash):
        self.hash = bytes.fromhex(hex_hash)


class Inbound:
    def __init__(self, title, content, source_hex, *, validated=True, reason=None, packed=None):
        self._title, self.content = title, content.encode("utf-8")
        self.source_hash = bytes.fromhex(source_hex)
        self.signature_validated = validated
        self.unverified_reason = reason
        if packed is not None:
            self.packed = packed

    def title_as_string(self):
        return self._title


def make(label, own_hash, node, sched, *, ack_timeout=60.0, ack_after_proof=15.0):
    t = LxmfTransport.__new__(LxmfTransport)
    t._RNS, t._LXMF = FakeRNS, FakeLXMF
    t.label, t.on_message, t.on_peer = label, (node.receive if node else None), None
    t.ack_timeout, t.ack_after_proof = ack_timeout, ack_after_proof
    t._pending, t._pending_lock, t._scheduler = {}, threading.Lock(), sched
    t.router, t.destination = FakeRouter(), FakeDest(own_hash)
    return t


def wait_until(pred, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def env(tmp_path):
    FakeTransportNS.path_requests = []
    FakeTransportNS.interfaces = []
    FakeRNS.Identity.known = None
    FakeLXMessage.unpack_results = {}
    sched = DeadlineScheduler()
    a = RelayNode("A", ReportStore(tmp_path / "a.db"), None, clock=Clock())
    b = RelayNode("B", ReportStore(tmp_path / "b.db"), None, clock=Clock())
    yield a, b, sched
    sched.close()
    a.store.close()
    b.store.close()


# ---------------------------------------------------------------------- #
# Retry promptly when the LXMF proof arrives but the ACK does not
# ---------------------------------------------------------------------- #
def test_proof_without_ack_retries_after_ack_after_proof_not_full_timeout(env):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched, ack_timeout=60.0, ack_after_proof=0.05)
    a.transport = ta
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "trapped")
    assert a.flush() == 1
    [msg] = ta.router.outbound
    assert sched.pending() == 1

    msg.prove()  # bytes arrived; the receiver then dropped it (no ACK)
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT  # proof is not delivery
    assert sched.pending() == 1  # still exactly one deadline for this attempt
    assert wait_until(lambda: a.store.delivery_status(r.id, B_HASH) == FAILED, 1.0)
    assert ta._pending == {} and sched.pending() == 0


def test_proof_then_ack_is_delivered_and_clears_deadline(env):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched, ack_after_proof=0.05)
    a.transport = ta
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    [msg] = ta.router.outbound
    msg.prove()
    ta._on_lxmf_message(Inbound(ACK_TITLE, r.id, B_HASH))
    assert a.store.delivery_status(r.id, B_HASH) == DELIVERED
    assert sched.pending() == 0
    time.sleep(0.1)  # the shortened deadline must not fire afterwards
    assert a.store.delivery_status(r.id, B_HASH) == DELIVERED


def test_proof_never_extends_a_sooner_deadline(env):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched, ack_timeout=0.05, ack_after_proof=30.0)
    a.transport = ta
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    ta.router.outbound[0].prove()
    assert wait_until(lambda: a.store.delivery_status(r.id, B_HASH) == FAILED, 1.0)


def test_stale_proof_from_superseded_attempt_is_ignored(env):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched, ack_timeout=60.0, ack_after_proof=0.05)
    a.transport = ta
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    a.flush()
    first = ta.router.outbound[0]
    first.failed_callback(first)  # LXMF gives up on attempt 1
    assert a.flush() == 1  # attempt 2
    first.prove()  # late proof for attempt 1 must not shorten attempt 2
    time.sleep(0.15)
    assert a.store.delivery_status(r.id, B_HASH) == INFLIGHT
    assert sched.pending() == 1


# ---------------------------------------------------------------------- #
# Unknown sender: still dropped, never ACKed, but its path is requested
# ---------------------------------------------------------------------- #
def test_unknown_sender_is_dropped_unacked_and_path_requested_once(env):
    a, b, sched = env
    tb = make("B", B_HASH, b, sched)
    r = a.create_report("help", "x")
    for _ in range(3):
        tb._on_lxmf_message(Inbound(TITLE, r.to_bytes().decode(), A_HASH, validated=False,
                                    reason=FakeLXMessage.SOURCE_UNKNOWN))
    assert not b.store.has_report(r.id)
    assert tb.router.outbound == []  # no ACK
    assert FakeTransportNS.path_requests == [bytes.fromhex(A_HASH)]  # rate-limited


def test_invalid_signature_does_not_trigger_path_request(env):
    a, b, sched = env
    tb = make("B", B_HASH, b, sched)
    r = a.create_report("help", "x")
    tb._on_lxmf_message(Inbound(TITLE, r.to_bytes().decode(), A_HASH, validated=False,
                                reason=FakeLXMessage.SIGNATURE_INVALID))
    assert not b.store.has_report(r.id)
    assert tb.router.outbound == []
    assert FakeTransportNS.path_requests == []


# ---------------------------------------------------------------------- #
# Announce back to new / not-recently-heard peers before offering reports
# ---------------------------------------------------------------------- #
def test_announces_back_before_offering_reports_to_a_new_peer(env, monkeypatch):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched)
    order = []
    ta.router.announce = lambda h, attached_interface=None: order.append("announce")
    ta.on_peer = lambda h, label: order.append(("peer", label))
    ta._on_announce(bytes.fromhex(B_HASH), b"B")
    assert order == ["announce", ("peer", "B")]


def test_announce_back_converges_and_is_rate_limited(env, monkeypatch):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched)
    assert ta._announce_back(B_HASH, "B") is True  # new peer
    assert ta._announce_back(B_HASH, "B") is False  # heard just now: fresh
    assert ta._announce_back("cc" * 16, "C") is False  # global floor (2 s)
    monkeypatch.setattr(lxmf_transport, "ANNOUNCE_BACK_MIN_INTERVAL", 0.0)
    ta.peer_fresh_seconds = 0.0
    time.sleep(0.01)
    assert ta._announce_back(B_HASH, "B") is True  # not heard "recently" any more


# ---------------------------------------------------------------------- #
# Announce on interfaces that came up (TCP reconnect, new server client)
# ---------------------------------------------------------------------- #
class Iface:
    def __init__(self, name, online):
        self.name, self.online = name, online

    def __repr__(self):
        return self.name


def test_poll_interfaces_announces_on_reconnect_and_new_clients(env):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched)
    client = Iface("client", online=False)  # e.g. B was down when we started
    server = Iface("server", online=True)
    FakeTransportNS.interfaces = [client, server]

    assert ta.poll_interfaces() == 0  # first poll only records state
    assert ta.poll_interfaces() == 0  # nothing changed

    client.online = True  # TCP client reconnected
    assert ta.poll_interfaces() == 1
    assert ta.router.announces == [client]

    spawned = Iface("spawned", online=True)  # a peer connected to our server
    FakeTransportNS.interfaces.append(spawned)
    assert ta.poll_interfaces() == 1
    assert ta.router.announces == [client, spawned]

    client.online = False
    assert ta.poll_interfaces() == 0
    client.online = True  # reconnects again
    assert ta.poll_interfaces() == 1
    assert ta.router.announces == [client, spawned, client]


# ---------------------------------------------------------------------- #
# Hold reports back until our own announce (identity) can go out
# ---------------------------------------------------------------------- #
def test_relay_holds_reports_until_own_announce_stamp_is_ready(env, monkeypatch):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched)
    monkeypatch.setattr(FakeTransportNS, "STAMP_DESTINATIONS", True, raising=False)
    ta.destination.stamp = None  # Reticulum still computing our announce stamp
    a.transport = ta
    a.store.upsert_peer(B_HASH, "B", now=NOW)
    r = a.create_report("help", "x")
    assert ta.ready() is False
    assert a.flush() == 0
    assert ta.router.outbound == []
    assert a.store.delivery_status(r.id, B_HASH) is None  # not burnt as a failed attempt

    ta.destination.stamp = b"stamp"
    assert ta.ready() is True
    assert a.flush() == 1


def test_ready_when_reticulum_does_not_stamp_announces(env):
    a, _, sched = env
    ta = make("A", A_HASH, a, sched)
    ta.destination.stamp = None
    assert ta.ready() is True  # FakeTransportNS has no STAMP_DESTINATIONS


# ---------------------------------------------------------------------- #
# Unknown sender: hold the signed bytes, verify once the identity arrives
# ---------------------------------------------------------------------- #
def _unknown(r, packed):
    return Inbound(TITLE, r.to_bytes().decode(), A_HASH, validated=False,
                   reason=FakeLXMessage.SOURCE_UNKNOWN, packed=packed)


def test_held_message_is_verified_and_acked_once_sender_identity_arrives(env):
    a, b, sched = env
    FakeRNS.Identity.known = set()  # B has not heard A's announce yet
    tb = make("B", B_HASH, b, sched)
    r = a.create_report("help", "trapped")
    packed = b"signed-lxmf-bytes-1"
    tb._on_lxmf_message(_unknown(r, packed))
    assert not b.store.has_report(r.id) and tb.router.outbound == []  # not accepted yet
    assert tb.retry_held() == 0  # identity still unknown: nothing happens
    assert not b.store.has_report(r.id) and tb.router.outbound == []

    # A's announce arrives; LXMF's re-check of the same bytes now validates.
    FakeRNS.Identity.known = {bytes.fromhex(A_HASH)}
    FakeLXMessage.unpack_results[packed] = lambda: Inbound(TITLE, r.to_bytes().decode(), A_HASH)
    assert tb.retry_held() == 1
    assert b.store.has_report(r.id)
    [ack] = tb.router.outbound
    assert (ack.title, ack.content) == (ACK_TITLE, r.id)
    assert tb.retry_held() == 0  # handled exactly once


def test_held_message_with_bad_signature_is_dropped_after_recheck(env):
    a, b, sched = env
    FakeRNS.Identity.known = set()
    tb = make("B", B_HASH, b, sched)
    r = a.create_report("help", "forged")
    packed = b"forged-bytes"
    tb._on_lxmf_message(_unknown(r, packed))
    FakeRNS.Identity.known = {bytes.fromhex(A_HASH)}
    FakeLXMessage.unpack_results[packed] = lambda: Inbound(
        TITLE, r.to_bytes().decode(), A_HASH, validated=False,
        reason=FakeLXMessage.SIGNATURE_INVALID, packed=packed)
    assert tb.retry_held() == 1
    assert not b.store.has_report(r.id)
    assert tb.router.outbound == []  # never ACKed
    assert tb.retry_held() == 0  # and not held again


def test_invalid_signature_is_never_held(env):
    a, b, sched = env
    tb = make("B", B_HASH, b, sched)
    r = a.create_report("help", "x")
    tb._on_lxmf_message(Inbound(TITLE, r.to_bytes().decode(), A_HASH, validated=False,
                                reason=FakeLXMessage.SIGNATURE_INVALID, packed=b"p"))
    assert not tb.__dict__.get("_held")


def test_held_messages_are_bounded_and_expire(env, monkeypatch):
    a, b, sched = env
    FakeRNS.Identity.known = set()
    tb = make("B", B_HASH, b, sched)
    r = a.create_report("help", "x")
    monkeypatch.setattr(lxmf_transport, "HELD_MAX_MESSAGES", 3)
    for i in range(5):
        tb._on_lxmf_message(_unknown(r, f"bytes-{i}".encode()))
    assert list(tb._held) == [b"bytes-2", b"bytes-3", b"bytes-4"]  # oldest evicted
    tb._on_lxmf_message(_unknown(r, b"x" * (lxmf_transport.HELD_MAX_BYTES + 1)))
    assert len(tb._held) == 3  # oversized message not held

    monkeypatch.setattr(lxmf_transport, "HELD_SECONDS", -1.0)
    tb._on_lxmf_message(_unknown(r, b"late"))
    assert b"late" in tb._held
    tb.retry_held()
    assert b"late" not in tb._held  # expired and discarded, never ingested
    assert not b.store.has_report(r.id)
