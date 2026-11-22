"""Chay ca thi nghiem weighted_v1 (protocol WL-PROTO-v4): preflight -> doc du lieu (chi train/validation) -> exposure snapshot (TRUOC moi fit) -> pipeline tung horizon ->
ghi ket qua trong MOT giao dich (thu muc tam -> doi ten nguyen tu; loi => `<run_id>.failed-<ts>`, khong ghi de). Loi ky thuat o BAT KY nhanh nao => ca run FAILED.
"""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
import yaml

from . import common
from . import provenance as prov
from . import reader as rd
from .common import CLAIM_LEVEL, WLFailed, WLInvalidInput, WLReproducibilityFailed, canonical_json, file_sha256, json_sha256, validate_horizon_keys, validate_run_id
from .decision import classify
from .fitting import FitLedger, make_estimator_factory
from .ids import assert_unique_ids, build_row_ids
from .pipeline import HorizonInputs, run_horizon
from training.encoder import TreeEncoder
from training.schema import read_dictionary, select_features
from training.v3_contract import RATIO_BLOCK_COLUMNS, RATIO_BLOCK_SHA256, add_ratio_block, feature_list_sha256


def load_config(path: Path | str) -> dict[str, Any]:
    path = Path(path)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["config_sha256"] = file_sha256(path)
    cfg["config_path"] = str(path)
    for key in ("version", "protocol", "alphas", "horizons", "cv", "bootstrap", "hgb_fixed", "budget", "replay", "runtime"):
        if key not in cfg:
            raise WLFailed(f"config thieu khoa {key!r}")
    if [float(a) for a in cfg["alphas"]] != [1.0, 2.0, 4.0, 8.0]:
        raise WLFailed(f"luoi alpha khac luoi khoa [1,2,4,8]: {cfg['alphas']}")
    return cfg


def environment_label(cfg: Mapping[str, Any], libs: Mapping[str, str | None]) -> dict[str, Any]:
    pinned = cfg.get("v3_pinned_environment", {})
    mismatch = {k: {"pinned": pinned[k], "actual": libs.get(k if k != "scikit-learn" else "sklearn")} for k in ("sklearn", "pandas", "numpy") if k in pinned and libs.get(k) != pinned[k]}
    return {"status": "pinned" if not mismatch else "exploratory_env_drift", "mismatch": mismatch}


def verify_frozen_inputs(cfg: Mapping[str, Any], workspace: Path) -> dict[str, Any]:
    """Tham so/routing trong config phai bang report dong bang (da ghim trong manifest) va kwargs co dinh phai bang train_v3.yaml."""
    out: dict[str, Any] = {}
    v3 = yaml.safe_load((workspace / "hotel-price-intelligence" / "ml" / "regression" / "configs" / "train_v3.yaml").read_text(encoding="utf-8"))
    fixed_v3 = v3["tuning"]["families"]["hgb_l1"]["fixed"]
    if dict(fixed_v3) != dict(cfg["hgb_fixed"]):
        raise WLFailed(f"hgb_fixed {cfg['hgb_fixed']} != train_v3.yaml {fixed_v3}")
    for key, hcfg in cfg["horizons"].items():
        report = json.loads((workspace / hcfg["frozen_report"]).read_text(encoding="utf-8"))
        fin = report["finalists"][hcfg["model"]]
        if dict(fin["params"]) != dict(hcfg["params"]) or fin["matrix"] != hcfg["matrix"]:
            raise WLFailed(f"h{key}: params/matrix trong config != report dong bang ({fin['params']}, {fin['matrix']})")
        pol = report["routing"]["policy_by_model"][hcfg["model"]]
        got = {mode: bool(v["use_model"]) for mode, v in pol.items()}
        if got != {m: bool(v) for m, v in hcfg["routing"].items()}:
            raise WLFailed(f"h{key}: routing trong config {hcfg['routing']} != report dong bang {got}")
        out[key] = {"model": hcfg["model"], "params": dict(fin["params"]), "matrix": fin["matrix"], "routing": got}
    return out


