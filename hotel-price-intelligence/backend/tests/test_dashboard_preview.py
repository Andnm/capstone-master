"""API chế độ XEM THỬ mô hình (dữ liệu tổng hợp): đường riêng, fail-closed, không đụng dự báo phục vụ."""
import json

import pytest

import dashboard_fixtures as F
from app.dashboard.app import create_app
from app.dashboard.preview_store import PreviewUnavailable, expected_signal, load_preview
from app.dashboard.settings import Settings
from app.dashboard.store import load_store

P = "/api/dashboard/v1"
ANCHOR = {"hotelId": "anchor-hotel", "checkIn": "2026-10-12"}


def build(tmp_path, *, pairs=None, hotels=None, name="serving", **preview_kwargs):
    serving = tmp_path / name
    F.write_snapshot(serving, pairs=None if pairs is None else F.as_baseline(pairs), hotels=hotels, baseline=True)
    base = load_store(serving)
    preview_root = tmp_path / f"{name}-preview"
    F.write_preview(preview_root, base, **preview_kwargs)
    return serving, preview_root, base


def client(serving, preview_root):
    return F.SyncClient(create_app(Settings(serving_root=serving, cors_origins=(), preview_root=preview_root)))


def get(c, path, **params):
    return c.get(P + path, params=params or None)


def assert_unavailable(c):
    info = get(c, "/preview/info")
    assert info.status_code == 200 and info.json()["available"] is False and info.json()["reason"] == "preview_unavailable"
    assert info.json()["horizons"] == [] and info.json()["previewId"] is None and info.json()["decision"] is None and info.json()["signalFrequency"] is None
    for path in ("/preview/forecast", "/preview/hotelier"):
        response = get(c, path, **ANCHOR)
        assert response.status_code == 503 and response.json()["error"]["code"] == "preview_unavailable"
    served = get(c, "/forecast", **ANCHOR)                                                  # bản chính không bị ảnh hưởng
    assert served.status_code == 200 and all(p["method"] == "persistence" and p["predictedPrice"] == served.json()["currentPrice"] for p in served.json()["predictions"])


def test_info_and_forecast_do_not_change_the_served_forecast(tmp_path):
    serving, root, _ = build(tmp_path)
    c = client(serving, root)
    info = get(c, "/preview/info").json()
    assert info["available"] and info["previewId"] == F.PREVIEW_ID and info["trainStart"] == "2026-08-21"
    assert [(h["horizon"], h["status"]) for h in info["horizons"]] == [(1, "trial"), (3, "trial"), (7, "exploratory"), (14, "fixed_not_tuned")]
    assert info["decision"]["waited"] == 9 and info["h14Comparison"]["split"] == "validation"
    assert info["signalFrequency"] == {"asOf": {"date": "2026-10-04", "rows": len(F.default_world()[0]), "wait": 0, "insufficient": 0},
                                       "validation": {"windowStart": "2026-09-28", "windowEnd": "2026-10-03", "rows": 400, "wait": 8}}
    body = get(c, "/preview/forecast", **ANCHOR).json()
    assert [h["horizon"] for h in body["horizons"]] == [1, 3, 7] and body["afterCheckIn"] == [14]
    assert body["horizons"][2]["predictedPrice"] == pytest.approx(1_030_000) and body["horizons"][2]["direction"] == "up"
    assert body["signal"] == {"code": "book", "horizons": [1, 3]}
    served = get(c, "/forecast", **ANCHOR).json()
    assert {p["predictedPrice"] for p in served["predictions"]} == {served["currentPrice"]} and served["provenance"]["recordId"] == body["recordId"]


@pytest.mark.parametrize("check_in, expected, after", [("2026-10-05", [1], [3, 7, 14]), ("2026-10-07", [1, 3], [7, 14])])
def test_horizons_stop_at_check_in(tmp_path, check_in, expected, after):
    serving, root, _ = build(tmp_path)
    body = get(client(serving, root), "/preview/forecast", hotelId="anchor-hotel", checkIn=check_in).json()
    assert [h["horizon"] for h in body["horizons"]] == expected and body["afterCheckIn"] == after and body["signal"]["horizons"] == expected


