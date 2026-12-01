"""Test xac minh doc lap mot run hoi quy v4 (GPT 34/36): API theo giai doan (khong doc Parquet o buoc cau truc), +inf, role->model, manifest thieu horizon, journal, receipt thieu."""
from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import reg_v4.verify_run as vr_mod
from reg_v4.locks import KEY_COLUMNS, row_key_hash
from reg_v4.verify_run import RunVerificationError, verify_prediction_content, verify_regression_run, verify_run_structure
from test_v4_cli import _base_args, _patch, cli, synth_dir  # noqa: F401  (fixtures)
from tests_helpers import write_small_cfg

VERIFY_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_regression_run.py"


@pytest.fixture()
def good_run(cli, monkeypatch, synth_dir, tmp_path):
    import reg_v4.campaign as campaign_mod
    _patch(cli, monkeypatch, synth_dir)
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, d, h: {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"})
    cfg_path = tmp_path / "cfg.yaml"
    write_small_cfg(cfg_path)
    rc = cli.main(_base_args(synth_dir, tmp_path, "--mode", "smoke", "--run-id", "smoke_v", "--device", "cpu", "--config", str(cfg_path), "--horizons", "1,14",
                             "--journal-root", str(tmp_path / "jr")))
    assert rc == 0
    return tmp_path / "out" / "ds_synth" / "smoke_v", next((tmp_path / "jr").iterdir())


def _copy(run, tmp_path, name):
    dst = tmp_path / name
    shutil.copytree(run, dst)
    return dst


def _edit_json(path, fn):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    fn(data)
    Path(path).write_text(json.dumps(data), encoding="utf-8")


def _sha(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _rewrite_pred(run, phase, role, fn, h=1):
    """Sua noi dung du doan cua mot role va CAP NHAT receipt (SHA hop le) de cac tang kiem sau phai bat loi o noi dung/lien ket."""
    rel = "test_pred" if phase == "test" else "val_pred"
    f = run / rel / f"h{h}" / (role.replace(":", "__") + ".parquet")
    frame = pd.read_parquet(f)
    frame = fn(frame)
    frame.to_parquet(f, index=False)
    rp = run / f"h{h}_{'test' if phase == 'test' else 'val'}_pred_receipt.json"

    def upd(d):
        for e in d["roles"]:
            if e["role"] == role:
                e["sha256"], e["n"] = _sha(f), int(len(frame))
    _edit_json(rp, upd)


def test_a_complete_run_verifies_and_integrity_is_separate_from_contract_complete(good_run):
    run, jd = good_run
    out = verify_regression_run(run, journal_dir=jd)
    assert out["verified"] and out["stage"] == "full" and out["horizons"] == [1, 14] and out["statuses"] == {1: "ok", 14: "ok"} and out["mode"] == "smoke"
    assert out["contract_complete"][1] is False and out["contract_complete"][14] is True       # toan ven dat NHUNG h1 thieu xgboost => contract_complete=false (hai trang thai tach biet)


def test_structure_stage_reads_no_parquet_and_content_stage_reads_only_requested_roles(good_run, monkeypatch):
    run, jd = good_run
    reads: list[str] = []
    original = pd.read_parquet
    monkeypatch.setattr(vr_mod.pd, "read_parquet", lambda p, *a, **k: reads.append(Path(p).name) or original(p, *a, **k))
    verify_run_structure(run, journal_dir=jd)
    assert reads == []                                                                          # cau truc: chi SHA byte + metadata, khong doc noi dung du doan
    verify_prediction_content(run, 1, "validation", roles=["hgb_pure", "persistence"])
    assert sorted(reads) == ["hgb_pure.parquet", "persistence.parquet"]
    reads.clear()
    verify_prediction_content(run, 1, "test", roles=["hgb_pure"])
    assert reads == ["hgb_pure.parquet"]
    with pytest.raises(RunVerificationError, match="khong co trong receipt"):
        verify_prediction_content(run, 1, "test", roles=["ghost"])


def test_transaction_checksums_catch_any_tamper(good_run, tmp_path):
    run, _ = good_run
    bad = _copy(run, tmp_path, "t1")
    victim = bad / "test_pred" / "h1" / "hgb_pure.parquet"
    victim.write_bytes(victim.read_bytes() + b"0")
    with pytest.raises(RunVerificationError, match="lech checksum"):
        verify_regression_run(bad)


def test_plus_inf_prediction_with_valid_sha_is_rejected_by_content_stage(good_run, tmp_path):
    run, _ = good_run
    bad = _copy(run, tmp_path, "inf")
    _rewrite_pred(bad, "test", "hgb_pure", lambda f: f.assign(pred_price=np.where(np.arange(len(f)) == 0, np.inf, f["pred_price"])))
    with pytest.raises(RunVerificationError, match="khong huu han"):
        verify_prediction_content(bad, 1, "test", roles=["hgb_pure"])
    _rewrite_pred(bad, "validation", "persistence", lambda f: f.assign(pred_price=f["pred_price"].astype(str)))
    with pytest.raises(RunVerificationError, match="khong huu han|sai cot"):
        verify_prediction_content(bad, 1, "validation", roles=["persistence"])


def test_missing_or_duplicate_keys_and_missing_key_columns_are_rejected(good_run, tmp_path):
    run, _ = good_run
    bad = _copy(run, tmp_path, "keys")
    _rewrite_pred(bad, "test", "hgb_pure", lambda f: f.iloc[:-1])
    with pytest.raises(RunVerificationError, match="so hang|khoa"):
        verify_prediction_content(bad, 1, "test", roles=["hgb_pure"])
    structure = run  # cau truc cung bat lech so hang so voi test_lock
    bad2 = _copy(run, tmp_path, "keys2")
    _rewrite_pred(bad2, "test", "persistence", lambda f: pd.concat([f, f.iloc[:1]], ignore_index=True))
    with pytest.raises(RunVerificationError, match="so hang"):
        verify_run_structure(bad2, check_transaction=False)
    with pytest.raises(RunVerificationError, match="trung|sai so hang"):
        verify_prediction_content(bad2, 1, "test", roles=["persistence"])
    bad3 = _copy(run, tmp_path, "keys3")
    _rewrite_pred(bad3, "test", "hgb_pure", lambda f: f.drop(columns=["warehouse_record_id"]))
    with pytest.raises(RunVerificationError, match="sai cot"):
        verify_prediction_content(bad3, 1, "test", roles=["hgb_pure"])
    assert structure.exists()


def test_same_role_name_with_a_different_model_is_rejected_even_when_every_digest_is_consistent(good_run, tmp_path):
    run, _ = good_run
    bad = _copy(run, tmp_path, "rolemodel")
    _edit_json(bad / "h1_test_lock.json", lambda d: d["role_specs"]["champion_A"].__setitem__("model", "control_swap"))        # SHA test_lock se doi => cung cap nhat report de cac SHA nhat quan
    new_sha = _sha(bad / "h1_test_lock.json")
    _edit_json(bad / "h1_report.json", lambda d: d["locks"].__setitem__("test_lock", new_sha))
    with pytest.raises(RunVerificationError, match="role_specs"):
        verify_run_structure(bad, check_transaction=False)


def test_manifests_with_missing_horizons_or_aliased_hgb_entry_are_rejected(good_run, tmp_path):
    run, _ = good_run
    for name, mut, token in (("empty_hp", lambda r: _edit_json(r / "hgb_pure_manifest.json", lambda m: m.__setitem__("horizons", {})), "tap horizon"),
                             ("empty_snap", lambda r: _edit_json(r / "comparator_snapshot.json", lambda m: m.__setitem__("horizons", {})), "tap horizon"),
                             ("alias", lambda r: _edit_json(r / "hgb_pure_manifest.json", lambda m: m["horizons"]["1"]["val_pred_receipt_entry"].update(
                                 {"sha256": _sha(r / "val_pred" / "h1" / "control__hgb_l2.parquet"), "path": "val_pred/h1/control__hgb_l2.parquet", "role": "control:hgb_l2"})), "khong khop receipt"),
                             ("snap_value", lambda r: _edit_json(r / "comparator_snapshot.json", lambda m: m["horizons"]["1"]["roles"]["champion_A"].__setitem__("validation", {"lift_vnd": 9.0, "lift_log": 9.0})), "champion_A"),
                             ("leak", lambda r: _edit_json(r / "comparator_snapshot.json", lambda m: m.__setitem__("leak", {"pred_price": 1})), "so lieu/tham chieu test")):
        bad = _copy(run, tmp_path, name)
        mut(bad)
        with pytest.raises(RunVerificationError, match=token):
            verify_run_structure(bad, check_transaction=False)


def test_receipt_missing_file_or_receipt_is_a_clear_error_not_a_raw_oserror(good_run, tmp_path):
    run, _ = good_run
    bad = _copy(run, tmp_path, "norcpt")
    (bad / "h1_test_pred_receipt.json").unlink()
    with pytest.raises(RunVerificationError, match="khong doc duoc"):
        verify_run_structure(bad, check_transaction=False)
    bad2 = _copy(run, tmp_path, "nofile")
    (bad2 / "test_pred" / "h1" / "hgb_pure.parquet").unlink()
    with pytest.raises(RunVerificationError, match="thieu test_pred/h1/hgb_pure.parquet"):
        verify_run_structure(bad2, check_transaction=False)


def test_journal_requested_but_missing_marker_or_wrong_identity_is_rejected(good_run, tmp_path):
    run, jd = good_run
    jcopy = tmp_path / "jr2" / jd.name
    shutil.copytree(jd, jcopy)
    (jcopy / "h1.outcomes_opened.json").unlink()
    with pytest.raises(RunVerificationError, match="outcomes_opened"):
        verify_run_structure(run, check_transaction=False, journal_dir=jcopy)
    jcopy2 = tmp_path / "jr3" / jd.name
    shutil.copytree(jd, jcopy2)
    _edit_json(jcopy2 / "identity.json", lambda d: d.__setitem__("mode", "tampered"))
    with pytest.raises(RunVerificationError, match="identity"):
        verify_run_structure(run, check_transaction=False, journal_dir=jcopy2)
    jcopy3 = tmp_path / "jr4" / jd.name
    shutil.copytree(jd, jcopy3)
    (jcopy3 / "h14.done.json").unlink()
    with pytest.raises(RunVerificationError, match="h14"):
        verify_run_structure(run, check_transaction=False, journal_dir=jcopy3)


def test_notebook_manifest_mismatch_is_reported(good_run, tmp_path):
    run, _ = good_run
    nb = tmp_path / "NOTEBOOK_MANIFEST.json"
    nb.write_text(json.dumps({"delivery_id": "dX", "lineage": {"code": {"aggregate_sha256": "a" * 64}, "config_sha256": "c" * 64}}), encoding="utf-8")
    with pytest.raises(RunVerificationError, match="NOTEBOOK_MANIFEST"):
        verify_run_structure(run, check_transaction=False, notebook_manifest=nb)


def test_cli_script_returns_0_for_good_and_1_for_bad(good_run, tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("verify_regression_run_under_test", VERIFY_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    run, jd = good_run
    assert mod.main(["--run-dir", str(run), "--journal-dir", str(jd)]) == 0 and '"verified": true' in capsys.readouterr().out
    assert mod.main(["--run-dir", str(run), "--structure-only"]) == 0 and '"stage": "structure"' in capsys.readouterr().out
    bad = _copy(run, tmp_path, "cli_bad")
    (bad / "h1_report.json").write_text((bad / "h1_report.json").read_text(encoding="utf-8").replace('"status": "ok"', '"status": "ok" ', 1), encoding="utf-8")
    assert mod.main(["--run-dir", str(bad)]) == 1 and "FAIL" in capsys.readouterr().err


# ---------------------------------------------------------------------------------------------- d3 (GPT 40): journal chi doc, identity chuan, FIXED that, n_rows, hgb_pure vs tune-lock
@pytest.fixture()
def full_run(cli, monkeypatch, synth_dir, tmp_path):
    """h1, h3 (CV) -> h14 FIXED voi donor h3 THAT (khong phai persistence-only)."""
    import reg_v4.campaign as campaign_mod
    _patch(cli, monkeypatch, synth_dir)
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, d, h: {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"})
    cfg_path = tmp_path / "cfg.yaml"
    write_small_cfg(cfg_path)
    rc = cli.main(_base_args(synth_dir, tmp_path, "--mode", "smoke", "--run-id", "smoke_full", "--device", "cpu", "--config", str(cfg_path), "--horizons", "1,3,14",
                             "--journal-root", str(tmp_path / "jr")))
    assert rc == 0
    return tmp_path / "out" / "ds_synth" / "smoke_full", tmp_path / "jr"


def _report(run, h):
    return json.loads((run / f"h{h}_report.json").read_text(encoding="utf-8"))


def _pure_problems(h, branch, pure, tl):
    problems: list[str] = []
    vr_mod._hgb_pure_vs_tune_lock(h, branch, pure, tl, problems)
    return problems


def test_fixed_h14_with_a_real_h3_donor_verifies_through_the_final_verifier(full_run):
    run, jr = full_run
    rep14 = _report(run, 14)
    assert rep14["branch"] == "fixed" and rep14["hgb_pure"] is not None and rep14["hgb_pure"]["model_name"] == "hgb_l1_fixed" and rep14["hgb_pure"]["donor_horizon"] == 3
    out = verify_regression_run(run, journal_root=jr)
    assert out["verified"] and out["statuses"] == {1: "ok", 3: "ok", 14: "ok"}
    assert (run / "val_pred" / "h14" / "hgb_pure.parquet").is_file() and (run / "test_pred" / "h14" / "pipeline__hgb_l1_fixed.parquet").is_file()


def test_run_manifest_declares_the_journal_identity_computed_by_the_canonical_function(full_run):
    from reg_v4.journal import identity_sha256_of, make_identity
    run, jr = full_run
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    j = manifest["journal"]
    want = make_identity(mode=manifest["mode"], config_sha256=manifest["config_sha256"], dataset_name=manifest["dataset"]["dataset_name"],
                         dataset_content_sha256=manifest["dataset"]["samples_content_sha256"], lineage_aggregate_sha256=(manifest.get("lineage") or {}).get("aggregate_sha256"))
    assert j["identity"] == want and j["identity_sha256"] == identity_sha256_of(want) and j["dir_name"] == j["identity_sha256"][:20] and (jr / j["dir_name"]).is_dir()


def test_journal_root_selects_exactly_the_runs_journal_among_same_config_siblings_and_never_writes(full_run, tmp_path):
    from reg_v4.journal import Journal
    run, jr = full_run
    right = next(jr.iterdir())
    ident = json.loads((right / "identity.json").read_text(encoding="utf-8"))
    decoy = Journal(jr, {**ident, "lineage_aggregate_sha256": "e" * 64})                  # cung config/mode/dataset, KHAC lineage (goi cu trong cung Drive)
    assert decoy.dir != right and len(list(jr.iterdir())) == 2

    def listing(root):
        return sorted(p.relative_to(root).as_posix() + ("/" if p.is_dir() else "") for p in Path(root).rglob("*"))

    before = listing(jr)
    assert verify_regression_run(run, journal_root=jr)["verified"]                       # dung DUNG journal cua run, khong bi nhieu boi journal cung config khac lineage
    with pytest.raises(RunVerificationError, match="khong phai journal cua run"):
        verify_run_structure(run, journal_dir=decoy.dir)                                  # chi dung thu muc cua journal khac => tu choi
    ghost = tmp_path / "ghost_root"
    with pytest.raises(RunVerificationError, match="khong mo duoc journal"):
        verify_run_structure(run, journal_root=ghost)                                    # sai duong dan: KHONG mkdir, KHONG ghi
    assert not ghost.exists() and listing(jr) == before
    with pytest.raises(RunVerificationError, match="DUNG MOT"):
        verify_run_structure(run, journal_root=jr, journal_dir=right)


def test_journal_identity_is_checked_for_lineage_and_family_not_only_config_and_mode(full_run, tmp_path):
    run, jr = full_run
    for name, fn, token in (("family", lambda d: d["journal"]["identity"].__setitem__("family", "weighted_v2"), "khong khop identity tinh tu chinh run"),
                            ("lineage", lambda d: d["journal"]["identity"].__setitem__("lineage_aggregate_sha256", "f" * 64), "khong khop identity tinh tu chinh run"),
                            ("nojournal", lambda d: d.pop("journal"), "khong khai khoi")):
        bad = _copy(run, tmp_path, "id_" + name)
        _edit_json(bad / "run_manifest.json", fn)
        with pytest.raises(RunVerificationError, match=token):
            verify_run_structure(bad, check_transaction=False, journal_root=jr)
    # journal tren Drive co identity khac (vd lineage khac): khong khop => tu choi, khong tao moi
    other = tmp_path / "jr_other"
    shutil.copytree(jr, other)
    d = next(other.iterdir())
    _edit_json(d / "identity.json", lambda x: x.__setitem__("lineage_aggregate_sha256", "9" * 64))
    with pytest.raises(RunVerificationError, match="identity cua journal khong khop"):
        verify_run_structure(run, journal_root=other)


def test_validation_and_test_row_counts_are_checked_against_the_report_not_against_themselves(full_run, tmp_path):
    run, _ = full_run
    for name, fn, token in (("val_rows", lambda d: d["rows"].__setitem__("validation", d["rows"]["validation"] + 1), "n_rows cua receipt validation"),
                            ("test_rows", lambda d: d["rows"].__setitem__("test", d["rows"]["test"] + 1), "n_rows cua test-lock"),
                            ("no_rows", lambda d: d["rows"].pop("validation"), "n_rows cua receipt validation")):
        bad = _copy(run, tmp_path, name)
        _edit_json(bad / "h3_report.json", fn)
        with pytest.raises(RunVerificationError, match=token):
            verify_run_structure(bad, check_transaction=False)


def test_hgb_pure_must_be_the_tune_lock_winner_or_fixed_model_not_a_self_declared_name(full_run, tmp_path):
    from reg_v4.contract import sha256_json
    run, _ = full_run
    for h in (1, 14):
        rep, tl = _report(run, h), json.loads((run / f"h{h}_tune_lock.json").read_text(encoding="utf-8"))
        pure = rep["hgb_pure"]
        assert _pure_problems(h, rep["branch"], pure, tl) == []                            # nhanh cv (h1) va fixed (h14) deu khop khoa that
        other_params = {**pure["params"], "max_iter": int(pure["params"].get("max_iter", 5)) + 1}
        assert any("params" in p for p in _pure_problems(h, rep["branch"], {**pure, "params": other_params}, tl))
        assert _pure_problems(h, rep["branch"], {**pure, "model_name": "hgb_l1-99"}, tl)
    # tu nhat quan nhung ngoai khoa: doi params o report + manifest + digest => chi bo kiem TUNE-LOCK bat duoc
    bad = _copy(run, tmp_path, "pure_foreign")
    new_params = {**_report(run, 1)["hgb_pure"]["params"], "max_iter": 777}

    def swap(d):
        d["hgb_pure"]["params"] = new_params
        d["hgb_pure"]["params_sha256"] = sha256_json(new_params)
    _edit_json(bad / "h1_report.json", swap)
    _edit_json(bad / "hgb_pure_manifest.json", lambda m: m["horizons"]["1"].__setitem__("hgb_pure", _report(bad, 1)["hgb_pure"]))
    with pytest.raises(RunVerificationError, match="hgb_pure.params khac tham so"):
        verify_run_structure(bad, check_transaction=False)


def test_fixed_branch_hgb_pure_must_match_donor_and_model_entry(full_run):
    run, _ = full_run
    rep, tl = _report(run, 14), json.loads((run / "h14_tune_lock.json").read_text(encoding="utf-8"))
    pure = rep["hgb_pure"]
    for mutate_tl, token in ((lambda t: t["donor"].__setitem__("hgb_l1_params", {"max_iter": 3}), "khac tham so mo hinh FIXED/donor"),
                             (lambda t: t["donor"].__setitem__("source_horizon", 7), "donor_horizon"),
                             (lambda t: t.__setitem__("pipeline", None), "khong khop mo hinh FIXED")):
        tl2 = json.loads(json.dumps(tl))
        mutate_tl(tl2)
        assert any(token in p for p in _pure_problems(14, "fixed", dict(pure), tl2)), token


def test_expected_journal_identity_includes_the_lineage_aggregate_and_cross_checks_lineage_json(tmp_path):
    from reg_v4.journal import identity_sha256_of, make_identity
    ident = make_identity(mode="official", config_sha256="c" * 64, dataset_name="d", dataset_content_sha256="s" * 64, lineage_aggregate_sha256="L" * 64)
    manifest = {"mode": "official", "config_sha256": "c" * 64, "dataset": {"dataset_name": "d", "samples_content_sha256": "s" * 64}, "lineage": {"aggregate_sha256": "L" * 64},
                "journal": {"identity": ident, "identity_sha256": identity_sha256_of(ident), "dir_name": identity_sha256_of(ident)[:20]}}
    problems: list[str] = []
    assert vr_mod._expected_journal_identity(manifest, tmp_path, problems) == ident and problems == []
    (tmp_path / "LINEAGE.json").write_text(json.dumps({"aggregate_sha256": "M" * 64}), encoding="utf-8")                  # LINEAGE.json khac run_manifest => van de
    problems = []
    vr_mod._expected_journal_identity(manifest, tmp_path, problems)
    assert any("khac LINEAGE.json" in p for p in problems)
    (tmp_path / "LINEAGE.json").unlink()
    declared_without_lineage = {**manifest, "journal": {**manifest["journal"], "identity": {**ident, "lineage_aggregate_sha256": None}}}
    problems = []
    assert vr_mod._expected_journal_identity(declared_without_lineage, tmp_path, problems) is None and any("khong khop identity" in p for p in problems)