def build_matrices(train: pd.DataFrame, val: pd.DataFrame, features: list[str], matrix: str) -> tuple[np.ndarray, np.ndarray]:
    if matrix == "tree":
        enc = TreeEncoder(features)
        Xtr, Xva = enc.transform(train).to_numpy(float), enc.transform(val).to_numpy(float)
    elif matrix == "tree_block":
        enc = TreeEncoder(list(features) + list(RATIO_BLOCK_COLUMNS))
        Xtr, Xva = enc.transform(add_ratio_block(train)).to_numpy(float), enc.transform(add_ratio_block(val)).to_numpy(float)
    else:
        raise WLInvalidInput(f"matrix khong ho tro: {matrix!r}")
    if np.isinf(Xtr).any() or np.isinf(Xva).any():
        raise WLFailed("ma tran feature co inf")
    return Xtr, Xva


def load_horizon_inputs(cfg: Mapping[str, Any], key: str, workspace: Path) -> tuple[HorizonInputs, str]:
    hcfg = cfg["horizons"][key]
    h = int(key)
    samples_path = workspace / hcfg["samples"]
    dataset_dir = samples_path.parent
    sha = file_sha256(samples_path)                                    # bam bytes: duoc phep, khong giai ma nhan test
    footer = rd.footer_info(samples_path)
    if cfg.get("samples_rows") is not None and footer["num_rows"] != int(cfg["samples_rows"]):
        raise WLFailed(f"h{h}: footer num_rows {footer['num_rows']} != {cfg['samples_rows']}")
    features = select_features(read_dictionary(dataset_dir))
    columns = rd.projection_columns(features, h)
    rd.assert_no_foreign_labels(columns, h)
    missing = [c for c in columns if c not in footer["columns"]]
    if missing:
        raise WLFailed(f"h{h}: thieu cot trong samples.parquet: {missing}")
    raw = rd.read_samples(samples_path, columns)
    train, val, info = rd.prepare_horizon_frames(raw, h)
    train["row_id"] = build_row_ids(sha, h, train)
    val["row_id"] = build_row_ids(sha, h, val)
    assert_unique_ids(train["row_id"].to_numpy(dtype=object), train, f"h{h} train ids")
    assert_unique_ids(val["row_id"].to_numpy(dtype=object), val, f"h{h} validation ids")
    Xtr, Xva = build_matrices(train, val, features, hcfg["matrix"])
    matrix_cols = list(features) + (list(RATIO_BLOCK_COLUMNS) if hcfg["matrix"] == "tree_block" else [])
    feat_sha = feature_list_sha256(list(features))
    matrix_sha = feature_list_sha256(matrix_cols)
    report_path = workspace / hcfg.get("frozen_report", "")
    features_check = "frozen_report_unavailable"
    if hcfg.get("frozen_report") and report_path.is_file():
        rep_json = json.loads(report_path.read_text(encoding="utf-8"))
        if "features" in rep_json:
            if list(rep_json["features"]["list"]) != list(features) or rep_json["features"]["sha256"] != feat_sha:
                raise WLFailed(f"h{h}: danh sach feature (thu tu + SHA) khac report dong bang")
            if hcfg["matrix"] == "tree_block" and (rep_json["ratio_block"]["sha256"] != RATIO_BLOCK_SHA256 or list(rep_json["ratio_block"]["columns"]) != list(RATIO_BLOCK_COLUMNS)):
                raise WLFailed(f"h{h}: khoi ratio-1.0 khac report dong bang")
            features_check = "matches_frozen_report"
        else:
            features_check = "frozen_report_without_features"
    info = {**info, "samples_sha256": sha, "n_features": len(features), "matrix": hcfg["matrix"], "matrix_columns": int(Xtr.shape[1]), "features_list": list(features),
            "features_sha256": feat_sha, "matrix_columns_list": matrix_cols, "matrix_columns_sha256": matrix_sha,
            "ratio_block_sha256": (RATIO_BLOCK_SHA256 if hcfg["matrix"] == "tree_block" else None), "features_check": features_check}
    return HorizonInputs(horizon=h, train=train, val=val, X_train=Xtr, X_val=Xva, sample_info=info), sha


