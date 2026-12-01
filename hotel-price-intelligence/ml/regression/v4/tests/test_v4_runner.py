"""Test dieu phoi train-v4 voi du lieu tong hop (PLAN-LOCK GPT 26 + checklist 1-3 cua GPT 26): trinh tu khoa, bat bien khi dau doc nhan, nhanh FIXED h14, cache/resume, ngan sach, mode."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from training.v3_contract import PERSISTENCE
from training.v3_runtime import FitLedger

from reg_v4.contract import PIPELINE_FIXED, ModeError, check_dataset_pin, check_mode, donor_for, load_config_v4
from reg_v4.locks import AccessViolation, LockError, SplitAccess, row_key_hash
from reg_v4.runner import run_horizon_v4
from v4_fixtures import FEATURES, frames_for, make_access, poison, small_cfg_v4


def _run(frames, out_dir, *, cfg=None, h=1, donor=None, **kw):
    cfg = cfg or small_cfg_v4()
    access = kw.pop("access", None) or make_access(frames)
    report = run_horizon_v4(access, FEATURES, h, cfg, mode="official", out_dir=out_dir, device_request="cpu", donor=donor, **kw)
    return report, access


@pytest.fixture(scope="module")
def h1(tmp_path_factory):
    out = tmp_path_factory.mktemp("h1")
    frames = frames_for(1)
    report, access = _run(frames, out / "run")
    return {"report": report, "access": access, "frames": frames, "out": out / "run", "root": out}


def test_cv_branch_end_to_end_structure(h1):
    r, out = h1["report"], h1["out"]
    assert r["status"] == "ok" and r["branch"] == "cv" and r["training_version"] == "training-1.4.0" and r["claim_ceiling"] == "C3_if_confirmed"
    fam = r["families"]["hgb_l1"]
    assert fam["complete"] and fam["winner_A"]["candidate_id"] and fam["winner_B"]["candidate_id"]
    origins = [c["origin"] for c in fam["candidates"]]
    assert origins.count("random") == 3 and origins.count("grid") == fam["grid"]["n_new"] and fam["grid"]["n_new"] >= 1
    assert all(i.startswith("hgb_l1-g") for i in fam["grid"]["candidate_ids"])
    assert set(r["control_tuning"]) == {"rf_l2", "ridge"} and all(t["status"] == "complete" for t in r["control_tuning"].values())
    assert r["control_tuning"]["rf_l2"]["grid"]["n_cells"] <= 27 and len(r["control_tuning"]["ridge"]["candidates"]) == 3
    names = {p.name for p in out.iterdir()}
    assert {"h1_preflight.json", "h1_tune_lock.json", "h1_eval_lock.json", "h1_test_lock.json", "h1_test_pred_receipt.json", "h1_report.json", "test_pred"} <= names
    assert r["locks"].keys() == {"tune_lock", "eval_lock", "test_lock"}
    assert r["hgb_pure"]["model_name"] == fam["winner_A"]["candidate_id"] and r["hgb_pure"]["matrix"] == "tree" and r["hgb_pure"]["n_features"] == len(FEATURES)
    assert r["donor_payload"]["hgb_l1_params"] == r["hgb_pure"]["params"] and set(r["donor_payload"]["controls"]) == {"rf_l2", "ridge"}
    roles = r["test_lock_roles"]
    required = {PERSISTENCE, "champion_A", "champion_B", "routed_A", "routed_B", "finalist:hgb_l1:A", "finalist:hgb_l1:B", "control:hgb_l2", "control:rf_l2", "control:ridge", "hgb_pure"}
    assert roles[0] == PERSISTENCE and required <= set(roles) and "control:xgb_l2" not in roles          # moi control fit duoc (gom Ridge); xgboost vang => khong co control:xgb_l2
    assert set(roles) - required <= {"ablation:ratio1"}
    val_dir = out / "val_pred" / "h1"
    assert {p.stem for p in val_dir.glob("*.parquet")} == {role.replace(":", "__") for role in roles}       # du doan validation theo VAI TRO (artifact co khoa hang/SHA)
    eval_lock = json.loads((out / "h1_eval_lock.json").read_text(encoding="utf-8"))
    assert eval_lock["val_pred_receipt_sha256"] == r["val_pred_receipt_sha256"] and set(eval_lock["role_specs"]) == set(roles)
    assert r["role_specs"]["champion_A"]["model"] == r["champions"]["A"]["winner"] and r["role_specs"]["hgb_pure"]["model"] == r["hgb_pure"]["model_name"]
    assert set(r["test"]["table"]) == set(roles) and r["test"]["scored_from"] == "test_pred artifacts"
    json.loads((out / "h1_report.json").read_text(encoding="utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    assert r["claims"]["claim_ready"] is False
    nom = r["nominal_vs_actual"]["nominal"]
    assert nom["family_cv_fits"] == 1 * (3 + 81) * 2 and nom["total"] > 0 and r["ledger"]["nominal"]["total"] == nom["total"]


def test_access_log_orders_test_stages_and_forbids_direct_test_get(h1):
    log = h1["access"].log
    stages = [(s, w) for s, w in log if w.startswith("test")]
    assert stages == [("eval_locked", "test:keys_only"), ("test_locked", "test:features"), ("test_locked", "test:sealed"), ("test_locked", "test:outcomes")]
    first_val = next(i for i, (s, w) in enumerate(log) if w == "validation")
    assert log[first_val][0] == "tune_locked" and all(s == "train" for s, w in log[:first_val])          # validation chi sau TUNE-LOCK
    with pytest.raises(AccessViolation):
        h1["access"].get("test")
    with pytest.raises(AccessViolation):
        h1["access"].test_outcomes()                                                                      # nhan test chi mo mot lan


def test_locks_are_exclusive_and_second_scoring_is_refused(h1, tmp_path):
    with pytest.raises(LockError):
        run_horizon_v4(make_access(h1["frames"]), FEATURES, 1, small_cfg_v4(), mode="official", out_dir=h1["out"], device_request="cpu")


def test_tune_lock_and_test_predictions_are_invariant_to_poisoned_validation_and_test_outcomes(h1, tmp_path):
    bad = poison(h1["frames"], splits=("validation", "test"))
    report_b, _ = _run(bad, tmp_path / "b")
    a, b = h1["report"], report_b
    assert a["locks"]["tune_lock"] == b["locks"]["tune_lock"]                                           # tune-lock chi phu thuoc TRAIN
    assert a["preflight"]["sha256"] == b["preflight"]["sha256"] and a["donor_payload"] == b["donor_payload"]
    assert a["hgb_pure"]["params"] == b["hgb_pure"]["params"]
    only_test_poison = poison(h1["frames"], splits=("test",))
    report_c, _ = _run(only_test_poison, tmp_path / "c")
    decide = lambda rep: {n: {m_: (p["use_model"], p["reason"]) for m_, p in pol.items()} for n, pol in rep["routing"]["policy_by_model"].items()}
    assert {k: v["winner"] for k, v in report_c["champions"].items()} == {k: v["winner"] for k, v in a["champions"].items()}              # champion/routing chi phu thuoc TRAIN+validation
    assert report_c["role_specs"] == a["role_specs"] and decide(report_c) == decide(a)                      # (so thuc co the lech ~1e-16 do da luong; quyet dinh thi khong)
    rc = json.loads((tmp_path / "c" / "h1_test_pred_receipt.json").read_text(encoding="utf-8"))
    ra = json.loads((h1["out"] / "h1_test_pred_receipt.json").read_text(encoding="utf-8"))
    pick = lambda rec, role: next(e for e in rec["roles"] if e["role"] == role)["sha256"]
    for role in ("persistence", "hgb_pure", "champion_A", "finalist:hgb_l1:B", "control:hgb_l2"):          # du doan test khong cham nhan: artifact tung vai tro (tat dinh) giong byte
        assert pick(rc, role) == pick(ra, role), role
    assert rc["row_keys_sha256"] == ra["row_keys_sha256"]
    pa = pd.read_parquet(h1["out"] / "test_pred" / "h1" / "hgb_pure.parquet")["pred_price"].to_numpy()
    pc = pd.read_parquet(tmp_path / "c" / "test_pred" / "h1" / "hgb_pure.parquet")["pred_price"].to_numpy()
    assert np.array_equal(pa, pc)
    assert a["test"]["table"]["hgb_pure"]["mae_vnd"] != report_c["test"]["table"]["hgb_pure"]["mae_vnd"]    # nhung diem cham doi (nhan test bi doi)


def test_predict_never_sees_outcome_columns(h1, tmp_path, monkeypatch):
    seen: list[set[str]] = []
    from training.encoder import TreeEncoder
    original = TreeEncoder.transform

    def spy(self, frame):
        seen.append(set(map(str, frame.columns)))
        return original(self, frame)
    monkeypatch.setattr(TreeEncoder, "transform", spy)
    _run(h1["frames"], tmp_path / "spy")
    test_calls = [cols for cols in seen if {"price_rolling_mean_14"} <= cols and "y_true" not in cols and "current_price" in cols]
    assert test_calls                                                                                    # co lan transform cua TEST khong co y_true
    last = seen[-1]
    assert "y_true" not in last and not any(c.startswith(("y_", "label_", "has_label_")) for c in last)


def test_test_prediction_artifacts_match_report_scores_and_are_hash_pinned(h1):
    out, r = h1["out"], h1["report"]
    receipt = json.loads((out / "h1_test_pred_receipt.json").read_text(encoding="utf-8"))
    assert [e["role"] for e in receipt["roles"]] == r["test_lock_roles"] and receipt["row_keys_sha256"] == json.loads((out / "h1_test_lock.json").read_text(encoding="utf-8"))["row_keys_sha256"]
    frame = pd.read_parquet(out / "test_pred" / "h1" / "hgb_pure.parquet")
    assert list(frame.columns)[-1] == "pred_price" and "y_true" not in frame.columns and "current_price" not in frame.columns
    assert row_key_hash(frame.drop(columns=["pred_price"])) == receipt["row_keys_sha256"]


def test_fixed_branch_h14_with_donor_fits_one_pipeline_without_cv(h1, tmp_path):
    cfg = small_cfg_v4()
    donor = donor_for(14, cfg, {3: {**h1["report"], "branch": "cv"}})
    assert donor is not None and donor["source_horizon"] == 3 and donor["hgb_l1_params"] == h1["report"]["donor_payload"]["hgb_l1_params"]
    frames = frames_for(14)
    report, access = _run(frames, tmp_path / "h14", cfg=cfg, h=14, donor=donor)
    assert report["status"] == "ok" and report["branch"] == "fixed" and report["branch_mode"] == "fixed" and report["claim_ceiling"] == "fixed_not_tuned"
    kinds = {e["kind"] for e in report["ledger"]["entries"]}
    assert not kinds & {"cv", "pilot", "grid", "refit", "ablation", "control_cv", "control_grid"} and "fixed_fit" in kinds
    assert "families" not in report and "preflight" not in report and "champions" not in report
    roles = report["test_lock_roles"]
    assert roles[0] == PERSISTENCE and f"pipeline:{PIPELINE_FIXED}" in roles and "hgb_pure" in roles and "control:ridge" in roles and "control:rf_l2" in roles
    assert not any(r.startswith(("routed", "champion", "finalist")) for r in roles)
    assert report["hgb_pure"]["model_name"] == PIPELINE_FIXED and report["hgb_pure"]["donor_horizon"] == 3 and report["hgb_pure"]["n_features"] == len(FEATURES)
    assert report["test"]["table"]["hgb_pure"] == report["test"]["table"][f"pipeline:{PIPELINE_FIXED}"]
    tune = json.loads((tmp_path / "h14" / "h14_tune_lock.json").read_text(encoding="utf-8"))
    assert tune["ratio_block"] is False and tune["matrix"] == "tree" and tune["pipeline"] == PIPELINE_FIXED and tune["donor"]["source_horizon"] == 3


def test_fixed_branch_without_donor_is_persistence_only(tmp_path):
    report, access = _run(frames_for(14), tmp_path / "h14p", h=14, donor=None)
    assert report["status"] == "ok" and report["branch_mode"] == "persistence_only" and report["hgb_pure"] is None
    assert report["test_lock_roles"] == [PERSISTENCE] and set(report["test"]["table"]) == {PERSISTENCE}
    assert report["test"]["table"][PERSISTENCE]["lift_vnd"] == 0.0 or abs(report["test"]["table"][PERSISTENCE]["lift_vnd"]) < 1e-12


def test_fixed_tune_lock_unchanged_by_poisoned_h14_val_test_and_by_poisoned_donor_horizon_val_test(h1, tmp_path):
    cfg = small_cfg_v4()
    rep3_bad, _ = _run(poison(frames_for(1), ("validation", "test")), tmp_path / "d_bad")
    donor_good = donor_for(14, cfg, {3: {**h1["report"], "branch": "cv"}})
    donor_bad = donor_for(14, cfg, {3: {**rep3_bad, "branch": "cv"}})
    assert donor_good == donor_bad                                                                      # donor chi phu thuoc TRAIN cua horizon nguon
    f14 = frames_for(14)
    a, _ = _run(f14, tmp_path / "x14a", cfg=cfg, h=14, donor=donor_good)
    b, _ = _run(poison(f14, ("validation", "test")), tmp_path / "x14b", cfg=cfg, h=14, donor=donor_bad)
    assert a["locks"]["tune_lock"] == b["locks"]["tune_lock"]


def test_cv_cache_resumes_identically_and_does_not_change_locks(h1, tmp_path):
    cache = tmp_path / "cache"
    r1, _ = _run(h1["frames"], tmp_path / "c1", cache_dir=cache)
    r2, _ = _run(h1["frames"], tmp_path / "c2", cache_dir=cache)
    assert r1["nominal_vs_actual"]["cache"]["hits"] == 0 and r1["nominal_vs_actual"]["cache"]["puts"] > 0
    assert r2["nominal_vs_actual"]["cache"]["hits"] == r1["nominal_vs_actual"]["cache"]["puts"]
    assert r1["locks"]["tune_lock"] == r2["locks"]["tune_lock"] == h1["report"]["locks"]["tune_lock"]
    assert r2["families"]["hgb_l1"]["candidates"][0]["cache_hit"] is True
    cached_fits = sum(e.get("cached_fits", 0) for e in r2["ledger"]["entries"])
    assert cached_fits > 0 and r2["ledger"]["total_fits"] < r1["ledger"]["total_fits"]


def test_cache_key_changes_with_config(h1, tmp_path):
    cache = tmp_path / "cache"
    _run(h1["frames"], tmp_path / "k1", cache_dir=cache)
    cfg2 = small_cfg_v4(n_iter=4)
    r2, _ = _run(h1["frames"], tmp_path / "k2", cfg=cfg2, cache_dir=cache)
    assert r2["nominal_vs_actual"]["cache"]["hits"] == 0                                                 # config khac => khong dung lai


def test_time_budget_exceeded_family_is_excluded_not_interim(tmp_path):
    ticks = {"t": 0.0}

    def clock():
        ticks["t"] += 100.0                                                                              # moi lan hoi dong ho nhay 100 s => vuot ngan sach ngay
        return ticks["t"]
    ledger = FitLedger(50.0, clock=clock)
    report, _ = _run(frames_for(1), tmp_path / "tb", ledger=ledger)
    assert report["status"] == "ok" and report["families"]["hgb_l1"]["status"] == "incomplete" and not report["families"]["hgb_l1"]["complete"]
    assert report["hgb_pure"] is None and report["finalists"] == {} and report["contract_complete"] is False         # ho het ngan sach: khong finalist, khong winner tam
    assert not any(n.startswith("hgb_l1") for n in report["test_lock_roles"]) and report["families"]["hgb_l1"]["winner_A"] is None
    assert report["control_tuning"]["rf_l2"]["status"] == "incomplete" and report["controls"]["rf_l2"]["status"] == "failed"      # control het ngan sach cung bi loai, khong gan mac dinh
    assert report["nominal_vs_actual"]["nominal"]["total"] > report["ledger"]["total_fits"]                                    # mau so danh nghia vs thuc te duoc ghi
    assert any("ho hgb_l1" in w for w in report["warnings"]) and report["contract_issues"]
    assert report["ablation"]["status"] == "skipped"


def test_preflight_infeasible_horizon_is_not_evaluated_and_writes_no_locks(tmp_path):
    frames = frames_for(1, train_days=20)
    cfg = small_cfg_v4()
    cfg["cv"]["min_train_days"] = 14
    from training.config import _with_hash
    cfg = _with_hash(cfg)
    report, access = _run(frames, tmp_path / "pf", cfg=cfg)
    assert report["status"] == "not_evaluated" and "preflight_infeasible" in report["reason"]
    assert not (tmp_path / "pf" / "h1_tune_lock.json").exists() and access.stage == "train"
    assert not any(w == "validation" or w.startswith("test") for _, w in access.log)                     # khong cham validation/test khi khong kha thi


def test_mode_guards():
    cfg = load_config_v4()
    meta = {"contract": {"evaluation_horizons": [1, 3, 14], "computed_label_horizons": [1, 3, 7, 14], "purpose": "official"},
            "samples_content_sha256": cfg["research"]["h7"]["requires"]["content_sha256"], "dataset_name": cfg["research"]["h7"]["requires"]["dataset_version"]}
    assert check_mode("official", [1, 3, 14], meta, cfg) == [1, 3, 14]
    for bad in ([1, 3, 7, 14], [1, 3], [7]):
        with pytest.raises(ModeError):
            check_mode("official", bad, meta, cfg)
    with pytest.raises(ModeError):
        check_mode("official", [1, 3, 14], {**meta, "contract": {**meta["contract"], "evaluation_horizons": [1, 3, 7, 14]}}, cfg)
    assert check_mode("research_h7", [7], meta, cfg) == [7]
    with pytest.raises(ModeError):
        check_mode("research_h7", [7], {**meta, "samples_content_sha256": "0" * 64}, cfg)
    with pytest.raises(ModeError):
        check_mode("research_h7", [7], {**meta, "contract": {**meta["contract"], "computed_label_horizons": [1, 3, 14]}}, cfg)
    with pytest.raises(ModeError):
        check_mode("research_h7", [3], meta, cfg)
    with pytest.raises(ModeError):
        check_mode("nonsense", [1, 3, 14], meta, cfg)


def test_dataset_pin_guard():
    cfg = load_config_v4()
    meta = {"contract": {"evaluation_horizons": [1, 3, 14], "computed_label_horizons": [1, 3, 7, 14], "purpose": "official"},
            "samples_content_sha256": cfg["dataset_pin"]["content_sha256"], "dataset_name": cfg["dataset_pin"]["dataset_version"]}
    assert check_dataset_pin(meta, cfg)["checked"] is True
    for bad in ({**meta, "dataset_name": "ds_other"}, {**meta, "samples_content_sha256": "1" * 64}, {**meta, "contract": {**meta["contract"], "purpose": "dev"}},
                {**meta, "contract": {**meta["contract"], "evaluation_horizons": [1, 3, 7, 14]}}, {**meta, "contract": {**meta["contract"], "computed_label_horizons": [1, 3, 14]}}):
        with pytest.raises(ModeError):
            check_dataset_pin(bad, cfg)


def test_test_scores_come_from_the_stored_artifacts_not_the_estimators(h1, tmp_path, monkeypatch):
    import reg_v4.runner as runner_mod
    original = runner_mod.write_test_prediction

    def corrupt(dir_, role, keys, price):
        return original(dir_, role, keys, np.asarray(price, float) * (2.0 if role == "hgb_pure" else 1.0))        # artifact luu gia gap doi
    monkeypatch.setattr(runner_mod, "write_test_prediction", corrupt)
    report, _ = _run(h1["frames"], tmp_path / "tamper")
    honest = h1["report"]["test"]["table"]["hgb_pure"]
    assert report["test"]["table"]["hgb_pure"]["mae_vnd"] != honest["mae_vnd"]                         # diem cham phan anh artifact da luu
    assert report["test"]["table"]["control:hgb_l2"]["mae_vnd"] == h1["report"]["test"]["table"]["control:hgb_l2"]["mae_vnd"]    # role khac khong doi


def test_grid_is_centered_on_the_scorer_a_winner_and_grid_cells_neighbour_it(h1):
    fam = h1["report"]["families"]["hgb_l1"]
    random_c = [c for c in fam["candidates"] if c["origin"] == "random"]
    best_a = max(random_c, key=lambda c: c["pooled"]["lift_vnd"])
    assert fam["grid"]["center"]["winner"] in {c["candidate_id"] for c in random_c}
    assert next(c for c in random_c if c["candidate_id"] == fam["grid"]["center"]["winner"])["pooled"]["lift_vnd"] >= best_a["pooled"]["lift_vnd"] - 1e-12
    center_params = next(c for c in random_c if c["candidate_id"] == fam["grid"]["center"]["winner"])["params"]
    space = load_config_v4()["tuning"]["families"]["hgb_l1"]["space"]
    for c in fam["candidates"]:
        if c["origin"] != "grid":
            continue
        for axis in fam["grid"]["axes"]:
            i, j = space[axis].index(center_params[axis]), space[axis].index(c["params"][axis])
            assert abs(i - j) <= 1                                                                    # chi hang xom lien ke tren moi truc
        for axis in set(c["params"]) - set(fam["grid"]["axes"]):
            assert c["params"][axis] == center_params[axis]                                           # truc khac giu nguyen
    best_all = max(c["pooled"]["lift_vnd"] for c in fam["candidates"])
    winner_a = next(c for c in fam["candidates"] if c["candidate_id"] == fam["winner_A"]["candidate_id"])
    assert winner_a["pooled"]["lift_vnd"] >= best_all - 1e-12                                              # winner A la tot nhat tren HOP pool + luoi


def test_xgboost_families_and_controls_run_through_the_same_stages_with_a_fake_xgboost(tmp_path, monkeypatch):
    from v3_fixtures import install_fake_xgboost
    fake = install_fake_xgboost(monkeypatch)
    cfg = small_cfg_v4(families=("hgb_l1", "xgb_abs", "xgb_ph"), n_iter=2)
    report, _ = _run(frames_for(1), tmp_path / "xgb", cfg=cfg)
    assert report["status"] == "ok" and report["device"]["device"] == "cpu" and report["device"]["verification"]["complete"] is True
    for fam in ("hgb_l1", "xgb_abs", "xgb_ph"):
        entry = report["families"][fam]
        assert entry["complete"] and entry["winner_A"]["candidate_id"] and any(c["origin"] == "grid" for c in entry["candidates"]) or fam == "hgb_l1"
    assert report["controls"]["xgb_l2"]["role"] == "control" and "control:xgb_l2" in report["test_lock_roles"] and {"finalist:xgb_abs:A", "finalist:xgb_ph:B"} <= set(report["test_lock_roles"])
    assert any(i.kwargs.get("objective") == "reg:pseudohubererror" and "huber_slope" in i.kwargs for i in fake.instances)
    assert report["contract_complete"] is True and report["hgb_pure"]["model_name"].startswith("hgb_l1")        # hgb_pure luon la HGB-L1 du champion la ho khac


def test_grid_center_follows_scorer_a_even_when_scorer_b_prefers_another_candidate(monkeypatch):
    import reg_v4.runner as runner_mod
    from reg_v4.runner import CVCache
    scores = {"hgb_l1-00": (0.10, 0.00), "hgb_l1-01": (0.00, 0.20), "hgb_l1-02": (0.05, 0.05)}          # (lift_vnd [A], lift_log [B])

    def fake_cv(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        a, b = scores.get(name, (-1.0, -1.0))
        return {"status": "ok", "reason": None, "per_fold": [{"fold": 0}], "pooled": {"lift_vnd": a, "lift_log": b, "mae_vnd": 1.0, "mae_log": 1.0}, "seconds": 0.0}
    monkeypatch.setattr(runner_mod, "_cv", fake_cv)
    cfg = small_cfg_v4(n_iter=3)
    entry = runner_mod._tune_family("hgb_l1", cfg["tuning"]["families"]["hgb_l1"], cfg, None, None, None, None, None, FitLedger(3600.0), CVCache(None, {}), 1, "cpu")
    assert entry["grid"]["center"]["winner"] == "hgb_l1-00"                                              # tam luoi = winner scorer A, khong phai scorer B (hgb_l1-01)
    assert entry["winner_A"]["candidate_id"] == "hgb_l1-00" and entry["winner_B"]["candidate_id"] == "hgb_l1-01"


def test_tune_lock_file_pins_the_selection_and_inputs(h1):
    lock = json.loads((h1["out"] / "h1_tune_lock.json").read_text(encoding="utf-8"))
    rep = h1["report"]
    fam = rep["families"]["hgb_l1"]
    assert lock["config_sha256"] == rep["config_sha256"] and lock["preflight_sha256"] == rep["preflight"]["sha256"] and lock["horizon"] == 1 and lock["branch"] == "cv"
    assert lock["families"]["hgb_l1"]["winner_A"]["candidate_id"] == fam["winner_A"]["candidate_id"] and lock["families"]["hgb_l1"]["winner_B"]["candidate_id"] == fam["winner_B"]["candidate_id"]
    assert lock["families"]["hgb_l1"]["grid"]["candidate_ids"] == fam["grid"]["candidate_ids"] and lock["families"]["hgb_l1"]["n_candidates"] == len(fam["candidates"])
    assert lock["finalists"][fam["winner_A"]["candidate_id"]]["params"] == rep["hgb_pure"]["params"]
    assert lock["controls"]["rf_l2"]["tuning"]["winner"]["params"] == rep["control_tuning"]["rf_l2"]["winner"]["params"] and lock["controls"]["ridge"]["tuning"]["winner"]
    assert "validation" not in json.dumps(lock) and "test" not in {k for k in lock}                      # khong dau vet validation/test trong khoa TRAIN


def test_budget_exhausted_inside_the_grid_leaves_the_family_incomplete_without_interim_winner(monkeypatch):
    import reg_v4.runner as runner_mod
    from reg_v4.runner import CVCache
    clock = {"t": 0.0}

    def fake_cv(ledger, cache, kind, name, build, X, ztr, ctr, ytr, folds, *, params, matrix, **extra):
        if kind == "grid":
            clock["t"] += 1000.0                                                                              # ung vien luoi dau tien lam vuot ngan sach
        return {"status": "ok", "reason": None, "per_fold": [{"fold": 0}], "pooled": {"lift_vnd": 0.1, "lift_log": 0.1, "mae_vnd": 1.0, "mae_log": 1.0}, "seconds": 0.0}
    monkeypatch.setattr(runner_mod, "_cv", fake_cv)
    cfg = small_cfg_v4(n_iter=3)
    ledger = FitLedger(500.0, clock=lambda: clock["t"])
    entry = runner_mod._tune_family("hgb_l1", cfg["tuning"]["families"]["hgb_l1"], cfg, None, None, None, None, None, ledger, CVCache(None, {}), 1, "cpu")
    assert entry["status"] == "incomplete" and entry["reason"] == "time_budget_exceeded_in_grid" and entry["complete"] is False
    assert entry["winner_A"] is None and entry["winner_B"] is None and sum(c["origin"] == "grid" for c in entry["candidates"]) == 1


def test_real_xgboost_when_installed_runs_all_three_families_and_verifies_the_device(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, "xgboost", raising=False)                                   # go gia lap  cua conftest de dung thu vien that
    pytest.importorskip("xgboost")
    cfg = small_cfg_v4(families=("hgb_l1", "xgb_abs", "xgb_ph"), n_iter=2)
    report, _ = _run(frames_for(1), tmp_path / "realxgb", cfg=cfg)
    assert report["status"] == "ok" and report["device"]["device"] == "cpu" and report["device"]["verification"]["complete"] is True
    assert all(report["families"][f]["complete"] for f in ("hgb_l1", "xgb_abs", "xgb_ph")) and report["contract_complete"] is True
    assert {"control:xgb_l2", "finalist:xgb_abs:A", "finalist:xgb_ph:A"} <= set(report["test_lock_roles"])
