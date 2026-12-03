# Tests for recovering a verified regression upstream from published and journal copies
import json
import shutil
import sys
from pathlib import Path

import pytest

ML_DIR = Path(__file__).resolve().parents[2]
for path in (ML_DIR / "finalbuild", ML_DIR / "regression" / "v4", ML_DIR / "regression", ML_DIR / "shared"):
    sys.path.insert(0, str(path))

from recover_regression import prepare_regression_upstream
from reg_v4.verify_run import verify_run_structure


@pytest.fixture
def saved_run(tmp_path):
    source = ML_DIR / "classification" / "v2" / "tests" / "fixtures" / "upstream_regpin"
    run = tmp_path / "smoke_full"
    journal = tmp_path / "_journal"
    shutil.copytree(source / run.name, run)
    shutil.copytree(source / journal.name, journal)
    return run, journal


def attempt_file(journal, horizon, kind, phase, name):
    directory, = journal.iterdir()
    marker = json.loads((directory / f"h{horizon}.{kind}.json").read_bytes())
    return directory / f"h{horizon}" / phase / marker["attempt"] / name


def test_verified_upstream_uses_existing_paths(saved_run, tmp_path):
    run, journal = saved_run
    stage = tmp_path / "local"
    assert prepare_regression_upstream(run, journal, None, stage) == saved_run
    assert not stage.exists()


def test_recovers_disjoint_missing_files_from_published_and_pre_outcomes_copies(saved_run, tmp_path):
    run, journal = saved_run
    missing = "val_pred/h3/hgb_pure.parquet"
    h3_final = attempt_file(journal, 3, "done", "final", missing)
    h1_final = attempt_file(journal, 1, "done", "final", "h1_report.json")
    expected_h3 = (run / missing).read_bytes()
    expected_h1 = h1_final.read_bytes()

    (run / missing).unlink()
    h3_final.unlink()
    h1_final.unlink()

    local_run, local_journal = prepare_regression_upstream(run, journal, None, tmp_path / "local")
    assert verify_run_structure(local_run, journal_root=local_journal)["statuses"] == {1: "ok", 3: "ok", 14: "ok"}
    assert (local_run / missing).read_bytes() == expected_h3
    assert attempt_file(local_journal, 1, "done", "final", "h1_report.json").read_bytes() == expected_h1
    assert not (run / missing).exists()
    assert not h3_final.exists()
    assert not h1_final.exists()


def test_reports_file_when_no_replica_matches(saved_run, tmp_path):
    run, journal = saved_run
    name = "val_pred/h3/hgb_pure.parquet"
    (run / name).unlink()
    attempt_file(journal, 3, "outcomes_opened", "pre_outcomes", name).write_bytes(b"invalid")
    attempt_file(journal, 3, "done", "final", name).unlink()

    with pytest.raises(RuntimeError, match="checksum.*hgb_pure.parquet"):
        prepare_regression_upstream(run, journal, None, tmp_path / "local")


def test_requires_original_done_marker(saved_run, tmp_path):
    run, journal = saved_run
    directory, = journal.iterdir()
    marker = directory / "h3.done.json"
    marker.unlink()

    with pytest.raises(RuntimeError, match=r"h3\.done\.json"):
        prepare_regression_upstream(run, journal, None, tmp_path / "local")
    assert not marker.exists()
