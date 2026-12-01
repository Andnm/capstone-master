"""Sinh MOT notebook Colab tu chua cho dl_v2 (deep learning v2) (quy uoc `ml/COLAB.md`): cai ghim -> kiem -> Drive (dataset + KET QUA hoi quy upstream) -> `%%writefile` ma + lineage -> xac minh upstream
(cau truc) -> chay -> chep + xac minh -> ket qua ra Drive.

    python build_colab_notebook.py --out <thu muc giao hang> --delivery-id dd1_20261202 --upstream-manifest <NOTEBOOK_MANIFEST.json cua goi hoi quy DA PASS>

`--upstream-manifest` ghim goi hoi quy (delivery_id + lineage aggregate + config) vao notebook: cau truc run hoi quy phai khop (fail-closed). SHA notebook/delivery_id do ben ngoai cap.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

PKG_DIR = Path(__file__).resolve().parents[1]                                    # ml/deep_learning/v2
ML_DIR = PKG_DIR.parents[1]
REG_DIR = ML_DIR / "regression"
V4_DIR = REG_DIR / "v4"
SHARED_DIR = ML_DIR / "shared"
for _p in (PKG_DIR, V4_DIR, REG_DIR, SHARED_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_spec = importlib.util.spec_from_file_location("regression_v4_builder", V4_DIR / "scripts" / "build_colab_notebook.py")
RB = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = RB
_spec.loader.exec_module(RB)                                                      # tai dung nguyen ham tien ich cua builder hoi quy (cell/lineage/git)

from reg_v4.contract import DEFAULT_CONFIG_V4, load_config_v4  # noqa: E402
from reg_v4.lineage import aggregate_sha256, build_lineage, normalized_bytes  # noqa: E402
from dl_v2.config import DEFAULT_CONFIG, load_config  # noqa: E402

FAMILY = "dl_v2"

PKG_ROOT = "/content/dl_v2_pkg"
DRIVE_DATASETS = "/content/drive/MyDrive/CAPSTONE/Datasets"
DRIVE_REG = "/content/drive/MyDrive/CAPSTONE/Regression"
DRIVE_OUT = "/content/drive/MyDrive/CAPSTONE/DeepLearning"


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
    for path in sorted((PKG_DIR / "dl_v2").glob("*.py")):
        files[f"dl_v2/{path.name}"] = path
    files["scripts/run_dl_v2.py"] = PKG_DIR / "scripts" / "run_dl_v2.py"
    files["scripts/verify_dl_run.py"] = PKG_DIR / "scripts" / "verify_dl_run.py"
    files["configs/dl_v2.yaml"] = DEFAULT_CONFIG
    files["configs/train_v4.yaml"] = DEFAULT_CONFIG_V4
    missing = [k for k, v in files.items() if not v.is_file()]
    if missing:
        raise FileNotFoundError(f"thieu tep nguon: {missing}")
    return files


def _wf(rel: str, text: str) -> dict[str, Any]:
    return RB._cell_code(f"%%writefile {PKG_ROOT}/{rel}\n{text.rstrip(chr(10))}\n")


def build_notebook(delivery_id: str, upstream_manifest: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    reg_cfg = load_config_v4()
    cfg = load_config(reg_cfg=reg_cfg)
    files = code_files()
    up_pin = {"delivery_id": upstream_manifest["delivery_id"], "notebook_sha256": upstream_manifest.get("notebook_sha256"),
              "lineage": {"code": {"aggregate_sha256": upstream_manifest["lineage"]["code"]["aggregate_sha256"]}, "config_sha256": upstream_manifest["lineage"]["config_sha256"]}}
    if up_pin["lineage"]["config_sha256"] != cfg["upstream"]["config_sha256"]:
        raise SystemExit("NOTEBOOK_MANIFEST hoi quy co config_sha256 khac `upstream.config_sha256` cua DL")
    lineage = build_lineage(
        code_root=Path("/"), relative_files=[], family=FAMILY, delivery_id=delivery_id, config_sha256=cfg["config_sha256"], dataset_pin=cfg["dataset_pin"],
        protocol={"plan_lock": "DL_V2_PLAN_LOCK_CANDIDATE_r1.md SHA 0229d17f...01f8 + GPT 50", "upstream_delivery": up_pin,
                  "claim_ceiling": {"1": "C3_if_confirmed", "3": "C3_if_confirmed", "14": "fixed_not_tuned"}},
        env_policy={"pinned": cfg["environment"]["expected_versions"], "record_only": cfg["environment"].get("record_only", [])}, source=RB._git_state())
    lineage["code"]["files"] = {rel: hashlib.sha256(normalized_bytes(path.read_bytes())).hexdigest() for rel, path in sorted(files.items())}
    lineage["code"]["aggregate_sha256"] = aggregate_sha256(lineage["code"]["files"])
    pins = cfg["environment"]["expected_versions"]
    cells: list[dict[str, Any]] = []
    cells.append(RB._cell_md(
        f"# Deep learning v2 (MLP/LSTM/Transformer) — h1/h3 (CV), h14 (FIXED) — delivery `{delivery_id}`\n\nNotebook tu du (quy uoc `ml/COLAB.md`): ma nhung bang `%%writefile`, lineage nhung va verify truoc khi chay; Drive CHI chua dataset + "
        "KET QUA hoi quy upstream + ket qua DL + kho don vi fit (resume). **Chay sau notebook hoi quy** (cung phien hoac phien sau; thu muc ket qua hoi quy `RUN` phai ton tai tren Drive). Chi tiet: `HANDOFF.md`.\n"))
    cells.append(RB._cell_code(
        "import os, sys, subprocess, importlib.metadata as md\n" f"PINS = {json.dumps(pins)}\n"
        "def have(n):\n    try: return md.version(n)\n    except md.PackageNotFoundError: return None\n"
        "torch_want = PINS[\"torch\"]\nneed_torch = have(\"torch\") != torch_want\n"
        "need = [f\"{n}=={v}\" for n, v in PINS.items() if n != \"torch\" and have(n) != v]\n"
        "if need_torch:\n    subprocess.check_call([sys.executable, \"-m\", \"pip\", \"install\", \"-q\", \"torch==\" + torch_want.split(\"+\")[0], \"--index-url\", \"https://download.pytorch.org/whl/\" + torch_want.split(\"+\")[1]])\n"
        "if need:\n    subprocess.check_call([sys.executable, \"-m\", \"pip\", \"install\", \"-q\", *need, \"pyyaml>=6\", \"joblib>=1.3\"])\n"
        "if need_torch or need:\n    print(\"Da cai:\", ([torch_want] if need_torch else []) + need, \"- session tu khoi dong lai, chay tiep tu Cell 2.\")\n    os.kill(os.getpid(), 9)\n"
        "print(\"Phien ban da dung ghim.\")\n"))
    cells.append(RB._cell_code(
        "import importlib.metadata as md, platform\nbad = {n: (v, md.version(n)) for n, v in PINS.items() if md.version(n) != v}\nassert not bad, f\"Lech phien ban ghim: {bad}\"\n"
        "print(\"python\", platform.python_version(), \"(chi ghi nhan)\")\n"))
    cells.append(RB._cell_code(
        "import subprocess\nout = subprocess.run([\"nvidia-smi\", \"-L\"], capture_output=True, text=True).stdout\nassert out.strip(), \"KHONG co GPU: runtime phai la GPU (DL official bat buoc CUDA that; khong CPU fallback)\"\nprint(out)\n"))
    cells.append(RB._cell_code(
        "from google.colab import drive\ndrive.mount(\"/content/drive\")\n"
        f"DATASET_NAME = \"{cfg['dataset_pin']['dataset_version']}\"\nDATASET_SRC = \"{DRIVE_DATASETS}/\" + DATASET_NAME\n"
        "REG_RUN_ID = \"run_1\"                                           # TEN thu muc ket qua hoi quy tren Drive (phai da qua cell xac minh cuoi cua notebook hoi quy)\n"
        f"REG_RUN = \"{DRIVE_REG}/\" + REG_RUN_ID\nREG_JOURNAL_DRIVE = \"{DRIVE_REG}/_journal\"\n"
        "RUN_ID = \"dl_run_1\"                                             # DOI ten neu chay lai (thu muc ket qua da ton tai => tu choi, khong ghi de)\n"
        f"OUT_DRIVE = \"{DRIVE_OUT}/\" + RUN_ID\nJOURNAL_DRIVE = \"{DRIVE_OUT}/_journal\"          # journal BEN VUNG (khong phu thuoc RUN_ID; khong xoa/sua tay)\nUNITS_DRIVE = \"{DRIVE_OUT}/_units\"              # kho don vi fit (resume khi mat phien; khong xoa/sua tay)\n"
                "VERIFY_ONLY = False                                             # True CHI khi cell xac minh cuoi dung SAU khi da publish: chan chay/chep, chi xac minh lai OUT_DRIVE\n"
        "import os\nassert os.path.isdir(DATASET_SRC), f\"khong thay {DATASET_SRC}\"\nassert os.path.isdir(REG_RUN), f\"khong thay ket qua hoi quy {REG_RUN}\"\n"
        "if VERIFY_ONLY:\n    assert os.path.isdir(OUT_DRIVE), f\"VERIFY_ONLY=True nhung khong thay {OUT_DRIVE}\"\n"
        "else:\n    assert not os.path.exists(OUT_DRIVE), f\"{OUT_DRIVE} da ton tai - doi RUN_ID (khong ghi de); neu chi xac minh lai ban da publish: VERIFY_ONLY = True\"\n"))
    cells.append(RB._cell_code(f"import os\nfor d in {json.dumps(sorted({str(Path(rel).parent) for rel in files}))}:\n    os.makedirs(os.path.join(\"{PKG_ROOT}\", d), exist_ok=True)\nprint(\"da tao thu muc ma\")\n"))
    for rel, path in sorted(files.items()):
        cells.append(_wf(rel, normalized_bytes(path.read_bytes()).decode("utf-8")))
    cells.append(RB._cell_code(f"%%writefile {PKG_ROOT}/lineage.json\n{json.dumps(lineage, indent=1, sort_keys=True)}\n"))
    cells.append(RB._cell_code(f"%%writefile {PKG_ROOT}/upstream_notebook_manifest.json\n{json.dumps(up_pin, indent=1, sort_keys=True)}\n"))
    cells.append(RB._cell_code(
        "import json, shutil, os, sys\n" f"PKG = \"{PKG_ROOT}\"\nDATASET_DIR = \"/content/dataset/\" + DATASET_NAME\n"
        "if not os.path.isdir(DATASET_DIR):\n    shutil.copytree(DATASET_SRC, DATASET_DIR)\n"
        "lineage = json.load(open(PKG + \"/lineage.json\", encoding=\"utf-8\"))\n" f"assert lineage[\"delivery_id\"] == \"{delivery_id}\", lineage[\"delivery_id\"]\n"
        "sys.path[:0] = [PKG]\nfrom reg_v4.lineage import verify_lineage\n"
        f"info = verify_lineage(lineage, code_root=PKG, expect_family=\"{FAMILY}\", check_loaded_modules=False)\nprint(\"lineage OK:\", info[\"delivery_id\"], info[\"n_files\"], \"tep\", info[\"aggregate_sha256\"][:16])\n"
        "from reg_v4.verify_run import verify_run_structure\nUP_MANIFEST = PKG + \"/upstream_notebook_manifest.json\"\n"
        "up = verify_run_structure(REG_RUN, notebook_manifest=UP_MANIFEST, journal_root=REG_JOURNAL_DRIVE)     # CHI cau truc (khong doc Parquet du doan): khop goi hoi quy da ghim + journal hoi quy\n"
        "print(\"upstream cau truc OK:\", up[\"statuses\"], \"contract_complete=\", up[\"contract_complete\"])\n"))
    cells.append(RB._cell_code(
        "import subprocess, sys\n"
        "assert not VERIFY_ONLY, \"VERIFY_ONLY=True: khong chay; bo qua cell nay va cell chep, chay cell xac minh cuoi\"\n"
        "cmd = [sys.executable, \"-X\", \"utf8\", PKG + \"/scripts/run_dl_v2.py\", \"--dataset-dir\", DATASET_DIR, \"--regression-run-dir\", REG_RUN, \"--regression-journal-root\", REG_JOURNAL_DRIVE,\n"
        "       \"--regression-notebook-manifest\", UP_MANIFEST, \"--mode\", \"official\", \"--run-id\", RUN_ID, \"--lineage\", PKG + \"/lineage.json\", \"--code-root\", PKG, \"--output-root\", \"/content/out\",\n"
        "       \"--journal-root\", JOURNAL_DRIVE, \"--units-root\", UNITS_DRIVE, \"--device\", \"cuda\"]\n"
        "proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\nfor line in proc.stdout: print(line, end=\"\")\nrc = proc.wait()\nprint(\"EXIT CODE\", rc)\n"
        "assert rc != 5, \"AUDIT: journal ghi nhan nhan TEST da duoc mo (hoac provenance upstream khac marker) ma chua hoan tat - DUNG, gui log cho Claude/GPT (khong chay lai)\"\n"
        "assert rc in (0, 1), \"run DL khong thanh cong (loi tham so/dataset/upstream/moi truong); xem log\"\n"
        "if rc == 1: print(\"CANH BAO: co horizon FAILED/INCOMPLETE (bao cao van duoc giu; don vi fit da xong van con tren Drive) - xem h*_report.json; van chep + xac minh ket qua\")\n"))
    cells.append(RB._cell_code(
        "import shutil, os, uuid, json, sys\nsys.path[:0] = [PKG]\nfrom dl_v2.verify_run import verify_dl_run\nassert not VERIFY_ONLY, \"VERIFY_ONLY=True: khong chep\"\n"
        "def lineage_matches(run_dir):\n    return json.load(open(run_dir + \"/LINEAGE.json\", encoding=\"utf-8\"))[\"aggregate_sha256\"] == lineage[\"code\"][\"aggregate_sha256\"]\n"
        "src = f\"/content/out/{DATASET_NAME}/{RUN_ID}\"\nassert os.path.isdir(src), src\n"
        "baseline = verify_dl_run(src, journal_root=JOURNAL_DRIVE)           # (1) baseline cuc bo + journal CHI DOC, TRUOC khi publish\nassert lineage_matches(src), \"lineage cua run khac goi notebook\"\n"
        "print(\"baseline cuc bo HOP LE:\", baseline[\"statuses\"], baseline[\"claims\"])\n"
        "os.makedirs(os.path.dirname(OUT_DRIVE), exist_ok=True)\nassert not os.path.exists(OUT_DRIVE), f\"{OUT_DRIVE} da ton tai - doi RUN_ID, khong ghi de\"\n"
        "stage_root = f\"{os.path.dirname(OUT_DRIVE)}/.partial-{uuid.uuid4().hex[:8]}\"\nstage = f\"{stage_root}/{RUN_ID}\"\nshutil.copytree(src, stage)\n"
        "verify_dl_run(stage, journal_root=JOURNAL_DRIVE)                    # (2) kiem BAN CHEP truoc khi doi ten\nassert lineage_matches(stage), \"lineage ban chep khac goi\"\n"
        "os.rename(stage, OUT_DRIVE)\nshutil.rmtree(stage_root, ignore_errors=True)\nprint(\"da chep + xac minh ->\", OUT_DRIVE)\n"))
    cells.append(RB._cell_code(
        "# (3) Xac minh doc lap BAN DA PUBLISH + journal (CHI DOC). CHAY LAI MOT MINH duoc (khong chay lai DL): neu dung thi dat VERIFY_ONLY = True o Cell 3 roi chay lai cac cell khai bao + cell nay.\n"
        "import json, os, sys\nsys.path[:0] = [PKG]\nfrom dl_v2.verify_run import verify_dl_run\nassert os.path.isdir(OUT_DRIVE), f\"khong thay {OUT_DRIVE}\"\n"
        "summary = verify_dl_run(OUT_DRIVE, journal_root=JOURNAL_DRIVE)\n"
        "assert json.load(open(OUT_DRIVE + \"/LINEAGE.json\", encoding=\"utf-8\"))[\"aggregate_sha256\"] == lineage[\"code\"][\"aggregate_sha256\"], \"lineage cua run khac goi notebook\"\n"
        "print(json.dumps(summary, indent=1, default=str))\nprint(\"RUN HOP LE (toan ven) - gui thu muc\", OUT_DRIVE, \"cho Claude/GPT.\")\n"))
    notebook = {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                                              "colab": {"provenance": []}}, "nbformat": 4, "nbformat_minor": 5}
    return notebook, lineage


def handoff_text(delivery_id: str, manifest: dict[str, Any], cfg: dict[str, Any], up_pin: dict[str, Any]) -> str:
    return f"""# HANDOFF — deep learning v2 (delivery `{delivery_id}`)

