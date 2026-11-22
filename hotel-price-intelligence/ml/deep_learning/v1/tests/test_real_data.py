"""Test du lieu THAT (CHI DOC; khong fit; khong doc nhan test): pin, so hang, fold, cua so, kich thuoc tinh, doi chung dong bang. Tu skip neu thieu outputs/datasets."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from dl_training import baseline as bl
from dl_training import reader
from dl_training.config import load_config
from dl_training.data import prepare_horizon
from dl_training.pipeline import fold_plan
from dltestenv import DATASETS_ROOT, ML_DIR, V1_DIR, needs_real_data

pytestmark = needs_real_data
FROZEN = {1: ML_DIR / "regression/models/train_v3_nf/ds_20261010_nf1/run_20261010_152240/h1_predictions_v3.parquet",
          3: ML_DIR / "regression/models/train_v3_nf/ds_20261010_nf3/run_20261010_152421/h3_predictions_v3.parquet"}

# So do doc lap cua GPT (02/02b) va Claude (01): fit / score / primary theo fold; cua so K14 day o train/val
FOLDS = {1: [(37040, 12554, 12547), (49212, 14718, 14714), (63390, 7639, 7635)], 3: [(34391, 9352, 9348), (42200, 5463, 5461)]}
FULL_WINDOWS = {1: {"train": (17180, 74777), "validation": (8841, 20414)}, 3: {"train": (10136, 57015), "validation": (4163, 10528)}}


@pytest.fixture(scope="module")
def real():
    cfg = load_config()
    reader.AUDIT.clear()
    out = {h: prepare_horizon(cfg, h, DATASETS_ROOT) for h in (1, 3)}
    return cfg, out


def test_counts_dims_pins_and_ids(real):
    cfg, hd = real
    for h in (1, 3):
        x = hd[h]
        exp = cfg["horizons"][str(h)]["expected_rows"]
        assert len(x.train_idx) == exp["train_usable"] and len(x.val_idx) == exp["validation_usable"]
        assert int(x.seen[x.val_idx].sum()) == exp["validation_primary"]
        assert len(x.parts.names) == (92 if h == 3 else 80) and len(set(x.ids.tolist())) == len(x.ids)
        assert x.audit["pins"]["samples_sha256"] == cfg["horizons"][str(h)]["samples_sha256"]


def test_T11_real_usable_anchors_satisfy_h_le_lead(real):
    _, hd = real
    for h in (1, 3):
        assert (hd[h].frame["lead_time"].to_numpy() >= h).all()


def test_no_test_rows_materialized_by_local_readers(real):
    assert reader.AUDIT and all(a["test_rows_materialized"] == 0 and "test" not in a["splits_observed"] for a in reader.AUDIT)
    assert not any(a["label"].startswith("test") for a in reader.AUDIT)


def test_fold_sizes_match_independent_measurements(real):
    cfg, hd = real
    for h in (1, 3):
        got = [(len(f.fit_idx), len(f.score_idx), int(f.primary.sum())) for f in fold_plan(hd[h], cfg)]
        assert got == FOLDS[h]


def test_window_coverage_matches_independent_measurements(real):
    _, hd = real
    for h in (1, 3):
        x = hd[h]
        for name, idx in (("train", x.train_idx), ("validation", x.val_idx)):
            sel = idx if name == "train" else idx[x.seen[idx]]
            full = int((x.windows.lengths[sel] == 14).sum())
            assert (full, len(sel)) == FULL_WINDOWS[h][name], (h, name, full, len(sel))
        assert x.windows.audit["max_age_days"] in (34.0, 31.0) and x.windows.audit["length_min"] == 1
        # moi anchor co token cuoi = chinh no (c0 = 0, age = 0)
        last = x.windows.lengths - 1
        assert (x.windows.seq[np.arange(len(last)), last, 0] == 0).all() and (x.windows.age[np.arange(len(last)), last] == 0).all()


def test_real_baseline_snapshot_join_is_one_to_one_and_test_has_no_y(tmp_path, real):
    cfg, hd = real
    for h in (1, 3):
        if not FROZEN[h].is_file():
            pytest.skip("thieu frozen predictions")
        pin = cfg["horizons"][str(h)]["frozen"]
        d = tmp_path / f"h{h}"
        bl.export_baseline_snapshot(FROZEN[h], d, pin, horizon=h, expected_sha256=pin["predictions_sha256"])
        man = bl.verify_snapshot_footers(d, frozen_pin=pin, horizon=h)       # PIN cua cau hinh (source sha + anh xa cot + horizon)
        assert man["test"]["has_y_true"] is False
        x = hd[h]
        v = x.val_idx[x.seen[x.val_idx]]                                     # frozen chi phu hotel da thay (h3: 10.528/10.540)
        base = bl.load_validation_baseline(d, x.samples_sha256, h, x.ids[v], x.current[v], x.y[v], frozen_pin=pin)
        assert len(base) == len(v) == cfg["horizons"][str(h)]["expected_rows"]["validation_primary"] and np.array_equal(base["pred_persistence"].to_numpy(float), x.current[v])
        mae = float(np.abs(base["pred_hgb_pure"].to_numpy(float) - x.y[v]).mean())
        assert mae == pytest.approx(59823.180906991 if h == 1 else 82346.124565498, rel=1e-9)


def test_preflight_script_runs_read_only(tmp_path):
    out = tmp_path / "pf.json"
    res = subprocess.run([sys.executable, "-B", str(V1_DIR / "scripts" / "preflight_real_data.py"), "--datasets-root", str(DATASETS_ROOT), "--out", str(out)], capture_output=True, text=True,
                         env={**__import__("os").environ, "CUDA_VISIBLE_DEVICES": "-1", "PYTHONIOENCODING": "utf-8"}, timeout=300)
    assert res.returncode == 0, res.stdout + res.stderr
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["test_rows_materialized"] == 0 and rep["upstream_problems"] == [] and rep["n_candidates"] == 16
    assert rep["horizons"]["1"]["static_dim"] == 80 and rep["horizons"]["3"]["static_dim"] == 92
