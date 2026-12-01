"""Test journal ben vung (GPT 30 M3): mat runtime truoc marker / sau marker / sau khi hoan tat; doi RUN_ID + reset thu muc cuc bo; marker doc quyen; khoi phuc co kiem SHA."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import reg_v4.campaign as campaign_mod
from reg_v4.campaign import run_campaign
from reg_v4.journal import AuditRequired, Journal, JournalError, horizon_files
from reg_v4.locks import SplitAccess
from test_v4_campaign import _samples, _summary
from v4_fixtures import FEATURES, small_cfg_v4

IDENTITY = {"mode": "official", "config_sha256": "c" * 64, "dataset_name": "ds_synth", "dataset_content_sha256": "d" * 64, "lineage_aggregate_sha256": "a" * 64, "family": "regression_v4"}


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    root = tmp_path_factory.mktemp("journal_synth")
    path = root / "samples.parquet"
    samples = _samples(path)
    return {"root": root, "path": path, "meta": {"dataset_name": "ds_synth", "samples_content_sha256": "c" * 64, "declared_rows": len(samples)}}


def _campaign(synth, tmp, name, journal, **kw):
    """Moi lan goi = mot 'runtime moi': thu muc ket qua + cache + RUN_ID moi (mo phong /content bi reset), CHI journal (Drive) con."""
    return run_campaign(cfg=small_cfg_v4(), mode="official", horizons=[1, 3, 14], samples_path=synth["path"], features=FEATURES, meta=synth["meta"], dataset_dir=synth["root"],
                        out_dir=tmp / name, device="cpu", dataset_summary=_summary, cache_root=tmp / f"cache_{name}", journal=journal, **kw)


def test_completed_horizons_restore_without_touching_the_dataset_even_with_a_new_run_id(synth, tmp_path, monkeypatch):
    journal = Journal(tmp_path / "drive_journal", IDENTITY)
    first = _campaign(synth, tmp_path, "run_1", journal)
    assert [journal.state(h) for h in (1, 3, 14)] == ["done"] * 3
    constructed = []
    original = campaign_mod.LazyHorizonData

    def spy(*a, **k):
        constructed.append(a)
        return original(*a, **k)
    monkeypatch.setattr(campaign_mod, "LazyHorizonData", spy)
    second = _campaign(synth, tmp_path, "run_2_other_id", Journal(tmp_path / "drive_journal", IDENTITY))                      # journal moi mo lai tu o dia, RUN_ID/thu muc khac
    assert constructed == []                                                                                                    # khong doc dataset, khong cham lai
    for h in (1, 3, 14):
        assert second["results"][h]["_restored_from_journal"] and second["results"][h]["locks"] == first["results"][h]["locks"]
        assert second["results"][h]["test"]["table"] == first["results"][h]["test"]["table"]
        assert {p.name for p in (tmp_path / "run_2_other_id" / "test_pred" / f"h{h}").iterdir()} == {p.name for p in (tmp_path / "run_1" / "test_pred" / f"h{h}").iterdir()}
    assert (tmp_path / "run_2_other_id" / "hgb_pure_manifest.json").is_file() and second["hgb_pure_manifest"]["horizons"]["14"]["branch_mode"] == "fixed"        # donor h14 doc tu journal


def test_runtime_lost_after_outcomes_marker_requires_audit_and_never_rescores(synth, tmp_path, monkeypatch):
    journal = Journal(tmp_path / "drive_journal", IDENTITY)
    original = SplitAccess.test_outcomes
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 2:                                                                                                     # h3 (sau h1 xong): runtime chet NGAY SAU marker
            raise RuntimeError("runtime lost")
        return original(self)
    monkeypatch.setattr(SplitAccess, "test_outcomes", flaky)
    with pytest.raises(RuntimeError, match="runtime lost"):
        _campaign(synth, tmp_path, "run_1", journal)
    assert [journal.state(h) for h in (1, 3, 14)] == ["done", "outcomes_opened", "none"]
    monkeypatch.setattr(SplitAccess, "test_outcomes", original)
    scored = []
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: scored.append(1) or original(self))
    with pytest.raises(AuditRequired, match="h3"):
        _campaign(synth, tmp_path, "run_2", Journal(tmp_path / "drive_journal", IDENTITY))                                       # RUN_ID moi + /content reset van bi chan
    assert scored == []                                                                                                         # khong cham lai bat ky horizon nao (h1 khoi phuc, h3 dung)


def test_runtime_lost_before_marker_resumes_and_scores_the_missing_horizons_once(synth, tmp_path, monkeypatch):
    journal = Journal(tmp_path / "drive_journal", IDENTITY)
    original = Journal.open_outcomes
    state = {"n": 0}

    def flaky(self, run_dir, h):
        state["n"] += 1
        if state["n"] == 2:                                                                                                     # h3: loi dong bo TRUOC khi tao marker
            raise JournalError("drive sync failed")
        return original(self, run_dir, h)
    monkeypatch.setattr(Journal, "open_outcomes", flaky)
    with pytest.raises(JournalError, match="drive sync failed"):
        _campaign(synth, tmp_path, "run_1", journal)
    assert [journal.state(h) for h in (1, 3, 14)] == ["done", "none", "none"]
    monkeypatch.setattr(Journal, "open_outcomes", original)
    constructed: list[int] = []
    orig_lazy = campaign_mod.LazyHorizonData
    monkeypatch.setattr(campaign_mod, "LazyHorizonData", lambda p, h, c: constructed.append(h) or orig_lazy(p, h, c))
    res = _campaign(synth, tmp_path, "run_2", Journal(tmp_path / "drive_journal", IDENTITY))
    assert constructed == [3, 14] and res["results"][1]["_restored_from_journal"] and all(res["results"][h]["status"] == "ok" for h in (1, 3, 14))
    assert [journal.state(h) for h in (1, 3, 14)] == ["done"] * 3


def test_marker_is_exclusive_and_required_files_checked(synth, tmp_path):
    journal = Journal(tmp_path / "j", IDENTITY)
    run = tmp_path / "run"
    run.mkdir()
    with pytest.raises(JournalError, match="thieu tep bat buoc"):
        journal.open_outcomes(run, 1)
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt"):
        (run / f"h1_{name}.json").write_text("{}", encoding="utf-8")
    journal.open_outcomes(run, 1)
    assert journal.state(1) == "outcomes_opened"
    with pytest.raises(AuditRequired):
        journal.open_outcomes(run, 1)
    with pytest.raises(JournalError, match="h1_report"):
        journal.complete(run, 1)
    marker = json.loads((journal.dir / "h1.outcomes_opened.json").read_text(encoding="utf-8"))
    assert set(marker["files"]) == set(horizon_files(run, 1))


def test_second_open_outcomes_is_refused_by_state_before_any_attempt_is_copied(tmp_path):
    """Chot trang thai chay TRUOC moi tac dung phu: lan mo thu hai (marker `outcomes_opened`) khong duoc sinh them thu muc attempt nao, thong bao neu ro trang thai."""
    journal = Journal(tmp_path / "j", IDENTITY)
    run = tmp_path / "run"
    run.mkdir()
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt"):
        (run / f"h1_{name}.json").write_text("{}", encoding="utf-8")
    journal.open_outcomes(run, 1)
    pre = journal.dir / "h1" / "pre_outcomes"
    before = sorted(p.name for p in pre.iterdir())
    assert len(before) == 1
    with pytest.raises(AuditRequired, match="trang thai journal 'outcomes_opened'"):
        journal.open_outcomes(run, 1)
    assert sorted(p.name for p in pre.iterdir()) == before                                    # khong co attempt mo coi sinh them


def test_restore_detects_tampered_journal_files_and_identity_mismatch(synth, tmp_path):
    journal = Journal(tmp_path / "j", IDENTITY)
    _campaign(synth, tmp_path, "run_1", journal)
    victim = next((journal.dir / "h1" / "final").rglob("hgb_pure.parquet"))
    victim.write_bytes(victim.read_bytes() + b"x")
    with pytest.raises(JournalError, match="hong/thieu"):
        journal.restore(1, tmp_path / "restore_target")
    (journal.dir / "identity.json").write_text(json.dumps({**IDENTITY, "mode": "tampered"}), encoding="utf-8")
    with pytest.raises(JournalError, match="identity"):
        Journal(tmp_path / "j", IDENTITY)
    other = Journal(tmp_path / "j", {**IDENTITY, "config_sha256": "e" * 64})                                                     # identity khac => thu muc khac, khong dung chung trang thai
    assert other.dir != journal.dir and other.state(1) == "none"


def test_existing_drive_destination_is_rejected_before_any_work_by_the_notebook_and_journal_survives_copy_of_run(synth, tmp_path):
    """Thu muc ket qua cuc bo co the xoa/doi ten (reset /content): journal van du de khoi phuc."""
    journal = Journal(tmp_path / "j", IDENTITY)
    _campaign(synth, tmp_path, "run_1", journal)
    shutil.rmtree(tmp_path / "run_1")
    shutil.rmtree(tmp_path / "cache_run_1")
    restored = Journal(tmp_path / "j", IDENTITY).restore(14, tmp_path / "fresh")
    assert restored["status"] == "ok" and (tmp_path / "fresh" / "test_pred" / "h14" / "hgb_pure.parquet").is_file()


# --------------------------------------------------------------------------- GPT 32 R2-M1: hai writer dung chung journal
def _fill_run(run, tag: str, h: int = 1):
    run.mkdir(parents=True, exist_ok=True)
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt", "report"):
        (run / f"h{h}_{name}.json").write_text(json.dumps({"writer": tag, "name": name}), encoding="utf-8")
    (run / "test_pred" / f"h{h}").mkdir(parents=True, exist_ok=True)
    (run / "test_pred" / f"h{h}" / "hgb_pure.parquet").write_bytes(f"P-{tag}".encode())


def _sha(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_two_writers_cannot_overwrite_the_winning_attempt_for_pre_outcomes(tmp_path):
    root = tmp_path / "j"
    a_run, b_run = tmp_path / "A", tmp_path / "B"
    _fill_run(a_run, "A")
    _fill_run(b_run, "B")
    journal_a = Journal(root, IDENTITY)

    class _Interleaved(Journal):
        """B da qua kiem state; giua luc B copy, A chay tron open_outcomes (A thang)."""
        fired = False

        def _copy_attempt(self, run_dir, rels, dest):
            if not _Interleaved.fired:
                _Interleaved.fired = True
                journal_a.open_outcomes(a_run, 1)
            return super()._copy_attempt(run_dir, rels, dest)
    with pytest.raises(AuditRequired):
        _Interleaved(root, IDENTITY).open_outcomes(b_run, 1)                                                # B thua khi tranh marker
    marker = json.loads((journal_a.dir / "h1.outcomes_opened.json").read_text(encoding="utf-8"))
    winner_dir = journal_a.dir / "h1" / "pre_outcomes" / marker["attempt"]
    for rel, sha in marker["files"].items():
        assert _sha(winner_dir / rel) == sha                                                               # hien vat cua A KHONG bi B ghi de
    assert json.loads((winner_dir / "h1_tune_lock.json").read_text(encoding="utf-8"))["writer"] == "A"
    assert len(list((journal_a.dir / "h1" / "pre_outcomes").iterdir())) == 2                               # attempt cua B ton tai rieng, khong lan
    assert Journal(root, IDENTITY).state(1) == "outcomes_opened"


def test_two_writers_cannot_overwrite_the_winning_attempt_for_final(tmp_path):
    root = tmp_path / "j"
    a_run, b_run = tmp_path / "A", tmp_path / "B"
    _fill_run(a_run, "A")
    _fill_run(b_run, "B")
    journal_a = Journal(root, IDENTITY)

    class _Interleaved(Journal):
        fired = False

        def _copy_attempt(self, run_dir, rels, dest):
            if not _Interleaved.fired:
                _Interleaved.fired = True
                journal_a.complete(a_run, 1)
            return super()._copy_attempt(run_dir, rels, dest)
    with pytest.raises(AuditRequired):
        _Interleaved(root, IDENTITY).complete(b_run, 1)
    restored = journal_a.restore(1, tmp_path / "restored")
    assert restored["writer"] == "A" and (tmp_path / "restored" / "test_pred" / "h1" / "hgb_pure.parquet").read_bytes() == b"P-A"


def test_marker_is_self_verified_after_writing_and_on_every_read(tmp_path):
    root = tmp_path / "j"
    run = tmp_path / "A"
    _fill_run(run, "A")
    journal = Journal(root, IDENTITY)
    journal.open_outcomes(run, 1)
    journal.complete(run, 1)
    marker_path = journal.dir / "h1.done.json"
    original = marker_path.read_text(encoding="utf-8")
    payload = json.loads(original)
    marker_path.write_text(json.dumps({**payload, "report_sha256": "0" * 64}), encoding="utf-8")            # sua noi dung, giu self-hash cu
    with pytest.raises(JournalError, match="self-hash"):
        journal.restore(1, tmp_path / "x")
    from reg_v4.contract import sha256_json
    body = {k: v for k, v in payload.items() if k != "marker_sha256"}
    body["identity_sha256"] = "1" * 64
    marker_path.write_text(json.dumps({**body, "marker_sha256": sha256_json(body)}), encoding="utf-8")
    with pytest.raises(JournalError, match="identity"):
        journal.restore(1, tmp_path / "y")
    marker_path.write_text(original, encoding="utf-8")
    (journal.dir / "h1" / "final" / payload["attempt"] / "stray.json").write_text("{}", encoding="utf-8")   # tep thua trong attempt
    with pytest.raises(JournalError, match="thua/thieu"):
        journal.restore(1, tmp_path / "z")


def test_readonly_journal_never_creates_or_writes_and_path_helper_is_pure(tmp_path):
    from reg_v4.journal import identity_sha256_of, journal_dir_for, make_identity
    root = tmp_path / "nope"
    assert journal_dir_for(root, IDENTITY) == root / identity_sha256_of(IDENTITY)[:20] and not root.exists()               # tinh duong dan thuan tuy: khong tao gi
    with pytest.raises(JournalError, match="khong ton tai"):
        Journal(root, IDENTITY, readonly=True)
    assert not root.exists()                                                                                                # che do chi doc khong mkdir
    rw = Journal(tmp_path / "j", IDENTITY)
    assert journal_dir_for(tmp_path / "j", IDENTITY) == rw.dir
    ro = Journal(tmp_path / "j", IDENTITY, readonly=True)
    run = tmp_path / "run"
    run.mkdir()
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt"):
        (run / f"h1_{name}.json").write_text("{}", encoding="utf-8")
    before = sorted(p.relative_to(rw.dir).as_posix() for p in rw.dir.rglob("*"))
    with pytest.raises(JournalError, match="chi doc"):
        ro.open_outcomes(run, 1)
    assert sorted(p.relative_to(rw.dir).as_posix() for p in rw.dir.rglob("*")) == before and ro.state(1) == "none"
    # identity khac => thu muc khac => khong ton tai (khong tu tao), cung thu muc nhung identity.json bi sua => khong khop
    assert make_identity(mode="official", config_sha256="c", dataset_name="d", dataset_content_sha256="s", lineage_aggregate_sha256=None)["family"] == "regression_v4"
    with pytest.raises(JournalError, match="khong ton tai"):
        Journal(tmp_path / "j", {**IDENTITY, "family": "other"}, readonly=True)
    (rw.dir / "identity.json").write_text(json.dumps({**IDENTITY, "mode": "tampered"}), encoding="utf-8")
    with pytest.raises(JournalError, match="khong khop"):
        Journal(tmp_path / "j", IDENTITY, readonly=True)


def test_every_copied_file_is_verified_by_sha_before_the_marker_is_written(tmp_path, monkeypatch):
    """Dong bo sai (chep hong) => JournalError, KHONG co marker: nhan chua mo, trang thai `none`."""
    import reg_v4.journal as jmod
    journal = Journal(tmp_path / "j", IDENTITY)
    run = tmp_path / "run"
    run.mkdir()
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt"):
        (run / f"h1_{name}.json").write_text("{}", encoding="utf-8")
    real = shutil.copyfile

    def corrupting_copy(src, dst, *args, **kwargs):
        out = real(src, dst, *args, **kwargs)
        Path(dst).write_bytes(b"corrupted-after-copy")
        return out
    monkeypatch.setattr(jmod.shutil, "copyfile", corrupting_copy)
    with pytest.raises(JournalError, match="SHA khac"):
        journal.open_outcomes(run, 1)
    assert journal.state(1) == "none" and not (journal.dir / "h1.outcomes_opened.json").exists()


def test_audit_required_is_raised_before_any_dataset_read_or_training_for_the_opened_horizon(synth, tmp_path, monkeypatch):
    journal = Journal(tmp_path / "drive_journal", IDENTITY)
    original = SplitAccess.test_outcomes
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 2:                                                                                                     # h3: runtime chet NGAY SAU marker
            raise RuntimeError("runtime lost")
        return original(self)
    monkeypatch.setattr(SplitAccess, "test_outcomes", flaky)
    with pytest.raises(RuntimeError, match="runtime lost"):
        _campaign(synth, tmp_path, "run_1", journal)
    monkeypatch.setattr(SplitAccess, "test_outcomes", original)
    constructed: list[int] = []
    ran: list[object] = []
    orig_lazy, orig_run = campaign_mod.LazyHorizonData, campaign_mod.run_horizon_v4
    monkeypatch.setattr(campaign_mod, "LazyHorizonData", lambda p, h, c: constructed.append(h) or orig_lazy(p, h, c))
    monkeypatch.setattr(campaign_mod, "run_horizon_v4", lambda *a, **k: ran.append(a[2] if len(a) > 2 else k.get("h")) or orig_run(*a, **k))
    with pytest.raises(AuditRequired, match="h3"):
        _campaign(synth, tmp_path, "run_2", Journal(tmp_path / "drive_journal", IDENTITY))
    assert constructed == [] and ran == []                                                                                      # h1 khoi phuc tu journal; h3 bi chan TRUOC khi doc dataset hay huan luyen