**Notebook:** `{manifest['notebook']}` — SHA-256 `{manifest['notebook_sha256']}`. Ma nhung: {len(manifest['lineage']['code']['files'])} tep, tong hop `{manifest['lineage']['code']['aggregate_sha256']}`, config `{cfg['config_sha256']}`.
**Goi hoi quy upstream da ghim:** delivery `{up_pin['delivery_id']}`, lineage aggregate `{up_pin['lineage']['code']['aggregate_sha256']}`, config `{up_pin['lineage']['config_sha256']}` (run hoi quy phai khop, fail-closed).

## 1. Truoc khi chay
Drive co `MyDrive/CAPSTONE/Datasets/{cfg['dataset_pin']['dataset_version']}/` (nhu notebook hoi quy) va ket qua hoi quy `MyDrive/CAPSTONE/Regression/<REG_RUN_ID>/` (da qua cell xac minh cuoi) + `Regression/_journal/`.
**Runtime = GPU** (T4+). Cell 1 cai torch 2.7.1+cu118 tu chi muc PyTorch roi session tu khoi dong lai; Python Colab chi ghi nhan.

## 2. Chay
Chay lan luot tu tren xuong. DL chay h1, h3 (CV: 24 ung vien x 3 seed), roi h14 (FIXED: donor = nominee h3 chon bang OOF TRAIN; refit 3 seed + mlp_l2; nhan `fixed_not_tuned`). Tong 402 fit danh nghia
(h1 234, h3 162, h14 6); cap 600 s/fit (cuong che), tran mem 4 gio/horizon (h1, h3) va 1 gio (h14). Gio GPU chua do. Moi don vi fit duoc luu tren Drive (`DeepLearning/_units/`): mat phien => chay lai notebook, don vi da xong duoc tai dung.

