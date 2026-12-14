# Colab launcher for FinalBuild: lineage check, training, verification and publishing
import argparse
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from recover_regression import prepare_regression_upstream


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def journal_root(legacy, current):
    old = legacy / "_journal"
    new = current / "_journal"
    old_has_state = old.is_dir() and any(old.iterdir())
    new_has_state = new.is_dir() and any(new.iterdir())
    if old_has_state and new_has_state:
        def has_markers(path):
            return any(path.glob("*/h*.outcomes_opened.json")) or any(path.glob("*/h*.done.json"))

        old_markers = has_markers(old)
        new_markers = has_markers(new)
        if old_markers and new_markers:
            raise RuntimeError(f"Có hai journal đã ghi marker TEST. Cần đối chiếu trước khi chạy: {old} và {new}")
        return old if old_markers else new
    return old if old_has_state else new


def resume_storage(legacy, current, name):
    old = legacy / name
    new = current / name
    return old if old.is_dir() and not new.exists() else new


def verify_result(result, mode, lineage, journal, verifier):
    manifest = read_json(result / "run_manifest.json")
    actual = read_json(result / "LINEAGE.json")
    pin = lineage["dataset_pin"]
    dataset = manifest.get("dataset") or {}
    if (
        manifest.get("mode") != mode
        or manifest.get("config_sha256") != lineage["config_sha256"]
        or actual.get("delivery_id") != lineage["delivery_id"]
        or actual.get("aggregate_sha256") != lineage["code"]["aggregate_sha256"]
        or dataset.get("dataset_name") != pin["dataset_version"]
        or dataset.get("samples_content_sha256") != pin["content_sha256"]
    ):
        raise RuntimeError(f"Kết quả hiện có không khớp bản chạy FinalBuild: {result}. Giữ thư mục này và kiểm tra dataset, lineage và RUN_ID trước khi tiếp tục.")
    return verifier(result, journal_root=journal)


def publish(source, target, verify):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=target.parent) as stage:
        staged = Path(stage) / target.name
        shutil.copytree(source, staged)
        summary = verify(staged)
        if target.exists():
            raise FileExistsError(f"Kết quả đã được tạo bởi phiên khác: {target}")
        staged.rename(target)
    return summary


def run_logged(command, log_path):
    with log_path.open("a", encoding="utf-8") as log, subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    ) as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
        return process.wait()


