"""Dong goi MOT thu muc giao hang TU DU cho Colab (nguoi dung upload len Drive va chay notebook). KHONG fit, KHONG build dataset, KHONG pip/tai ve; chi DOC dataset/snapshot bat bien.

  python package_for_colab.py --delivery 20261122_d1 [--datasets-root ...] [--snapshot-root ...] [--out-root .../deep_learning/colab/v1]

Dau ra `<out-root>/<delivery>/` (khong ghi de; delivery da ton tai => loi; ten delivery la basename an toan, kiem TRUOC moi viec):
  dl_v1_colab.ipynb         notebook mong (chi goi CLI; code that o module .py); ID o xac dinh; moi log ghi len Drive ben vung
  HANDOFF.md                huong dan cho nguoi dung + canh bao trung thuc
  PACKAGE_MANIFEST.json     sha256/bytes tung file upload + kiem ke tung tep trong zip code + danh tinh (runtime code, config, protocol/input manifest, upstream, pin dataset, fingerprint snapshot)
  SHA256SUMS.txt            digest ngoai cua MOI file giao (tru chinh no)
  upload/dl_v1_code.zip     ALLOWLIST: dl_training/** + configs/train.yaml + UPSTREAM_MANIFEST.json + scripts/train_dl.py + scripts/analyze_results.py   -> /content/dl_v1
  upload/datasets.zip       dataset nf1 + nf3 bat bien (nguyen thu muc)                                                                               -> /content/datasets
  upload/baseline_snapshot.zip  snapshot baseline h1/ h3/ (moi horizon 3 tep; test KHONG co y_true)                                                  -> /content/snapshot
Sau khi ghi: kiem lai tung zip tu dau NHU Colab se dung (T21): SHA-256 TRUOC giai nen, kiem ten thanh vien TRUOC giai nen, giai nen sach, runtime hash == manifest, config/pin/dataset/snapshot khop, tap tep dung chinh xac.
`safe_extract` va `runtime_hash` o duoi duoc CHEP NGUYEN VAN vao notebook (inspect.getsource) nen test T21 thu chinh doan ma ma Colab se chay.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))

from dl_training import baseline as bl  # noqa: E402
from dl_training import codeid, upstream_sync  # noqa: E402
from dl_training.common import canonical_json, sha256_file  # noqa: E402
from dl_training.config import horizon_pin, load_config  # noqa: E402

ML_DIR = V1_DIR.parents[1]
WORKSPACE = ML_DIR.parents[1]
SCHEMA = "dl-package-1"
ZIP_TIME = (2026, 11, 22, 0, 0, 0)
PACKAGE_FILES = ("upload/dl_v1_code.zip", "upload/datasets.zip", "upload/baseline_snapshot.zip")
DELIVERY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
CODE_ALLOWLIST_FILES = ("configs/train.yaml", "UPSTREAM_MANIFEST.json", "scripts/train_dl.py", "scripts/analyze_results.py")
CODE_ALLOWLIST_TREES = ("dl_training",)
FORBIDDEN_PARTS = (".env", "__pycache__", ".pytest_cache", ".git", "tests", "node_modules")
SNAPSHOT_FILES = (bl.VALIDATION_FILE, bl.TEST_FILE, bl.MANIFEST_FILE)


class PackageError(RuntimeError):
    pass


def safe_delivery_name(name: str) -> str:
    if not isinstance(name, str) or not DELIVERY_RE.match(name) or ".." in name:
        raise PackageError(f"ten giao hang khong an toan: {name!r} (chi [A-Za-z0-9_.-], bat dau bang chu/so, <=64 ky tu, khong '..', khong phan tach duong dan/o dia)")
    return name


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ ma CHEP NGUYEN VAN vao notebook (T21 thu chinh doan nay; chi stdlib)
def safe_extract(zip_path, dest, trusted_parent=None, max_total_bytes=2_000_000_000, max_members=5000):
    """Giai nen AN TOAN vao thu muc MOI. Kiem TEN thanh vien + loai tep + CRC TRUOC khi tao bat cu thu gi; `dest` PHAI chua ton tai (lexists) va la con TRUC TIEP cua `trusted_parent` (mac dinh: cha cua dest),
    `trusted_parent` phai la thu muc THAT (khong symlink/junction/reparse); tao `dest` va moi thu muc con bang mkdir tung buoc (khong makedirs, khong resolve), tep bang open('xb'). Tu choi: ten rong,
    tuyet doi, o dia/':', backslash, '..'/'.'/thanh phan rong, NUL, trung ten (ke ca khac hoa/thuong), symlink/thiet bi/FIFO (thuoc tinh unix), vuot gioi han so luong/kich thuoc, CRC hong. Tra danh sach ten da ghi."""
    import os as _os
    import re as _re
    import shutil as _sh
    import stat as _st
    import zipfile as _zf
    from pathlib import Path as _P
    from pathlib import PurePosixPath as _PP

    def _is_link(path):
        st = _os.lstat(path)
        return _st.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)      # 0x400 = FILE_ATTRIBUTE_REPARSE_POINT (junction/symlink Windows)

    dest = _P(_os.path.abspath(dest))
    parent = _P(_os.path.abspath(trusted_parent)) if trusted_parent is not None else dest.parent
    if dest.parent != parent:
        raise ValueError(f"dest phai la con truc tiep cua trusted_parent: {dest} / {parent}")
    if not _os.path.lexists(parent) or _is_link(parent) or not _st.S_ISDIR(_os.lstat(parent).st_mode):
        raise ValueError(f"trusted_parent khong phai thu muc that (thieu / symlink / junction / reparse): {parent}")
    if _os.path.lexists(dest):
        raise ValueError(f"thu muc dich da ton tai (khong rong hoac la lien ket): {dest}")
    with _zf.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if not infos or len(infos) > max_members:
            raise ValueError(f"so thanh vien {len(infos)} khong hop le")
        seen = set()
        total = 0
        for info in infos:
            n = info.filename
            if (not n or n.startswith(("/", "\\")) or "\\" in n or ":" in n or "\x00" in n or _re.match(r"^[A-Za-z]:", n) or _PP(n).is_absolute()
                    or any(p in ("..", ".", "") for p in n.rstrip("/").split("/"))):
                raise ValueError(f"ten thanh vien khong an toan: {n!r}")
            key = n.lower().rstrip("/")
            if key in seen:
                raise ValueError(f"thanh vien trung ten (khong phan biet hoa/thuong): {n!r}")
            seen.add(key)
            mode = (info.external_attr >> 16) & 0o170000
            if mode not in (0, 0o100000, 0o040000):
                raise ValueError(f"loai tep khong cho phep (symlink/thiet bi/FIFO): {n!r} mode={oct(mode)}")
            total += info.file_size
            if total > max_total_bytes:
                raise ValueError("tong kich thuoc giai nen vuot gioi han")
        file_names = {i.filename.lower() for i in infos if not i.is_dir()}
        for info in infos:                                           # tep va thu muc cung ten (a + a/b) => tu choi TRUOC khi tao gi
            parts = info.filename.rstrip("/").split("/")
            if any("/".join(parts[:k]).lower() in file_names for k in range(1, len(parts))):
                raise ValueError(f"thanh vien xung dot tep/thu muc: {info.filename!r}")
        try:
            bad = zf.testzip()
        except Exception as exc:                                    # noqa: BLE001  (zlib.error, BadZipFile...) -> mot loai loi
            raise ValueError(f"thanh vien hong (giai nen loi): {type(exc).__name__}: {exc}") from exc
        if bad:
            raise ValueError(f"thanh vien hong (CRC): {bad}")
        _os.mkdir(dest)                                              # khong de quy; da ton tai/la lien ket => FileExistsError
        written = []
        for info in infos:
            parts = info.filename.rstrip("/").split("/")
            cur = dest
            for part in (parts if info.is_dir() else parts[:-1]):
                nxt = cur / part
                if _os.path.lexists(nxt):
                    if _is_link(nxt) or not _st.S_ISDIR(_os.lstat(nxt).st_mode):
                        raise ValueError(f"thanh phan duong dan xung dot/la lien ket: {info.filename!r}")
                else:
                    _os.mkdir(nxt)
                cur = nxt
            if info.is_dir():
                continue
            with zf.open(info) as src, open(cur / parts[-1], "xb") as out:        # 'x': khong ghi de
                _sh.copyfileobj(src, out)
            written.append(info.filename)
    return written


def runtime_hash(root):
    """runtime_code_sha256 TINH LAI KHONG import code vua giai nen (cung thuat toan `dl_training.codeid.runtime_code_sha256`): bam LF cua moi .py/.yaml/.json trong dl_training + configs
    + UPSTREAM_MANIFEST.json, JSON chuan hoa (khoa sap xep), SHA-256."""
    import hashlib as _h
    import json as _j
    from pathlib import Path as _P

    root = _P(root)
    files = [p for p in sorted((root / "dl_training").rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".json") and "__pycache__" not in p.parts]
    files += [p for p in sorted((root / "configs").glob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".json")]
    manifest = root / "UPSTREAM_MANIFEST.json"
    if manifest.is_file():
        files.append(manifest)
    entries = {str(p.relative_to(root)).replace("\\", "/"): _h.sha256(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest() for p in files}
    return _h.sha256(_j.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def file_inventory(root):
    """Kiem ke TOAN BO cay: {duong_dan_posix: {sha256 byte tho, bytes}}; co symlink/junction trong cay => ValueError."""
    import hashlib as _h
    import os as _os
    from pathlib import Path as _P

    root = _P(root)
    out = {}
    for p in sorted(root.rglob("*")):
        st = _os.lstat(p)
        if _os.path.islink(p) or (getattr(st, "st_file_attributes", 0) & 0x400):
            raise ValueError(f"lien ket/reparse trong cay giai nen: {p}")
        if p.is_file():
            data = p.read_bytes()
            out[p.relative_to(root).as_posix()] = {"sha256": _h.sha256(data).hexdigest(), "bytes": len(data)}
    return out


# Tien trinh `python -I -B` rieng: CHI chay SAU KHI ma da khop kiem ke + runtime hash; nap config/upstream/pin dataset/snapshot (Arrow); khong torch, khong GPU.
PIN_PROBE = (
    "import sys, json; sys.path.insert(0, sys.argv[1]); from dl_training import codeid, upstream_sync as U, baseline as bl; from dl_training.config import load_config, horizon_pin; "
    "from dl_training.common import sha256_file; from pathlib import Path; cfg = load_config(); out = {'upstream': U.verify_packaged(), 'config_sha256': cfg['config_sha256'], "
    "'runtime': codeid.runtime_code_sha256(), 'datasets': {}, 'snapshots': {}}\n"
    "for h in sorted(cfg['horizons']):\n"
    "    pin = horizon_pin(cfg, int(h)); d = Path(sys.argv[2]) / pin['dataset_version']\n"
    "    out['datasets']['h' + h] = {k: sha256_file(d / f) for k, f in (('samples_sha256', 'samples.parquet'), ('contract_sha256', 'dataset_contract.json'), ('dictionary_sha256', 'data_dictionary.csv'))}\n"
    "    man = bl.verify_snapshot_footers(Path(sys.argv[3]) / ('h' + h), frozen_pin=pin['frozen'], horizon=int(h)); assert man['test']['has_y_true'] is False\n"
    "    out['snapshots']['h' + h] = bl.snapshot_fingerprint(Path(sys.argv[3]) / ('h' + h))\n"
    "print(json.dumps(out))")


def verify_package(drive_dir, staging=None, python=None):
    """KIEM GOI TRUOC KHI chay/import bat ma nao (DUNG MOT ham cho verifier cuc bo VA notebook o 2; chi stdlib). `drive_dir` chua PACKAGE_MANIFEST.json + upload/. Thu tu:
    tap zip DUNG 3 key/duong dan (va thu muc upload/ chi co dung 3 tep) -> kich thuoc + SHA-256 tung zip -> `safe_extract` vao staging MOI -> so entry -> kiem ke TOAN BO cay code (ke ca scripts/ CLI)
    + dataset + snapshot == kiem ke trong manifest -> runtime hash -> (sau khi ma da khop) tien trinh `-I -B` nap config/upstream/pin dataset/fingerprint snapshot/khong y_true. Tra bien nhan; loi => ngoai le."""
    import hashlib as _h
    import json as _j
    import os as _os
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf
    from pathlib import Path as _P

    drive = _P(drive_dir)
    manifest_bytes = (drive / "PACKAGE_MANIFEST.json").read_bytes()
    manifest = _j.loads(manifest_bytes)
    if manifest.get("schema") != "dl-package-1":
        raise ValueError(f"schema manifest khong ho tro: {manifest.get('schema')!r}")
    zips = ("upload/baseline_snapshot.zip", "upload/datasets.zip", "upload/dl_v1_code.zip")
    files = manifest["files"]
    if sorted(files) != list(zips):
        raise ValueError(f"tap zip trong manifest sai: {sorted(files)}")
    have = sorted(p.name for p in (drive / "upload").iterdir())
    if have != sorted(_P(z).name for z in zips):
        raise ValueError(f"thu muc upload/ phai chua DUNG ba zip, dang co: {have}")
    ident = manifest["identity"]
    for name in zips:
        data = (drive / name).read_bytes()
        if len(data) != files[name]["bytes"] or _h.sha256(data).hexdigest() != files[name]["sha256"]:
            raise ValueError(f"SHA-256/kich thuoc lech: {name}")
    staging = _P(_tf.mkdtemp(prefix="dl_v1_pkg_")) if staging is None else _P(staging)
    roots = {"upload/dl_v1_code.zip": staging / "dl_v1", "upload/datasets.zip": staging / "datasets", "upload/baseline_snapshot.zip": staging / "snapshot"}
    for name in zips:
        names = safe_extract(drive / name, roots[name], trusted_parent=staging)
        if len(names) != files[name]["n_entries"]:
            raise ValueError(f"{name}: {len(names)} entry != manifest {files[name]['n_entries']}")
    code, data_dir, snap = roots["upload/dl_v1_code.zip"], roots["upload/datasets.zip"], roots["upload/baseline_snapshot.zip"]
    for sub, key, root in (("code", "code_inventory", code), ("datasets", "dataset_inventory", data_dir), ("snapshot", "snapshot_inventory", snap)):
        inv = file_inventory(root)
        if inv != ident[key]:
            raise ValueError(f"{sub}: cay tep giai nen != kiem ke trong manifest: {sorted(set(inv) ^ set(ident[key])) or 'khac bam/kich thuoc'}")
        bad = [n for n in inv if any(p in ("tests", "__pycache__", ".git", ".env", ".pytest_cache") for p in n.split("/")) or n.endswith(".pyc") or n.split("/")[-1] == ".env"]
        if bad:
            raise ValueError(f"{sub}: chua tep khong duoc giao: {bad}")
    got_runtime = runtime_hash(code)
    if got_runtime != ident["runtime_code_sha256"]:
        raise ValueError(f"runtime_code_sha256 sau khi giai nen {got_runtime} != manifest {ident['runtime_code_sha256']}")
    if {p.name for p in data_dir.iterdir()} != {v["dataset_version"] for v in ident["datasets"].values()}:
        raise ValueError("datasets.zip co thu muc ngoai pin")
    if {p.name for p in snap.iterdir()} != {"h" + h[1:] for h in ident["snapshots"]}:
        raise ValueError("baseline_snapshot.zip co muc ngoai h1/h3")
    r = _sp.run([python or _sys.executable, "-I", "-B", "-c", PIN_PROBE, str(code), str(data_dir), str(snap)], capture_output=True, text=True, cwd=str(staging), timeout=600,
                env={**_os.environ, "CUDA_VISIBLE_DEVICES": "-1", "PYTHONDONTWRITEBYTECODE": "1"})
    if r.returncode != 0:
        raise ValueError(f"nap goi da giai nen that bai: {r.stderr.strip()[-800:]}")
    got = _j.loads(r.stdout.strip().splitlines()[-1])
    if got["upstream"] or got["config_sha256"] != ident["config_sha256"] or got["runtime"] != ident["runtime_code_sha256"]:
        raise ValueError(f"goi giai nen khong khop danh tinh: {got['upstream']} {got['config_sha256']} {got['runtime']}")
    keys = ("samples_sha256", "contract_sha256", "dictionary_sha256")
    for h, pins in ident["datasets"].items():
        if {k: got["datasets"][h][k] for k in keys} != {k: pins[k] for k in keys}:
            raise ValueError(f"{h}: dataset trong goi khac pin")
    if got["snapshots"] != ident["snapshots"]:
        raise ValueError("fingerprint snapshot trong goi khac manifest")
    return {"status": "pass", "manifest_sha256": _h.sha256(manifest_bytes).hexdigest(), "files": {n: files[n]["sha256"] for n in zips}, "runtime_code_sha256": got_runtime, "config_sha256": got["config_sha256"],
            "staging": str(staging), "code_dir": str(code), "data_dir": str(data_dir), "snapshot_dir": str(snap), "n_code_files": len(ident["code_inventory"]), "python": _sys.version.split()[0]}


# ------------------------------------------------------------------ zip + noi dung
def write_zip(path: Path, entries: dict[str, bytes]) -> None:
    """Zip xac dinh: ten sap xep, thoi gian/quyen co dinh, deflate. Cung noi dung => cung bytes."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, entries[name])


