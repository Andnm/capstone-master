"""Gia tri khoa cua goi preview_x1. Viet truoc khi chay; doi gia tri = doi goi."""
from __future__ import annotations

from diag_d1 import pins as d1

FAMILY = "preview_x1"
SCHEMA = "preview-x1-run-1"
HORIZON = 14
UPSTREAM = dict(d1.UPSTREAM)                  # luot hoi quy official run_1 (d4): chua h1, h3, h14
SAMPLES_FILE_SHA256 = d1.SAMPLES_FILE_SHA256
CONFIG_SHA256 = d1.CONFIG_SHA256

MODEL = "hgb_l1_fixed"
MODEL_FAMILY = "hgb_l1"
PERSISTENCE_ROLE = "persistence"
SEALED_ROLES = ("pipeline:hgb_l1_fixed", "hgb_pure")      # cung mot mo hinh: ca hai phai trung
EXPORT_ROLE = "pipeline_fixed"
REPLAY_RTOL = 1e-9                                        # HistGradientBoosting, cung nguong Phase D

# Phan B: phep so h14 chi tren validation (GPT file 02, Claude file 09). Dung MOT cau hinh, dang ky truoc khi chay.
DONOR_HORIZON = 3
XGB_FAMILY = "xgb_abs"
XGB_ROLE_FILTER = "xgb_abs_winner_A"                      # chon theo lift CV tren fold TRAIN h3
XGB_OBJECTIVE = "reg:absoluteerror"
XGB_ROLE = "experimental_xgb_abs"                         # bundle thu nghiem, khong gan so voi bang official
XGB_BUNDLE = "bundle_xgb"                                 # thu muc con cua h14
COMPARE_PRED = f"h{HORIZON}/val_pred_{XGB_ROLE}.parquet"
REPRODUCE_TOL = 1e-9                                      # tai lap tom tat validation h14 cua luot official
OFFICIAL_KEYS = ("n", "n_hotels", "mae_vnd", "persistence_mae_vnd", "lift_vnd", "lift_vnd_ci95_hotel")
READ_MARKER = f"h{HORIZON}/validation_read_started.json"  # ghi TRUOC khi mo nhan validation

# Dinh danh cua ket qua that (receipt, report h14 va lock h3 cua luot upstream da ghim). Buoc doc ket qua tra ve doi dung cac gia tri nay.
EXPECTED = {"dataset_name": "ds_20261201_off2", "samples_file_sha256": SAMPLES_FILE_SHA256, "train_rows": 25454, "validation_rows": 11795,
            "row_keys_sha256": "a2663a54e9a401db991baa103d36e66de86ca06bc17e4f8a0fd43b71b57591ed",
            "features_sha256": "43fdc779879bb0a97b636a5aaeb33b81dfd5fa1a3d868a615eff895d61e628b2", "donor_model": "xgb_abs-g04"}