SIGNAL_CASES = [                                                                             # (lead, {mốc: giá}, mã) — các ca GPT 18, giá hiện tại 1.000.000
    (1, {1: 980_000.0}, "book"),
    (2, {1: 979_999.0}, "wait"),
    (3, {1: 900_000.0}, "insufficient"),
    (3, {1: 1_000_000.0, 3: 979_999.0}, "wait"),
    (8, {1: 1_000_000.0, 3: 1_000_000.0, 7: 500_000.0}, "book"),                             # mốc 7 không tham gia tín hiệu
    (20, {1: 1_000_000.0, 3: 1_000_000.0, 7: 500_000.0, 14: 500_000.0}, "book"),
]


@pytest.mark.parametrize("lead, prices, code", SIGNAL_CASES)
def test_signal_cases_through_the_api(tmp_path, lead, prices, code):
    pairs = [F.pair("anchor-hotel", "Hà Nội", "2026-10-12", 1_000_000, lead=lead)]
    serving, root, _ = build(tmp_path, pairs=pairs, hotels=[F.hotel("anchor-hotel", "Hà Nội", 80)], price=lambda p, h: prices.get(h))
    body = get(client(serving, root), "/preview/forecast", **ANCHOR).json()
    assert body["signal"]["code"] == code and [h["horizon"] for h in body["horizons"]] == sorted(prices)
    assert expected_signal(lead, 1_000_000.0, {str(h): {"predictedPrice": v} for h, v in prices.items()})["code"] == code


def test_lead_zero_books():
    assert expected_signal(0, 1_000_000.0, {}) == {"code": "book", "horizons": []}


def _pair(pred, index=0):
    return pred["pairs"][index]


TAMPERS = {
    "signal": lambda m, p, e: _pair(p)["signal"].update(code="wait"),
    "signal_horizons": lambda m, p, e: _pair(p)["signal"].update(horizons=[1, 3, 7]),
    "price": lambda m, p, e: _pair(p)["horizons"]["1"].update(predictedPrice=1.0),
    "direction": lambda m, p, e: _pair(p)["horizons"]["1"].update(direction="down"),
    "target_date": lambda m, p, e: _pair(p)["horizons"]["1"].update(targetObservationDate="2026-10-30"),
    "horizon_after_check_in": lambda m, p, e: _pair(p)["horizons"].update({"14": dict(_pair(p)["horizons"]["1"])}),
    "record_id": lambda m, p, e: _pair(p).update(recordId=999_999),
    "current_price": lambda m, p, e: _pair(p).update(currentPrice=123.0),
    "missing_pair": lambda m, p, e: p["pairs"].pop(),
    "dropped_forecast": lambda m, p, e: _pair(p)["horizons"].pop("1"),
    "semantic": lambda m, p, e: m["semanticConfig"]["signal"].update(thresholdPct=5.0),
    "base_manifest": lambda m, p, e: m.update(baseManifestSha256="0" * 64),
    "base_id": lambda m, p, e: m.update(baseSnapshotId="serve-v2-2026-10-04-00000000"),
    "as_of": lambda m, p, e: m.update(dataAsOf="2026-10-03"),
    "evaluation_horizons": lambda m, p, e: e["horizons"].pop(),
    "schema": lambda m, p, e: m.update(schema="preview-snapshot-0"),
    # nội dung đã băm lại đúng nhưng sai kiểu hoặc không nhất quán: phải hỏng ngay lúc nạp, không phải lúc trả response
    "evaluation_no_decision": lambda m, p, e: e.pop("decision"),
    "evaluation_rows_not_number": lambda m, p, e: e["horizons"][0]["validation"].update(rows="bad"),
    "evaluation_threshold": lambda m, p, e: e["decision"].update(thresholdPct=5.0),
    "evaluation_signal_horizons": lambda m, p, e: e["decision"].update(horizons=[1]),
    "evaluation_status": lambda m, p, e: e["horizons"][2].update(status="trial"),
    "evaluation_lift": lambda m, p, e: e["horizons"][0]["test"].update(liftPct=9.9),
    "evaluation_interval_order": lambda m, p, e: e["horizons"][0]["validation"].update(ci95Pct=[3.5, -0.5]),
    "evaluation_unknown_key": lambda m, p, e: e["decision"].update(note="x"),
    "evaluation_old_schema": lambda m, p, e: e.update(schema="preview-evaluation-1"),
    "evaluation_waited_over_series": lambda m, p, e: e["decision"].update(waited=901),
    "evaluation_h14_difference": lambda m, p, e: e["h14Comparison"].update(differenceVnd=0.0),
    "evaluation_h14_other_model": lambda m, p, e: e["h14Comparison"].update(fixedModel="hgb_l1-g15"),
    "frequency_missing": lambda m, p, e: e.pop("signalFrequency"),
    "frequency_asof_wait": lambda m, p, e: e["signalFrequency"]["asOf"].update(wait=1),
    "frequency_asof_rows": lambda m, p, e: e["signalFrequency"]["asOf"].update(rows=e["signalFrequency"]["asOf"]["rows"] - 1),
    "frequency_asof_date": lambda m, p, e: e["signalFrequency"]["asOf"].update(date="2026-10-03"),
    "frequency_validation_wait_over_rows": lambda m, p, e: e["signalFrequency"]["validation"].update(wait=401),
    "frequency_validation_rows_over_h1": lambda m, p, e: e["signalFrequency"]["validation"].update(rows=501),
    "frequency_validation_after_as_of": lambda m, p, e: e["signalFrequency"]["validation"].update(windowEnd="2026-10-05"),
    "pair_unknown_key": lambda m, p, e: _pair(p)["horizons"]["1"].update(note=1),
    "pair_seen_not_bool": lambda m, p, e: _pair(p)["horizons"]["1"].update(hotelSeenInTrain=1),
    "pair_price_is_text": lambda m, p, e: _pair(p).update(currentPrice="1000000"),
}


