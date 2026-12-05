"""Gate fixtures of DECISION_PROTOCOL v3 section 6 for the D0 runner, on a real Phase D run over synthetic data."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("xgboost")

DIAG_TESTS = Path(__file__).resolve().parents[1] / "diagnostics" / "v1" / "tests"
V4_TESTS = Path(__file__).resolve().parents[1] / "regression" / "v4" / "tests"
import run_decision_d0 as rd  # noqa: E402  (adds the shared, regression and diagnostics paths)

for extra in (DIAG_TESTS, V4_TESTS):
    sys.path.insert(0, str(extra))

from diag_d1 import consume, pins  # noqa: E402
from diag_d1.runner import run_phase_d  # noqa: E402
from diag_d1.upstream import Upstream  # noqa: E402
from diag_fixtures import FEATURES, build_upstream  # noqa: E402
from reg_v4.locks import is_outcome_column  # noqa: E402

WINDOWS = {"validation": ("2026-09-27", "2026-10-04"), "test": ("2026-10-08", "2026-10-12")}


@pytest.fixture(scope="module")
def phase_d(tmp_path_factory):
    root = tmp_path_factory.mktemp("d0_runner")
    env = build_upstream(root)
    out = root / "phased_run_1"

    def upstreams():
        core = Upstream(env["upstream_dir"], expected=env["expected"], config_sha256=env["cfg"]["config_sha256"], samples_file_sha256=None)
        research = Upstream(env["research_dir"], expected=env["research_expected"], config_sha256=env["cfg"]["config_sha256"], samples_file_sha256=None,
                            mode=pins.RESEARCH_MODE)
        return core, research

    core, research = upstreams()
    run_phase_d(samples_path=env["samples"], upstream=core, cfg=env["cfg"], features=FEATURES, out_dir=out, research_upstream=research,
                delivery={"delivery_id": "test", "lineage_aggregate_sha256": "b" * 64}, log=lambda *_: None)
    return {**env, "out": out, "upstreams": upstreams}


@pytest.fixture
def inputs(phase_d, tmp_path):
    protocol, ledger = tmp_path / "D0.md", tmp_path / "ledger.md"
    protocol.write_text("D0 fixture\n", encoding="utf-8")
    ledger.write_bytes("# sổ\r\n- dòng cũ".encode("utf-8"))
    core, research = phase_d["upstreams"]()
    return rd.Inputs(samples=phase_d["samples"], phase_d_run=phase_d["out"], upstream=core, research_upstream=research, cfg=phase_d["cfg"], protocol=protocol,
                     protocol_sha256=rd.sha256_file(protocol), ledger=ledger, expected_aggregate="b" * 64, samples_sha256=rd.sha256_file(phase_d["samples"]),
                     windows=WINDOWS, log=lambda *_: None)


def force_eligible(monkeypatch):
    """The synthetic data is far below the counting thresholds, which have their own tests in test_decision_d0.py."""
    real = rd.eligibility

    def forced(items, parity, results):
        out = real(items, parity, results)
        for name, horizons in rd.SIMULATIONS.items():
            ok = all(parity[h]["pass"] and items[h]["bundle"] is not None for h in horizons)
            out[name] = {"eligible": ok, "checks": {**out[name]["checks"], "fixture_forced": ok}}
        return out

    monkeypatch.setattr(rd, "eligibility", forced)


def confirm(tmp_path: Path, eligibility_sha: str) -> Path:
    path = tmp_path / "gpt-confirm.md"
    path.write_text(f"Đã đọc báo cáo độ phủ.\n\n{rd.CONFIRM_TOKEN} {eligibility_sha}\n", encoding="utf-8")
    return path


def perturb(monkeypatch):
    real = rd.load_predict
    monkeypatch.setattr(rd, "load_predict", lambda *a, **k: real(*a, **k) + 0.01)


def keys(value, found=None) -> set:
    found = set() if found is None else found
    if isinstance(value, dict):
        for k, v in value.items():
            found.add(k)
            keys(v, found)
    elif isinstance(value, list):
        for v in value:
            keys(v, found)
    return found


def test_validation_run_writes_counts_only_coverage_and_appends_the_ledger(inputs, tmp_path):
    before = inputs.ledger.read_bytes()
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    assert sorted(p.name for p in out.iterdir()) == ["coverage_validation.json", "eligibility.json", "results_validation.json"]
    after = inputs.ledger.read_bytes()
    assert after.startswith(before) and after.decode("utf-8").count("runner D0") == 2
    assert done["eligibility_sha256"] in after.decode("utf-8") and rd.OPEN_MARKER not in after.decode("utf-8")
    coverage = json.loads((out / "coverage_validation.json").read_text(encoding="utf-8"))["coverage"]
    assert all(coverage["horizons"][str(h)]["local_reload_parity"] for h in (1, 3, 7)), coverage["horizons"]
    assert coverage["booker"]["model_status"] == coverage["hotelier"]["model_status"] == "evaluated"
    assert not any(word in k for k in keys(coverage) for word in ("saving", "regret", "worse", "confirm", "gap", "price_vnd"))
    results = json.loads((out / "results_validation.json").read_text(encoding="utf-8"))["simulations"]
    assert set(results["booker"]["sensitivity"]) == {"threshold_0", "threshold_5", "fill_unresolved", "h1_only_separate_run"}
    assert set(results["hotelier"]["sensitivity"]) == {"min_peers_3", "weekend_in_demand", "no_demand_flag", "threshold_5", "all_signal_peers_matched"}
    assert results["hotelier"]["posthoc"]["dashboard_group"]["status"] == "not_run"
    decision = done["eligibility"]
    assert decision["booker"]["eligible"] is False and decision["booker"]["checks"]["primary_series_ge_200"] is False  # 108 synthetic series
    assert decision["booker"]["checks"]["local_reload_parity_h1_h3"] and decision["hotelier"]["checks"]["local_reload_parity_h7"]
    with pytest.raises(rd.GateError, match="đã tồn tại"):
        rd.run_validation(inputs, out)


def test_ungranted_artifact_is_refused_and_counted_as_missing(inputs, tmp_path, monkeypatch):
    copy = tmp_path / "ungranted"
    shutil.copytree(inputs.phase_d_run, copy)
    manifest = json.loads((copy / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["horizons"]["3"]["grants"]["champion_A"] = {"predictions": False, "bundle": False}
    (copy / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(consume.NotGranted):
        consume.predictions(copy, 3, "champion_A")
    with pytest.raises(consume.NotGranted):
        consume.bundle(copy, 3, "champion_A")
    inputs.phase_d_run = copy
    monkeypatch.setattr(rd, "verify", lambda _: None)  # the verifier itself rejects hand-edited grants; this test targets the runner
    decision = rd.run_validation(inputs, tmp_path / "d0_val")["eligibility"]
    assert not decision["booker"]["checks"]["granted_h1_h3"] and not decision["booker"]["eligible"]
    results = json.loads((tmp_path / "d0_val" / "results_validation.json").read_text(encoding="utf-8"))["simulations"]
    assert results["booker"]["primary"]["model"]["status"] == "not_evaluated"


def test_failed_local_reload_makes_the_horizon_not_evaluated(inputs, tmp_path, monkeypatch):
    perturb(monkeypatch)
    force_eligible(monkeypatch)
    decision = rd.run_validation(inputs, tmp_path / "d0_val")["eligibility"]
    assert not decision["booker"]["eligible"] and not decision["hotelier"]["eligible"]
    assert not decision["booker"]["checks"]["local_reload_parity_h1_h3"] and not decision["hotelier"]["checks"]["local_reload_parity_h7"]


def test_reload_failing_after_the_decision_does_not_open_test(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    done = rd.run_validation(inputs, tmp_path / "d0_val")
    before = inputs.ledger.read_bytes()
    perturb(monkeypatch)
    with pytest.raises(rd.GateError, match="nạp lại cục bộ"):
        rd.run_test(inputs, tmp_path / "d0_val" / "eligibility.json", confirm(tmp_path, done["eligibility_sha256"]))
    assert inputs.ledger.read_bytes() == before and not (tmp_path / "d0_val" / "test_once").exists()


def test_one_failing_simulation_is_recorded_and_the_other_still_runs(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    real = rd.load_predict
    monkeypatch.setattr(rd, "load_predict", lambda folder, *a: real(folder, *a) + (0.01 if Path(folder).parent.name == "h1" else 0.0))
    run = rd.run_test(inputs, out / "eligibility.json", confirm(tmp_path, done["eligibility_sha256"]))
    results = json.loads((out / "test_once" / "results_test.json").read_text(encoding="utf-8"))
    assert run["simulations"] == ["hotelier"] and set(results["simulations"]) == {"hotelier"}
    assert results["not_evaluated"]["booker"] == "nạp lại cục bộ không đạt"
    assert [p.name for p in (out / "test_once").glob("test_pred_h*.parquet")] == ["test_pred_h7.parquet"]


def test_test_gates_refuse_without_decision_confirmation_or_with_changed_inputs(inputs, tmp_path, monkeypatch):
    out = tmp_path / "d0_val"
    with pytest.raises(rd.GateError, match="thiếu tệp quyết định"):
        rd.run_test(inputs, out / "eligibility.json", tmp_path / "none.md")
    done = rd.run_validation(inputs, out)  # real thresholds: nothing is eligible on the synthetic data
    path, before = out / "eligibility.json", inputs.ledger.read_bytes()
    good = confirm(tmp_path, done["eligibility_sha256"])
    with pytest.raises(rd.GateError, match="chưa có xác nhận"):
        rd.run_test(inputs, path, tmp_path / "none.md")
    with pytest.raises(rd.GateError, match="chưa có xác nhận"):
        rd.run_test(inputs, path, confirm(tmp_path, "0" * 64))
    refusal = tmp_path / "refusal.md"
    for text in (f"REJECTED: {rd.CONFIRM_TOKEN} {done['eligibility_sha256']} is not approved.",
                 f"{rd.CONFIRM_TOKEN} {done['eligibility_sha256']} chưa được", f"Chưa ký: `{rd.CONFIRM_TOKEN} {done['eligibility_sha256']}`"):
        refusal.write_text(text + "\n", encoding="utf-8")
        with pytest.raises(rd.GateError, match="chưa có xác nhận"):
            rd.run_test(inputs, path, refusal)
    with monkeypatch.context() as patch:
        patch.setattr(inputs, "ledger", tmp_path / "other-ledger.md")
        inputs.ledger.write_text("sổ khác\n", encoding="utf-8")
        with pytest.raises(rd.GateError, match="khác quyết định.*ledger_path"):
            rd.run_test(inputs, path, good)
    good = confirm(tmp_path, done["eligibility_sha256"])
    with pytest.raises(rd.GateError, match="không mô phỏng nào đủ điều kiện"):
        rd.run_test(inputs, path, good)
    with monkeypatch.context() as patch:
        patch.setattr(rd, "code_hashes", lambda: {"evaluation/decision_d0.py": "0" * 64})
        with pytest.raises(rd.GateError, match="khác quyết định"):
            rd.run_test(inputs, path, good)
    inputs.protocol.write_text("D0 fixture, edited\n", encoding="utf-8")
    with pytest.raises(rd.GateError, match="protocol D0 khác"):
        rd.run_test(inputs, path, good)
    inputs.protocol.write_text("D0 fixture\n", encoding="utf-8")
    (out / "coverage_validation.json").write_text("{}", encoding="utf-8")
    with pytest.raises(rd.GateError, match="báo cáo độ phủ"):
        rd.run_test(inputs, path, good)
    assert inputs.ledger.read_bytes() == before and not (out / "test_once").exists()


def test_test_runs_once_without_asking_for_any_label_column(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    real, asked = pd.read_parquet, []

    def guard(path, *args, **kwargs):
        if Path(path) == inputs.samples:
            columns = kwargs.get("columns")
            assert columns is not None and not any(is_outcome_column(c) for c in columns), columns
            asked.append(kwargs.get("filters"))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", guard)
    confirmation = confirm(tmp_path, done["eligibility_sha256"])
    run = rd.run_test(inputs, out / "eligibility.json", confirmation)
    assert run["simulations"] == ["booker", "hotelier"] and [("split", "in", ["test"])] in asked
    test_dir = out / "test_once"
    results = json.loads((test_dir / "results_test.json").read_text(encoding="utf-8"))
    assert results["simulations"]["booker"]["primary"]["model"]["status"] == "evaluated"
    assert results["simulations"]["hotelier"]["primary"]["model"]["status"] == "evaluated"
    assert sorted(p.name for p in test_dir.glob("test_pred_h*.parquet")) == ["test_pred_h1.parquet", "test_pred_h3.parquet", "test_pred_h7.parquet"]
    assert not any(is_outcome_column(c) for c in real(test_dir / "test_pred_h1.parquet").columns)
    journal = json.loads((test_dir / "journal.json").read_text(encoding="utf-8"))
    assert journal["state"] == "complete" and journal["attempts"] == 1
    ledger = inputs.ledger.read_text(encoding="utf-8")
    assert ledger.count(rd.OPEN_MARKER) == 1 and journal["identity"] in ledger
    with pytest.raises(rd.GateError, match="TEST đã chạy xong"):
        rd.run_test(inputs, out / "eligibility.json", confirmation)
    shutil.rmtree(test_dir)  # a lost journal does not reopen TEST: the ledger still remembers it
    with pytest.raises(rd.GateError, match="thiếu nhật ký"):
        rd.run_test(inputs, out / "eligibility.json", confirmation)


def test_interrupted_test_resumes_only_with_the_same_identity(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    confirmation = confirm(tmp_path, done["eligibility_sha256"])

    def boom(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(rd, "simulate", boom)
        with pytest.raises(KeyboardInterrupt):
            rd.run_test(inputs, out / "eligibility.json", confirmation)
    journal = json.loads((out / "test_once" / "journal.json").read_text(encoding="utf-8"))
    assert journal["state"] == "running"
    second = rd.run_validation(inputs, tmp_path / "d0_val_other")  # a different decision file must not reach TEST once it is open
    other = json.loads((tmp_path / "d0_val_other" / "eligibility.json").read_text(encoding="utf-8"))
    other["note"] = "khác"
    (tmp_path / "d0_val_other" / "eligibility.json").write_text(json.dumps(other), encoding="utf-8")
    new_sha = rd.sha256_file(tmp_path / "d0_val_other" / "eligibility.json")
    assert new_sha != second["eligibility_sha256"]
    with pytest.raises(rd.GateError, match="cấu hình khác"):
        rd.run_test(inputs, tmp_path / "d0_val_other" / "eligibility.json", confirm(tmp_path, new_sha))
    confirm(tmp_path, done["eligibility_sha256"])
    rd.run_test(inputs, out / "eligibility.json", confirmation)
    journal = json.loads((out / "test_once" / "journal.json").read_text(encoding="utf-8"))
    assert journal["state"] == "complete" and journal["attempts"] == 2


def test_test_rows_outside_the_declared_window_stop_the_run(inputs):
    rows, _ = rd.load_rows(inputs.samples, "test")
    assert not any(is_outcome_column(c) for c in rows.columns) and np.isfinite(rows["current_price"]).all()
    with pytest.raises(rd.GateError, match="ngoài cửa sổ"):
        rd.window_frame(rows, ("2026-10-08", "2026-10-11"))


def test_a_second_run_cannot_pass_while_one_holds_the_ledger(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    other = tmp_path / "d0_val_other"
    rd.run_validation(inputs, other)  # a second decision directory on the same ledger
    confirmation = confirm(tmp_path, done["eligibility_sha256"])
    real, refused = rd.load_rows, []

    def during_open(samples, split):
        if split == "test":
            for folder in (out, other):  # both race after the first one has written its marker and before any TEST row is read
                with pytest.raises(rd.GateError, match="giữ khóa"):
                    rd.run_test(inputs, folder / "eligibility.json", confirmation)
                refused.append(folder.name)
        return real(samples, split)

    monkeypatch.setattr(rd, "load_rows", during_open)
    rd.run_test(inputs, out / "eligibility.json", confirmation)
    assert refused == ["d0_val", "d0_val_other"] and inputs.ledger.read_text(encoding="utf-8").count(rd.OPEN_MARKER) == 1
    assert not (other / "test_once").exists()


def test_the_lock_holds_across_processes_and_is_released_when_the_holder_dies(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    confirmation = confirm(tmp_path, done["eligibility_sha256"])
    code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import run_decision_d0 as rd\n"
            "with rd.exclusive(sys.argv[2]):\n    print(os.getpid(), flush=True); sys.stdin.readline()\n")
    holder = subprocess.Popen([sys.executable, "-B", "-c", code, str(Path(rd.__file__).parent), str(inputs.ledger)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    try:
        pid = int(holder.stdout.readline())  # a Windows venv runs the interpreter as a child of the launcher: stop the lock holder itself
        before = inputs.ledger.read_bytes()
        with pytest.raises(rd.GateError, match="giữ khóa"):
            rd.run_test(inputs, out / "eligibility.json", confirmation)
        assert inputs.ledger.read_bytes() == before and not (out / "test_once").exists()
        os.kill(pid, signal.SIGTERM)
    finally:
        holder.kill()
        holder.wait()
    for _ in range(100):  # Windows may release the locks of a terminated process with a short delay
        try:
            run = rd.run_test(inputs, out / "eligibility.json", confirmation)
            break
        except rd.GateError as exc:
            assert "giữ khóa" in str(exc)
            time.sleep(0.1)
    else:
        pytest.fail("khóa không được nhả sau khi tiến trình giữ khóa bị dừng")
    assert run["simulations"] == ["booker", "hotelier"]


def test_resume_with_another_set_of_simulations_is_refused_and_the_journal_is_kept(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    confirmation = confirm(tmp_path, done["eligibility_sha256"])

    def boom(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(rd, "simulate", boom)
        with pytest.raises(KeyboardInterrupt):
            rd.run_test(inputs, out / "eligibility.json", confirmation)
    journal = (out / "test_once" / "journal.json").read_bytes()
    ledger = inputs.ledger.read_bytes()
    real = rd.load_predict
    monkeypatch.setattr(rd, "load_predict", lambda folder, *a: real(folder, *a) + (0.01 if Path(folder).parent.name == "h1" else 0.0))
    with pytest.raises(rd.GateError, match="giữ nguyên nhật ký"):
        rd.run_test(inputs, out / "eligibility.json", confirmation)
    assert (out / "test_once" / "journal.json").read_bytes() == journal and inputs.ledger.read_bytes() == ledger


def test_hotel_scores_are_bound_to_the_decision(inputs, tmp_path, monkeypatch):
    force_eligible(monkeypatch)
    scores = tmp_path / "hotels_meta.json"
    hotels = [{"hotelId": f"hotel-{i:03d}", "reviewScoreTenths": None if i == 0 else 80 + i % 3, "name": "x", "city": "x"} for i in range(36)]
    scores.write_text(json.dumps({"schema": "hotels-meta-1", "hotels": hotels}), encoding="utf-8")
    inputs.hotel_scores = scores
    mapping, sha = rd.load_scores(inputs)
    assert mapping["hotel-000"] is None and mapping["hotel-001"] == 8.1 and sha == rd.sha256_file(scores)
    out = tmp_path / "d0_val"
    done = rd.run_validation(inputs, out)
    results = json.loads((out / "results_validation.json").read_text(encoding="utf-8"))
    assert results["hotel_scores_sha256"] == sha and results["simulations"]["hotelier"]["posthoc"]["dashboard_group"].get("status") != "not_run"
    confirmation = confirm(tmp_path, done["eligibility_sha256"])
    before = inputs.ledger.read_bytes()
    original = scores.read_bytes()
    scores.write_bytes(original.replace(b'"reviewScoreTenths": 81', b'"reviewScoreTenths": 99'))
    with pytest.raises(rd.GateError, match="khác quyết định.*hotel_scores_sha256"):
        rd.run_test(inputs, out / "eligibility.json", confirmation)
    inputs.hotel_scores = None
    with pytest.raises(rd.GateError, match="khác quyết định.*hotel_scores_sha256"):
        rd.run_test(inputs, out / "eligibility.json", confirmation)
    assert inputs.ledger.read_bytes() == before
    scores.write_bytes(original)
    inputs.hotel_scores = scores
    assert rd.run_test(inputs, out / "eligibility.json", confirmation)["simulations"] == ["booker", "hotelier"]


def test_the_command_line_reports_a_gate_on_a_cp1252_console(tmp_path):
    protocol, manifest, ledger = tmp_path / "protocol.md", tmp_path / "manifest.json", tmp_path / "ledger.md"
    protocol.write_bytes(b"protocol\n")
    manifest.write_bytes(b'{"lineage_aggregate_sha256": "0"}')
    ledger.write_bytes(b"ledger\n")
    missing = str(tmp_path / "missing")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import run_decision_d0 as rd\n"
            "rd.Upstream = lambda *a, **k: None  # the pinned upstream run is not needed to reach the protocol gate\n"
            "raise SystemExit(rd.main(sys.argv[2:]))\n")
    done = subprocess.run([sys.executable, "-B", "-c", code, str(Path(rd.__file__).parent), "validation", "--dataset-dir", missing, "--phase-d-run", missing,
                           "--delivery-manifest", str(manifest), "--upstream-run", missing, "--protocol", str(protocol), "--protocol-sha256", "0000",
                           "--ledger", str(ledger), "--out", missing], capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"})
    assert done.returncode == 2 and b"Traceback" not in done.stderr, done.stderr.decode("utf-8", "replace")
    assert done.stdout.decode("utf-8").startswith("D0 GATE: protocol D0 khác bản đã khóa")
    assert ledger.read_bytes() == b"ledger\n" and not (tmp_path / "missing").exists()


def test_code_pins_cover_every_repository_module_the_runner_loads():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import run_decision_d0 as rd; from reg_v4.contract import load_config_v4; load_config_v4()\n"
            "from pathlib import Path\n"
            "ml = rd.ML.resolve()\n"
            "for m in list(sys.modules.values()):\n"
            "    f = getattr(m, '__file__', None)\n"
            "    if f and Path(f).resolve().is_relative_to(ml): print(Path(f).resolve().relative_to(ml).as_posix())\n")
    done = subprocess.run([sys.executable, "-B", "-c", code, str(Path(rd.__file__).parent)], capture_output=True, text=True, check=True)
    loaded = set(done.stdout.split())
    assert "diagnostics/v1/diag_d1/bundle.py" in loaded and loaded <= set(rd.CODE_FILES), sorted(loaded - set(rd.CODE_FILES))
    assert len(rd.code_hashes()) == len(set(rd.CODE_FILES)) == len(rd.CODE_FILES)
