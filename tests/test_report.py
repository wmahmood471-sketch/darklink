import json
import uuid

import pytest

from going_dark.report import (
    CLOCK_SKEW_SECONDS,
    MAX_ENCODED_BYTES,
    MAX_HOPS,
    MAX_TEXT_CHARS,
    MAX_TTL_SECONDS,
    Report,
    ValidationError,
    sort_reports,
)

NOW = 1_800_000_000


def base(**overrides):
    data = {
        "v": 1,
        "id": str(uuid.uuid4()),
        "category": "help",
        "text": "Trapped on 2nd floor",
        "lat": 51.5,
        "lon": -0.12,
        "created_at": NOW,
        "expires_at": NOW + 3600,
        "hop_trail": ["A"],
    }
    data.update(overrides)
    return data


def test_create_produces_valid_report():
    r = Report.create("Hazard", "  Gas leak  ", "A", lat=1.0, lon=2.0, ttl_seconds=600, now=NOW)
    assert r.category == "hazard"
    assert r.text == "Gas leak"
    assert r.hop_trail == ("A",)
    assert r.origin == "A"
    assert r.expires_at - r.created_at == 600
    uuid.UUID(r.id)


def test_roundtrip_bytes():
    r = Report.create("resource", "Water at school", "node-1", now=NOW)
    assert Report.from_bytes(r.to_bytes(), now=NOW) == r


@pytest.mark.parametrize("category", ["help", "HAZARD", " Resource "])
def test_category_normalised(category):
    assert Report.from_dict(base(category=category), now=NOW).category == category.strip().lower()


@pytest.mark.parametrize(
    "overrides",
    [
        {"category": "rescue"},
        {"category": 1},
        {"text": ""},
        {"text": "   "},
        {"text": "x" * (MAX_TEXT_CHARS + 1)},
        {"text": "bad\x00byte"},
        {"text": 5},
        {"lat": 10.0, "lon": None},
        {"lat": None, "lon": 10.0},
        {"lat": 91.0},
        {"lon": -181.0},
        {"lat": float("nan")},
        {"lat": True},
        {"lat": "51.5"},
        {"created_at": "now"},
        {"created_at": True},
        {"created_at": 1.5},
        {"created_at": 0, "expires_at": 3600},
        {"expires_at": NOW + 30},
        {"expires_at": NOW - 1},
        {"expires_at": NOW + MAX_TTL_SECONDS + 1},
        {"created_at": NOW + CLOCK_SKEW_SECONDS + 1, "expires_at": NOW + CLOCK_SKEW_SECONDS + 3600},
        {"id": "not-a-uuid"},
        {"id": "{" + str(uuid.uuid4()) + "}"},
        {"id": 123},
        {"v": 2},
        {"v": True},
        {"hop_trail": []},
        {"hop_trail": "A"},
        {"hop_trail": ["has space"]},
        {"hop_trail": [""]},
        {"hop_trail": ["x" * 33]},
        {"hop_trail": [f"n{i}" for i in range(MAX_HOPS + 1)]},
        {"extra": "field"},
    ],
)
def test_invalid_reports_rejected(overrides):
    with pytest.raises(ValidationError):
        Report.from_dict(base(**overrides), now=NOW)


@pytest.mark.parametrize("field", ["id", "category", "text", "created_at", "expires_at", "hop_trail", "v"])
def test_missing_required_field(field):
    data = base()
    del data[field]
    with pytest.raises(ValidationError):
        Report.from_dict(data, now=NOW)


def test_location_is_optional():
    r = Report.from_dict(base(lat=None, lon=None), now=NOW)
    assert r.lat is None and r.lon is None
    data = base()
    del data["lat"], data["lon"]
    assert Report.from_dict(data, now=NOW).lat is None


def test_uppercase_uuid_normalised():
    rid = str(uuid.uuid4())
    assert Report.from_dict(base(id=rid.upper()), now=NOW).id == rid


def test_clock_skew_tolerated():
    created = NOW + CLOCK_SKEW_SECONDS
    r = Report.from_dict(base(created_at=created, expires_at=created + 3600), now=NOW)
    assert r.created_at == created


def test_non_json_and_oversize_payloads_rejected():
    for payload in (b"not json", b"\xff\xfe", b"[]", b"null"):
        with pytest.raises(ValidationError):
            Report.from_bytes(payload, now=NOW)
    with pytest.raises(ValidationError):
        Report.from_bytes(b" " * (MAX_ENCODED_BYTES + 1), now=NOW)


def test_worst_case_report_fits_size_limit():
    # Largest report the field limits allow must still fit in one message.
    data = base(text="\U0001F6A8" * MAX_TEXT_CHARS, hop_trail=["x" * 32] * MAX_HOPS)
    r = Report.from_dict(data, now=NOW)
    assert len(r.to_bytes()) <= MAX_ENCODED_BYTES


def test_encoded_size_limit_enforced_on_dict(monkeypatch):
    import going_dark.report as report_mod

    data = base(text="y" * 200)
    assert len(json.dumps(data).encode()) > 300
    monkeypatch.setattr(report_mod, "MAX_ENCODED_BYTES", 300)
    with pytest.raises(ValidationError):
        Report.from_dict(data, now=NOW)


def test_expiry_boundary():
    r = Report.from_dict(base(), now=NOW)
    assert not r.is_expired(r.expires_at - 1)
    assert r.is_expired(r.expires_at)


def test_with_hop_appends_and_enforces_limit():
    r = Report.from_dict(base(), now=NOW)
    r2 = r.with_hop("B")
    assert r2.hop_trail == ("A", "B") and r.hop_trail == ("A",)
    assert r2.id == r.id
    full = Report.from_dict(base(hop_trail=[f"n{i}" for i in range(MAX_HOPS)]), now=NOW)
    with pytest.raises(ValidationError):
        full.with_hop("B")
    with pytest.raises(ValidationError):
        r.with_hop("bad label")


def test_sort_help_and_hazard_before_resource_newest_first():
    mk = lambda cat, t: Report.from_dict(base(category=cat, created_at=t, expires_at=t + 3600), now=NOW)
    reports = [mk("resource", NOW), mk("hazard", NOW - 5), mk("help", NOW - 10), mk("help", NOW)]
    ordered = sort_reports(reports)
    assert [(r.category, r.created_at) for r in ordered] == [
        ("help", NOW), ("help", NOW - 10), ("hazard", NOW - 5), ("resource", NOW)
    ]
