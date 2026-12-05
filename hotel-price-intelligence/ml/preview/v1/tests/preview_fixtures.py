# Synthetic samples with h14 labels and identity helper for preview package tests
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

from diag_fixtures import synthetic_samples

DELIVERY = {"delivery_id": "test", "lineage_aggregate_sha256": "a" * 64}
FAMILIES = ("hgb_l1", "xgb_abs")


def samples_frame() -> pd.DataFrame:
    frame = synthetic_samples()
    rng = np.random.default_rng(14)
    z = np.where(rng.random(len(frame)) < 0.25, rng.normal(0, 0.12, len(frame)), 0.0)
    usable = rng.random(len(frame)) > 0.03
    frame["y_price_h14"] = np.where(usable, frame["current_price"] * np.exp(z), np.nan)
    frame["label_usable_h14"] = usable
    return frame


def identity(upstream, cfg, samples: Path) -> tuple[dict, dict]:
    up = upstream.fixed_horizon(cfg)
    dataset = {"dataset_name": "synthetic", "samples_file_sha256": hashlib.sha256(Path(samples).read_bytes()).hexdigest()}
    expected = {**dataset, "train_rows": up["train_rows"], "validation_rows": int(up["receipt"]["n_rows"]), "row_keys_sha256": up["receipt"]["row_keys_sha256"],
                "features_sha256": up["features_sha256"], "donor_model": upstream.xgb_donor(cfg)["model"]}
    return dataset, expected
