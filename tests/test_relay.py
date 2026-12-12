"""Relay logic over an in-memory network (no Reticulum).

These tests check the store-and-forward *rules*. The real Reticulum/LXMF
path is covered by tests/test_lxmf_simulation.py.
"""

import json

import pytest

from going_dark.relay import RelayNode
from going_dark.report import MAX_HOPS, Report
from going_dark.storage import DELIVERED, FAILED, INFLIGHT, ReportStore

NOW = 1_800_000_000


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


class FakeNetwork:
    """Nodes, online flags and undirected links. Delivery is synchronous."""

    def __init__(self):
        self.nodes = {}
        self.online = set()
        self.links = set()
        self.sent = []  # (src, dst, report_id)

    def link(self, a, b):
        self.links.add(frozenset((a, b)))

    def reachable(self, a, b):
        return a in self.online and b in self.online and frozenset((a, b)) in self.links

    def announce(self, src):
        """``src`` announces itself to every reachable neighbour."""
        for dst, node in list(self.nodes.items()):
            if dst != src and self.reachable(src, dst):
                node.peer_seen(src, self.nodes[src].label)


class FakeTransport:
    def __init__(self, net, me):
        self.net, self.me = net, me

    def send(self, peer_hash, payload, on_delivered, on_failed):
        if not self.net.reachable(self.me, peer_hash):
            on_failed()
            return
        self.net.sent.append((self.me, peer_hash, json.loads(payload)["id"]))
        result = self.net.nodes[peer_hash].receive(payload, self.me)
        # Mirrors the LXMF transport: only an application ACK (sent after the
        # receiver committed the report) counts as delivery.
        if result.committed:
            on_delivered()
        else:
            on_failed()


class SilentTransport:
    """Accepts sends but never reports an outcome (e.g. process killed)."""

    def __init__(self):
        self.calls = []

    def send(self, peer_hash, payload, on_delivered, on_failed):
        self.calls.append(peer_hash)


@pytest.fixture
def env(tmp_path):
    net, clock = FakeNetwork(), Clock()

    def make(label, online=True):
        store = ReportStore(tmp_path / f"{label}.sqlite3")
        node = RelayNode(label, store, FakeTransport(net, label), clock=clock)
        net.nodes[label] = node
        if online:
            net.online.add(label)
        return node

    yield net, clock, make
    for node in net.nodes.values():
        node.store.close()


def test_a_to_b_to_c_store_and_forward_with_restart(env, tmp_path):
    net, clock, make = env
    net.link("A", "B")
    net.link("B", "C")
    a, b = make("A"), make("B")
    make("C", online=False)

    net.announce("A")
    net.announce("B")
    report = a.create_report("help", "Two people trapped", lat=51.5, lon=-0.1)
    assert a.flush() == 1
    assert b.store.get_report(report.id).hop_trail == ("A", "B")
    assert a.store.delivery_status(report.id, "B") == DELIVERED

    # A goes offline for good; B is restarted (new process, same database).
    net.online.discard("A")
    b.store.close()
    b = RelayNode("B", ReportStore(tmp_path / "B.sqlite3"), FakeTransport(net, "B"), clock=clock)
    net.nodes["B"] = b

    # C comes online later and announces; B forwards from its store.
    net.online.add("C")
    clock.t += 600
    net.announce("C")
    c_report = net.nodes["C"].store.get_report(report.id)
    assert c_report is not None
    assert c_report.hop_trail == ("A", "B", "C")
    assert c_report.text == "Two people trapped"
    assert ("A", "C", report.id) not in net.sent


def test_no_echo_back_to_sender(env):
    net, clock, make = env
    net.link("A", "B")
    a, b = make("A"), make("B")
    net.announce("A")
    net.announce("B")
    a.create_report("hazard", "Bridge out")
    a.flush()
    assert b.flush() == 0
    assert a.flush() == 0
    assert len(net.sent) == 1


def test_duplicate_via_two_paths_stored_once(env):
    net, clock, make = env
    for x, y in (("A", "B"), ("A", "D"), ("B", "C"), ("D", "C")):
        net.link(x, y)
    a, b, c, d = make("A"), make("B"), make("C"), make("D")
    for n in "ABCD":
        net.announce(n)
    r = a.create_report("help", "Need insulin")
    a.flush()
    b.flush()
    d.flush()
    assert c.store.count() == 1
    stored = c.store.get_report(r.id)
    assert stored.hop_trail in (("A", "B", "C"), ("A", "D", "C"))
    # C knows both B and D have it, and A is in the trail: nothing to send.
    assert c.flush() == 0


def test_receive_duplicate_returns_duplicate(env):
    net, clock, make = env
    b = make("B")
    r = Report.create("help", "x", "A", now=NOW)
    assert b.receive(r.to_bytes(), "A").status == "stored"
    assert b.receive(r.to_bytes(), "A").status == "duplicate"
    assert b.store.count() == 1


