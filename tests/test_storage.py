import pytest

from going_dark.report import MAX_HOPS, Report, ValidationError
from going_dark.storage import DELIVERED, FAILED, INFLIGHT, RECEIVED, ReportStore

NOW = 1_800_000_000


def mk(category="help", text="msg", trail=("A",), created=NOW, ttl=3600):
    data = {
        "v": 1,
        "id": Report.create(category, text, "A", now=created).id,
        "category": category,
        "text": text,
        "created_at": created,
        "expires_at": created + ttl,
        "hop_trail": list(trail),
    }
    return Report.from_dict(data, now=created)


@pytest.fixture
def store(tmp_path):
    s = ReportStore(tmp_path / "node" / "reports.sqlite3")
    yield s
    s.close()


def test_add_and_get(store):
    r = mk(text="hello")
    assert store.add_report(r, now=NOW) is True
    assert store.has_report(r.id)
    assert store.get_report(r.id) == r
    assert store.get_report("00000000-0000-4000-8000-000000000000") is None


def test_duplicate_prevented(store):
    r = mk()
    assert store.add_report(r, now=NOW) is True
    assert store.add_report(r, now=NOW) is False
    # Same id with a longer trail (arrived by another path) is still a duplicate.
    assert store.add_report(r.with_hop("B"), received_from="peer", now=NOW) is False
    assert store.count() == 1
    assert store.get_report(r.id).hop_trail == ("A",)  # first copy kept


def test_persistence_across_reopen(tmp_path):
    path = tmp_path / "db.sqlite3"
    s1 = ReportStore(path)
    r = mk()
    s1.add_report(r, now=NOW)
    s1.upsert_peer("aa", "B", now=NOW)
    s1.mark_delivery(r.id, "aa", DELIVERED, now=NOW)
    s1.close()
    s2 = ReportStore(path)
    assert s2.get_report(r.id) == r
    assert s2.list_peers() == [("aa", "B", NOW)]
    assert s2.delivery_status(r.id, "aa") == DELIVERED
    assert s2.add_report(r, now=NOW) is False
    s2.close()


def test_expired_report_rejected(store):
    r = mk(ttl=60)
    with pytest.raises(ValidationError):
        store.add_report(r, now=NOW + 60)
    assert store.count() == 0


def test_list_active_filters_expired_and_sorts(store):
    resource = mk("resource", created=NOW)
    hazard = mk("hazard", created=NOW - 10)
    help_old = mk("help", created=NOW - 20)
    short = mk("help", created=NOW, ttl=60)
    for r in (resource, hazard, help_old, short):
        store.add_report(r, now=NOW)
    assert store.list_active(now=NOW) == [short, help_old, hazard, resource]
    assert store.list_active(now=NOW + 60) == [help_old, hazard, resource]


def test_purge_expired_removes_rows_and_deliveries(store):
    keep, drop = mk(ttl=3600), mk(ttl=60)
    store.add_report(keep, now=NOW)
    store.add_report(drop, received_from="bb", now=NOW)
    assert store.delivery_status(drop.id, "bb") == RECEIVED
    assert store.purge_expired(now=NOW + 60) == 1
    assert not store.has_report(drop.id)
    assert store.delivery_status(drop.id, "bb") is None
    assert store.has_report(keep.id)
    # Purged expired report cannot be re-ingested.
    with pytest.raises(ValidationError):
        store.add_report(drop, now=NOW + 61)


def test_received_from_never_echoed(store):
    r = mk()
    store.add_report(r.with_hop("B"), received_from="peerA", now=NOW)
    store.upsert_peer("peerA", "A", now=NOW)
    store.upsert_peer("peerC", "C", now=NOW)
    assert store.pending_for_peer("peerA", "A", now=NOW) == []
    assert [x.id for x in store.pending_for_peer("peerC", "C", now=NOW)] == [r.id]


def test_pending_skips_peer_label_in_trail_and_hop_limit(store):
    via_c = mk(trail=("A", "C"))
    full = mk(trail=tuple(f"n{i}" for i in range(MAX_HOPS)))
    store.add_report(via_c, now=NOW)
    store.add_report(full, now=NOW)
    assert store.pending_for_peer("cc", "C", now=NOW) == []
    assert store.pending_for_peer("dd", "D", now=NOW) == [via_c]


def test_pending_skips_expired(store):
    r = mk(ttl=60)
    store.add_report(r, now=NOW)
    assert store.pending_for_peer("cc", "C", now=NOW + 60) == []


def test_delivery_state_machine(store):
    r = mk()
    store.add_report(r, now=NOW)
    store.mark_delivery(r.id, "cc", INFLIGHT, now=NOW)
    assert store.pending_for_peer("cc", "C", now=NOW) == []
    store.mark_delivery(r.id, "cc", FAILED, now=NOW)
    assert store.pending_for_peer("cc", "C", now=NOW) == [r]
    store.mark_delivery(r.id, "cc", INFLIGHT, now=NOW)
    store.mark_delivery(r.id, "cc", DELIVERED, now=NOW)
    # Terminal state is sticky: a late failure callback must not undo it.
    store.mark_delivery(r.id, "cc", FAILED, now=NOW)
    assert store.delivery_status(r.id, "cc") == DELIVERED
    assert store.pending_for_peer("cc", "C", now=NOW) == []


def test_max_attempts_and_reset_failed(store):
    r = mk()
    store.add_report(r, now=NOW)
    for _ in range(3):
        store.mark_delivery(r.id, "cc", INFLIGHT, now=NOW)
        store.mark_delivery(r.id, "cc", FAILED, now=NOW)
    assert store.pending_for_peer("cc", "C", max_attempts=3, now=NOW) == []
    assert store.reset_failed("cc") == 1
    assert store.pending_for_peer("cc", "C", max_attempts=3, now=NOW) == [r]


def test_reset_inflight_after_crash(store):
    r = mk()
    store.add_report(r, now=NOW)
    store.mark_delivery(r.id, "cc", INFLIGHT, now=NOW)
    assert store.reset_inflight() == 1
    assert store.delivery_status(r.id, "cc") == FAILED


def test_mark_delivery_for_purged_report_is_noop(store):
    store.mark_delivery("00000000-0000-4000-8000-000000000000", "cc", DELIVERED, now=NOW)
    assert store.delivery_status("00000000-0000-4000-8000-000000000000", "cc") is None


def test_upsert_peer(store):
    assert store.upsert_peer("aa", "A", now=NOW) is True
    assert store.upsert_peer("aa", "A2", now=NOW + 5) is False
    assert store.list_peers() == [("aa", "A2", NOW + 5)]
    assert store.peer_label("aa") == "A2"
    assert store.peer_label("zz") is None


def test_second_connection_sees_writes(tmp_path):
    """The CLI writes to a running node's DB through a second connection."""
    path = tmp_path / "db.sqlite3"
    daemon, cli = ReportStore(path), ReportStore(path)
    r = mk()
    cli.add_report(r, now=NOW)
    assert daemon.has_report(r.id)
    daemon.close()
    cli.close()