def _forbidden(name: str) -> bool:
    parts = Path(name).parts
    return any(p in FORBIDDEN_PARTS or p.endswith(".pyc") for p in parts) or Path(name).name == ".env"


def code_entries() -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for tree in CODE_ALLOWLIST_TREES:
        for p in sorted((V1_DIR / tree).rglob("*")):
            rel = p.relative_to(V1_DIR).as_posix()
            if p.is_file() and not _forbidden(rel):
                out[rel] = p.read_bytes()
    for rel in CODE_ALLOWLIST_FILES:
        out[rel] = (V1_DIR / rel).read_bytes()
    return out


def dataset_entries(datasets_root: Path, cfg: dict[str, Any]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for h in sorted(cfg["horizons"]):
        pin = horizon_pin(cfg, int(h))
        root = datasets_root / pin["dataset_version"]
        for path in sorted(root.rglob("*")):
            if path.is_file():
                out[f"{pin['dataset_version']}/{path.relative_to(root).as_posix()}"] = path.read_bytes()
    return out


def snapshot_entries(snapshot_root: Path, cfg: dict[str, Any]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for h in sorted(cfg["horizons"]):
        for name in SNAPSHOT_FILES:
            out[f"h{h}/{name}"] = (snapshot_root / f"h{h}" / name).read_bytes()
    return out


def preflight(cfg: dict[str, Any], datasets_root: Path, snapshot_root: Path) -> dict[str, Any]:
    problems = [*[f"[packaged] {p}" for p in upstream_sync.verify_packaged()], *[f"[dev] {p}" for p in upstream_sync.verify_dev_sources()]]
    if problems:
        raise PackageError("UPSTREAM LECH: " + "; ".join(problems))
    pins: dict[str, Any] = {"datasets": {}, "snapshots": {}}
    for h in sorted(cfg["horizons"]):
        pin = horizon_pin(cfg, int(h))
        root = datasets_root / pin["dataset_version"]
        got = {"samples_sha256": sha256_file(root / "samples.parquet"), "contract_sha256": sha256_file(root / "dataset_contract.json"), "dictionary_sha256": sha256_file(root / "data_dictionary.csv")}
        for key, value in got.items():
            if value != pin[key]:
                raise PackageError(f"h{h}: {key} {value} != pin trong cau hinh {pin[key]}")
        names = {p.name for p in (snapshot_root / f"h{h}").iterdir()}
        if names != set(SNAPSHOT_FILES):
            raise PackageError(f"h{h}: snapshot co tep {sorted(names)} != {sorted(SNAPSHOT_FILES)}")
        manifest = bl.verify_snapshot_footers(snapshot_root / f"h{h}", frozen_pin=pin["frozen"], horizon=int(h))
        if manifest["test"]["has_y_true"]:
            raise PackageError(f"h{h}: snapshot test co y_true")
        pins["datasets"][f"h{h}"] = {"dataset_version": pin["dataset_version"], **got}
        pins["snapshots"][f"h{h}"] = bl.snapshot_fingerprint(snapshot_root / f"h{h}")
    return pins


# ------------------------------------------------------------------ notebook + HANDOFF
CALL_MARKER = "# ==== CHAY KIEM GOI (ma phia tren duoc chep NGUYEN VAN tu package_for_colab.py) ===="


def notebook(delivery: str = "20261123_d2", manifest_name: str = "PACKAGE_MANIFEST.json") -> dict[str, Any]:
    def cell(index: int, kind: str, source: str) -> dict[str, Any]:
        lines = source.strip("\n").split("\n")
        cid = hashlib.sha256(f"{index}:{kind}:{source.strip()}".encode("utf-8")).hexdigest()[:12]
        c: dict[str, Any] = {"cell_type": kind, "id": cid, "metadata": {}, "source": [ln + "\n" for ln in lines[:-1]] + [lines[-1]]}
        if kind == "code":
            c.update(execution_count=None, outputs=[])
        return c

    helpers = "\n\n".join(inspect.getsource(fn) for fn in (safe_extract, runtime_hash, file_inventory, verify_package))
    probe = f"PIN_PROBE = {PIN_PROBE!r}"
    sources: list[tuple[str, str]] = [
        ("markdown", """
# Deep learning v1 — MLP / LSTM / Transformer (h1, h3) trên Google Colab GPU

Notebook **mỏng**: kiểm gói đầy đủ (cùng một hàm `verify_package` với verifier cục bộ) **trước khi chạy hay import bất kỳ mã nào của gói**, self-test CUDA thật, gọi `train_dl.py`.
**Dev/exploratory**: test của nf1/nf3 đã lộ cho regression/classification; trần claim C2; môi trường Colab khác bản ghim cục bộ ⇒ nhãn `exploratory_env_drift` là bình thường.
Mọi log, biên nhận kiểm gói (thành công **và** thất bại) và mọi artifact của run ghi lên **Drive** (`DRIVE_DIR`), không chỉ `/content`. Chạy ô 1 → ô 5 theo thứ tự. Runtime → Change runtime type → **GPU**.
"""),
        ("code", f"""
# 1) Tham số + mount Drive + trình ghi log bền vững (mọi lệnh con đều được tee lên Drive)
DRIVE_DIR = "/content/drive/MyDrive/CAPSTONE/DeepLearning/v1/{delivery}"   # THƯ MỤC THEO DELIVERY: chứa {manifest_name} và upload/ (đúng 3 zip); run ghi ra {{DRIVE_DIR}}/runs/<RUN_ID>/ và logs/
RUN_ID = "run_1"        # GIỮ NGUYÊN khi resume sau khi runtime bị reset; ĐỔI tên khi muốn chạy MỚI (GPU khác ⇒ bắt buộc đổi: môi trường khác ⇒ identity khác)
HORIZONS = "1 3"        # lần lượt h1 rồi h3

import hashlib, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from google.colab import drive
drive.mount("/content/drive")
Path(f"{{DRIVE_DIR}}/logs").mkdir(parents=True, exist_ok=True)
STAMP = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())

def tee(cmd, name):
    \"\"\"Chạy lệnh, in ra màn hình VÀ ghi song song vào {{DRIVE_DIR}}/logs/<name>_<STAMP>.log (ghi ngay từng dòng). Trả exit code.\"\"\"
    with open(f"{{DRIVE_DIR}}/logs/{{name}}_{{STAMP}}.log", "a", encoding="utf-8") as lf:
        lf.write("$ " + " ".join(map(str, cmd)) + "\\n"); lf.flush()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in proc.stdout:
            print(line, end=""); lf.write(line); lf.flush()
        rc = proc.wait(); lf.write(f"exit={{rc}}\\n")
    return rc

print("python", sys.version.split()[0]); tee(["nvidia-smi", "-L"], "nvidia_smi")
"""),
        ("code", f"""
# 2) KIỂM GÓI ĐẦY ĐỦ trước khi chạy/import bất kỳ mã nào của gói (stdlib băm + `safe_extract` + kiểm kê toàn bộ cây code/dataset/snapshot + runtime hash; SAU ĐÓ tiến trình `-I -B` kiểm config/pin/snapshot).
# Giải nén vào thư mục staging MỚI (mkdtemp) — KHÔNG xóa/ghi đè bất kỳ thư mục có sẵn nào (kể cả /content/datasets, /content/snapshot, /content/dl_v1 của việc khác).
{helpers}

{probe}

{CALL_MARKER}
STAGING = tempfile.mkdtemp(prefix="dl_v1_", dir="/content")
RECEIPT = f"{{DRIVE_DIR}}/logs/package_verify_{{STAMP}}"
try:
    receipt = verify_package(DRIVE_DIR, STAGING)
except BaseException as exc:
    Path(RECEIPT + ".json").write_text(json.dumps({{"status": "fail", "error": f"{{type(exc).__name__}}: {{exc}}", "staging": STAGING, "drive_dir": DRIVE_DIR, "python": sys.version.split()[0]}}, indent=1, ensure_ascii=False), encoding="utf-8")
    with open(RECEIPT + ".log", "a", encoding="utf-8") as lf:
        lf.write(f"THẤT BẠI: {{type(exc).__name__}}: {{exc}}\\n")
    raise
Path(RECEIPT + ".json").write_text(json.dumps(receipt, indent=1, ensure_ascii=False), encoding="utf-8")
CODE_DIR, DATA_DIR, SNAP_DIR = receipt["code_dir"], receipt["data_dir"], receipt["snapshot_dir"]
print("KIỂM GÓI ĐẠT:", receipt["runtime_code_sha256"], "| staging:", STAGING)
"""),
        ("code", """
# 3) Self-test CUDA THẬT trước khi nạp dữ liệu (không có GPU / GPU không được hỗ trợ ⇒ DỪNG, KHÔNG CPU fallback). Ghi selftest.json + environment_resolved.json lên Drive.
common = ["--datasets-root", DATA_DIR, "--snapshot-root", SNAP_DIR, "--out-root", f"{DRIVE_DIR}/runs", "--run-id", RUN_ID, "--device", "cuda"]
rc = tee([sys.executable, "-B", f"{CODE_DIR}/scripts/train_dl.py", "--selftest-only", *common], "selftest")
assert rc == 0, f"self-test thất bại (exit {rc}): KHÔNG chạy tiếp; gửi toàn bộ {DRIVE_DIR}/logs/ và {DRIVE_DIR}/runs/{RUN_ID}/ cho Claude"
"""),
        ("code", """
# 4) Huấn luyện + đánh giá h1 rồi h3 (stage all: CV -> refit -> reload-parity -> validation -> EVAL_LOCK -> test MỘT lần). Chạy lại ô này với CÙNG RUN_ID sẽ resume theo đơn vị fit hợp lệ.
rc = tee([sys.executable, "-B", f"{CODE_DIR}/scripts/train_dl.py", *common, "--horizons", *HORIZONS.split(), "--stage", "all"], "train")
print("exit code:", rc, {0: "HOÀN TẤT (mọi horizon complete)", 1: "CHƯA HOÀN TẤT (INCOMPLETE/TECH_FAIL) — KHÔNG phải kết quả cuối; vẫn gửi về", 2: "LỖI THAM SỐ", 3: "SELF-TEST/MÔI TRƯỜNG KHÔNG ĐẠT", 4: "BỊ TỪ CHỐI"}.get(rc, "?"))
"""),
        ("code", """
# 5) Xác nhận (hai mức RIÊNG): semantic + provenance (cần snapshot) và toàn vẹn byte; rồi tính lại headline/CI/gate từ bảng đã lưu (không fit)
vbase = [sys.executable, "-B", f"{CODE_DIR}/scripts/train_dl.py", "--out-root", f"{DRIVE_DIR}/runs", "--run-id", RUN_ID, "--horizons", *HORIZONS.split(), "--verify"]
tee([*vbase, "--snapshot-root", SNAP_DIR], "verify_semantic")
tee([*vbase, "--integrity-only"], "verify_integrity")
tee([sys.executable, "-B", f"{CODE_DIR}/scripts/analyze_results.py", "--run-root", f"{DRIVE_DIR}/runs/{RUN_ID}", "--out", f"{DRIVE_DIR}/runs/{RUN_ID}/SUMMARY.md"], "analyze")
print(Path(f"{DRIVE_DIR}/runs/{RUN_ID}/SUMMARY.md").read_text(encoding="utf-8")[:8000])
"""),
        ("markdown", """
## Mang gì về cho Claude

Tải **nguyên thư mục** `<DRIVE_DIR>/runs/<RUN_ID>/` (có `h1/`, `h3/`, `selftest.json`, `environment_resolved.json`, `run_manifest.json`, `SUMMARY.md`) **và** `<DRIVE_DIR>/logs/` (kể cả `package_verify_*.json/.log`) về
`D:\\MSE\\CAPSTONE\\hotel-price-intelligence\\ml\\deep_learning\\models\\v1\\<RUN_ID>\\` (logs về `...\\models\\v1\\<RUN_ID>_logs\\`), giữ nguyên mọi run cũ, rồi báo Claude đường dẫn. **Đừng chỉ gửi ảnh chụp bảng.**
Nếu exit code khác 0 hoặc self-test/kiểm gói thất bại: gửi toàn bộ nội dung `logs/` và `runs/<RUN_ID>/` hiện có.
"""),
    ]
    cells = [cell(i, kind, src) for i, (kind, src) in enumerate(sources)]
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"}, "accelerator": "GPU",
                                         "colab": {"provenance": []}}, "nbformat": 4, "nbformat_minor": 5}