## 3. Ket qua
`MyDrive/CAPSTONE/DeepLearning/<RUN_ID>/`: `h*_report.json`, `h*_tune_lock.json`, `h*_eval_lock.json`, `h*_test_lock.json`, `h*_test_pred_receipt.json`, `test_pred/`, `val_pred/`, `units/` (checkpoint dang ky), `h*_upstream_pin.json`, `LINEAGE.json`, `run_manifest.json`.
Cell cuoi chay `verify_dl_run` (chi doc). Tren may: `python scripts/verify_dl_run.py --run-dir <thu muc> --journal-root <_journal>`. Gui lai ten thu muc (hoac zip) + log cho Claude/GPT.

## 4. Quy tac van hanh
- Journal ben vung tren Drive (`DeepLearning/_journal/<identity>/`; identity = mode/config/dataset/lineage/family — KHONG chua upstream; provenance upstream ghim trong `h*_upstream_pin.json` + marker). Runtime chet bat ky luc nao:
  chay lai notebook; horizon `done` duoc khoi phuc (khong cham lai); da co marker `outcomes_opened` ma chua `done`, HOAC provenance upstream khac marker, HOAC identity khac da mo nhan o cung ho/dataset => notebook DUNG (exit 5, AUDIT): gui log, khong tu chay lai.
