# Tests for upstream pin files and journal audit checks for downstream families
from __future__ import annotations

import json
from pathlib import Path

import pytest

from family_common.upstream_pin import PinError, build_pin, canonical_pin_bytes, check_pin, pin_file_name, pin_sha256, write_pin
from reg_v4.journal import AuditRequired, Journal, horizon_files, make_identity
from test_v4_cli import _base_args, _patch, cli, synth_dir  # noqa: F401
from test_v4_verify_run import full_run  # noqa: F401

IDENT = make_identity(mode="official", config_sha256="c" * 64, dataset_name="ds_synth", dataset_content_sha256="d" * 64, lineage_aggregate_sha256="a" * 64, family="weighted_v2")


def _run_dir(tmp_path, h=1):
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt"):
        (run / f"h{h}_{name}.json").write_text("{}", encoding="utf-8")
    (run / f"h{h}_report.json").write_text("{}", encoding="utf-8")
    return run


def _pin(tag: str, h=1):
    return {"schema": "upstream-pin-1", "horizon": h, "roles": ["hgb_pure"], "files": {"run_manifest.json": tag * 64}, "receipts": {"validation": {}, "test": {}}}


def test_identity_has_no_upstream_key_and_pin_is_part_of_horizon_files(tmp_path):
    assert "upstream" not in json.dumps(IDENT).lower()
    run = _run_dir(tmp_path)
    write_pin(run, 1, _pin("a"))
    assert pin_file_name(1) in horizon_files(run, 1)


def test_same_pin_passes_before_and_after_marker_and_done(tmp_path):
    journal, run = Journal(tmp_path / "j", IDENT), _run_dir(tmp_path)
    pin = _pin("a")
    write_pin(run, 1, pin)
    assert check_pin(journal, 1, pin) == "none"
    journal.open_outcomes(run, 1)
    assert check_pin(journal, 1, pin) == "outcomes_opened"
    journal.complete(run, 1)
    assert check_pin(journal, 1, pin) == "done"
    marker = json.loads((journal.dir / "h1.outcomes_opened.json").read_text(encoding="utf-8"))
    assert marker["files"][pin_file_name(1)] == pin_sha256(pin)
    assert json.loads((journal.dir / "h1.done.json").read_text(encoding="utf-8"))["files"][pin_file_name(1)] == pin_sha256(pin)


def test_upstream_a_then_b_with_same_identity_is_audit_required_for_restore_and_for_opening(tmp_path):
    journal, run = Journal(tmp_path / "j", IDENT), _run_dir(tmp_path)
    pin_a, pin_b = _pin("a"), _pin("b")
    write_pin(run, 1, pin_a)
    journal.open_outcomes(run, 1)
    with pytest.raises(AuditRequired, match="provenance upstream khac"):
        check_pin(journal, 1, pin_b)
    journal.complete(run, 1)
    with pytest.raises(AuditRequired, match="provenance upstream khac"):
        check_pin(journal, 1, pin_b)
    assert check_pin(journal, 1, pin_a) == "done"


def test_before_marker_a_changed_upstream_is_allowed_to_retry_with_the_new_pin(tmp_path):
    journal, run = Journal(tmp_path / "j", IDENT), _run_dir(tmp_path)
    assert check_pin(journal, 1, _pin("a")) == "none" and check_pin(journal, 1, _pin("b")) == "none"
    write_pin(run, 1, _pin("b"))
    journal.open_outcomes(run, 1)
    assert check_pin(journal, 1, _pin("b")) == "outcomes_opened"


def test_marker_without_a_pin_entry_is_audit_required_not_filled_with_the_current_pin(tmp_path):
    journal, run = Journal(tmp_path / "j", IDENT), _run_dir(tmp_path)
    journal.open_outcomes(run, 1)
    with pytest.raises(AuditRequired, match="thieu pin upstream"):
        check_pin(journal, 1, _pin("a"))


def test_write_pin_is_exclusive_and_idempotent(tmp_path):
    run = _run_dir(tmp_path)
    path = write_pin(run, 1, _pin("a"))
    assert path.read_bytes() == canonical_pin_bytes(_pin("a")) and write_pin(run, 1, _pin("a")) == path
    with pytest.raises(PinError, match="khac"):
        write_pin(run, 1, _pin("b"))


def test_build_pin_from_a_real_run_reads_only_json_and_file_bytes(full_run, monkeypatch):  # noqa: F811
    import pandas as pd
    run, _ = full_run
    monkeypatch.setattr(pd, "read_parquet", lambda *a, **k: (_ for _ in ()).throw(AssertionError("khong duoc doc Parquet o giai doan cau truc")))
    pin = build_pin(run, 3, ["hgb_pure"])
    assert pin["roles"] == ["hgb_pure"] and set(pin["files"]) >= {"run_manifest.json", "hgb_pure_manifest.json", "comparator_snapshot.json"}
    assert pin["receipts"]["validation"]["hgb_pure"]["sha256"] and pin["receipts"]["test"]["hgb_pure"]["sha256"]
    with pytest.raises(PinError, match="khong co trong receipt"):
        build_pin(run, 3, ["ghost_role"])


from family_common.upstream_pin import guard_other_identities  # noqa: E402


def _opened(root, identity, h=1):
    j = Journal(root, identity)
    (j.dir / f"h{h}.outcomes_opened.json").write_text("{}", encoding="utf-8")
    return j


def test_guard_blocks_a_sibling_identity_of_the_same_scope_that_already_opened_the_horizon(tmp_path):
    root = tmp_path / "j"
    _opened(root, {**IDENT, "config_sha256": "e" * 64})
    mine = Journal(root, IDENT)
    with pytest.raises(AuditRequired, match="identity khac"):
        guard_other_identities(root, mine.identity, 1)
    guard_other_identities(root, mine.identity, 3)


