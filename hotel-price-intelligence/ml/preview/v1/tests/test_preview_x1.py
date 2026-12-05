"""preview_x1 tren du lieu tong hop, voi luot upstream that cua `run_horizon_v4` (h3 lam donor, h14 nhanh fixed)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from diag_d1.bundle import load_predict
from diag_d1.replay import ReplayDataError
from diag_d1.upstream import UpstreamError
from diag_fixtures import FEATURES, sha, write_manifest
from preview_fixtures import DELIVERY, FAMILIES, identity, samples_frame
from preview_x1 import compare14, consume, pins
from preview_x1.runner import run_preview
from preview_x1.upstream14 import FixedUpstream
from reg_v4.contract import donor_for
from reg_v4.data import LazyHorizonData
from reg_v4.locks import KEY_COLUMNS, SplitAccess, aligned_to, row_key_hash
from reg_v4.runner import run_horizon_v4
from training.encoder import TreeEncoder
from training.v3_contract import price_from_z
from v4_fixtures import small_cfg_v4

pytest.importorskip("xgboost")
AGG = DELIVERY["lineage_aggregate_sha256"]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp("preview")
    samples = root / "samples.parquet"
    samples_frame().to_parquet(samples, index=False)
    cfg = small_cfg_v4(families=FAMILIES)
    run = root / "run_1"
    run.mkdir()
    h3 = run_horizon_v4(SplitAccess(LazyHorizonData(samples, 3, cfg)), list(FEATURES), 3, cfg, mode="official", out_dir=run, device_request="cpu")
    assert h3["status"] == "ok", h3.get("reason")
    donor = donor_for(14, cfg, {3: {**h3, "branch": "cv"}})
    h14 = run_horizon_v4(SplitAccess(LazyHorizonData(samples, 14, cfg)), list(FEATURES), 14, cfg, mode="official", out_dir=run, device_request="cpu", donor=donor)
    assert h14["status"] == "ok" and h14["branch_mode"] == "fixed", h14.get("reason")
    expected = write_manifest(run, cfg)
    state = {"root": root, "samples": samples, "cfg": cfg, "run": run, "expected": expected}
    state["dataset"], state["ids"] = identity(_upstream(run, state), cfg, samples)
    return state


def _upstream(run: Path, base, expected=None) -> FixedUpstream:
    return FixedUpstream(run, expected=expected or base["expected"], config_sha256=base["cfg"]["config_sha256"], samples_file_sha256=None)


def _run(base, out: Path, upstream=None):
    return run_preview(samples_path=base["samples"], upstream=upstream or _upstream(base["run"], base), cfg=base["cfg"], features=list(FEATURES), out_dir=out,
                       delivery=DELIVERY, dataset=base["dataset"], read_marker_dir=out.parent / f"{out.name}-markers", log=lambda s: None)


def _verify(base, out: Path):
    return consume.verify(out, lineage_aggregate=AGG, expected=base["ids"])


def _bundle(base, out: Path, role: str):
    return consume.bundle(out, role, lineage_aggregate=AGG, expected=base["ids"])


def _markers(out: Path) -> list[Path]:
    return sorted((out.parent / f"{out.name}-markers").glob("validation_read_started-*.json"))


def _copy_run(base, target: Path) -> Path:
    shutil.copytree(base["run"], target)
    return target


def _reseal(run: Path, base, horizon: int = 14) -> dict:
    """Sau khi sua tep trong ban sao: noi lai receipt -> eval_lock -> run_manifest (mo phong luot upstream khac nhung tu nhat quan)."""
    receipt_path, eval_path = run / f"h{horizon}_val_pred_receipt.json", run / f"h{horizon}_eval_lock.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    for entry in receipt["roles"]:
        entry["sha256"] = sha(run / "val_pred" / f"h{horizon}" / entry["file"])
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    ev = json.loads(eval_path.read_text(encoding="utf-8"))
    ev["val_pred_receipt_sha256"], ev["tune_lock_sha256"] = sha(receipt_path), sha(run / f"h{horizon}_tune_lock.json")
    eval_path.write_text(json.dumps(ev), encoding="utf-8")
    (run / "run_manifest.json").unlink()
    return write_manifest(run, base["cfg"])


def _edit_json(path: Path, change) -> None:
    obj = json.loads(path.read_text(encoding="utf-8"))
    change(obj)
    path.write_text(json.dumps(obj), encoding="utf-8")


def _shift_price(path: Path) -> None:
    frame = pd.read_parquet(path)
    frame.loc[frame.index[0], "pred_price"] *= 1 + 1e-6
    frame.to_parquet(path, index=False)


@pytest.fixture(scope="module")
def passed(base):
    out = base["root"] / "preview_run"
    return out, _run(base, out)


def test_end_to_end_replays_and_grants_bundle(base, passed):
    out, manifest = passed
    assert manifest["state"] == "pass" and manifest["grants"][pins.EXPORT_ROLE]["bundle"] is True
    assert all(g["pass"] and g["max_rel_diff"] <= pins.REPLAY_RTOL for g in manifest["replay"]["gates"].values()) and manifest["replay"]["reload"]["pass"]
    _verify(base, out)
    folder, spec = _bundle(base, out, pins.EXPORT_ROLE)
    assert spec["model"] == pins.MODEL and spec["kind"] == "hgb" and spec["features"] == list(FEATURES)
    sealed = pd.read_parquet(base["run"] / "val_pred" / "h14" / "pipeline__hgb_l1_fixed.parquet")
    rows = pd.read_parquet(base["samples"], filters=[("split", "==", "validation")])
    frame = aligned_to(rows, sealed[list(KEY_COLUMNS)])
    z = load_predict(folder, pins.EXPORT_ROLE, TreeEncoder(list(FEATURES)).transform(frame).to_numpy(float))
    price = price_from_z(frame["current_price"].to_numpy(float), z, label="test")
    np.testing.assert_allclose(price, sealed["pred_price"].to_numpy(float), rtol=pins.REPLAY_RTOL)


def test_comparison_scores_both_models_on_the_same_rows_and_exports_the_experimental_bundle(base, passed):
    out, manifest = passed
    comparison = manifest["comparison"]
    assert comparison["status"] == "ok" and comparison["reproduction"]["pass"] and comparison["reload"]["pass"], comparison["reason"]
    assert comparison["donor"]["family"] == pins.XGB_FAMILY and comparison["donor"]["objective"] == pins.XGB_OBJECTIVE
    assert set(comparison["alignment"]["row_keys_sha256"].values()) == {base["ids"]["row_keys_sha256"]}
    results = comparison["results"]
    rows = base["ids"]["validation_rows"]
    assert results["population"]["n_rows"] == rows and sum(d["n"] for d in results["per_date"]) == rows
    official = json.loads((base["run"] / "h14_report.json").read_text(encoding="utf-8"))["validation_table"][pins.MODEL]["validation"]
    assert results["models"]["hgb_l1_fixed"]["mae_vnd"] == pytest.approx(official["mae_vnd"], rel=1e-12)
    paired = results["paired"]["mae_diff_vnd_hgb_minus_xgb"]
    assert paired == pytest.approx(results["models"]["hgb_l1_fixed"]["mae_vnd"] - results["models"][pins.XGB_ROLE]["mae_vnd"], abs=1e-6)
    folder, spec = _bundle(base, out, pins.XGB_ROLE)
    assert spec["kind"] == "xgb" and spec["model"] == base["ids"]["donor_model"] and manifest["grants"][pins.XGB_ROLE]["bundle"] is True
    saved = pd.read_parquet(out / pins.COMPARE_PRED)
    frame = aligned_to(pd.read_parquet(base["samples"], filters=[("split", "==", "validation")]), saved[list(KEY_COLUMNS)])
    price = price_from_z(frame["current_price"].to_numpy(float), load_predict(folder, pins.XGB_ROLE, TreeEncoder(list(FEATURES)).transform(frame).to_numpy(float)), label="test")
    np.testing.assert_allclose(price, saved["pred_price"].to_numpy(float), rtol=1e-9)
    assert "So với XGBoost" in (out / "SUMMARY.md").read_text(encoding="utf-8")


def test_labels_read_are_train_then_validation_after_a_marker_and_never_test(passed):
    out, manifest = passed
    assert manifest["exposure"] == {"train_labels_read": True, "validation_labels_read": True, "test_rows_read": False}
    assert all("test" not in r["splits"] for r in manifest["reads"])
    assert [r["splits"] for r in manifest["reads"] if r["labels"]] == [["train"], ["validation"]]
    assert (out / pins.READ_MARKER).is_file() and len(_markers(out)) == 1
    assert json.loads(_markers(out)[0].read_text(encoding="utf-8"))["split"] == "validation"


def test_marker_is_written_before_validation_labels_are_opened(base, tmp_path, monkeypatch):
    seen = {}

    def spy(self):
        seen["markers"] = len(_markers(tmp_path / "out"))
        raise RuntimeError("mat ket noi khi doc nhan")

    monkeypatch.setattr(compare14.DiagData, "validation", spy)
    manifest = _run(base, tmp_path / "out")
    assert seen["markers"] == 1 and manifest["comparison"]["status"] == "error" and manifest["grants"][pins.EXPORT_ROLE]["bundle"] is True
    _verify(base, tmp_path / "out")


def test_comparison_error_before_labels_keeps_part_a(base, tmp_path, monkeypatch):
    upstream = _upstream(base["run"], base)

    def broken(cfg):
        raise UpstreamError("khong doc duoc lock h3")

    monkeypatch.setattr(upstream, "xgb_donor", broken)
    manifest = _run(base, tmp_path / "out", upstream)
    assert manifest["comparison"]["status"] == "error" and manifest["exposure"]["validation_labels_read"] is False and not _markers(tmp_path / "out")
    assert manifest["grants"] == {pins.EXPORT_ROLE: {"bundle": True}, pins.XGB_ROLE: {"bundle": False}}
    assert _bundle(base, tmp_path / "out", pins.EXPORT_ROLE)[1]["role"] == pins.EXPORT_ROLE
    with pytest.raises(consume.NotGranted):
        _bundle(base, tmp_path / "out", pins.XGB_ROLE)


def test_comparison_error_after_export_marks_the_bundle_rejected(base, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("nap lai hong")

    monkeypatch.setattr(compare14, "verify_reload", broken)
    manifest = _run(base, tmp_path / "out")
    assert manifest["comparison"]["status"] == "error" and manifest["comparison"]["results"] is None and manifest["exposure"]["validation_labels_read"] is True
    assert (tmp_path / "out" / "h14" / (pins.XGB_BUNDLE + "_rejected")).is_dir() and not (tmp_path / "out" / "h14" / pins.XGB_BUNDLE).exists()
    assert manifest["grants"][pins.XGB_ROLE]["bundle"] is False
    _verify(base, tmp_path / "out")


def test_replay_mismatch_is_a_result_without_bundle(base, tmp_path):
    run = _copy_run(base, tmp_path / "run_1")
    _shift_price(run / "val_pred" / "h14" / "pipeline__hgb_l1_fixed.parquet")
    upstream = _upstream(run, base, _reseal(run, base))
    manifest = _run(base, tmp_path / "out", upstream)
    gates = manifest["replay"]["gates"]
    assert manifest["state"] == "pass" and not gates["pipeline:hgb_l1_fixed"]["pass"] and gates["hgb_pure"]["pass"] and manifest["replay"]["reload"] is None
    assert manifest["grants"][pins.EXPORT_ROLE]["bundle"] is False and not (tmp_path / "out" / "h14" / "bundle").exists()
    assert manifest["comparison"]["status"] == "reproduction_failed" and manifest["comparison"]["results"] is None   # du doan niem phong da lech nen khong bao so so sanh
    _verify(base, tmp_path / "out")
    for role in (pins.EXPORT_ROLE, pins.XGB_ROLE):
        with pytest.raises(consume.NotGranted):
            _bundle(base, tmp_path / "out", role)


def test_persistence_mismatch_stops_the_comparison_before_validation_labels(base, tmp_path):
    run = _copy_run(base, tmp_path / "run_1")
    _shift_price(run / "val_pred" / "h14" / "persistence.parquet")
    manifest = _run(base, tmp_path / "out", _upstream(run, base, _reseal(run, base)))
    assert manifest["comparison"]["status"] == "not_run" and manifest["exposure"]["validation_labels_read"] is False and not _markers(tmp_path / "out")
    _verify(base, tmp_path / "out")


@pytest.mark.parametrize("damage", ["edit", "remove", "add"])
def test_consume_rejects_a_changed_result_folder(base, passed, tmp_path, damage):
    out = tmp_path / "copy"
    shutil.copytree(passed[0], out)
    spec = out / "h14" / "bundle" / f"{pins.EXPORT_ROLE}.spec.json"
    if damage == "edit":
        spec.write_bytes(spec.read_bytes() + b" ")
    elif damage == "remove":
        spec.unlink()
    else:
        (out / "h14" / "extra.txt").write_text("x", encoding="utf-8")
    with pytest.raises(consume.NotGranted):
        _verify(base, out)


def _forge(passed, tmp_path: Path, change) -> Path:
    """Ban sao co manifest TU NHAT QUAN sau khi sua: tep bi bo khoi ca dia lan `outputs`."""
    out = tmp_path / "forged"
    shutil.copytree(passed[0], out)
    _edit_json(out / "run_manifest.json", lambda m: change(out, m))
    return out


def _drop(out: Path, manifest: dict, prefix: str) -> None:
    for rel in [r for r in manifest["outputs"] if r.startswith(prefix)]:
        (out / rel).unlink()
        del manifest["outputs"][rel]


def _only_manifest(out: Path, manifest: dict) -> None:
    _drop(out, manifest, "")


def _one_row_gates(out: Path, manifest: dict) -> None:
    for gate in [*manifest["replay"]["gates"].values(), manifest["replay"]["reload"]]:
        gate["n"] = 1


FORGERIES = {
    "chi co manifest": _only_manifest,
    "thieu bundle HGB": lambda out, m: _drop(out, m, "h14/bundle/"),
    "thieu bundle thu nghiem": lambda out, m: _drop(out, m, f"h14/{pins.XGB_BUNDLE}/"),
    "thieu summary": lambda out, m: _drop(out, m, "SUMMARY.md"),
    "thieu dau moc": lambda out, m: _drop(out, m, pins.READ_MARKER),
    "cong chi mot hang": _one_row_gates,
    "dataset khac": lambda out, m: m["dataset"].update(dataset_name="khac"),
    "khoa hang khac": lambda out, m: m["replay"].update(row_keys_sha256="0" * 64),
    "so hang train khac": lambda out, m: m["model"].update(n_train=1),
    "bao cao so sanh khac mau so": lambda out, m: m["comparison"]["results"]["population"].update(n_rows=1),
    "nguon so sanh lech khoa": lambda out, m: m["comparison"]["alignment"]["row_keys_sha256"].update(labels="0" * 64),
    "quyen khong khop": lambda out, m: m["grants"][pins.XGB_ROLE].update(bundle=False),
    "co doc TEST": lambda out, m: m["exposure"].update(test_rows_read=True),
}


@pytest.mark.parametrize("name", sorted(FORGERIES))
def test_consume_is_fail_closed_on_self_consistent_forgeries(base, passed, tmp_path, name):
    out = _forge(passed, tmp_path, FORGERIES[name])
    with pytest.raises(consume.NotGranted):
        _verify(base, out)


def test_consume_defaults_demand_the_real_run_and_the_signed_code(base, passed):
    with pytest.raises(consume.NotGranted, match="dataset"):
        consume.verify(passed[0], lineage_aggregate=AGG)                       # mac dinh = gia tri cua luot that
    with pytest.raises(consume.NotGranted, match="ban ma khac"):
        consume.verify(passed[0], lineage_aggregate="b" * 64, expected=base["ids"])


@pytest.mark.parametrize("damage", ["thieu", "du", "trung", "lech"])
def test_row_check_catches_missing_extra_duplicate_and_shifted_keys(damage):
    keys = pd.DataFrame({"hotel_id": ["a", "b", "c"], "checkin_date": ["2026-11-01"] * 3, "canonical_series_id": [1, 2, 3], "vn_observation_date": ["2026-10-20"] * 3,
                         "warehouse_record_id": [10, 11, 12]})
    want = row_key_hash(keys)
    assert compare14.check_rows("ok", keys.iloc[::-1], 3, want) == want
    bad = {"thieu": keys.iloc[:2], "du": pd.concat([keys, keys.iloc[:1].assign(hotel_id="d")]), "trung": pd.concat([keys.iloc[:2], keys.iloc[:1]]),
           "lech": keys.assign(warehouse_record_id=[10, 11, 99])}[damage]
    with pytest.raises(ReplayDataError):
        compare14.check_rows(damage, bad, 3, want)


def test_xgb_donor_comes_from_the_h3_locks(base):
    donor = _upstream(base["run"], base).xgb_donor(base["cfg"])
    tune = json.loads((base["run"] / "h3_tune_lock.json").read_text(encoding="utf-8"))
    assert donor["model"] == tune["families"][pins.XGB_FAMILY]["winner_A"]["candidate_id"] and donor["params"] == tune["finalists"][donor["model"]]["params"]


@pytest.mark.parametrize("damage", ["role", "params", "candidates"])
def test_xgb_donor_refuses_inconsistent_h3_locks(base, tmp_path, damage):
    run = _copy_run(base, tmp_path / "run_1")
    name = _upstream(base["run"], base).xgb_donor(base["cfg"])["model"]
    if damage == "role":
        _edit_json(run / "h3_eval_lock.json", lambda o: o["role_specs"][f"finalist:{pins.XGB_FAMILY}:A"].update(routed=True))
    elif damage == "params":
        _edit_json(run / "h3_tune_lock.json", lambda o: o["finalists"][name]["params"].update(max_depth=99))
    else:
        _edit_json(run / "h3_report.json", lambda o: o["families"][pins.XGB_FAMILY]["candidates"][0]["params"].update(max_depth=99))
    with pytest.raises(UpstreamError):
        _upstream(run, base, _reseal(run, base, horizon=3)).xgb_donor(base["cfg"])


def test_upstream_refuses_test_files_and_wrong_branch(base, tmp_path):
    with pytest.raises(UpstreamError):
        _upstream(base["run"], base).path("h14_test_lock.json")
    run = _copy_run(base, tmp_path / "run_1")
    _edit_json(run / "h14_tune_lock.json", lambda o: o.update(ratio_block=True))
    with pytest.raises(UpstreamError, match="FIXED"):
        _upstream(run, base, _reseal(run, base)).fixed_horizon(base["cfg"])


def test_train_row_count_must_match_upstream(base, tmp_path):
    run = _copy_run(base, tmp_path / "run_1")
    _edit_json(run / "h14_report.json", lambda o: o["rows"].update(train=o["rows"]["train"] + 1))
    with pytest.raises(ReplayDataError, match="TRAIN"):
        _run(base, tmp_path / "out", _upstream(run, base, _reseal(run, base)))
    assert not (tmp_path / "out").exists() and list(tmp_path.glob("out.failed-*"))


def test_existing_output_folder_is_never_overwritten(base, passed):
    with pytest.raises(FileExistsError):
        _run(base, passed[0])
