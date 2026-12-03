"""Verifier weighted_ext_v1: run that (h7 + h14, C1 ep buoc => co TEST/receipt/journal) qua; sua tran claim/C3/khoa/mode/receipt/tep thua/journal/dependency_unverified co tep thua => bi bat."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from test_wx_cli import _args, _final, _force_c1, wcli  # noqa: F401  (fixtures + helpers)
from wx_fixtures import cli, synth_dir, wenv  # noqa: F401  (fixtures)
from wx_v1.verify_run import WeightedExtVerificationError, verify_weighted_ext_run


def _edit(path: Path, fn):
    d = json.loads(path.read_text(encoding="utf-8"))
    fn(d)
    path.write_text(json.dumps(d), encoding="utf-8")


@pytest.fixture()
def made(wcli, wenv, monkeypatch):                                                                                # noqa: F811
    _force_c1(monkeypatch)
    jr = wenv["tmp"] / "wjr"
    assert wcli.main(_args(wenv, "smoke_wv1", jr)) == 0
    return _final(wenv, "smoke_wv1"), jr


def _copy(run: Path, tmp: Path, name: str) -> Path:
    dst = tmp / name
    shutil.copytree(run, dst)
    return dst


def test_a_real_run_with_test_receipts_and_journal_verifies_and_the_verifier_writes_nothing(made):
    run, jr = made
    before = sorted(p.relative_to(jr).as_posix() for p in jr.rglob("*"))
    out = verify_weighted_ext_run(run, journal_root=jr)
    assert out["verified"] and out["horizons"] == [7, 14] and out["test_opened_horizons"] == [7, 14] and out["classes"] == {7: "C1", 14: "C1"}
    assert sorted(p.relative_to(jr).as_posix() for p in jr.rglob("*")) == before
    with pytest.raises(WeightedExtVerificationError, match="journal"):
        verify_weighted_ext_run(run, journal_root=run.parent / "ghost")
    assert not (run.parent / "ghost").exists()


@pytest.mark.parametrize("name,edit,token", [
    ("ceiling", lambda r: _edit(r / "h14_report.json", lambda d: d.__setitem__("claim_ceiling", "fixed")), "tran claim"),
    ("claims_ready", lambda r: _edit(r / "h7_report.json", lambda d: d["claims"].__setitem__("claim_ready", True)), "tran claim"),
    ("c3_string", lambda r: _edit(r / "h14_report.json", lambda d: d.__setitem__("note", "C3_if_confirmed")), "C3"),
    ("c3_in_test_class", lambda r: _edit(r / "h7_report.json", lambda d: d["test"].__setitem__("test_class", "C3_if_confirmed")), "C3|test_class"),
    ("test_class_unknown", lambda r: _edit(r / "h7_report.json", lambda d: d["test"].__setitem__("test_class", "khong_co_trong_danh_sach")), "test_class .* ngoai"),
    ("kind", lambda r: _edit(r / "h14_report.json", lambda d: d["wx"].__setitem__("kind", "cv")), "wx.kind"),
    ("tune_mode", lambda r: _edit(r / "h14_tune_lock.json", lambda d: d.__setitem__("mode", "cv")), "tune-lock mode/alpha/protocol khong dung"),
    ("tune_alpha", lambda r: _edit(r / "h14_tune_lock.json", lambda d: d.__setitem__("winner_alpha", 4.0)), "tune-lock mode/alpha/protocol khong dung"),
    ("manifest_mode", lambda r: _edit(r / "run_manifest.json", lambda d: d.__setitem__("mode", "official")), "mode"),
    ("manifest_protocol", lambda r: _edit(r / "run_manifest.json", lambda d: d.__setitem__("protocol", "WL-PROTO-v5")), "protocol"),
    ("manifest_horizons", lambda r: _edit(r / "run_manifest.json", lambda d: d.__setitem__("horizons_requested", [3, 14])), "horizons_requested"),
    ("pin", lambda r: _edit(r / "h7_upstream_pin.json", lambda d: d.__setitem__("x", 1)), "pin upstream"),
    ("val_receipt", lambda r: _edit(r / "h14_val_pred_receipt.json", lambda d: d["roles"][0].__setitem__("sha256", "0" * 64)), "receipt|SHA"),
    ("test_pred_file", lambda r: (r / "test_pred" / "h14" / "weighted_alpha_star.parquet").unlink(), "thieu"),
    ("extra_val_file", lambda r: (r / "val_pred" / "h7" / "xtra.parquet").write_bytes(b"x"), "tep thua"),
])
def test_each_tamper_is_reported(made, wenv, name, edit, token):
    run, jr = made
    bad = _copy(run, wenv["tmp"], f"bad_{name}")
    edit(bad)
    with pytest.raises(WeightedExtVerificationError, match=token):
        verify_weighted_ext_run(bad, journal_root=jr, check_transaction=False)


def test_transaction_checksums_catch_any_byte_change_before_the_logical_checks(made, wenv):
    run, jr = made
    bad = _copy(run, wenv["tmp"], "bad_tx")
    (bad / "h14_tune_lock.json").write_text((bad / "h14_tune_lock.json").read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(WeightedExtVerificationError, match="run:"):
        verify_weighted_ext_run(bad, journal_root=jr)


def test_journal_marker_that_does_not_pin_the_run_pin_file_is_caught(made, wenv):
    run, jr = made
    bad = _copy(run, wenv["tmp"], "bad_jr")
    jdir = next(jr.iterdir())
    marker = jdir / "h14.done.json"
    original = marker.read_text(encoding="utf-8")
    _edit(marker, lambda d: d["files"].__setitem__("h14_upstream_pin.json", "0" * 64))
    try:
        with pytest.raises(WeightedExtVerificationError, match="marker"):
            verify_weighted_ext_run(bad, journal_root=jr, check_transaction=False)
    finally:
        marker.write_text(original, encoding="utf-8")


def test_dependency_unverified_horizon_is_valid_only_without_locks_predictions_pin_or_test(wcli, wenv, capsys):
    jr = wenv["tmp"] / "wjr2"
    assert wcli.main(_args(wenv, "smoke_wv2", jr, h7=False)) == 1
    run = _final(wenv, "smoke_wv2")
    assert verify_weighted_ext_run(run, journal_root=jr)["classes"][7] == "dependency_unverified"
    for stray in ("h7_tune_lock.json", "h7_upstream_pin.json"):
        bad = _copy(run, wenv["tmp"], f"bad_{stray}")
        (bad / stray).write_text("{}", encoding="utf-8")
        with pytest.raises(WeightedExtVerificationError, match="dependency_unverified"):
            verify_weighted_ext_run(bad, journal_root=jr, check_transaction=False)
    bad = _copy(run, wenv["tmp"], "bad_dir")
    (bad / "val_pred" / "h7").mkdir(parents=True)
    with pytest.raises(WeightedExtVerificationError, match="dependency_unverified"):
        verify_weighted_ext_run(bad, journal_root=jr, check_transaction=False)
    bad = _copy(run, wenv["tmp"], "bad_manifest")
    _edit(bad / "run_manifest.json", lambda d: d["upstream"].pop("7"))
    with pytest.raises(WeightedExtVerificationError, match="dependency_unverified"):
        verify_weighted_ext_run(bad, journal_root=jr, check_transaction=False)
