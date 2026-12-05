"""Dung ban giao preview_x1: MOT notebook Colab tu chua (quy uoc `ml/COLAB.md`): ma nam thang trong cac cell `%%writefile`, Drive chi de du lieu + ket qua.

Ma nap du lieu/ma hoa/estimator lay tu `pkg/` cua ZIP da chay luot official `d4` (kiem SHA + lineage); them `diag_d1` (phan dung lai), `preview_x1` va trinh chay tu repo.

    python build_colab_notebook.py [--out <thu muc moi>] [--d4-zip <code_d4_20261202.zip>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve()
V1 = HERE.parents[1]
ML = HERE.parents[3]
ROOT = ML.parents[1]
DIAG = ML / "diagnostics" / "v1"
for _p in (ML / "shared", ML / "regression", ML / "regression" / "v4", DIAG, V1):
    sys.path.insert(0, str(_p))

from preview_x1 import pins  # noqa: E402
from reg_v4.lineage import aggregate_sha256, normalized_bytes, verify_lineage  # noqa: E402

DELIVERY_ID = "pv1_20261205"
FOLDER = "ModelPreview_pv1"
RUN_ID = "preview_run_1"
NOTEBOOK = "ModelPreview.ipynb"
PKG_ROOT = "/content/preview_pkg"
THREAD = ROOT / "discuss" / "model-preview-20261205"
PROTOCOL_DOCS = ("01-claude-facts-and-proposal.md", "02-gpt-preview-plan-and-h14-comparison.md", "09-claude-accept-02-comparison-design.md",
                 "10-gpt-pass-model-preview-plan.md")
D4_ZIP = ROOT / "outputs" / "FinalBuild" / "Regression" / "code_d4_20261202.zip"
DIAG_MODULES = ("__init__.py", "pins.py", "upstream.py", "replay.py", "bundle.py", "data.py")
PREVIEW_SCRIPTS = ("run_preview_x1.py", "run_preview_x1_colab.py")
EMPTY_SHA = hashlib.sha256(b"").hexdigest()

HANDOFF = f"""# Bàn giao {DELIVERY_ID} — xuất mô hình h14 cho chế độ xem thử

Chỉ dùng thư mục `{FOLDER}` này. Không sửa các thư mục `FinalBuild`, `FinalBuild_v2`, `PhaseD`, `Datasets` trên Drive.

## Chạy
1. Tải **nguyên thư mục `{FOLDER}`** lên `MyDrive/CAPSTONE/` (thành `MyDrive/CAPSTONE/{FOLDER}/`).
2. Cần có sẵn trên Drive (chỉ đọc, các lần chạy trước đã dùng): `MyDrive/CAPSTONE/Datasets/ds_20261201_off2/` và `MyDrive/CAPSTONE/FinalBuild/Regression/run_1/`.
3. Mở `{FOLDER}/{NOTEBOOK}` bằng Colab, runtime **CPU**, bấm **Runtime → Run all** một lần, cấp quyền Drive.
4. Xong khi cell cuối in **Đã xác minh gói kết quả**. Thời gian chủ yếu là cài thư viện và chép dataset; fit hai mô hình rất ngắn.

## Gói làm gì
**Phần A — mô hình xem thử gắn với luận văn.** Fit lại đúng mô hình h14 cấu hình cố định đã đánh giá (HistGradientBoosting L1) trên đúng hàng TRAIN, so dự đoán validation với tệp đã niêm phong của lượt `run_1` (sai số tương đối ≤ 1e-9), đạt mới xuất mô hình. Phần này chỉ đọc nhãn TRAIN.

**Phần B — thử nghiệm so sánh.** Chuyển một cấu hình XGBoost (absolute error) đã khóa từ CV h3 sang h14, fit trên cùng TRAIN h14, rồi so với HGB và giữ nguyên giá trên cùng hàng validation h14. Phần này **đọc nhãn validation h14**; trước khi mở, gói ghi tệp dấu mốc `validation_read_started-*.json` vào `{FOLDER}/` trên Drive. Mô hình XGBoost xuất ra (nếu có) chỉ là thử nghiệm: không thay mô hình, định tuyến hay chế độ mặc định nào.

