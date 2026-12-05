"""Builder snapshot xem thử (dữ liệu tổng hợp, KHÔNG huấn luyện): ghim tệp, runtime, replay, lát as-of, tín hiệu theo luật D0, publish → API đọc lại được."""
import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import dashboard_fixtures as F
from app.dashboard import preview_rules
from app.dashboard.preview_store import expected_signal, load_preview
from app.dashboard.store import load_store
from app.ml_serving import preview as B
from app.ml_serving.errors import IdentityError, IntegrityError, RegistryError, ReplayError, RuntimeMismatchError, SnapshotError
from app.ml_serving.registry import WORKSPACE_ROOT

REGISTRY = B.load_preview_registry()
B.activate_code(WORKSPACE_ROOT)                                                          # training/, reg_v4/, decision_d0 (mã thật, chỉ import)
MODEL = next(m for m in REGISTRY["models"] if m["horizon"] == 1)
NULLABLE = frozenset(REGISTRY["nullableFeatures"])
CATEGORIES = MODEL["encoderCategories"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pin(root: Path, rel: str, data: bytes) -> dict:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"path": rel, "sha256": sha(data)}


def feature_row(record: int, price: float, lead: int, hotel: str = "h-a", check_in: str = "2026-10-12", day: str = "2026-10-04", split: str = "validation") -> dict:
    row = {name: 1.0 for name in MODEL["features"]}
    row.update({"inference_mode": "history_enriched", "city": CATEGORIES["city"][0], "lead_time_bucket": CATEGORIES["lead_time_bucket"][1], "current_price": float(price), "lead_time": lead,
                "hotel_id": hotel, "checkin_date": check_in, "canonical_series_id": f"series-{hotel}-{check_in}", "vn_observation_date": day, "warehouse_record_id": record, "split": split})
    row.update({f"hotel_seen_in_train_h{h}": True for h in preview_rules.HORIZONS})
    return row


def zero(X):
    return np.zeros(len(X))                                                              # z = 0 -> giá dự báo = giá hiện tại


def samples_and_sealed(n: int = 4):
    samples = pd.DataFrame([feature_row(i, 100_000.0 * (i + 1), 8, hotel=f"h{i}") for i in range(n)])
    sealed = samples[B.KEY_COLUMNS].copy()
    sealed["pred_price"] = samples["current_price"]
    return samples, sealed


# --------------------------------------------------------------------------- registry & tệp ghim
def test_committed_registry_is_complete_and_never_asks_for_outcome_columns():
    assert [m["horizon"] for m in REGISTRY["models"]] == [1, 3, 7, 14] and [m["kind"] for m in REGISTRY["models"]] == ["xgb", "xgb", "hgb", "hgb"]
    columns = B.needed_columns(REGISTRY)
    assert not [c for c in columns if c.startswith(B.OUTCOME_PREFIXES)] and {"split", "current_price", "warehouse_record_id"} <= set(columns)
    bad = copy.deepcopy(REGISTRY)
    bad["models"][0]["features"] = bad["models"][0]["features"] + ["y_pct_change_h1"]
    with pytest.raises(IntegrityError):
        B.needed_columns(bad)


def test_registry_without_one_model_per_horizon_is_rejected(tmp_path):
    bad = copy.deepcopy(REGISTRY)
    bad["models"] = bad["models"][:3]
    path = tmp_path / "r.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(RegistryError):
        B.load_preview_registry(path)


def test_pinned_path_requires_exact_relative_file_and_hash(tmp_path):
    node = pin(tmp_path, "a/b.txt", b"x")
    assert B.pinned_path(tmp_path, node).name == "b.txt"
    for bad in ({**node, "sha256": "0" * 64}, {"path": "a/../a/b.txt", "sha256": node["sha256"]}, {"path": str(tmp_path / "a/b.txt"), "sha256": node["sha256"]},
                {"path": "a/missing.txt", "sha256": node["sha256"]}):
        with pytest.raises(IntegrityError):
            B.pinned_path(tmp_path, bad)