def test_failed_delivery_retried_when_peer_returns(env):
    net, clock, make = env
    net.link("B", "C")
    b, c = make("B"), make("C")
    net.announce("C")  # B learns about C
    net.online.discard("C")
    r = b.create_report("resource", "Generator at depot")
    assert b.flush() == 1
    assert b.store.delivery_status(r.id, "C") == FAILED
    assert not c.store.has_report(r.id)

    net.online.add("C")
    net.announce("C")
    assert c.store.has_report(r.id)
    assert b.store.delivery_status(r.id, "C") == DELIVERED


def test_attempt_budget_resets_on_new_announce(env):
    net, clock, make = env
    net.link("B", "C")
    b, c = make("B"), make("C")
    b.max_attempts = 2
    net.announce("C")
    net.online.discard("C")
    r = b.create_report("help", "x")
    b.flush()
    b.flush()
    assert b.flush() == 0  # budget exhausted
    net.online.add("C")
    net.announce("C")  # fresh announce -> budget reset -> delivered
    assert c.store.has_report(r.id)


def test_expired_reports_not_forwarded_or_accepted(env):
    net, clock, make = env
    net.link("A", "B")
    a, b = make("A"), make("B")
    net.announce("B")
    r = a.create_report("hazard", "Flooding", ttl_seconds=60)
    clock.t += 60
    assert a.flush() == 0
    assert b.receive(r.to_bytes(), "A").status == "rejected"
    assert a.purge_expired() == 1
    assert not b.store.has_report(r.id)


@pytest.mark.parametrize(
    "payload",
    [b"garbage", b"{}", json.dumps({"v": 1}).encode(), b"\x00" * 10],
)
def test_invalid_payloads_rejected(env, payload):
    net, clock, make = env
    b = make("B")
    result = b.receive(payload, "A")
    assert result.status == "rejected"
    assert result.reason
    assert b.store.count() == 0


def test_loop_rejected_when_own_label_in_trail(env):
    net, clock, make = env
    b = make("B")
    r = Report.create("help", "x", "A", now=NOW).with_hop("B").with_hop("C")
    assert b.receive(r.to_bytes(), "C").status == "rejected"
    assert b.store.count() == 0


def test_hop_limit(env):
    net, clock, make = env
    b = make("B")
    data = Report.create("help", "x", "n0", now=NOW).to_dict()
    data["hop_trail"] = [f"n{i}" for i in range(MAX_HOPS)]
    result = b.receive(json.dumps(data).encode(), "n15")
    assert result.status == "rejected"
    assert "hop" in result.reason


def test_inflight_sends_retried_after_restart(tmp_path):
    clock = Clock()
    path = tmp_path / "B.sqlite3"
    silent = SilentTransport()
    b = RelayNode("B", ReportStore(path), silent, clock=clock)
    b.store.upsert_peer("C", "C", now=NOW)
    r = b.create_report("help", "x")
    assert b.flush() == 1
    assert b.store.delivery_status(r.id, "C") == INFLIGHT
    assert b.flush() == 0  # still in flight, not re-sent
    b.store.close()

    b2 = RelayNode("B", ReportStore(path), silent, clock=clock)  # simulated crash + restart
    assert b2.store.delivery_status(r.id, "C") == FAILED
    assert b2.flush() == 1
    assert silent.calls == ["C", "C"]
    b2.store.close()


def test_transport_exception_marks_failed(tmp_path):
    class Boom:
        def send(self, *a):
            raise RuntimeError("no path")

    b = RelayNode("B", ReportStore(tmp_path / "b.db"), Boom(), clock=Clock())
    b.store.upsert_peer("C", "C", now=NOW)
    r = b.create_report("help", "x")
    b.flush()
    assert b.store.delivery_status(r.id, "C") == FAILED
    b.store.close()


def test_priority_order_of_forwarding(env):
    net, clock, make = env
    net.link("A", "B")
    a, b = make("A"), make("B")
    res = a.create_report("resource", "food")
    clock.t += 1
    haz = a.create_report("hazard", "fire")
    hlp = a.create_report("help", "trapped")
    net.announce("B")  # triggers flush to B
    assert [rid for _, _, rid in net.sent] == [hlp.id, haz.id, res.id]


def test_on_report_callback(env, tmp_path):
    seen = []
    b = RelayNode("B", ReportStore(tmp_path / "cb.db"), None, clock=Clock(), on_report=seen.append)
    r = Report.create("help", "x", "A", now=NOW)
    b.receive(r.to_bytes(), "A")
    b.receive(r.to_bytes(), "A")
    assert [x.id for x in seen] == [r.id]
    assert b.flush() == 0  # no transport configured
    b.store.close()