def load_frozen(cfg: Mapping[str, Any], key: str, workspace: Path, samples_sha: str) -> tuple[pd.DataFrame, np.ndarray]:
    hcfg = cfg["horizons"][key]
    cols = ["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "current_price", "y_true", hcfg["frozen_columns"]["pure"], hcfg["frozen_columns"]["routed"]]
    frozen = rd.read_frozen_validation(workspace / hcfg["frozen_predictions"], cols)
    ids = build_row_ids(samples_sha, int(key), frozen)
    assert_unique_ids(ids, frozen, f"h{key} frozen ids")
    return frozen, ids


class RunTransaction:
    """Thu muc tam -> doi ten nguyen tu khi PASS; loi => `<run_id>.failed-<ts>`. Ten run da ton tai => tu choi (khong ghi de)."""

    def __init__(self, root: Path | str, run_id: str):
        validate_run_id(run_id)                                                      # TRUOC khi tao bat ky thu muc nao
        self.root, self.run_id = Path(root), run_id
        self.final = self.root / run_id
        self.tmp = self.root / f"{run_id}.tmp"
        if self.final.exists() or self.tmp.exists() or any(self.root.glob(f"{run_id}.failed-*")):
            raise WLFailed(f"run-id {run_id!r} da ton tai trong {self.root} (khong ghi de)")
        self.root.mkdir(parents=True, exist_ok=True)
        root_r = self.root.resolve()
        for cand in (self.final, self.tmp, self.root / f"{run_id}.failed-00000000T000000"):
            if cand.resolve().parent != root_r:
                raise WLFailed(f"duong dan {cand} nam ngoai root {root_r}")
        self.tmp.mkdir()

    def write_json(self, name: str, obj: Any) -> Path:
        path = self.tmp / name
        try:
            text = json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True, default=_json_default, allow_nan=False)      # NaN/inf trong dau ra = loi ky thuat
        except ValueError as exc:
            raise WLFailed(f"{name}: gia tri khong huu han (NaN/inf) trong dau ra: {exc}") from exc
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def write_text(self, name: str, text: str) -> Path:
        path = self.tmp / name
        with open(path, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return path

    def write_parquet(self, name: str, frame: pd.DataFrame) -> Path:
        path = self.tmp / name
        frame.to_parquet(path, index=False)
        return path

    def commit(self) -> Path:
        os.replace(self.tmp, self.final)
        return self.final

    def fail(self, klass: str, reason: str, ledger: FitLedger | None) -> Path:
        failed = self.root / f"{self.run_id}.failed-{time.strftime('%Y%m%dT%H%M%S')}"
        payload = {"class": klass, "reason": reason, "ledger": ledger.summary() if ledger else None, "fit_records": ledger.records if ledger else []}
        try:
            self.write_json("FAILED.json", payload)
        except Exception:  # noqa: BLE001
            pass
        os.replace(self.tmp, failed)
        return failed


def _json_default(o: Any) -> Any:
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"khong serialize duoc {type(o)}")


def summary_markdown(results: Mapping[str, Any]) -> str:
    lines = ["# weighted_v1 - tom tat (dev_exploratory; tran C2; test khong duoc cham)", "",
             f"- run_id: `{results['run_id']}`; moi truong: `{results['environment_label']['status']}`; protocol `{results['protocol']}`", ""]
    for key, r in sorted(results["horizons"].items()):
        v = r["verdict"]
        lines += [f"## h{key}  ({r['model']}, matrix {r['matrix']})", f"- lop: **{v['class']}** ({v.get('reason')}); winner alpha = {r['winner_alpha']}; fit da dung: {r['fits_used']}",
                  f"- OOF eligible: {r['oof_eligible']}; probe tat dinh: {r['reproducibility_probe']}", ""]
        lines += ["| alpha | eligible | D_all | D_stable | D_changed | delta_flag_count | delta_fcr_pp | reasons |", "|---|---|---:|---:|---:|---:|---:|---|"]
        def f(x: Any, nd: int) -> str:
            return "n/a" if x is None else f"{x:.{nd}f}"

        for a, d in r["stage1"]["per_alpha"].items():
            lines.append(f"| {a} | {d['eligible']} | {f(d['D_all'], 3)} | {f(d['D_stable'], 3)} | {f(d['D_changed'], 3)} | {d['delta_flag_count']} | {f(d['delta_fcr_pp'], 5)} | {', '.join(d['reasons'])} |")
        rep = r["validation"].get("replay")
        if rep:
            lines += ["", f"- replay (chan doan): legacy_prediction_parity = {rep['legacy_prediction_parity']}; pure max abs diff = {rep['pure']['max_abs_diff']:.6g}"]
        lines.append("")
    return "\n".join(lines) + "\n"


