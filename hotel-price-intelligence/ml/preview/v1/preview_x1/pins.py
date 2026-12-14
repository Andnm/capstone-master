# Locked constants for the preview package: h14 upstream hashes, model roles, tolerances
from __future__ import annotations

from diag_d1 import pins as d1

FAMILY = "preview_x1"
SCHEMA = "preview-x1-run-1"
HORIZON = 14
UPSTREAM = dict(d1.UPSTREAM)
SAMPLES_FILE_SHA256 = d1.SAMPLES_FILE_SHA256
CONFIG_SHA256 = d1.CONFIG_SHA256

MODEL = "hgb_l1_fixed"
MODEL_FAMILY = "hgb_l1"
PERSISTENCE_ROLE = "persistence"
SEALED_ROLES = ("pipeline:hgb_l1_fixed", "hgb_pure")
EXPORT_ROLE = "pipeline_fixed"
REPLAY_RTOL = 1e-9

DONOR_HORIZON = 3
XGB_FAMILY = "xgb_abs"
XGB_ROLE_FILTER = "xgb_abs_winner_A"
XGB_OBJECTIVE = "reg:absoluteerror"
XGB_ROLE = "experimental_xgb_abs"
XGB_BUNDLE = "bundle_xgb"
COMPARE_PRED = f"h{HORIZON}/val_pred_{XGB_ROLE}.parquet"
REPRODUCE_TOL = 1e-9
OFFICIAL_KEYS = ("n", "n_hotels", "mae_vnd", "persistence_mae_vnd", "lift_vnd", "lift_vnd_ci95_hotel")
READ_MARKER = f"h{HORIZON}/validation_read_started.json"

EXPECTED = {"dataset_name": "ds_20261201_off2", "samples_file_sha256": SAMPLES_FILE_SHA256, "train_rows": 25454, "validation_rows": 11795,
            "row_keys_sha256": "a2663a54e9a401db991baa103d36e66de86ca06bc17e4f8a0fd43b71b57591ed",
            "features_sha256": "43fdc779879bb0a97b636a5aaeb33b81dfd5fa1a3d868a615eff895d61e628b2", "donor_model": "xgb_abs-g04"}
