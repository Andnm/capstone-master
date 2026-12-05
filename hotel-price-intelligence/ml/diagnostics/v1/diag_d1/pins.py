"""Gia tri khoa cua PHASE-D-PROTO v2. Viet truoc khi chay bat ky phep do nao cua goi; doi gia tri = doi goi."""
from __future__ import annotations

FAMILY = "diagnostics_d1"
HORIZONS = (1, 3)                                # loi: moi buoc
RESEARCH_HORIZONS = (7,)                         # nhanh nghien cuu, cong rieng, khong quyet dinh trang thai cua loi; khong SHAP/ablation

UPSTREAM = {
    "delivery_id": "d4_20261202",
    "zip_sha256": "4ae2cdab31989f946a19ef17e151731e20120b037642a4f7225e16d6ba865228",
    "run_manifest_sha256": "699cf998eb710f68014aa42a09ec53686eb8132e0f76de24ad19ec72addd9e06",
    "lineage_aggregate_sha256": "6d5701389aceffecbf5c5385405d318e47c108f9b3e881d7030a9a5662a9db90",
}
UPSTREAM_RESEARCH = {                            # luot Regression run_1_h7 (research_h7), cung lineage d4
    "delivery_id": "d4_20261202",
    "run_manifest_sha256": "31a7c3d5f5d8a5206137a65ba7faa4c75cfb61a2a177b64ca9403ea90bc8dfd1",
    "lineage_aggregate_sha256": "6d5701389aceffecbf5c5385405d318e47c108f9b3e881d7030a9a5662a9db90",
}
RESEARCH_MODE = "research_h7"
SAMPLES_FILE_SHA256 = "969ad1f2a7899fe15a9fcb3a0ae85d2040bacbdc84fd19d1fcc52ba5e59cfadb"
CONFIG_SHA256 = "fdfb9aa1de579fcff65a830267d80245c9402b13c6fed8badbcb8dd96e9c5da0"

DEVICE = "cpu"                                   # luot d4 yeu cau cuda nhung XGBoost chay CPU (report.device.actual_device = cpu)

# Cong replay (sai so tuong doi |p_moi - p_niem_phong| / p_niem_phong; dat khi so hang vuot = 0)
REPLAY_ROLES = ("champion_A", "hgb_pure")
REPLAY_RTOL = {"xgb": 1e-6, "hgb": 1e-9}
ROUTED_RTOL = 1e-9
RELOAD_RTOL = 1e-9

SHAP_ROWS = 20_000
SHAP_SEED = 20261204
SHAP_ADDITIVITY_ATOL = 1e-4
SHAP_TOP = 10
SHAP_CITY_MIN_ROWS = 500

TIMING_REPEATS = 3

PEER_MIN = 5
PEER_COLUMNS = ("peer_price_ratio", "peer_count")

NEVER_ABLATED = ("inference_mode", "city", "current_price")
ABLATION_GROUPS = {
    "calendar": ("day_of_week", "is_weekend", "month", "week_of_year", "quarter", "is_public_holiday", "is_holiday_eve", "days_to_nearest_holiday",
                 "is_tet_period", "is_festival_period"),
    "lead_time": ("lead_time", "lead_time_bucket", "is_last_minute"),
    "history": ("price_lag_1", "price_lag_3", "price_lag_7", "price_lag_14", "price_rolling_mean_7", "price_rolling_mean_14", "price_rolling_std_7",
                "price_velocity", "price_min_trailing_14", "price_max_trailing_14", "price_vs_own_mean_30", "days_since_last_price_change",
                "history_observation_count", "history_span_days"),
    "room_rate": ("max_occupancy", "room_area_m2", "breakfast_included", "free_cancellation", "rooms_left", "discount_percent"),
}
ARMS = ("full", "no_calendar", "no_lead_time", "no_history", "no_room_rate", "full_peer")
