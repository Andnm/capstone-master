"""Chay goi Phase D trong Colab (tep o goc ZIP).

Doc `<capstone>/Datasets/ds_20261201_off2/`, luot `<capstone>/FinalBuild/Regression/run_1/` va (neu co) `run_1_h7/` (chi doc, chep ve may; khong chep tep TEST),
chay `pkg/scripts/run_phase_d.py`, kiem lai tu tep roi xuat vao `<capstone>/PhaseD/<run_id>/`. Loi duoc luu vao `<capstone>/PhaseD/_failed/`.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

FOLDER = "PhaseD"
DATASET = "ds_20261201_off2"
UPSTREAM_CANDIDATES = (("FinalBuild", "Regression", "run_1"), ("Regression", "run_1"))
RESEARCH_CANDIDATES = (("FinalBuild", "Regression", "run_1_h7"), ("Regression", "run_1_h7"))


def find_run(capstone: Path, candidates: tuple) -> Path | None:
    for parts in candidates:
        path = capstone.joinpath(*parts)
        if (path / "run_manifest.json").is_file():
            return path
    return None


def find_upstream(capstone: Path) -> Path:
    found = find_run(capstone, UPSTREAM_CANDIDATES)
    if found is None:
        raise FileNotFoundError("Không thấy lượt Regression run_1 trên Drive: " + " hoặc ".join(str(capstone.joinpath(*p)) for p in UPSTREAM_CANDIDATES))
    return found


def copy_upstream(source: Path, target: Path) -> Path:
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("test_pred", "*test_lock*", "*test_pred*"))
    return target


def run_logged(command: list[str], log_path: Path) -> int:
    with log_path.open("a", encoding="utf-8") as log, subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                                                      encoding="utf-8", errors="replace", bufsize=1) as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
        return process.wait()


def package_verifier(bundle: Path) -> Callable[..., dict]:
    pkg = bundle / "pkg"
    sys.path.insert(0, str(pkg))
    from diag_d1 import pins  # noqa: PLC0415
    from diag_d1.upstream import Upstream  # noqa: PLC0415
    from diag_d1.verify_run import verify_phase_d  # noqa: PLC0415
    from reg_v4.contract import load_config_v4  # noqa: PLC0415

    lineage = json.loads((pkg / "diag_lineage.json").read_text(encoding="utf-8"))

    def verify(run: Path, upstream: Path, research: Path | None, samples: Path, *, reload_bundles: bool = False) -> dict:
        manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
        completed = any(item.get("status") == "completed" for item in manifest.get("research", {}).values())
        research_upstream = Upstream(research, expected=pins.UPSTREAM_RESEARCH, mode=pins.RESEARCH_MODE) if completed and research is not None else None
        # reload_bundles chi duoc bat cho dau ra cuc bo ma chinh tien trinh nay vua sinh; ket qua nam tren Drive chi duoc kiem SHA/cong, khong nap mo hinh
        result = verify_phase_d(run, upstream=Upstream(upstream), cfg=load_config_v4(), samples_path=samples, research_upstream=research_upstream,
                                expected_aggregate=lineage["code"]["aggregate_sha256"], reload_bundles=reload_bundles)
        if not result["ok"]:
            raise RuntimeError(f"Kiểm kết quả không đạt tại {run}: " + "; ".join(result["problems"][:10]))
        return result

    return verify


def publish(source: Path, target: Path, verify: Callable[[Path], dict]) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=target.parent) as stage:
        staged = Path(stage) / target.name
        shutil.copytree(source, staged)
        if (staged / "run_manifest.json").read_bytes() != (source / "run_manifest.json").read_bytes():
            raise RuntimeError("Manifest bản chép khác bản vừa sinh.")
        summary = verify(staged)
        if target.exists():
            raise FileExistsError(f"Kết quả đã được tạo bởi phiên khác: {target}")
        staged.rename(target)
    return summary


def save_failure(folder: Path, output: Path, run_id: str, rc: int | None, log: Path, error: BaseException) -> Path:
    root = folder / "_failed"
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{run_id}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=root) as scratch:
        staged = Path(scratch) / target.name
        staged.mkdir()
        (staged / "failure.json").write_text(json.dumps({"run_id": run_id, "exit_code": rc, "error": f"{type(error).__name__}: {error}"}, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
        if log.is_file():
            shutil.copy2(log, staged / "run.log")
        if output.is_dir():
            for entry in output.iterdir():
                if entry.is_dir() and (entry.name == run_id or entry.name.startswith((f"{run_id}.failed-", f".{run_id}.tmp-"))):
                    shutil.copytree(entry, staged / "artifacts" / entry.name)
        staged.rename(target)
    print(f"Đã lưu chẩn đoán trên Drive: {target}", flush=True)
    return target


def report(run: Path) -> None:
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    items = list(manifest["horizons"].items()) + list(manifest.get("research", {}).items())
    for h, item in items:
        if item.get("status") == "not_evaluated":
            print(f"h{h} (nghiên cứu): not_evaluated · {item['reason']}", flush=True)
            continue
        gates = ", ".join(f"{role}={'đạt' if g['pass'] else 'TRƯỢT'}" for role, g in item["replay"].items())
        steps = ", ".join(f"{k}={v['status']}" for k, v in item["steps"].items())
        grants = ", ".join(f"{role}: dự đoán {'cấp' if g['predictions'] else 'không'}/bundle {'cấp' if g['bundle'] else 'không'}" for role, g in item["grants"].items())
        print(f"h{h}: replay {gates} · {steps} · {grants}", flush=True)
    print(f"Đã xác minh gói kết quả: {run}", flush=True)


def execute(capstone: Path, work: Path, run_id: str, bundle: Path, *, python: str = sys.executable, run: Callable[[list[str], Path], int] = run_logged,
            verifier: Callable[..., dict] | None = None) -> Path:
    folder = capstone / FOLDER
    target = folder / run_id
    upstream_source = find_upstream(capstone)
    upstream = copy_upstream(upstream_source, work / "upstream" / upstream_source.name)
    research_source = find_run(capstone, RESEARCH_CANDIDATES)
    research = None if research_source is None else copy_upstream(research_source, work / "upstream" / research_source.name)
    dataset_source = capstone / "Datasets" / DATASET
    dataset = work / "dataset" / DATASET
    verify_with = verifier or package_verifier(bundle)

    def copy_dataset() -> None:
        if not dataset_source.is_dir():
            raise FileNotFoundError(f"Không thấy dataset trên Drive: {dataset_source}")
        print(f"Đang chép dataset vào máy Colab: {dataset_source}", flush=True)
        shutil.copytree(dataset_source, dataset)

    def verify(path: Path, *, reload_bundles: bool = False) -> dict:
        return verify_with(path, upstream, research, dataset / "samples.parquet", reload_bundles=reload_bundles)

    if target.exists():
        copy_dataset()
        verify(target)
        print("Kết quả đã có, chỉ kiểm lại (không chạy lại).", flush=True)
        report(target)
        return target
    output = work / "out"
    source = output / run_id
    log = work / f"{run_id}.log"
    rc: int | None = None
    try:
        copy_dataset()
        pkg = bundle / "pkg"
        command = [python, "-X", "utf8", "-u", str(pkg / "scripts" / "run_phase_d.py"), "--dataset-dir", str(dataset), "--upstream-run", str(upstream),
                   "--out-dir", str(source), "--lineage", str(pkg / "diag_lineage.json"), "--code-root", str(pkg)]
        if research is None:
            print("Không thấy lượt run_1_h7 trên Drive: nhánh nghiên cứu h7 sẽ ghi not_evaluated.", flush=True)
        else:
            command += ["--research-run", str(research)]
        rc = run(command, log)
        print(f"EXIT CODE {rc}", flush=True)
        if rc != 0 or not source.is_dir():
            raise RuntimeError(f"Phase D dừng với exit {rc}. Xem lỗi gốc trong log.")
        verify(source, reload_bundles=True)
        publish(source, target, verify)
        shutil.copy2(log, folder / f"{run_id}.log")
    except (Exception, KeyboardInterrupt) as exc:
        try:
            save_failure(folder, output, run_id, rc, log, exc)
        except OSError as save_error:
            print(f"Không lưu được chẩn đoán lên Drive: {save_error}", flush=True)
        raise
    report(target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chạy gói Phase D trong Colab")
    parser.add_argument("--capstone-dir", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    bundle = Path(__file__).resolve().parent
    pkg = bundle / "pkg"
    sys.path.insert(0, str(pkg))
    from reg_v4.lineage import verify_lineage  # noqa: PLC0415
    from training.run_transaction import validate_run_id  # noqa: PLC0415

    lineage = json.loads((pkg / "diag_lineage.json").read_text(encoding="utf-8"))
    info = verify_lineage(lineage, code_root=pkg, expect_family="diagnostics_d1")
    package = json.loads((bundle / "package.json").read_text(encoding="utf-8"))
    if info["delivery_id"] != package["delivery_id"]:
        raise RuntimeError("Delivery ID trong ZIP không khớp lineage.")
    print(f"Lineage OK · {info['delivery_id']} · {info['n_files']} tệp", flush=True)
    execute(args.capstone_dir, args.work_dir, validate_run_id(args.run_id), bundle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