def test_runtime_must_match_and_drift_must_be_declared(tmp_path):
    runtime = dict(REGISTRY["validatedRuntime"])
    out = B.check_environment(REGISTRY, tmp_path, runtime=runtime, activate_libs=False)
    assert out["declaredDrift"]
    with pytest.raises(RuntimeMismatchError):
        B.check_environment(REGISTRY, tmp_path, runtime={**runtime, "numpy": "9.9.9"}, activate_libs=False)
    undeclared = {**REGISTRY, "compatibility": {"status": "something_else", "evidence": []}}
    with pytest.raises(RuntimeMismatchError):
        B.check_environment(undeclared, tmp_path, runtime=runtime, activate_libs=False)


def test_run_manifest_must_grant_the_bundle_with_matching_outputs(tmp_path):
    root = "runs/r"
    spec, model = pin(tmp_path, f"{root}/h1/s.json", b"spec"), pin(tmp_path, f"{root}/h1/m.json", b"model")
    manifest = {"schema": "x", "state": "pass", "delivery": {"lineage_aggregate_sha256": "L"}, "dataset": {"samples_file_sha256": "D"},
                "horizons": {"1": {"grants": {"champion_A": {"bundle": True}}}}, "outputs": {"h1/s.json": spec["sha256"], "h1/m.json": model["sha256"]}}

    def check(payload):
        node = pin(tmp_path, f"{root}/run_manifest.json", json.dumps(payload).encode())
        registry = {"runs": {"r": {"root": root, "manifest": node, "schema": "x", "lineage": "L"}}, "dataset": {"samples": {"sha256": "D"}}}
        B.verify_run(registry, tmp_path, {"horizon": 1, "role": "champion_A", "run": "r", "spec": spec, "model": model})

    check(manifest)
    for broken in ({**manifest, "state": "fail"}, {**manifest, "delivery": {"lineage_aggregate_sha256": "other"}}, {**manifest, "dataset": {"samples_file_sha256": "other"}},
                   {**manifest, "horizons": {"1": {"grants": {"champion_A": {"bundle": False}}}}}, {**manifest, "outputs": {"h1/s.json": spec["sha256"]}}):
        with pytest.raises(IdentityError):
            check(broken)


# --------------------------------------------------------------------------- replay & lát as-of
def test_replay_accepts_exact_predictions_and_rejects_any_gap():
    samples, sealed = samples_and_sealed()
    report = B.replay(MODEL, zero, samples, sealed, NULLABLE)
    assert report["rows"] == 4 and report["rowsOverTolerance"] == 0 and report["validationHotels"] == 4
    off = sealed.copy()
    off.loc[2, "pred_price"] += 0.02
    with pytest.raises(ReplayError):
        B.replay(MODEL, zero, samples, off, NULLABLE)
    with pytest.raises(ReplayError):
        B.replay(MODEL, zero, samples.iloc[:3], sealed, NULLABLE)                          # thiếu một khóa
    outside = samples.copy()
    outside.loc[0, "split"] = "test"
    with pytest.raises(ReplayError):
        B.replay(MODEL, zero, outside, sealed, NULLABLE)
    with pytest.raises(ReplayError):
        B.replay(MODEL, zero, samples, sealed.assign(pred_price=np.nan), NULLABLE)


def base_pair(record: int, price: float, lead: int = 8, hotel: str = "h-a") -> dict:
    return {"recordId": record, "hotelId": hotel, "checkIn": "2026-10-12", "canonicalSeriesId": f"series-{hotel}-2026-10-12", "currentPrice": price, "leadDays": lead, "inferenceMode": "history_enriched"}