@pytest.mark.parametrize("name", sorted(TAMPERS))
def test_self_consistent_tampering_disables_only_the_preview(tmp_path, name):
    serving, root, base = build(tmp_path, mutate=TAMPERS[name])
    with pytest.raises(PreviewUnavailable):
        load_preview(root, base)
    assert_unavailable(client(serving, root))


@pytest.mark.parametrize("break_it", [
    lambda root: (root / F.PREVIEW_ID / "predictions.json").write_bytes(b"{}"),
    lambda root: (root / F.PREVIEW_ID / "evaluation.json").unlink(),
    lambda root: (root / F.PREVIEW_ID / "manifest.json").write_text("{}", encoding="utf-8"),
    lambda root: (root / "CURRENT.json").unlink(),
    lambda root: (root / "CURRENT.json").write_text(json.dumps({"previewId": "../escape", "manifestSha256": "0" * 64}), encoding="utf-8"),
])
def test_wrong_sha_or_lost_pointer_disables_only_the_preview(tmp_path, break_it):
    serving, root, _ = build(tmp_path)
    break_it(root)
    assert_unavailable(client(serving, root))


def test_no_preview_root_configured(tmp_path):
    serving, _, _ = build(tmp_path)
    assert_unavailable(F.SyncClient(create_app(Settings(serving_root=serving, cors_origins=()))))


def test_preview_is_bound_to_the_snapshot_it_was_built_on(tmp_path):
    serving_a, root_a, _ = build(tmp_path, name="a")
    pairs, hotels = F.default_world()
    pairs = [{**p, "currentPrice": p["currentPrice"] * 2, "horizons": {h: {**v, "predictedPrice": v["predictedPrice"] * 2} for h, v in p["horizons"].items()}} for p in pairs]
    serving_b, root_b, _ = build(tmp_path, pairs=pairs, hotels=hotels, name="b")
    assert_unavailable(client(serving_b, root_a))
    assert get(client(serving_b, root_b), "/preview/forecast", **ANCHOR).json()["currentPrice"] == 2_000_000
    assert get(client(serving_a, root_a), "/preview/forecast", **ANCHOR).json()["currentPrice"] == 1_000_000


def test_preview_requires_a_baseline_snapshot(tmp_path):
    serving = tmp_path / "model-serving"
    F.write_snapshot(serving)                                                                # snapshot có mô hình (không phải bản giữ nguyên giá)
    root = tmp_path / "preview"
    F.write_preview(root, load_store(serving))
    info = get(client(serving, root), "/preview/info").json()
    assert info["available"] is False


def test_preview_errors_follow_the_main_pair_rules(tmp_path):
    serving, root, _ = build(tmp_path)
    c = client(serving, root)
    assert get(c, "/preview/forecast", hotelId="ghost", checkIn="2026-10-12").status_code == 404
    assert get(c, "/preview/forecast", hotelId="anchor-hotel", checkIn="2026-10-04").status_code == 422
    assert get(c, "/preview/forecast", hotelId="anchor-hotel", checkIn="12-10-2026").status_code == 422
    assert get(c, "/preview/hotelier", hotelId="../x", checkIn="2026-10-12").status_code == 422
    assert c.post(P + "/preview/forecast", params=ANCHOR).status_code == 405


