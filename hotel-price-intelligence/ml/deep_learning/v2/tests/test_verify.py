"""Verifier run DL v2: run hop le qua, xac minh khong ghi gi; sua pin/receipt/du doan/khoa/checkpoint/journal => bi bat."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from dl_v2.verify_run import DLVerificationError, verify_dl_run
from test_cli import _args, cfg_file, dcli, ds_dir, reg_cfg_file  # noqa: F401  (fixtures + helper)


def _make(dcli, ds_dir, cfg_file, tmp_path, rid="smoke_v1"):                                                   # noqa: F811
    jr = tmp_path / "vjr"
    rc = dcli.main(_args(ds_dir, tmp_path, cfg_file, rid, jr, "--horizons", "1"))
    assert rc in (0, 1)
    return tmp_path / "dout" / "ds_synth" / rid, jr


def _edit(path: Path, fn):
    d = json.loads(path.read_text(encoding="utf-8"))
    fn(d)
    path.write_text(json.dumps(d), encoding="utf-8")


def test_valid_run_verifies_and_verification_writes_nothing(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path):             # noqa: F811
    run, jr = _make(dcli, ds_dir, cfg_file, tmp_path)
    before_j = sorted(p.relative_to(jr).as_posix() for p in jr.rglob("*"))
    before_r = sorted(p.relative_to(run).as_posix() for p in run.rglob("*"))
    out = verify_dl_run(run, journal_root=jr)
    assert out["verified"] and out["statuses"] == {1: "ok"} and out["test_opened_horizons"] == [1]
    assert sorted(p.relative_to(jr).as_posix() for p in jr.rglob("*")) == before_j and sorted(p.relative_to(run).as_posix() for p in run.rglob("*")) == before_r
    with pytest.raises(DLVerificationError, match="journal"):
        verify_dl_run(run, journal_root=tmp_path / "ghost")
    assert not (tmp_path / "ghost").exists()


def test_tampered_pin_receipt_prediction_locks_checkpoint_or_claim_are_rejected(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path):             # noqa: F811
    run, jr = _make(dcli, ds_dir, cfg_file, tmp_path)
    first_ckpt = next((run / "units").rglob("weights.pt"))
    for name, mut, token in (
            ("pin", lambda r: _edit(r / "h1_upstream_pin.json", lambda d: d.__setitem__("roles", ["other"])), "pin upstream"),
            ("val_receipt", lambda r: _edit(r / "h1_val_pred_receipt.json", lambda d: d["roles"][0].__setitem__("sha256", "0" * 64)), "receipt validation|SHA"),
            ("pred_file", lambda r: next((r / "test_pred" / "h1").glob("*.parquet")).write_bytes(b"x"), "tep du doan"),
            ("eval_lock", lambda r: _edit(r / "h1_eval_lock.json", lambda d: d.__setitem__("nominee", "khac")), "SHA eval_lock|test-lock|chuoi"),
            ("extra_pred", lambda r: (r / "test_pred" / "h1" / "stray.parquet").write_bytes(b"x"), "tep thua"),
            ("checkpoint", lambda r: next((r / "units").rglob("weights.pt")).write_bytes(b"x"), "checkpoint"),
            ("claim_ready", lambda r: _edit(r / "h1_report.json", lambda d: d["claims"].__setitem__("claim_ready", True)), "claim_ready|SHA")):
        bad = tmp_path / ("bad_" + name)
        shutil.copytree(run, bad)
        mut(bad)
        with pytest.raises(DLVerificationError, match=token):
            verify_dl_run(bad, journal_root=jr, check_transaction=False)
    assert first_ckpt.is_file()


def test_h14_donor_must_equal_the_h3_nominee_and_the_h3_tune_lock_sha(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path):             # noqa: F811
    jr = tmp_path / "vjr3"
    rc = dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_v3", jr, "--horizons", "3,14"))
    assert rc in (0, 1)
    run = tmp_path / "dout" / "ds_synth" / "smoke_v3"
    assert verify_dl_run(run, journal_root=jr)["statuses"] == {3: "ok", 14: "ok"}
    t14 = json.loads((run / "h14_tune_lock.json").read_text(encoding="utf-8"))
    assert t14["donor"]["source_tune_lock_sha256"] and t14["donor"]["candidate"] == json.loads((run / "h3_tune_lock.json").read_text(encoding="utf-8"))["nominee"]["candidate"]
    bad = tmp_path / "bad_donor"
    shutil.copytree(run, bad)
    _edit(bad / "h14_tune_lock.json", lambda d: d["donor"].__setitem__("candidate", "mlp_static-S-e1"))
    with pytest.raises(DLVerificationError, match="donor|SHA tune_lock"):
        verify_dl_run(bad, journal_root=jr, check_transaction=False)
    _rehash_chain(bad, 14)                                                                                                         # doi donor NHUNG chuoi khoa/SHA van tu nhat quan => chi con kiem donor bat duoc
    with pytest.raises(DLVerificationError) as exc:
        verify_dl_run(bad, check_transaction=False)
    assert "donor" in str(exc.value) and "SHA tune_lock" not in str(exc.value)
    el = json.loads((run / "h3_eval_lock.json").read_text(encoding="utf-8"))
    assert el["comparators"] == {"confirm": "hgb_pure", "reference": "champion_A", "baseline": "persistence", "upstream_roles_pinned": []}          # upstream khong co trong smoke nay


def _rehash_chain(run: Path, h: int) -> None:
    """Sau khi sua tune-lock: tinh lai SHA cua chuoi tune -> eval -> test-lock -> receipt va cap nhat tham chieu (de test kiem tra RIENG mot quy tac)."""
    import hashlib

    def sha(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    st = sha(run / f"h{h}_tune_lock.json")
    _edit(run / f"h{h}_eval_lock.json", lambda d: d.__setitem__("tune_lock_sha256", st))
    se = sha(run / f"h{h}_eval_lock.json")
    _edit(run / f"h{h}_test_lock.json", lambda d: (d.__setitem__("tune_lock_sha256", st), d.__setitem__("eval_lock_sha256", se)))
    sx = sha(run / f"h{h}_test_lock.json")
    _edit(run / f"h{h}_test_pred_receipt.json", lambda d: d.__setitem__("test_lock_sha256", sx))
    sr = sha(run / f"h{h}_test_pred_receipt.json")
    _edit(run / f"h{h}_report.json", lambda d: (d["locks"].update(tune_lock=st, eval_lock=se, test_lock=sx), d.__setitem__("test_pred_receipt_sha256", sr)))
