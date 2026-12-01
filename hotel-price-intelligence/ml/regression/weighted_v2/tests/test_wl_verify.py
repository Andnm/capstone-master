"""Verifier run weighted_v2: run hop le (C0 va C1 ep buoc) qua; sua pin/receipt/du doan/khoa/journal => bi bat; xac minh khong ghi gi."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import wl_v2.runner as runner_mod
from test_wl_cli import _args, _force_c1, wcli  # noqa: F401  (fixtures + helper)
from test_v4_cli import cli, synth_dir  # noqa: F401
from test_v4_verify_run import full_run  # noqa: F401
from wl_v2.verify_run import WeightedVerificationError, verify_weighted_run


def _make(wcli, full_run, synth_dir, tmp_path, rid, force, monkeypatch):                                 # noqa: F811
    if force:
        _force_c1(monkeypatch)
    run, _ = full_run
    assert wcli.main(_args(synth_dir, run, tmp_path, rid, tmp_path / "wjr")) == 0
    return tmp_path / "wout" / "ds_synth" / rid, tmp_path / "wjr"


def _edit(path: Path, fn):
    d = json.loads(path.read_text(encoding="utf-8"))
    fn(d)
    path.write_text(json.dumps(d), encoding="utf-8")


def test_valid_c0_and_forced_c1_runs_verify_and_verification_writes_nothing(wcli, full_run, synth_dir, tmp_path, monkeypatch):                    # noqa: F811
    run0, jr = _make(wcli, full_run, synth_dir, tmp_path, "smoke_v0", False, monkeypatch)
    out0 = verify_weighted_run(run0, journal_root=jr)
    assert out0["verified"] and out0["statuses"] == {1: "ok"}
    _force_c1(monkeypatch)
    run1, jr1 = tmp_path / "wout" / "ds_synth" / "smoke_v1", tmp_path / "wjr1"
    assert wcli.main(_args(synth_dir, full_run[0], tmp_path, "smoke_v1", jr1)) == 0
    before = sorted(p.relative_to(jr1).as_posix() for p in jr1.rglob("*"))
    out1 = verify_weighted_run(run1, journal_root=jr1)
    assert out1["test_opened_horizons"] == [1] and sorted(p.relative_to(jr1).as_posix() for p in jr1.rglob("*")) == before
    with pytest.raises(WeightedVerificationError, match="journal"):
        verify_weighted_run(run1, journal_root=tmp_path / "ghost")
    assert not (tmp_path / "ghost").exists()


def test_tampered_pin_receipt_prediction_or_locks_are_rejected(wcli, full_run, synth_dir, tmp_path, monkeypatch):                              # noqa: F811
    run, jr = _make(wcli, full_run, synth_dir, tmp_path, "smoke_t1", True, monkeypatch)
    for name, mut, token in (
            ("pin", lambda r: _edit(r / "h1_upstream_pin.json", lambda d: d.__setitem__("roles", ["other"])), "pin upstream"),
            ("val_receipt", lambda r: _edit(r / "h1_val_pred_receipt.json", lambda d: d["roles"][0].__setitem__("sha256", "0" * 64)), "receipt validation|SHA"),
            ("pred_file", lambda r: (r / "test_pred" / "h1" / "control_alpha1.parquet").write_bytes(b"x"), "tep du doan"),
            ("eval_lock", lambda r: _edit(r / "h1_eval_lock.json", lambda d: d.__setitem__("test_roles", ["control_alpha1"])), "SHA eval_lock|test-lock"),
            ("extra_pred", lambda r: (r / "test_pred" / "h1" / "stray.parquet").write_bytes(b"x"), "tep thua")):
        bad = tmp_path / ("bad_" + name)
        shutil.copytree(run, bad)
        mut(bad)
        with pytest.raises(WeightedVerificationError, match=token):
            verify_weighted_run(bad, journal_root=jr, check_transaction=False)


def test_journal_marker_must_pin_the_upstream_pin_file_of_the_run(wcli, full_run, synth_dir, tmp_path, monkeypatch):                            # noqa: F811
    run, jr = _make(wcli, full_run, synth_dir, tmp_path, "smoke_j1", True, monkeypatch)
    jdir = next(jr.iterdir())
    jcopy = tmp_path / "jr_bad" / jdir.name
    shutil.copytree(jdir, jcopy)
    _edit(jcopy / "h1.done.json", lambda d: d["files"].pop("h1_upstream_pin.json"))
    with pytest.raises(WeightedVerificationError, match="journal"):
        verify_weighted_run(run, journal_root=tmp_path / "jr_bad", check_transaction=False)


def test_verifier_reports_each_inconsistency_with_its_own_message(wcli, full_run, synth_dir, tmp_path, monkeypatch):                              # noqa: F811
    run, jr = _make(wcli, full_run, synth_dir, tmp_path, "smoke_m1", True, monkeypatch)
    cases = (("opened_flag", lambda r: _edit(r / "h1_report.json", lambda d: d["test"].__setitem__("opened", False)), "test_roles trong eval-lock"),
             ("pin_marker", lambda r: _edit(r / "h1_upstream_pin.json", lambda d: d.__setitem__("roles", ["other"])), "marker outcomes_opened khong ghim dung"))
    for name, mut, token in cases:
        bad = tmp_path / ("m_" + name)
        shutil.copytree(run, bad)
        mut(bad)
        with pytest.raises(WeightedVerificationError, match=token):
            verify_weighted_run(bad, journal_root=jr, check_transaction=False)


def test_a_test_lock_file_on_a_class_that_never_opens_test_is_rejected(wcli, full_run, synth_dir, tmp_path, monkeypatch):                         # noqa: F811
    run, jr = _make(wcli, full_run, synth_dir, tmp_path, "smoke_m2", False, monkeypatch)
    rep = json.loads((run / "h1_report.json").read_text(encoding="utf-8"))
    if not rep["verdict"]["class"].startswith("C0"):
        pytest.skip("fixture khong cho lop C0")
    stray = tmp_path / "m2_stray"
    shutil.copytree(run, stray)
    (stray / "h1_test_lock.json").write_text("{}", encoding="utf-8")
    with pytest.raises(WeightedVerificationError, match="co test-lock du"):
        verify_weighted_run(stray, journal_root=jr, check_transaction=False)
