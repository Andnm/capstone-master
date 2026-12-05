"""Dựng snapshot XEM THỬ mô hình (offline; chỉ suy luận, KHÔNG `.fit`). Tách khỏi đường phục vụ mặc định; API chỉ đọc JSON đầu ra.

Chỉ đọc các tệp liệt kê đúng đường dẫn + sha256 trong `preview_registry.json`, cộng snapshot nền đang phục vụ. Mỗi bước fail ⇒ dừng, không xuất gì:
  1. registry đúng dạng; mọi tệp ghim: đường dẫn tương đối đúng chỗ (không `..`, không đi qua liên kết) và sha256 khớp;
  2. thư viện xgboost đóng gói (RECORD) rồi runtime hiện tại == `validatedRuntime`; khác `trainedEnvironment` chỉ được khi `compatibility` khai báo;
  3. mã phụ thuộc đúng sha rồi mới thêm vào sys.path;
  4. manifest hai lượt Colab: state pass, lineage, dataset, quyền bundle, sha đầu ra; spec: role/model/kind/feature theo thứ tự/encoder/phiên bản;
  5. nạp mô hình (joblib chỉ ở đây, sau mọi kiểm) và kiểm hình dạng tham số;
  6. replay TOÀN BỘ khóa validation niêm phong của đúng horizon: số hàng, row-key hash, giá hữu hạn dương, max |lệch| <= 0,01 VND;
  7. lát as-of của dataset trùng snapshot nền (tập recordId, khóa cặp, giá, lead, mode) rồi mới dự báo và phát tín hiệu theo đúng luật D0;
     đếm tín hiệu tại as-of và trên dự đoán validation niêm phong (mẫu số: dòng đủ dự báo cần);
  8. publish nguyên tử vào thư mục riêng, không ghi đè.

Không đọc cột `y_*`/`label_*`/`has_label_*`. Số đánh giá chỉ SAO CHÉP từ report/biên bản đã ghim (đối chéo mẫu số), không chấm lại.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from app.dashboard import preview_rules, rules

from .errors import IdentityError, IntegrityError, RegistryError, ReplayError, RuntimeMismatchError, SnapshotError
from .inference import validate_frame
from .registry import HEX64, WORKSPACE_ROOT, check_runtime, default_loader, sha256_file, trained_vs_validated_drift
from .snapshot import KEY_META_COLUMNS, canonical_json, sha256_bytes
from .xgb_compat import activate_vendored_lib

BUILDER_VERSION = "preview-builder-1.1.0"
REGISTRY_SCHEMA = "ml-preview-registry-1"
REGISTRY_PATH = Path(__file__).with_name("preview_registry.json")
COMPAT_STATUS = "preview_replay_checked"
TOLERANCE_VND = 0.01
BACKEND_DIR = Path(__file__).resolve().parents[2]
CODE_ROOTS = ("hotel-price-intelligence/ml/regression", "hotel-price-intelligence/ml/shared", "hotel-price-intelligence/ml/regression/v4", "hotel-price-intelligence/ml/evaluation")
CODE_INVENTORY_FILES = ("app/ml_serving/__init__.py", "app/ml_serving/errors.py", "app/ml_serving/registry.py", "app/ml_serving/inference.py", "app/ml_serving/snapshot.py",
                        "app/ml_serving/classify.py", "app/ml_serving/xgb_compat.py", "app/ml_serving/preview.py", "app/dashboard/rules.py", "app/dashboard/preview_rules.py",
                        "app/dashboard/store.py", "scripts/build_preview_snapshot.py")
KEY_COLUMNS = ["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "warehouse_record_id"]
OUTCOME_PREFIXES = ("y_", "label_", "has_label_")
INFERENCE_MODES = ("cold_start", "history_enriched")
KINDS = ("hgb", "xgb")
MODEL_KEYS = ("horizon", "run", "role", "modelName", "family", "kind", "spec", "model", "features", "encoderCategories", "params", "sealed", "report", "validationKey", "testKey")


# --------------------------------------------------------------------------- registry & tệp ghim
def _need(mapping: Mapping[str, Any], keys: Sequence[str], where: str) -> None:
    missing = [k for k in keys if k not in mapping]
    if missing:
        raise RegistryError(f"{where}: thiếu khóa {missing}")


def _pin(node: Any, where: str) -> None:
    if not isinstance(node, Mapping) or not isinstance(node.get("path"), str) or not HEX64.match(str(node.get("sha256", ""))):
        raise RegistryError(f"{where}: cần {{path, sha256 hex 64}}")


def load_preview_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryError(f"không đọc được registry xem thử: {exc}") from exc
    if raw.get("schema") != REGISTRY_SCHEMA:
        raise RegistryError(f"schema registry xem thử lạ: {raw.get('schema')!r}")
    _need(raw, ("dataset", "coverage", "decision", "trainedEnvironment", "validatedRuntime", "compatibility", "nullableFeatures", "extraLibs", "codeDependencies", "runs", "models"), "preview registry")
    _need(raw["dataset"], ("id", "contract", "samples", "rows"), "dataset")
    for node, where in ((raw["dataset"]["contract"], "dataset.contract"), (raw["dataset"]["samples"], "dataset.samples"), (raw["coverage"], "coverage"), (raw["decision"], "decision")):
        _pin(node, where)
    for dep in raw["codeDependencies"]:
        _pin(dep, "codeDependencies[]")
    for name, run in raw["runs"].items():
        _need(run, ("root", "manifest", "schema", "lineage"), f"runs.{name}")
        _pin(run["manifest"], f"runs.{name}.manifest")
    horizons = []
    for model in raw["models"]:
        _need(model, MODEL_KEYS, "models[]")
        where = f"models[h{model['horizon']}]"
        for node, label in ((model["spec"], "spec"), (model["model"], "model"), (model["report"], "report")):
            _pin(node, f"{where}.{label}")
        _need(model["sealed"], ("receipt", "predictions", "receiptRole", "rows", "rowKeysSha256"), f"{where}.sealed")
        _pin(model["sealed"]["receipt"], f"{where}.sealed.receipt")
        _pin(model["sealed"]["predictions"], f"{where}.sealed.predictions")
        if model["kind"] not in KINDS or model["run"] not in raw["runs"]:
            raise RegistryError(f"{where}: kind/run lạ")
        horizons.append(model["horizon"])
    if sorted(horizons) != list(preview_rules.HORIZONS):
        raise RegistryError(f"registry xem thử phải có đúng một mô hình cho mỗi mốc {list(preview_rules.HORIZONS)}; có {sorted(horizons)}")
    return raw


def pinned_path(workspace_root: Path, node: Mapping[str, str]) -> Path:
    """Đúng tệp ở đúng đường dẫn tương đối workspace (không tuyệt đối/`..`/liên kết) và đúng sha256; nếu không ⇒ IntegrityError."""
    relative = Path(node["path"])
    if relative.is_absolute() or relative.drive or ".." in relative.parts or not relative.parts:
        raise IntegrityError(f"đường dẫn ghim phải tương đối, không '..': {node['path']!r}")
    root = Path(workspace_root).resolve()
    expected = os.path.normcase(os.path.normpath(str(root / relative)))
    resolved = (root / relative).resolve()
    if os.path.normcase(str(resolved)) != expected:
        raise IntegrityError(f"đường dẫn ghim đi qua liên kết: {node['path']!r}")
    if not resolved.is_file():
        raise IntegrityError(f"thiếu tệp ghim: {node['path']}")
    if sha256_file(resolved) != node["sha256"]:
        raise IntegrityError(f"sha256 không khớp registry xem thử: {node['path']}")
    return resolved


def _pinned_files(registry: Mapping[str, Any]) -> list[Mapping[str, str]]:
    files = [registry["dataset"]["contract"], registry["dataset"]["samples"], registry["coverage"], registry["decision"]]
    files += [run["manifest"] for run in registry["runs"].values()]
    for model in registry["models"]:
        files += [model["spec"], model["model"], model["report"], model["sealed"]["receipt"], model["sealed"]["predictions"]]
    return files


def verify_pinned(registry: Mapping[str, Any], workspace_root: Path) -> None:
    for node in (*_pinned_files(registry), *registry["codeDependencies"]):
        pinned_path(workspace_root, node)


def check_environment(registry: Mapping[str, Any], workspace_root: Path, *, runtime: Mapping[str, str | None] | None = None, activate_libs: bool = True) -> dict[str, Any]:
    """xgboost đóng gói (RECORD) → runtime == validatedRuntime → trained != validated chỉ khi compatibility khai báo."""
    libs = []
    if activate_libs:
        for lib in registry["extraLibs"]:
            libs.append(activate_vendored_lib(Path(workspace_root) / lib["path"], lib["distribution"], lib["version"], expected_record_sha256=lib["recordSha256"], expected_wheel_tag=lib["wheelTag"]))
    actual = check_runtime(registry["validatedRuntime"], runtime)
    drift = trained_vs_validated_drift(registry["trainedEnvironment"], registry["validatedRuntime"])
    compat = registry["compatibility"]
    if drift and (compat.get("status") != COMPAT_STATUS or not compat.get("evidence")):
        raise RuntimeMismatchError(f"trainedEnvironment khác validatedRuntime ({'; '.join(drift)}) nhưng thiếu compatibility '{COMPAT_STATUS}' có evidence")
    return {"runtime": actual, "declaredDrift": drift, "vendoredLibs": libs}


def activate_code(workspace_root: Path) -> None:
    """Chỉ gọi SAU `verify_pinned` (đã đối sha mã phụ thuộc)."""
    for rel in CODE_ROOTS:
        path = str(Path(workspace_root).resolve() / rel)
        if path not in sys.path:
            sys.path.insert(0, path)


# --------------------------------------------------------------------------- lượt Colab, spec, mô hình
def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def verify_run(registry: Mapping[str, Any], workspace_root: Path, model: Mapping[str, Any]) -> None:
    run = registry["runs"][model["run"]]
    manifest = _load_json(pinned_path(workspace_root, run["manifest"]))
    h, role = model["horizon"], model["role"]
    problems = []
    if manifest.get("schema") != run["schema"] or manifest.get("state") != "pass":
        problems.append("manifest không phải lượt đã pass")
    if (manifest.get("delivery") or {}).get("lineage_aggregate_sha256") != run["lineage"]:
        problems.append("lineage khác gói đã ký")
    if (manifest.get("dataset") or {}).get("samples_file_sha256") != registry["dataset"]["samples"]["sha256"]:
        problems.append("lượt dùng dataset khác")
    if "horizons" in manifest:
        entry = manifest["horizons"].get(str(h)) or {}
        if not entry:
            research = (manifest.get("research") or {}).get(str(h)) or {}
            entry = research if research.get("status") == "completed" else {}
        granted = bool(((entry.get("grants") or {}).get(role) or {}).get("bundle"))
    else:
        granted = manifest.get("horizon") == h and bool(((manifest.get("grants") or {}).get(role) or {}).get("bundle"))
    if not granted:
        problems.append(f"bundle {role} h{h} không được cấp")
    root = run["root"].rstrip("/") + "/"
    outputs = manifest.get("outputs") or {}
    for node in (model["spec"], model["model"]):
        if not node["path"].startswith(root) or outputs.get(node["path"][len(root):]) != node["sha256"]:
            problems.append(f"{node['path']}: không khớp danh sách đầu ra của lượt")
    if problems:
        raise IdentityError(f"h{h}: " + "; ".join(problems))


def verify_spec(registry: Mapping[str, Any], workspace_root: Path, model: Mapping[str, Any]) -> dict[str, Any]:
    spec = _load_json(pinned_path(workspace_root, model["spec"]))
    checks = {"role": model["role"], "model": model["modelName"], "family": model["family"], "kind": model["kind"], "features": model["features"], "params": model["params"],
              "target": "log_ratio", "model_sha256": model["model"]["sha256"]}
    for key, want in checks.items():
        if spec.get(key) != want:
            raise IdentityError(f"h{model['horizon']}: spec.{key} khác registry")
    if spec.get("model_file") != Path(model["model"]["path"]).name:
        raise IdentityError(f"h{model['horizon']}: spec.model_file khác tên tệp mô hình đã ghim")
    if (spec.get("encoder") or {}).get("categories") != model["encoderCategories"]:
        raise IdentityError(f"h{model['horizon']}: miền encoder của spec khác registry")
    trained = registry["trainedEnvironment"]
    for package, version in (spec.get("versions") or {}).items():
        if trained.get(package) != version:
            raise IdentityError(f"h{model['horizon']}: spec.versions[{package}]={version} khác trainedEnvironment")
    return spec


def check_encoder(model: Mapping[str, Any]) -> None:
    """Mapping cố định của `TreeEncoder` (mã đã ghim) phải đúng miền khai báo trong registry."""
    from training.encoder import TreeEncoder                                   # noqa: PLC0415 - sau activate_code

    if TreeEncoder(list(model["features"])).categories != model["encoderCategories"]:
        raise IdentityError(f"h{model['horizon']}: TreeEncoder hiện hành khác miền encoder đã ghim")


def load_model(model: Mapping[str, Any], path: Path, spec: Mapping[str, Any]) -> tuple[Callable[[np.ndarray], np.ndarray], list[str]]:
    """Nạp mô hình đã qua mọi kiểm sha/quyền/spec. Trả (hàm X -> z, tên cảnh báo khi nạp)."""
    n_features = len(model["features"])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if model["kind"] == "hgb":
            estimator = default_loader()(path)                                 # pickle: chỉ gọi sau khi hash + runtime đã qua
            if type(estimator).__name__ != "HistGradientBoostingRegressor" or int(estimator.n_features_in_) != n_features:
                raise IdentityError(f"h{model['horizon']}: không phải HistGradientBoostingRegressor {n_features} feature")
            params = estimator.get_params()
            wrong = {k: params.get(k) for k, v in model["params"].items() if params.get(k) != v}
            if wrong or params.get("loss") != "absolute_error":
                raise IdentityError(f"h{model['horizon']}: tham số mô hình khác spec: {wrong or params.get('loss')}")

            def predict(X: np.ndarray) -> np.ndarray:
                return np.asarray(estimator.predict(X), float)
        else:
            import xgboost                                                     # noqa: PLC0415 - thư viện đóng gói đã xác minh RECORD

            booster = xgboost.Booster()
            booster.load_model(str(path))
            objective = json.loads(booster.save_config())["learner"]["objective"]["name"]
            if booster.num_features() != n_features or booster.num_boosted_rounds() != model["params"]["n_estimators"] or objective != spec["spec"]["objective"]:
                raise IdentityError(f"h{model['horizon']}: booster khác spec (features/rounds/objective)")

            def predict(X: np.ndarray) -> np.ndarray:
                return np.asarray(booster.predict(xgboost.DMatrix(X)), float)
    return predict, sorted({w.category.__name__ for w in caught})


def predict_prices(model: Mapping[str, Any], predict: Callable[[np.ndarray], np.ndarray], frame: pd.DataFrame, nullable: frozenset[str]) -> np.ndarray:
    """Kiểm hợp đồng đầu vào (không impute, không category lạ) → TreeEncoder → z → giá VND (hữu hạn, dương)."""
    from training.encoder import TreeEncoder                                   # noqa: PLC0415
    from training.v3_contract import price_from_z                              # noqa: PLC0415

    contract = {"matrix": "tree", "features": list(model["features"]), "encoder_categories": model["encoderCategories"], "routing_policy": {mode: {} for mode in INFERENCE_MODES}}
    validate_frame(frame, contract, nullable)
    X = np.asarray(TreeEncoder(list(model["features"])).transform(frame), float)
    current = pd.to_numeric(frame["current_price"], errors="coerce").to_numpy(float)
    return price_from_z(current, predict(X), label=f"preview h{model['horizon']}")


# --------------------------------------------------------------------------- dữ liệu & replay
def _iso(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.strftime("%Y-%m-%d")


def normalise_keys(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    for column in ("checkin_date", "vn_observation_date"):
        out[column] = _iso(out[column])
    return out


def needed_columns(registry: Mapping[str, Any]) -> list[str]:
    columns = list(dict.fromkeys([*KEY_META_COLUMNS, *KEY_COLUMNS, "split", *(f"hotel_seen_in_train_h{h}" for h in preview_rules.HORIZONS),
                                  *(f for m in registry["models"] for f in m["features"])]))
    leaked = [c for c in columns if c.startswith(OUTCOME_PREFIXES)]
    if leaked:
        raise IntegrityError(f"danh sách cột đọc chứa cột kết cục: {leaked}")
    return columns


def read_dataset(registry: Mapping[str, Any], workspace_root: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    contract = _load_json(pinned_path(workspace_root, registry["dataset"]["contract"]))
    if contract.get("dataset_version") != registry["dataset"]["id"]:
        raise IdentityError(f"dataset_contract là {contract.get('dataset_version')!r}, registry ghim {registry['dataset']['id']!r}")
    columns = needed_columns(registry)
    frame = pd.read_parquet(pinned_path(workspace_root, registry["dataset"]["samples"]), columns=columns)
    if len(frame) != registry["dataset"]["rows"]:
        raise IntegrityError(f"samples.parquet có {len(frame)} hàng, registry ghim {registry['dataset']['rows']}")
    return normalise_keys(frame), contract


def sealed_keys(registry: Mapping[str, Any], workspace_root: Path, model: Mapping[str, Any]) -> pd.DataFrame:
    """Dự đoán validation niêm phong của lượt official + receipt: đúng vai trò, số hàng, sha, row-key hash."""
    from reg_v4.locks import row_key_hash                                      # noqa: PLC0415

    sealed = model["sealed"]
    h = model["horizon"]
    receipt = _load_json(pinned_path(workspace_root, sealed["receipt"]))
    path = pinned_path(workspace_root, sealed["predictions"])
    roles = [r for r in receipt.get("roles", []) if r.get("role") == sealed["receiptRole"]]
    if receipt.get("horizon") != h or receipt.get("n_rows") != sealed["rows"] or receipt.get("row_keys_sha256") != sealed["rowKeysSha256"]:
        raise ReplayError(f"h{h}: receipt khác registry (horizon/số hàng/row-key hash)")
    if len(roles) != 1 or roles[0].get("file") != path.name or roles[0].get("sha256") != sealed["predictions"]["sha256"] or roles[0].get("n") != sealed["rows"]:
        raise ReplayError(f"h{h}: receipt không bảo chứng tệp dự đoán của vai trò {sealed['receiptRole']!r}")
    frame = pd.read_parquet(path)
    if len(frame) != sealed["rows"] or frame.duplicated(KEY_COLUMNS).any() or row_key_hash(frame) != sealed["rowKeysSha256"]:
        raise ReplayError(f"h{h}: tập khóa của dự đoán niêm phong không khớp receipt")
    return frame


def replay(model: Mapping[str, Any], predict: Callable[[np.ndarray], np.ndarray], samples: pd.DataFrame, sealed: pd.DataFrame, nullable: frozenset[str],
           *, tolerance: float = TOLERANCE_VND) -> dict[str, Any]:
    """Dự đoán lại đúng các khóa validation niêm phong; mọi hàng phải ghép được 1–1, thuộc split validation và lệch <= tolerance."""
    h = model["horizon"]
    left = normalise_keys(sealed[[*KEY_COLUMNS, "pred_price"]])
    wanted = samples[samples["warehouse_record_id"].isin(set(left["warehouse_record_id"]))]
    merged = left.merge(wanted, on=KEY_COLUMNS, how="left", validate="one_to_one", indicator=True)
    missing = int((merged["_merge"] != "both").sum())
    if missing or len(merged) != len(sealed):
        raise ReplayError(f"h{h}: {missing} khóa niêm phong không có trong dataset (ghép {len(merged) - missing}/{len(sealed)})")
    if set(merged["split"].astype(str)) != {"validation"}:
        raise ReplayError(f"h{h}: khóa niêm phong nằm ngoài split validation")
    merged = merged.drop(columns="_merge").reset_index(drop=True)
    mine = predict_prices(model, predict, merged, nullable)
    reference = merged["pred_price"].to_numpy(float)
    if not (np.isfinite(reference).all() and (reference > 0).all() and np.isfinite(mine).all() and (mine > 0).all()):
        raise ReplayError(f"h{h}: có giá không hữu hạn/không dương khi replay")
    diff = np.abs(mine - reference)
    report = {"rows": int(len(diff)), "toleranceVnd": tolerance, "maxAbsDiffVnd": float(diff.max()), "rowsNotBitEqual": int((diff > 0).sum()), "rowsOverTolerance": int((diff > tolerance).sum()),
              "rowKeysSha256": model["sealed"]["rowKeysSha256"], "validationDays": int(merged["vn_observation_date"].nunique()), "validationHotels": int(merged["hotel_id"].nunique())}
    if report["rowsOverTolerance"]:
        raise ReplayError(f"h{h}: {report['rowsOverTolerance']} hàng vượt {tolerance} VND (max {report['maxAbsDiffVnd']:.6g})")
    return report


# --------------------------------------------------------------------------- as-of, dự báo, tín hiệu
def asof_rows(samples: pd.DataFrame, base_pairs: Sequence[Mapping[str, Any]], data_as_of: str) -> pd.DataFrame:
    """Hàng quan sát tại as-of của snapshot nền (lead >= 1) — phải trùng đúng tập cặp nền: recordId, khóa, series, giá, lead, mode."""
    rows = samples[(samples["vn_observation_date"] == data_as_of) & (samples["lead_time"] >= 1)]
    rows = rows.sort_values(["hotel_id", "checkin_date"]).reset_index(drop=True)
    if rows["warehouse_record_id"].duplicated().any() or rows.duplicated(["hotel_id", "checkin_date"]).any():
        raise SnapshotError("lát as-of có cặp hoặc record trùng")
    base = {int(p["recordId"]): p for p in base_pairs}
    ids = [int(i) for i in rows["warehouse_record_id"]]
    if len(base) != len(base_pairs) or set(ids) != set(base):
        raise SnapshotError(f"lát as-of khác snapshot nền: dataset {len(ids)} cặp, nền {len(base_pairs)}")
    for row in rows.itertuples(index=False):
        p = base[int(row.warehouse_record_id)]
        same = (row.hotel_id == p["hotelId"] and row.checkin_date == p["checkIn"] and row.canonical_series_id == p["canonicalSeriesId"]
                and float(row.current_price) == float(p["currentPrice"]) and int(row.lead_time) == int(p["leadDays"]) and row.inference_mode == p["inferenceMode"])
        if not same:
            raise SnapshotError(f"cặp recordId={row.warehouse_record_id} khác snapshot nền")
    return rows


def d0_signal_rule() -> tuple[Callable[[Mapping[str, Any]], bool], type[Exception], Callable[[int, Sequence[int]], list[int]]]:
    import decision_d0                                                         # noqa: PLC0415 - mã đã ghim

    return decision_d0.model_rule(preview_rules.SIGNAL_HORIZONS, preview_rules.SIGNAL_THRESHOLD_PCT), decision_d0.D0Error, decision_d0.needed_horizons


def signal_for(lead: int, current: float, prices: Mapping[int, float]) -> dict[str, Any]:
    """Tín hiệu đặt/chờ theo đúng `decision_d0.model_rule((1, 3), 2.0)`; thiếu dự báo cần thiết ⇒ `insufficient`. H7/H14 không tham gia."""
    rule, error, needed = d0_signal_rule()
    row = {"lead_time": int(lead), "current_price": float(current), **{f"pred_h{h}": float(prices[h]) for h in preview_rules.SIGNAL_HORIZONS if h in prices}}
    used = needed(int(lead), preview_rules.SIGNAL_HORIZONS)
    try:
        wait = bool(rule(row))
    except error:
        return {"code": "insufficient", "horizons": used}
    return {"code": "wait" if wait else "book", "horizons": used}


def predict_asof(rows: pd.DataFrame, models: Sequence[Mapping[str, Any]], predictors: Mapping[int, Callable], nullable: frozenset[str], data_as_of: str) -> list[dict[str, Any]]:
    prices: dict[int, dict[int, float]] = {}
    unseen: dict[int, set[int]] = {}
    for model in models:
        h = model["horizon"]
        eligible = rows[rows["lead_time"] >= h].reset_index(drop=True)
        if len(eligible):
            values = predict_prices(model, predictors[h], eligible, nullable)
            seen = eligible[f"hotel_seen_in_train_h{h}"]
            if seen.isna().any():
                raise SnapshotError(f"h{h}: cờ hotel_seen_in_train thiếu ở lát as-of")
            for record, value, flag in zip(eligible["warehouse_record_id"], values, seen.astype(bool)):
                prices.setdefault(int(record), {})[h] = float(value)
                if not flag:
                    unseen.setdefault(int(record), set()).add(h)
    day = datetime.strptime(data_as_of, "%Y-%m-%d")
    out = []
    for row in rows.itertuples(index=False):
        record, current, lead = int(row.warehouse_record_id), float(row.current_price), int(row.lead_time)
        mine = prices.get(record, {})
        horizons = {}
        for h in sorted(mine):
            pct = rules.pct_change(current, mine[h])
            horizons[str(h)] = {"predictedPrice": mine[h], "expectedDelta": mine[h] - current, "expectedPctChange": pct, "direction": rules.direction_from_pct(pct),
                                "hotelSeenInTrain": h not in unseen.get(record, set()), "targetObservationDate": (day + timedelta(days=h)).strftime("%Y-%m-%d")}
        out.append({"hotelId": row.hotel_id, "checkIn": row.checkin_date, "recordId": record, "currentPrice": current, "leadDays": lead, "horizons": horizons,
                    "signal": signal_for(lead, current, mine)})
    return out


# --------------------------------------------------------------------------- số đánh giá (sao chép từ report đã ghim)
def _lift(node: Mapping[str, Any], days: int) -> dict[str, Any]:
    lo, hi = node["lift_vnd_ci95_hotel"]
    return {"liftPct": 100.0 * float(node["lift_vnd"]), "ci95Pct": [100.0 * float(lo), 100.0 * float(hi)], "rows": int(node["n"]), "hotels": int(node["n_hotels"]), "days": int(days),
            "maeVnd": float(node["mae_vnd"]), "persistenceMaeVnd": float(node["persistence_mae_vnd"])}


def asof_signal_frequency(pairs: Sequence[Mapping[str, Any]], data_as_of: str) -> dict[str, Any]:
    """Số tín hiệu trên lát as-of: mẫu số là các cặp lead >= 1 đủ dự báo cần."""
    codes = [(p["leadDays"], p["signal"]["code"]) for p in pairs]
    return {"date": data_as_of, "rows": sum(lead >= 1 and code != "insufficient" for lead, code in codes), "wait": sum(code == "wait" for _, code in codes),
            "insufficient": sum(code == "insufficient" for _, code in codes)}


def validation_signal_frequency(samples: pd.DataFrame, sealed: Mapping[int, pd.DataFrame]) -> dict[str, Any]:
    """Cùng luật tín hiệu trên dự đoán validation niêm phong (không cột kết cục). Ghép 1–1 theo đủ `KEY_COLUMNS`; mẫu số là các dòng lead >= 1 đủ dự báo cần."""
    rows = samples.loc[(samples["split"] == "validation") & (samples["lead_time"] >= 1), [*KEY_COLUMNS, "current_price", "lead_time"]]
    for h in preview_rules.SIGNAL_HORIZONS:
        predictions = normalise_keys(sealed[h][[*KEY_COLUMNS, "pred_price"]]).rename(columns={"pred_price": f"pred_h{h}"})
        rows = rows.merge(predictions, on=KEY_COLUMNS, how="left", validate="one_to_one")
        if int(rows[f"pred_h{h}"].notna().sum()) != len(predictions):
            raise ReplayError(f"h{h}: dự đoán niêm phong không ghép đủ 1–1 vào các dòng validation")
    days, waited = [], 0
    for row in rows.itertuples(index=False):
        prices = {h: float(getattr(row, f"pred_h{h}")) for h in preview_rules.SIGNAL_HORIZONS if pd.notna(getattr(row, f"pred_h{h}"))}
        code = signal_for(int(row.lead_time), float(row.current_price), prices)["code"]
        if code == "insufficient":
            continue
        days.append(row.vn_observation_date)
        waited += code == "wait"
    if not days:
        raise ReplayError("không có dòng validation nào đủ dự báo để đếm tín hiệu")
    return {"windowStart": min(days), "windowEnd": max(days), "rows": len(days), "wait": int(waited)}


def build_evaluation(registry: Mapping[str, Any], workspace_root: Path, replays: Mapping[int, Mapping[str, Any]], contract: Mapping[str, Any],
                     signal_frequency: Mapping[str, Any]) -> dict[str, Any]:
    coverage = _load_json(pinned_path(workspace_root, registry["coverage"]))["horizons"]
    horizons = []
    for model in sorted(registry["models"], key=lambda m: m["horizon"]):
        h = model["horizon"]
        report = _load_json(pinned_path(workspace_root, model["report"]))
        validation = report["validation_table"][model["validationKey"]]["validation"]
        test = report["test"]["table"][model["testKey"]]
        splits = coverage[f"h{h}"]["splits"]
        if splits["validation"]["labeled_samples"] != validation["n"] or splits["test"]["labeled_samples"] != test["n"] or validation["n"] != replays[h]["rows"]:
            raise IdentityError(f"h{h}: mẫu số của report, biên bản độ phủ và replay không khớp")
        if splits["validation"]["eligible_prediction_dates"] != replays[h]["validationDays"]:
            raise IdentityError(f"h{h}: số ngày validation của biên bản độ phủ khác khóa niêm phong")
        horizons.append({"horizon": h, "modelName": model["modelName"], "family": model["family"], "status": preview_rules.STATUS[h],
                         "validation": _lift(validation, replays[h]["validationDays"]), "test": _lift(test, splits["test"]["eligible_prediction_dates"])})
    plan = contract["split_plan"]
    return {"schema": preview_rules.EVALUATION_SCHEMA, "trainStart": plan["train_start"], "trainEnd": plan["train_end"], "horizons": horizons,
            "decision": _decision(registry, workspace_root), "h14Comparison": _h14_comparison(registry, workspace_root), "signalFrequency": dict(signal_frequency)}


def _decision(registry: Mapping[str, Any], workspace_root: Path) -> dict[str, Any]:
    result = _load_json(pinned_path(workspace_root, registry["decision"]))
    by_h = {m["horizon"]: m for m in registry["models"]}
    for h in preview_rules.SIGNAL_HORIZONS:
        if result["bundle_model_sha256"][str(h)] != by_h[h]["model"]["sha256"]:
            raise IdentityError(f"h{h}: mô phỏng quyết định dùng mô hình khác bản xem thử")
    primary = result["simulations"]["booker"]["primary"]
    if primary["horizons"] != list(preview_rules.SIGNAL_HORIZONS) or primary["threshold_pct"] != preview_rules.SIGNAL_THRESHOLD_PCT:
        raise IdentityError("mô phỏng quyết định dùng luật khác (mốc/ngưỡng)")
    model, paired = primary["model"], primary["paired"]["model_vs_mean7"]
    resolved, difference = model["resolved"], paired["saving_difference_ci"]
    return {"horizons": list(preview_rules.SIGNAL_HORIZONS), "thresholdPct": preview_rules.SIGNAL_THRESHOLD_PCT, "windowStart": result["window"][0], "windowEnd": result["window"][1],
            "series": int(model["n_series"]), "waited": int(model["n_waited"]), "resolved": int(resolved["n"]), "hotels": int(model["n_hotels"]),
            "meanSavingVnd": float(resolved["mean_saving_vnd"]), "meanSavingCi95Vnd": [float(x) for x in resolved["saving_ci"]["ci95"]], "medianSavingVnd": float(resolved["median_saving_vnd"]),
            "commonWithMean7": int(paired["n_common"]), "meanDifferenceVsMean7Vnd": float(difference["mean"]), "differenceCi95Vnd": [float(x) for x in difference["ci95"]]}


def _h14_comparison(registry: Mapping[str, Any], workspace_root: Path) -> dict[str, Any]:
    run = registry["runs"]["preview14"]
    manifest = _load_json(pinned_path(workspace_root, run["manifest"]))
    comparison = manifest["comparison"]
    if comparison.get("status") != "ok" or comparison.get("split") != "validation":
        raise IdentityError("phép so 14 ngày không ở trạng thái 'ok' trên validation")
    results, donor = comparison["results"], comparison["donor"]
    population, models, paired = results["population"], results["models"], results["paired"]
    fixed, xgb = models["hgb_l1_fixed"], models["experimental_xgb_abs"]

    def pct(node: Mapping[str, Any]) -> tuple[float, list[float]]:
        return 100.0 * float(node["lift_vnd"]), [100.0 * float(x) for x in node["lift_vnd_ci95_hotel"]]

    fixed_lift, fixed_ci = pct(fixed)
    xgb_lift, xgb_ci = pct(xgb)
    return {"split": "validation", "rows": int(population["n_rows"]), "hotels": int(population["n_hotels"]), "days": int(population["n_dates"]),
            "persistenceMaeVnd": float(fixed["persistence_mae_vnd"]), "fixedModel": "hgb_l1_fixed", "fixedMaeVnd": float(fixed["mae_vnd"]), "fixedLiftPct": fixed_lift, "fixedCi95Pct": fixed_ci,
            "xgbModel": str(donor["model"]), "xgbSourceHorizon": int(donor["provenance"]["source_horizon"]), "xgbMaeVnd": float(xgb["mae_vnd"]), "xgbLiftPct": xgb_lift, "xgbCi95Pct": xgb_ci,
            "differenceVnd": float(paired["mae_diff_vnd_hgb_minus_xgb"]), "differenceCi95Vnd": [float(x) for x in paired["ci95_hotel"]]}


# --------------------------------------------------------------------------- dựng & publish
@dataclass(frozen=True)
class BaseSnapshot:
    snapshot_id: str
    manifest_sha256: str
    data_as_of: str
    dataset_file_sha256: str
    pairs: Sequence[Mapping[str, Any]]


def load_base(base_root: Path) -> BaseSnapshot:
    from app.dashboard.store import load_store                                 # noqa: PLC0415

    store = load_store(base_root)
    if not store.is_baseline:
        raise SnapshotError("snapshot nền phải là bản chỉ giữ nguyên giá")
    inputs = store.manifest.get("datasetInputs", {}).get("observations", {})
    return BaseSnapshot(store.snapshot_id, sha256_file(store.root / "manifest.json"), store.data_as_of, str(inputs.get("fileSha256")), store.pairs)


def code_inventory(backend_dir: Path = BACKEND_DIR) -> dict[str, str]:
    return {rel: sha256_file(Path(backend_dir) / rel) for rel in CODE_INVENTORY_FILES}


def build_preview_payload(registry: Mapping[str, Any], base: BaseSnapshot, *, workspace_root: Path = WORKSPACE_ROOT, runtime: Mapping[str, str | None] | None = None,
                          activate_libs: bool = True, generated_at: datetime | None = None) -> dict[str, Any]:
    """Toàn bộ nội dung snapshot xem thử (chưa ghi). Mọi lỗi ⇒ exception, không có kết quả một phần."""
    generated_at = generated_at or datetime.now(timezone.utc)
    workspace_root = Path(workspace_root)
    verify_pinned(registry, workspace_root)
    environment = check_environment(registry, workspace_root, runtime=runtime, activate_libs=activate_libs)
    activate_code(workspace_root)
    models = sorted(registry["models"], key=lambda m: m["horizon"])
    specs = {}
    for model in models:
        verify_run(registry, workspace_root, model)
        specs[model["horizon"]] = verify_spec(registry, workspace_root, model)
        check_encoder(model)
    if base.dataset_file_sha256 != registry["dataset"]["samples"]["sha256"]:
        raise SnapshotError("snapshot nền dựng từ dataset khác")
    nullable = frozenset(registry["nullableFeatures"])
    samples, contract = read_dataset(registry, workspace_root)
    predictors, load_warnings, replays, sealed = {}, {}, {}, {}
    for model in models:
        h = model["horizon"]
        predictors[h], load_warnings[h] = load_model(model, pinned_path(workspace_root, model["model"]), specs[h])
        sealed[h] = sealed_keys(registry, workspace_root, model)
        replays[h] = replay(model, predictors[h], samples, sealed[h], nullable)
    rows = asof_rows(samples, base.pairs, base.data_as_of)
    pairs = predict_asof(rows, models, predictors, nullable, base.data_as_of)
    predictions = {"schema": preview_rules.PREDICTIONS_SCHEMA, "dataAsOf": base.data_as_of, "pairs": pairs}
    frequency = {"asOf": asof_signal_frequency(pairs, base.data_as_of), "validation": validation_signal_frequency(samples, sealed)}
    evaluation = build_evaluation(registry, workspace_root, replays, contract, frequency)

    identities = [{"horizon": m["horizon"], "role": m["role"], "modelName": m["modelName"], "family": m["family"], "kind": m["kind"], "specSha256": m["spec"]["sha256"],
                   "modelSha256": m["model"]["sha256"], "sealedPredictionsSha256": m["sealed"]["predictions"]["sha256"]} for m in models]
    inventory = code_inventory()
    builder = {"version": BUILDER_VERSION, "codeSha256": sha256_bytes(canonical_json(inventory)), "codeInventory": inventory,
               "codeDependencies": list(registry["codeDependencies"]), "replayToleranceVnd": TOLERANCE_VND}
    semantic = preview_rules.semantic_config()
    content = {"schema": preview_rules.SNAPSHOT_SCHEMA, "baseSnapshotId": base.snapshot_id, "baseManifestSha256": base.manifest_sha256, "datasetSha256": registry["dataset"]["samples"]["sha256"],
               "models": identities, "predictions": predictions, "evaluation": evaluation, "semanticConfig": semantic, "builder": builder}
    content_sha = sha256_bytes(canonical_json(content))
    signals = {code: sum(p["signal"]["code"] == code for p in pairs) for code in preview_rules.SIGNAL_CODES}
    counts = {"pairs": len(pairs), "forecasts": {str(h): sum(str(h) in p["horizons"] for p in pairs) for h in preview_rules.HORIZONS},
              "unseenHotelForecasts": {str(h): sum(str(h) in p["horizons"] and not p["horizons"][str(h)]["hotelSeenInTrain"] for p in pairs) for h in preview_rules.HORIZONS},
              "signals": signals}
    manifest = {
        "schema": preview_rules.SNAPSHOT_SCHEMA, "previewId": f"preview-v1-{base.data_as_of}-{content_sha[:8]}", "contentSha256": content_sha, "dataAsOf": base.data_as_of,
        "generatedAt": generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "baseSnapshotId": base.snapshot_id, "baseManifestSha256": base.manifest_sha256, "semanticConfig": semantic,
        "dataset": {"id": registry["dataset"]["id"], "samplesFileSha256": registry["dataset"]["samples"]["sha256"], "columnsRead": needed_columns(registry)},
        "compatibility": {"status": registry["compatibility"]["status"], "evidence": registry["compatibility"]["evidence"], "trainedEnvironment": registry["trainedEnvironment"],
                          "validatedRuntime": registry["validatedRuntime"], "actualRuntime": environment["runtime"], "declaredDrift": environment["declaredDrift"],
                          "vendoredLibs": environment["vendoredLibs"]},
        "models": [{**identity, "loadWarnings": load_warnings[identity["horizon"]], "replay": replays[identity["horizon"]]} for identity in identities],
        "builder": builder, "counts": counts,
    }
    return {"manifest": manifest, "predictions": predictions, "evaluation": evaluation}


def publish_preview(root: Path, payload: Mapping[str, Any], *, registry_sha256: str) -> Path:
    """Ghi thư mục tạm cùng volume rồi `os.replace` -> `<root>/<previewId>`; không ghi đè; `CURRENT.json` đổi cuối cùng."""
    manifest = dict(payload["manifest"])
    preview_id = manifest["previewId"]
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    final = root / preview_id
    if final.exists():
        raise SnapshotError(f"previewId đã tồn tại, không ghi đè: {preview_id}")
    tmp = root / f".tmp-{preview_id}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    tmp.mkdir()
    try:
        files = {}
        for name in ("predictions", "evaluation"):
            data = canonical_json(payload[name])
            (tmp / f"{name}.json").write_bytes(data)
            files[f"{name}.json"] = {"sha256": sha256_bytes(data), "bytes": len(data)}
        manifest["files"] = files
        manifest["registrySha256"] = registry_sha256
        (tmp / "manifest.json").write_bytes(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True, allow_nan=False).encode("utf-8"))
        os.replace(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    pointer_tmp = root / f".CURRENT.{os.getpid()}.tmp"
    pointer_tmp.write_text(json.dumps({"previewId": preview_id, "manifestSha256": sha256_file(final / "manifest.json")}, indent=1), encoding="utf-8")
    os.replace(pointer_tmp, root / "CURRENT.json")
    return final
