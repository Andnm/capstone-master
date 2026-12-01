"""Test vai tro day du (PLAN-LOCK §5), manifest/snapshot theo vai tro, cache an toan, kiem deadline (GPT 30 M2/M4)."""
from __future__ import annotations

import json

import numpy as np
import pytest

from training.v3_contract import PERSISTENCE
from training.v3_runner import _Model
from training.v3_runtime import FitLedger
from training.v3_select import champion

import reg_v4.runner as runner_mod
from reg_v4.campaign import comparator_snapshot, run_campaign
from reg_v4.contract import donor_for, load_config_v4
from reg_v4.runner import CVCache, _fit_train, _null_test, _role_specs_cv, _tune_control, _tune_family, valid_cv_result
from test_v4_campaign import _samples, _summary
from test_v4_runner import _run
from v4_fixtures import FEATURES, frames_for, poison, small_cfg_v4


@pytest.fixture(scope="module")
def h1_campaign(tmp_path_factory):
    root = tmp_path_factory.mktemp("rolecampaign")
    path = root / "samples.parquet"
    samples = _samples(path)
    meta = {"dataset_name": "ds_synth", "samples_content_sha256": "c" * 64, "declared_rows": len(samples)}
    res = run_campaign(cfg=small_cfg_v4(), mode="official", horizons=[1, 3, 14], samples_path=path, features=FEATURES, meta=meta, dataset_dir=root, out_dir=root / "run", device="cpu",
                       dataset_summary=_summary)
    return {"result": res, "out": root / "run"}


def _model(name, family, role):
    m = _Model(name, family, lambda: None, "tree", {"p": 1}, role)
    m.status = "ok"
    return m


# --------------------------------------------------------------------------- vai tro
def test_role_specs_cover_every_finalist_control_ablation_even_when_they_do_not_win():
    cfg = load_config_v4()
    pool = {n: _model(n, f, r) for n, f, r in (("hgb_l1-02", "hgb_l1", "finalist"), ("xgb_abs-01", "xgb_abs", "finalist"), ("xgb_abs-04", "xgb_abs", "finalist"),
                                                ("hgb_l1-ratio1", "hgb_l1", "ablation"), ("hgb_l2", "hgb_l2", "control"), ("rf_l2", "rf_l2", "control"), ("ridge", "ridge", "control"))}
    families = {"hgb_l1": {"complete": True, "winner_A": {"candidate_id": "hgb_l1-02"}, "winner_B": {"candidate_id": "hgb_l1-02"}},        # hai arm cung thang MOT mo hinh
                "xgb_abs": {"complete": True, "winner_A": {"candidate_id": "xgb_abs-01"}, "winner_B": {"candidate_id": "xgb_abs-04"}},       # finalist khac ho khong thang tong the
                "xgb_ph": {"complete": False, "winner_A": None, "winner_B": None}}
    champs = {"A": {"winner": "hgb_l1-02"}, "B": {"winner": PERSISTENCE}}
    specs = _role_specs_cv(champs, pool, families, pool["hgb_l1-ratio1"], {"model_name": "hgb_l1-02"}, cfg)
    assert specs[PERSISTENCE] == {"model": None, "routed": False}
    assert specs["champion_A"] == {"model": "hgb_l1-02", "routed": False} and specs["routed_A"] == {"model": "hgb_l1-02", "routed": True}
    assert specs["champion_B"] == {"model": None, "routed": False} and specs["routed_B"] == {"model": None, "routed": False}          # champion = persistence => khong routed
    assert specs["finalist:hgb_l1:A"]["model"] == specs["finalist:hgb_l1:B"]["model"] == "hgb_l1-02"
    assert specs["finalist:xgb_abs:A"]["model"] == "xgb_abs-01" and specs["finalist:xgb_abs:B"]["model"] == "xgb_abs-04"
    assert not any(r.startswith("finalist:xgb_ph") for r in specs)                                                                     # ho khong hoan tat => khong vai tro
    assert {"control:hgb_l2", "control:rf_l2", "control:ridge", "ablation:ratio1", "hgb_pure"} <= set(specs) and specs["hgb_pure"]["model"] == "hgb_l1-02"
    no_abl = _role_specs_cv(champs, {k: v for k, v in pool.items() if k != "hgb_l1-ratio1"}, families, None, None, cfg)
    assert "ablation:ratio1" not in no_abl and "hgb_pure" not in no_abl


