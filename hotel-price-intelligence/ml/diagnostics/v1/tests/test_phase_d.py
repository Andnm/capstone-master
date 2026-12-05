"""Phase D: ham thuan (nhom feature, proxy peer, cong sai so, delta ghep doi) va luot end-to-end tren du lieu tong hop voi upstream that cua train-v4."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from diag_d1 import consume, pins, verify_run
from diag_d1.ablation import arm_features, check_partition, paired_delta_mae
from diag_d1.data import DiagData
from diag_d1.peer import peer_features, peer_table
from diag_d1.replay import ReplayDataError, relative_diff
from diag_d1.runner import run_phase_d
from diag_d1.shap_tree import sample_rows
from diag_d1.upstream import Upstream, UpstreamError
from diag_d1.verify_run import verify_phase_d
from diag_fixtures import FEATURES, build_upstream, sha, write_manifest
from reg_v4.locks import KEY_COLUMNS
from training.v3_metrics import EvalSet

pytest.importorskip("xgboost")


def test_ablation_groups_partition_the_36_features():
    check_partition(FEATURES)
    assert len(FEATURES) == 36
    assert {arm: len(arm_features(arm, FEATURES)) for arm in pins.ARMS} == {"full": 36, "no_calendar": 26, "no_lead_time": 33, "no_history": 22,
                                                                           "no_room_rate": 30, "full_peer": 36}
    for arm in pins.ARMS:
        assert set(pins.NEVER_ABLATED) <= set(arm_features(arm, FEATURES))
    with pytest.raises(ValueError):
        check_partition(FEATURES[:-1])
    with pytest.raises(ValueError):
        check_partition(FEATURES + ["peer_price_ratio"])


def test_peer_features_match_a_brute_force_definition():
    rng = np.random.default_rng(3)
    days = [f"2026-10-{d:02d}" for d in (6, 7, 8, 10)]
    rows = [{"hotel_id": f"h{rng.integers(0, 9)}", "checkin_date": f"2026-12-{rng.integers(1, 3):02d}", "vn_observation_date": days[rng.integers(0, 4)],
             "city": ["A", "B"][rng.integers(0, 2)], "current_price": float(rng.uniform(100, 900))} for _ in range(700)]
    pool = pd.DataFrame(rows)
    ratio, count = peer_features(pool, peer_table(pool), min_peers=5)
    seen_missing = seen_value = False
    for i, row in pool.iterrows():
        prev = (pd.Timestamp(row.vn_observation_date) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        peers = pool[(pool.city == row.city) & (pool.checkin_date == row.checkin_date) & (pool.vn_observation_date == prev) & (pool.hotel_id != row.hotel_id)]
        medians = peers.groupby("hotel_id").current_price.median()
        assert count[i] == len(medians)
        if len(medians) >= 5:
            assert ratio[i] == pytest.approx(row.current_price / medians.median(), rel=1e-12)
            seen_value = True
        else:
            assert np.isnan(ratio[i])
            seen_missing = True
    assert seen_value and seen_missing
    assert (count[pool.vn_observation_date == "2026-10-10"] == 0).all()        # ngay 09 khong co trong pool


def test_relative_diff_gate_counts_rows_over_tolerance():
    reference = np.array([100.0, 200.0, 300.0])
    ok = relative_diff(reference * (1 + 5e-7), reference, 1e-6)
    assert ok["pass"] and ok["n_over"] == 0
    bad = relative_diff(reference * np.array([1.0, 1 + 2e-6, 1.0]), reference, 1e-6)
    assert not bad["pass"] and bad["n_over"] == 1 and bad["max_rel_diff"] == pytest.approx(2e-6, rel=1e-3)
    with pytest.raises(ReplayDataError):
        relative_diff(reference[:2], reference, 1e-6)
    with pytest.raises(ReplayDataError):
        relative_diff(np.array([np.nan, 1.0, 1.0]), reference, 1e-6)


def test_paired_delta_mae_matches_direct_computation():
    rng = np.random.default_rng(1)
    n = 600
    frame = pd.DataFrame({"hotel_id": [f"h{i % 20}" for i in range(n)], "vn_observation_date": ["2026-10-06"] * n, "y_true": rng.uniform(100, 200, n),
                          "current_price": rng.uniform(100, 200, n)})
    ev = EvalSet(frame, n_boot=200, seed=7)
    full, arm = frame.y_true + rng.normal(0, 5, n), frame.y_true + rng.normal(0, 9, n)
    mask = (np.arange(n) % 3) == 0
    out = paired_delta_mae(ev, arm.to_numpy(), full.to_numpy(), mask)
    assert out["n"] == int(mask.sum())
    assert out["delta_mae_vnd"] == pytest.approx(np.abs(arm - frame.y_true)[mask].mean() - np.abs(full - frame.y_true)[mask].mean(), rel=1e-12)
    assert out["ci95_hotel"][0] <= out["delta_mae_vnd"] <= out["ci95_hotel"][1]
    same = paired_delta_mae(ev, full.to_numpy(), full.to_numpy())
    assert same["delta_mae_vnd"] == 0 and same["ci95_hotel"] == [0.0, 0.0]
    assert paired_delta_mae(ev, arm.to_numpy(), full.to_numpy(), np.zeros(n, bool)) == {"n": 0}


def test_shap_sample_is_deterministic_and_without_replacement():
    ix = sample_rows(50_000, 20_000, pins.SHAP_SEED)
    assert len(ix) == 20_000 == len(set(ix.tolist())) and (np.diff(ix) > 0).all()
    assert np.array_equal(ix, sample_rows(50_000, 20_000, pins.SHAP_SEED))
    assert np.array_equal(sample_rows(10, 20_000), np.arange(10))


def _core(env, path=None):
    return Upstream(path or env["upstream_dir"], expected=env["expected"], config_sha256=env["cfg"]["config_sha256"], samples_file_sha256=None)


def _research(env, path=None):
    return Upstream(path or env["research_dir"], expected=env["research_expected"], config_sha256=env["cfg"]["config_sha256"], samples_file_sha256=None,
                    mode=pins.RESEARCH_MODE)


@pytest.fixture(scope="module")
def campaign(tmp_path_factory):
    root = tmp_path_factory.mktemp("phase_d")
    env = build_upstream(root)
    out = root / "phased_run_1"
    log: list[str] = []
    manifest = run_phase_d(samples_path=env["samples"], upstream=_core(env), cfg=env["cfg"], features=FEATURES, out_dir=out, research_upstream=_research(env),
                           delivery={"delivery_id": "test", "lineage_aggregate_sha256": "b" * 64}, log=log.append)
    return {**env, "root": root, "out": out, "manifest": manifest, "log": log, "upstream": _core(env)}


def _verify(campaign, run, **kwargs):
    kwargs.setdefault("samples_path", campaign["samples"])
    kwargs.setdefault("research_upstream", _research(campaign))
    kwargs.setdefault("with_labels", True)
    kwargs.setdefault("reload_bundles", True)
    return verify_phase_d(run, upstream=_core(campaign), cfg=campaign["cfg"], **kwargs)


def _copy_run(campaign, tmp_path, name="copy"):
    target = tmp_path / name
    shutil.copytree(campaign["out"], target)
    return target


def _redeclare(run, *paths):
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    for path in paths:
        manifest["outputs"][path.relative_to(run).as_posix()] = sha(path)
    (run / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


GRANTED = {"predictions": True, "bundle": True}


def test_end_to_end_replays_the_run_and_builds_every_artifact(campaign):
    manifest = campaign["manifest"]
    assert manifest["state"] == "pass" and sorted(manifest["horizons"]) == ["1", "3"]
    for h, item in manifest["horizons"].items():
        assert all(gate["pass"] for gate in item["replay"].values()), item["replay"]
        assert {k: v["status"] for k, v in item["steps"].items()} == {"shap": "ok", "ablation": "ok", "allrows": "ok", "bundle": "ok"}
        parity = item["steps"]["ablation"]["parity"]
        assert parity["folds_match_d4"] is True and max(parity["full_oof_mae_rel_diff_vs_d4_cv"]) < 1e-9
        summary = json.loads((campaign["out"] / f"h{h}" / "shap" / "summary.json").read_text(encoding="utf-8"))
        assert summary["additivity_pass"] and summary["margin_vs_predict_max_abs"] < 1e-5
        assert "price_vs_own_mean_30" in [t["feature"] for t in summary["top"][:5]] or "price_rolling_mean_14" in [t["feature"] for t in summary["top"][:5]]
        assert sum(v for v in summary["group_share"].values()) == pytest.approx(1.0)
        ablation = json.loads((campaign["out"] / f"h{h}" / "ablation" / "ablation.json").read_text(encoding="utf-8"))
        assert ablation["n_columns"]["full_peer"] == 38 and ablation["validation"]["full"]["overall"]["delta_mae_vnd"] == 0
        assert ablation["validation"]["no_history"]["overall"]["delta_mae_vnd"] > 0           # tin hieu tong hop nam o lich su gia
        assert set(ablation["validation"]["full"]) == {"overall", "by_inference_mode", "by_city"}
        assert ablation["peer_coverage"]["validation"]["median_peer_count"] > 0
    assert not any("test" in r["splits"] for r in manifest["reads"])
    assert {r["purpose"] for r in manifest["reads"]} == {"train", "validation", "validation_all_rows", "peer_pool"}
    assert not list(campaign["root"].glob(".phased_run_1.tmp-*"))
    assert all(item["grants"] == {"champion_A": GRANTED, "hgb_pure": GRANTED} for item in manifest["horizons"].values())
    research = manifest["research"]["7"]
    assert research["status"] == "completed" and research["grants"] == {"champion_A": GRANTED, "hgb_pure": GRANTED}
    assert {k: v["status"] for k, v in research["steps"].items()} == {"shap": "not_planned", "ablation": "not_planned", "allrows": "ok", "bundle": "ok"}
    assert not (campaign["out"] / "h7" / "shap").exists() and (campaign["out"] / "h7" / "allrows_val_pred.parquet").is_file()
    assert manifest["exposure"]["horizons_read"] == [1, 3, 7]
    result = _verify(campaign, campaign["out"], expected_aggregate="b" * 64)
    assert result["ok"], result["problems"]
    assert result["research"] == {"7": "completed"} and result["grants"]["7"]["hgb_pure"] == GRANTED
    granted = consume.predictions(campaign["out"], 7, "hgb_pure")
    assert "pred_price" in granted.columns and not any(c.startswith("pred_") and c != "pred_price" for c in granted.columns)
    assert consume.bundle(campaign["out"], 1, "champion_A")[1]["role"] == "champion_A"
    with pytest.raises(consume.NotGranted):
        consume.predictions(campaign["out"], 14, "champion_A")


def test_all_rows_cover_unlabelled_validation_rows(campaign):
    samples = pd.read_parquet(campaign["samples"])
    validation = samples[samples.split == "validation"]
    allrows = pd.read_parquet(campaign["out"] / "h1" / "allrows_val_pred.parquet")
    replay = pd.read_parquet(campaign["out"] / "h1" / "replay_val_pred.parquet")
    assert len(allrows) == len(validation) > len(replay)
    assert not any(c.startswith(("y_", "label_")) for c in allrows.columns)


def test_run_refuses_an_existing_output_directory(campaign):
    with pytest.raises(FileExistsError):
        run_phase_d(samples_path=campaign["samples"], upstream=campaign["upstream"], cfg=campaign["cfg"], features=FEATURES, out_dir=campaign["out"])


def test_verifier_detects_tampering(campaign, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(campaign["out"], copy)
    path = copy / "h1" / "allrows_val_pred.parquet"
    frame = pd.read_parquet(path)
    frame["pred_champion_A"] *= 1.01
    frame.to_parquet(path, index=False)
    assert not _verify(campaign, copy)["ok"]
    manifest = json.loads((copy / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["outputs"]["h1/allrows_val_pred.parquet"] = sha(path)                      # sua ca SHA: kiem noi dung van phai bat duoc
    (copy / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = _verify(campaign, copy)
    assert not result["ok"] and any("tap con primary" in p for p in result["problems"])


def _spy_loader(monkeypatch):
    calls: list = []
    real = verify_run.load_predict

    def spy(out_dir, role, X):
        calls.append((out_dir.parent.name, role))
        return real(out_dir, role, X)

    monkeypatch.setattr(verify_run, "load_predict", spy)
    return calls


def test_clean_run_reloads_every_granted_bundle(campaign, monkeypatch):
    calls = _spy_loader(monkeypatch)
    result = _verify(campaign, campaign["out"], with_labels=False)
    assert result["ok"] and result["bundles_reloaded"] and sorted(calls) == [(h, r) for h in ("h1", "h3", "h7") for r in ("champion_A", "hgb_pure")]
    calls.clear()
    result = _verify(campaign, campaign["out"], with_labels=False, reload_bundles=False)
    assert result["ok"] and not result["bundles_reloaded"] and calls == []


@pytest.mark.parametrize("case", ["declared_sha", "model_bytes", "extra_file", "lineage"])
def test_integrity_failure_never_reads_data_or_loads_a_bundle(campaign, tmp_path, monkeypatch, case):
    run = _copy_run(campaign, tmp_path)
    model = run / "h1" / "bundle" / "hgb_pure.joblib"
    kwargs = {}
    if case == "declared_sha":
        manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
        manifest["outputs"]["h1/bundle/hgb_pure.joblib"] = "0" * 64
        (run / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    elif case == "model_bytes":
        model.write_bytes(model.read_bytes() + b"x")
    elif case == "extra_file":
        (run / "h1" / "bundle" / "other.joblib").write_bytes(b"x")
    else:
        kwargs["expected_aggregate"] = "f" * 64
    calls = _spy_loader(monkeypatch)
    monkeypatch.setattr(verify_run, "_validation_population", lambda path: pytest.fail("doc dataset sau khi da sai toan ven"))
    result = _verify(campaign, run, **kwargs)
    assert not result["ok"] and calls == [] and result["grants"] == {} and not result["bundles_reloaded"]


@pytest.mark.parametrize("field, value", [("model_file", "champion_A.booster.json"), ("model_file", "../bundle/hgb_pure.joblib"), ("kind", "xgb"),
                                          ("role", "champion_A"), ("model_sha256", "0" * 64)])
def test_a_spec_that_does_not_name_its_own_unit_blocks_every_load(campaign, tmp_path, monkeypatch, field, value):
    run = _copy_run(campaign, tmp_path)
    path = run / "h1" / "bundle" / "hgb_pure.spec.json"
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec[field] = value
    path.write_text(json.dumps(spec), encoding="utf-8")
    _redeclare(run, path)                                                                    # manifest khop SHA: chi phep kiem don vi bundle bat duoc
    calls = _spy_loader(monkeypatch)
    result = _verify(campaign, run, with_labels=False)
    assert not result["ok"] and any("bundle" in p and "hgb_pure" in p for p in result["problems"]) and calls == []


def test_a_content_problem_blocks_every_load(campaign, tmp_path, monkeypatch):
    run = _copy_run(campaign, tmp_path)
    path = run / "h3" / "allrows_val_pred.parquet"
    frame = pd.read_parquet(path)
    frame["pred_champion_A"] *= 1.01
    frame.to_parquet(path, index=False)
    _redeclare(run, path)
    calls = _spy_loader(monkeypatch)
    result = _verify(campaign, run, with_labels=False)
    assert not result["ok"] and calls == []


def test_full_arm_is_compared_with_the_refit_not_the_sealed_file(campaign, tmp_path):
    assert campaign["upstream"].horizon(1, campaign["cfg"])["models"]["champion_A"]["kind"] == "xgb"          # dung sai 1e-6
    run = _copy_run(campaign, tmp_path)
    replay_path, val_path = run / "h1" / "replay_val_pred.parquet", run / "h1" / "ablation" / "val_pred.parquet"
    replay, val = pd.read_parquet(replay_path), pd.read_parquet(val_path)
    sealed = float(replay.loc[0, "sealed_champion_A"])
    row = val.index[val["warehouse_record_id"] == replay.loc[0, "warehouse_record_id"]]
    assert len(row) == 1
    replay.loc[0, "refit_champion_A"] = sealed * (1 + 0.9e-6)                     # replay dat so voi niem phong
    val.loc[row, "pred_full"] = sealed * (1 + 1.5e-6)                             # nhanh full: dat so voi refit (0,6e-6), truot neu so voi niem phong
    replay.to_parquet(replay_path, index=False)
    val.to_parquet(val_path, index=False)
    _redeclare(run, replay_path, val_path)
    result = _verify(campaign, run, with_labels=False, reload_bundles=False)
    assert result["ok"], result["problems"]
    val.loc[row, "pred_full"] = sealed * (1 + 3e-6)                               # nay truot ca so voi refit trong khi runner da ghi dat
    val.to_parquet(val_path, index=False)
    _redeclare(run, val_path)
    result = _verify(campaign, run, with_labels=False, reload_bundles=False)
    assert not result["ok"] and any("nhanh full" in p for p in result["problems"])


def test_coverage_requires_every_validation_row_not_only_the_primary_ones(campaign, tmp_path):
    run = _copy_run(campaign, tmp_path)
    path = run / "h1" / "allrows_val_pred.parquet"
    frame = pd.read_parquet(path)
    primary = set(pd.read_parquet(run / "h1" / "replay_val_pred.parquet")["warehouse_record_id"])
    outside = frame.index[~frame["warehouse_record_id"].isin(primary)]
    assert len(outside) > 0
    frame.drop(index=outside[0]).to_parquet(path, index=False)
    _redeclare(run, path)
    result = _verify(campaign, run)
    assert not result["ok"] and any("khong phu dung quan the validation" in p for p in result["problems"])
    assert result["grants"]["1"]["champion_A"] == {"predictions": False, "bundle": False}


def test_reload_failure_grants_no_bundle(campaign, tmp_path, monkeypatch):
    from diag_d1 import runner

    real = runner.verify_reload

    def failing(out_dir, role, X, current, reference):
        gate = real(out_dir, role, X, current, reference)
        return {**gate, "pass": False, "n_over": 1} if role == "champion_A" else gate

    monkeypatch.setattr(runner, "verify_reload", failing)
    out = tmp_path / "reload_fail"
    manifest = run_phase_d(samples_path=campaign["samples"], upstream=_core(campaign), cfg=campaign["cfg"], features=FEATURES, out_dir=out, horizons=(1,),
                           research_horizons=(), log=lambda s: None)
    item = manifest["horizons"]["1"]
    assert item["steps"]["bundle"]["status"] == "reload_differs"
    assert item["grants"] == {"champion_A": {"predictions": True, "bundle": False}, "hgb_pure": GRANTED}
    assert not (out / "h1" / "bundle" / "champion_A.spec.json").exists() and (out / "h1" / "bundle_rejected" / "champion_A.spec.json").is_file()
    assert len(consume.predictions(out, 1, "champion_A")) > 0
    with pytest.raises(consume.NotGranted):
        consume.bundle(out, 1, "champion_A")
    assert consume.bundle(out, 1, "hgb_pure")[1]["role"] == "hgb_pure"
    monkeypatch.setattr(runner, "verify_reload", real)
    result = _verify(campaign, out, research_upstream=None)
    assert result["ok"], result["problems"]
    edited = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))
    edited["horizons"]["1"]["grants"]["champion_A"]["bundle"] = True                       # sua tay bang cap: verifier va duong doc deu tu choi
    (out / "run_manifest.json").write_text(json.dumps(edited), encoding="utf-8")
    assert not _verify(campaign, out, research_upstream=None)["ok"]
    with pytest.raises(consume.NotGranted):
        consume.bundle(out, 1, "champion_A")


def test_primary_subset_failure_drops_the_role_column(campaign, tmp_path, monkeypatch):
    from diag_d1 import runner

    real = runner.predict_price

    def shifted(est, X, current, label):
        price = real(est, X, current, label)
        return price * 1.01 if label.endswith("allrows champion_A") else price

    monkeypatch.setattr(runner, "predict_price", shifted)
    out = tmp_path / "subset_fail"
    manifest = run_phase_d(samples_path=campaign["samples"], upstream=_core(campaign), cfg=campaign["cfg"], features=FEATURES, out_dir=out, horizons=(1,),
                           research_horizons=(), log=lambda s: None)
    item = manifest["horizons"]["1"]
    assert item["steps"]["allrows"]["status"] == "primary_subset_differs" and item["steps"]["allrows"]["rejected"] == ["champion_A"]
    assert item["grants"] == {"champion_A": {"predictions": False, "bundle": False}, "hgb_pure": GRANTED}
    assert "pred_champion_A" not in pd.read_parquet(out / "h1" / "allrows_val_pred.parquet").columns
    for reader in (consume.predictions, consume.bundle):
        with pytest.raises(consume.NotGranted):
            reader(out, 1, "champion_A")
    monkeypatch.setattr(runner, "predict_price", real)
    result = _verify(campaign, out, research_upstream=None)
    assert result["ok"], result["problems"]


def test_research_branch_problems_never_fail_the_core(campaign, tmp_path, monkeypatch):
    broken = tmp_path / "run_1_h7"
    shutil.copytree(campaign["research_dir"], broken)
    sealed = broken / "val_pred" / "h7" / "hgb_pure.parquet"
    sealed.write_bytes(sealed.read_bytes() + b"x")                                          # tep niem phong bi doi: khong khop run_manifest
    out = tmp_path / "research_bad_input"
    manifest = run_phase_d(samples_path=campaign["samples"], upstream=_core(campaign), cfg=campaign["cfg"], features=FEATURES, out_dir=out, horizons=(1,),
                           research_upstream=_research(campaign, broken), log=lambda s: None)
    assert manifest["state"] == "pass" and manifest["research"]["7"]["status"] == "not_evaluated" and "sai SHA" in manifest["research"]["7"]["reason"]
    assert manifest["horizons"]["1"]["grants"]["champion_A"] == GRANTED and not (out / "h7").exists()
    with pytest.raises(consume.NotGranted):
        consume.predictions(out, 7, "hgb_pure")
    result = _verify(campaign, out, research_upstream=None)
    assert result["ok"], result["problems"]

    from diag_d1 import runner

    real = runner.export_bundle

    def boom(est, role, info, features, seed, out_dir):
        if "h7" in Path(out_dir).parts:
            raise RuntimeError("hong o nhanh nghien cuu")
        return real(est, role, info, features, seed, out_dir)

    monkeypatch.setattr(runner, "export_bundle", boom)
    out = tmp_path / "research_mid_error"
    manifest = run_phase_d(samples_path=campaign["samples"], upstream=_core(campaign), cfg=campaign["cfg"], features=FEATURES, out_dir=out, horizons=(1,),
                           research_upstream=_research(campaign), log=lambda s: None)
    assert manifest["state"] == "pass" and manifest["research"]["7"]["status"] == "not_evaluated"
    assert (out / "h7_partial" / "replay.json").is_file() and not (out / "h7").exists()
    assert any(r["horizon"] == 7 for r in manifest["reads"])                               # lan doc nhan h7 van duoc ghi
    with pytest.raises(consume.NotGranted):
        consume.predictions(out, 7, "hgb_pure")
    result = _verify(campaign, out, research_upstream=None)
    assert result["ok"], result["problems"]


def test_completed_research_branch_cannot_be_verified_without_its_run(campaign):
    result = _verify(campaign, campaign["out"], research_upstream=None, with_labels=False)
    assert not result["ok"] and any("khong co luot nghien cuu de kiem" in p for p in result["problems"])


def test_replay_failure_blocks_dependent_steps(campaign, tmp_path):
    other = tmp_path / "run_1"
    shutil.copytree(campaign["upstream_dir"], other)
    sealed = other / "val_pred" / "h1" / "champion_A.parquet"
    frame = pd.read_parquet(sealed)
    frame["pred_price"] *= 1.001
    frame.to_parquet(sealed, index=False)
    receipt_path, lock_path = other / "h1_val_pred_receipt.json", other / "h1_eval_lock.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    for entry in receipt["roles"]:
        if entry["role"] == "champion_A":
            entry["sha256"] = sha(sealed)
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["val_pred_receipt_sha256"] = sha(receipt_path)
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    expected = write_manifest(other, campaign["cfg"])
    upstream = Upstream(other, expected=expected, config_sha256=campaign["cfg"]["config_sha256"], samples_file_sha256=None)
    out = tmp_path / "phased_fail"
    manifest = run_phase_d(samples_path=campaign["samples"], upstream=upstream, cfg=campaign["cfg"], features=FEATURES, out_dir=out, horizons=(1,), log=lambda s: None)
    item = manifest["horizons"]["1"]
    assert manifest["research"]["7"] == {"status": "not_evaluated", "reason": "khong cap luot nghien cuu"}
    assert item["grants"] == {"champion_A": {"predictions": False, "bundle": False}, "hgb_pure": GRANTED}
    assert manifest["state"] == "pass" and not item["replay"]["champion_A"]["pass"] and item["replay"]["hgb_pure"]["pass"]
    assert item["steps"]["shap"]["status"] == item["steps"]["ablation"]["status"] == "skipped"
    assert not (out / "h1" / "shap").exists() and not (out / "h1" / "ablation").exists()
    assert [c for c in pd.read_parquet(out / "h1" / "allrows_val_pred.parquet").columns if c.startswith("pred_")] == ["pred_hgb_pure"]
    assert sorted(p.name for p in (out / "h1" / "bundle").glob("*.spec.json")) == ["hgb_pure.spec.json"]
    result = verify_phase_d(out, upstream=Upstream(other, expected=expected, config_sha256=campaign["cfg"]["config_sha256"], samples_file_sha256=None),
                            cfg=campaign["cfg"], samples_path=campaign["samples"])
    assert result["ok"], result["problems"]


def test_failed_run_is_kept_aside_and_not_published(campaign, tmp_path):
    cfg = dict(campaign["cfg"])
    out = tmp_path / "phased_bad"
    with pytest.raises(ReplayDataError):
        run_phase_d(samples_path=campaign["samples"], upstream=campaign["upstream"], cfg=cfg, features=FEATURES[::-1], out_dir=out, log=lambda s: None)
    assert not out.exists()
    failed = list(tmp_path.glob("phased_bad.failed-*"))
    assert len(failed) == 1 and json.loads((failed[0] / "run_manifest.json").read_text(encoding="utf-8"))["state"] == "fail"


def test_upstream_pins_are_enforced(campaign, tmp_path):
    with pytest.raises(UpstreamError):
        Upstream(campaign["upstream_dir"], expected={**campaign["expected"], "run_manifest_sha256": "0" * 64}, config_sha256=None, samples_file_sha256=None)
    upstream = Upstream(campaign["upstream_dir"], expected=campaign["expected"], config_sha256=None, samples_file_sha256=None)
    with pytest.raises(UpstreamError):
        upstream.path("h1_test_pred_receipt.json")
    with pytest.raises(UpstreamError):
        upstream.path("val_pred/h1/not_declared.parquet")
    with pytest.raises(UpstreamError):                      # luot research_h7 khong duoc nhan nhu luot official va nguoc lai
        Upstream(campaign["research_dir"], expected=campaign["research_expected"], config_sha256=None, samples_file_sha256=None)
    with pytest.raises(UpstreamError):
        Upstream(campaign["upstream_dir"], expected=campaign["expected"], config_sha256=None, samples_file_sha256=None, mode=pins.RESEARCH_MODE)


def test_extra_reads_refuse_labels_and_test(campaign):
    data = DiagData(campaign["samples"], 1, campaign["cfg"])
    with pytest.raises(RuntimeError):
        data._read("x", ["split", "y_price_h1"], ["validation"])
    with pytest.raises(RuntimeError):
        data._read("x", ["split", "current_price"], ["test"])
    pool = data.peer_pool()
    assert set(pool["split"]) == {"train", "validation"} and not any(c.startswith("y_") for c in pool.columns)