def test_asof_slice_must_equal_the_served_snapshot():
    samples = pd.DataFrame([feature_row(1, 100_000.0, 8, hotel="h-a"), feature_row(2, 200_000.0, 8, hotel="h-b"), feature_row(3, 300_000.0, 0, hotel="h-c"),
                            feature_row(4, 400_000.0, 8, hotel="h-d", day="2026-10-03")])
    pairs = [base_pair(1, 100_000.0, hotel="h-a"), base_pair(2, 200_000.0, hotel="h-b")]
    assert list(B.asof_rows(samples, pairs, "2026-10-04")["warehouse_record_id"]) == [1, 2]
    for bad in (pairs[:1], pairs + [base_pair(9, 1.0, hotel="h-z")], [pairs[0], {**pairs[1], "currentPrice": 200_001.0}], [pairs[0], {**pairs[1], "leadDays": 7}],
                [pairs[0], {**pairs[1], "inferenceMode": "cold_start"}], [pairs[0], pairs[0]]):
        with pytest.raises(SnapshotError):
            B.asof_rows(samples, bad, "2026-10-04")


# --------------------------------------------------------------------------- tín hiệu theo đúng luật D0
@pytest.mark.parametrize("lead, prices, expected", [
    (1, {1: 980_000.0}, {"code": "book", "horizons": [1]}),
    (2, {1: 979_999.0}, {"code": "wait", "horizons": [1]}),
    (3, {1: 900_000.0}, {"code": "insufficient", "horizons": [1, 3]}),
    (3, {1: 1_000_000.0, 3: 979_999.0}, {"code": "wait", "horizons": [1, 3]}),
    (8, {1: 1_000_000.0, 3: 1_000_000.0, 7: 500_000.0, 14: 500_000.0}, {"code": "book", "horizons": [1, 3]}),
    (0, {}, {"code": "book", "horizons": []}),
])
def test_signal_uses_the_pre_registered_rule_and_the_api_agrees(lead, prices, expected):
    assert B.signal_for(lead, 1_000_000.0, prices) == expected
    assert expected_signal(lead, 1_000_000.0, {str(h): {"predictedPrice": v} for h, v in prices.items()}) == expected


# --------------------------------------------------------------------------- tần suất tín hiệu trên validation
def test_validation_signal_frequency_counts_only_validation_rows_with_every_needed_forecast():
    samples = pd.DataFrame([feature_row(1, 100_000.0, 8, hotel="h-a", day="2026-09-28"),                       # chờ (mốc 3 giảm 5%)
                            feature_row(2, 100_000.0, 2, hotel="h-b", day="2026-09-29"),                       # chỉ cần mốc 1; giảm đúng 2% ⇒ chưa vượt ngưỡng
                            feature_row(3, 100_000.0, 8, hotel="h-c", day="2026-09-30"),                       # thiếu mốc 3 ⇒ ngoài mẫu số
                            feature_row(4, 100_000.0, 0, hotel="h-d", day="2026-10-01"),                       # lead 0 ⇒ ngoài mẫu số
                            feature_row(5, 100_000.0, 8, hotel="h-e", day="2026-10-02", split="test")])

    def sealed(prices):
        frame = samples[samples["warehouse_record_id"].isin(list(prices))][B.KEY_COLUMNS].copy()
        return frame.assign(pred_price=[prices[i] for i in frame["warehouse_record_id"]])

    frames = {1: sealed({1: 100_000.0, 2: 98_000.0, 3: 100_000.0}), 3: sealed({1: 95_000.0})}
    assert B.validation_signal_frequency(samples, frames) == {"windowStart": "2026-09-28", "windowEnd": "2026-09-29", "rows": 2, "wait": 1}
    for broken in (sealed({1: 100_000.0, 5: 100_000.0}), sealed({4: 100_000.0})):                      # dự đoán nằm ngoài các dòng validation lead >= 1
        with pytest.raises(ReplayError):
            B.validation_signal_frequency(samples, {**frames, 1: broken})


