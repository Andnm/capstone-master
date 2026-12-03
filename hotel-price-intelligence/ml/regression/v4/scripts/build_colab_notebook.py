"""Sinh MOT notebook Colab tu chua cho hoi quy train-v4 (quy uoc `ml/COLAB.md`): cai ghim -> kiem -> Drive (chi du lieu) -> `%%writefile` ma + lineage nhung -> chay -> ket qua ra Drive.

    python build_colab_notebook.py --out <thu muc giao hang> --delivery-id d1_20261201

Mo ta dau ra: `<out>/regression_v4_<delivery>.ipynb`, `NOTEBOOK_MANIFEST.json` (SHA-256 notebook + lineage + danh sach tep), `HANDOFF.md`. Ma duoc doc TRUC TIEP tu repo (khong zip, khong Drive).
Lineage (SHA-256 CRLF/LF-chuan hoa tung tep + tong hop + config + dataset ghim + delivery_id) duoc nhung vao notebook va verify (fail-closed) truoc khi chay. SHA notebook va delivery_id do ben
ngoai cap (NOTEBOOK_MANIFEST/HANDOFF); trong notebook chi GHI delivery_id vao run manifest.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

V4_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V4_DIR))
REG_DIR = V4_DIR.parent
ML_DIR = REG_DIR.parent
SHARED_DIR = ML_DIR / "shared"
for p in (REG_DIR, SHARED_DIR):
    if p.is_dir() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

from reg_v4.contract import DEFAULT_CONFIG_V4, load_config_v4  # noqa: E402
from reg_v4.lineage import build_lineage, normalized_bytes  # noqa: E402

FAMILY = "regression_v4"
PKG_ROOT = "/content/reg_v4_pkg"
BUILDER_FILES = ("__init__.py", "feature_spec.py", "dictionary.py", "n1_policy.py")        # dataset_builder toi thieu ma `training` can (n1_policy thuan stdlib)
DRIVE_DATASETS = "/content/drive/MyDrive/CAPSTONE/Datasets"
DRIVE_OUT = "/content/drive/MyDrive/CAPSTONE/Regression"


def code_files() -> dict[str, Path]:
    """{duong dan tuong doi trong goi Colab: tep nguon trong repo}."""
    files: dict[str, Path] = {}
    for path in sorted((REG_DIR / "training").glob("*.py")):
        files[f"training/{path.name}"] = path
    for name in BUILDER_FILES:
        files[f"dataset_builder/{name}"] = SHARED_DIR / "dataset_builder" / name
    for path in sorted((V4_DIR / "reg_v4").glob("*.py")):
        files[f"reg_v4/{path.name}"] = path
    files["scripts/train_models_v4.py"] = V4_DIR / "scripts" / "train_models_v4.py"
    files["scripts/verify_regression_run.py"] = V4_DIR / "scripts" / "verify_regression_run.py"
    files["configs/train_v4.yaml"] = DEFAULT_CONFIG_V4
    missing = [k for k, v in files.items() if not v.is_file()]
    if missing:
        raise FileNotFoundError(f"thieu tep nguon: {missing}")
    return files


def _git_state() -> dict[str, Any]:
    try:
        repo = next(p for p in V4_DIR.parents if (p / ".git").exists())
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all", "--", "hotel-price-intelligence/ml"], capture_output=True, text=True, timeout=20,
                               check=True).stdout.strip()
        return {"git_head": head, "ml_dirty": bool(dirty), "ml_dirty_files": len(dirty.splitlines()) if dirty else 0}
    except Exception as exc:  # noqa: BLE001
        return {"git_head": None, "error": f"{type(exc).__name__}: {exc}"}


def _cell_code(source: str) -> dict[str, Any]:
    return {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": source.splitlines(keepends=True)}


def _cell_md(source: str) -> dict[str, Any]:
    return {"cell_type": "markdown", "metadata": {}, "source": source.splitlines(keepends=True)}


def nvidia_gpu_info_cell() -> dict[str, Any]:
    return _cell_code(
        "import subprocess\n\n"
        "try:\n"
        "    result = subprocess.run(\n"
        "        [\"nvidia-smi\", \"-L\"], capture_output=True, text=True, check=True\n"
        "    )\n"
        "    print(result.stdout.strip() or \"No GPU listed by nvidia-smi. Training checks CUDA directly.\")\n"
        "except (FileNotFoundError, subprocess.CalledProcessError):\n"
        "    print(\"NVIDIA GPU check unavailable. Training checks CUDA directly.\")\n"
    )


def writefile_cell(rel: str, path: Path) -> dict[str, Any]:
    text = normalized_bytes(path.read_bytes()).decode("utf-8")
    return _cell_code(f"%%writefile {PKG_ROOT}/{rel}\n{text.rstrip(chr(10))}\n")


def pinned_upstream_manifest(raw: bytes, expected: dict[str, Any]) -> dict[str, Any]:
    manifest = json.loads(raw)
    lineage = manifest["lineage"]
    aggregate = lineage["code"]["aggregate_sha256"]
    for key, value in (
        ("config_sha256", lineage["config_sha256"]),
        ("lineage_aggregate_sha256", aggregate),
        ("notebook_manifest_sha256", hashlib.sha256(raw).hexdigest()),
    ):
        if value != expected[key]:
            raise ValueError(f"NOTEBOOK_MANIFEST hoi quy khac ghim upstream.{key}")
    return {
        "delivery_id": manifest["delivery_id"],
        "notebook_sha256": manifest["notebook_sha256"],
        "lineage": {"code": {"aggregate_sha256": aggregate}, "config_sha256": lineage["config_sha256"]},
    }


def upstream_manifest_cell(pkg_root: str, raw: bytes) -> dict[str, Any]:
    encoded = base64.b64encode(raw).decode("ascii")
    return _cell_code(f"%%writefile {pkg_root}/upstream_notebook_manifest.json.b64\n{encoded}\n")


# Preserve the exact manifest bytes independently of notebook line endings.
UPSTREAM_MANIFEST_SETUP = (
    "import base64\nfrom pathlib import Path\n"
    "UP_MANIFEST = PKG + \"/upstream_notebook_manifest.json\"\n"
    "encoded_manifest = Path(UP_MANIFEST + \".b64\").read_bytes().strip()\n"
    "Path(UP_MANIFEST).write_bytes(base64.b64decode(encoded_manifest, validate=True))\n"
)


def build_notebook(delivery_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    cfg = load_config_v4()
    files = code_files()
    lineage = build_lineage(
        code_root=Path("/"), relative_files=[], family=FAMILY, delivery_id=delivery_id, config_sha256=cfg["config_sha256"], dataset_pin=cfg["dataset_pin"],
        protocol={"plan_lock": "REGRESSION_PLAN_v4_LOCK_CANDIDATE.md SHA 98678d78...02a7", "b1": "PROTOCOL_FINAL_v1_r1 + Amendment 1", "claim_ceiling": {"1": "C3_if_confirmed", "3": "C3_if_confirmed",
                  "14": "fixed_not_tuned", "7": "C2_exploratory (research_h7)"}}, env_policy={"pinned": cfg["environment"]["expected_versions"], "record_only": cfg["environment"].get("record_only", [])},
        source=_git_state())
    lineage["code"]["files"] = {rel: hashlib.sha256(normalized_bytes(path.read_bytes())).hexdigest() for rel, path in sorted(files.items())}
    from reg_v4.lineage import aggregate_sha256  # noqa: PLC0415
    lineage["code"]["aggregate_sha256"] = aggregate_sha256(lineage["code"]["files"])
    pins = cfg["environment"]["expected_versions"]
    cells: list[dict[str, Any]] = []
    cells.append(_cell_md(
        f"# Hoi quy train-v4 — h1/h3 (CV) + h14 (FIXED) — delivery `{delivery_id}`\n\n"
        "Notebook tu du (quy uoc `ml/COLAB.md`): ma duoc nhung bang `%%writefile`, lineage nhung va verify truoc khi chay; Drive CHI chua dataset + ket qua.\n\n"
        "**Thu tu:** Cell 1 (cai ghim; session tu khoi dong lai neu cai) -> Cell 2 (kiem) -> Cell 3 (Drive + duong dan) -> Cell 4 (thong tin GPU) -> cac cell `%%writefile` -> Cell lineage -> Cell chay -> Cell ket qua.\n\n"
        "Dataset: `ds_20261201_off2` (official; evaluation horizons 1,3,14). Khong chay smoke tren dataset nay. Chi tiet: `HANDOFF.md`.\n"))
    cells.append(_cell_code(
        "import os, sys, subprocess, importlib.metadata as md\n"
        f"PINS = {json.dumps(pins)}\n"
        "EXTRA = []\n"
        "def have(n):\n    try: return md.version(n)\n    except md.PackageNotFoundError: return None\n"
        "need = [f\"{n}=={v}\" for n, v in PINS.items() if have(n) != v]\n"
        "if need:\n"
        "    subprocess.check_call([sys.executable, \"-m\", \"pip\", \"install\", \"-q\", *need, \"pyarrow>=14\", \"pyyaml>=6\", \"joblib>=1.3\", *EXTRA])\n"
        "    print(\"Da cai:\", need, \"- session tu khoi dong lai, chay tiep tu Cell 2 (bao 'session crashed' la binh thuong).\")\n"
        "    os.kill(os.getpid(), 9)\n"
        "print(\"Phien ban da dung ghim.\")\n"))
    cells.append(_cell_code(
        "import importlib.metadata as md, platform\n"
        "bad = {n: (v, md.version(n)) for n, v in PINS.items() if md.version(n) != v}\n"
        "assert not bad, f\"Lech phien ban ghim: {bad}\"\n"
        "print(\"python\", platform.python_version(), \"(chi ghi nhan)\")\n"))
    cells.append(_cell_code(
        "from google.colab import drive\n"
        "drive.mount(\"/content/drive\")\n"
        f"DATASET_NAME = \"{cfg['dataset_pin']['dataset_version']}\"\n"
        f"DATASET_SRC = \"{DRIVE_DATASETS}/\" + DATASET_NAME            # Parquet + manifest, upload mot lan (xem HANDOFF)\n"
        "RUN_ID = \"run_1\"                                              # DOI ten neu chay lai (thu muc ket qua da ton tai => tu choi, khong ghi de)\n"
        f"OUT_DRIVE = \"{DRIVE_OUT}/\" + RUN_ID\n"
        f"CACHE_DRIVE = \"{DRIVE_OUT}/_cvcache\"                         # cache CV (chi TRAIN) de resume khi phien roi; khong chua validation/test\n"
        "ALLOW_ENV_DRIFT = False\n"
        "RUN_RESEARCH_H7 = False                                         # True: chay them mode research_h7 (tran C2) SAU run official, run-id rieng\n"
        "VERIFY_ONLY = False                                             # True CHI khi cell xac minh cuoi dung SAU khi da publish: chan train/chep, chi chay lai cell xac minh cuoi tren OUT_DRIVE\n"
        f"JOURNAL_DRIVE = \"{DRIVE_OUT}/_journal\"                       # journal BEN VUNG: danh dau TRUOC khi mo nhan TEST (khong phu thuoc RUN_ID); khong xoa/sua tay\n"
        "import os\nassert os.path.isdir(DATASET_SRC), f\"khong thay {DATASET_SRC}\"\n"
        "if VERIFY_ONLY:\n    assert os.path.isdir(OUT_DRIVE), f\"VERIFY_ONLY=True nhung khong thay {OUT_DRIVE}\"\n"
        "else:\n    assert not os.path.exists(OUT_DRIVE), f\"{OUT_DRIVE} da ton tai - doi RUN_ID (kiem TRUOC khi chay; khong ghi de); neu chi muon xac minh lai ban da publish: VERIFY_ONLY = True\"\n"))
    cells.append(nvidia_gpu_info_cell())
    cells.append(_cell_code(
        "import os\n"
        f"for d in {json.dumps(sorted({str(Path(rel).parent) for rel in files}))}:\n"
        f"    os.makedirs(os.path.join(\"{PKG_ROOT}\", d), exist_ok=True)\n"
        "print(\"da tao thu muc ma\")\n"))
    for rel, path in sorted(files.items()):
        cells.append(writefile_cell(rel, path))
    cells.append(_cell_code(f"%%writefile {PKG_ROOT}/lineage.json\n{json.dumps(lineage, indent=1, sort_keys=True)}\n"))
    cells.append(_cell_code(
        "import json, shutil, os, sys\n"
        f"PKG = \"{PKG_ROOT}\"\n"
        "DATASET_DIR = \"/content/dataset/\" + DATASET_NAME\n"
        "if not os.path.isdir(DATASET_DIR):\n    shutil.copytree(DATASET_SRC, DATASET_DIR)\n"
        "lineage = json.load(open(PKG + \"/lineage.json\", encoding=\"utf-8\"))\n"
        f"assert lineage[\"delivery_id\"] == \"{delivery_id}\", lineage[\"delivery_id\"]\n"
        "sys.path.insert(0, PKG)\n"
        "from reg_v4.lineage import verify_lineage\n"
        "info = verify_lineage(lineage, code_root=PKG, expect_family=\"regression_v4\", check_loaded_modules=False)\n"
        "print(\"lineage OK:\", info[\"delivery_id\"], info[\"n_files\"], \"tep\", info[\"aggregate_sha256\"][:16])\n"))
    run_cmd = (
        "import subprocess, sys\n"
        "def run(mode, run_id, extra=()):\n"
        "    cmd = [sys.executable, \"-X\", \"utf8\", PKG + \"/scripts/train_models_v4.py\", \"--dataset-dir\", DATASET_DIR, \"--mode\", mode, \"--run-id\", run_id, \"--device\", \"auto\",\n"
        "           \"--lineage\", PKG + \"/lineage.json\", \"--code-root\", PKG, \"--output-root\", \"/content/out\", \"--cache-root\", CACHE_DRIVE, \"--journal-root\", JOURNAL_DRIVE, *extra]\n"
        "    if ALLOW_ENV_DRIFT: cmd.append(\"--allow-env-drift\")\n"
        "    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\n"
        "    for line in proc.stdout: print(line, end=\"\")\n"
        "    return proc.wait()\n"
        "assert not VERIFY_ONLY, \"VERIFY_ONLY=True: khong chay train; bo qua cell nay va cell chep, chay cell xac minh cuoi\"\n"
        "rc = run(\"official\", RUN_ID)\n"
        "print(\"EXIT CODE\", rc)\n"
        "assert rc != 5, \"AUDIT: journal ghi nhan nhan TEST da duoc mo ma chua hoan tat - DUNG, gui log cho Claude/GPT (khong chay lai)\"\n"
        "assert rc == 0, \"run official khong thanh cong; xem log. Neu runtime chet: chay lai notebook (journal Drive bao ve: horizon xong duoc khoi phuc; horizon da mo nhan => rc 5)\"\n")
    cells.append(_cell_code(run_cmd))
    cells.append(_cell_code(
        "import shutil, os, uuid, json, sys\n"
        "sys.path.insert(0, PKG)\n"
        "from reg_v4.verify_run import verify_regression_run\n"
        "assert not VERIFY_ONLY, \"VERIFY_ONLY=True: khong chep; chay cell xac minh cuoi\"\n"
        "def lineage_matches(run_dir):\n"
        "    return json.load(open(run_dir + \"/LINEAGE.json\", encoding=\"utf-8\"))[\"aggregate_sha256\"] == lineage[\"code\"][\"aggregate_sha256\"]\n"
        "src = f\"/content/out/{DATASET_NAME}/{RUN_ID}\"\n"
        "assert os.path.isdir(src), src\n"
        "baseline = verify_regression_run(src, journal_root=JOURNAL_DRIVE)   # (1) baseline cuc bo + journal (CHI DOC: identity tinh tu run) + LINEAGE, TRUOC khi publish\n"
        "assert lineage_matches(src), \"lineage cua run khac goi notebook\"\n"
        "print(\"baseline cuc bo HOP LE:\", baseline[\"statuses\"], \"contract_complete=\", baseline[\"contract_complete\"])\n"
        "os.makedirs(os.path.dirname(OUT_DRIVE), exist_ok=True)\n"
        "assert not os.path.exists(OUT_DRIVE), f\"{OUT_DRIVE} da ton tai - doi RUN_ID, khong ghi de\"\n"
        "stage_root = f\"{os.path.dirname(OUT_DRIVE)}/.partial-{uuid.uuid4().hex[:8]}\"\n"
        "stage = f\"{stage_root}/{RUN_ID}\"                              # ten thu muc == RUN_ID de kiem giao dich dung\n"
        "shutil.copytree(src, stage)\n"
        "verify_regression_run(stage, journal_root=JOURNAL_DRIVE)    # (2) kiem BAN CHEP tren Drive (gom journal) truoc khi doi ten\n"
        "assert lineage_matches(stage), \"lineage cua ban chep khac goi notebook\"\n"
        "os.rename(stage, OUT_DRIVE)\n"
        "shutil.rmtree(stage_root, ignore_errors=True)\n"
        "print(\"da chep + xac minh ket qua ->\", OUT_DRIVE)\n"
        "for h in (1, 3, 14):\n    r = json.load(open(f\"{OUT_DRIVE}/h{h}_report.json\", encoding=\"utf-8\"))\n"
        "    print(f\"h{h}\", r[\"status\"], r.get(\"branch\"), \"contract_complete=\", r.get(\"contract_complete\"), \"elapsed_s=\", r.get(\"elapsed_seconds\"))\n"))
    cells.append(_cell_code(
        "# (3) Xac minh doc lap BAN DA PUBLISH tren Drive + journal (khong doc dataset/nhan; CHI DOC, khong tao/ghi gi tren Drive). CHAY LAI MOT MINH duoc (khong can train): neu cell nay dung thi dat VERIFY_ONLY = True o Cell 3 roi chay lai cac cell khai bao + cell nay.\n"
        "import json, os, sys\n"
        "sys.path.insert(0, PKG)\n"
        "from reg_v4.verify_run import verify_regression_run\n"
        "assert os.path.isdir(OUT_DRIVE), f\"khong thay {OUT_DRIVE}\"\n"
        "summary = verify_regression_run(OUT_DRIVE, journal_root=JOURNAL_DRIVE)   # identity journal tinh bang ham chuan tu chinh run (mode/config/dataset/lineage/family); khong do tim\n"
        "assert json.load(open(OUT_DRIVE + \"/LINEAGE.json\", encoding=\"utf-8\"))[\"aggregate_sha256\"] == lineage[\"code\"][\"aggregate_sha256\"], \"lineage cua run khac goi notebook\"\n"
        "print(json.dumps(summary, indent=1, default=str))\n"
        "print(\"RUN HOP LE (toan ven) - gui thu muc\", OUT_DRIVE, \"cho Claude/GPT. contract_complete xem theo horizon o tren (tach khoi toan ven).\")\n"))
    cells.append(_cell_code(
        "# Tuy chon: research h7 (tran C2, KHONG phai ket qua official). Dat RUN_RESEARCH_H7 = True o Cell 3 truoc khi chay cell nay.\n"
        "if RUN_RESEARCH_H7:\n"
        "    rc7 = run(\"research_h7\", RUN_ID + \"_h7\")\n"
        "    print(\"EXIT CODE h7\", rc7)\n"
        "    if rc7 == 0:\n"
        "        src7 = f\"/content/out/{DATASET_NAME}/{RUN_ID}_h7\"\n"
        "        assert not os.path.exists(OUT_DRIVE + \"_h7\")\n"
        "        shutil.copytree(src7, OUT_DRIVE + \"_h7\")\n"
        "else:\n    print(\"bo qua research h7\")\n"))
    notebook = {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                                              "accelerator": "GPU", "colab": {"provenance": [], "gpuType": "T4"}}, "nbformat": 4, "nbformat_minor": 5}
    return notebook, lineage


def handoff_text(delivery_id: str, manifest: dict[str, Any], cfg: dict[str, Any]) -> str:
    pin = cfg["dataset_pin"]
    DATASET_LOCAL_DIR = str((ML_DIR.parent.parent / "outputs" / "datasets" / pin["dataset_version"]).resolve())
    return f"""# HANDOFF — hoi quy train-v4 (delivery `{delivery_id}`)