def save_failure(current, output_dir, run_id, mode, rc, log, error, *, published=False):
    root = current / "_failed"
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = root / f"{run_id}-{stamp}-{uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=root) as scratch:
        staged = Path(scratch) / target.name
        staged.mkdir()
        (staged / "failure.json").write_text(json.dumps({
            "run_id": run_id, "mode": mode, "exit_code": rc,
            "error": f"{type(error).__name__}: {error}",
            "published_result": str(current / run_id) if published else None,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        if log.is_file():
            shutil.copy2(log, staged / "training.log")
        if output_dir.is_dir() and not published:
            for entry in output_dir.iterdir():
                if entry.is_dir() and (entry.name == run_id or entry.name.startswith((f"{run_id}.failed-", f".{run_id}.tmp-"))):
                    shutil.copytree(entry, staged / "artifacts" / entry.name)
        staged.rename(target)
    print(f"Đã lưu chẩn đoán trên Drive: {target}", flush=True)


def require_complete(summary, target):
    statuses = summary["statuses"]
    bad = [f"h{h}={status}" for h, status in statuses.items() if status != "ok"]
    if bad:
        raise RuntimeError(
            f"Lượt chạy chưa hoàn tất ({', '.join(bad)}). Báo cáo đã được xác minh tại {target}. "
            "Kiểm tra báo cáo và giữ journal trước khi quyết định chạy lại."
        )


def check_classification_cuda(pkg, log):
    probe = """import sys
sys.path.insert(0, sys.argv[1])
from cls_v2.candidates import probe_device
from cls_v2.config import load_config
from reg_v4.contract import load_config_v4
cfg = load_config(reg_cfg=load_config_v4())
print('Classification CUDA:', probe_device(cfg), flush=True)
"""
    return run_logged([sys.executable, "-X", "utf8", "-u", "-c", probe, str(pkg)], log)


def training_command(spec, pkg, dataset, output, journal, legacy, current, upstream, mode, run_id):
    command = [
        sys.executable, "-X", "utf8", "-u", str(pkg / "scripts" / spec["script"]),
        "--dataset-dir", str(dataset), "--mode", mode, "--run-id", run_id,
        "--lineage", str(pkg / "lineage.json"), "--code-root", str(pkg),
        "--output-root", str(output), "--journal-root", str(journal),
    ]
    if spec["folder"] == "Regression":
        cache = resume_storage(legacy, current, "_cvcache")
        command += ["--device", "auto", "--cache-root", str(cache)]
        if mode == "research_h7":
            command += ["--horizons", "7"]
    else:
        regression_run, regression_journal = upstream
        command += [
            "--regression-run-dir", str(regression_run),
            "--regression-journal-root", str(regression_journal),
            "--regression-notebook-manifest", str(pkg / "upstream_notebook_manifest.json"),
        ]
        if spec["folder"] == "DeepLearning":
            units = resume_storage(legacy, current, "_units")
            command += ["--device", "cuda", "--units-root", str(units)]
    return command


def main():
    parser = argparse.ArgumentParser(description="Chạy gói FinalBuild trong Colab")
    parser.add_argument("--capstone-dir", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--reg-run-id", default="run_1")
    parser.add_argument("--research-h7", action="store_true")
    args = parser.parse_args()

    bundle = Path(__file__).resolve().parent
    pkg = bundle / "pkg"
    spec = read_json(bundle / "package.json")
    lineage = read_json(pkg / "lineage.json")
    sys.path.insert(0, str(pkg))
    from reg_v4.lineage import verify_lineage
    from training.run_transaction import validate_run_id

    info = verify_lineage(lineage, code_root=pkg, expect_family=spec["family"])
    if info["delivery_id"] != spec["delivery_id"]:
        raise RuntimeError("Delivery ID trong ZIP không khớp lineage.")
    print(f"Lineage OK · {info['delivery_id']} · {info['n_files']} tệp", flush=True)
    run_id = validate_run_id(args.run_id)
    dataset_name = lineage["dataset_pin"]["dataset_version"]
    dataset_src = args.capstone_dir / "Datasets" / dataset_name
    dataset = args.work_dir / "dataset" / dataset_name
    output = args.work_dir / "out"
    current = args.capstone_dir / "FinalBuild" / spec["folder"]
    legacy = args.capstone_dir / spec["legacy_folder"]
    journal = journal_root(legacy, current)
    if journal == legacy / "_journal":
        print(f"Dùng lại journal hiện có: {journal}", flush=True)

    module, name = spec["verifier"].rsplit(".", 1)
    verifier = getattr(importlib.import_module(module), name)

    def ensure_result(mode, result_id):
        result_id = validate_run_id(result_id)
        target = current / result_id
        previous = legacy / result_id

        def verify(path):
            return verify_result(path, mode, lineage, journal, verifier)

        if target.exists():
            summary = verify(target)
            print(f"Đã xác minh kết quả hiện có: {target}", flush=True)
        elif previous.exists():
            verify(previous)
            summary = publish(previous, target, verify)
            print(f"Đã chép kết quả hợp lệ sang: {target}", flush=True)
        else:
            log = args.work_dir / f"{result_id}.log"
            rc = None
            published = False
            source = output / dataset_name / result_id
            try:
                upstream = None
                if spec["folder"] != "Regression":
                    reg_id = validate_run_id(args.reg_run_id)
                    reg_current = args.capstone_dir / "FinalBuild" / "Regression"
                    reg_legacy = args.capstone_dir / "Regression"
                    reg_run = reg_current / reg_id
                    if not reg_run.is_dir():
                        reg_run = reg_legacy / reg_id
                    if not reg_run.is_dir():
                        raise FileNotFoundError(f"Cần hoàn tất notebook Regression trước: {reg_current / reg_id}")
                    reg_journal = journal_root(reg_legacy, reg_current)
                    upstream = prepare_regression_upstream(
                        reg_run, reg_journal, pkg / "upstream_notebook_manifest.json",
                        args.work_dir / "regression-recovered",
                    )
                    print(f"Kết quả Regression đã xác minh: {upstream[0]}", flush=True)
                if spec["folder"] == "Classfication" and check_classification_cuda(pkg, log):
                    raise RuntimeError("XGBoost không xác nhận được CUDA cho Classification. Kiểm tra phiên GPU và lỗi trong log.")
                if not dataset.is_dir():
                    if not dataset_src.is_dir():
                        raise FileNotFoundError(f"Không thấy dataset trên Drive: {dataset_src}")
                    print(f"Đang chép dataset vào máy Colab: {dataset_src}", flush=True)
                    shutil.copytree(dataset_src, dataset)

                print(f"Bắt đầu {mode} · {result_id}", flush=True)
                command = training_command(spec, pkg, dataset, output, journal, legacy, current, upstream, mode, result_id)
                rc = run_logged(command, log)
                print(f"EXIT CODE {rc}", flush=True)
                if rc == 5:
                    raise RuntimeError("AUDIT: journal báo lượt chấm TEST cần đối chiếu. Giữ log và journal để kiểm tra.")
                if rc not in (0, 1) or not source.is_dir():
                    raise RuntimeError(f"Train dừng với exit {rc} hoặc chưa tạo được thư mục kết quả. Xem lỗi gốc trong log.")

                verify(source)
                summary = publish(source, target, verify)
                published = True
                require_complete(summary, target)
                if rc != 0:
                    raise RuntimeError(f"Train báo exit {rc}. Gói kết quả đã xác minh tại {target}, cần kiểm tra log.")
            except (Exception, KeyboardInterrupt) as exc:
                try:
                    save_failure(current, source.parent, result_id, mode, rc, log, exc, published=published)
                except OSError as save_error:
                    print(f"Không lưu được chẩn đoán lên Drive: {save_error}", flush=True)
                raise

        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str), flush=True)
        require_complete(summary, target)
        print(f"Đã xác minh gói kết quả: {target}", flush=True)

    ensure_result("official", run_id)
    if spec["folder"] == "Regression" and args.research_h7:
        ensure_result("research_h7", run_id + "_h7")


if __name__ == "__main__":
    main()