def test_fixed_branch_ridge_requires_donor_params(tmp_path):
    cfg = small_cfg_v4()
    rep3, _ = _run(frames_for(1), tmp_path / "d3")
    donor = donor_for(14, cfg, {3: {**rep3, "branch": "cv"}})
    assert "ridge" in donor["controls"]
    without = {**donor, "controls": {k: v for k, v in donor["controls"].items() if k != "ridge"}}
    report, _ = _run(frames_for(14), tmp_path / "h14", cfg=cfg, h=14, donor=without)
    assert "control:ridge" not in report["test_lock_roles"] and report["controls_missing"]["ridge"] == "donor_has_no_params" and "control:rf_l2" in report["test_lock_roles"]


# --------------------------------------------------------------------------- manifest + snapshot
def _fake_cv_report(h, comp, champs, specs):
    return {"status": "ok", "branch": "cv", "horizon": h, "config_sha256": "c" * 64, "champions": {"A": {"winner": champs[0]}, "B": {"winner": champs[1]}}, "comparator_scores_validation_only": comp,
            "role_specs": specs, "locks": {"eval_lock": "e" * 64, "test_lock": "t" * 64, "tune_lock": "u" * 64}, "val_pred_receipt_sha256": "v" * 64, "test_lock_roles": list(specs)}


def test_snapshot_uses_registered_champion_policy_not_max_and_has_no_test_numbers(tmp_path):
    cfg = load_config_v4()
    negative = {"m1": {"lift_vnd": -0.02, "lift_log": -0.01}, "m2": {"lift_vnd": -0.2, "lift_log": -0.3}}
    tie = {"m1": {"lift_vnd": 5e-13, "lift_log": 5e-13}}
    assert champion("A", negative, ["m1", "m2"], 1e-12)["winner"] == PERSISTENCE and champion("A", tie, ["m1"], 1e-12)["winner"] == PERSISTENCE         # all-negative / tie => persistence
    specs = {PERSISTENCE: {"model": None, "routed": False}, "champion_A": {"model": None, "routed": False}, "champion_B": {"model": None, "routed": False}}
    snap = comparator_snapshot({1: _fake_cv_report(1, negative, (PERSISTENCE, PERSISTENCE), specs)}, cfg, {"dataset_name": "d"}, tmp_path)
    h = snap["horizons"]["1"]
    assert h["status"] == "ok" and h["roles"]["champion_A"]["validation"] == {"lift_vnd": 0.0, "lift_log": 0.0} and h["champions_validation"] == {"A": PERSISTENCE, "B": PERSISTENCE}
    assert "best_on_validation_vnd" not in h and h["eval_lock_sha256"] == "e" * 64 and h["test_lock_sha256"] == "t" * 64 and h["val_pred_receipt_sha256"] == "v" * 64
    dumped = json.dumps(snap)
    for forbidden in ("pred_price", "mae_vnd", "scored_from"):
        assert forbidden not in dumped
    learned = comparator_snapshot({1: _fake_cv_report(1, {"m1": {"lift_vnd": 0.1, "lift_log": 0.1}}, ("m1", PERSISTENCE), specs)}, cfg, {"dataset_name": "d"}, tmp_path)
    assert learned["horizons"]["1"]["roles"]["champion_A"]["validation"]["lift_vnd"] == 0.1 and learned["horizons"]["1"]["champions_validation"] == {"A": "m1", "B": PERSISTENCE}
    missing = comparator_snapshot({1: _fake_cv_report(1, {}, ("ghost", PERSISTENCE), specs)}, cfg, {"dataset_name": "d"}, tmp_path)
    assert missing["horizons"]["1"]["status"] == "not_evaluable" and missing["horizons"]["1"]["missing_roles"] == ["champion_A"]