**Notebook:** `{manifest['notebook']}` — SHA-256 `{manifest['notebook_sha256']}` (kiem lai sau khi tai ve: `certutil -hashfile <tep> SHA256`). Ma nhung: {len(manifest['lineage']['code']['files'])} tep, tong hop
`{manifest['lineage']['code']['aggregate_sha256']}`, config `{cfg['config_sha256']}`.

## 1. Chuan bi Drive (mot lan, chi DU LIEU)
Chep **nguyen thu muc** dataset (22 tep, gom `inputs/` va `reports/`) tu `{DATASET_LOCAL_DIR}` tren may len `MyDrive/CAPSTONE/Datasets/{pin['dataset_version']}/`. Khong chep ma len Drive.
Ghim ben ngoai (notebook se kiem fail-closed truoc khi doc Parquet): `output_checksums.json` SHA-256 = `{pin['output_checksums_sha256']}`; so tep = {pin['file_count']};
`samples.parquet` content SHA-256 = `{pin['content_sha256']}`.

## 2. Chay
Colab: Runtime = GPU (T4 tro len), Python bat ky. Mo notebook va chay **lan luot tu tren xuong** (Cell 1 co the khoi dong lai session sau khi cai ghim — chay tiep tu Cell 2).
Chi doi `RUN_ID` o Cell 3 neu thu muc ket qua `<RUN_ID>` da ton tai tren Drive (notebook kiem TRUOC khi chay). Mac dinh `ALLOW_ENV_DRIFT = False` (lech phien ban ghim => dung). `RUN_RESEARCH_H7 = False`.