def handoff_text(partial: dict[str, Any], delivery: str) -> str:
    files, idt = partial["files"], partial["identity"]
    rows = "\n".join(f"| `{name}` | {info['bytes'] / 1e6:.2f} MB | {info['n_entries']} | `{info['sha256']}` |" for name, info in files.items())
    ref = ", ".join(f"{k}=={v}" for k, v in idt["reference_runtime"].items())
    return f"""# HANDOFF — deep learning v1 (giao hàng `{delivery}`)

Hồi quy giá bằng **MLP / LSTM / Transformer** cho **h1 (`ds_20261010_nf1`)** và **h3 (`ds_20261010_nf3`)**, so với persistence và HGB-L1 đóng băng (cùng split/metric). **Dev/exploratory**: test nf1/nf3 đã lộ cho
regression/classification, cửa sổ ngày ngắn, trần claim **C2**; C3 chỉ với holdout sạch sau rebuild cuối tháng 11. Kết quả tốt hay xấu đều hợp lệ; không có mục tiêu accuracy 80% (persistence đã ~94–96%).

## Làm theo thứ tự này

1. Trên Drive tạo thư mục **riêng theo giao hàng** `MyDrive/CAPSTONE/DeepLearning/v1/{delivery}` (tức `DRIVE_DIR = /content/drive/MyDrive/CAPSTONE/DeepLearning/v1/{delivery}`) và upload đúng cấu trúc, giữ nguyên tên file
   (thư mục `upload/` phải chứa **đúng ba** zip, không tệp nào khác):
   ```
   {delivery}/
     PACKAGE_MANIFEST.json
     upload/dl_v1_code.zip
     upload/datasets.zip
     upload/baseline_snapshot.zip
   ```
   Mở `dl_v1_colab.ipynb` (File → Upload notebook). Thư mục giao hàng thực có **7 tệp**: bốn tệp ở gốc (`PACKAGE_MANIFEST.json`, `dl_v1_colab.ipynb`, `HANDOFF.md`, `SHA256SUMS.txt`) + ba zip. `HANDOFF.md` và `SHA256SUMS.txt`
   (digest ngoài của mọi tệp giao, trừ chính nó) chỉ để đối chiếu, không cần upload.
2. Colab (Pro): **Runtime → Change runtime type → GPU**. Chạy lần lượt **ô 1 → ô 5** (ô cuối là phần “mang kết quả về”).
3. **Ô 2 = kiểm gói đầy đủ, trước khi chạy/import bất kỳ mã nào của gói:** đúng ba zip (manifest + thư mục `upload/`), kích thước + SHA-256, giải nén **thủ công** vào thư mục staging **mới** (`/content/dl_v1_<ngẫu nhiên>`; không xóa hay ghi đè thư mục
   `/content/...` có sẵn), số entry, **kiểm kê toàn bộ cây** code (kể cả `scripts/train_dl.py`, `scripts/analyze_results.py`), dataset, snapshot, runtime hash **không import**; chỉ sau đó một tiến trình `python -I -B` (không GPU) kiểm config, upstream,
   pin dataset, fingerprint snapshot, baseline test không có `y_true`. Ghi biên nhận `logs/package_verify_*.json` cho **cả đạt lẫn thất bại**. Sai ⇒ dừng, không chạy tiếp. Mỗi lần chạy lại ô 2 tạo một staging mới (mỗi cái ~15 MB; không tự xóa).
4. **Ô 3** = self-test **CUDA thật** (mọi họ mô hình, lặp 20 bước huấn luyện, save→reload) **trước khi nạp dữ liệu**. Thất bại hoặc GPU không được hỗ trợ ⇒ **dừng, gửi log; không có CPU fallback**.
5. **Ô 4** chạy h1 rồi h3 (stage `all`). Mỗi horizon có 114–162 lần fit; trần mềm 4 giờ/horizon (thời gian thật chưa đo — thử nghiệm CPU chỉ có 8 fit 1 epoch). Exit 0 = hoàn tất; **1 = INCOMPLETE/TECH_FAIL (không phải kết quả cuối; vẫn gửi về)**; 2/3/4 = lỗi tham số / self-test / từ chối.
6. **Ô 5** xác nhận ở hai mức riêng (semantic + provenance; toàn vẹn byte) rồi tính lại số liệu từ bảng đã lưu (`SUMMARY.md`) và nhắc việc mang kết quả về.

## Resume và môi trường

- Runtime bị reset giữa chừng: **giữ nguyên `RUN_ID`** (và `DRIVE_DIR`), chạy lại ô 1 → 4. Staging `/content` mới được tạo lại; kết quả nằm trên Drive nên không phụ thuộc đường `/content`. Đơn vị fit đã lưu (seed/fold) hợp lệ được tái dùng; gián đoạn **giữa một lần fit** thì lần fit đó chạy lại từ đầu (attempt được ghi).
- Identity của run gồm cả **môi trường** (phiên bản torch/numpy/pandas/pyarrow/CUDA/cuDNN, **tên GPU/capability**) và mã/cấu hình/dataset/baseline. Colab cấp GPU khác (ví dụ T4 → L4) hoặc cập nhật thư viện ⇒ run-dir cũ bị **từ chối**; hãy **đổi `RUN_ID`** (không gộp seed từ hai môi trường).
- Môi trường Colab ≠ bản ghim cục bộ ({ref}) ⇒ báo cáo gắn `exploratory_env_drift`: bình thường, không phải lỗi. Gói **không pip/tải gì**; thiếu thư viện (vd `psutil`) ⇒ self-test dừng và ghi log.
- Đầu ra nằm **trên Drive** ngay từ đầu: `<DRIVE_DIR>/runs/<RUN_ID>/{{h1,h3,selftest.json,environment_resolved.json,run_manifest.json,SUMMARY.md}}` và `<DRIVE_DIR>/logs/` (mọi lệnh được tee từng dòng, kể cả lỗi trước khi train).

## Mang kết quả về (đường thật)

Tải **nguyên** `<DRIVE_DIR>/runs/<RUN_ID>/` (giải nén nếu Drive nén thành zip) về
`D:\\MSE\\CAPSTONE\\hotel-price-intelligence\\ml\\deep_learning\\models\\v1\\<RUN_ID>\\` và `<DRIVE_DIR>/logs/` về `...\\models\\v1\\<RUN_ID>_logs\\`; không ghi đè run cũ; rồi báo Claude đường dẫn.
Trên máy chính chỉ **xác minh/phân tích** (không train): `python -B scripts/train_dl.py --verify --integrity-only ...` (byte) hoặc `--verify --snapshot-root <baseline_snapshot>` (semantic + provenance), và `scripts/analyze_results.py`.

## Phải nhớ khi đọc kết quả

- Luôn báo **lift so với persistence** và so với HGB-L1; Acc@20% đơn lẻ đã bão hòa. Không viết “không overfit / không leakage” từ test đã lộ; “không đo được khác biệt” ≠ “tương đương”.
- Giá trị cấu hình khóa theo protocol DL-PROTO-v1 r2 (16 candidate × 3 seed, CV có purge, ensemble = trung bình **giá**, A1/mlp_l2 là chẩn đoán); gói **không** cho đổi lưới/seed/margin.
- Baseline test **không có `y_true`**. Nhãn test chỉ được đọc sau EVAL_LOCK đã xác minh; kết quả test được commit bền theo thứ tự bảng → khối → receipt → `test_scored`. **Trước** `test_scored` (mất kết nối giữa chừng) lần chạy lại **có thể chấm lại**
  với cùng lock/checkpoint/baseline/seed, không đổi lựa chọn, và mọi `test_read_started` được giữ trong lịch sử phơi nhiễm; **sau** `test_scored` chỉ hoàn tất từ artifact đã commit (0 lần đọc lại raw test, 0 fit).
- Self-test CUDA ở ô 3 là bằng chứng **đầu tiên** cho đường GPU của mã này; chưa có chứng cứ GPU nào trước đó. Gói chưa từng chạy trên Colab/Drive thật; thời gian và bộ nhớ GPU chưa đo.

## Tập tệp trong gói

| File (trong `upload/`) | Kích thước | Số entry | SHA-256 |
|---|---|---:|---|
{rows}

`runtime_code_sha256` = `{idt['runtime_code_sha256']}` · `config_sha256` = `{idt['config_sha256']}` · protocol `{idt['protocol_sha256']}` · input manifest `{idt['input_manifest_sha256']}`
"""


