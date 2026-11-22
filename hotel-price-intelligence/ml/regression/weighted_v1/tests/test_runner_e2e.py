"""E2E tren workspace tong hop: run_experiment (doc parquet co hang test mang nhan doc hai, snapshot, giao dich, ket qua), CLI, T28/T29 o muc run, ghim (R1/R2 cua GPT file 08),
nhan pham vi (test_harness_not_results vs real_run), hai horizon (T33 trang thai 32)."""
import importlib.util
import json
import shutil
from pathlib import Path

import pandas as pd
import pytest

import wl_training.reader as rd
from synth import SENTINEL, FakeEstimator, spy_factory, write_pinned_workspace, write_workspace
from wl_training import provenance as prov
from wl_training.common import WLFailed, WLInvalidInput, WLReproducibilityFailed, file_sha256
import wl_training.runner as runner_mod
from wl_training.runner import LOADER_METADATA_KEYS, effective_config_fingerprint, expected_fit_total, load_config, run_experiment, verify_config_binding


def _go(tmp_path, run_id="r1", factory=None, **kw):
    ws, cfg = write_workspace(tmp_path / "ws", **kw.pop("ws_kw", {}))
    out_root = tmp_path / "out"
    return ws, cfg, out_root, lambda rid=run_id, f=factory: run_experiment(cfg, run_id=rid, output_root=out_root, workspace=ws, horizons=["1"], enforce_expected=False,
                                                                           verify_inputs=False, estimator_factory_override=f, **kw)


def test_e2e_ok_outputs_snapshot_no_sentinel_and_hashes(tmp_path):
    ws, cfg, out_root, go = _go(tmp_path, factory=spy_factory("weight_aware")[0])
    res = go()
    out = Path(res["out_dir"])
    assert res["status"] == "ok" and res["class_by_horizon"] == {"1": "C2"}
    names = {p.name for p in out.iterdir()}
    assert {"results.json", "SUMMARY.md", "fit_ledger.json", "exposure_snapshot.json", "environment.json", "run_manifest.json", "h1_oof_predictions.parquet",
            "h1_validation_predictions.parquet"} <= names
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    # chay bang harness (verify_inputs=False, estimator gia) KHONG duoc mang danh ket qua that
    assert results["claim_level"] == "test_harness_not_results" and results["scope"] == "test_harness_not_results" and results["code_manifest_verified"] is False
    assert results["environment_label"]["status"] == "exploratory_env_drift"
    assert results["horizons"]["1"]["fits_used"] == 19 and results["horizons"]["1"]["verdict"]["ceiling"] == "C2"
    snap = json.loads((out / "exposure_snapshot.json").read_text(encoding="utf-8"))
    assert snap["test_label_rows_materialized"] == 0 and {a["label"] for a in snap["reader_audit"]} == {"samples", "frozen_predictions"} and snap["scope"] == "test_harness_not_results"
    hi = snap["horizon_inputs"]["1"]                                                                                      # feature list + hash + cot ma tran nam trong snapshot TRUOC fit
    assert len(hi["features_sha256"]) == 64 and hi["features_list"][0] == "x0" and hi["matrix_columns_sha256"] == hi["features_sha256"] and hi["matrix_columns"] == len(hi["features_list"])
    assert all(a["test_rows_materialized"] == 0 for a in snap["reader_audit"])
    blob = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.iterdir() if p.suffix in {".json", ".md"})
    assert str(int(SENTINEL)) not in blob and "NaN" not in blob and "Infinity" not in blob
    for p in out.glob("*.parquet"):
        frame = pd.read_parquet(p)
        assert not frame.select_dtypes("number").isin([SENTINEL]).any().any()
    man = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))["files"]
    assert all(file_sha256(out / name) == sha for name, sha in man.items())
    assert not (out_root / "r1.tmp").exists()


