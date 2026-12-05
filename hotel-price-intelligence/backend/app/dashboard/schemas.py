"""Hợp đồng API (API_CONTRACT v3) dạng pydantic v2, JSON camelCase. Đơn vị: VND; mọi `*PctChange`/`pctVs*` là ĐIỂM PHẦN TRĂM; không NaN/inf; `null` không bao giờ thành 0."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

Horizon = Literal[1, 3, 7, 14]
ServedHorizon = Literal[1, 3]
Direction = Literal["up", "down", "stable"]
InferenceMode = Literal["cold_start", "history_enriched"]
PredictionMethod = Literal["model", "persistence"]
PredictionSource = Literal["model_bundle", "persistence_baseline"]
WarningCode = Literal["cold_start_preliminary", "persistence_routed", "persistence_baseline", "review_gap_wide", "group_small", "metadata_missing"]
ClassifierReason = Literal["dependency_missing", "not_validated"]


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", allow_inf_nan=False)


class ApiWarning(ApiModel):
    code: WarningCode
    message: str


class SnapshotInfo(ApiModel):
    snapshot_id: str
    data_as_of: str
    generated_at: str
    claim_level: Literal["dev_research_exploratory", "baseline_only_retrospective"]
    prediction_source: PredictionSource
    dataset_versions: dict[str, str]
    label: str


class UnsupportedHorizonConfig(ApiModel):
    horizon: Horizon
    reason: Literal["model_not_available"]


class ClassifierCapability(ApiModel):
    available: bool
    reason: Optional[ClassifierReason]


class Limits(ApiModel):
    min_group_size: int
    position_alert_pct: float
    market_alert_pct: float


class DashboardConfig(ApiModel):
    snapshot: SnapshotInfo
    horizons: list[ServedHorizon]
    unsupported_horizons: list[UnsupportedHorizonConfig]
    classifier: ClassifierCapability
    limits: Limits


class Hotel(ApiModel):
    id: str
    name: str
    city: str
    review_score: Optional[float]
    metadata_as_of: Optional[str]


class CheckInOption(ApiModel):
    date: str
    supported_horizons: list[ServedHorizon]


class HotelWithCheckIns(Hotel):
    check_ins: list[CheckInOption]


class HotelsResponse(ApiModel):
    snapshot_id: str
    hotels: list[HotelWithCheckIns]


class HorizonPrediction(ApiModel):
    horizon: ServedHorizon
    method: PredictionMethod
    routing_reason: str
    predicted_price: float
    expected_delta: float
    expected_pct_change: float
    direction: Direction
    target_observation_date: str


class UnsupportedHorizon(ApiModel):
    horizon: Horizon
    reason: Literal["model_not_available", "after_checkin"]


class RoomSummary(ApiModel):
    max_occupancy: Optional[int]
    area_m2: Optional[float]
    breakfast_included: Optional[bool]
    free_cancellation: Optional[bool]


class ClassifierResult(ApiModel):
    horizon: ServedHorizon
    label: Direction
    record_id: int


class ClassifierBlock(ApiModel):
    available: bool
    reason: Optional[ClassifierReason]
    results: list[ClassifierResult]
    claim: Literal["none"]


class Evidence(ApiModel):
    level: Literal["dev_exploratory", "baseline_only"]
    claim: Literal["exploratory", "none"]


class HistoryPoint(ApiModel):
    date: str
    price: float


class Provenance(ApiModel):
    canonical_series_id: str
    record_id: int
    bundles: dict[str, str]


class ForecastResponse(ApiModel):
    snapshot_id: str
    data_as_of: str
    hotel: Hotel
    check_in: str
    lead_days: int
    current_price: float
    current_observed_at: str
    inference_mode: InferenceMode
    history_observation_count: int
    history_span_days: Optional[float]
    room_summary: RoomSummary
    evidence: Evidence
    supported_horizons: list[ServedHorizon]
    unsupported_horizons: list[UnsupportedHorizon]
    predictions: list[HorizonPrediction]
    classifier: ClassifierBlock
    warnings: list[ApiWarning]
    history: list[HistoryPoint]
    provenance: Provenance


class CompsetHotel(Hotel):
    current_price: float
    observed_at: str
    pct_vs_group_median: Optional[float]
    change7_days_pct: Optional[float]
    review_gap: Optional[float]
    is_anchor: bool


class GroupHorizonSummary(ApiModel):
    horizon: ServedHorizon
    n_matched: int
    n_model: int
    n_persistence: int
    current_median_price: float
    predicted_median_price: float
    median_pct_change: float


class PriceRank(ApiModel):
    rank: int
    of: int


class GroupSummary(ApiModel):
    insufficient: bool
    reason: Optional[Literal["group_too_small", "anchor_review_missing"]]
    n: int
    max_review_gap: Optional[float]
    current_median_price: Optional[float]
    price_rank: Optional[PriceRank]
    per_horizon: list[GroupHorizonSummary]


class AlertRule(ApiModel):
    name: Literal["position_gap", "market_move"]
    threshold: float
    value: float
    horizon: Optional[ServedHorizon] = None


class HotelierAlert(ApiModel):
    id: str
    severity: Literal["attention", "info"]
    category: Literal["position", "market"]
    title: str
    description: str
    rule: AlertRule


class CheckInPrice(ApiModel):
    check_in: str
    anchor_price: float
    group_median_price: Optional[float]
    n: int


class HotelierResponse(ApiModel):
    snapshot_id: str
    data_as_of: str
    check_in: str
    anchor: CompsetHotel
    compset: list[CompsetHotel]
    group_summary: GroupSummary
    check_in_prices: list[CheckInPrice]
    anchor_forecast: Optional[ForecastResponse]
    alerts: list[HotelierAlert]
    warnings: list[ApiWarning]


class RoutingInfo(ApiModel):
    mode: InferenceMode
    use_model: bool
    reason: str
    validation_lift_vnd: float
    ci95: list[float]
    validation_rows: int


class Compatibility(ApiModel):
    status: Literal["dev_compatibility_empirically_checked"]
    rows: int
    max_abs_diff_vnd: float
    rows_over_tolerance: int
    tolerance_vnd: float


class HorizonEvidence(ApiModel):
    validation_lift_pct: list[float]
    test_lift_pct: list[float]
    test_exposed: Literal[True]
    source: str
    source_sha256: str


class HorizonModelInfo(ApiModel):
    horizon: ServedHorizon
    task: Literal["regression"]
    model_name: str
    family: str
    dataset_version: str
    claim_level: Literal["dev_research_exploratory"]
    bundle_sha256: str
    trained_environment: dict[str, str]
    validated_runtime: dict[str, str]
    compatibility: Compatibility
    routing: list[RoutingInfo]
    evidence: HorizonEvidence
    limitations: list[str]


class ClassifierCompatibility(ApiModel):
    status: Literal["dev_compatibility_empirically_checked"]
    rows: int
    max_abs_probability_diff: float
    label_mismatch_count: int
    tolerance_probability: float


class ClassifierCoverage(ApiModel):
    snapshot_records: int
    record_ids_linked_to_regression: Literal[True]


class ClassifierHorizonModelInfo(ApiModel):
    horizon: ServedHorizon
    task: Literal["classification"]
    model_name: str
    family: str
    dataset_version: str
    claim_level: Literal["none"]
    bundle_sha256: str
    trained_environment: dict[str, str]
    validated_runtime: dict[str, str]
    class_mapping: dict[str, str]
    compatibility: ClassifierCompatibility
    coverage: ClassifierCoverage
    limitations: list[str]


class ClassifierModelInfo(ApiModel):
    available: bool
    reason: Optional[ClassifierReason]
    claim: Literal["none"]
    note: str
    horizons: list[ClassifierHorizonModelInfo]


class RuleInfo(ApiModel):
    name: str
    description: str
    threshold: float


class ModelInfoResponse(ApiModel):
    snapshot: SnapshotInfo
    horizons: list[HorizonModelInfo]
    unsupported_horizons: list[UnsupportedHorizonConfig]
    classifier: ClassifierModelInfo
    rules: list[RuleInfo]
    notes: list[str]


# ---------------------------------------------------------------- chế độ XEM THỬ mô hình (không đổi dự báo phục vụ)
PreviewStatus = Literal["trial", "exploratory", "fixed_not_tuned"]
PreviewSignalCode = Literal["wait", "book", "insufficient"]
PreviewReason = Literal["preview_unavailable"]


class PreviewLift(ApiModel):
    lift_pct: float
    ci95_pct: list[float]
    rows: int
    hotels: int
    days: int
    mae_vnd: float
    persistence_mae_vnd: float


class PreviewHorizonInfo(ApiModel):
    horizon: Horizon
    model_name: str
    family: str
    status: PreviewStatus
    validation: PreviewLift
    test: PreviewLift


class PreviewDecision(ApiModel):
    horizons: list[ServedHorizon]
    threshold_pct: float
    window_start: str
    window_end: str
    series: int
    waited: int
    resolved: int
    hotels: int
    mean_saving_vnd: float
    mean_saving_ci95_vnd: list[float]
    median_saving_vnd: float
    common_with_mean7: int
    mean_difference_vs_mean7_vnd: float
    difference_ci95_vnd: list[float]


class PreviewH14Comparison(ApiModel):
    split: Literal["validation"]
    rows: int
    hotels: int
    days: int
    persistence_mae_vnd: float
    fixed_model: str
    fixed_mae_vnd: float
    fixed_lift_pct: float
    fixed_ci95_pct: list[float]
    xgb_model: str
    xgb_source_horizon: int
    xgb_mae_vnd: float
    xgb_lift_pct: float
    xgb_ci95_pct: list[float]
    difference_vnd: float
    difference_ci95_vnd: list[float]


class PreviewSignalFrequencyAsOf(ApiModel):
    """Tín hiệu trên lát as-of đang xem: mẫu số là các cặp lead >= 1 đủ dự báo cần; `insufficient` đếm riêng."""
    date: str
    rows: int
    wait: int
    insufficient: int


class PreviewSignalFrequencyValidation(ApiModel):
    """Cùng luật trên dự đoán validation niêm phong: mẫu số là các dòng lead >= 1 đủ dự báo cần; ngày là ngày quan sát thực của mẫu số."""
    window_start: str
    window_end: str
    rows: int
    wait: int


class PreviewSignalFrequency(ApiModel):
    as_of: PreviewSignalFrequencyAsOf
    validation: PreviewSignalFrequencyValidation


class PreviewInfo(ApiModel):
    available: bool
    reason: Optional[PreviewReason]
    preview_id: Optional[str]
    snapshot_id: str
    data_as_of: str
    train_start: Optional[str]
    train_end: Optional[str]
    horizons: list[PreviewHorizonInfo]
    decision: Optional[PreviewDecision]
    h14_comparison: Optional[PreviewH14Comparison]
    signal_frequency: Optional[PreviewSignalFrequency]


class PreviewEvaluation(ApiModel):
    """Nội dung `evaluation.json` (trừ khóa `schema`). Store nạp bằng chế độ strict; không phải kiểu của API."""
    train_start: str
    train_end: str
    horizons: list[PreviewHorizonInfo]
    decision: PreviewDecision
    h14_comparison: PreviewH14Comparison
    signal_frequency: PreviewSignalFrequency


class PreviewStoredHorizon(ApiModel):
    """Một mốc của một cặp trong `predictions.json`."""
    predicted_price: float
    expected_delta: float
    expected_pct_change: float
    direction: Direction
    hotel_seen_in_train: bool
    target_observation_date: str


class PreviewHorizonForecast(PreviewStoredHorizon):
    horizon: Horizon
    model_name: str
    status: PreviewStatus


class PreviewSignal(ApiModel):
    code: PreviewSignalCode
    horizons: list[ServedHorizon]


class PreviewStoredPair(ApiModel):
    hotel_id: str
    check_in: str
    record_id: int
    current_price: float
    lead_days: int
    horizons: dict[str, PreviewStoredHorizon]
    signal: PreviewSignal


class PreviewStoredPredictions(ApiModel):
    """Nội dung `predictions.json` (trừ khóa `schema`)."""
    data_as_of: str
    pairs: list[PreviewStoredPair]


class PreviewForecast(ApiModel):
    preview_id: str
    snapshot_id: str
    data_as_of: str
    hotel_id: str
    check_in: str
    record_id: int
    lead_days: int
    current_price: float
    horizons: list[PreviewHorizonForecast]
    after_check_in: list[Horizon]
    signal: PreviewSignal


class PreviewGroupHorizon(ApiModel):
    horizon: ServedHorizon
    n_matched: int
    n_unseen: int
    current_median_price: float
    model_median_price: float
    median_pct_change: float


class PreviewGroup(ApiModel):
    insufficient: bool
    reason: Optional[Literal["group_too_small", "anchor_review_missing"]]
    n: int
    per_horizon: list[PreviewGroupHorizon]


class PreviewHotelier(ApiModel):
    preview_id: str
    snapshot_id: str
    forecast: PreviewForecast
    group: PreviewGroup


class HealthResponse(ApiModel):
    status: Literal["ok", "unavailable"]
    snapshot_id: Optional[str]
    reason: Optional[str]


class ErrorBody(ApiModel):
    code: str
    message: str
    details: Optional[dict[str, object]] = None


class ErrorResponse(ApiModel):
    error: ErrorBody
