"""Emergency report data model, validation and wire encoding.

A report is a small, self-contained JSON object that must fit comfortably in a
single LXMF message (and, later, a single QR code). The wire format is
versioned with the ``v`` field.

Time values are integer Unix epoch seconds (UTC). Offline devices drift, so a
report whose ``created_at`` is slightly in the future (up to
``CLOCK_SKEW_SECONDS``) is still accepted.
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = 1

CATEGORIES = ("help", "hazard", "resource")
# Lower number = higher priority when listing / forwarding.
CATEGORY_PRIORITY = {"help": 0, "hazard": 1, "resource": 2}

MAX_TEXT_CHARS = 280
MAX_HOPS = 16
MAX_LABEL_CHARS = 32
LABEL_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")

CLOCK_SKEW_SECONDS = 10 * 60
DEFAULT_TTL_SECONDS = 24 * 60 * 60
MIN_TTL_SECONDS = 60
MAX_TTL_SECONDS = 7 * 24 * 60 * 60
MAX_ENCODED_BYTES = 2048

_FIELDS = (
    "v",
    "id",
    "category",
    "text",
    "lat",
    "lon",
    "created_at",
    "expires_at",
    "hop_trail",
)
_REQUIRED = ("v", "id", "category", "text", "created_at", "expires_at", "hop_trail")


class ValidationError(ValueError):
    """Raised when a report fails validation."""


@dataclass(frozen=True)
class Report:
    id: str
    category: str
    text: str
    created_at: int
    expires_at: int
    hop_trail: tuple[str, ...]
    lat: float | None = None
    lon: float | None = None
    v: int = SCHEMA_VERSION

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #
    @classmethod
    def create(
        cls,
        category: str,
        text: str,
        origin_label: str,
        *,
        lat: float | None = None,
        lon: float | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        now: float | None = None,
    ) -> "Report":
        """Create and validate a brand-new report originating at ``origin_label``."""
        now_i = int(time.time() if now is None else now)
        data = {
            "v": SCHEMA_VERSION,
            "id": str(uuid.uuid4()),
            "category": category,
            "text": text,
            "lat": lat,
            "lon": lon,
            "created_at": now_i,
            "expires_at": now_i + int(ttl_seconds),
            "hop_trail": [origin_label],
        }
        return cls.from_dict(data, now=now_i)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, now: float | None = None) -> "Report":
        """Validate an untrusted mapping and return a normalised ``Report``.

        ``now`` is used for time checks; pass ``None`` to use the current clock.
        Expiry is *not* checked here (see :meth:`is_expired`) so that stored
        records can be loaded and inspected; ingestion paths must check it.
        """
        if not isinstance(data, Mapping):
            raise ValidationError("report must be a JSON object")

        unknown = set(data) - set(_FIELDS)
        if unknown:
            raise ValidationError(f"unknown field(s): {sorted(unknown)}")
        missing = [k for k in _REQUIRED if k not in data]
        if missing:
            raise ValidationError(f"missing field(s): {missing}")

        v = data["v"]
        if _not_int(v) or v != SCHEMA_VERSION:
            raise ValidationError(f"unsupported schema version: {v!r}")

        rid = data["id"]
        if not isinstance(rid, str):
            raise ValidationError("id must be a string")
        try:
            parsed = uuid.UUID(rid)
        except ValueError as exc:
            raise ValidationError("id must be a UUID") from exc
        if str(parsed) != rid.lower():
            raise ValidationError("id must be a canonical UUID string")
        rid = str(parsed)

        category = data["category"]
        if not isinstance(category, str) or category.strip().lower() not in CATEGORIES:
            raise ValidationError(f"category must be one of {CATEGORIES}")
        category = category.strip().lower()

        text = data["text"]
        if not isinstance(text, str):
            raise ValidationError("text must be a string")
        text = text.strip()
        if not text:
            raise ValidationError("text must not be empty")
        if len(text) > MAX_TEXT_CHARS:
            raise ValidationError(f"text longer than {MAX_TEXT_CHARS} characters")
        if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in text):
            raise ValidationError("text contains control characters")

        lat = data.get("lat")
        lon = data.get("lon")
        if (lat is None) != (lon is None):
            raise ValidationError("lat and lon must be given together")
        if lat is not None:
            lat = _coord(lat, "lat", 90.0)
            lon = _coord(lon, "lon", 180.0)

        created_at = data["created_at"]
        expires_at = data["expires_at"]
        if _not_int(created_at) or _not_int(expires_at):
            raise ValidationError("created_at and expires_at must be integers")
        if created_at <= 0:
            raise ValidationError("created_at must be positive")
        ttl = expires_at - created_at
        if ttl < MIN_TTL_SECONDS:
            raise ValidationError(f"expires_at must be at least {MIN_TTL_SECONDS}s after created_at")
        if ttl > MAX_TTL_SECONDS:
            raise ValidationError(f"lifetime longer than {MAX_TTL_SECONDS}s")
        now_i = int(time.time() if now is None else now)
        if created_at > now_i + CLOCK_SKEW_SECONDS:
            raise ValidationError("created_at is too far in the future")

        hop_trail = data["hop_trail"]
        if not isinstance(hop_trail, (list, tuple)) or not hop_trail:
            raise ValidationError("hop_trail must be a non-empty list")
        if len(hop_trail) > MAX_HOPS:
            raise ValidationError(f"hop_trail longer than {MAX_HOPS}")
        for label in hop_trail:
            validate_label(label)

        report = cls(
            id=rid,
            category=category,
            text=text,
            created_at=created_at,
            expires_at=expires_at,
            hop_trail=tuple(hop_trail),
            lat=lat,
            lon=lon,
        )
        try:
            encoded = report.to_bytes()
        except UnicodeEncodeError as exc:  # e.g. a lone surrogate from a JSON "\ud800" escape
            raise ValidationError("report contains text that is not valid Unicode") from exc
        if len(encoded) > MAX_ENCODED_BYTES:
            raise ValidationError(f"encoded report larger than {MAX_ENCODED_BYTES} bytes")
        return report

    @classmethod
    def from_bytes(cls, payload: bytes, *, now: float | None = None) -> "Report":
        if len(payload) > MAX_ENCODED_BYTES:
            raise ValidationError(f"payload larger than {MAX_ENCODED_BYTES} bytes")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("payload is not valid UTF-8 JSON") from exc
        return cls.from_dict(data, now=now)

    # ------------------------------------------------------------------ #
    # Behaviour
    # ------------------------------------------------------------------ #
    def is_expired(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) >= self.expires_at

    def with_hop(self, label: str) -> "Report":
        """Return a copy with ``label`` appended to the hop trail."""
        validate_label(label)
        if len(self.hop_trail) >= MAX_HOPS:
            raise ValidationError("hop limit reached")
        return Report(
            id=self.id,
            category=self.category,
            text=self.text,
            created_at=self.created_at,
            expires_at=self.expires_at,
            hop_trail=self.hop_trail + (label,),
            lat=self.lat,
            lon=self.lon,
            v=self.v,
        )

    @property
    def origin(self) -> str:
        return self.hop_trail[0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": self.v,
            "id": self.id,
            "category": self.category,
            "text": self.text,
            "lat": self.lat,
            "lon": self.lon,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "hop_trail": list(self.hop_trail),
        }

    def to_bytes(self) -> bytes:
        return json.dumps(self.to_dict(), separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def validate_label(label: Any) -> str:
    if not isinstance(label, str) or not label:
        raise ValidationError("node label must be a non-empty string")
    if len(label) > MAX_LABEL_CHARS:
        raise ValidationError(f"node label longer than {MAX_LABEL_CHARS} characters")
    if not LABEL_RE.match(label):
        raise ValidationError("node label may only contain letters, digits, '_', '.' and '-'")
    return label


def sort_key(report: Report) -> tuple[int, int]:
    """Help/Hazard before Resource, newest first within a category."""
    return (CATEGORY_PRIORITY[report.category], -report.created_at)


def sort_reports(reports: Iterable[Report]) -> list[Report]:
    return sorted(reports, key=sort_key)


def _not_int(value: Any) -> bool:
    return isinstance(value, bool) or not isinstance(value, int)


def _coord(value: Any, name: str, limit: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{name} must be a number")
    # Bounds check first: float() raises OverflowError for huge ints (10**400).
    # int/float comparisons are exact in Python; NaN fails the comparison.
    if not -limit <= value <= limit:
        raise ValidationError(f"{name} must be between -{limit} and {limit}")
    value = float(value)
    if not math.isfinite(value):
        raise ValidationError(f"{name} must be between -{limit} and {limit}")
    return value
