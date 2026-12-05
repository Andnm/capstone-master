"""Runner of DECISION_PROTOCOL v3: the validation run, the count-only TEST eligibility and the single TEST run.

Only non-outcome columns of the dataset are read. Listed prices after an anchor inside the window are the
outcomes of the simulations, so every run appends to the exposure ledger before and after. Forecasts come only
from artifacts granted by a verified Phase D run; nothing is fitted here. The TEST run holds an exclusive lock
next to the ledger, and the reviewer confirmation guards against running by mistake; it is not a signature.

    python run_decision_d0.py validation --dataset-dir <ds> --phase-d-run <phased_run_1> --delivery-manifest <NOTEBOOK_MANIFEST.json>
        --upstream-run <Regression/run_1> [--research-run <run_1_h7>] --protocol <D0.md> --protocol-sha256 <locked> --ledger <log.md> --out <new dir>
    python run_decision_d0.py test <same inputs> --eligibility <validation out>/eligibility.json --confirmation <reviewer file>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

HERE = Path(__file__).resolve()
ML = HERE.parents[1]
for _p in (ML / "shared", ML / "regression", ML / "regression" / "v4", ML / "diagnostics" / "v1", HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

import decision_d0 as d0  # noqa: E402
from diag_d1 import consume, pins  # noqa: E402
from diag_d1.bundle import load_predict  # noqa: E402
from diag_d1.replay import relative_diff  # noqa: E402
from diag_d1.upstream import Upstream, sha256_file  # noqa: E402
from diag_d1.verify_run import verify_phase_d  # noqa: E402
from reg_v4.locks import KEY_COLUMNS, is_outcome_column  # noqa: E402
from training.encoder import TreeEncoder  # noqa: E402
from training.v3_contract import price_from_z  # noqa: E402

WINDOWS = {"validation": ("2026-10-06", "2026-10-26"), "test": ("2026-11-10", "2026-11-30")}
ROLES = {1: "champion_A", 3: "champion_A", 7: "hgb_pure"}  # D0 section 2
SIMULATIONS = {"booker": (1, 3), "hotelier": (7,)}
ENV_PACKAGES = ("numpy", "scikit-learn", "xgboost")
PINNED_PACKAGES = (*ENV_PACKAGES, "pandas", "pyarrow", "joblib")
# Every repository module this runner loads (a test compares the list with a fresh interpreter).
CODE_FILES = (
    "evaluation/decision_d0.py", "evaluation/run_decision_d0.py",
    *(f"diagnostics/v1/diag_d1/{n}.py" for n in ("__init__", "ablation", "bundle", "consume", "data", "peer", "pins", "replay", "runner", "shap_tree",
                                                 "upstream", "verify_run")),
    *(f"regression/training/{n}.py" for n in ("__init__", "config", "cv", "encoder", "metrics", "models", "provenance", "runner", "schema", "target",
                                              "tuning", "v3_contract", "v3_cv", "v3_metrics", "v3_models")),
    *(f"regression/v4/reg_v4/{n}.py" for n in ("__init__", "contract", "data", "locks")),
    *(f"shared/dataset_builder/{n}.py" for n in ("__init__", "feature_spec", "n1_policy")),
)
CONFIRM_TOKEN = "CONFIRM D0-TEST"
OPEN_MARKER = "D0-TEST-OPENED"
VN = timezone(timedelta(hours=7))


class GateError(RuntimeError):
    """A protocol gate refused the run."""


@dataclass
class Inputs:
    samples: Path
    phase_d_run: Path
    upstream: Upstream
    research_upstream: Upstream | None
    cfg: Mapping[str, Any]
    protocol: Path
    protocol_sha256: str
    ledger: Path
    expected_aggregate: str | None = None
    samples_sha256: str | None = pins.SAMPLES_FILE_SHA256
    hotel_scores: Path | None = None
    windows: Mapping[str, tuple] = field(default_factory=lambda: dict(WINDOWS))
    log: Callable[[str], None] = print


# --------------------------------------------------------------------------- small helpers
def _write_json(path: Path, value: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    path.write_bytes((data + "\n").encode("utf-8"))
    return sha256_file(path)


def code_hashes() -> dict[str, str]:
    """SHA of the runner code with LF line endings, so a Windows checkout does not change it."""
    return {rel: hashlib.sha256((ML / rel).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for rel in CODE_FILES}


def append_ledger(path: Path, text: str) -> None:
    """Append one entry; existing bytes are never rewritten."""
    if not path.is_file():
        raise GateError(f"không thấy sổ phơi nhiễm: {path}")
    old = path.read_bytes()
    stamp = datetime.now(VN).strftime("%Y-%m-%d %H:%M")
    entry = f"- {stamp} (giờ VN) — runner D0, {text}\n"
    with path.open("ab") as handle:
        handle.write((("" if old.endswith(b"\n") else "\n") + "\n" + entry).encode("utf-8"))


def check_protocol(inputs: Inputs) -> str:
    found = sha256_file(inputs.protocol)
    if found != inputs.protocol_sha256:
        raise GateError(f"protocol D0 khác bản đã khóa: {found}")
    return found


def check_dataset(inputs: Inputs) -> str:
    found = sha256_file(inputs.samples)
    if inputs.samples_sha256 is not None and found != inputs.samples_sha256:
        raise GateError(f"samples.parquet khác ghim: {found}")
    return found


def load_scores(inputs: Inputs) -> tuple[Mapping | None, str | None]:
    """Hotel review scores of the post-hoc dashboard group, parsed from the same bytes that are hashed."""
    if inputs.hotel_scores is None:
        return None, None
    data = inputs.hotel_scores.read_bytes()
    value = json.loads(data.decode("utf-8"))
    if isinstance(value, dict) and value.get("schema") == "hotels-meta-1":
        value = {h["hotelId"]: None if h["reviewScoreTenths"] is None else h["reviewScoreTenths"] / 10 for h in value["hotels"]}
    return value, hashlib.sha256(data).hexdigest()


def current_pins(inputs: Inputs) -> dict[str, Any]:
    """Everything the TEST decision is bound to; the TEST run compares each entry again."""
    return {"protocol_sha256": check_protocol(inputs), "samples_sha256": check_dataset(inputs),
            "phase_d_manifest_sha256": sha256_file(inputs.phase_d_run / "run_manifest.json"), "code": code_hashes(),
            "config_sha256": inputs.cfg["config_sha256"], "versions": {name: metadata.version(name) for name in PINNED_PACKAGES},
            "hotel_scores_sha256": load_scores(inputs)[1], "ledger_path": str(Path(inputs.ledger).resolve())}


@contextmanager
def exclusive(ledger: Path):
    """Non-blocking OS lock on a sidecar of the ledger, shared by every decision file; the OS drops it if the holder dies."""
    handle = open(Path(ledger).with_name(Path(ledger).name + ".d0.lock"), "a+b")
    try:
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt  # noqa: PLC0415

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl  # noqa: PLC0415

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise GateError("một lượt TEST khác đang giữ khóa của sổ phơi nhiễm") from exc
        yield
    finally:
        handle.close()  # closing releases the lock


def verify(inputs: Inputs) -> None:
    """Integrity of the Phase D run without loading any model and without reading labels."""
    result = verify_phase_d(inputs.phase_d_run, upstream=inputs.upstream, cfg=inputs.cfg, samples_path=inputs.samples,
                            research_upstream=inputs.research_upstream, expected_aggregate=inputs.expected_aggregate, with_labels=False, reload_bundles=False)
    if not result["ok"]:
        raise GateError("lượt Phase D không qua kiểm: " + "; ".join(result["problems"][:10]))


# --------------------------------------------------------------------------- data and forecasts
def load_rows(samples: Path, split: str) -> tuple[pd.DataFrame, int]:
    """Rows of one split with a positive current price; outcome columns are never requested."""
    columns = [c for c in pq.ParquetFile(samples).schema_arrow.names if not is_outcome_column(c)]
    frame = pd.read_parquet(samples, columns=columns, filters=[("split", "in", [split])])
    frame = frame[frame["split"] == split]
    positive = frame["current_price"] > 0
    return frame[positive].reset_index(drop=True), int((~positive).sum())


def window_frame(rows: pd.DataFrame, window: tuple) -> pd.DataFrame:
    start, end = window
    frame = d0.prepare_window(rows, start=start, end=end)
    if len(frame) != len(rows):
        raise GateError(f"split có {len(rows) - len(frame)} hàng ngoài cửa sổ đã khai {start}..{end}")
    return frame


def train_hotels(samples: Path) -> set:
    frame = pd.read_parquet(samples, columns=["hotel_id", "split"], filters=[("split", "in", ["train"])])
    return set(frame.loc[frame["split"] == "train", "hotel_id"])


def granted(inputs: Inputs, h: int) -> dict[str, Any]:
    out: dict[str, Any] = {"role": ROLES[h], "predictions": None, "bundle": None, "reasons": []}
    for what, reader in (("predictions", consume.predictions), ("bundle", consume.bundle)):
        try:
            out[what] = reader(inputs.phase_d_run, h, ROLES[h])
        except consume.NotGranted as exc:
            out["reasons"].append(str(exc))
    return out


def _aligned(rows: pd.DataFrame, predictions: pd.DataFrame, label: str) -> pd.DataFrame:
    names = [c for c in KEY_COLUMNS if c in rows.columns and c in predictions.columns]
    left = rows[names].astype(str)
    right = predictions[names].astype(str).assign(_price=predictions["pred_price"].to_numpy(float), _current=predictions["current_price"].to_numpy(float))
    merged = left.merge(right, on=names, how="left", validate="one_to_one")
    if len(predictions) != len(rows) or merged["_price"].isna().any():
        raise GateError(f"{label}: dự đoán không khớp 1:1 với hàng của cửa sổ")
    if not np.array_equal(merged["_current"].to_numpy(float), rows["current_price"].to_numpy(float)):
        raise GateError(f"{label}: current_price của dự đoán khác dataset")
    return merged


def predict_rows(bundle: tuple, rows: pd.DataFrame, label: str) -> np.ndarray:
    bundle_dir, spec = bundle
    matrix = TreeEncoder(spec["features"]).transform(rows).to_numpy(float)
    z = load_predict(bundle_dir, spec["role"], matrix)
    return price_from_z(rows["current_price"].to_numpy(float), z, label=label)


def environment_mismatch(spec: Mapping[str, Any]) -> list[str]:
    return [f"{name}: bundle {spec['versions'].get(name)} khác máy {metadata.version(name)}" for name in ENV_PACKAGES
            if spec["versions"].get(name) != metadata.version(name)]


def reload_parity(item: Mapping[str, Any], rows: pd.DataFrame, h: int) -> dict[str, Any]:
    """The granted bundle must reproduce the Phase D validation forecasts on this machine (D0 section 2)."""
    if item["predictions"] is None or item["bundle"] is None:
        return {"pass": False, "reason": "không được cấp đủ dự đoán và bundle"}
    spec = item["bundle"][1]
    mismatch = environment_mismatch(spec)
    if mismatch:
        return {"pass": False, "reason": "; ".join(mismatch)}
    try:
        reference = _aligned(rows, item["predictions"], f"h{h} validation")["_price"].to_numpy(float)
        gate = relative_diff(predict_rows(item["bundle"], rows, f"h{h} nạp lại"), reference, pins.REPLAY_RTOL[spec["kind"]])
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        return {"pass": False, "reason": f"{type(exc).__name__}: {exc}"}
    return {"pass": bool(gate["pass"]), "gate": gate}


def with_forecasts(frame: pd.DataFrame, forecasts: Mapping[int, pd.DataFrame]) -> pd.DataFrame:
    return d0.attach_predictions(frame, forecasts)


# --------------------------------------------------------------------------- simulations
def simulate(frame: pd.DataFrame, *, window_end, names: Iterable[str], seen_in_train: set, scores: Mapping | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    available = {h for h in ROLES if f"pred_h{h}" in frame.columns}
    if "booker" in names:
        def booker(**options):
            options.setdefault("model_horizons_available", available)
            return d0.run_booker(frame, window_end=window_end, **options)

        out["booker"] = {
            "primary": booker(),
            "sensitivity": {"threshold_0": booker(threshold_pct=0.0), "threshold_5": booker(threshold_pct=5.0), "fill_unresolved": booker(fill_unresolved=True),
                            "h1_only_separate_run": booker(horizons=(1,))},
            "posthoc": {"threshold_10": booker(threshold_pct=10.0)},
        }
    if "hotelier" in names:
        def hotelier(**options):
            return d0.run_hotelier(frame, window_end=window_end, model_available=7 in available, train_hotels=seen_in_train, **options)

        posthoc = {"threshold_10": hotelier(threshold_pct=10.0)}
        posthoc["dashboard_group"] = ({"status": "not_run", "reason": "không có tệp điểm review đóng băng"} if scores is None
                                      else hotelier(peer_filter=d0.dashboard_peers(scores)))
        out["hotelier"] = {
            "primary": hotelier(),
            "sensitivity": {"min_peers_3": hotelier(min_peers=3), "weekend_in_demand": hotelier(demand_flags=(*d0.DEMAND_FLAGS, "is_weekend")),
                            "no_demand_flag": hotelier(demand_flags=None), "threshold_5": hotelier(threshold_pct=5.0),
                            "all_signal_peers_matched": hotelier(require_all_matched=True)},
            "posthoc": posthoc,
        }
    return out


def coverage_report(frame: pd.DataFrame, items: Mapping[int, Mapping], parity: Mapping[int, Mapping], results: Mapping[str, Any]) -> dict[str, Any]:
    """Counts only: no saving, regret or confirmation figure. Resolution counts follow the policy path over the series' later quotes."""
    booker, hotelier = results["booker"]["primary"], results["hotelier"]["primary"]
    funnel = hotelier["model"]["funnel"] if hotelier["model"]["status"] == "evaluated" else None
    counts = {"n_series_with_lead": booker["n_series_with_lead"], "n_series_lead0_only": booker["n_series_lead0_only"], **d0.booker_coverage_counts(booker)}
    counts.pop("model_resolved")
    resolved = d0.booker_coverage_counts(booker)["model_resolved"]
    return {
        "n_rows": int(len(frame)), "n_hotels": int(frame["hotel_id"].nunique()), "n_observation_dates": int(frame["obs_day"].nunique()),
        "horizons": {str(h): {"role": ROLES[h], "predictions_granted": items[h]["predictions"] is not None, "bundle_granted": items[h]["bundle"] is not None,
                              "local_reload_parity": parity[h]["pass"], "reasons": [*items[h]["reasons"], *filter(None, [parity[h].get("reason")])]}
                     for h in ROLES},
        "booker": {**counts, "model_resolved": resolved, "model_status": booker["model"]["status"],
                   "n_excluded_missing_forecast": booker.get("n_excluded_missing_forecast"),
                   "prediction_coverage": {h: {"quotes": c["quotes"], "with_forecast": c["with_forecast"]} for h, c in booker.get("prediction_coverage", {}).items()}},
        "hotelier": {**d0.hotelier_coverage_counts(hotelier), "model_status": hotelier["model"]["status"], "n_units": hotelier["n_units"],
                     "peer_signal": None if funnel is None else funnel["peer_signal"], "with_momentum": None if funnel is None else funnel["with_momentum"]},
    }