def test_guard_ignores_unopened_siblings_other_scopes_own_identity_and_missing_root(tmp_path):
    root = tmp_path / "j"
    Journal(root, {**IDENT, "config_sha256": "e" * 64})
    _opened(root, {**IDENT, "family": "classification_v2"}, 1)
    _opened(root, {**IDENT, "mode": "smoke"}, 1)
    _opened(root, {**IDENT, "dataset_content_sha256": "9" * 64}, 1)
    _opened(root, IDENT, 1)
    guard_other_identities(root, IDENT, 1)
    guard_other_identities(tmp_path / "ghost", IDENT, 1)
    assert not (tmp_path / "ghost").exists()


def _marker(d: Path, name: str, h: int = 1) -> None:
    (d / f"h{h}.{name}.json").write_text("{}", encoding="utf-8")


@pytest.mark.parametrize("identity_text", [None, "null", "{}", "[1, 2]", "{khong phai json", json.dumps({"family": "weighted_v2"})])
@pytest.mark.parametrize("marker", ["outcomes_opened", "done"])
def test_a_marker_with_undeterminable_scope_is_an_audit_not_a_pass_or_a_typeerror(tmp_path, identity_text, marker):
    root = tmp_path / "j"
    j = Journal(root, {**IDENT, "config_sha256": "e" * 64})
    if identity_text is None:
        (j.dir / "identity.json").unlink()
    else:
        (j.dir / "identity.json").write_text(identity_text, encoding="utf-8")
    _marker(j.dir, marker)
    with pytest.raises(AuditRequired, match="pham vi"):
        guard_other_identities(root, IDENT, 1)


def test_done_alone_in_a_same_scope_sibling_is_an_audit_and_other_cases_stay_open(tmp_path):
    root = tmp_path / "j"
    same = Journal(root, {**IDENT, "config_sha256": "e" * 64, "lineage_aggregate_sha256": "b" * 64})
    _marker(same.dir, "done")
    with pytest.raises(AuditRequired, match="identity khac"):
        guard_other_identities(root, IDENT, 1)
    guard_other_identities(root, IDENT, 3)
    broken = Journal(root, {**IDENT, "config_sha256": "d" * 64})
    (broken.dir / "identity.json").write_text("null", encoding="utf-8")
    other_scope = Journal(root, {**IDENT, "dataset_content_sha256": "9" * 64})
    _marker(other_scope.dir, "outcomes_opened")
    same_dir_done = root / "no_such_horizon_marker"
    same_dir_done.mkdir()
    same.dir.joinpath("h1.done.json").unlink()
    guard_other_identities(root, IDENT, 1)


from family_common.upstream_pin import check_signed_upstream  # noqa: E402


def test_signed_upstream_check_fails_closed_when_lineage_or_manifest_is_not_an_object(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "run_manifest.json").write_text(json.dumps({"config_sha256": "c" * 64, "dataset": {"dataset_name": "d", "samples_content_sha256": "s" * 64}}), encoding="utf-8")
    (run / "LINEAGE.json").write_text("null", encoding="utf-8")
    nb = tmp_path / "NB.json"
    nb.write_text("{}", encoding="utf-8")
    import hashlib
    expected = {"notebook_manifest_sha256": hashlib.sha256(nb.read_bytes()).hexdigest(), "lineage_aggregate_sha256": "a" * 64, "config_sha256": "c" * 64}
    meta = {"dataset_name": "d", "samples_content_sha256": "s" * 64}
    with pytest.raises(PinError, match="LINEAGE|object"):
        check_signed_upstream(run, expected, meta, nb)
    (run / "LINEAGE.json").write_text(json.dumps({"aggregate_sha256": "a" * 64}), encoding="utf-8")
    check_signed_upstream(run, expected, meta, nb)
    with pytest.raises(PinError, match="NOTEBOOK_MANIFEST"):
        check_signed_upstream(run, expected, meta, None)


@pytest.mark.parametrize("field,value", [("dataset_name", None), ("mode", []), ("family", ""), ("dataset_content_sha256", 7), ("dataset_name", "ds_khac_hop_le")])
def test_scope_fields_must_be_nonempty_strings_and_the_directory_name_must_match_the_identity(tmp_path, field, value):
    root = tmp_path / "j"
    j = Journal(root, {**IDENT, "config_sha256": "e" * 64})
    _marker(j.dir, "outcomes_opened")
    data = json.loads((j.dir / "identity.json").read_text(encoding="utf-8"))
    data[field] = value
    (j.dir / "identity.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(AuditRequired, match="pham vi"):
        guard_other_identities(root, IDENT, 1)


def test_a_really_different_dataset_created_through_the_real_helper_still_passes(tmp_path):
    root = tmp_path / "j"
    other = Journal(root, {**IDENT, "dataset_name": "ds_khac", "dataset_content_sha256": "8" * 64})
    _marker(other.dir, "outcomes_opened")
    _marker(other.dir, "done")
    guard_other_identities(root, IDENT, 1)


@pytest.mark.parametrize("field,value", [("dataset_name", None), ("dataset_content_sha256", None), ("mode", ""), ("family", None)])
def test_a_journal_created_for_an_identity_with_unset_scope_fields_is_undeterminable_not_a_different_scope(tmp_path, field, value):
    root = tmp_path / "j"
    j = Journal(root, {**IDENT, "config_sha256": "e" * 64, field: value})
    _marker(j.dir, "outcomes_opened")
    with pytest.raises(AuditRequired, match="pham vi"):
        guard_other_identities(root, IDENT, 1)
