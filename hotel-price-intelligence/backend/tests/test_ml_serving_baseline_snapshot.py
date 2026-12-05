"""Snapshot chỉ persistence (không bundle): builder trên dataset TỔNG HỢP, store fail-closed và câu chữ API. Không DB, không model, không dữ liệu thật."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

import dashboard_fixtures as F
from app.dashboard.app import create_app
from app.dashboard.settings import Settings
from app.dashboard.store import SnapshotUnavailable, load_store
from app.ml_serving import baseline_snapshot as B
from app.ml_serving.errors import IntegrityError, SnapshotError
from app.ml_serving.registry import sha256_file
from app.ml_serving.snapshot import publish_snapshot

P = "/api/dashboard/v1"
AS_OF = "2026-11-30"
LABEL_COLUMNS = ("y_price_h1", "label_usable_h1", "has_label_h1", "split")


def row(hotel: str, check_in: str, day: str, price: float, lead: int, rid: int, *, mode: str = "history_enriched", span: float | None = 9.0) -> dict:
    return {"hotel_id": hotel, "checkin_date": check_in, "canonical_series_id": f"s-{hotel}-{check_in}", "vn_observation_date": day,
            "prediction_time": datetime(2026, 11, int(day[-2:]), 3, 0, 0), "warehouse_record_id": rid, "inference_mode": mode, "city": "Hà Nội", "lead_time": lead,
            "current_price": price, "max_occupancy": 2, "room_area_m2": None, "breakfast_included": True, "free_cancellation": None,
            "history_observation_count": 3, "history_span_days": span, "y_price_h1": 111.0, "label_usable_h1": True, "has_label_h1": True, "split": "test"}


def rows() -> list[dict]:
    out, rid = [], 1
    for hotel, price in (("anchor", 1_000_000.0), ("p1", 900_000.0), ("p2", 1_100_000.0)):
        out.append(row(hotel, "2026-12-05", "2026-11-23", price * 0.5, 12, rid))      # đúng as-of−7: mẫu số của change7
        out.append(row(hotel, "2026-12-05", AS_OF, price, 5, rid + 1))
        rid += 2
    out.append(row("anchor", "2026-12-01", AS_OF, 800_000.0, 1, 100, mode="cold_start", span=None))     # lead 1: chỉ có mốc 1
    out.append(row("anchor", "2026-11-30", AS_OF, 700_000.0, 0, 101))                                   # lead 0: ngoài catalog
    return out


def write_dataset(root: Path, data: list[dict]) -> Path:
    root.mkdir(parents=True)
    pd.DataFrame(data).to_parquet(root / "samples.parquet", index=False)
    (root / "output_checksums.json").write_text(json.dumps({"samples.parquet": {"file_sha256": sha256_file(root / "samples.parquet"), "rows": len(data), "content_sha256": "c" * 64}}), encoding="utf-8")
    (root / "dataset_contract.json").write_text(json.dumps({"dataset_version": "ds_test_off", "purpose": "official"}), encoding="utf-8")
    return root


META = {h: {"hotelId": h, "name": h.upper(), "city": "Hà Nội", "reviewScoreTenths": 80} for h in ("anchor", "p1", "p2")}


@pytest.fixture()
def built(tmp_path, monkeypatch):
    seen: list = []
    real = pd.read_parquet

    def spy(path, *args, **kwargs):
        seen.append(kwargs.get("columns"))
        return real(path, *args, **kwargs)

    dataset = write_dataset(tmp_path / "ds", rows())
    monkeypatch.setattr(B.pd, "read_parquet", spy)
    payload = B.build_baseline_payload(dataset, META, generated_at=datetime(2026, 12, 4, tzinfo=timezone.utc))
    return payload, seen, dataset


def test_builder_reads_only_observation_columns(built):
    payload, seen, _ = built
    assert seen == [list(B.OBSERVATION_COLUMNS)]
    assert not [c for c in B.OBSERVATION_COLUMNS if c.startswith(("y_", "label", "has_label")) or c == "split"]
    text = json.dumps(payload, ensure_ascii=False)
    assert not [key for key in LABEL_COLUMNS if key in text]


def test_catalog_is_observed_price_per_eligible_horizon(built):
    payload, _, _ = built
    pairs = {(p["hotelId"], p["checkIn"]): p for p in payload["catalog"]["pairs"]}
    assert payload["manifest"]["dataAsOf"] == AS_OF and ("anchor", "2026-11-30") not in pairs and len(pairs) == 4
    assert set(pairs[("anchor", "2026-12-01")]["horizons"]) == {"1"} and set(pairs[("anchor", "2026-12-05")]["horizons"]) == {"1", "3"}
    for p in pairs.values():
        for h, item in p["horizons"].items():
            assert item["predictedPrice"] == p["currentPrice"] and item["expectedDelta"] == 0 and item["direction"] == "stable"
            assert (item["method"], item["routingReason"]) == ("persistence", "baseline_only")
        assert pairs[("anchor", "2026-12-05")]["horizons"]["3"]["targetObservationDate"] == "2026-12-03"
        assert "classifier" not in p
    assert pairs[("anchor", "2026-12-05")]["change7DaysPct"] == pytest.approx(100.0)
    assert pairs[("anchor", "2026-12-01")]["change7DaysPct"] is None and pairs[("anchor", "2026-12-01")]["historySpanDays"] is None
    assert all(max(d for d, _ in points) <= AS_OF for points in payload["history"].values())
    assert payload["manifest"]["counts"]["lead0Excluded"] == 1 and payload["manifest"]["bundles"] == []
    assert payload["manifest"]["snapshotId"] == f"serve-v2-{AS_OF}-{payload['manifest']['contentSha256'][:8]}"


def test_published_snapshot_serves_without_model_wording(built, tmp_path):
    payload, _, _ = built
    root = tmp_path / "serving"
    publish_snapshot(root, payload, hotels_info={"exportedAtUtc": "2026-12-04T00:00:00Z"}, registry_sha256=None)
    client = F.SyncClient(create_app(Settings(serving_root=root, cors_origins=())))
    config = client.get(f"{P}/config").json()
    assert config["snapshot"]["predictionSource"] == "persistence_baseline" and config["snapshot"]["claimLevel"] == "baseline_only_retrospective"
    assert "chưa dùng mô hình học máy" in config["snapshot"]["label"] and "30/11/2026" in config["snapshot"]["label"]
    forecast = client.get(f"{P}/forecast", params={"hotelId": "anchor", "checkIn": "2026-12-01"}).json()
    assert [w["code"] for w in forecast["warnings"]] == ["persistence_baseline"]                  # không "đánh giá sơ bộ", không "mô hình không được bật"
    assert forecast["evidence"] == {"level": "baseline_only", "claim": "none"} and forecast["provenance"]["bundles"] == {}
    assert forecast["classifier"] == {"available": False, "reason": "not_validated", "results": [], "claim": "none"}
    info = client.get(f"{P}/model-info").json()
    assert info["horizons"] == [] and info["classifier"]["horizons"] == [] and info["classifier"]["available"] is False
    assert [r["name"] for r in info["rules"]] == ["position_alert", "group"]
    assert any("Chưa có mô hình học máy" in n for n in info["notes"])


def test_hotelier_view_has_no_market_alert_in_baseline_snapshot(tmp_path):
    F.write_snapshot(tmp_path / "serving", baseline=True)
    client = F.SyncClient(create_app(Settings(serving_root=tmp_path / "serving", cors_origins=())))
    body = client.get(f"{P}/hotelier", params={"hotelId": "anchor-hotel", "checkIn": "2026-10-12"}).json()
    assert [a for a in body["alerts"] if a["category"] == "market"] == []
    assert all(h["medianPctChange"] == 0 and h["predictedMedianPrice"] == h["currentMedianPrice"] and h["nModel"] == 0 for h in body["groupSummary"]["perHorizon"])
    assert body["anchorForecast"]["evidence"]["level"] == "baseline_only"


def test_snapshot_without_prediction_source_is_still_a_model_snapshot(tmp_path):
    F.write_snapshot(tmp_path / "serving")
    store = load_store(tmp_path / "serving")
    assert store.prediction_source == "model_bundle" and not store.is_baseline


def _tampered(change) -> list[dict]:
    pairs, _ = F.default_world()
    pairs = F.as_baseline(pairs)
    change(pairs[0])
    return pairs


@pytest.mark.parametrize("change", [
    lambda p: p["horizons"]["1"].update(predictedPrice=p["currentPrice"] + 1),
    lambda p: p["horizons"]["1"].update(method="model"),
    lambda p: p["horizons"]["1"].update(routingReason="ok"),
    lambda p: p["horizons"]["1"].update(direction="up"),
    lambda p: p.update(classifier={"1": "up"}),
])
def test_store_rejects_baseline_snapshot_that_carries_anything_else(tmp_path, change):
    pairs, hotels = _tampered(change), F.default_world()[1]
    F.write_snapshot(tmp_path / "serving", baseline=True, pairs=pairs, hotels=hotels)
    with pytest.raises(SnapshotUnavailable):
        load_store(tmp_path / "serving")


@pytest.mark.parametrize("overrides", [
    {"claimLevel": "dev_research_exploratory"},
    {"capabilities": {"horizons": [1, 3], "classifier": {"available": False, "reason": "not_validated"}, "predictionSource": "something_else"}},
    {"capabilities": {"horizons": [1, 3], "classifier": {"available": True, "reason": None}, "predictionSource": "persistence_baseline"}},
])
def test_store_rejects_inconsistent_baseline_manifest(tmp_path, overrides):
    F.write_snapshot(tmp_path / "serving", baseline=True, manifest_overrides=overrides)
    with pytest.raises(SnapshotUnavailable):
        load_store(tmp_path / "serving")


def test_checksum_mismatch_stops_before_reading(tmp_path):
    dataset = write_dataset(tmp_path / "ds", rows())
    (dataset / "samples.parquet").write_bytes((dataset / "samples.parquet").read_bytes() + b"x")
    with pytest.raises(IntegrityError):
        B.build_baseline_payload(dataset, META)


def test_two_series_for_one_hotel_check_in_stop_the_build(tmp_path):
    extra = row("anchor", "2026-12-05", AS_OF, 1.0, 5, 500)
    extra["canonical_series_id"] = "another"
    with pytest.raises(SnapshotError, match="trùng"):
        B.build_baseline_payload(write_dataset(tmp_path / "ds", rows() + [extra]), META)


def test_cli_requires_dataset_dir_with_baseline_only(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import build_serving_snapshot as cli

    for argv in (["--baseline-only", "--hotels-meta", "x.json"], ["--dataset-dir", "d", "--hotels-meta", "x.json"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(argv)
        assert stop.value.code == 2
