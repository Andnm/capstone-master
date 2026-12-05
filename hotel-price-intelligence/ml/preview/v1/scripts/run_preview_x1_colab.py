"""Chay goi preview_x1 trong Colab (chay bang Python cua venv da ghim).

Doc `<capstone>/Datasets/ds_20261201_off2/` va luot `<capstone>/FinalBuild/Regression/run_1/` (chi doc, chep ve may, khong chep tep TEST),
chay `run_preview_x1.py`, kiem lai tu tep roi xuat vao `<capstone>/ModelPreview_pv1/<run_id>/`. Loi duoc luu vao `<capstone>/ModelPreview_pv1/_failed/`.
Ket qua da co => chi kiem lai, khong chay lai.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve()
PKG = HERE.parents[1]
FOLDER = "ModelPreview_pv1"
DATASET = "ds_20261201_off2"
LINEAGE = "preview_lineage.json"

# Phan chep/kiem/xuat dung lai cua Phase D: trong goi nam canh tep nay; trong repo nam o ml/diagnostics/v1/scripts.
_SHARED = HERE.parent if (HERE.parent / "run_phase_d_colab.py").is_file() else HERE.parents[3] / "diagnostics" / "v1" / "scripts"
sys.path.insert(0, str(_SHARED))
from run_phase_d_colab import copy_upstream, find_upstream, publish, run_logged, save_failure  # noqa: E402


def verify_result(run: Path, aggregate: str, expected: dict | None = None) -> dict:
    """Mặc định đòi đúng định danh của lượt thật (`pins.EXPECTED`); `expected` chỉ để kiểm thử trên dữ liệu tổng hợp."""
    from preview_x1 import consume, pins  # noqa: PLC0415

    return consume.verify(run, lineage_aggregate=aggregate, expected=expected or pins.EXPECTED)


def report(run: Path) -> None:
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    for role, gate in manifest["replay"]["gates"].items():
        print(f"replay {role}: {'đạt' if gate['pass'] else 'TRƯỢT'} (sai số tương đối lớn nhất {gate['max_rel_diff']:.3g}, {gate['n']} hàng)", flush=True)
    granted = manifest["grants"]["pipeline_fixed"]["bundle"]
    print(f"Mô hình h14: {'ĐÃ XUẤT' if granted else 'KHÔNG được cấp (replay hoặc nạp lại trượt; đây là kết quả hợp lệ, không chạy lại)'}", flush=True)
    comparison = manifest["comparison"]
    if comparison["status"] == "ok":
        result = comparison["results"]
        mae = " · ".join(f"{name} {got['mae_vnd']:,.0f}" for name, got in result["models"].items())
        low, high = result["paired"]["ci95_hotel"]
        print(f"So sánh trên validation h14 (MAE VND): {mae}", flush=True)
        print(f"Chênh HGB − XGBoost: {result['paired']['mae_diff_vnd_hgb_minus_xgb']:,.0f} VND [{low:,.0f}; {high:,.0f}] · "
              f"mô hình XGBoost thử nghiệm: {'đã xuất' if manifest['grants']['experimental_xgb_abs']['bundle'] else 'không cấp'}", flush=True)
    else:
        print(f"Phần so sánh không có số ({comparison['status']}): {comparison['reason']}. Mang cả thư mục kết quả về, không chạy lại.", flush=True)
    print(f"Đã xác minh gói kết quả: {run}", flush=True)


def execute(capstone: Path, work: Path, run_id: str, pkg: Path, *, python: str = sys.executable, run: Callable[[list[str], Path], int] = run_logged,
            verifier: Callable[[Path], dict] | None = None) -> Path:
    folder = capstone / FOLDER
    target = folder / run_id
    aggregate = json.loads((pkg / LINEAGE).read_text(encoding="utf-8"))["code"]["aggregate_sha256"]
    verify = verifier or (lambda path: verify_result(path, aggregate))
    if target.exists():
        verify(target)
        print("Kết quả đã có, chỉ kiểm lại (không chạy lại).", flush=True)
        report(target)
        return target
    upstream_source = find_upstream(capstone)
    dataset_source = capstone / "Datasets" / DATASET
    if not dataset_source.is_dir():
        raise FileNotFoundError(f"Không thấy dataset trên Drive: {dataset_source}")
    upstream = copy_upstream(upstream_source, work / "upstream" / upstream_source.name)
    dataset = work / "dataset" / DATASET
    print(f"Đang chép dataset vào máy Colab: {dataset_source}", flush=True)
    shutil.copytree(dataset_source, dataset)
    output = work / "out"
    source = output / run_id
    log = work / f"{run_id}.log"
    rc: int | None = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        command = [python, "-X", "utf8", "-u", str(pkg / "scripts" / "run_preview_x1.py"), "--dataset-dir", str(dataset), "--upstream-run", str(upstream),
                   "--out-dir", str(source), "--lineage", str(pkg / LINEAGE), "--code-root", str(pkg), "--read-marker-dir", str(folder)]
        rc = run(command, log)
        print(f"EXIT CODE {rc}", flush=True)
        if rc != 0 or not source.is_dir():
            raise RuntimeError(f"preview_x1 dừng với exit {rc}. Xem lỗi gốc trong log.")
        verify(source)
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
    parser = argparse.ArgumentParser(description="Chạy gói preview_x1 trong Colab")
    parser.add_argument("--capstone-dir", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(PKG))
    from reg_v4.lineage import verify_lineage  # noqa: PLC0415
    from training.run_transaction import validate_run_id  # noqa: PLC0415

    info = verify_lineage(json.loads((PKG / LINEAGE).read_text(encoding="utf-8")), code_root=PKG, expect_family="preview_x1", check_loaded_modules=False)
    print(f"Lineage OK · {info['delivery_id']} · {info['n_files']} tệp", flush=True)
    execute(args.capstone_dir, args.work_dir, validate_run_id(args.run_id), PKG)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
