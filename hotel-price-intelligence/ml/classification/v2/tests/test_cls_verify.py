"""Verifier run classification v2: run hop le (h1,h3,h14, journal) qua va KHONG ghi gi; sua pin/receipt/artifact/khoa/journal/vai tro FIXED => bi bat."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pandas as pd
import pytest

from cls_v2.verify_run import ClassificationVerificationError, verify_classification_run
from test_cls_cli import _args, ccli, synth_dir  # noqa: F401  (fixtures + helper)
from test_v4_cli import cli  # noqa: F401
from test_v4_verify_run import full_run  # noqa: F401


@pytest.fixture()
def made(ccli, full_run, synth_dir, tmp_path):                                                           # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_v1", jr)) == 0
    return tmp_path / "cout" / "ds_synth" / "smoke_v1", jr


def _edit(path: Path, fn):
    d = json.loads(path.read_text(encoding="utf-8"))
    fn(d)
    path.write_text(json.dumps(d), encoding="utf-8")


def test_valid_run_verifies_and_the_verifier_writes_nothing(made):
    run, jr = made
    before = sorted(p.relative_to(jr).as_posix() for p in jr.rglob("*"))
    out = verify_classification_run(run, journal_root=jr)
    assert out["verified"] and out["statuses"] == {1: "ok", 3: "ok", 14: "ok"} and out["test_opened_horizons"] == [1, 3, 14] and out["claim_levels"][14] == "fixed_not_tuned"
    assert sorted(p.relative_to(jr).as_posix() for p in jr.rglob("*")) == before
    with pytest.raises(ClassificationVerificationError, match="journal"):
        verify_classification_run(run, journal_root=run.parent / "ghost")
    assert not (run.parent / "ghost").exists()


def test_each_tamper_is_reported_with_its_own_message(made, tmp_path):
    run, jr = made
    cases = (("pin", lambda r: _edit(r / "h1_upstream_pin.json", lambda d: d.__setitem__("roles", ["x"])), "pin upstream khac"),
             ("val_receipt", lambda r: _edit(r / "h1_val_pred_receipt.json", lambda d: d["roles"][0].__setitem__("sha256", "0" * 64)), "receipt validation|SHA"),
             ("test_file", lambda r: next((r / "test_pred" / "h1").glob("*.parquet")).write_bytes(b"x"), "artifact"),
             ("stray", lambda r: (r / "test_pred" / "h1" / "stray.parquet").write_bytes(b"x"), "tep thua"),
             ("eval_lock", lambda r: _edit(r / "h1_eval_lock.json", lambda d: d.__setitem__("champion", "ghost")), "SHA eval_lock|ban ghi khoa|allowlist"),
             ("fixed_role", lambda r: _edit(r / "h14_test_lock.json", lambda d: d.__setitem__("roles", ["other"])), "SHA test_lock|FIXED|vai tro"),
             ("opened_marker_pin", lambda r: _edit(r / "h1_upstream_pin.json", lambda d: d.__setitem__("roles", ["y"])), "marker outcomes_opened khong ghim dung"))
    for name, mut, token in cases:
        bad = tmp_path / ("bad_" + name)
        shutil.copytree(run, bad)
        mut(bad)
        with pytest.raises(ClassificationVerificationError, match=token):
            verify_classification_run(bad, journal_root=jr, check_transaction=False)


def test_prediction_class_not_matching_argmax_is_rejected(made, tmp_path):
    run, jr = made
    bad = tmp_path / "bad_argmax"
    shutil.copytree(run, bad)
    f = next((bad / "test_pred" / "h3").glob("*.parquet"))
    frame = pd.read_parquet(f)
    frame["pred_class"] = (frame["pred_class"] + 1) % 3
    frame.to_parquet(f, index=False)
    import hashlib
    rec_path = bad / "h3_test_pred_receipt.json"
    _edit(rec_path, lambda d: [e.__setitem__("sha256", hashlib.sha256(f.read_bytes()).hexdigest()) for e in d["roles"] if e["file"] == f.name])
    with pytest.raises(ClassificationVerificationError, match="argmax"):
        verify_classification_run(bad, check_transaction=False)
