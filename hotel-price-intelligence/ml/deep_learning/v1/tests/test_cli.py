"""CLI: train_dl.py (dry-plan, chay CPU test_mode, verify, resume bo qua), analyze_results.py, local_trial.py duong that bai (khong dung du lieu that), env drift."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dl_training import runtime
from dl_training.config import load_config
from dltestenv import V1_DIR

ENV = {**os.environ, "CUDA_VISIBLE_DEVICES": "-1", "PYTHONIOENCODING": "utf-8", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4", "OPENBLAS_NUM_THREADS": "4", "PYTHONDONTWRITEBYTECODE": "1"}


def run(*args, timeout=600):
    return subprocess.run([sys.executable, "-B", *map(str, args)], capture_output=True, text=True, env=ENV, timeout=timeout, cwd=str(V1_DIR))


def test_dry_plan_reports_276_fits_without_touching_data(tmp_path):
    res = run(V1_DIR / "scripts" / "train_dl.py", "--out-root", tmp_path, "--run-id", "x", "--dry-plan")
    assert res.returncode == 0, res.stderr
    plan = json.loads(res.stdout)["plan"]
    assert plan["total_fits"] == 276 and plan["per_horizon"]["1"]["total"] == 162 and plan["per_horizon"]["3"]["total"] == 114 and plan["candidates"] == 16
    assert not (tmp_path / "x").exists()


def test_ephemeral_out_root_and_test_mode_refused(tmp_path, synth_h1):
    res = run(V1_DIR / "scripts" / "train_dl.py", "--out-root", "/content/local_run", "--run-id", "x", "--dry-plan")
    assert res.returncode == 2 and "Drive" in res.stderr
    cfg_path = tmp_path / "cfg.yaml"
    cfg = {k: v for k, v in synth_h1["cfg"].items() if k != "config_sha256"}
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    res = run(V1_DIR / "scripts" / "train_dl.py", "--config", cfg_path, "--out-root", tmp_path / "o", "--run-id", "x", "--dry-plan")
    assert res.returncode == 4 and "test_mode" in res.stderr


def test_cli_runs_cpu_fixture_verify_and_resume_skips(tmp_path, synth_h1):
    cfg = {k: v for k, v in synth_h1["cfg"].items() if k != "config_sha256"}
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    snap = tmp_path / "snap"
    shutil.copytree(synth_h1["snapshot_dir"], snap / "h1")
    base = ["--config", cfg_path, "--allow-test-mode", "--device", "cpu", "--out-root", tmp_path / "drive", "--run-id", "r1", "--horizons", "1", "--datasets-root", synth_h1["datasets_root"],
            "--snapshot-root", snap]
    res = run(V1_DIR / "scripts" / "train_dl.py", *base, timeout=900)
    assert res.returncode == 0, res.stdout + res.stderr
    out = tmp_path / "drive" / "r1"
    assert (out / "selftest.json").is_file() and (out / "environment_resolved.json").is_file() and (out / "run_manifest.json").is_file() and (out / "h1" / "COMPLETE").is_file()
    assert json.loads((out / "selftest.json").read_text(encoding="utf-8"))["passed"] is True
    rep = json.loads((out / "h1" / "h1_report.json").read_text(encoding="utf-8"))
    assert rep["status"] == "complete" and rep["evidence_label"] == "test_mode_fixture_not_evidence" and rep["identity"]["test_mode"] is True      # fixture test_mode KHONG bao gio la bang chung dev
    vbase = ["--config", cfg_path, "--allow-test-mode", "--out-root", tmp_path / "drive", "--run-id", "r1", "--horizons", "1", "--verify"]
    assert run(V1_DIR / "scripts" / "train_dl.py", *vbase).returncode == 2                 # --verify khong co --snapshot-root/--integrity-only: tu choi (khong kiem nguon goc im lang)
    ver = run(V1_DIR / "scripts" / "train_dl.py", *vbase, "--snapshot-root", snap)
    assert ver.returncode == 0 and "COMPLETE hop le" in ver.stdout and "provenance khop" in ver.stdout
    integ = run(V1_DIR / "scripts" / "train_dl.py", *vbase, "--integrity-only")
    assert integ.returncode == 0 and "INTEGRITY-ONLY" in integ.stdout
    complete_before = (out / "h1" / "COMPLETE").read_bytes()
    again = run(V1_DIR / "scripts" / "train_dl.py", *base, timeout=900)
    assert again.returncode == 0 and "status=complete" in again.stdout and (out / "h1" / "COMPLETE").read_bytes() == complete_before      # da all_complete khop identity: khong chay lai, khong ghi
    # analyze_results tren run con nguyen ven (khong fit): tinh lai tu bang va doi chieu bao cao
    summ = run(V1_DIR / "scripts" / "analyze_results.py", "--run-root", out)
    assert summ.returncode == 1 and "RECONCILE: DAT" in summ.stdout.split("## h3")[0] and "Validation primary" in summ.stdout and "COMPLETE hop le" in summ.stdout and "OOF (n=" in summ.stdout
    # (h3 khong co trong run nay => analyze tra 1 nhung phan h1 phai DAT)
    # tep doi sau COMPLETE => verify that bai va analyze bao khong hop le
    (out / "h1" / "feature_lineage.json").write_text("{}", encoding="utf-8")
    bad = run(V1_DIR / "scripts" / "train_dl.py", *vbase, "--integrity-only")
    assert bad.returncode == 1
    assert "KHONG phan tich duoc" in run(V1_DIR / "scripts" / "analyze_results.py", "--run-root", out).stdout


def test_env_drift_labels_differences_only():
    ref = {"python": "3.13.9", "torch": "2.7.1+cu118", "numpy": "2.1.3", "pandas": "2.3.3", "pyarrow": "21.0.0"}
    env = {"python": "3.13.9", "torch": "2.7.1+cu118", "numpy": "2.1.3", "pandas": "2.3.3", "pyarrow": "21.0.0"}
    assert runtime.env_drift(env, ref) == {}
    d = runtime.env_drift({**env, "torch": "2.8.0+cu126", "numpy": "2.2.0"}, ref)
    assert set(d) == {"torch", "numpy"} and d["torch"] == {"reference": "2.7.1+cu118", "actual": "2.8.0+cu126"}
    assert load_config()["reference_runtime"]["torch"] == "2.7.1+cu118"


def test_local_trial_failure_path_writes_receipts_and_never_touches_real_data(tmp_path):
    """Dat --datasets-root khong ton tai: con that bai o buoc pin (sau preflight tai nguyen), cha ghi bien nhan uu tien/tai nguyen; khong doc du lieu that."""
    out = tmp_path / "trial"
    ledger = tmp_path / "ledger.jsonl"
    res = run(V1_DIR / "scripts" / "local_trial.py", "--datasets-root", tmp_path / "no_such_datasets", "--out-dir", out, "--ledger", ledger, timeout=300)
    assert res.returncode == 1, res.stdout + res.stderr
    parent = json.loads((out / "parent_receipt.json").read_text(encoding="utf-8"))
    child = json.loads((out / "child_receipt.json").read_text(encoding="utf-8"))
    assert parent["outcome"] == "failed" and child["status"] == "failed"
    if runtime.IS_WINDOWS:
        assert parent["launch"]["child_priority"] == runtime.BELOW_NORMAL and parent["launch"]["parent"]["ok"] is True
        assert child["priority"]["ok"] is True and child["preflight"]["priority_class"] == runtime.BELOW_NORMAL
    assert child["preflight"]["cuda_available"] is False and child["preflight"]["threads"] <= 6 and child["runtime_readback"]["deterministic_algorithms"] is True
    assert child["preflight"]["interop_threads"] == 1 and child["threads"]["num_interop_threads"] == 1 and child["preflight"]["blas_env"]["OMP_NUM_THREADS"] == "6"
    assert json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])["kind"] == "local_trial_real"
    assert not (out / "trial_report.json").exists() and not (out / "functionality_report.json").exists()
    again = run(V1_DIR / "scripts" / "local_trial.py", "--datasets-root", tmp_path / "x", "--out-dir", out)
    assert again.returncode == 4                                                           # khong ghi de out-dir da co du lieu


def _child_argv(out, deadline):
    return [sys.executable, "-B", str(V1_DIR / "scripts" / "local_trial.py"), "--child", "--datasets-root", str(out / "no_data"), "--out-dir", str(out), "--deadline-epoch", repr(deadline)]


def test_R5_local_trial_child_blocks_before_data_on_expired_deadline_and_bad_env(tmp_path):
    """Launcher/subprocess THAT (GPT 08 R5, T17/T29): han tuyet doi da qua / BLAS env sai / CUDA khong an => child dung TRUOC khi doc du lieu hay fit; khong co trial_report."""
    import time
    env_ok = {**ENV, "OMP_NUM_THREADS": "6", "MKL_NUM_THREADS": "6", "OPENBLAS_NUM_THREADS": "6"}
    out1 = tmp_path / "expired"
    out1.mkdir()
    res = runtime.launch_guarded_child(_child_argv(out1, time.time() - 5.0), env=env_ok, cwd=str(V1_DIR), timeout=120)
    receipt = json.loads((out1 / "child_receipt.json").read_text(encoding="utf-8"))
    assert res["returncode"] == 2 and receipt["status"] == "failed" and "han tuyet doi" in receipt["error"] and not (out1 / "trial_report.json").exists()
    out2 = tmp_path / "blas"
    out2.mkdir()
    res = runtime.launch_guarded_child(_child_argv(out2, time.time() + 300.0), env={**env_ok, "OMP_NUM_THREADS": "64"}, cwd=str(V1_DIR), timeout=120)
    receipt = json.loads((out2 / "child_receipt.json").read_text(encoding="utf-8"))
    assert res["returncode"] == 2 and "OMP_NUM_THREADS" in receipt["error"] and "preflight" in receipt["error"] and not (out2 / "trial_report.json").exists()
    out3 = tmp_path / "cuda"
    out3.mkdir()
    res = runtime.launch_guarded_child(_child_argv(out3, time.time() + 300.0), env={**env_ok, "CUDA_VISIBLE_DEVICES": ""}, cwd=str(V1_DIR), timeout=120)
    receipt = json.loads((out3 / "child_receipt.json").read_text(encoding="utf-8"))
    assert res["returncode"] == 2 and "CUDA_VISIBLE_DEVICES" in receipt["error"] and not (out3 / "trial_report.json").exists()


@pytest.mark.skipif(not runtime.IS_WINDOWS, reason="tu choi chay that tren may chinh Windows")
def test_R5_train_dl_refuses_real_run_and_cuda_on_windows_main_machine(tmp_path):
    base = [V1_DIR / "scripts" / "train_dl.py", "--datasets-root", tmp_path / "d", "--snapshot-root", tmp_path / "s", "--out-root", tmp_path / "o", "--run-id", "x"]
    res = run(*base, "--device", "cuda")
    assert res.returncode == 4 and "TU CHOI" in res.stderr and not (tmp_path / "o" / "x").exists()
    res = run(*base, "--device", "cpu")
    assert res.returncode == 4 and "TU CHOI" in res.stderr and not (tmp_path / "o" / "x").exists()