def test_08b_snapshot_is_written_before_first_fit_and_carries_role_and_prior_exposure(tmp_path):
    order = {}
    log, counter = [], [0]
    out_root = tmp_path / "out"

    def factory():
        est = FakeEstimator("ignore", log, counter)
        real_fit = est.fit

        def fit(X, z, sample_weight=None):
            if "snapshot_existed_at_first_fit" not in order:
                snap_path = out_root / "r1.tmp" / "exposure_snapshot.json"
                order["snapshot_existed_at_first_fit"] = snap_path.is_file()
                order["snapshot"] = json.loads(snap_path.read_text(encoding="utf-8")) if snap_path.is_file() else None
            return real_fit(X, z, sample_weight)

        est.fit = fit
        return est

    ws, cfg = write_workspace(tmp_path / "ws")
    prior = [{"note": "read earlier results"}]
    res = run_experiment(cfg, run_id="r1", output_root=out_root, workspace=ws, horizons=["1"], enforce_expected=False, verify_inputs=False, estimator_factory_override=factory,
                         run_role="independent_replication", prior_exposure=prior)
    assert order["snapshot_existed_at_first_fit"] is True                                  # snapshot (kem vai tro + khai bao) da ghi TRUOC fit dau tien
    assert order["snapshot"]["run_role"] == "independent_replication" and order["snapshot"]["prior_exposure"] == prior
    assert not any("no weighted-loss result" in s for s in order["snapshot"]["statements"])
    r = res["results"]
    assert r["run_role"] == "independent_replication" and r["prior_exposure_declared"] is True
    with pytest.raises(WLFailed):                                                          # replication ma khong khai bao tiep xuc: tu choi truoc khi lam gi
        run_experiment(cfg, run_id="r2", output_root=out_root, workspace=ws, horizons=["1"], enforce_expected=False, verify_inputs=False,
                       estimator_factory_override=factory, run_role="independent_replication")
    assert not (out_root / "r2").exists()