Cả hai phần không đọc hàng TEST và không chọn lại gì. Replay **TRƯỢT** hoặc phần so sánh **không có số** vẫn là kết quả hợp lệ: **không chạy lại** để tìm lượt đạt, cứ mang kết quả về.

## Mang về máy
- Thư mục `{FOLDER}/{RUN_ID}/`, tệp `{FOLDER}/{RUN_ID}.log` và các tệp `{FOLDER}/validation_read_started-*.json` (nếu lỗi: thêm thư mục `{FOLDER}/_failed/`).
- Đặt vào đúng thư mục bàn giao trên máy: `outputs/ModelPreview_{DELIVERY_ID}/{FOLDER}/`. Không cần tải gì khác.
- Bấm **Run all** lại sau khi đã có kết quả: chỉ kiểm lại SHA và cổng, không chạy lại.
"""

README = f"""# Gói xem thử mô hình — {DELIVERY_ID}

Tải nguyên thư mục `{FOLDER}` lên `MyDrive/CAPSTONE/`, mở `{FOLDER}/{NOTEBOOK}`, Run all. Chi tiết: `{FOLDER}/HANDOFF.md`.
"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def read_d4(zip_path: Path) -> tuple[dict[str, bytes], dict]:
    """Tep ma da khai trong lineage cua d4 (dung noi dung da chay official)."""
    if sha(zip_path.read_bytes()) != pins.UPSTREAM["zip_sha256"]:
        raise SystemExit(f"ZIP d4 sai SHA: {zip_path}")
    with ZipFile(zip_path) as archive:
        lineage = json.loads(archive.read("pkg/lineage.json"))
        if lineage["delivery_id"] != pins.UPSTREAM["delivery_id"] or lineage["code"]["aggregate_sha256"] != pins.UPSTREAM["lineage_aggregate_sha256"]:
            raise SystemExit("lineage trong ZIP d4 khong khop ghim")
        files = {rel: archive.read(f"pkg/{rel}") for rel in lineage["code"]["files"]}
    for rel, expected in lineage["code"]["files"].items():
        if sha(normalized_bytes(files[rel])) != expected:
            raise SystemExit(f"tep d4 sai SHA: {rel}")
    return files, lineage


def added_sources() -> dict[str, Path]:
    files = {f"diag_d1/{name}": DIAG / "diag_d1" / name for name in DIAG_MODULES}
    files.update({f"preview_x1/{p.name}": p for p in sorted((V1 / "preview_x1").glob("*.py"))})
    files.update({f"scripts/{name}": V1 / "scripts" / name for name in PREVIEW_SCRIPTS})
    files["scripts/run_phase_d_colab.py"] = DIAG / "scripts" / "run_phase_d_colab.py"
    return files


def git_source() -> dict:
    def run(*args: str) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()

    dirty = run("status", "--porcelain", "--untracked-files=all", "--", "hotel-price-intelligence/ml")
    return {"git_head": run("rev-parse", "HEAD"), "ml_dirty": bool(dirty), "ml_dirty_files": len(dirty.splitlines())}


def build_package(d4_zip: Path = D4_ZIP) -> tuple[dict[str, str], dict]:
    """({duong dan trong goi: noi dung da chuan hoa}, lineage)."""
    d4, d4_lineage = read_d4(d4_zip)
    added = added_sources()
    overlap = sorted(set(added) & set(d4))
    if overlap:
        raise SystemExit(f"tep them trung ten tep d4: {overlap}")
    raw = {**d4, **{rel: path.read_bytes() for rel, path in added.items()}}
    files = {rel: normalized_bytes(data).decode("utf-8") for rel, data in sorted(raw.items())}
    digests = {rel: sha(text.encode("utf-8")) for rel, text in files.items()}
    lineage = {"schema": d4_lineage["schema"], "family": pins.FAMILY, "delivery_id": DELIVERY_ID,
               "code": {"files": digests, "aggregate_sha256": aggregate_sha256(digests)}, "config_sha256": pins.CONFIG_SHA256,
               "dataset_pin": d4_lineage["dataset_pin"],
               "protocol": {"thread": "discuss/model-preview-20261205", "documents_sha256": {n: sha((THREAD / n).read_bytes()) for n in PROTOCOL_DOCS},
                            "upstream": dict(pins.UPSTREAM),
                            "reused_code": "pkg/ cua d4 (da chuan hoa xuong dong); them diag_d1 (6 tep), preview_x1 va trinh chay"},
               "env_policy": d4_lineage["env_policy"], "source": git_source()}
    return files, lineage