def test_two_builds_on_one_snapshot_are_told_apart_by_every_response(tmp_path):
    serving, root_a, base = build(tmp_path)
    root_b = tmp_path / "second-preview"
    F.write_preview(root_b, base, preview_id=F.OTHER_PREVIEW_ID, mutate=lambda m, p, e: e["decision"].update(waited=11))
    a, b = client(serving, root_a), client(serving, root_b)
    info_a, info_b = get(a, "/preview/info").json(), get(b, "/preview/info").json()
    assert (info_a["snapshotId"], info_a["dataAsOf"]) == (info_b["snapshotId"], info_b["dataAsOf"]) and info_a["previewId"] != info_b["previewId"]
    assert (info_a["decision"]["waited"], info_b["decision"]["waited"]) == (9, 11)
    for c, expected in ((a, F.PREVIEW_ID), (b, F.OTHER_PREVIEW_ID)):
        assert get(c, "/preview/forecast", **ANCHOR).json()["previewId"] == expected
        body = get(c, "/preview/hotelier", **ANCHOR).json()
        assert body["previewId"] == body["forecast"]["previewId"] == expected


def five_peer_world():
    hotels = [F.hotel("anchor-hotel", "Hà Nội", 80)] + [F.hotel(f"peer-{i}", "Hà Nội", 80) for i in range(5)]
    prices = [1_000_000, 500_000, 600_000, 700_000, 800_000, 900_000]
    pairs = [F.pair(h["hotelId"], "Hà Nội", "2026-10-12", price, lead=8, record_id=100 + i) for i, (h, price) in enumerate(zip(hotels, prices))]
    return pairs, hotels


def test_group_needs_five_peers_with_a_forecast_for_that_horizon(tmp_path):
    pairs, hotels = five_peer_world()
    price = lambda p, h: None if (h == 3 and p["hotelId"] == "peer-4") else p["currentPrice"] * (1 + F.PREVIEW_PCT[h] / 100)   # noqa: E731
    serving, root, _ = build(tmp_path, pairs=pairs, hotels=hotels, price=price, seen=lambda p, h: p["hotelId"] != "peer-0")
    body = get(client(serving, root), "/preview/hotelier", **ANCHOR).json()
    group = body["group"]
    assert group["n"] == 5 and not group["insufficient"]
    assert [g["horizon"] for g in group["perHorizon"]] == [1]                                 # mốc 3 chỉ có 4/5 dự báo
    one = group["perHorizon"][0]
    assert (one["nMatched"], one["nUnseen"], one["currentMedianPrice"]) == (5, 1, 700_000)
    assert one["modelMedianPrice"] == pytest.approx(703_500)
    assert body["forecast"]["recordId"] == 100


def test_group_medians_use_the_same_matched_set(tmp_path):
    pairs, hotels = five_peer_world()
    hotels.append(F.hotel("peer-5", "Hà Nội", 80))
    pairs.append(F.pair("peer-5", "Hà Nội", "2026-10-12", 5_000_000, lead=8, record_id=200))
    price = lambda p, h: None if (h == 3 and p["hotelId"] == "peer-5") else p["currentPrice"] * (1 + F.PREVIEW_PCT[h] / 100)   # noqa: E731
    serving, root, _ = build(tmp_path, pairs=pairs, hotels=hotels, price=price)
    per = {g["horizon"]: g for g in get(client(serving, root), "/preview/hotelier", **ANCHOR).json()["group"]["perHorizon"]}
    assert per[1]["nMatched"] == 6 and per[1]["currentMedianPrice"] == 750_000
    assert per[3]["nMatched"] == 5 and per[3]["currentMedianPrice"] == 700_000 and per[3]["modelMedianPrice"] == pytest.approx(707_000)


def test_group_too_small_has_no_medians(tmp_path):
    serving, root, _ = build(tmp_path)
    body = get(client(serving, root), "/preview/hotelier", hotelId="lonely", checkIn="2026-10-12").json()
    assert body["group"]["insufficient"] and body["group"]["perHorizon"] == [] and body["group"]["reason"] == "group_too_small"
