"""Build the four Drive-backed Colab notebook and ZIP pairs."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import tempfile
import textwrap
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


FAMILIES = (
    ("Regression", "Hồi quy v4", "regression/colab/v4/d4_20261202",
     "train_models_v4.py", "reg_v4.verify_run.verify_regression_run", "run_1", "Regression", True),
    ("Weighted", "Weighted Loss v2", "regression/colab/weighted_v2/wd4_20261202",
     "run_weighted_v2.py", "wl_v2.verify_run.verify_weighted_run", "wl_run_1", "Weighted", False),
    ("Classfication", "Classification v2", "classification/colab/v2/cd6_20261202",
     "run_classification_v2.py", "cls_v2.verify_run.verify_classification_run", "cls_run_1", "Classification", True),
    ("DeepLearning", "Deep Learning v2", "deep_learning/colab/v2/dd4_20261202",
     "run_dl_v2.py", "dl_v2.verify_run.verify_dl_run", "dl_run_1", "DeepLearning", True),
)



README = '''# FinalBuild · Chạy trên Colab

1. Tải **nguyên thư mục FinalBuild** lên **MyDrive/CAPSTONE/**. Mỗi thư mục con cần giữ chung một notebook và một ZIP.
2. Mở từng notebook bằng Colab theo thứ tự trong bảng. Bấm **Run all** một lần cho mỗi notebook và cấp quyền Drive nếu Colab hỏi.
3. Chờ Regression hiện **Đã xác minh gói kết quả** trước khi chạy ba notebook sau.

| Thứ tự | Notebook | Runtime | Thư mục kết quả mặc định trong FinalBuild |
|---|---|---|---|
| 1 | [Regression](Regression/Regression.ipynb) | Ưu tiên GPU, hỗ trợ CPU | `Regression/run_1/` |
| 2 | [Weighted](Weighted/Weighted.ipynb) | CPU | `Weighted/wl_run_1/` |
| 3 | [Classification](Classfication/Classification.ipynb) | GPU | `Classfication/cls_run_1/` |
| 4 | [DeepLearning](DeepLearning/DeepLearning.ipynb) | GPU | `DeepLearning/dl_run_1/` |

Dataset đọc từ `MyDrive/CAPSTONE/Datasets/ds_20261201_off2/`. Notebook chia bốn cell gồm cấu hình, gắn Drive và kiểm ZIP, cài thư viện trong môi trường Python riêng, rồi huấn luyện và lưu kết quả. **Run all** thực thi cả bốn cell.

- Regression chạy official h1, h3, h14. Bật **RUN_RESEARCH_H7** trong notebook Regression nếu muốn chạy thêm h7. Weighted Loss trong bộ này đánh giá h1 và h3.
- Bộ dùng các bản mã `d4`, `wd4`, `cd6` và `dd4`. Ba notebook sau mặc định đọc `Regression/run_1/` và xác minh manifest gốc của `d4`.
- Nếu có kết quả tương thích từ lần chạy trước trong `CAPSTONE/<Họ>/`, notebook xác minh rồi chép sang FinalBuild. Journal đã có dữ liệu được dùng lại tại chỗ để giữ lịch sử chấm TEST. Lượt mới lưu journal, cache và checkpoint trong các thư mục tương ứng.
- Nếu bản Regression hoặc journal trên Drive thiếu tệp, notebook hạ nguồn thử khôi phục một bản sao cục bộ bằng các tệp có checksum khớp. Nếu vẫn thiếu bản gốc hoặc marker hợp lệ, giữ `Regression/run_1/` và `Regression/_journal/` để đối chiếu.
- Khi chạy lại notebook, kết quả đã xuất sẽ được xác minh. Nếu có horizon chưa hoàn tất, notebook báo lỗi và giữ báo cáo. Log và hiện vật còn lại của lượt lỗi được lưu trong thư mục `_failed/` của họ tương ứng nếu Drive vẫn ghi được.
- Nếu gặp **AUDIT** hoặc có marker TEST ở cả hai journal của cùng họ, giữ log và cả hai thư mục để đối chiếu. Sau khi chuyển sang FinalBuild, dùng bộ này cho các lượt tiếp theo để mọi lượt cùng nhìn thấy journal đang dùng.
'''


def canonical_json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_zip(path, members):
    with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=9) as zip_file:
        for name, data in sorted(members.items()):
            info = ZipInfo(name, date_time=(2026, 12, 2, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            zip_file.writestr(info, data)


def make_notebook(folder, title, filename, archive, digest, run_id, gpu):
    data = 'ds_20261201_off2'
    if folder == "Regression":
        instructions = ("Chọn GPU nếu Colab có thể cấp. "
                        "Bật **RUN_RESEARCH_H7** nếu muốn chạy thêm h7.")
        options = 'RUN_RESEARCH_H7 = False # @param {type:"boolean"}\n'
        optional_args = '    if RUN_RESEARCH_H7:\n        args.append("--research-h7")\n'
    else:
        hardware = "CPU" if folder == "Weighted" else "GPU"
        instructions = f"Chạy sau khi Regression đã xác minh kết quả. Runtime dùng **{hardware}**."
        options = 'REG_RUN_ID = "run_1" # @param {type:"string"}\n'
        optional_args = '    args += ["--reg-run-id", REG_RUN_ID]\n'

    config_cell = (
        '# @title 1. Cấu hình lượt chạy\n'
        f'RUN_ID = {json.dumps(run_id)} # @param {{type:"string"}}\n'
        + options
    )
    drive_cell = textwrap.dedent(f'''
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
        archive = capstone / "FinalBuild" / "{folder}" / "{archive}"
        if not archive.is_file():
            raise FileNotFoundError(f"Không thấy ZIP trên Drive: {{archive}}")

        archive_bytes = archive.read_bytes()
        if hashlib.sha256(archive_bytes).hexdigest() != "{digest}":
            raise RuntimeError(f"ZIP sai checksum: {{archive}}")

        workspace_owner = tempfile.TemporaryDirectory(prefix="finalbuild-", dir="/content")
        workspace = Path(workspace_owner.name)
        with ZipFile(io.BytesIO(archive_bytes)) as package:
            package.extractall(workspace / "bundle")
        bundle = workspace / "bundle"
        print(f"Đã kiểm và giải nén: {{archive.name}}")
    ''').lstrip()
    install_cell = textwrap.dedent('''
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
    train_cell = (
        textwrap.dedent('''
            # @title 4. Huấn luyện và lưu kết quả
            if not globals().get("dependencies_ready"):
                raise RuntimeError("Hãy hoàn tất Cell 2 và Cell 3 trước.")

            with tempfile.TemporaryDirectory(prefix="run-", dir=workspace) as scratch:
                args = ["--capstone-dir", str(capstone), "--work-dir", scratch, "--run-id", RUN_ID]
        ''').lstrip()
        + optional_args
        + '    run_step(model_python, "run_finalbuild.py", args)\n'
    )
    steps = [
        ("configure", config_cell, {"cellView": "form"}),
        ("mount-and-check", drive_cell, {}),
        ("install-deps", install_cell, {}),
        ("train-and-save", train_cell, {}),
    ]
    for cell_id, source, _ in steps:
        compile(source, f"{filename}:{cell_id}", "exec")
    metadata = {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python"},
        "colab": {"provenance": [], "name": filename},
    }
    if gpu:
        metadata["accelerator"] = "GPU"
        metadata["colab"]["gpuType"] = "T4"
    return {
        "cells": [
            {"cell_type": "markdown", "id": "instructions", "metadata": {},
             "source": (f"# {title}\n\n"
                        f"Đặt notebook và ZIP trong `MyDrive/CAPSTONE/FinalBuild/{folder}/`. "
                        f"Bấm **Runtime → Run all** để chạy cả bốn bước và cấp quyền Drive khi được hỏi. {instructions}\n\n"
                        f"Dataset lấy từ `MyDrive/CAPSTONE/Datasets/{data}/`.\n").splitlines(keepends=True)},
            *[{"cell_type": "code", "id": cell_id, "metadata": options,
               "execution_count": None, "outputs": [], "source": source.splitlines(keepends=True)}
              for cell_id, source, options in steps],
        ],
        "metadata": metadata, "nbformat": 4, "nbformat_minor": 5,
    }


def make_family(ml, output, entry, upstream):
    folder, title, source_dir, script, verifier, run_id, legacy, gpu = entry
    source = ml / source_dir
    manifest = json.loads((source / "NOTEBOOK_MANIFEST.json").read_bytes())
    old_bytes = (source / manifest["notebook"]).read_bytes()
    assert hashlib.sha256(old_bytes).hexdigest() == manifest["notebook_sha256"]
    if upstream is not None:
        assert manifest["upstream"] == {
            "delivery_id": upstream["delivery_id"], "notebook_sha256": upstream["notebook_sha256"],
        }

    embedded = {}
    for cell in json.loads(old_bytes)["cells"]:
        text = "".join(cell["source"])
        if not text.startswith("%%writefile "):
            continue
        target, _, body = text.partition("\n")
        rel = target.split("/", 3)[3]
        assert PurePosixPath(rel).as_posix() == rel and ".." not in PurePosixPath(rel).parts
        if rel == "upstream_notebook_manifest.json.b64":
            rel = rel.removesuffix(".b64")
            body = base64.b64decode(body.strip(), validate=True)
        else:
            body = body.encode("utf-8")
        assert rel not in embedded
        embedded[rel] = body
    lineage = manifest["lineage"]
    assert json.loads(embedded["lineage.json"]) == lineage
    for rel, expected in lineage["code"]["files"].items():
        raw = embedded[rel].replace(b"\r\n", b"\n").replace(b"\r", b"\n").rstrip(b"\n")
        assert hashlib.sha256(raw + b"\n" if raw else b"").hexdigest() == expected, (folder, rel)
    extras = {"lineage.json"} if upstream is None else {"lineage.json", "upstream_notebook_manifest.json"}
    assert set(embedded) == set(lineage["code"]["files"]) | extras
    if upstream is not None:
        original = ml / FAMILIES[0][2] / "NOTEBOOK_MANIFEST.json"
        assert embedded["upstream_notebook_manifest.json"] == original.read_bytes()
    assert f"scripts/{script}" in embedded

    spec = {
        "folder": folder, "legacy_folder": legacy, "family": lineage["family"],
        "delivery_id": manifest["delivery_id"], "script": script, "verifier": verifier,
    }
    requirements = {k: f"{k}=={v}" for k, v in lineage["env_policy"]["pinned"].items() if k != "torch"}
    for name, lower_bound in (("pyarrow", "14"), ("pyyaml", "6"), ("joblib", "1.3")):
        requirements.setdefault(name, f"{name}>={lower_bound}")

    target = output / folder
    target.mkdir()
    archive = f"code_{manifest['delivery_id']}.zip"
    files = {f"pkg/{name}": contents for name, contents in embedded.items()}
    files.update({
        "package.json": canonical_json(spec),
        "requirements.txt": ("\n".join(requirements.values()) + "\n").encode(),
    })
    for name in ("install_deps.py", "run_finalbuild.py", "recover_regression.py"):
        data = Path(__file__).with_name(name).read_bytes()
        compile(data, name, "exec")
        files[name] = data
    write_zip(target / archive, files)
    digest = hashlib.sha256((target / archive).read_bytes()).hexdigest()
    filename = ("Classification" if folder == "Classfication" else folder) + ".ipynb"
    notebook = make_notebook(folder, title, filename, archive, digest, run_id, gpu)
    (target / filename).write_bytes(canonical_json(notebook))
    print(f"{folder}: {filename}, {archive}, {len(lineage['code']['files'])} tệp mã, SHA-256 {digest}")
    return manifest


def main():
    ml = Path(__file__).resolve().parents[1]
    root = ml.parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=root / "outputs" / "FinalBuild")
    target = parser.parse_args().out.resolve()
    if target.exists():
        raise FileExistsError(f"Thư mục đích đã tồn tại: {target}")
    with tempfile.TemporaryDirectory(prefix=".finalbuild-stage-", dir=target.parent) as temporary:
        staging = Path(temporary) / "FinalBuild"
        staging.mkdir()
        upstream = make_family(ml, staging, FAMILIES[0], None)
        for family in FAMILIES[1:]:
            make_family(ml, staging, family, upstream)
        (staging / "README.md").write_bytes(README.encode("utf-8"))
        staging.rename(target)


if __name__ == "__main__":
    main()