def _code(cell_id: str, source: str, metadata: dict | None = None) -> dict:
    return {"cell_type": "code", "id": cell_id, "metadata": metadata or {}, "execution_count": None, "outputs": [], "source": source.splitlines(keepends=True)}


def _md(cell_id: str, source: str) -> dict:
    return {"cell_type": "markdown", "id": cell_id, "metadata": {}, "source": source.splitlines(keepends=True)}


def control_cells(lineage: dict) -> dict[str, str]:
    """Cac cell dieu khien (khong phai ma nhung)."""
    pins_env = lineage["env_policy"]["pinned"]
    requirements = [f"{name}=={version}" for name, version in pins_env.items()] + ["pyarrow>=14", "pyyaml>=6", "joblib>=1.3"]
    dirs = sorted({str(Path(rel).parent.as_posix()) for rel in lineage["code"]["files"]})
    empty = sorted(rel for rel, digest in lineage["code"]["files"].items() if digest == EMPTY_SHA)
    configure = f'# @title 1. Cấu hình lượt chạy\nRUN_ID = {json.dumps(RUN_ID)} # @param {{type:"string"}}\n'
    prepare = textwrap.dedent(f'''
        # @title 2. Tạo thư mục mã
        from pathlib import Path

        PKG = Path("{PKG_ROOT}")
        for folder in {json.dumps(dirs)}:
            (PKG / folder).mkdir(parents=True, exist_ok=True)
        for name in {json.dumps(empty)}:
            (PKG / name).write_bytes(b"")
        print("Đã tạo thư mục mã. Các cell tiếp theo ghi mã (tự sinh, không sửa).")
    ''').lstrip()
    check = textwrap.dedent(f'''
        # @title 3. Kiểm mã vừa ghi
        import json
        import sys

        sys.dont_write_bytecode = True
        sys.path.insert(0, str(PKG))
        from reg_v4.lineage import verify_lineage

        lineage = json.loads((PKG / "preview_lineage.json").read_text(encoding="utf-8"))
        if lineage["code"]["aggregate_sha256"] != "{lineage["code"]["aggregate_sha256"]}":
            raise RuntimeError("preview_lineage.json không đúng bản của notebook này.")
        info = verify_lineage(lineage, code_root=PKG, expect_family="{pins.FAMILY}", check_loaded_modules=False)
        print("Mã đúng bản", info["delivery_id"], "·", info["n_files"], "tệp")
    ''').lstrip()
    install = textwrap.dedent(f'''
        # @title 4. Cài thư viện đã ghim trong môi trường riêng
        import subprocess
        import sys
        import venv

        ENV = Path("/content/preview_env")
        PY = ENV / "bin/python"
        if not PY.is_file():
            venv.EnvBuilder(with_pip=False).create(ENV)
        subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), "--disable-pip-version-check", "install", "-q",
                        *{json.dumps(requirements)}], check=True)
        print("Đã cài xong.")
    ''').lstrip()
    execute = textwrap.dedent('''
        # @title 5. Gắn Drive, chạy và lưu kết quả
        import os
        import subprocess
        import tempfile

        from google.colab import drive

        drive.mount("/content/drive")
        capstone = Path("/content/drive/MyDrive/CAPSTONE")
        env = os.environ.copy()
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        with tempfile.TemporaryDirectory(prefix="preview-", dir="/content") as work:
            cmd = [str(PY), "-B", "-X", "utf8", "-u", str(PKG / "scripts" / "run_preview_x1_colab.py"),
                   "--capstone-dir", str(capstone), "--work-dir", work, "--run-id", RUN_ID]
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env) as process:
                for line in process.stdout:
                    print(line, end="", flush=True)
                rc = process.wait()
        if rc:
            raise RuntimeError(f"Dừng với exit {rc}. Xem log phía trên.")
    ''').lstrip()
    return {"configure": configure, "prepare": prepare, "check": check, "install": install, "execute": execute}