def test_manifest_pins_validation_and_test_receipts_features_and_digests(h1_campaign):
    manifest = json.loads((h1_campaign["out"] / "hgb_pure_manifest.json").read_text(encoding="utf-8"))
    for h, entry in manifest["horizons"].items():
        pure = entry["hgb_pure"]
        assert entry["val_pred_receipt_entry"]["path"] == f"val_pred/h{h}/hgb_pure.parquet" and entry["test_pred_receipt_entry"]["path"] == f"test_pred/h{h}/hgb_pure.parquet"
        assert entry["val_pred_receipt_entry"]["row_keys_sha256"] and entry["test_pred_receipt_entry"]["row_keys_sha256"]
        assert pure["features_sha256"] and pure["params_sha256"] and pure["config_sha256"] == manifest["config_sha256"] and len(pure["features"]) == pure["n_features"]
        assert entry["tune_lock_sha256"] and entry["eval_lock_sha256"] and entry["test_lock_sha256"]


# --------------------------------------------------------------------------- cache an toan
def _good_result(n_folds=2):
    def fold(k):
        return {"fold": k, "n_val": 10, "mae_vnd": 1.0, "mae_log": 0.1, "lift_vnd": 0.1, "lift_log": 0.1, "train": {}}
    return {"status": "ok", "reason": None, "per_fold": [fold(k) for k in range(n_folds)], "pooled": {"lift_vnd": 0.1, "lift_log": 0.1, "mae_vnd": 1.0, "mae_log": 0.1, "n_val": 20}, "seconds": 0.5}


def test_cache_rejects_forged_incomplete_and_tampered_payloads(tmp_path):
    cache = CVCache(tmp_path, {"b": 1}, n_folds=2)
    key = cache.key("cv", "x", {"a": 1}, "tree")
    cache.put(key, _good_result())
    assert cache.get(key) is not None and cache.hits == 1
    path = tmp_path / f"{key}.json"
    path.write_text(json.dumps({"key": key, "result": {"status": "ok", "forged": 1}}), encoding="utf-8")
    assert cache.get(key) is None
    assert valid_cv_result(_good_result(1), 2) is False and valid_cv_result({**_good_result(), "extra": 1}, 2) is False
    path.write_text(json.dumps({"key": key, "result": _good_result(), "result_sha256": "0" * 64}), encoding="utf-8")                      # digest sai
    assert cache.get(key) is None
    path.write_text(json.dumps({"key": "other", "result": _good_result(), "result_sha256": "0" * 64}), encoding="utf-8")
    assert cache.get(key) is None and cache.rejected == 3 and cache.hits == 1
    bad = _good_result()
    bad["pooled"]["lift_vnd"] = None
    assert valid_cv_result(bad, 2) is False


def test_cache_rejects_a_payload_with_matching_key_and_digest_but_invalid_schema(tmp_path):
    """Khoa + digest dung nhung schema ket qua hong/thieu/du khoa => bo qua (khong tin digest thay cho schema)."""
    from reg_v4.contract import sha256_json
    cache = CVCache(tmp_path, {"b": 1}, n_folds=2)
    key = cache.key("cv", "y", {"a": 2}, "tree")
    path = tmp_path / f"{key}.json"
    for bad in ({"status": "ok", "forged": 1}, {**_good_result(1)}, {**_good_result(), "extra": 1}):
        path.write_text(json.dumps({"key": key, "result": bad, "result_sha256": sha256_json(bad)}), encoding="utf-8")
        assert cache.get(key) is None
    assert cache.rejected == 3 and cache.hits == 0
    good = _good_result()
    path.write_text(json.dumps({"key": key, "result": good, "result_sha256": sha256_json(good)}), encoding="utf-8")
    assert cache.get(key) == good and cache.hits == 1                                           # cung duong dan: payload hop le thi dung