# ------------------------------------------------------------------ build + verify
def sha256sums_text(dest: Path) -> str:
    lines = [f"{sha256_file(dest / rel)}  {rel}" for rel in ("PACKAGE_MANIFEST.json", "dl_v1_colab.ipynb", "HANDOFF.md", *PACKAGE_FILES)]
    return "\n".join(lines) + "\n"


def _checked_root(out_root: Path) -> Path:
    root = Path(out_root)
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def build(delivery: str, out_root: Path, datasets_root: Path, snapshot_root: Path) -> Path:
    safe_delivery_name(delivery)                                             # TRUOC preflight va truoc khi tao bat cu thu gi
    cfg = load_config()
    pins = preflight(cfg, datasets_root, snapshot_root)
    root = _checked_root(out_root)
    final = root / delivery
    if final.exists():
        raise PackageError(f"{final} da ton tai; khong ghi de (sua => delivery moi)")
    dest = root / f".building_{delivery}"
    try:
        dest.mkdir()                                                         # doc quyen: da co => khong phai cua ta => khong xoa
    except FileExistsError as exc:
        raise PackageError(f"{dest} da ton tai (lan dong goi khac dang chay hoac bo do); kiem tra thu cong") from exc
    try:
        _build_into(dest, delivery, cfg, pins, datasets_root, snapshot_root)
        report = verify_delivery(dest, label=delivery)
        os.replace(dest, final)                                              # chi goi da qua verify moi xuat hien duoi ten giao hang
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)                              # chi thu muc tam do CHINH ta vua tao
        raise
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return final