def eligibility(items: Mapping[int, Mapping], parity: Mapping[int, Mapping], results: Mapping[str, Any]) -> dict[str, Any]:
    full = {h: items[h]["predictions"] is not None and items[h]["bundle"] is not None for h in ROLES}
    return {
        "booker": d0.booker_eligibility(d0.booker_coverage_counts(results["booker"]["primary"]), granted=full, reload_parity={h: parity[h]["pass"] for h in ROLES}),
        "hotelier": d0.hotelier_eligibility(d0.hotelier_coverage_counts(results["hotelier"]["primary"]), granted_h7=full[7], reload_parity_h7=parity[7]["pass"]),
    }


# --------------------------------------------------------------------------- validation
def run_validation(inputs: Inputs, out: Path) -> dict[str, Any]:
    out = Path(out)
    if out.exists():
        raise GateError(f"thư mục kết quả đã tồn tại: {out}")
    pinned = current_pins(inputs)
    protocol, dataset, phase_d = pinned["protocol_sha256"], pinned["samples_sha256"], pinned["phase_d_manifest_sha256"]
    scores, scores_sha = load_scores(inputs)
    if scores_sha != pinned["hotel_scores_sha256"]:
        raise GateError("tệp điểm review đổi trong lúc đọc")
    verify(inputs)
    append_ledger(inputs.ledger, f"bắt đầu mô phỏng VALIDATION (protocol {protocol}, Phase D manifest {phase_d}, samples {dataset}): sẽ đọc giá niêm yết sau mốc "
                                 "trong cửa sổ validation; không đọc cột nhãn, không fit.")
    rows, dropped = load_rows(inputs.samples, "validation")
    frame = window_frame(rows, inputs.windows["validation"])
    items = {h: granted(inputs, h) for h in ROLES}
    for h, item in items.items():
        if item["predictions"] is not None:
            _aligned(rows, item["predictions"], f"h{h} validation")
    frame = with_forecasts(frame, {h: item["predictions"] for h, item in items.items() if item["predictions"] is not None})
    parity = {h: reload_parity(items[h], rows, h) for h in ROLES}
    results = simulate(frame, window_end=inputs.windows["validation"][1], names=SIMULATIONS, seen_in_train=train_hotels(inputs.samples), scores=scores)
    bundles = {str(h): item["bundle"][1]["model_sha256"] for h, item in items.items() if item["bundle"] is not None}
    header = {"window": list(inputs.windows["validation"]), "label": "mô tả trên cửa sổ thiết kế", **pinned, "bundle_model_sha256": bundles,
              "dropped_nonpositive_price": dropped}
    results_sha = _write_json(out / "results_validation.json", {**header, "local_reload_parity": {str(h): p for h, p in parity.items()}, "simulations": results})
    coverage_sha = _write_json(out / "coverage_validation.json", {**header, "coverage": coverage_report(frame, items, parity, results)})
    decision = {**pinned, "coverage_report_sha256": coverage_sha, **eligibility(items, parity, results)}
    decision_sha = _write_json(out / "eligibility.json", decision)
    append_ledger(inputs.ledger, f"xong mô phỏng VALIDATION: kết quả {results_sha}, báo cáo độ phủ {coverage_sha}, quyết định đủ điều kiện TEST {decision_sha}; "
                                 f"bundle {json.dumps(bundles)}. Đủ điều kiện (chỉ từ số đếm): người đặt={decision['booker']['eligible']}, "
                                 f"khách sạn={decision['hotelier']['eligible']}.")
    inputs.log(f"D0 validation: {out} · eligibility {decision_sha}")
    return {"results_sha256": results_sha, "coverage_sha256": coverage_sha, "eligibility_sha256": decision_sha, "eligibility": decision}


