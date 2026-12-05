"""Nạp & xác minh snapshot XEM THỬ mô hình (JSON thuần). Mọi bất thường ⇒ `PreviewUnavailable`; snapshot chính (giữ nguyên giá) không bị ảnh hưởng.

Kiểm: CURRENT.json -> thư mục preview (tên đơn giản) -> sha manifest -> schema/semanticConfig -> đúng snapshot nền đang phục vụ (id + sha manifest + as-of) -> sha từng file
-> cấu trúc từng file bằng kiểu pydantic dùng chung với API (strict) -> tập cặp trùng nền (khóa, recordId, giá hiện tại, lead) -> từng dự báo nhất quán với giá và luật hướng
-> tín hiệu đúng luật đã khai trong `preview_rules` -> số đánh giá nhất quán nội tại và đúng mốc/trạng thái/ngưỡng; số đếm tín hiệu khớp tệp dự báo.
Đối tượng trả về cho API được dựng xong ngay tại đây: lỗi dữ liệu không được để tới lúc phục vụ request.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from pydantic import ValidationError

from . import preview_rules, rules
from . import schemas as S
from .store import SnapshotStore, _load_json, _sha256

PREVIEW_ID = re.compile(r"^preview-v1-\d{4}-\d{2}-\d{2}-[0-9a-f]{8}$")
REQUIRED_FILES = ("evaluation.json", "predictions.json")
TOLERANCE = 1e-9
COPIED_TOLERANCE = 1e-6                                                             # lift và hiệu MAE sao từ report: đối lại với MAE đi kèm


class PreviewUnavailable(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class PreviewStore:
    preview_id: str
    base_snapshot_id: str
    manifest: dict[str, Any]
    evaluation: S.PreviewEvaluation
    by_key: dict[tuple[str, str], S.PreviewForecast]


def expected_signal(lead: int, current: float, horizons: dict[str, Any]) -> dict[str, Any]:
    """Cùng luật đã khai ở `preview_rules.semantic_config()`; dùng để đối lại tín hiệu mà builder ghi."""
    needed = [h for h in preview_rules.SIGNAL_HORIZONS if h <= lead]
    if any(str(h) not in horizons for h in needed):
        return {"code": "insufficient", "horizons": needed}
    ratios = [(horizons[str(h)]["predictedPrice"] - current) / current for h in needed]
    wait = bool(ratios) and min(ratios) < -preview_rules.SIGNAL_THRESHOLD_PCT / 100
    return {"code": "wait" if wait else "book", "horizons": needed}


def _typed(model: type, raw: Any, schema: str, name: str) -> Any:
    """Đúng `schema` và đúng kiểu từng trường (strict, không nhận khóa lạ)."""
    if not isinstance(raw, dict) or raw.get("schema") != schema:
        raise PreviewUnavailable(f"{name} lệch schema")
    try:
        return model.model_validate({k: v for k, v in raw.items() if k != "schema"}, strict=True)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise PreviewUnavailable(f"{name} sai cấu trúc ở {'.'.join(str(p) for p in first['loc'])} ({first['type']})") from exc


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PreviewUnavailable(f"evaluation.json không nhất quán: {message}")


def _day(value: str) -> date:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise PreviewUnavailable(f"evaluation.json: ngày không hợp lệ {value!r}") from exc
    _require(parsed.isoformat() == value, f"ngày không ở dạng YYYY-MM-DD: {value!r}")
    return parsed


def _interval(values: Sequence[float], where: str) -> None:
    _require(len(values) == 2 and values[0] <= values[1], f"{where}: khoảng phải gồm đúng hai đầu theo thứ tự")


def _lift(mae: float, persistence: float, lift_pct: float, ci: Sequence[float], where: str) -> None:
    _require(persistence > 0 and mae >= 0, f"{where}: MAE không hợp lệ")
    _require(math.isclose(lift_pct, 100.0 * (1.0 - mae / persistence), rel_tol=0, abs_tol=COPIED_TOLERANCE), f"{where}: lift khác 1 − MAE/MAE giữ nguyên giá")
    _interval(ci, where)


def _counts(rows: int, hotels: int, days: int, where: str) -> None:
    _require(rows > 0 and 0 < hotels <= rows and 0 < days <= rows, f"{where}: số dòng/khách sạn/ngày không hợp lệ")


def _check_evaluation(ev: S.PreviewEvaluation, pairs: Sequence[S.PreviewStoredPair], data_as_of: str) -> None:
    _require([h.horizon for h in ev.horizons] == list(preview_rules.HORIZONS), "thiếu, thừa hoặc sai thứ tự mốc")
    _require(_day(ev.train_start) <= _day(ev.train_end), "cửa sổ huấn luyện")
    for info in ev.horizons:
        _require(info.status == preview_rules.STATUS[info.horizon], f"trạng thái mốc {info.horizon} khác luật")
        for split, lift in (("validation", info.validation), ("test", info.test)):
            where = f"mốc {info.horizon} {split}"
            _counts(lift.rows, lift.hotels, lift.days, where)
            _lift(lift.mae_vnd, lift.persistence_mae_vnd, lift.lift_pct, lift.ci95_pct, where)

    d = ev.decision
    _require(d.horizons == list(preview_rules.SIGNAL_HORIZONS) and d.threshold_pct == preview_rules.SIGNAL_THRESHOLD_PCT, "mốc hoặc ngưỡng của mô phỏng quyết định khác luật đang dùng")
    _require(_day(d.window_start) <= _day(d.window_end), "cửa sổ mô phỏng quyết định")
    _require(0 < d.hotels <= d.series and all(0 <= n <= d.series for n in (d.waited, d.resolved, d.common_with_mean7)), "số chuỗi của mô phỏng quyết định")
    _interval(d.mean_saving_ci95_vnd, "tiết kiệm trung bình")
    _interval(d.difference_ci95_vnd, "hiệu với quy tắc đối chứng")

    c = ev.h14_comparison
    _require(c.fixed_model == ev.horizons[-1].model_name, "mô hình cố định của phép so 14 ngày khác mô hình đang xem thử")
    _counts(c.rows, c.hotels, c.days, "phép so 14 ngày")
    _lift(c.fixed_mae_vnd, c.persistence_mae_vnd, c.fixed_lift_pct, c.fixed_ci95_pct, "phép so 14 ngày, cấu hình cố định")
    _lift(c.xgb_mae_vnd, c.persistence_mae_vnd, c.xgb_lift_pct, c.xgb_ci95_pct, "phép so 14 ngày, XGBoost")
    _require(math.isclose(c.difference_vnd, c.fixed_mae_vnd - c.xgb_mae_vnd, rel_tol=0, abs_tol=COPIED_TOLERANCE), "hiệu MAE của phép so 14 ngày")
    _interval(c.difference_ci95_vnd, "hiệu MAE của phép so 14 ngày")

    now, past = ev.signal_frequency.as_of, ev.signal_frequency.validation
    codes = [(p.lead_days, p.signal.code) for p in pairs]
    found = (sum(lead >= 1 and code != "insufficient" for lead, code in codes), sum(code == "wait" for _, code in codes), sum(code == "insufficient" for _, code in codes))
    _require(now.date == data_as_of, "ngày của số đếm tín hiệu khác as-of")
    _require((now.rows, now.wait, now.insufficient) == found, "số đếm tín hiệu tại as-of khác tệp dự báo")
    _require(_day(ev.train_end) < _day(past.window_start) <= _day(past.window_end) <= _day(data_as_of), "cửa sổ validation của số đếm tín hiệu")
    _require(0 < past.rows <= ev.horizons[0].validation.rows and 0 <= past.wait <= past.rows, "số đếm tín hiệu trên validation")


def _check_pair(pair: S.PreviewStoredPair, base: dict[str, Any], data_as_of: str) -> None:
    where = f"{pair.hotel_id}/{pair.check_in}"
    for key, value in (("recordId", pair.record_id), ("currentPrice", pair.current_price), ("leadDays", pair.lead_days)):
        if value != base[key]:
            raise PreviewUnavailable(f"cặp {where}: {key} khác snapshot chính")
    lead, current = pair.lead_days, pair.current_price
    if not set(pair.horizons) <= {str(h) for h in preview_rules.HORIZONS if h <= lead}:                  # thiếu mốc được phép (tín hiệu khi đó là "insufficient"); quá ngày nhận phòng thì không
        raise PreviewUnavailable(f"cặp {where}: có dự báo cho mốc không còn khả dụng")
    day = datetime.strptime(data_as_of, "%Y-%m-%d")
    for key, item in pair.horizons.items():
        predicted = item.predicted_price
        if not predicted > 0:
            raise PreviewUnavailable(f"cặp {where}: giá dự báo không hợp lệ")
        pct = rules.pct_change(current, predicted)
        consistent = (math.isclose(item.expected_delta, predicted - current, rel_tol=0, abs_tol=1e-6) and math.isclose(item.expected_pct_change, pct, rel_tol=0, abs_tol=TOLERANCE)
                      and item.direction == rules.direction_from_pct(item.expected_pct_change) and item.target_observation_date == (day + timedelta(days=int(key))).strftime("%Y-%m-%d"))
        if not consistent:
            raise PreviewUnavailable(f"cặp {where}: dự báo mốc {key} không nhất quán")
    expected = expected_signal(lead, current, {k: {"predictedPrice": v.predicted_price} for k, v in pair.horizons.items()})
    if (pair.signal.code, pair.signal.horizons) != (expected["code"], expected["horizons"]):
        raise PreviewUnavailable(f"cặp {where}: tín hiệu khác luật đã khai")


def _response(preview_id: str, base: SnapshotStore, pair: S.PreviewStoredPair, info: dict[int, S.PreviewHorizonInfo]) -> S.PreviewForecast:
    horizons = [S.PreviewHorizonForecast(horizon=h, model_name=info[h].model_name, status=info[h].status, **pair.horizons[str(h)].model_dump())
                for h in preview_rules.HORIZONS if str(h) in pair.horizons]
    return S.PreviewForecast(preview_id=preview_id, snapshot_id=base.snapshot_id, data_as_of=base.data_as_of, hotel_id=pair.hotel_id, check_in=pair.check_in, record_id=pair.record_id,
                             lead_days=pair.lead_days, current_price=pair.current_price, horizons=horizons, after_check_in=[h for h in preview_rules.HORIZONS if h > pair.lead_days],
                             signal=pair.signal)


def _load(preview_root: Path, base: SnapshotStore) -> PreviewStore:
    root = Path(preview_root)
    try:
        pointer = _load_json(root / "CURRENT.json")
    except (OSError, ValueError) as exc:
        raise PreviewUnavailable(f"không đọc được CURRENT.json: {exc.__class__.__name__}") from exc
    preview_id = pointer.get("previewId") if isinstance(pointer, dict) else None
    if not isinstance(preview_id, str) or not PREVIEW_ID.match(preview_id):
        raise PreviewUnavailable("previewId trong CURRENT.json không hợp lệ")
    directory = root / preview_id
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file() or _sha256(manifest_path) != pointer.get("manifestSha256"):
        raise PreviewUnavailable("manifest.json thiếu hoặc không khớp CURRENT.json")
    manifest = _load_json(manifest_path)
    if manifest.get("schema") != preview_rules.SNAPSHOT_SCHEMA or manifest.get("previewId") != preview_id:
        raise PreviewUnavailable("schema hoặc previewId của manifest lệch")
    if manifest.get("semanticConfig") != preview_rules.semantic_config():
        raise PreviewUnavailable("semanticConfig xem thử không khớp luật hiện hành: dựng lại")
    if not base.is_baseline:
        raise PreviewUnavailable("chế độ xem thử chỉ đi cùng snapshot giữ nguyên giá")
    if (manifest.get("baseSnapshotId") != base.snapshot_id or manifest.get("baseManifestSha256") != _sha256(base.root / "manifest.json")
            or manifest.get("dataAsOf") != base.data_as_of):
        raise PreviewUnavailable("bản xem thử dựng trên snapshot chính khác")
    payloads = {}
    for name in REQUIRED_FILES:
        meta = manifest.get("files", {}).get(name)
        path = directory / name
        if meta is None or not path.is_file() or _sha256(path) != meta["sha256"]:
            raise PreviewUnavailable(f"thiếu hoặc sai hash {name}")
        payloads[name] = _load_json(path)
    predictions = _typed(S.PreviewStoredPredictions, payloads["predictions.json"], preview_rules.PREDICTIONS_SCHEMA, "predictions.json")
    evaluation = _typed(S.PreviewEvaluation, payloads["evaluation.json"], preview_rules.EVALUATION_SCHEMA, "evaluation.json")
    if predictions.data_as_of != base.data_as_of:
        raise PreviewUnavailable("predictions.json lệch as-of")
    pairs: dict[tuple[str, str], S.PreviewStoredPair] = {}
    for pair in predictions.pairs:
        key = (pair.hotel_id, pair.check_in)
        if key in pairs or key not in base.by_key:
            raise PreviewUnavailable(f"cặp trùng hoặc không có trong snapshot chính: {key}")
        _check_pair(pair, base.by_key[key], base.data_as_of)
        pairs[key] = pair
    if len(pairs) != len(base.by_key):
        raise PreviewUnavailable(f"thiếu cặp so với snapshot chính: {len(pairs)}/{len(base.by_key)}")
    counts = {str(h): sum(str(h) in p.horizons for p in pairs.values()) for h in preview_rules.HORIZONS}
    if manifest["counts"]["pairs"] != len(pairs) or manifest["counts"]["forecasts"] != counts:
        raise PreviewUnavailable("số dự báo khác số đã ghi trong manifest")
    _check_evaluation(evaluation, predictions.pairs, base.data_as_of)
    info = {h.horizon: h for h in evaluation.horizons}
    by_key = {key: _response(preview_id, base, pair, info) for key, pair in pairs.items()}
    return PreviewStore(preview_id=preview_id, base_snapshot_id=base.snapshot_id, manifest=manifest, evaluation=evaluation, by_key=by_key)


def load_preview(preview_root: Path, base: SnapshotStore) -> PreviewStore:
    try:
        return _load(preview_root, base)
    except PreviewUnavailable:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:       # JSON hỏng/thiếu khóa/sai kiểu: cũng là "không dùng được"
        raise PreviewUnavailable(f"bản xem thử hỏng: {exc.__class__.__name__}") from exc