@pytest.mark.parametrize("variant", ["train_labels", "provenance", "environment", "dataset_sha"])
def test_cache_misses_when_train_labels_code_env_or_dataset_change(tmp_path, variant):
    cache_dir = tmp_path / "cache"
    frames = frames_for(1)
    base_kwargs = dict(cache_dir=cache_dir, provenance={"aggregate_sha256": "a" * 64}, env_status={"fingerprint": "e" * 8, "status": "pinned"}, dataset={"samples_content_sha256": "d" * 64})
    r1, _ = _run(frames, tmp_path / "r1", **base_kwargs)
    assert r1["nominal_vs_actual"]["cache"]["puts"] > 0
    kwargs = dict(base_kwargs)
    f2 = frames
    if variant == "train_labels":
        f2 = poison(frames, splits=("train",))                                                                                          # cung so hang/preflight, khac nhan TRAIN
    elif variant == "provenance":
        kwargs["provenance"] = {"aggregate_sha256": "b" * 64}
    elif variant == "environment":
        kwargs["env_status"] = {"fingerprint": "f" * 8, "status": "pinned"}
    else:
        kwargs["dataset"] = {"samples_content_sha256": "9" * 64}
    r2, _ = _run(f2, tmp_path / "r2", **kwargs)
    assert r2["nominal_vs_actual"]["cache"]["hits"] == 0, variant


def test_cache_misses_when_two_train_labels_are_swapped_while_the_preflight_is_identical(tmp_path):
    """Chot `train_digest` (khong dua vao preflight): hoan doi nhan cua hai hang TRAIN giu nguyen preflight nhung doi ma tran/nhan => cache PHAI miss."""
    cache_dir = tmp_path / "cache"
    base = dict(cache_dir=cache_dir, provenance={"aggregate_sha256": "a" * 64}, env_status={"fingerprint": "e" * 8, "status": "pinned"}, dataset={"samples_content_sha256": "d" * 64})
    frames = frames_for(1)
    r1, _ = _run(frames, tmp_path / "r1", **base)
    assert r1["nominal_vs_actual"]["cache"]["puts"] > 0
    tr0 = frames["train"]
    y0, cur0 = tr0["y_true"].to_numpy(float), tr0["current_price"].to_numpy(float)
    changed = np.flatnonzero(np.abs(y0 / cur0 - 1.0) > 0.05)
    assert len(changed) > 4
    swapped = None
    for a in range(0, len(changed) - 1):
        i, j = int(changed[a]), int(changed[-1 - a])
        if i == j or y0[i] == y0[j]:
            continue
        y = y0.copy()
        y[i], y[j] = y0[j], y0[i]
        if np.all(np.abs(y[[i, j]] / cur0[[i, j]] - 1.0) > 0.05):                               # van la hang "doi gia" => dem nhom giu nguyen
            swapped = y
            break
    assert swapped is not None
    f2 = {k: v.copy() for k, v in frames.items()}
    f2["train"]["y_true"] = swapped
    r2, _ = _run(f2, tmp_path / "r2", **base)
    assert r2["preflight"]["sha256"] == r1["preflight"]["sha256"]                                # cung preflight => chi train_digest co the phan biet
    assert r2["nominal_vs_actual"]["cache"]["hits"] == 0
    tl1, tl2 = (json.loads((tmp_path / n / "h1_tune_lock.json").read_text(encoding="utf-8")) for n in ("r1", "r2"))
    assert len(tl1["train_digest"]) == 64 and tl1["train_digest"] != tl2["train_digest"]           # TUNE-LOCK ghim digest THAT cua TRAIN (doi khi nhan doi)


def test_cache_hits_when_nothing_changes_and_reports_schedule(tmp_path):
    cache_dir = tmp_path / "cache"
    frames = frames_for(1)
    _run(frames, tmp_path / "r1", cache_dir=cache_dir)
    r2, _ = _run(frames, tmp_path / "r2", cache_dir=cache_dir)
    sched = r2["nominal_vs_actual"]["schedule_after_dedupe"]
    assert r2["nominal_vs_actual"]["cache"]["hits"] > 0 and sched["families"]["hgb_l1"]["evaluated"] == sched["families"]["hgb_l1"]["scheduled_candidates"]
    assert sched["families"]["hgb_l1"]["cache_hits"] == sched["families"]["hgb_l1"]["evaluated"] and sched["controls"]["ridge"]["cache_hits"] == 3