## 3. Ket qua
`MyDrive/CAPSTONE/Regression/<RUN_ID>/`: `h1_report.json`, `h3_report.json`, `h14_report.json`, `*_tune_lock.json`/`*_eval_lock.json`/`*_test_lock.json`, `*_test_pred_receipt.json`, `test_pred/h*/`,
`hgb_pure_manifest.json`, `comparator_snapshot.json`, `LINEAGE.json`, `run_manifest.json`. Cell cuoi chay `verify_regression_run` (khong doc dataset/nhan). Sau khi tai ve co the kiem lai tren may:
`python scripts/verify_regression_run.py --run-dir <thu muc> --notebook-manifest NOTEBOOK_MANIFEST.json [--journal-root <_journal>]` (thoat 0 = dat; `--journal-root` tinh duong dan journal tu identity cua run, khong tao/ghi gi). Gui lai cho Claude/GPT: ten thu muc nay (hoac zip toan bo).

## 4. Quy tac van hanh
- **Journal ben vung tren Drive** (`MyDrive/CAPSTONE/Regression/_journal/<identity>/`; identity = lineage + config + dataset + mode, KHONG phu thuoc RUN_ID; dung xoa/sua tay): truoc moi lan mo nhan TEST,
  khoa + receipt + du doan duoc dong bo (kiem SHA) roi marker doc quyen `h<k>.outcomes_opened.json` moi duoc tao. Runtime chet bat ky luc nao (ke ca doi RUN_ID, `/content` mat het):
  chay lai notebook tu dau — horizon da `done` duoc khoi phuc tu journal (khong cham lai); chua co marker => chay lai binh thuong (cache CV TRAIN-only giup nhanh);
  **da co marker `outcomes_opened` ma chua `done` => notebook DUNG (exit 5, "AUDIT")**: gui log cho Claude/GPT, khong tu chay lai.
  **Pham vi bao dam cua journal: mot phien Colab / he tep co exclusive-create** (khong tuyen bo da do atomicity/durability giua hai mount Drive doc lap); `fsync` chi cai thien noi mount ho tro, bang chung dong bo la doc-lai-bam SHA.
