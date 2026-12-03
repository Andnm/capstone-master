"""Vo FinalBuild_v2 cho weighted h7/h14 (WX-PROTO-v1 + erratum 1, 2). Nam o goc ZIP, canh `pkg/` va `run_finalbuild.py`.

preflight  CHI DOC Drive: lineage, dataset (pin + cay tep, tren ban chep o may), moi truong, chu ky + cau truc upstream h7 VA h14, journal (xung dot duong dan cu, guard xuyen identity/mode,
           marker cua identity hien hanh, marker h7/h14 sai vi tri). 0 ghi len Drive o ca duong thanh cong va loi (kiem bang bam cay thu muc truoc/sau). Khong goi runner.
train      chay lai preflight (khong co duong lech moi truong), roi: ket qua da co => chi xac minh; chua co => run_weighted_ext_v1.py, xac minh, publish.
           Ket qua chi duoc nhan khi co DU h7 va h14.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent
sys.path[:0] = [str(BUNDLE / "pkg"), str(BUNDLE)]

from run_finalbuild import publish, read_json, require_complete, run_logged, save_failure, verify_result  # noqa: E402

HORIZONS = (7, 14)
MODE = "wx_official"
MARKER_NAMES = tuple(f"h{h}.{kind}.json" for h in HORIZONS for kind in ("outcomes_opened", "done"))


class PreflightError(RuntimeError):
    pass


def layout(capstone):
    capstone = Path(capstone)
    regression = capstone / "FinalBuild" / "Regression"
    return {
        "dataset_root": capstone / "Datasets",
        "current": capstone / "FinalBuild_v2" / "Weighted_h7_h14",
        "journal": capstone / "FinalBuild" / "Weighted" / "_journal",
        "old_journal": capstone / "Weighted" / "_journal",
        "reg_journal": regression / "_journal",
        "reg_runs": {7: regression / "run_1_h7", 14: regression / "run_1"},
    }


def tree_digest(root):
    """Bam ten + noi dung moi tep/thu muc duoi `root`; None neu khong ton tai."""
    root = Path(root)
    if not root.exists():
        return None
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + (b"/" if path.is_dir() else b"\0"))
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def watched_digests(paths, target):
    # Colab can autosave the notebook in target.parent during preflight.
    roots = {"run_output": target, "journal": paths["journal"], "old_journal": paths["old_journal"], "regression_journal": paths["reg_journal"],
             "regression_h7": paths["reg_runs"][7], "regression_h14": paths["reg_runs"][14]}
    return {name: tree_digest(root) for name, root in roots.items()}


def old_journal_conflicts(root):
    """Marker h7/h14 o journal weighted DUONG DAN CU, o MOI do sau (chep bet/long tu Drive van tinh), bat ke identity (erratum 2 muc 4.3). Marker h1/h3 khong tinh."""
    return sorted(path.as_posix() for name in MARKER_NAMES for path in Path(root).rglob(name))


def misplaced_markers(root):
    """Marker h7/h14 o journal HIEN HANH nam sai cho (khac `<root>/<identity>/<marker>`): guard_scope/Journal khong thay chung nen vo phai chan."""
    root = Path(root)
    return sorted(path.as_posix() for name in MARKER_NAMES for path in root.rglob(name) if len(path.relative_to(root).parts) != 2)


def require_both_horizons(result, path):
    """CLI goc cho chay le tung horizon; ban giao nay luon can DU h7 va h14 (require_complete chi xet cac horizon co mat)."""
    got = sorted(int(h) for h in result["statuses"])
    if got != list(HORIZONS):
        raise RuntimeError(f"Ket qua chi co horizon {got}, ban giao nay can du {list(HORIZONS)}: {path}. Giu nguyen thu muc va journal de doi chieu.")
    return result


def preflight(capstone, work, run_id, *, allow_env_drift=False):
    from family_common.upstream_pin import check_pin
    from reg_v4.contract import check_dataset_pin, load_config_v4
    from reg_v4.data import verify_samples_header
    from reg_v4.dataset_check import verify_dataset_tree
    from reg_v4.journal import AuditRequired, Journal, journal_dir_for, make_identity
    from reg_v4.lineage import verify_lineage
    from training.provenance import verify_dataset
    from training.run_transaction import validate_run_id
    from training.schema import read_dictionary, select_features
    from training.v3_runtime import check_environment
    from wl_v2.upstream import open_upstream
    from wx_v1.config import horizon_cfg, load_config
    from wx_v1.guard_ext import guard_scope

    run_id = validate_run_id(run_id)
    if run_id.startswith("smoke_"):
        raise PreflightError("run-id 'smoke_*' khong dung cho lan chay official")
    paths = layout(capstone)
    target = paths["current"] / run_id
    before = watched_digests(paths, target)
    pkg = BUNDLE / "pkg"
    spec = read_json(BUNDLE / "package.json")
    lineage = read_json(pkg / "lineage.json")
    reg_cfg = load_config_v4(pkg / "configs" / "train_v4.yaml")
    cfg = load_config(pkg / "configs" / "wx_v1.yaml", reg_cfg=reg_cfg)
    info = verify_lineage(lineage, code_root=pkg, expect_family=spec["family"], expect_config_sha256=cfg["config_sha256"])
    if info["delivery_id"] != spec["delivery_id"]:
        raise PreflightError("delivery_id trong ZIP khong khop lineage")

    name = lineage["dataset_pin"]["dataset_version"]
    dataset = Path(work) / "dataset" / name
    if not dataset.is_dir():
        source = paths["dataset_root"] / name
        if not source.is_dir():
            raise PreflightError(f"khong thay dataset tren Drive: {source}")
        print(f"Chep dataset vao may: {source}", flush=True)
        shutil.copytree(source, dataset)
    meta = verify_dataset(dataset)
    check_dataset_pin(meta, reg_cfg)
    pin = reg_cfg["dataset_pin"]
    verify_dataset_tree(dataset, expected_output_checksums_sha256=pin["output_checksums_sha256"], expected_file_count=int(pin["file_count"]))
    verify_samples_header(dataset / "samples.parquet", meta)
    features = select_features(read_dictionary(dataset))
    environment = check_environment(cfg, allow_drift=allow_env_drift)

    upstream, errors = {}, []
    for h in HORIZONS:
        run = paths["reg_runs"][h]
        try:
            if not run.is_dir():
                raise FileNotFoundError("khong thay thu muc run hoi quy")
            upstream[h] = open_upstream(run, h, horizon_cfg(cfg, h), features, notebook_manifest=pkg / "upstream_notebook_manifest.json",
                                        journal_root=paths["reg_journal"], dataset_meta=meta)
        except Exception as exc:  # noqa: BLE001 - gom loi ca hai horizon de bao mot lan
            errors.append(f"h{h}: {run}: {type(exc).__name__}: {exc}")
    if errors:
        raise PreflightError("upstream chua mo duoc (can CA h7 va h14, chua train gi):\n" + "\n".join(errors))

    conflicts = old_journal_conflicts(paths["old_journal"])
    if conflicts:
        raise AuditRequired("AUDIT: journal weighted o duong dan cu co marker h7/h14, can doi chieu truoc khi chay: " + ", ".join(conflicts))
    stray = misplaced_markers(paths["journal"])
    if stray:
        raise AuditRequired("AUDIT: marker h7/h14 nam sai vi tri trong journal weighted hien hanh, can doi chieu truoc khi chay: " + ", ".join(stray))
    identity = make_identity(mode=MODE, config_sha256=cfg["config_sha256"], dataset_name=meta["dataset_name"], dataset_content_sha256=meta["samples_content_sha256"],
                             lineage_aggregate_sha256=info["aggregate_sha256"], family=spec["family"])
    own = journal_dir_for(paths["journal"], identity)
    journal = Journal(paths["journal"], identity, readonly=True) if own.exists() else None
    states = {}
    for h in HORIZONS:
        guard_scope(paths["journal"], identity, h)
        states[h] = check_pin(journal, h, upstream[h].pin) if journal is not None else "none"
        if states[h] == "outcomes_opened":
            raise AuditRequired(f"AUDIT: h{h} da mo nhan TEST nhung chua hoan tat ({own}). Khong chay lai de cham test.")

    changed = sorted(key for key, value in watched_digests(paths, target).items() if value != before[key])
    if changed:
        raise PreflightError(f"cay thu muc thay doi trong luc tien kiem (co phien khac dang ghi?): {changed}")
    summary = {
        "stage": "preflight", "run_id": run_id, "delivery_id": info["delivery_id"], "lineage_aggregate_sha256": info["aggregate_sha256"], "config_sha256": cfg["config_sha256"],
        "environment": environment["status"], "dataset": meta["dataset_name"],
        "upstream": {h: {"run": str(paths["reg_runs"][h]), "pin_sha256": upstream[h].pin_sha256, "model": upstream[h].hgb_pure.get("model_name"),
                         "contract_complete": upstream[h].contract_complete} for h in HORIZONS},
        "journal": {"root": str(paths["journal"]), "identity_dir": own.name, "states": states},
        "result": "da co (buoc train chi xac minh)" if target.exists() else "chua co",
        "drive_writes": "khong (bam dich cua run, journal va upstream truoc = sau)",
    }
    return summary, {"paths": paths, "spec": spec, "lineage": lineage, "dataset": dataset, "target": target, "run_id": run_id}


def train(capstone, work, run_id):
    summary, ctx = preflight(capstone, work, run_id)
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str), flush=True)
    from wx_v1.verify_run import verify_weighted_ext_run

    paths, lineage, target, run_id = ctx["paths"], ctx["lineage"], ctx["target"], ctx["run_id"]
    pkg = BUNDLE / "pkg"

    def verify(path):
        return require_both_horizons(verify_result(path, MODE, lineage, paths["journal"], verify_weighted_ext_run), path)

    if target.exists():
        result = verify(target)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str), flush=True)
        require_complete(result, target)
        print(f"Da xac minh ket qua hien co (khong chay lai): {target}", flush=True)
        return result

    output = Path(work) / "out"
    log = Path(work) / f"{run_id}.log"
    source = output / ctx["dataset"].name / run_id
    rc, published = None, False
    try:
        command = [
            sys.executable, "-X", "utf8", "-u", str(pkg / "scripts" / ctx["spec"]["script"]),
            "--dataset-dir", str(ctx["dataset"]), "--mode", MODE, "--run-id", run_id,
            "--lineage", str(pkg / "lineage.json"), "--code-root", str(pkg),
            "--output-root", str(output), "--journal-root", str(paths["journal"]),
            "--regression-run-dir", str(paths["reg_runs"][14]), "--regression-h7-run-dir", str(paths["reg_runs"][7]),
            "--regression-journal-root", str(paths["reg_journal"]),
            "--regression-notebook-manifest", str(pkg / "upstream_notebook_manifest.json"),
        ]
        rc = run_logged(command, log)
        print(f"EXIT CODE {rc}", flush=True)
        if rc == 5:
            raise RuntimeError("AUDIT: journal bao luot cham TEST can doi chieu. Giu log va journal; khong chay lai.")
        if rc not in (0, 1) or not source.is_dir():
            raise RuntimeError(f"Train dung voi exit {rc} hoac chua tao duoc thu muc ket qua. Xem loi goc trong log.")
        verify(source)
        result = publish(source, target, verify)
        published = True
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str), flush=True)
        require_complete(result, target)
        if rc != 0:
            raise RuntimeError(f"Train bao exit {rc}. Goi ket qua da xac minh tai {target}, can kiem tra log.")
    except (Exception, KeyboardInterrupt) as exc:
        try:
            save_failure(paths["current"], source.parent, run_id, MODE, rc, log, exc, published=published)
        except OSError as save_error:
            print(f"Khong luu duoc chan doan len Drive: {save_error}", flush=True)
        raise
    print(f"Da xac minh goi ket qua: {target}", flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--capstone-dir", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--run-id", default="wx_run_1")
    parser.add_argument("--stage", required=True, choices=("preflight", "train"))
    parser.add_argument("--allow-env-drift", action="store_true", help="chi voi --stage preflight (kiem tren may khong dung ban ghim)")
    args = parser.parse_args(argv)
    if args.allow_env_drift and args.stage != "preflight":
        parser.error("--allow-env-drift chi dung duoc voi --stage preflight")
    if args.stage == "preflight":
        summary, _ = preflight(args.capstone_dir, args.work_dir, args.run_id, allow_env_drift=args.allow_env_drift)
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str), flush=True)
    else:
        train(args.capstone_dir, args.work_dir, args.run_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