def _build_into(dest: Path, delivery: str, cfg: dict[str, Any], pins: dict[str, Any], datasets_root: Path, snapshot_root: Path) -> None:
    (dest / "upload").mkdir()
    code = code_entries()
    zips = {"upload/dl_v1_code.zip": code, "upload/datasets.zip": dataset_entries(datasets_root, cfg), "upload/baseline_snapshot.zip": snapshot_entries(snapshot_root, cfg)}
    files: dict[str, Any] = {}
    for name, entries in zips.items():
        write_zip(dest / name, entries)
        files[name] = {"sha256": sha256_file(dest / name), "bytes": (dest / name).stat().st_size, "n_entries": len(entries)}
    def _inv(entries: dict[str, bytes]) -> dict[str, Any]:
        return {rel: {"sha256": _sha(data), "bytes": len(data)} for rel, data in sorted(entries.items())}
    inventory = _inv(code)
    proto = cfg["protocol"]
    identity = {"runtime_code_sha256": codeid.runtime_code_sha256(), "config_sha256": cfg["config_sha256"], "protocol_sha256": proto["protocol_sha256"], "input_manifest_sha256": proto["input_manifest_sha256"],
                "upstream_manifest_sha256_lf": upstream_sync.manifest_sha256(), "reference_runtime": cfg["reference_runtime"], "code_inventory": inventory,
                "dataset_inventory": _inv(zips["upload/datasets.zip"]), "snapshot_inventory": _inv(zips["upload/baseline_snapshot.zip"]), **pins}
    partial = {"files": files, "identity": identity}
    nb_bytes = (json.dumps(notebook(delivery), ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    handoff_bytes = handoff_text(partial, delivery).encode("utf-8")
    (dest / "dl_v1_colab.ipynb").write_bytes(nb_bytes)
    (dest / "HANDOFF.md").write_bytes(handoff_bytes)
    manifest = {"schema": SCHEMA, "delivery": delivery, "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "files": files, "identity": identity,
                "companions": {"dl_v1_colab.ipynb": {"sha256": _sha(nb_bytes), "bytes": len(nb_bytes)}, "HANDOFF.md": {"sha256": _sha(handoff_bytes), "bytes": len(handoff_bytes)}},
                "caveats": ["dev/exploratory: test nf1/nf3 da lo; tran claim C2", "GPU that + self-test CUDA chua tung chay voi ma nay; o 3 la bang chung dau tien", "moi truong Colab khac tham chieu cuc bo => exploratory_env_drift",
                            "khong pip/tai ve; thieu thu vien => dung va ghi log"]}
    (dest / "PACKAGE_MANIFEST.json").write_bytes((canonical_json(manifest) + "\n").encode("utf-8"))
    (dest / "SHA256SUMS.txt").write_text(sha256sums_text(dest), encoding="utf-8", newline="\n")      # digest NGOAI, khong tu tham chieu


def verify_delivery(dest: Path, label: str | None = None) -> dict[str, Any]:
    """Kiem lai goi da ghi NHU Colab se dung (T21). Fail-closed: moi bat thuong => PackageError. Lop ngoai (chi co o may chinh): bam/kich thuoc zip + companion, digest ngoai SHA256SUMS, tap tep giao dung
    chinh xac. Lop TRONG = `verify_package` - CUNG MOT HAM voi o 2 cua notebook (tap zip dung 3, upload/ dung 3 tep, SHA-256, giai nen an toan vao staging MOI, entry, kiem ke TOAN BO cay code/dataset/snapshot,
    runtime hash, roi tien trinh `-I -B` kiem config/upstream/pin dataset/fingerprint snapshot/khong y_true)."""
    manifest = json.loads((dest / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
    problems: list[str] = []
    for name, info in {**manifest["files"], **manifest["companions"]}.items():
        p = dest / name
        if not p.is_file() or sha256_file(p) != info["sha256"] or p.stat().st_size != info["bytes"]:
            problems.append(f"{name}: hash/kich thuoc khac manifest")
    try:
        sums_ok = (dest / "SHA256SUMS.txt").is_file() and (dest / "SHA256SUMS.txt").read_text(encoding="utf-8") == sha256sums_text(dest)
    except OSError:                                                          # file giao thieu => khong tinh duoc digest ngoai => khong khop (van la PackageError, khong lo loai loi khac)
        sums_ok = False
    if not sums_ok:
        problems.append("SHA256SUMS.txt thieu hoac khong khop cac file giao")
    extra = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()
                   and p.relative_to(dest).as_posix() not in {*PACKAGE_FILES, "PACKAGE_MANIFEST.json", "dl_v1_colab.ipynb", "HANDOFF.md", "SHA256SUMS.txt"})
    if extra:
        problems.append(f"file ngoai danh sach giao: {extra}")
    if problems:
        raise PackageError("; ".join(problems))
    with tempfile.TemporaryDirectory() as tmp:
        try:
            receipt = verify_package(dest, _staging(tmp))
        except Exception as exc:  # noqa: BLE001
            raise PackageError(f"verify_package that bai: {type(exc).__name__}: {exc}") from exc
    ident = manifest["identity"]
    return {"verified": True, "delivery": label or dest.name, "files": {n: i["sha256"] for n, i in manifest["files"].items()}, "companions": {n: i["sha256"] for n, i in manifest["companions"].items()},
            "runtime_code_sha256": ident["runtime_code_sha256"], "config_sha256": ident["config_sha256"], "n_code_files": receipt["n_code_files"]}


def _staging(tmp: str) -> Path:
    """Staging MOI (con truc tiep cua thu muc tam that) cho verify_package: no tu tao cac thu muc con."""
    d = Path(tmp) / "staging"
    d.mkdir()
    return d


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--delivery", required=True, help="ten thu muc giao hang (basename an toan), vd 20261122_d1")
    ap.add_argument("--datasets-root", default=str(WORKSPACE / "outputs" / "datasets"))
    ap.add_argument("--snapshot-root", default=str(ML_DIR / "deep_learning" / "results" / "baseline_snapshot"))
    ap.add_argument("--out-root", default=str(ML_DIR / "deep_learning" / "colab" / "v1"))
    ap.add_argument("--verify-only", action="store_true", help="chi kiem lai mot delivery da ton tai (khong dong goi)")
    args = ap.parse_args(argv)
    if args.verify_only:
        report = verify_delivery(Path(args.out_root) / safe_delivery_name(args.delivery))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    dest = build(args.delivery, Path(args.out_root), Path(args.datasets_root), Path(args.snapshot_root))
    print(f"da dong goi: {dest}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"PACKAGE FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(2)