- **Mat phien trong luc chep ket qua ra Drive:** ket qua duoc chep vao thu muc tam `.partial-*/<RUN_ID>` (da kiem), roi doi ten; neu phien chet o giua, `OUT_DRIVE` chua ton tai (xoa thu muc `.partial-*` neu con) — chay lai notebook: journal khoi phuc ket qua da hoan tat (KHONG cham lai test) va chep lai.
- **Cell xac minh cuoi dung SAU khi da publish** (`OUT_DRIVE` da ton tai; vi du `AssertionError`): KHONG chay lai train va KHONG doi `RUN_ID`. Journal + ket qua tren Drive khong bi doi (verifier chi doc, khong tao thu muc). Cach chay lai chi cell xac minh:
  neu runtime con song, chay lai thang cell xac minh cuoi. Neu runtime da restart: chay Cell 1-2, dat `VERIFY_ONLY = True` (va dung `RUN_ID` da publish) o Cell 3, chay cac cell `%%writefile` + cell lineage, **bo qua** cell train va cell chep (chung tu choi khi `VERIFY_ONLY=True`), roi chay cell xac minh cuoi.
  Hoac tai thu muc ket qua + `_journal` ve may va chay `scripts/verify_regression_run.py --run-dir <thu muc> --journal-root <_journal> --notebook-manifest NOTEBOOK_MANIFEST.json`.
  Nhieu journal cung cau hinh/khac lineage tren Drive la binh thuong: verifier tinh duong dan tu identity cua run (mode, config, dataset, lineage, family), khong do tim theo config/mode.