# --------------------------------------------------------------------------- deadline
def _fake_ok_cv():
    return {"status": "ok", "reason": None, "per_fold": [{"fold": 0}], "pooled": {"lift_vnd": 0.1, "lift_log": 0.1, "mae_vnd": 1.0, "mae_log": 1.0, "n_val": 1}, "seconds": 0.0}


def test_over_budget_before_ridge_runs_no_cv_and_is_incomplete(monkeypatch):
    calls = []
    monkeypatch.setattr(runner_mod, "_cv", lambda *a, **k: calls.append(k.get("params")) or _fake_ok_cv())
    ledger = FitLedger(10.0, clock=lambda: 1000.0)
    ledger._start = 0.0                                                                                                              # da qua han ngay tu dau
    out = _tune_control("ridge", "ridge", small_cfg_v4(), None, None, None, None, [], ledger, CVCache(None, {}), 1, ["f"])
    assert out["status"] == "incomplete" and out["reason"] == "time_budget_exceeded" and calls == [] and out["winner"] is None


def test_deadline_passed_during_last_candidate_leaves_family_incomplete(monkeypatch):
    clock = {"t": 0.0}

    def fake(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        if name == "hgb_l1-02":                                                                                                      # ung vien cuoi cua pool
            clock["t"] += 1000.0
        return _fake_ok_cv()
    monkeypatch.setattr(runner_mod, "_cv", fake)
    cfg = small_cfg_v4(n_iter=3)
    cfg["tuning"]["grid"]["enabled"] = False
    entry = _tune_family("hgb_l1", cfg["tuning"]["families"]["hgb_l1"], cfg, None, None, None, None, None, FitLedger(500.0, clock=lambda: clock["t"]), CVCache(None, {}), 1, "cpu")
    assert entry["status"] == "incomplete" and entry["reason"] == "time_budget_exceeded_after_last_candidate" and entry["complete"] is False and entry["winner_A"] is None
    ridge_clock = {"t": 0.0}

    def fake_ridge(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        if name == "ridge-a2":
            ridge_clock["t"] += 1000.0
        return _fake_ok_cv()
    monkeypatch.setattr(runner_mod, "_cv", fake_ridge)
    out = _tune_control("ridge", "ridge", small_cfg_v4(), None, None, None, None, [], FitLedger(500.0, clock=lambda: ridge_clock["t"]), CVCache(None, {}), 1, ["f"])
    assert out["status"] == "incomplete" and out["reason"] == "time_budget_exceeded_after_last_candidate"


def test_fits_are_skipped_not_run_when_over_budget_and_null_fits_are_recorded_as_failed():
    called = []
    m = _Model("m", "fam", lambda: called.append(1), "tree", {}, "finalist")
    ledger = FitLedger(10.0, clock=lambda: 1000.0)
    ledger._start = 0.0
    _fit_train(m, {"tree": np.zeros((2, 1))}, np.zeros(2), np.ones(2), ledger, "refit")
    assert m.status == "skipped" and m.reason == "time_budget_exceeded" and called == [] and ledger.entries[-1]["status"] == "skipped" and ledger.entries[-1]["fits"] == 0
    pool = {"m": _Model("m", "fam", lambda: called.append(2), "tree", {}, "finalist")}
    pool["m"].z_val = np.zeros(2)
    import pandas as pd

    class _Ev:
        def lifts(self, z):
            return {"lift_vnd": 0.1, "lift_log": 0.1}
    tr = pd.DataFrame({"vn_observation_date": ["2026-01-01", "2026-01-02"]})
    out = _null_test(small_cfg_v4(null_n=3), "m", pool, tr, np.zeros(2), None, None, _Ev(), None, ledger)
    assert out["status"] in ("failed", "incomplete") and out["successful"] == 0 and out["failed"] == 3 and called == []


# --------------------------------------------------------------------------- GPT 32: R2-M2 / M4
def test_pilot_projection_does_not_cut_the_family_before_the_deadline(monkeypatch):
    clock = {"t": 0.0}

    def fake(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        clock["t"] += 10.0                                                                                  # moi ung vien 10 s; pilot x 12 = 120 s
        return _fake_ok_cv()
    monkeypatch.setattr(runner_mod, "_cv", fake)
    cfg = small_cfg_v4(n_iter=12)
    cfg["tuning"]["grid"]["enabled"] = False
    spec = cfg["tuning"]["families"]["hgb_l1"]
    entry = _tune_family("hgb_l1", spec, cfg, None, None, None, None, None, FitLedger(10_000.0, clock=lambda: clock["t"]), CVCache(None, {}), 1, "cpu")
    assert entry["complete"] and len(entry["candidates"]) == 12
    clock["t"] = 0.0
    tight = FitLedger(130.0, clock=lambda: clock["t"])                                                       # du phong 120 s > con lai sau pilot (120 s) nhung CHUA toi han that
    entry2 = _tune_family("hgb_l1", spec, cfg, None, None, None, None, None, tight, CVCache(None, {}), 1, "cpu")
    assert entry2["complete"] and len(entry2["candidates"]) == 12 and "pilot_projection" in entry2          # chi ghi log du phong, khong cat som
    clock["t"] = 0.0
    short = FitLedger(55.0, clock=lambda: clock["t"])                                                        # het gio THAT giua chung => cat
    entry3 = _tune_family("hgb_l1", spec, cfg, None, None, None, None, None, short, CVCache(None, {}), 1, "cpu")
    assert entry3["status"] == "incomplete" and len(entry3["candidates"]) == 6 and entry3["winner_A"] is None


def test_family_with_all_cv_failed_or_undefined_scorer_is_not_complete(monkeypatch):
    cfg = small_cfg_v4(n_iter=3)
    spec = cfg["tuning"]["families"]["hgb_l1"]

    def failed(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        return {"status": "failed", "reason": "boom", "per_fold": [], "pooled": None, "seconds": 0.0}
    monkeypatch.setattr(runner_mod, "_cv", failed)
    e1 = _tune_family("hgb_l1", spec, cfg, None, None, None, None, None, FitLedger(3600.0), CVCache(None, {}), 1, "cpu")
    assert e1["complete"] is False and e1["status"] == "failed" and e1["winner_A"] is None and e1["winner_B"] is None and e1["reason"].startswith("no_winner_for_scorer")

    def b_undefined(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        return {"status": "ok", "reason": None, "per_fold": [{"fold": 0}], "pooled": {"lift_vnd": 0.1, "lift_log": None, "mae_vnd": 1.0, "mae_log": 1.0, "n_val": 1}, "seconds": 0.0}
    monkeypatch.setattr(runner_mod, "_cv", b_undefined)
    e2 = _tune_family("hgb_l1", spec, cfg, None, None, None, None, None, FitLedger(3600.0), CVCache(None, {}), 1, "cpu")
    assert e2["complete"] is False and e2["status"] == "failed" and e2["reason"] == "no_winner_for_scorer_B" and e2["winner_A"] is None     # khong de lai winner mot nua


def _cv_report(**over):
    base = {"branch": "cv", "families": {"hgb_l1": {"complete": True, "winner_A": {"candidate_id": "a"}, "winner_B": {"candidate_id": "b"}}}, "ablation": {"status": "evaluated"},
            "null_test": {"status": "ok"}, "device": {"verification": {"complete": True}}, "deadline": {"exceeded_before_eval_lock": False}}
    return {**base, **over}


def _models(**status):
    out = {}
    for n in ("hgb_l2", "xgb_l2", "rf_l2", "ridge"):
        m = _model(n, n, "control")
        m.status = status.get(n, "ok")
        out[n] = m
    out["hgb_l1-00"] = _model("hgb_l1-00", "hgb_l1", "finalist")
    return out


def test_contract_issues_distinguish_rejected_ablation_from_missing_ones_and_registered_controls():
    from reg_v4.runner import contract_issues
    cfg = small_cfg_v4()
    assert contract_issues(_cv_report(), cfg, _models()) == []
    rejected = _cv_report(ablation={"status": "evaluated", "decision": {"accepted": False}})
    assert contract_issues(rejected, cfg, _models()) == []                                                 # bi validation bac = hop le
    skipped = contract_issues(_cv_report(ablation={"status": "skipped", "reason": "time_budget_exceeded"}), cfg, _models())
    assert len(skipped) == 1 and "ablation" in skipped[0] and "time_budget_exceeded" in skipped[0]            # bi bo do timeout/loi = van de
    assert any("control xgb_l2" in i for i in contract_issues(_cv_report(), cfg, _models(xgb_l2="skipped")))
    assert any("ho hgb_l1" in i for i in contract_issues(_cv_report(families={"hgb_l1": {"complete": True, "winner_A": None, "winner_B": {"candidate_id": "b"}}}), cfg, _models()))
    assert any("qua han" in i for i in contract_issues(_cv_report(deadline={"exceeded_before_eval_lock": True}), cfg, _models()))


def test_contract_issues_for_fixed_branch_separate_persistence_only_from_a_fitted_branch_missing_a_control():
    from reg_v4.contract import PIPELINE_FIXED
    from reg_v4.runner import contract_issues
    cfg = small_cfg_v4()
    base = {"branch": "fixed", "null_test": {"status": "ok"}, "device": {"verification": {"complete": True}}, "deadline": {"exceeded_before_eval_lock": False}}
    assert contract_issues({**base, "branch_mode": "persistence_only", "null_test": {"status": "not_applicable"}}, cfg, {}) == []              # nhanh duoc phep khi thieu donor
    models = {n: _model(n, n, "control") for n in ("hgb_l2", "xgb_l2", "rf_l2", "ridge")}
    models[PIPELINE_FIXED] = _model(PIPELINE_FIXED, "hgb_l1", "fixed_pipeline")
    assert contract_issues({**base, "branch_mode": "fixed"}, cfg, models) == []
    del models["ridge"]
    missing = contract_issues({**base, "branch_mode": "fixed", "controls_missing": {"ridge": "donor_has_no_params"}}, cfg, models)
    assert len(missing) == 1 and "ridge" in missing[0] and "donor_has_no_params" in missing[0]


def test_fixed_branch_missing_control_makes_contract_incomplete_in_a_real_run(tmp_path):
    cfg = small_cfg_v4()
    rep3, _ = _run(frames_for(1), tmp_path / "d3")
    donor = donor_for(14, cfg, {3: {**rep3, "branch": "cv"}})
    report, _ = _run(frames_for(14), tmp_path / "h14", cfg=cfg, h=14, donor={**donor, "controls": {k: v for k, v in donor["controls"].items() if k != "ridge"}})
    assert report["contract_complete"] is False and any("ridge" in i for i in report["contract_issues"])
    persist, _ = _run(frames_for(14), tmp_path / "h14p", cfg=cfg, h=14, donor=None)
    assert persist["branch_mode"] == "persistence_only" and persist["contract_issues"] == [] and persist["contract_complete"] is True


def test_deadline_passed_during_the_final_null_fit_is_flagged_and_not_complete(tmp_path):
    clock = {"t": 0.0}

    class _Ledger(FitLedger):
        def add(self, kind, name, **kw):
            super().add(kind, name, **kw)
            if kind == "null" and name.endswith("#perm1"):                                                  # fit null cuoi chay qua han
                clock["t"] += 10_000.0
    ledger = _Ledger(5000.0, clock=lambda: clock["t"])
    report, _ = _run(frames_for(1), tmp_path / "late", ledger=ledger)
    assert report["deadline"]["exceeded_before_eval_lock"] is True and report["contract_complete"] is False and any("qua han" in i for i in report["contract_issues"])


def test_cache_digest_depends_on_actual_content_not_sums_or_borders():
    from reg_v4.runner import _array_digest
    y = np.array([1.0, 5.0, 3.0, 7.0])
    swapped = np.array([1.0, 3.0, 5.0, 7.0])                                                                 # cung tong, cung hai bien
    assert float(y.sum()) == float(swapped.sum()) and y[0] == swapped[0] and y[-1] == swapped[-1]
    assert _array_digest("k", y) != _array_digest("k", swapped) and _array_digest("k", y) == _array_digest("k", y.copy())
    assert _array_digest("k", y) != _array_digest("k2", y) and _array_digest("k", y.reshape(2, 2)) != _array_digest("k", y)