LOADER_METADATA_KEYS = ("config_sha256", "config_path")          # chi nhung khoa do `load_config` them vao; khong thuoc noi dung khoa hoc


def effective_config_content(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Noi dung HIEU LUC cua config (bo dung metadata do loader them). Day la thu thuc su duoc dung de chay (guard, seed, bootstrap, CV, budget, horizons, oracle...)."""
    return {k: v for k, v in dict(cfg).items() if k not in LOADER_METADATA_KEYS}


def effective_config_fingerprint(cfg: Mapping[str, Any]) -> str:
    return json_sha256(effective_config_content(cfg))


def verify_config_binding(cfg: Mapping[str, Any], code_manifest_path: Path | str, code_root: Path | str) -> dict[str, Any]:
    """Noi dung config HIEU LUC (Mapping thuc su dung de chay) phai BANG noi dung YAML da duoc ghim: doc `code_root/configs/weighted_v1.yaml` (bytes/SHA phai khop CODE_MANIFEST),
    parse, roi so sanh SAU rong voi `cfg` (bo metadata loader). KHONG tin `config_sha256` do Mapping tu khai. Ban sao YAML giong byte hoac Mapping nap tu no (khong doi) duoc chap nhan;
    doi bat ky scalar/nested/seed/runtime/bootstrap nao => WLFailed truoc moi lan doc du lieu/fit."""
    cm = json.loads(Path(code_manifest_path).read_text(encoding="utf-8"))
    entry = cm.get("files", {}).get("configs/weighted_v1.yaml")
    if entry is None:
        raise WLFailed("CODE_MANIFEST khong liet ke configs/weighted_v1.yaml")
    locked_path = Path(code_root) / "configs" / "weighted_v1.yaml"
    if not locked_path.is_file() or file_sha256(locked_path) != entry["sha256"]:
        raise WLFailed("configs/weighted_v1.yaml trong code_root khac SHA ghim trong CODE_MANIFEST")
    locked = yaml.safe_load(locked_path.read_text(encoding="utf-8"))
    effective = effective_config_content(cfg)
    if effective != locked:
        diff = sorted(k for k in set(effective) | set(locked) if effective.get(k) != locked.get(k))
        raise WLFailed(f"config hieu luc khac ban da duoc duyet o cac khoa: {diff} (khong tin config_sha256 tu khai)")
    return {"config_sha256": entry["sha256"], "effective_config_sha256": json_sha256(locked), "bound_to_code_manifest": True}


def expected_fit_total(winners: Mapping[str, float]) -> int:
    """Cong thuc ngan sach khoa: 31 + I(winner_h1>1) + I(winner_h3>1). Chi xac dinh khi chay du hai horizon 1 va 3."""
    if sorted(winners) != ["1", "3"]:
        raise WLInvalidInput(f"cong thuc ngan sach can dung hai horizon 1 va 3, nhan {sorted(winners)}")
    return 31 + sum(1 for w in winners.values() if float(w) != 1.0)


def _collect_pins(cfg: Mapping[str, Any], ws: Path, *, code_manifest: Path | str | None, code_root: Path | str | None, verify_inputs: bool, check_runtime: bool) -> dict[str, Any]:
    """Tat ca ghim can bat bien trong ca run: protocol, input manifest (+ tung tep/runtime), report dong bang, CODE_MANIFEST/ma thuc te, config thuc thi. Sai bat ky cai nao => raise."""
    pins: dict[str, Any] = {}
    if verify_inputs:
        pins["protocol_sha256"] = file_sha256(ws / cfg["protocol_path"])
        if pins["protocol_sha256"] != cfg["protocol_sha256"]:
            raise WLFailed("protocol sha khac ghim trong config")
        pins["input_manifest"] = prov.verify_input_manifest(ws / cfg["input_manifest_path"], cfg["input_manifest_sha256"], ws, check_runtime=check_runtime)
        pins["frozen_inputs"] = verify_frozen_inputs(cfg, ws)
    if code_manifest is not None:
        if code_root is None:
            raise WLInvalidInput("code_manifest can code_root (de doc config da duoc ghim)")
        pins["code"] = prov.verify_code_manifest(code_manifest, code_root)
        pins["config_binding"] = verify_config_binding(cfg, code_manifest, code_root)
    pins["config_effective_sha256"] = effective_config_fingerprint(cfg)                      # noi dung hieu luc cua ban sao bat bien dang chay
    cfg_path = cfg.get("config_path")
    if cfg_path and Path(cfg_path).is_file():
        pins["config_file_sha256"] = file_sha256(cfg_path)                                   # tep config dang thuc thi (khong phai ban sao trong bo nho)
        if pins["config_file_sha256"] != cfg.get("config_sha256"):
            raise WLFailed("tep config da doi so voi luc nap")
    return pins


def run_experiment(config: Mapping[str, Any] | Path | str, *, run_id: str, output_root: Path | str, workspace: Path | str | None = None, code_manifest: Path | str | None = None,
                   code_root: Path | str | None = None, horizons: list[str] | None = None, enforce_expected: bool = True, check_runtime: bool = True,
                   estimator_factory_override: Any = None, verify_inputs: bool = True, run_role: str | None = None, prior_exposure: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Chay mot lan. Tra {'status','class_by_horizon','out_dir',...}. FAILED => ghi thu muc `.failed-*` roi nang loi.
    Lan chay THAT = verify_inputs + code_manifest + enforce_expected + check_runtime + khong override estimator; moi cach khac mang nhan `test_harness_not_results` (khong phai ket qua)."""
    cfg = copy.deepcopy(load_config(config) if isinstance(config, (str, Path)) else config)       # BAN SAO SAU: caller sua dict long nhau sau do khong anh huong lan chay
    cfg = dict(cfg)
    ws = Path(workspace) if workspace is not None else common.WORKSPACE_ROOT
    keys = validate_horizon_keys(horizons if horizons is not None else sorted(cfg["horizons"].keys()), sorted(cfg["horizons"].keys()))
    real_run = bool(verify_inputs and code_manifest is not None and enforce_expected and check_runtime and estimator_factory_override is None)
    if run_role is None:
        if real_run:
            raise WLInvalidInput("lan chay that can khai bao run_role (primary_dev | independent_replication)")
        run_role = "synthetic_fixture"
    if run_role not in ("primary_dev", "independent_replication", "synthetic_fixture"):
        raise WLInvalidInput(f"run_role {run_role!r} khong hop le cho lan chay")
    tx = RunTransaction(output_root, run_id)
    ledger = FitLedger({int(k): int(v) for k, v in cfg["budget"]["max_fits"].items()})
    try:
        rd.AUDIT.clear()
        started = time.time()
        pins0 = _collect_pins(cfg, ws, code_manifest=code_manifest, code_root=code_root, verify_inputs=verify_inputs, check_runtime=check_runtime)
        man = pins0.get("input_manifest", {"skipped": True})
        frozen_meta = pins0.get("frozen_inputs", {})
        code_info = pins0.get("code")
        env = prov.environment_fingerprint()
        env_label = environment_label(cfg, env["libraries"])
        prio = prov.set_low_priority() if cfg["runtime"].get("low_priority") else {"priority": "unchanged", "ok": True}
        # ---- doc TOAN BO du lieu truoc (chi train/validation), roi snapshot tiep xuc, roi moi fit ----
        inputs: dict[str, HorizonInputs] = {}
        frozens: dict[str, Any] = {}
        for key in keys:
            inp, sha = load_horizon_inputs(cfg, key, ws)
            inputs[key] = inp
            frozens[key] = load_frozen(cfg, key, ws, sha)
        scope = "real_run" if real_run else "test_harness_not_results"
        snap = prov.exposure_snapshot(config_sha256=cfg["config_sha256"], protocol_sha256=cfg["protocol_sha256"], input_manifest=man, reader_audit=list(rd.AUDIT), code=code_info, run_role=run_role, prior_exposure=prior_exposure,
                                      extra={"environment_label": env_label, "horizons": keys, "scope": scope, "pins": pins0, "horizon_inputs": {k: dict(inputs[k].sample_info) for k in keys}})
        if snap["test_label_rows_materialized"] != 0:
            raise WLFailed("nhat ky doc cho thay hang test da duoc materialize")
        tx.write_json("exposure_snapshot.json", snap)
        tx.write_json("environment.json", {**env, "label": env_label, "priority": prio, "frozen_inputs_verified": frozen_meta})
        results: dict[str, Any] = {"run_id": run_id, "protocol": cfg["protocol"], "code_version": common.CODE_VERSION, "claim_level": CLAIM_LEVEL if real_run else "test_harness_not_results",
                                   "scope": scope, "run_role": run_role, "effective_config_sha256": effective_config_fingerprint(cfg), "prior_exposure_declared": bool(prior_exposure), "code_manifest_verified": code_info is not None, "config_sha256": cfg["config_sha256"], "environment_label": env_label,
                                   "exposure_snapshot_sha256": snap["snapshot_sha256"], "horizons": {}}
        with prov.runtime_limits(int(cfg["runtime"]["threads"])):
            for key in keys:
                hcfg = cfg["horizons"][key]
                override = estimator_factory_override.get(key) if isinstance(estimator_factory_override, dict) else estimator_factory_override
                factory = override or make_estimator_factory(hcfg["params"], cfg["hgb_fixed"], int(cfg["seed"]))
                res = run_horizon(inputs[key], hcfg, cfg, ledger, factory, enforce_expected=enforce_expected, frozen=frozens[key])
                tables = res.pop("_tables")
                tx.write_parquet(f"h{key}_oof_predictions.parquet", tables["oof"])
                tx.write_parquet(f"h{key}_validation_predictions.parquet", tables["validation"])
                results["horizons"][key] = res
        if sorted(keys) == ["1", "3"]:
            expected_total = expected_fit_total({k: results["horizons"][k]["winner_alpha"] for k in keys})
            if len(ledger.records) != expected_total:
                raise WLFailed(f"tong fit {len(ledger.records)} != cong thuc khoa {expected_total}")
            results["fit_total_expected"] = expected_total
        results["fit_ledger_summary"] = ledger.summary()
        results["elapsed_seconds"] = round(time.time() - started, 1)
        tx.write_json("results.json", results)
        tx.write_json("fit_ledger.json", {"summary": ledger.summary(), "records": ledger.records})
        tx.write_text("SUMMARY.md", summary_markdown(results))
        tx.write_json("run_manifest.json", {"run_id": run_id, "files": {p.name: file_sha256(p) for p in sorted(tx.tmp.iterdir()) if p.is_file()}})
        # ---- kiem lai MOI ghim ngay truoc khi cong bo: bat ky thay doi nao trong luc chay => FAILED, khong thu muc thanh cong ----
        try:
            pins1 = _collect_pins(cfg, ws, code_manifest=code_manifest, code_root=code_root, verify_inputs=verify_inputs, check_runtime=check_runtime)
        except WLFailed as exc:
            raise WLFailed(f"ghim doi giua chung truoc khi cong bo: {exc}") from exc
        if pins1 != pins0:
            changed = sorted(k for k in set(pins0) | set(pins1) if pins0.get(k) != pins1.get(k))
            raise WLFailed(f"ghim doi giua chung truoc khi cong bo: {changed}")
        out = tx.commit()
        return {"status": "ok", "out_dir": str(out), "class_by_horizon": {k: v["verdict"]["class"] for k, v in results["horizons"].items()}, "results": results}
    except WLReproducibilityFailed as exc:
        failed = tx.fail("FAILED_REPRODUCIBILITY", str(exc), ledger)
        raise WLReproducibilityFailed(f"{exc} (thu muc: {failed})") from exc
    except Exception as exc:  # noqa: BLE001
        failed = tx.fail("FAILED", f"{type(exc).__name__}: {exc}", ledger)
        raise WLFailed(f"run FAILED: {type(exc).__name__}: {exc} (thu muc: {failed})") from exc
