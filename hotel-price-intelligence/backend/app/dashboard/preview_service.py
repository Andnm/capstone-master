"""API chế độ XEM THỬ mô hình: chỉ đọc hai store đã xác minh. Không đổi dự báo phục vụ (giữ nguyên giá); trả mã tín hiệu và số bằng chứng, câu chữ nằm ở giao diện."""
from __future__ import annotations

from statistics import median
from typing import Optional

from . import preview_rules, rules, service
from . import schemas as S
from .preview_store import PreviewStore
from .store import SnapshotStore


def _require(preview: Optional[PreviewStore]) -> PreviewStore:
    if preview is None:
        raise service.ApiError(503, "preview_unavailable", "err_snapshot_unavailable")
    return preview


def get_info(store: SnapshotStore, preview: Optional[PreviewStore]) -> S.PreviewInfo:
    if preview is None:
        return S.PreviewInfo(available=False, reason="preview_unavailable", preview_id=None, snapshot_id=store.snapshot_id, data_as_of=store.data_as_of,
                             train_start=None, train_end=None, horizons=[], decision=None, h14_comparison=None, signal_frequency=None)
    ev = preview.evaluation
    return S.PreviewInfo(available=True, reason=None, preview_id=preview.preview_id, snapshot_id=store.snapshot_id, data_as_of=store.data_as_of,
                         train_start=ev.train_start, train_end=ev.train_end, horizons=ev.horizons, decision=ev.decision, h14_comparison=ev.h14_comparison,
                         signal_frequency=ev.signal_frequency)


def _anchor(store: SnapshotStore, hotel_id: Optional[str], check_in: Optional[str]) -> dict:
    hotel_id = service._require_hotel_id(hotel_id)
    check_in = service._require_date(check_in, "checkIn")
    return service._pair_or_error(store, hotel_id, check_in)


def get_forecast(store: SnapshotStore, preview: Optional[PreviewStore], hotel_id: Optional[str], check_in: Optional[str]) -> S.PreviewForecast:
    preview = _require(preview)
    anchor = _anchor(store, hotel_id, check_in)
    return preview.by_key[(anchor["hotelId"], anchor["checkIn"])]


def get_hotelier(store: SnapshotStore, preview: Optional[PreviewStore], hotel_id: Optional[str], check_in: Optional[str]) -> S.PreviewHotelier:
    """Nhóm so sánh và ngưỡng tối thiểu như bản chính. Mỗi mốc: hai trung vị (giá đang niêm yết, giá mô hình) tính trên ĐÚNG tập peer có dự báo của mốc đó."""
    preview = _require(preview)
    anchor = _anchor(store, hotel_id, check_in)
    group = service._group(store, anchor)
    per_horizon = []
    if not group["insufficient"]:
        for h in preview_rules.SIGNAL_HORIZONS:
            matched = [(p, item) for p, _ in group["peers"] for item in preview.by_key[(p["hotelId"], p["checkIn"])].horizons if item.horizon == h]
            if len(matched) < rules.MIN_GROUP_SIZE:
                continue
            per_horizon.append(S.PreviewGroupHorizon(
                horizon=h, n_matched=len(matched), n_unseen=sum(not item.hotel_seen_in_train for _, item in matched),
                current_median_price=median(p["currentPrice"] for p, _ in matched), model_median_price=median(item.predicted_price for _, item in matched),
                median_pct_change=median(item.expected_pct_change for _, item in matched)))
    return S.PreviewHotelier(preview_id=preview.preview_id, snapshot_id=store.snapshot_id, forecast=preview.by_key[(anchor["hotelId"], anchor["checkIn"])],
                             group=S.PreviewGroup(insufficient=group["insufficient"], reason=group["reason"], n=group["n"], per_horizon=per_horizon))
