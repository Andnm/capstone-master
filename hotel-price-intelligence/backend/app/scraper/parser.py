# Parses room condition text into breakfast, cancellation, occupancy and room type fields
import re
import unicodedata
from typing import List, Optional, Dict, Any


def _nfc(text: str) -> str:
    return unicodedata.normalize('NFC', text or '')


_BREAKFAST_RE = re.compile(
    r'bao gồm bữa sáng|bao bữa sáng|breakfast included', re.IGNORECASE
)
_BREAKFAST_NEGATOR_BEFORE_RE = re.compile(r'\b(?:không|chưa|no|not|without)\s*$', re.IGNORECASE)


def _has_affirmative_breakfast(line: str) -> bool:
    return any(
        not _BREAKFAST_NEGATOR_BEFORE_RE.search(line[:match.start()])
        for match in _BREAKFAST_RE.finditer(line)
    )

_FREE_CANCEL_RE = re.compile(r'miễn phí hủy|hủy miễn phí|free cancellation', re.IGNORECASE)
_NON_FREE_CANCEL_RE = re.compile(
    r'không hoàn tiền|phí hủy[:\s]|non-?refundable', re.IGNORECASE
)
_CANCELLATION_KEYWORD_RE = re.compile(r'hủy|hoàn tiền|refund|cancellation', re.IGNORECASE)
_ROOMS_LEFT_RE = re.compile(r'còn\s+(\d+)\s*(?:căn|phòng)', re.IGNORECASE)


def parse_room_conditions(facility_lines: List[str]) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "breakfast_included": None,
        "free_cancellation": None,
        "cancellation_policy": None,
        "rooms_left": None,
    }
    if not facility_lines:
        return result

    cancellation_lines = []
    for line in facility_lines:
        line = _nfc(line).strip()
        if not line:
            continue

        if _has_affirmative_breakfast(line):
            result["breakfast_included"] = True

        if _FREE_CANCEL_RE.search(line):
            result["free_cancellation"] = True
        elif _NON_FREE_CANCEL_RE.search(line):
            result["free_cancellation"] = False

        if _CANCELLATION_KEYWORD_RE.search(line):
            cancellation_lines.append(line)

        rooms_left_match = _ROOMS_LEFT_RE.search(line)
        if rooms_left_match:
            result["rooms_left"] = int(rooms_left_match.group(1))

    if result["breakfast_included"] is None:
        result["breakfast_included"] = False

    if cancellation_lines:
        result["cancellation_policy"] = " | ".join(cancellation_lines)

    return result


_TIER_KEYWORDS = [
    ("suite", ["suite"]),
    ("deluxe", ["deluxe"]),
    ("superior", ["superior"]),
    ("studio", ["studio"]),
    ("family", ["family", "gia đình", "gia dinh"]),
    ("standard", ["standard", "tiêu chuẩn", "tieu chuan"]),
]


def normalize_room_type(room_type_raw: Optional[str], max_occupancy: Optional[int],
                         breakfast_included: Optional[bool]) -> str:
    text = _nfc((room_type_raw or "").lower())

    tier = "other"
    for tier_name, keywords in _TIER_KEYWORDS:
        if any(_nfc(kw) in text for kw in keywords):
            tier = tier_name
            break

    occ_bucket = "unknown"
    if max_occupancy is not None:
        occ_bucket = "1-2p" if max_occupancy <= 2 else "3p+"

    bf_bucket = "bf" if breakfast_included else "nobf"

    return f"{tier}_{occ_bucket}_{bf_bucket}"


def infer_max_occupancy(room_type_raw: Optional[str], scraped_occupancy: Optional[int]) -> Optional[int]:
    text = _nfc((room_type_raw or "").lower())
    explicit = re.search(r'\b([1-9])\s*(?:người|nguoi|person|people)\b', text)
    if explicit:
        return max(int(explicit.group(1)), scraped_occupancy or 0)
    if re.search(r'\btriple\b', text):
        return max(3, scraped_occupancy or 0)
    if re.search(r'\bquad(?:ruple)?\b', text):
        return max(4, scraped_occupancy or 0)
    return scraped_occupancy


def select_reference_room(rooms: List[Dict[str, Any]]) -> Optional[int]:
    if not rooms:
        return None

    def price_of(r):
        return r.get("price_per_night") if r.get("price_per_night") is not None else float("inf")

    two_person_rooms = [
        (i, r) for i, r in enumerate(rooms)
        if r.get("max_occupancy") is not None and r["max_occupancy"] <= 2
    ]
    candidates = two_person_rooms if two_person_rooms else list(enumerate(rooms))
    best_index, _ = min(candidates, key=lambda pair: price_of(pair[1]))
    return best_index