# --------------------------------------------------------------------------- TEST, once
def check_test_gates(inputs: Inputs, eligibility_path: Path, confirmation_path: Path) -> tuple[dict, str, list[str]]:
    if not eligibility_path.is_file():
        raise GateError(f"thiếu tệp quyết định đủ điều kiện TEST: {eligibility_path}")
    data = eligibility_path.read_bytes()
    decision, decision_sha = json.loads(data.decode("utf-8")), hashlib.sha256(data).hexdigest()
    changed = [name for name, value in current_pins(inputs).items() if name not in decision or decision[name] != value]
    if changed:
        raise GateError(f"khác quyết định đủ điều kiện: {changed}; chạy lại validation và xin xác nhận lại báo cáo độ phủ")
    coverage = eligibility_path.parent / "coverage_validation.json"
    if not coverage.is_file() or sha256_file(coverage) != decision.get("coverage_report_sha256"):
        raise GateError("báo cáo độ phủ không khớp quyết định đủ điều kiện")
    wanted = f"{CONFIRM_TOKEN} {decision_sha}"
    if not confirmation_path.is_file() or wanted not in (line.strip() for line in confirmation_path.read_text(encoding="utf-8").splitlines()):
        raise GateError(f"chưa có xác nhận của bên kiểm: cần một dòng riêng đúng '{wanted}'")
    names = [name for name in SIMULATIONS if decision[name]["eligible"]]
    if not names:
        raise GateError("không mô phỏng nào đủ điều kiện: TEST là not_evaluated, không mở")
    return decision, decision_sha, names


