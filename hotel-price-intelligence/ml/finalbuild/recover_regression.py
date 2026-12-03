"""Read and, when possible, reconstruct a verified Regression upstream in local storage."""

import json
import re
import shutil
from pathlib import Path, PurePosixPath


def _relative_path(root, name):
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or name != path.as_posix()
        or ".." in path.parts
        or "\\" in name
        or ":" in name
    ):
        raise ValueError(f"Đường dẫn trong manifest không hợp lệ: {name}")
    candidate = root.joinpath(*path.parts)
    candidate.resolve().relative_to(root.resolve())
    return candidate


def _copy_matching(name, sha256, roots, target):
    from training.provenance import file_sha256

    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError(f"Checksum trong manifest không hợp lệ: {name}")
    destination = _relative_path(target, name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    for root in roots:
        candidate = _relative_path(root, name)
        try:
            shutil.copyfile(candidate, destination)
        except OSError:
            continue
        if file_sha256(destination) == sha256:
            return
    raise FileNotFoundError(f"Thiếu bản sao khớp checksum của {name}.")


def _marker_attempts(journal, horizons):
    from reg_v4.journal import JournalError

    attempts = {}
    for horizon in horizons:
        kinds = [("done", "final")]
        if journal._marker(horizon, "outcomes_opened").exists():
            kinds.append(("outcomes_opened", "pre_outcomes"))
        for kind, phase in kinds:
            marker_path = journal._marker(horizon, kind)
            try:
                marker = journal._read_marker(horizon, kind)
            except JournalError as exc:
                raise JournalError(f"{marker_path}: {exc}") from exc
            attempt_id = marker["attempt"]
            files = marker["files"]
            if not isinstance(attempt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt_id):
                raise ValueError(f"Attempt ID không hợp lệ trong {marker_path}.")
            if not isinstance(files, dict) or not files:
                raise ValueError(f"Thiếu danh sách tệp trong {marker_path}.")
            attempt = journal.dir / f"h{horizon}" / phase / attempt_id
            attempts[attempt] = (marker_path, files)
    return attempts


def _restore_locally(run, journal_root, destination):
    from reg_v4.journal import Journal, JournalError
    from reg_v4.verify_run import _expected_journal_identity

    manifest_path = run / "run_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    problems = []
    identity = _expected_journal_identity(manifest, run, problems)
    if identity is None:
        raise JournalError("; ".join(problems))
    journal = Journal(journal_root, identity, readonly=True)
    expected = manifest["outputs"]
    if not isinstance(expected, dict) or not expected:
        raise ValueError(f"Thiếu danh sách kết quả trong {manifest_path}.")
    attempts = _marker_attempts(journal, [int(h) for h in manifest["expected_horizons"]])

    recovered_run = destination / run.name
    recovered_journal = destination / "_journal"
    journal_dir = recovered_journal / journal.dir.name
    journal_dir.mkdir(parents=True)
    recovered_run.mkdir()
    shutil.copyfile(manifest_path, recovered_run / manifest_path.name)
    shutil.copyfile(journal.dir / "identity.json", journal_dir / "identity.json")

    for name, digest in expected.items():
        replicas = [path for path, (_, files) in attempts.items() if files.get(name) == digest]
        _copy_matching(name, digest, [run, *replicas], recovered_run)

    for original, (marker, files) in attempts.items():
        stage = journal_dir / original.relative_to(journal.dir)
        shutil.copyfile(marker, journal_dir / marker.name)
        for name, digest in files.items():
            siblings = [path for path, (_, members) in attempts.items() if path != original and members.get(name) == digest]
            _copy_matching(name, digest, [recovered_run, original, *siblings], stage)
    return recovered_run, recovered_journal


def prepare_regression_upstream(run, journal_root, notebook_manifest, destination):
    from reg_v4.journal import JournalError
    from reg_v4.verify_run import RunVerificationError, verify_run_structure

    try:
        verify_run_structure(run, notebook_manifest=notebook_manifest, journal_root=journal_root)
        return run, journal_root
    except (RunVerificationError, OSError) as original:
        print(f"Bản Regression trên Drive chưa qua xác minh ({run}). Đang tìm bản sao hợp lệ…", flush=True)
        try:
            local_run, local_journal = _restore_locally(run, journal_root, destination)
            verify_run_structure(local_run, notebook_manifest=notebook_manifest, journal_root=local_journal)
        except (RunVerificationError, JournalError, OSError, ValueError, TypeError, KeyError) as exc:
            raise RuntimeError(
                f"Chưa khôi phục được Regression từ {run} và {journal_root}. "
                f"Chi tiết: {exc}. Giữ lại kết quả và journal để kiểm tra bản gốc."
            ) from original
        print("Đã xác minh bản sao Regression được khôi phục trong phiên Colab.", flush=True)
        return local_run, local_journal
