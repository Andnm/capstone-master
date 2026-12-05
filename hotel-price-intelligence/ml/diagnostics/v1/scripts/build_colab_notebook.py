"""Dung ban giao Phase D tu chua: notebook + ZIP ma + README/HANDOFF + manifest.

Ma nap du lieu/ma hoa/fold/estimator/metric lay NGUYEN BYTE tu `pkg/` cua ZIP da chay luot official `d4`; them `pkg/diag_d1/*` va trinh chay tu repo.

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
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve()
V1 = HERE.parents[1]
ML = HERE.parents[3]
ROOT = ML.parents[1]
for _p in (ML / "shared", ML / "regression", ML / "regression" / "v4", V1):
    sys.path.insert(0, str(_p))

from diag_d1 import pins  # noqa: E402
from reg_v4.lineage import build_lineage, normalized_bytes, verify_lineage  # noqa: E402

DELIVERY_ID = "pd3_20261204"
FOLDER = "PhaseD"
RUN_ID = "phased_run_1"
ZIP_DATE = (2026, 12, 4, 0, 0, 0)
PROTOCOL_DOC = ROOT / "discuss" / "plan-execution-20261204" / "artifacts" / "phase_d" / "PHASE_D_PROTOCOL_v2_DRAFT.md"
D4_ZIP = ROOT / "outputs" / "FinalBuild" / "Regression" / "code_d4_20261202.zip"
D4_ROOT_FILES = ("install_deps.py", "requirements.txt")

README = f"""# Phase D — chẩn đoán sau chiến dịch official (bản giao {DELIVERY_ID})

1. Tải **nguyên thư mục `{FOLDER}`** lên `MyDrive/CAPSTONE/` (thành `MyDrive/CAPSTONE/{FOLDER}/`).
2. Cần có sẵn trên Drive (chỉ đọc): `MyDrive/CAPSTONE/Datasets/ds_20261201_off2/` và `MyDrive/CAPSTONE/FinalBuild/Regression/run_1/`.
   Nhánh nghiên cứu h7 cần thêm `MyDrive/CAPSTONE/FinalBuild/Regression/run_1_h7/`; thiếu thì h7 ghi `not_evaluated`, h1/h3 vẫn chạy.
3. Mở `{FOLDER}/{FOLDER}.ipynb` bằng Colab, runtime **CPU** (không cần GPU), bấm **Run all**, cấp quyền Drive.
4. Khi cell 4 in **Đã xác minh gói kết quả**, kết quả nằm ở `MyDrive/CAPSTONE/{FOLDER}/{RUN_ID}/`.

Gói chỉ đọc split train và validation; không chấm lại TEST, không đụng journal của FinalBuild.
"""


HANDOFF = f"""# Bàn giao {DELIVERY_ID}

Chỉ dùng thư mục này cho Phase D. Các thư mục `FinalBuild`, `FinalBuild_v2` và `Datasets` trên Drive giữ nguyên.

## Chạy
- Runtime Colab **CPU**. Bấm **Run all** một lần. Cell 3 cài numpy 2.1.3, pandas 2.2.3, scikit-learn 1.6.1, xgboost 3.4.1 vào venv riêng.
- Cell 4 chép dataset, lượt `FinalBuild/Regression/run_1` và `run_1_h7` (không chép tệp TEST) về máy Colab, chạy, tự kiểm, rồi ghi `{RUN_ID}/` và `{RUN_ID}.log` vào thư mục này.
- Bấm lại sau khi đã có kết quả: chỉ kiểm lại SHA và các cổng, không chạy lại và không nạp tệp mô hình.

## Đọc kết quả
- Mỗi horizon in một dòng: cổng replay từng vai trò (`đạt`/`TRƯỢT`), trạng thái từng bước và artifact được **cấp**.
- **Replay TRƯỢT là một kết quả hợp lệ**: gói tự bỏ các bước phụ thuộc. Không chạy lại để tìm lượt đạt.
- h7 là nhánh nghiên cứu: `not_evaluated` kèm lý do không làm lượt chạy bị coi là lỗi.
- Bước sau chỉ dùng artifact được cấp (bảng cuối `{RUN_ID}/SUMMARY.md`).

