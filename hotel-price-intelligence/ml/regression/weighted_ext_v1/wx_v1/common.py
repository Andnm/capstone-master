# Constants, horizon settings and error types for the weighted extension
from __future__ import annotations

from wl_v2.common import (WLBudgetExceeded, WLError, WLFailed, WLInvalidInput, WLReproducibilityFailed, bytes_sha256, canonical_json, file_sha256, json_sha256,  # noqa: F401
                          validate_run_id)

PROTOCOL_ID = "WX-PROTO-v1"
CODE_VERSION = "weighted_ext_v1.0.0"
FAMILY = "weighted_ext_v1"
SCOPE_FAMILIES = ("weighted_v2", "weighted_ext_v1")
MODE_OFFICIAL = "wx_official"
MODE_SMOKE = "smoke"
MODES = (MODE_OFFICIAL, MODE_SMOKE)
HORIZONS = (7, 14)
KIND = {7: "cv", 14: "fixed"}
CEILING = {7: "C2_exploratory", 14: "fixed_not_tuned"}
TEST_CLASSES = ("test_guard_fail", "test_guard_pass_ci_not_positive", "test_guard_pass_ci_positive")


class DependencyUnverified(WLFailed):
    pass