def test_08b_real_run_requires_explicit_role(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = write_pinned_workspace(tmp_path / "ws")
    cfg = load_config(config_path)
    with pytest.raises(WLInvalidInput):
        run_experiment(cfg, run_id="x", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=True, verify_inputs=True)
    assert not (tmp_path / "out" / "x").exists() and not (tmp_path / "out" / "x.tmp").exists()


def test_08b_cli_role_rules(tmp_path):
    cli = _load_cli()
    manifest = tmp_path / "CODE_MANIFEST.json"
    manifest.write_text("{}", encoding="utf-8")
    base = ["--run-id", "ok", "--output-root", str(tmp_path / "root"), "--code-manifest", str(manifest)]
    assert cli.main(base) == 2                                                             # chay that thieu --run-role
    assert cli.main([*base, "--run-role", "independent_replication"]) == 2                 # replication thieu khai bao tiep xuc
    assert not (tmp_path / "root").exists()


def test_R3_results_contain_registered_outputs_even_when_winner_is_one(tmp_path):
    ws, cfg, out_root, go = _go(tmp_path, factory=spy_factory("ignore")[0])
    res = go()
    r = json.loads((Path(res["out_dir"]) / "results.json").read_text(encoding="utf-8"))["horizons"]["1"]
    assert r["verdict"]["class"] == "C0-OOF"
    s1 = r["stage1"]
    assert set(s1["alpha_vs_ones"]) == {"2", "4", "8"} and set(s1["ones_vs_alpha1"]) == {"policy", "pure"}                   # tuong phan phu da dang ky
    assert set(s1["diagnostics"]) == {"alpha2_vs_alpha1", "alpha4_vs_alpha1", "alpha8_vs_alpha1", "ones_vs_alpha1", "alpha2_vs_ones", "alpha4_vs_ones", "alpha8_vs_ones"}
    d = s1["diagnostics"]["alpha2_vs_alpha1"]                                                                                # co chan doan weighted du C0-OOF (khong chi khi winner > 1)
    assert {"price_change_kind", "extreme", "inference_mode", "lead_time_bucket", "city", "observation_day"} <= set(d["strata"]) and "top1_share" in d["concentration"] and d["per_day"]
    summ = s1["summary_by_arm"]["2"]["policy"]
    assert "mae_log_ratio" in summ and summ["direction_macro_f1"]["labels"] == ["down", "stable", "up"] and 0.0 <= summ["direction_macro_f1"]["macro_f1"] <= 1.0
    assert "strata" in r["validation"]["ones_vs_alpha1"] and "concentration" in r["validation"]["ones_vs_alpha1"]
    info = r["sample_info"]
    assert len(info["features_sha256"]) == 64 and info["features_list"][:1] == ["x0"] and info["matrix_columns"] == len(info["matrix_columns_list"]) and info["features_check"] == "frozen_report_unavailable"


def test_e2e_primary_population_excludes_unseen_validation_hotel(tmp_path):
    ws, cfg, out_root, go = _go(tmp_path, factory=spy_factory("ignore")[0], ws_kw={"with_unseen_val_hotel": True})
    res = go()
    info = res["results"]["horizons"]["1"]["sample_info"]
    assert info["validation_all_rows"] - info["validation_primary_rows"] == 4 and res["class_by_horizon"] == {"1": "C0-OOF"}


def test_e2e_failed_arm_is_atomic_no_result_dir_only_failed_dir(tmp_path):
    state = {"n": 0}
    log, counter = [], [0]

    def factory():
        est = FakeEstimator("weight_aware", log, counter)
        real_fit = est.fit

        def fit(X, z, sample_weight=None):
            state["n"] += 1
            if state["n"] == 6:
                raise RuntimeError("boom")
            return real_fit(X, z, sample_weight)

        est.fit = fit
        return est

    ws, cfg, out_root, go = _go(tmp_path, factory=factory)
    with pytest.raises(WLFailed):
        go()
    assert not (out_root / "r1").exists() and not (out_root / "r1.tmp").exists()
    failed = list(out_root.glob("r1.failed-*"))
    assert len(failed) == 1
    payload = json.loads((failed[0] / "FAILED.json").read_text(encoding="utf-8"))
    assert payload["class"] == "FAILED" and "boom" in payload["reason"] and payload["ledger"]["n_failed"] == 1
    assert not (failed[0] / "results.json").exists()                                   # loi ky thuat: khong lop C, khong ket qua
    with pytest.raises(WLFailed):
        go()                                                                            # cung run-id: tu choi ghi de


def test_e2e_probe_not_bitwise_equal_is_failed_reproducibility_not_c0(tmp_path):
    ws, cfg, out_root, go = _go(tmp_path, factory=spy_factory("noisy")[0])
    with pytest.raises(WLReproducibilityFailed):
        go()
    failed = list(out_root.glob("r1.failed-*"))
    assert len(failed) == 1 and json.loads((failed[0] / "FAILED.json").read_text(encoding="utf-8"))["class"] == "FAILED_REPRODUCIBILITY"
    assert not (out_root / "r1").exists()


def test_e2e_real_hgb_default_factory(tmp_path):
    ws, cfg, out_root, go = _go(tmp_path, factory=None)
    res = go()
    out = Path(res["out_dir"])
    assert res["status"] == "ok" and res["class_by_horizon"]["1"] in {"C0-OOF", "C0-VAL", "C1", "C2"}
    r = json.loads((out / "results.json").read_text(encoding="utf-8"))["horizons"]["1"]
    assert r["reproducibility_probe"] == {"val_bitwise_equal": True, "train_bitwise_equal": True} and r["validation"]["replay"]["n"] == r["sample_info"]["validation_primary_rows"]


def test_T33_two_horizons_one_winner_is_32_fits_end_to_end(tmp_path):
    ws, cfg = write_workspace(tmp_path / "ws", with_h3=True)
    res = run_experiment(cfg, run_id="two", output_root=tmp_path / "out", workspace=ws, enforce_expected=False, verify_inputs=False,
                         estimator_factory_override={"1": spy_factory("weight_aware")[0], "3": spy_factory("ignore")[0]})
    r = res["results"]
    assert (r["horizons"]["1"]["winner_alpha"], r["horizons"]["3"]["winner_alpha"]) == (2.0, 1.0)
    assert r["fit_total_expected"] == 32 and r["fit_ledger_summary"]["n_records"] == 32 and r["fit_ledger_summary"]["by_horizon"] == {"1": 19, "3": 13}
    assert r["horizons"]["1"]["sample_info"]["train_rows"] > 0 and res["class_by_horizon"] == {"1": "C2", "3": "C0-OOF"}


@pytest.mark.parametrize("winners,total", [({"1": 1.0, "3": 1.0}, 31), ({"1": 2.0, "3": 1.0}, 32), ({"1": 1.0, "3": 4.0}, 32), ({"1": 8.0, "3": 2.0}, 33)])
def test_T33_expected_fit_total_formula(winners, total):
    assert expected_fit_total(winners) == total
    with pytest.raises(WLInvalidInput):
        expected_fit_total({"1": 1.0})


# ----------------------------------------------------------------------------------------------- R1/R2: ghim config/ma/input

def _pinned(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = write_pinned_workspace(tmp_path / "ws")
    return ws, config_path, code_root, code_manifest, pinned


def _run_pinned(tmp_path, factory, rid="r1", **kw):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    out_root = tmp_path / "out"
    cfg = load_config(config_path)
    call = lambda f=factory, r=rid: run_experiment(cfg, run_id=r, output_root=out_root, workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"],  # noqa: E731
                                                  enforce_expected=False, verify_inputs=True, estimator_factory_override=f, **kw)
    return ws, out_root, pinned, call


def test_R2_pinned_run_succeeds_and_records_pins_when_nothing_changes(tmp_path):
    ws, out_root, pinned, call = _run_pinned(tmp_path, spy_factory("ignore")[0])
    res = call()
    r = res["results"]
    assert res["status"] == "ok" and r["code_manifest_verified"] is True and r["scope"] == "test_harness_not_results"          # override estimator => van la harness
    snap = json.loads((Path(res["out_dir"]) / "exposure_snapshot.json").read_text(encoding="utf-8"))
    assert {"protocol_sha256", "input_manifest", "frozen_inputs", "code", "config_binding", "config_file_sha256"} <= set(snap["pins"]) and snap["pins"]["input_manifest"]["n_files_verified"] >= 6


def test_R2_real_run_label_requires_no_override_and_all_pins(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    res = run_experiment(cfg, run_id="real", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=True,
                         verify_inputs=True, run_role="primary_dev")
    r = res["results"]
    assert r["scope"] == "real_run" and r["claim_level"] == "dev_exploratory" and r["environment_label"]["status"] == "exploratory_env_drift"


@pytest.mark.parametrize("target", ["report1", "mod", "config", "protocol", "samples", "input_manifest", "train_v3"])
def test_R2_pin_changed_during_run_fails_no_success_dir(tmp_path, target):
    state = {"mutated": False, "pinned": None}
    log, counter = [], [0]

    def factory():
        est = FakeEstimator("weight_aware", log, counter)
        real_fit = est.fit

        def fit(X, z, sample_weight=None):
            if not state["mutated"]:                                              # doi mot ghim SAU fit dau tien (giua chung)
                state["mutated"] = True
                path = state["pinned"][target]
                if target == "samples":
                    path.write_bytes(path.read_bytes() + b"\0")
                else:
                    path.write_text(path.read_text(encoding="utf-8") + "\n# changed mid-run\n", encoding="utf-8")
            return real_fit(X, z, sample_weight)

        est.fit = fit
        return est

    ws, out_root, pinned, call = _run_pinned(tmp_path, factory)
    state["pinned"] = pinned
    with pytest.raises(WLFailed) as err:
        call()
    assert "ghim doi giua chung" in str(err.value) or "khac" in str(err.value) or "lech" in str(err.value)
    assert not (out_root / "r1").exists() and len(list(out_root.glob("r1.failed-*"))) == 1
    payload = json.loads(next(out_root.glob("r1.failed-*")).joinpath("FAILED.json").read_text(encoding="utf-8"))
    assert payload["class"] == "FAILED"


def test_R2_consistent_code_and_manifest_swap_mid_run_is_caught_by_pin_comparison(tmp_path):
    """Doi DONG THOI ma va CODE_MANIFEST cho khop nhau: tung phep verify van qua, chi phep SO SANH ghim truoc/sau moi bat duoc (chong dot bien 'so sanh bi bo')."""
    import json as _json

    state = {"done": False, "pinned": None, "manifest": None, "root": None}
    log, counter = [], [0]

    def factory():
        est = FakeEstimator("weight_aware", log, counter)
        real_fit = est.fit

        def fit(X, z, sample_weight=None):
            if not state["done"]:
                state["done"] = True
                state["pinned"]["mod"].write_text("X = 2\n", encoding="utf-8")
                state["manifest"].write_text(_json.dumps(prov.build_code_manifest(state["root"])), encoding="utf-8")
            return real_fit(X, z, sample_weight)

        est.fit = fit
        return est

    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    state.update(pinned=pinned, manifest=code_manifest, root=code_root)
    cfg = load_config(config_path)
    with pytest.raises(WLFailed) as err:
        run_experiment(cfg, run_id="r1", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=False,
                       verify_inputs=True, estimator_factory_override=factory)
    assert "ghim doi giua chung" in str(err.value) and "code" in str(err.value)
    assert not (tmp_path / "out" / "r1").exists()


def test_R1_config_binding_rejects_changed_config_and_accepts_byte_identical_copy(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    assert verify_config_binding(cfg, code_manifest, code_root)["bound_to_code_manifest"] is True
    copy = tmp_path / "copy.yaml"
    shutil.copyfile(config_path, copy)                                            # ban sao GIONG BYTE o duong dan khac: chap nhan
    assert verify_config_binding(load_config(copy), code_manifest, code_root)["config_sha256"] == cfg["config_sha256"]
    edited = tmp_path / "edited.yaml"
    edited.write_text(config_path.read_text(encoding="utf-8").replace("tolerance_rel: 1.0e-12", "tolerance_rel: 0.1"), encoding="utf-8")
    assert "tolerance_rel: 0.1" in edited.read_text(encoding="utf-8")
    with pytest.raises(WLFailed):
        verify_config_binding(load_config(edited), code_manifest, code_root)      # doi nguong guard => khong duoc mang danh ban da duyet


def test_R1_changed_config_rejected_before_any_data_read_or_fit(tmp_path, monkeypatch):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    edited = tmp_path / "edited.yaml"
    edited.write_text(config_path.read_text(encoding="utf-8").replace("n: 200", "n: 7"), encoding="utf-8")
    cfg = load_config(edited)
    reads = []
    monkeypatch.setattr(rd, "read_samples", lambda *a, **k: reads.append(a) or (_ for _ in ()).throw(AssertionError("khong duoc doc du lieu")))
    fits = []
    with pytest.raises(WLFailed):
        run_experiment(cfg, run_id="r1", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=False,
                       verify_inputs=True, estimator_factory_override=lambda: fits.append(1))
    assert reads == [] and fits == []                                              # 0 lan doc du lieu, 0 fit
    assert not (tmp_path / "out" / "r1").exists()



# ----------------------------------------------------------------------------------------------- R1b: noi dung config HIEU LUC (GPT file 10)

def _mut_scalar(c):
    c["tolerance_rel"] = 0.1


def _mut_nested_bootstrap(c):
    c["bootstrap"]["n"] = 7


def _mut_seed(c):
    c["seed"] = 1


def _mut_runtime(c):
    c["runtime"]["threads"] = 1


def _mut_horizon_params(c):
    c["horizons"]["1"]["params"]["max_iter"] = 999


def _mut_alphas(c):
    c["alphas"] = [1, 2, 4, 16]


def _mut_cv(c):
    c["cv"]["n_splits"]["1"] = 2


def _mut_budget(c):
    c["budget"]["max_fits"]["1"] = 99


def _mut_replay(c):
    c["replay"]["atol"] = 1.0


def _mut_event_threshold(c):
    c["event_threshold"] = 0.05


def _mut_routing(c):
    c["horizons"]["1"]["routing"]["cold_start"] = True


@pytest.mark.parametrize("mutate", [_mut_scalar, _mut_nested_bootstrap, _mut_seed, _mut_runtime, _mut_horizon_params, _mut_alphas, _mut_cv, _mut_budget, _mut_replay,
                                    _mut_event_threshold, _mut_routing])
def test_R1b_effective_mapping_change_rejected_before_any_read_or_fit_even_with_unchanged_declared_sha(tmp_path, monkeypatch, mutate):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    declared = cfg["config_sha256"]
    mutate(cfg)
    assert cfg["config_sha256"] == declared                                       # SHA tu khai KHONG doi (day la phan chung GPT)
    reads, fits = [], []
    monkeypatch.setattr(rd, "read_samples", lambda *a, **k: reads.append(1) or (_ for _ in ()).throw(AssertionError("khong duoc doc du lieu")))
    monkeypatch.setattr(runner_mod, "run_horizon", lambda *a, **k: fits.append(1) or (_ for _ in ()).throw(AssertionError("khong duoc fit")))
    with pytest.raises(WLFailed) as err:                                          # dieu kien real_run day du: verify_inputs + code manifest + oracle + runtime + KHONG override estimator
        run_experiment(cfg, run_id="r1", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=True,
                       verify_inputs=True, run_role="primary_dev")
    assert "config hieu luc khac ban da duoc duyet" in str(err.value) or "!= report dong bang" in str(err.value)       # params/routing con bi chan SOM HON boi doi chieu report dong bang
    with pytest.raises(WLFailed, match="config hieu luc khac ban da duoc duyet"):                                       # rieng phep binding noi dung hieu luc LUON tu choi moi ca
        verify_config_binding(cfg, code_manifest, code_root)
    assert reads == [] and fits == [] and not (tmp_path / "out" / "r1").exists()


def test_R1b_unchanged_mapping_and_equivalent_forms_are_accepted(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    assert verify_config_binding(cfg, code_manifest, code_root)["effective_config_sha256"] == effective_config_fingerprint(cfg)
    stripped = {k: v for k, v in cfg.items() if k not in LOADER_METADATA_KEYS}               # Mapping khong kem metadata loader
    assert verify_config_binding(stripped, code_manifest, code_root)["bound_to_code_manifest"] is True
    lied = {**cfg, "config_sha256": "0" * 64, "config_path": "/nonexistent.yaml"}              # metadata khai khac nhung NOI DUNG giong: chap nhan (noi dung moi la thu duoc kiem)
    assert verify_config_binding(lied, code_manifest, code_root)["bound_to_code_manifest"] is True
    copy = tmp_path / "copy.yaml"
    shutil.copyfile(config_path, copy)
    assert verify_config_binding(load_config(copy), code_manifest, code_root)["effective_config_sha256"] == effective_config_fingerprint(cfg)


def test_R1b_locked_yaml_in_code_root_must_match_manifest(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    config_path.write_text(config_path.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")        # tep ghim trong code_root bi doi sau khi sinh manifest
    with pytest.raises(WLFailed):
        verify_config_binding(cfg, code_manifest, code_root)


def test_R1b_caller_mutating_nested_mapping_mid_run_cannot_affect_execution(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    original = effective_config_fingerprint(cfg)
    n_orig = cfg["bootstrap"]["n"]
    state = {"done": False}
    log, counter = [], [0]

    def factory():
        est = FakeEstimator("weight_aware", log, counter)
        real_fit = est.fit

        def fit(X, z, sample_weight=None):
            if not state["done"]:                                             # caller sua dict long nhau SAU khi fit dau tien bat dau
                state["done"] = True
                cfg["bootstrap"]["n"] = 7
                cfg["alphas"].append(16)
                cfg["tolerance_rel"] = 0.5
                cfg["horizons"]["1"]["params"]["max_iter"] = 999
            return real_fit(X, z, sample_weight)

        est.fit = fit
        return est

    res = run_experiment(cfg, run_id="r1", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=False,
                         verify_inputs=True, estimator_factory_override=factory)
    assert state["done"] is True and cfg["bootstrap"]["n"] == 7                  # dict cua caller thuc su da bi sua
    r = res["results"]
    assert r["effective_config_sha256"] == original                              # nhung lan chay dung BAN SAO BAT BIEN: fingerprint hieu luc khong doi
    assert r["horizons"]["1"]["validation"]["stage2"]["ci_hotel"]["n_draws"] == n_orig and 16 not in {int(float(k)) for k in r["horizons"]["1"]["stage1"]["per_alpha"]}
    snap = json.loads((Path(res["out_dir"]) / "exposure_snapshot.json").read_text(encoding="utf-8"))
    assert snap["pins"]["config_effective_sha256"] == original and snap["pins"]["config_binding"]["effective_config_sha256"] == original


def test_R1b_effective_fingerprint_is_recorded_for_audit(tmp_path):
    ws, config_path, code_root, code_manifest, pinned = _pinned(tmp_path)
    cfg = load_config(config_path)
    res = run_experiment(cfg, run_id="r1", output_root=tmp_path / "out", workspace=ws, code_manifest=code_manifest, code_root=code_root, horizons=["1"], enforce_expected=True,
                         verify_inputs=True, run_role="primary_dev")
    assert res["results"]["effective_config_sha256"] == effective_config_fingerprint(cfg) and len(res["results"]["effective_config_sha256"]) == 64
    assert res["results"]["scope"] == "real_run"

# ----------------------------------------------------------------------------------------------- CLI

def _load_cli():
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_weighted_v1.py"
    spec = importlib.util.spec_from_file_location("run_weighted_v1", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_has_no_bypass_flag_and_requires_code_manifest(tmp_path, capsys):
    cli = _load_cli()
    with pytest.raises(SystemExit) as e:
        cli.main(["--run-id", "x", "--output-root", str(tmp_path)])                 # thieu --code-manifest => argparse thoat 2
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["--run-id", "x", "--output-root", str(tmp_path), "--code-manifest", str(tmp_path / "m.json"), "--allow-no-code-manifest"])       # co bypass da bi go
    assert "allow-no-code-manifest" not in Path(cli.__file__).read_text(encoding="utf-8").split('"""')[2]


@pytest.mark.parametrize("run_id", ["../escaped", "a/b", "a\\b", "c:x", "", ".", "..", "x.", "CON", "nul.txt", "COM1", "a b", "x" * 65, "-lead"])
def test_R4_cli_rejects_bad_run_ids_before_creating_anything(tmp_path, run_id):
    cli = _load_cli()
    manifest = tmp_path / "CODE_MANIFEST.json"
    manifest.write_text("{}", encoding="utf-8")
    root = tmp_path / "root"
    assert cli.main([f"--run-id={run_id}", "--output-root", str(root), "--code-manifest", str(manifest)]) == 2
    assert not root.exists() and not (tmp_path / "escaped.tmp").exists()


@pytest.mark.parametrize("horizons", ["", ",", "1,1", "7", "1,,3", "3,3"])
def test_R4_cli_rejects_bad_horizon_lists(tmp_path, horizons):
    cli = _load_cli()
    manifest = tmp_path / "CODE_MANIFEST.json"
    manifest.write_text("{}", encoding="utf-8")
    assert cli.main(["--run-id", "ok-id", "--output-root", str(tmp_path / "root"), "--code-manifest", str(manifest), f"--horizons={horizons}"]) == 2
    assert not (tmp_path / "root").exists()


def test_R1_cli_changed_config_fails_for_preflight_and_run_before_data(tmp_path, monkeypatch):
    cli = _load_cli()
    real_cfg = Path(__file__).resolve().parents[1] / "configs" / "weighted_v1.yaml"
    code_manifest = tmp_path / "CODE_MANIFEST.json"
    code_manifest.write_text(json.dumps(prov.build_code_manifest(real_cfg.parents[1])), encoding="utf-8")
    edited = tmp_path / "edited.yaml"
    edited.write_text(real_cfg.read_text(encoding="utf-8").replace("tolerance_rel: 1.0e-12", "tolerance_rel: 0.1").replace("n: 2000", "n: 7"), encoding="utf-8")
    reads = []
    monkeypatch.setattr(rd, "read_samples", lambda *a, **k: reads.append(a))
    for extra in (["--run-role", "primary_dev"], ["--preflight-only"]):
        rc = cli.main(["--config", str(edited), "--run-id", "r1", "--output-root", str(tmp_path / "out"), "--code-manifest", str(code_manifest), *extra])
        assert rc == 1                                                              # FAILED: config khong duoc duyet
    assert reads == [] and not (tmp_path / "out").exists()
