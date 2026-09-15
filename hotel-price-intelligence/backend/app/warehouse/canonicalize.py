# Computes canonical room and rate-plan keys for every price observation
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.scraper.reference import rate_plan_key, room_identity_key

from .hashing import canonical_json, sha256_hex

CANONICALIZATION_VERSION = "warehouse-canon-1.0.0"

_BOOLEAN_COLUMNS = ("breakfast_included", "free_cancellation", "price_includes_tax", "is_sold_out")

CANONICAL_SOURCE_COLUMNS = (
    "record_id", "hotel_id", "checkin_date",
    "room_type_raw", "max_occupancy", "bed_config", "room_area",
    "breakfast_included", "free_cancellation", "cancellation_policy",
)


@dataclass(frozen=True)
class CanonicalKeys:
    record_id: int
    hotel_id: str
    checkin_date: Any
    canonical_room_key: str
    canonical_rate_key: str
    canonical_series_id: str


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    for column in _BOOLEAN_COLUMNS:
        if column in normalized and normalized[column] is not None:
            normalized[column] = bool(normalized[column])
    return normalized


def canonical_series_id(hotel_id: str, checkin_date: Any, room_key: str, rate_key: str) -> str:
    return sha256_hex(canonical_json({
        "hotel_id": hotel_id,
        "checkin_date": checkin_date,
        "canonical_room_key": room_key,
        "canonical_rate_key": rate_key,
    }))


def compute_canonical_keys(row: Mapping[str, Any]) -> CanonicalKeys:
    normalized = _normalize_row(row)
    room_key = room_identity_key(normalized)
    rate_key = rate_plan_key(normalized)
    return CanonicalKeys(
        record_id=row["record_id"],
        hotel_id=row["hotel_id"],
        checkin_date=row["checkin_date"],
        canonical_room_key=room_key,
        canonical_rate_key=rate_key,
        canonical_series_id=canonical_series_id(
            row["hotel_id"], row["checkin_date"], room_key, rate_key
        ),
    )


def iter_canonical_keys(rows: Iterable[Mapping[str, Any]]) -> Iterable[CanonicalKeys]:
    for row in rows:
        yield compute_canonical_keys(row)


EMPTY_ROOM_KEY = room_identity_key({})
EMPTY_RATE_KEY = rate_plan_key({})


def is_empty_room_identity(keys: CanonicalKeys) -> bool:
    return keys.canonical_room_key == EMPTY_ROOM_KEY and keys.canonical_rate_key == EMPTY_RATE_KEY