## Cần mang về máy
- Cả thư mục `{RUN_ID}/` và tệp `{RUN_ID}.log`. Nếu lỗi: thư mục `_failed/`.
- Đặt vào đúng thư mục bàn giao này trên máy (`outputs/PhaseD_{DELIVERY_ID}/{FOLDER}/`). Không cần tải gì khác.
"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_d4(zip_path: Path) -> tuple[dict[str, bytes], dict[str, bytes], dict]:
    raw = zip_path.read_bytes()
    if sha(raw) != pins.UPSTREAM["zip_sha256"]:
        raise SystemExit(f"ZIP d4 sai SHA: {zip_path}")
    with ZipFile(zip_path) as archive:
        pkg = {name[len("pkg/"):]: archive.read(name) for name in archive.namelist() if name.startswith("pkg/") and not name.endswith("/")}
        root = {name: archive.read(name) for name in D4_ROOT_FILES}
    lineage = json.loads(pkg["lineage.json"])
    if lineage["delivery_id"] != pins.UPSTREAM["delivery_id"] or lineage["code"]["aggregate_sha256"] != pins.UPSTREAM["lineage_aggregate_sha256"]:
        raise SystemExit("lineage trong ZIP d4 khong khop ghim")
    for rel, expected in lineage["code"]["files"].items():
        if sha(normalized_bytes(pkg[rel])) != expected:
            raise SystemExit(f"tep d4 sai SHA: {rel}")
    return pkg, root, lineage


def diag_files() -> dict[str, bytes]:
    files = {f"diag_d1/{p.name}": p.read_bytes() for p in sorted((V1 / "diag_d1").glob("*.py"))}
    files["scripts/run_phase_d.py"] = (V1 / "scripts" / "run_phase_d.py").read_bytes()
    return files


def git_source() -> dict:
    def run(*args: str) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()

    dirty = run("status", "--porcelain", "--", "hotel-price-intelligence/ml")
    return {"git_head": run("rev-parse", "HEAD"), "ml_dirty": bool(dirty), "ml_dirty_files": len(dirty.splitlines())}


def canonical(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_zip(path: Path, members: dict[str, bytes]) -> None:
    with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(members.items()):
            info = ZipInfo(name, date_time=ZIP_DATE)
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, data)


