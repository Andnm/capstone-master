"""Cau hinh khoa fail-closed, cau hinh theo horizon, smoke_cfg, va GUARD xuyen identity + xuyen mode (GPT 70 muc 1 / 68b)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from training.config import ConfigError
from reg_v4.contract import load_config_v4
from reg_v4.journal import AuditRequired, journal_dir_for, make_identity
from wx_v1.common import CEILING, KIND
from wx_v1.config import DEFAULT_CONFIG, horizon_cfg, load_config, smoke_cfg
from wx_v1.guard_ext import guard_scope


# ------------------------------------------------------------------------------------------------------------------------------------ cau hinh
def _edited(tmp_path, fn):
    cfg = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    fn(cfg)
    p = tmp_path / "wx.yaml"
    p.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return p


def test_the_shipped_config_loads_and_binds_the_regression_config():
    cfg = load_config(reg_cfg=load_config_v4())
    assert cfg["protocol"] == "WX-PROTO-v1" and len(cfg["config_sha256"]) == 64 and cfg["alpha_h14_preregistered"] == 2
    assert cfg["upstream"]["config_sha256"] == load_config_v4()["config_sha256"]


@pytest.mark.parametrize("edit,token", [
    (lambda c: c.__setitem__("alphas_h7", [1, 2, 4]), "alphas_h7"),
    (lambda c: c.__setitem__("alpha_h14_preregistered", 4), "alpha_h14_preregistered"),
    (lambda c: c["budget"]["fit_limits"].__setitem__("14", 4), "fit_limits"),
    (lambda c: c["budget"]["fit_limits"].__setitem__("7", 13), "fit_limits"),
    (lambda c: c.__setitem__("horizons", {"evaluated": [7, 14, 3]}), "horizons"),
    (lambda c: c["upstream"]["h7"].__setitem__("mode", "official"), "upstream.h7"),
    (lambda c: c["upstream"]["h14"].__setitem__("required_branch", "cv"), "upstream.h14"),
    (lambda c: c["upstream"].__setitem__("notebook_manifest_sha256", "zz"), "notebook_manifest_sha256"),
    (lambda c: c["oracle"]["7"].__setitem__("oof_eligible", 1), "oracle"),
    (lambda c: c["oracle"]["14"].__setitem__("train_rows", 1), "oracle"),
    (lambda c: c.__setitem__("event_threshold", 0.05), "event_threshold"),
    (lambda c: c.__setitem__("protocol", "WL-PROTO-v5"), "protocol"),
])
def test_config_locks_are_fail_closed(tmp_path, edit, token):
    with pytest.raises(ConfigError, match=token):
        load_config(_edited(tmp_path, edit))


def test_config_hash_changes_when_any_value_changes(tmp_path):
    a = load_config()["config_sha256"]
    b = load_config(_edited(tmp_path, lambda c: c["bootstrap"].__setitem__("n", 2001)))["config_sha256"]
    assert a != b


def test_horizon_cfg_gives_each_horizon_its_own_upstream_contract_alphas_and_ceiling():
    cfg = load_config()
    c7, c14 = horizon_cfg(cfg, 7), horizon_cfg(cfg, 14)
    assert c7["upstream"]["mode"] == "research_h7" and c7["upstream"]["required_branch"] == "cv" and c14["upstream"]["mode"] == "official" and c14["upstream"]["required_branch"] == "fixed"
    assert c7["alphas"] == [1.0, 2.0, 4.0, 8.0] and c14["alphas"] == [1.0, 2.0]
    assert c7["wx"] == {"kind": "cv", "claim_ceiling": "C2_exploratory", "alpha_fixed": None, "horizon": 7} and c14["wx"] == {"kind": "fixed", "claim_ceiling": "fixed_not_tuned", "alpha_fixed": 2.0, "horizon": 14}
    assert c7["budget"]["fit_limits"] == {"7": 14} and c14["budget"]["fit_limits"] == {"14": 3} and set(c7["oracle"]) == {"7"} and set(c14["oracle"]) == {"14"}
    for c in (c7, c14):
        assert c["upstream"]["notebook_manifest_sha256"] == cfg["upstream"]["notebook_manifest_sha256"] and c["config_sha256"] == cfg["config_sha256"]
    assert CEILING == {7: "C2_exploratory", 14: "fixed_not_tuned"} and KIND == {7: "cv", 14: "fixed"}
    with pytest.raises(ConfigError, match="horizon 3"):
        horizon_cfg(cfg, 3)


def test_smoke_cfg_drops_signed_pins_and_oracle_and_uses_the_regression_cv():
    reg = load_config_v4()
    manifest = {"config_sha256": "a" * 64}
    cfg = smoke_cfg(load_config(), reg, {14: manifest})
    assert "notebook_manifest_sha256" not in cfg["upstream"] and "lineage_aggregate_sha256" not in cfg["upstream"] and "oracle" not in cfg and cfg["upstream"]["config_sha256"] == "a" * 64
    h = horizon_cfg(cfg, 7)
    assert h["upstream"]["mode"] == "smoke" and h["oracle"] == {} and "notebook_manifest_sha256" not in h["upstream"]


# ------------------------------------------------------------------------------------------------------------------------------------ guard
FAM = "weighted_ext_v1"


def _ident(mode="wx_official", family=FAM, dataset="ds_x", content="c" * 64, config="1" * 64, lineage="2" * 64):
    return make_identity(mode=mode, config_sha256=config, dataset_name=dataset, dataset_content_sha256=content, lineage_aggregate_sha256=lineage, family=family)


def _sibling(root: Path, identity, markers=("outcomes_opened",), h=7, *, corrupt=None):
    d = journal_dir_for(root, identity)
    d.mkdir(parents=True, exist_ok=True)
    (d / "identity.json").write_text(json.dumps(identity if corrupt is None else corrupt), encoding="utf-8")
    for m in markers:
        (d / f"h{h}.{m}.json").write_text("{}", encoding="utf-8")
    return d


def test_marker_in_another_identity_and_another_mode_of_the_same_dataset_and_horizon_is_an_audit(tmp_path):
    me = _ident()
    _sibling(tmp_path, _ident(mode="smoke", config="3" * 64, lineage="4" * 64))                            # mode khac + config/lineage khac, cung dataset + horizon
    with pytest.raises(AuditRequired, match="khac"):
        guard_scope(tmp_path, me, 7)


@pytest.mark.parametrize("marker", ["outcomes_opened", "done"])
@pytest.mark.parametrize("family", ["weighted_ext_v1", "weighted_v2"])
@pytest.mark.parametrize("h", [7, 14])
def test_opened_or_done_marker_of_either_weighted_family_blocks_that_horizon(tmp_path, marker, family, h):
    me = _ident()
    _sibling(tmp_path, _ident(family=family, config="5" * 64), (marker,), h)
    with pytest.raises(AuditRequired):
        guard_scope(tmp_path, me, h)


def test_markers_at_other_horizons_other_datasets_other_families_or_without_markers_do_not_block(tmp_path):
    me = _ident()
    _sibling(tmp_path, _ident(config="6" * 64), ("done",), 3)                                              # h3 (wd2): khong chan h7/h14
    _sibling(tmp_path, _ident(config="7" * 64), ("done", "outcomes_opened"), 1)                            # h1
    _sibling(tmp_path, _ident(dataset="ds_other", config="8" * 64), ("done",), 7)                          # dataset khac
    _sibling(tmp_path, _ident(content="d" * 64, config="9" * 64), ("done",), 7)                            # content SHA khac
    _sibling(tmp_path, _ident(family="regression_v4", config="a" * 64), ("done",), 7)                      # family khac (hoi quy)
    _sibling(tmp_path, _ident(config="b" * 64), (), 7)                                                     # co identity, KHONG marker
    guard_scope(tmp_path, me, 7)
    guard_scope(tmp_path, me, 14)
    guard_scope(tmp_path, me, 1)                                                                           # horizon ngoai pham vi wx: khong lam gi
    guard_scope(tmp_path / "chua_co", me, 7)


def test_own_directory_is_skipped_and_missing_root_is_fine(tmp_path):
    me = _ident()
    own = _sibling(tmp_path, me, ("outcomes_opened", "done"), 7)
    assert own == journal_dir_for(tmp_path, me)
    guard_scope(tmp_path, me, 7)


@pytest.mark.parametrize("text", [None, "null", "{}", "[1, 2]", "{khong phai json", json.dumps({"family": FAM}), json.dumps({"family": FAM, "mode": 3, "dataset_name": "ds_x", "dataset_content_sha256": "c" * 64})])
def test_marker_with_undeterminable_identity_is_an_audit(tmp_path, text):
    me = _ident()
    d = journal_dir_for(tmp_path, _ident(config="c" * 64))
    d.mkdir(parents=True)
    if text is not None:
        (d / "identity.json").write_text(text, encoding="utf-8")
    (d / "h14.done.json").write_text("{}", encoding="utf-8")
    with pytest.raises(AuditRequired, match="khong xac dinh"):
        guard_scope(tmp_path, me, 14)


@pytest.mark.parametrize("field,value", [("dataset_name", None), ("dataset_content_sha256", 7), ("mode", ""), ("family", None), ("mode", [])])
def test_scope_fields_must_be_nonempty_strings_even_when_the_directory_name_matches_the_bad_identity(tmp_path, field, value):
    """Thu muc duoc tao DUNG ten theo identity co truong pham vi sai kieu/rong: kiem ten thu muc khong du; kiem kieu/khong rong phai bat (mau dot bien 'bo kiem kieu')."""
    me = _ident()
    bad = {**_ident(config="e" * 64), field: value}
    d = journal_dir_for(tmp_path, bad)
    d.mkdir(parents=True)
    (d / "identity.json").write_text(json.dumps(bad), encoding="utf-8")
    (d / "h14.done.json").write_text("{}", encoding="utf-8")
    with pytest.raises(AuditRequired, match="khong xac dinh"):
        guard_scope(tmp_path, me, 14)


def test_directory_name_that_does_not_match_the_identity_is_an_audit(tmp_path):
    me = _ident()
    other = _ident(config="d" * 64)
    d = tmp_path / "thu_muc_doi_ten"
    d.mkdir()
    (d / "identity.json").write_text(json.dumps(other), encoding="utf-8")
    (d / "h7.done.json").write_text("{}", encoding="utf-8")
    with pytest.raises(AuditRequired, match="khong xac dinh"):
        guard_scope(tmp_path, me, 7)