- Upstream khong phai ban hoi quy da ky/khong dung duoc => comparator `not_evaluable`, tran C1 (khong thay the).
- Cell xac minh cuoi dung SAU khi da publish: KHONG chay lai DL, KHONG doi `RUN_ID`; dat `VERIFY_ONLY = True` (Cell 3) + chay cac cell `%%writefile`/lineage, bo qua cell chay va cell chep, roi chay cell xac minh cuoi.
- Khong sua cell `%%writefile` (lineage bao loi). Tran claim: h1/h3 `C3_if_confirmed` (can PASS RESULTS + exposure audit), h14 `fixed_not_tuned`. Khong chay smoke tren dataset official.
- **Pham vi goi:** chi chay h1, h3, h14 (h7 TAT; khong co fit nghien cuu). **Sau khi khoi phuc tu journal** (chay lai khi horizon da `done`): co `h*_report.json`, cac khoa, receipt, `val_pred/`, `test_pred/` (artifact niem phong) va checkpoint dang ky (chep lai tu kho don vi, kiem SHA);
  KHONG co bang danh gia theo hang `h*_evaluation_validation.parquet`/`h*_evaluation_test.parquet` (journal khong giu; so lieu da nam trong report). Muon bang theo hang thi dung artifact niem phong da luu, khong mo lai nhan.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--delivery-id", required=True)
    parser.add_argument("--upstream-manifest", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.out.exists() and any(args.out.iterdir()):
        print(f"FAIL: {args.out} khong rong (khong ghi de ban giao): dung --out moi.", file=sys.stderr)
        return 2
    up_manifest = json.loads(args.upstream_manifest.read_text(encoding="utf-8"))
    notebook, lineage = build_notebook(args.delivery_id, up_manifest)
    args.out.mkdir(parents=True, exist_ok=True)
    nb_path = args.out / f"dl_v2_{args.delivery_id}.ipynb"
    nb_path.write_text(json.dumps(notebook, ensure_ascii=False, indent=1), encoding="utf-8")
    nb_sha = hashlib.sha256(nb_path.read_bytes()).hexdigest()
    manifest = {"delivery_id": args.delivery_id, "notebook": nb_path.name, "notebook_sha256": nb_sha, "lineage": lineage, "n_cells": len(notebook["cells"]),
                "upstream": {"delivery_id": up_manifest["delivery_id"], "notebook_sha256": up_manifest.get("notebook_sha256")}}
    (args.out / "NOTEBOOK_MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    up_pin = {"delivery_id": up_manifest["delivery_id"], "lineage": {"code": {"aggregate_sha256": up_manifest["lineage"]["code"]["aggregate_sha256"]}, "config_sha256": up_manifest["lineage"]["config_sha256"]}}
    (args.out / "HANDOFF.md").write_text(handoff_text(args.delivery_id, manifest, load_config(reg_cfg=load_config_v4()), up_pin), encoding="utf-8")
    print(f"notebook: {nb_path}\nsha256: {nb_sha}\nlineage aggregate: {lineage['code']['aggregate_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