def build_notebook(files: dict[str, str], lineage: dict) -> dict:
    control = control_cells(lineage)
    for name, source in control.items():
        compile(source, name, "exec")
    intro = (f"# Xuất mô hình h14 cho chế độ xem thử — `{DELIVERY_ID}`\n\n"
             f"Đặt thư mục `{FOLDER}` trong `MyDrive/CAPSTONE/`. Runtime **CPU**. Bấm **Runtime → Run all** một lần và cấp quyền Drive.\n\n"
             f"Đọc `Datasets/ds_20261201_off2/` và `FinalBuild/Regression/run_1/` (chỉ đọc). Ghi vào `{FOLDER}/{RUN_ID}/`. Phần A xuất mô hình HGB đã đánh giá (chỉ đọc nhãn TRAIN); phần B thử XGBoost chuyển từ h3 và đọc thêm nhãn validation h14. Không đọc hàng TEST. Chi tiết: `HANDOFF.md`.\n")
    cells = [_md("intro", intro), _code("configure", control["configure"], {"cellView": "form"}), _code("prepare", control["prepare"]),
             _md("code-header", "## Mã nhúng (tự sinh từ repo — không sửa)\n")]
    for index, (rel, text) in enumerate(files.items()):
        if text:                                                  # tep rong duoc tao o cell 2 (%%writefile khong nhan than rong)
            cells.append(_code(f"file-{index:02d}", f"%%writefile {PKG_ROOT}/{rel}\n{text.rstrip(chr(10))}\n"))
    cells.append(_code("lineage", f"%%writefile {PKG_ROOT}/preview_lineage.json\n{json.dumps(lineage, ensure_ascii=False, indent=1, sort_keys=True)}\n"))
    cells += [_md("run-header", "## Chạy\n"), _code("check", control["check"]), _code("install", control["install"]), _code("execute", control["execute"])]
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                                         "colab": {"provenance": [], "name": NOTEBOOK}}, "nbformat": 4, "nbformat_minor": 5}


def build(out: Path, d4_zip: Path = D4_ZIP) -> dict:
    if out.exists():
        raise SystemExit(f"thu muc dich da ton tai: {out}")
    files, lineage = build_package(d4_zip)
    notebook = build_notebook(files, lineage)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".preview-stage-", dir=out.parent) as temporary:
        code_root = Path(temporary) / "pkg"
        for rel, text in files.items():
            (code_root / rel).parent.mkdir(parents=True, exist_ok=True)
            (code_root / rel).write_bytes(text.encode("utf-8"))
        verify_lineage(lineage, code_root=code_root, expect_family=pins.FAMILY, expect_config_sha256=pins.CONFIG_SHA256, check_loaded_modules=False)
        stage = Path(temporary) / out.name
        folder = stage / FOLDER
        folder.mkdir(parents=True)
        (folder / NOTEBOOK).write_bytes(canonical(notebook))
        (folder / "HANDOFF.md").write_bytes(HANDOFF.encode("utf-8"))
        manifest = {"delivery_id": DELIVERY_ID, "family": pins.FAMILY, "notebook": NOTEBOOK, "notebook_sha256": sha((folder / NOTEBOOK).read_bytes()),
                    "notebook_bytes": (folder / NOTEBOOK).stat().st_size, "n_cells": len(notebook["cells"]), "n_code_files": len(files),
                    "added_files": sorted(added_sources()), "lineage": lineage}
        (folder / "NOTEBOOK_MANIFEST.json").write_bytes(canonical(manifest))
        (stage / "README.md").write_bytes(README.encode("utf-8"))
        stage.rename(out)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "outputs" / f"ModelPreview_{DELIVERY_ID}")
    parser.add_argument("--d4-zip", type=Path, default=D4_ZIP)
    args = parser.parse_args(argv)
    manifest = build(args.out.resolve(), args.d4_zip.resolve())
    summary = {k: manifest[k] for k in ("delivery_id", "notebook", "notebook_sha256", "notebook_bytes", "n_cells", "n_code_files")}
    print(json.dumps({**summary, "lineage_aggregate_sha256": manifest["lineage"]["code"]["aggregate_sha256"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