def notebook(archive: str, digest: str) -> dict:
    config = '# @title 1. Cấu hình lượt chạy\n' + f'RUN_ID = {json.dumps(RUN_ID)} # @param {{type:"string"}}\n'
    drive = textwrap.dedent(f'''
        # @title 2. Gắn Drive và kiểm ZIP
        import hashlib
        import io
        import tempfile
        from pathlib import Path
        from zipfile import ZipFile

        from google.colab import drive

        bundle = None
        dependencies_ready = False
        previous_workspace = globals().pop("workspace_owner", None)
        if previous_workspace is not None:
            previous_workspace.cleanup()

        drive.mount("/content/drive")
        capstone = Path("/content/drive/MyDrive/CAPSTONE")
        archive = capstone / "{FOLDER}" / "{archive}"
        if not archive.is_file():
            raise FileNotFoundError(f"Không thấy ZIP trên Drive: {{archive}}")

        archive_bytes = archive.read_bytes()
        if hashlib.sha256(archive_bytes).hexdigest() != "{digest}":
            raise RuntimeError(f"ZIP sai checksum: {{archive}}")

        workspace_owner = tempfile.TemporaryDirectory(prefix="phased-", dir="/content")
        workspace = Path(workspace_owner.name)
        with ZipFile(io.BytesIO(archive_bytes)) as package:
            package.extractall(workspace / "bundle")
        bundle = workspace / "bundle"
        print(f"Đã kiểm và giải nén: {{archive.name}}")
    ''').lstrip()
    install = textwrap.dedent('''
        # @title 3. Cài thư viện
        import os
        import subprocess
        import sys

        def run_step(python, script, args=()):
            cmd = [str(python), "-X", "utf8", "-u", str(bundle / script), *args]
            env = os.environ.copy()
            env.pop("PYTHONHOME", None)
            env.pop("PYTHONPATH", None)
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace", bufsize=1, env=env) as process:
                for line in process.stdout:
                    print(line, end="", flush=True)
                rc = process.wait()
            if rc:
                raise RuntimeError(f"{script} dừng với exit {rc}. Xem log phía trên.")

        dependencies_ready = False
        if globals().get("bundle") is None:
            raise RuntimeError("Hãy chạy Cell 2 để lấy ZIP trước.")
        env_dir = workspace / "venv"
        model_python = env_dir / "bin/python"
        run_step(sys.executable, "install_deps.py", ["--venv-dir", str(env_dir)])
        if not model_python.is_file():
            raise RuntimeError("Cell 3 chưa tạo được Python cho môi trường riêng.")
        dependencies_ready = True
    ''').lstrip()
    execute = textwrap.dedent('''
        # @title 4. Chạy chẩn đoán và lưu kết quả
        if not globals().get("dependencies_ready"):
            raise RuntimeError("Hãy hoàn tất Cell 2 và Cell 3 trước.")

        with tempfile.TemporaryDirectory(prefix="run-", dir=workspace) as scratch:
            args = ["--capstone-dir", str(capstone), "--work-dir", scratch, "--run-id", RUN_ID]
            run_step(model_python, "run_phase_d_colab.py", args)
    ''').lstrip()
    steps = [("configure", config, {"cellView": "form"}), ("mount-and-check", drive, {}), ("install-deps", install, {}), ("run-and-save", execute, {})]
    for cell_id, source, _ in steps:
        compile(source, cell_id, "exec")
    intro = (f"# Phase D — chẩn đoán sau chiến dịch official\n\nĐặt notebook và ZIP trong `MyDrive/CAPSTONE/{FOLDER}/`. Runtime **CPU**. "
             "Bấm **Runtime → Run all** và cấp quyền Drive khi được hỏi.\n\nĐọc `Datasets/ds_20261201_off2/`, `FinalBuild/Regression/run_1/` và `run_1_h7/` (chỉ đọc).\n")
    return {"cells": [{"cell_type": "markdown", "id": "instructions", "metadata": {}, "source": intro.splitlines(keepends=True)},
                      *[{"cell_type": "code", "id": cell_id, "metadata": meta, "execution_count": None, "outputs": [], "source": source.splitlines(keepends=True)}
                        for cell_id, source, meta in steps]],
            "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                         "colab": {"provenance": [], "name": f"{FOLDER}.ipynb"}}, "nbformat": 4, "nbformat_minor": 5}


def build(out: Path, d4_zip: Path = D4_ZIP) -> dict:
    if out.exists():
        raise SystemExit(f"thu muc dich da ton tai: {out}")
    d4_pkg, d4_root, d4_lineage = read_d4(d4_zip)
    added = diag_files()
    overlap = sorted(set(added) & set(d4_pkg))
    if overlap:
        raise SystemExit(f"tep them trung ten tep d4: {overlap}")
    files = {**d4_pkg, **added}
    code = sorted(set(d4_lineage["code"]["files"]) | set(added))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".phased-stage-", dir=out.parent) as temporary:
        stage = Path(temporary) / out.name
        code_root = Path(temporary) / "pkg"
        for rel, data in files.items():
            (code_root / rel).parent.mkdir(parents=True, exist_ok=True)
            (code_root / rel).write_bytes(data)
        lineage = build_lineage(code_root=code_root, relative_files=code, family=pins.FAMILY, delivery_id=DELIVERY_ID, config_sha256=pins.CONFIG_SHA256,
                                dataset_pin=d4_lineage["dataset_pin"],
                                protocol={"phase_d": "PHASE-D-PROTO v2", "document_sha256": sha(PROTOCOL_DOC.read_bytes()),
                                          "upstream": dict(pins.UPSTREAM), "upstream_research": dict(pins.UPSTREAM_RESEARCH),
                                          "reused_code": "pkg/ cua d4 nguyen byte; them diag_d1/ va scripts/run_phase_d.py"},
                                env_policy=d4_lineage["env_policy"], source=git_source())
        (code_root / "diag_lineage.json").write_bytes(canonical(lineage))
        verify_lineage(lineage, code_root=code_root, expect_family=pins.FAMILY, expect_config_sha256=pins.CONFIG_SHA256, check_loaded_modules=False)
        members = {f"pkg/{rel}": data for rel, data in files.items()}
        members["pkg/diag_lineage.json"] = canonical(lineage)
        members.update(d4_root)
        members["package.json"] = canonical({"folder": FOLDER, "family": pins.FAMILY, "delivery_id": DELIVERY_ID, "upstream": pins.UPSTREAM["delivery_id"]})
        wrapper = (V1 / "scripts" / "run_phase_d_colab.py").read_bytes()
        compile(wrapper, "run_phase_d_colab.py", "exec")
        members["run_phase_d_colab.py"] = wrapper
        folder = stage / FOLDER
        folder.mkdir(parents=True)
        archive = f"code_{DELIVERY_ID}.zip"
        write_zip(folder / archive, members)
        digest = sha((folder / archive).read_bytes())
        (folder / f"{FOLDER}.ipynb").write_bytes(canonical(notebook(archive, digest)))
        (folder / "PHASE_D_PROTOCOL.md").write_bytes(PROTOCOL_DOC.read_bytes())
        (folder / "HANDOFF.md").write_bytes(HANDOFF.encode("utf-8"))
        manifest = {"delivery_id": DELIVERY_ID, "family": pins.FAMILY, "zip": archive, "zip_sha256": digest,
                    "notebook": f"{FOLDER}.ipynb", "notebook_sha256": sha((folder / f"{FOLDER}.ipynb").read_bytes()),
                    "protocol_sha256": sha(PROTOCOL_DOC.read_bytes()), "lineage_aggregate_sha256": lineage["code"]["aggregate_sha256"],
                    "n_code_files": len(code), "added_files": sorted(added), "source": lineage["source"]}
        (folder / "NOTEBOOK_MANIFEST.json").write_bytes(canonical(manifest))
        (stage / "README.md").write_bytes(README.encode("utf-8"))
        stage.rename(out)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "outputs" / f"PhaseD_{DELIVERY_ID}")
    parser.add_argument("--d4-zip", type=Path, default=D4_ZIP)
    args = parser.parse_args(argv)
    manifest = build(args.out.resolve(), args.d4_zip.resolve())
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
