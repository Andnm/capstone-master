"""Hang so va loi cua weighted_ext_v1 (WX-PROTO-v1). Tai dung loi/ham chung cua `wl_v2.common` (byte-identical voi `wd2`). KHONG sua sys.path."""
from __future__ import annotations

from wl_v2.common import (WLBudgetExceeded, WLError, WLFailed, WLInvalidInput, WLReproducibilityFailed, bytes_sha256, canonical_json, file_sha256, json_sha256,  # noqa: F401
                          validate_run_id)

PROTOCOL_ID = "WX-PROTO-v1"
CODE_VERSION = "weighted_ext_v1.0.0"
FAMILY = "weighted_ext_v1"
# Cac family cung tinh la "weighted" khi quet marker xuyen identity: `wd2` (weighted_v2) khong bao gio mo h7/h14 nhung marker cua no van phai duoc nhan ra.
SCOPE_FAMILIES = ("weighted_v2", "weighted_ext_v1")
MODE_OFFICIAL = "wx_official"
MODE_SMOKE = "smoke"
MODES = (MODE_OFFICIAL, MODE_SMOKE)
HORIZONS = (7, 14)
KIND = {7: "cv", 14: "fixed"}                                                         # h7: nhanh CV research (chon alpha tren OOF); h14: FIXED (alpha dang ky truoc)
CEILING = {7: "C2_exploratory", 14: "fixed_not_tuned"}
TEST_CLASSES = ("test_guard_fail", "test_guard_pass_ci_not_positive", "test_guard_pass_ci_positive")   # KHONG co C3 o bat ky dau cua wx


class DependencyUnverified(WLFailed):
    """Upstream (run hoi quy d3) vang/khong du dieu kien/khong khop pin => horizon `dependency_unverified` (0 lan mo nhan; khong thay the bang persistence)."""