- Khong chay smoke tren dataset nay (cong cu tu choi). Khong sua cell `%%writefile`: lineage se bao loi.
- Tran claim: h1/h3 `C3_if_confirmed` (can PASS RESULTS + kiem exposure), h14 `fixed_not_tuned`, h7 `C2_exploratory`.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--delivery-id", required=True)
    args = parser.parse_args(argv)
    if args.out.exists() and any(args.out.iterdir()):
        print(f"FAIL: {args.out} khong rong (khong ghi de ban giao): dung --out moi.", file=sys.stderr)
        return 2
    notebook, lineage = build_notebook(args.delivery_id)
    args.out.mkdir(parents=True, exist_ok=True)
    nb_path = args.out / f"regression_v4_{args.delivery_id}.ipynb"
    nb_path.write_text(json.dumps(notebook, ensure_ascii=False, indent=1), encoding="utf-8")
    manifest = {"family": FAMILY, "delivery_id": args.delivery_id, "notebook": nb_path.name, "notebook_sha256": hashlib.sha256(nb_path.read_bytes()).hexdigest(),
                "notebook_bytes": nb_path.stat().st_size, "n_cells": len(notebook["cells"]), "lineage": lineage}
    (args.out / "NOTEBOOK_MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    (args.out / "HANDOFF.md").write_text(handoff_text(args.delivery_id, manifest, load_config_v4()), encoding="utf-8")
    print(f"notebook: {nb_path}\nsha256: {manifest['notebook_sha256']}\ncells: {manifest['n_cells']}  tep ma: {len(lineage['code']['files'])}  aggregate: {lineage['code']['aggregate_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
