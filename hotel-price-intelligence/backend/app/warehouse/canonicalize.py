# Computes canonical room and rate-plan keys for every price observation
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.scraper.reference import rate_plan_key, room_identity_key

from .errors import CanonicalizationError
from .hashing import canonical_json, sha256_hex

CANONICALIZATION_VERSION = "warehouse-canon-1.1.0"

_BOOLEAN_COLUMNS = ("breakfast_included", "free_cancellation", "price_includes_tax", "is_sold_out")

CANONICAL_SOURCE_COLUMNS = (
    "record_id", "hotel_id", "checkin_date", "is_sold_out",
    "room_type_raw", "max_occupancy", "bed_config", "room_area",
    "breakfast_included", "free_cancellation", "cancellation_policy",
)

EMPTY_ROOM_KEY = room_identity_key({})
EMPTY_RATE_KEY = rate_plan_key({})


@dataclass(frozen=True)
class CanonicalKeys:
    record_id: int
    hotel_id: str
    checkin_date: Any
    canonical_room_key: str
    canonical_rate_key: str
    canonical_series_id: str
    is_sold_out: bool


def _strict_bool(value: Any, column: str, record_id: Any) -> bool | None:
    if value is None or value is True or value is False:
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise CanonicalizationError(
        f"record {record_id}: {column}={value!r} ({type(value).__name__}) khong thuoc "
        f"{{0, 1, True, False, None}} - FAIL closed thay vi bool() am tham."
    )


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    record_id = row.get("record_id")
    for column in _BOOLEAN_COLUMNS:
        if column in normalized:
            normalized[column] = _strict_bool(normalized[column], column, record_id)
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
    record_id = row.get("record_id")
    sold_out = normalized.get("is_sold_out")
    if sold_out is None:
        raise CanonicalizationError(
            f"record {record_id}: thieu is_sold_out (cot NOT NULL) - khong quyet dinh duoc sentinel."
        )
    if sold_out:
        room_key, rate_key = EMPTY_ROOM_KEY, EMPTY_RATE_KEY
    else:
        room_key = room_identity_key(normalized)
        rate_key = rate_plan_key(normalized)
        if room_key == EMPTY_ROOM_KEY:
            raise CanonicalizationError(
                f"record {record_id}: is_sold_out=FALSE nhung KHONG co room identity (ten/suc chua/"
                f"giuong/dien tich deu rong) - nghi loi parser, khong duoc de trong giong sold-out."
            )
    return CanonicalKeys(
        record_id=record_id,
        hotel_id=row["hotel_id"],
        checkin_date=row["checkin_date"],
        canonical_room_key=room_key,
        canonical_rate_key=rate_key,
        canonical_series_id=canonical_series_id(row["hotel_id"], row["checkin_date"], room_key, rate_key),
        is_sold_out=bool(sold_out),
    )


def iter_canonical_keys(rows: Iterable[Mapping[str, Any]]) -> Iterable[CanonicalKeys]:
    for row in rows:
        yield compute_canonical_keys(row)


def is_empty_room_identity(keys: CanonicalKeys) -> bool:
    return keys.canonical_room_key == EMPTY_ROOM_KEY and keys.canonical_rate_key == EMPTY_RATE_KEY