# --------------------------------------------------------------------------- publish -> API đọc lại
def test_published_payload_is_accepted_by_the_api_store(tmp_path):
    serving = tmp_path / "serving"
    pairs = F.as_baseline([F.pair("anchor-hotel", "Hà Nội", "2026-10-12", 1_000_000, lead=8, record_id=1), F.pair("lonely", "Đà Lạt", "2026-10-12", 500_000, lead=2, record_id=2)])
    F.write_snapshot(serving, pairs=pairs, hotels=[F.hotel("anchor-hotel", "Hà Nội", 80), F.hotel("lonely", "Đà Lạt", 70)], baseline=True)
    base = B.load_base(serving)
    rows = pd.DataFrame([feature_row(p["recordId"], p["currentPrice"], p["leadDays"], hotel=p["hotelId"]) for p in base.pairs])
    rows.loc[1, "hotel_seen_in_train_h1"] = False
    predictors = {1: lambda X: np.full(len(X), -0.05), 3: zero, 7: zero, 14: zero}
    out = B.predict_asof(rows, REGISTRY["models"], predictors, NULLABLE, base.data_as_of)
    by_hotel = {p["hotelId"]: p for p in out}
    assert sorted(by_hotel["anchor-hotel"]["horizons"]) == ["1", "3", "7"] and sorted(by_hotel["lonely"]["horizons"]) == ["1"]
    assert by_hotel["anchor-hotel"]["signal"]["code"] == "wait" and by_hotel["lonely"]["horizons"]["1"]["hotelSeenInTrain"] is False
    forecasts = {str(h): sum(str(h) in p["horizons"] for p in out) for h in preview_rules.HORIZONS}
    payload = {"manifest": {"schema": preview_rules.SNAPSHOT_SCHEMA, "previewId": F.PREVIEW_ID, "dataAsOf": base.data_as_of, "baseSnapshotId": base.snapshot_id,
                            "baseManifestSha256": base.manifest_sha256, "semanticConfig": preview_rules.semantic_config(), "counts": {"pairs": len(out), "forecasts": forecasts}},
               "predictions": {"schema": "preview-predictions-1", "dataAsOf": base.data_as_of, "pairs": out}, "evaluation": F.preview_evaluation(out, base.data_as_of)}
    assert B.asof_signal_frequency(out, base.data_as_of) == {"date": base.data_as_of, "rows": 2, "wait": 2, "insufficient": 0}
    payload["evaluation"]["signalFrequency"]["asOf"] = B.asof_signal_frequency(out, base.data_as_of)          # số của builder phải được store (đếm độc lập) chấp nhận
    root = tmp_path / "preview"
    B.publish_preview(root, payload, registry_sha256="r" * 64)
    loaded = load_preview(root, load_store(serving))
    assert loaded.preview_id == F.PREVIEW_ID and len(loaded.by_key) == 2 and not list(root.glob(".tmp-*"))
    with pytest.raises(SnapshotError):
        B.publish_preview(root, payload, registry_sha256="r" * 64)                           # không ghi đè


def test_base_snapshot_must_be_the_persistence_one(tmp_path):
    serving = tmp_path / "model"
    F.write_snapshot(serving)
    with pytest.raises(SnapshotError):
        B.load_base(serving)


# --------------------------------------------------------------------------- số đánh giá chỉ sao chép, có đối chéo
def test_decision_numbers_require_the_same_models(tmp_path):
    result = {"bundle_model_sha256": {"1": "m1", "3": "m3"}, "window": ["a", "b"],
              "simulations": {"booker": {"primary": {"horizons": [1, 3], "threshold_pct": 2.0,
                                                     "model": {"n_series": 10, "n_waited": 1, "n_hotels": 3, "resolved": {"n": 9, "mean_saving_vnd": 1.0, "saving_ci": {"ci95": [0, 2]}, "median_saving_vnd": 0}},
                                                     "paired": {"model_vs_mean7": {"n_common": 8, "saving_difference_ci": {"mean": -1, "ci95": [-2, 0]}}}}}}}
    registry = {"decision": pin(tmp_path, "d.json", json.dumps(result).encode()), "models": [{"horizon": 1, "model": {"sha256": "m1"}}, {"horizon": 3, "model": {"sha256": "m3"}}]}
    assert B._decision(registry, tmp_path)["waited"] == 1
    registry["models"][1]["model"]["sha256"] = "other"
    with pytest.raises(IdentityError):
        B._decision(registry, tmp_path)
