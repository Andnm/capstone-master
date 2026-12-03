"""Dung bo giao `FinalBuild_v2` cho weighted_ext_v1 (WX-PROTO-v1 + erratum 1, 2). Cay ra DUNG ba tep: `<out>/README.md` va `<out>/Weighted_h7_h14/{Weighted_h7_h14.ipynb, code_<delivery>.zip}`.

    python build_colab_notebook.py --out <thu muc MOI>/FinalBuild_v2 --delivery-id wx3_20261203

Fail-closed: `NOTEBOOK_MANIFEST.json` cua goi hoi quy d4 (da chay official) phai dung SHA byte + aggregate + config ghim trong `configs/wx_v1.yaml` (goi mang NGUYEN byte); moi tep ma chung voi d4
phai trung SHA d4; ba tep protocol phai dung SHA. Ma nhung gom module `wl_v2` byte-identical voi wd2/wd4 (khong gom wl_v2/config.py va wl_v2/verify_run.py) + `wx_v1/*`.
Vo chay: `run_finalbuild_wx.py` (tien kiem chi doc -> train) + tien ich FinalBuild. Cung trang thai git => cung byte (ZIP timestamp co dinh).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

PKG_DIR = Path(__file__).resolve().parents[1]
REG_DIR = PKG_DIR.parent
V4_DIR = REG_DIR / "v4"
WL_DIR = REG_DIR / "weighted_v2"
ML_DIR = REG_DIR.parent
SHARED_DIR = ML_DIR / "shared"
FINALBUILD_DIR = ML_DIR / "finalbuild"
WORKSPACE = ML_DIR.parents[1]
for _p in (PKG_DIR, WL_DIR, V4_DIR, REG_DIR, SHARED_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RB = _load_module("regression_v4_builder", V4_DIR / "scripts" / "build_colab_notebook.py")     # danh sach tep dataset_builder + trang thai git
FB = _load_module("finalbuild_builder", FINALBUILD_DIR / "build.py")                          # write_zip tat dinh + canonical_json

from reg_v4.contract import DEFAULT_CONFIG_V4, load_config_v4  # noqa: E402
from reg_v4.lineage import aggregate_sha256, build_lineage, normalized_bytes  # noqa: E402
from wx_v1.common import CEILING, FAMILY  # noqa: E402
from wx_v1.config import DEFAULT_CONFIG, load_config  # noqa: E402

D4_MANIFEST = REG_DIR / "colab" / "v4" / "d4_20261202" / "NOTEBOOK_MANIFEST.json"
PROTOCOL_FILES = {
    "discuss/final-retrain-20261130/artifacts/wx/WX_PROTOCOL_v1.md": "c3944e68ec1ea21129992daf6938c6f2fdc89668f914e94d5e39eaf86408ab32",
    "discuss/final-retrain-20261130/artifacts/wx/WX_PROTOCOL_v1_ERRATUM1.md": "32786f055082a1e0805fa08058c1f598a4a336f8f86af98439adf45ec5948078",
    "discuss/finalbuild-results-20261203/artifacts/wx/WX_PROTOCOL_v1_ERRATUM2.md": "700d8d6c44fbd66186665115461b5723b91e0baa1f19dbeaccf57076005b4d66",
}
FOLDER = "Weighted_h7_h14"
NOTEBOOK = "Weighted_h7_h14.ipynb"
RUN_ID = "wx_run_1"
# module wl_v2 duoc nhung NGUYEN VEN (SHA trung lineage wd2/wd4): khong gom config.py (wx co config rieng) va verify_run.py (wx co verifier rieng)
WL_REUSED = ("__init__", "bootstrap", "common", "decision", "diagnostics", "fitting", "folds", "metrics", "runner", "selection", "upstream", "weights")
WRAPPER_FILES = {"install_deps.py": FINALBUILD_DIR / "install_deps.py", "run_finalbuild.py": FINALBUILD_DIR / "run_finalbuild.py",
                 "recover_regression.py": FINALBUILD_DIR / "recover_regression.py", "run_finalbuild_wx.py": PKG_DIR / "scripts" / "run_finalbuild_wx.py"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def code_files() -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted((REG_DIR / "training").glob("*.py")):
        files[f"training/{path.name}"] = path
    for name in RB.BUILDER_FILES:
        files[f"dataset_builder/{name}"] = SHARED_DIR / "dataset_builder" / name
    for path in sorted((V4_DIR / "reg_v4").glob("*.py")):
        files[f"reg_v4/{path.name}"] = path
    for path in sorted((V4_DIR / "family_common").glob("*.py")):
        files[f"family_common/{path.name}"] = path
    for name in WL_REUSED:
        files[f"wl_v2/{name}.py"] = WL_DIR / "wl_v2" / f"{name}.py"
    for path in sorted((PKG_DIR / "wx_v1").glob("*.py")):
        files[f"wx_v1/{path.name}"] = path
    files["scripts/run_weighted_ext_v1.py"] = PKG_DIR / "scripts" / "run_weighted_ext_v1.py"
    files["scripts/verify_weighted_ext_run.py"] = PKG_DIR / "scripts" / "verify_weighted_ext_run.py"
    files["configs/wx_v1.yaml"] = DEFAULT_CONFIG
    files["configs/train_v4.yaml"] = DEFAULT_CONFIG_V4
    missing = [k for k, v in files.items() if not v.is_file()]
    if missing:
        raise FileNotFoundError(f"thieu tep nguon: {missing}")
    return files


def upstream_manifest(cfg: dict[str, Any], path: Path | None = None) -> tuple[bytes, dict[str, Any]]:
    """Byte goc NOTEBOOK_MANIFEST.json cua goi hoi quy da chay; phai khop DUNG ba pin trong cau hinh wx."""
    raw = Path(path or D4_MANIFEST).read_bytes()
    manifest = json.loads(raw)
    pins = cfg["upstream"]
    got = {"notebook_manifest_sha256": _sha(raw), "lineage_aggregate_sha256": manifest["lineage"]["code"]["aggregate_sha256"], "config_sha256": manifest["lineage"]["config_sha256"]}
    bad = sorted(key for key, value in got.items() if value != pins[key])
    if bad:
        raise SystemExit(f"NOTEBOOK_MANIFEST hoi quy khong khop pin trong configs/wx_v1.yaml: {bad}")
    return raw, manifest


def embedded_sources(upstream: dict[str, Any]) -> dict[str, bytes]:
    sources = {rel: normalized_bytes(path.read_bytes()) for rel, path in sorted(code_files().items())}
    shared = upstream["lineage"]["code"]["files"]
    drift = sorted(rel for rel, data in sources.items() if rel in shared and _sha(data) != shared[rel])
    if drift:
        raise SystemExit(f"ma chung voi goi hoi quy da chay bi lech (goi wx phai dung dung byte do): {drift}")
    return sources


def protocol_files() -> dict[str, str]:
    for rel, expected in PROTOCOL_FILES.items():
        if _sha((WORKSPACE / rel).read_bytes()) != expected:
            raise SystemExit(f"tep protocol khac SHA da PASS PLAN-LOCK: {rel}")
    return dict(PROTOCOL_FILES)


def package_members(delivery_id: str) -> tuple[dict[str, bytes], dict[str, Any], dict[str, Any]]:
    """Noi dung ZIP: pkg/* (ma co lineage + manifest upstream dung byte) + vo chay. Tra (members, lineage, cfg)."""
    reg_cfg = load_config_v4()
    cfg = load_config(reg_cfg=reg_cfg)
    raw, upstream = upstream_manifest(cfg)
    sources = embedded_sources(upstream)
    lineage = build_lineage(
        code_root=Path("/"), relative_files=[], family=FAMILY, delivery_id=delivery_id, config_sha256=cfg["config_sha256"], dataset_pin=cfg["dataset_pin"],
        protocol={"plan_lock": "WX-PROTO-v1 + erratum 1 + erratum 2", "protocol_sha256": protocol_files(),
                  "upstream_delivery": {"delivery_id": upstream["delivery_id"], "notebook_sha256": upstream["notebook_sha256"], "notebook_manifest_sha256": _sha(raw),
                                        "lineage_aggregate_sha256": upstream["lineage"]["code"]["aggregate_sha256"]},
                  "claim_ceiling": {str(h): c for h, c in CEILING.items()}},
        env_policy={"pinned": cfg["environment"]["expected_versions"], "record_only": cfg["environment"].get("record_only", [])}, source=RB._git_state())
    lineage["code"]["files"] = {rel: _sha(data) for rel, data in sources.items()}
    lineage["code"]["aggregate_sha256"] = aggregate_sha256(lineage["code"]["files"])
    requirements = {name: f"{name}=={version}" for name, version in cfg["environment"]["expected_versions"].items()}
    for name, lower_bound in (("pyarrow", "14"), ("pyyaml", "6"), ("joblib", "1.3")):
        requirements.setdefault(name, f"{name}>={lower_bound}")
    spec = {"folder": FOLDER, "family": FAMILY, "delivery_id": delivery_id, "script": "run_weighted_ext_v1.py", "verifier": "wx_v1.verify_run.verify_weighted_ext_run"}
    members = {f"pkg/{rel}": data for rel, data in sources.items()}
    members["pkg/lineage.json"] = FB.canonical_json(lineage)
    members["pkg/upstream_notebook_manifest.json"] = raw
    members["package.json"] = FB.canonical_json(spec)
    members["requirements.txt"] = ("\n".join(requirements.values()) + "\n").encode()
    for name, path in WRAPPER_FILES.items():
        data = normalized_bytes(path.read_bytes())
        compile(data, name, "exec")
        members[name] = data
    return members, lineage, cfg


def make_notebook(archive: str, digest: str, dataset: str) -> dict[str, Any]:
    configure = (
        '# @title 1. Cấu hình lượt chạy\n'
        f'RUN_ID = {json.dumps(RUN_ID)} # @param {{type:"string"}}\n'
        'PREFLIGHT_ONLY = True # @param {type:"boolean"}\n'
    )
    mount = textwrap.dedent(f'''
        # @title 2. Gắn Drive và kiểm ZIP
        import hashlib
        import io
        import tempfile
        from pathlib import Path
        from zipfile import ZipFile

        from google.colab import drive

        bundle = None
        dependencies_ready = False
        preflight_passed = False
        previous_workspace = globals().pop("workspace_owner", None)
        if previous_workspace is not None:
            previous_workspace.cleanup()

        drive.mount("/content/drive")
        capstone = Path("/content/drive/MyDrive/CAPSTONE")
        archive = capstone / "FinalBuild_v2" / "{FOLDER}" / "{archive}"
        if not archive.is_file():
            raise FileNotFoundError(f"Không thấy ZIP trên Drive: {{archive}}")

        archive_bytes = archive.read_bytes()
        if hashlib.sha256(archive_bytes).hexdigest() != "{digest}":
            raise RuntimeError(f"ZIP sai checksum: {{archive}}")

        workspace_owner = tempfile.TemporaryDirectory(prefix="finalbuild-wx-", dir="/content")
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
    check = textwrap.dedent('''
        # @title 4. Tiền kiểm (chỉ đọc Drive, chưa train)
        preflight_passed = False
        if not globals().get("dependencies_ready"):
            raise RuntimeError("Hãy hoàn tất Cell 2 và Cell 3 trước.")

        def run_wx(stage):
            run_step(model_python, "run_finalbuild_wx.py", ["--capstone-dir", str(capstone), "--work-dir", str(workspace / "data"),
                                                           "--run-id", RUN_ID, "--stage", stage])

        run_wx("preflight")
        preflight_passed = True
        print("TIỀN KIỂM ĐẠT.")
    ''').lstrip()
    train = textwrap.dedent('''
        # @title 5. Huấn luyện h7/h14 và lưu kết quả
        if not globals().get("preflight_passed"):
            raise RuntimeError("Cell 4 chưa đạt tiền kiểm.")
        if PREFLIGHT_ONLY:
            print("PREFLIGHT_ONLY đang bật: CHƯA train và chưa ghi gì lên Drive.")
            print("Muốn chạy thật: bỏ chọn PREFLIGHT_ONLY ở Cell 1, chạy lại Cell 1 rồi Cell 5.")
        else:
            run_wx("train")
    ''').lstrip()
    steps = [("configure", configure, {"cellView": "form"}), ("mount-and-check", mount, {}), ("install-deps", install, {}), ("preflight", check, {}), ("train-and-save", train, {})]
    for cell_id, source, _ in steps:
        compile(source, f"{NOTEBOOK}:{cell_id}", "exec")
    intro = ("# Weighted Loss bổ sung h7 và h14\n\n"
             f"Đặt notebook và ZIP trong `MyDrive/CAPSTONE/FinalBuild_v2/{FOLDER}/`. Runtime **CPU**. Dataset lấy từ `MyDrive/CAPSTONE/Datasets/{dataset}/`.\n\n"
             "Lần đầu bấm **Runtime → Run all**: `PREFLIGHT_ONLY` đang bật nên notebook chỉ tiền kiểm. Khi thấy **TIỀN KIỂM ĐẠT**, bỏ chọn `PREFLIGHT_ONLY` ở Cell 1, "
             "chạy lại Cell 1 rồi Cell 5. Chỉ chạy một phiên của notebook này tại một thời điểm.\n")
    return {
        "cells": [{"cell_type": "markdown", "id": "instructions", "metadata": {}, "source": intro.splitlines(keepends=True)},
                  *[{"cell_type": "code", "id": cell_id, "metadata": options, "execution_count": None, "outputs": [], "source": source.splitlines(keepends=True)}
                    for cell_id, source, options in steps]],
        "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                     "colab": {"provenance": [], "name": NOTEBOOK}},
        "nbformat": 4, "nbformat_minor": 5,
    }


def readme_text(delivery_id: str, archive: str, zip_sha: str, notebook_sha: str, lineage: dict[str, Any], cfg: dict[str, Any]) -> str:
    up = lineage["protocol"]["upstream_delivery"]
    protocol = "\n".join(f"- `{Path(rel).name}` `{sha}`" for rel, sha in lineage["protocol"]["protocol_sha256"].items())
    return f"""# FinalBuild_v2 · Weighted Loss bổ sung h7 và h14

Bộ này chỉ thêm một thí nghiệm chưa chạy: huấn luyện có trọng số cho h7 và h14. Các kết quả trong `FinalBuild` giữ nguyên, không chạy lại.

## Chạy

1. Tải **nguyên thư mục FinalBuild_v2** lên `MyDrive/CAPSTONE/`.
2. Drive cần sẵn: `Datasets/{cfg['dataset_pin']['dataset_version']}/` và `FinalBuild/Regression/` với `run_1/`, `run_1_h7/`, `_journal/`.
3. Mở [Weighted_h7_h14.ipynb]({FOLDER}/{NOTEBOOK}) bằng Colab, runtime **CPU**.
4. **Run all** lần đầu: chỉ tiền kiểm (`PREFLIGHT_ONLY` bật sẵn), không train, không ghi gì lên Drive.
5. Khi Cell 4 in **TIỀN KIỂM ĐẠT**: bỏ chọn `PREFLIGHT_ONLY` ở Cell 1, chạy lại Cell 1 rồi Cell 5. Chỉ mở **một phiên** của notebook này tại một thời điểm.

## Kết quả

- Nằm ở `MyDrive/CAPSTONE/FinalBuild_v2/{FOLDER}/{RUN_ID}/`. Gửi lại thư mục này cùng `FinalBuild/Weighted/_journal/`.
- Chạy lại notebook khi kết quả đã có: chỉ xác minh, không train, không ghi đè.
- Lượt train lỗi: log và hiện vật ở `{FOLDER}/_failed/`.
- Gặp **AUDIT**: dừng. Không đổi `RUN_ID`, không xóa hay sửa journal; gửi log và các thư mục journal để đối chiếu.
- Tiền kiểm báo thiếu hoặc sai upstream: chưa có gì được train hay ghi; kiểm lại các thư mục ở mục 2.

## Đọc kết quả

- h7 dùng đối chứng từ hồi quy research, α trong {{1, 2, 4, 8}} chọn trên OOF; trần `{CEILING[7]}`. h14 là một cấu hình cố định α=2; trần `{CEILING[14]}`.
- `C0-OOF` hoặc `C0-VAL` (trọng số không qua điều kiện, không mở TEST) là kết quả hợp lệ.
- Kết quả không đổi bảng official và không đổi model phục vụ.

## Thông tin kiểm

- Delivery `{delivery_id}`, lineage aggregate `{lineage['code']['aggregate_sha256']}`, config `{cfg['config_sha256']}`.
- `{FOLDER}/{archive}` SHA-256 `{zip_sha}`
- `{FOLDER}/{NOTEBOOK}` SHA-256 `{notebook_sha}`
- Upstream hồi quy `{up['delivery_id']}`: manifest `{up['notebook_manifest_sha256']}`, aggregate `{up['lineage_aggregate_sha256']}`.
- Protocol:
{protocol}
"""


def build(out: Path, delivery_id: str) -> dict[str, str]:
    if out.exists():
        raise FileExistsError(f"Thư mục đích đã tồn tại (không ghi đè): {out}")
    members, lineage, cfg = package_members(delivery_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".wx-stage-", dir=out.parent) as temporary:
        stage = Path(temporary) / out.name
        target = stage / FOLDER
        target.mkdir(parents=True)
        archive = f"code_{delivery_id}.zip"
        FB.write_zip(target / archive, members)
        zip_sha = _sha((target / archive).read_bytes())
        (target / NOTEBOOK).write_bytes(FB.canonical_json(make_notebook(archive, zip_sha, cfg["dataset_pin"]["dataset_version"])))
        notebook_sha = _sha((target / NOTEBOOK).read_bytes())
        (stage / "README.md").write_bytes(readme_text(delivery_id, archive, zip_sha, notebook_sha, lineage, cfg).encode("utf-8"))
        readme_sha = _sha((stage / "README.md").read_bytes())
        stage.rename(out)
    return {"zip": zip_sha, "notebook": notebook_sha, "readme": readme_sha, "lineage_aggregate": lineage["code"]["aggregate_sha256"], "config": cfg["config_sha256"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--delivery-id", required=True)
    args = parser.parse_args(argv)
    try:
        result = build(args.out.resolve(), args.delivery_id)
    except FileExistsError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