def run_test(inputs: Inputs, eligibility_path: Path, confirmation_path: Path) -> dict[str, Any]:
    with exclusive(inputs.ledger):
        return _run_test_locked(inputs, Path(eligibility_path), Path(confirmation_path))


def _run_test_locked(inputs: Inputs, eligibility_path: Path, confirmation_path: Path) -> dict[str, Any]:
    decision, decision_sha, names = check_test_gates(inputs, eligibility_path, confirmation_path)
    scores, scores_sha = load_scores(inputs)
    if scores_sha != decision["hotel_scores_sha256"]:
        raise GateError("tệp điểm review khác quyết định đủ điều kiện")
    identity = decision_sha  # the decision file already binds every pin checked above
    test_dir = eligibility_path.parent / "test_once"
    journal_path = test_dir / "journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8")) if journal_path.is_file() else None
    opened = [line for line in inputs.ledger.read_text(encoding="utf-8").splitlines() if OPEN_MARKER in line]
    if any(identity not in line for line in opened):
        raise GateError("TEST đã được mở với cấu hình khác (sổ phơi nhiễm)")
    if opened and journal is None:
        raise GateError("sổ phơi nhiễm ghi TEST đã mở nhưng thiếu nhật ký; không chạy lại")
    if journal is not None and (journal["identity"] != identity or journal["state"] == "complete"):
        raise GateError("TEST đã chạy xong hoặc nhật ký thuộc cấu hình khác")

    verify(inputs)
    needed = sorted({h for name in names for h in SIMULATIONS[name]})
    items = {h: granted(inputs, h) for h in needed}
    validation_rows, _ = load_rows(inputs.samples, "validation")
    parity = {h: reload_parity(items[h], validation_rows, h) for h in needed}
    skipped = {name: "nạp lại cục bộ không đạt" for name in names if not all(parity[h]["pass"] for h in SIMULATIONS[name])}
    names = [name for name in names if name not in skipped]
    if not names:
        raise GateError(f"nạp lại cục bộ không đạt: {parity}; TEST là not_evaluated, không mở")
    needed = sorted({h for name in names for h in SIMULATIONS[name]})
    bundles = {str(h): items[h]["bundle"][1]["model_sha256"] for h in needed}
    if journal is not None and (journal["simulations"] != names or journal["bundles"] != bundles):
        raise GateError(f"lượt đã mở với mô phỏng {journal['simulations']}; lần này là {names}: không chạy tiếp, giữ nguyên nhật ký")

    attempts = 1 if journal is None else journal["attempts"] + 1
    journal = {"identity": identity, "state": "running", "attempts": attempts, "simulations": names, "bundles": bundles, "outputs": {}}
    _write_json(journal_path, journal)
    append_ledger(inputs.ledger, f"{OPEN_MARKER} {identity} (lần {attempts}): trước khi đọc dòng TEST; protocol {decision['protocol_sha256']}, "
                                 f"quyết định {decision_sha}, bundle {json.dumps(bundles)}, mô phỏng {names}. Suy luận không đọc y_*/label_*/has_label_*.")
    rows, dropped = load_rows(inputs.samples, "test")
    frame = window_frame(rows, inputs.windows["test"])
    forecasts, outputs = {}, {}
    for h in needed:
        keys = [c for c in KEY_COLUMNS if c in rows.columns]
        table = rows[keys + ["current_price"]].copy()
        table["pred_price"] = predict_rows(items[h]["bundle"], rows, f"h{h} TEST")
        target = test_dir / f"test_pred_h{h}.parquet"
        table.to_parquet(target, index=False)
        forecasts[h], outputs[target.name] = table, sha256_file(target)
    results = simulate(with_forecasts(frame, forecasts), window_end=inputs.windows["test"][1], names=names, seen_in_train=train_hotels(inputs.samples), scores=scores)
    outputs["results_test.json"] = _write_json(test_dir / "results_test.json", {
        "window": list(inputs.windows["test"]), "eligibility_sha256": decision_sha, "identity": identity, "bundle_model_sha256": bundles,
        "hotel_scores_sha256": scores_sha, "dropped_nonpositive_price": dropped, "local_reload_parity": {str(h): p for h, p in parity.items()},
        "not_evaluated": {**{name: "không đủ điều kiện từ số đếm trên validation" for name in SIMULATIONS if not decision[name]["eligible"]}, **skipped},
        "simulations": results})
    journal.update(state="complete", outputs=outputs)
    _write_json(journal_path, journal)
    append_ledger(inputs.ledger, f"xong TEST một lần ({identity}): đầu ra {json.dumps(outputs)}. Chỉ mô tả; không chọn model, ngưỡng hay luật.")
    inputs.log(f"D0 TEST: {test_dir}")
    return {"test_dir": str(test_dir), "outputs": outputs, "simulations": names}


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a redirected Windows console uses cp1252, which cannot print the Vietnamese messages
        getattr(stream, "reconfigure", lambda **_: None)(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validation", "test"):
        p = sub.add_parser(name)
        p.add_argument("--dataset-dir", required=True, type=Path)
        p.add_argument("--phase-d-run", required=True, type=Path)
        p.add_argument("--delivery-manifest", required=True, type=Path)
        p.add_argument("--upstream-run", required=True, type=Path)
        p.add_argument("--research-run", type=Path)
        p.add_argument("--protocol", required=True, type=Path)
        p.add_argument("--protocol-sha256", required=True)
        p.add_argument("--ledger", required=True, type=Path)
        p.add_argument("--hotel-scores", type=Path)
        if name == "validation":
            p.add_argument("--out", required=True, type=Path)
        else:
            p.add_argument("--eligibility", required=True, type=Path)
            p.add_argument("--confirmation", required=True, type=Path)
    args = parser.parse_args(argv)
    from reg_v4.contract import load_config_v4  # noqa: PLC0415

    delivery = json.loads(args.delivery_manifest.read_text(encoding="utf-8"))
    inputs = Inputs(samples=args.dataset_dir / "samples.parquet", phase_d_run=args.phase_d_run, upstream=Upstream(args.upstream_run),
                    research_upstream=None if args.research_run is None else Upstream(args.research_run, expected=pins.UPSTREAM_RESEARCH, mode=pins.RESEARCH_MODE),
                    cfg=load_config_v4(), protocol=args.protocol, protocol_sha256=args.protocol_sha256, ledger=args.ledger,
                    expected_aggregate=delivery["lineage_aggregate_sha256"], hotel_scores=args.hotel_scores)
    try:
        if args.command == "validation":
            run_validation(inputs, args.out)
        else:
            run_test(inputs, args.eligibility, args.confirmation)
    except GateError as exc:
        print(f"D0 GATE: {exc}", flush=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
