"""Test chien dich v4 + loader luoi: tuong duong `horizon_frames`, validation/test chi doc tu dia sau khoa, thu tu donor, manifest hgb_pure, snapshot comparator validation-only."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from training.runner import horizon_frames

from reg_v4.campaign import comparator_snapshot, hgb_pure_manifest, order_horizons, run_campaign
from reg_v4.contract import load_config_v4
from reg_v4.data import LazyHorizonData, primary_selection_info, verify_samples_header
from training.provenance import DatasetVerificationError
from v4_fixtures import FEATURES, frames_for, small_cfg_v4


def _samples(path: Path, *, train_days=34, n_hotels=40, unseen_in_validation=3, flags=True) -> pd.DataFrame:
    frames = frames_for(14, train_days=train_days, n_hotels=n_hotels)
    parts = []
    for split, f in frames.items():
        f = f.copy()
        f["split"] = split
        parts.append(f)
    s = pd.concat(parts, ignore_index=True)
    if unseen_in_validation:                                                                   # hotel chi xuat hien o validation/test (khong co mau train) => bi loai khoi primary
        new = s[(s["split"] != "train") & s["hotel_id"].isin([f"hotel-{i:03d}" for i in range(unseen_in_validation)])].copy()
        s = s[~s.index.isin(new.index)]
        new["hotel_id"] = new["hotel_id"].str.replace("hotel-", "unseen-")
        s = pd.concat([s, new], ignore_index=True)
    for h in (1, 3, 7, 14):
        s[f"y_price_h{h}"] = s["y_true"]
        s[f"label_usable_h{h}"] = True
        s[f"has_label_h{h}"] = True
        s[f"label_source_record_id_h{h}"] = s["warehouse_record_id"] + 1
    s.loc[s.sample(frac=0.02, random_state=3).index, "label_usable_h1"] = False                    # mot so hang khong dung duoc
    s = s.drop(columns=["y_true"])
    s["dataset_version"] = "ds_synth"
    if flags:
        for h in (1, 3, 7, 14):
            seen = set(s.loc[(s["split"] == "train") & s[f"label_usable_h{h}"], "hotel_id"])
            s[f"hotel_seen_in_train_h{h}"] = s["hotel_id"].isin(seen)
    s.to_parquet(path, index=False)
    return s


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    root = tmp_path_factory.mktemp("synth")
    path = root / "samples.parquet"
    samples = _samples(path)
    meta = {"dataset_name": "ds_synth", "samples_content_sha256": "c" * 64, "declared_rows": len(samples)}
    return {"root": root, "path": path, "samples": samples, "meta": meta}


def _summary(h: int) -> dict:
    return {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"}


def test_lazy_loader_equals_horizon_frames_row_for_row(synth):
    cfg = small_cfg_v4()
    for h in (1, 3, 14):
        ref, _ = horizon_frames(synth["samples"], h, cfg)
        loader = LazyHorizonData(synth["path"], h, cfg)
        tr, va = loader.train(), loader.validation()
        keys = loader.test_keys()
        te = loader.test_outcomes(keys)
        for got, want in ((tr, ref["train"]), (va, ref["validation"]), (te, ref["test"])):
            assert len(got) == len(want) and sorted(got["warehouse_record_id"]) == sorted(want["warehouse_record_id"]) and np.allclose(sorted(got["y_true"]), sorted(want["y_true"]))
        feats = loader.test_features(keys)
        assert len(feats) == len(keys) and not [c for c in feats.columns if c.startswith(("y_", "label_", "has_label_")) or c == "y_true"]


def test_lazy_loader_reads_only_requested_split_and_purpose_columns(synth, monkeypatch):
    import reg_v4.data as data_mod
    seen: list[dict] = []
    original = pd.read_parquet

    def spy(path, *args, columns=None, filters=None, **kwargs):
        seen.append({"columns": None if columns is None else tuple(columns), "filters": tuple(filters or ())})
        return original(path, *args, columns=columns, filters=filters, **kwargs)
    monkeypatch.setattr(data_mod.pd, "read_parquet", spy)
    loader = LazyHorizonData(synth["path"], 3, small_cfg_v4())
    loader.train()
    loader.train()
    assert [r["split"] for r in loader.reads] == ["train"]                                            # train dung cache
    loader.validation()
    keys = loader.test_keys()
    loader.test_features(keys)
    loader.test_outcomes(keys)
    purposes = [(r["purpose"], r["split"]) for r in loader.reads]
    assert purposes == [("train", "train"), ("validation", "validation"), ("test_keys", "test"), ("test_features", "test"), ("test_outcomes", "test")]
    for r, rec in zip(loader.reads, seen):
        assert rec["columns"] is not None and rec["filters"] == (("split", "==", r["split"]),)
        ycols = [c for c in rec["columns"] if c.startswith("y_")]
        assert ycols == (["y_price_h3"] if r["purpose"] in ("train", "validation", "test_outcomes") else []), (r["purpose"], ycols)   # chi nhan cua horizon nay, chi dung muc dich
        assert not [c for c in rec["columns"] if c.startswith(("has_label", "label_source")) or (c.startswith("label_") and c != "label_usable_h3")]


def test_reader_refuses_foreign_horizon_labels_even_if_asked(synth):
    from reg_v4.data import ReaderViolation
    loader = LazyHorizonData(synth["path"], 1, small_cfg_v4())
    with pytest.raises(ReaderViolation):
        loader._read("train", "train", ["hotel_id", "y_price_h3"])
    with pytest.raises(ReaderViolation):
        loader._read("test_keys", "test", ["hotel_id", "y_price_h1"])
    with pytest.raises(ReaderViolation):
        loader._read("train", "train", ["hotel_id", "has_label_h1"])


def test_lazy_loader_checks_seen_flag_and_primary_filter(synth, tmp_path):
    cfg = small_cfg_v4()
    val = LazyHorizonData(synth["path"], 1, cfg).validation()
    assert not val["hotel_id"].str.startswith("unseen-").any()                                    # hotel chua thay o train bi loai
    cfg2 = {**cfg, "primary_requires_seen_hotel": False}
    all_val = LazyHorizonData(synth["path"], 1, cfg2).validation()
    assert all_val["hotel_id"].str.startswith("unseen-").any() and len(all_val) > len(val)
    bad = synth["samples"].copy()
    bad.loc[bad["split"] == "validation", "hotel_seen_in_train_h1"] = ~bad.loc[bad["split"] == "validation", "hotel_seen_in_train_h1"]
    path = tmp_path / "bad.parquet"
    bad.to_parquet(path, index=False)
    with pytest.raises(DatasetVerificationError):
        LazyHorizonData(path, 1, cfg).validation()


def test_test_keys_do_not_depend_on_target_prices_and_invalid_target_after_seal_fails_without_trimming(synth, tmp_path):
    """Quan the TEST dinh nghia bang co cau truc (khong gia dich): doi y_price test khong doi khoa; gia dich hong chi lo ra o buoc outcomes (loi, khong cat hang)."""
    from reg_v4.locks import AccessViolation, SplitAccess, row_key_hash
    from reg_v4.runner import run_horizon_v4
    cfg = small_cfg_v4()
    good_keys = LazyHorizonData(synth["path"], 1, cfg).test_keys()
    bad = synth["samples"].copy()
    idx = bad[(bad["split"] == "test") & bad["label_usable_h1"] & bad["hotel_id"].str.startswith("hotel-")].index[:3]
    bad.loc[idx[0], "y_price_h1"] = float("nan")
    bad.loc[idx[1], "y_price_h1"] = -5.0
    path = tmp_path / "badtest.parquet"
    bad.to_parquet(path, index=False)
    loader = LazyHorizonData(path, 1, cfg)
    assert row_key_hash(loader.test_keys()) == row_key_hash(good_keys)                           # khoa khong phu thuoc gia dich
    loader2 = LazyHorizonData(path, 1, cfg)
    access = SplitAccess(loader2)
    with pytest.raises(AccessViolation, match="khong cat hang|khong huu han"):
        run_horizon_v4(access, FEATURES, 1, cfg, mode="official", out_dir=tmp_path / "run", device_request="cpu")
    assert [w for _, w in access.log if w.startswith("test")] == ["test:keys_only", "test:features", "test:sealed", "test:outcomes"]
    assert (tmp_path / "run" / "h1_test_pred_receipt.json").exists() and not (tmp_path / "run" / "h1_report.json").exists()      # du doan da niem phong truoc khi gia hong lo ra


@pytest.mark.parametrize("bad_value", [float("nan"), -5.0, 0.0, float("inf")])
def test_reader_test_outcomes_itself_rejects_invalid_target_prices_without_trimming(synth, tmp_path, bad_value):
    """Chot chan nam o CHINH reader (khong chi o SplitAccess): gia dich TEST NaN/<=0/vo han => AccessViolation, khong cat hang."""
    from reg_v4.locks import AccessViolation
    cfg = small_cfg_v4()
    bad = synth["samples"].copy()
    idx = bad[(bad["split"] == "test") & bad["label_usable_h1"] & bad["hotel_id"].str.startswith("hotel-")].index[:1]
    bad.loc[idx[0], "y_price_h1"] = bad_value
    path = tmp_path / "badtest_reader.parquet"
    bad.to_parquet(path, index=False)
    loader = LazyHorizonData(path, 1, cfg)
    keys = loader.test_keys()
    with pytest.raises(AccessViolation, match="khong huu han"):
        loader.test_outcomes(keys)


def test_verify_samples_header(synth, tmp_path):
    info = verify_samples_header(synth["path"], synth["meta"])
    assert info["num_rows"] == len(synth["samples"]) and "y_price_h1" in info["columns"]
    with pytest.raises(DatasetVerificationError):
        verify_samples_header(synth["path"], {**synth["meta"], "declared_rows": 5})
    with pytest.raises(DatasetVerificationError):
        verify_samples_header(synth["path"], {**synth["meta"], "dataset_name": "other"})


def test_horizon_order_cv_first_then_fixed():
    cfg = load_config_v4()
    assert order_horizons([14, 3, 1], cfg) == [1, 3, 14] and order_horizons([14, 1], cfg) == [1, 14] and order_horizons([14], cfg) == [14]


@pytest.fixture(scope="module")
def campaign(synth, tmp_path_factory):
    out = tmp_path_factory.mktemp("campaign") / "run"
    cfg = small_cfg_v4()
    seen: list[tuple[int, str]] = []
    result = run_campaign(cfg=cfg, mode="official", horizons=[14, 3, 1], samples_path=synth["path"], features=FEATURES, meta=synth["meta"], dataset_dir=synth["root"], out_dir=out,
                          device="cpu", dataset_summary=_summary, on_horizon=lambda h, r: seen.append((h, r["status"])))
    return {"result": result, "out": out, "seen": seen, "cfg": cfg}


def test_campaign_runs_cv_horizons_then_fixed_with_donor(campaign):
    assert campaign["seen"] == [(1, "ok"), (3, "ok"), (14, "ok")]
    res = campaign["result"]["results"]
    assert res[1]["branch"] == "cv" and res[3]["branch"] == "cv" and res[14]["branch"] == "fixed" and res[14]["branch_mode"] == "fixed"
    assert res[14]["hgb_pure"]["donor_horizon"] == 3 and res[14]["hgb_pure"]["params"] == res[3]["hgb_pure"]["params"]
    assert res[14]["donor"]["tune_lock_sha256"] == res[3]["locks"]["tune_lock"]                 # donor ghim bang tune-lock cua h3


def test_campaign_disk_reads_follow_the_stage_order_and_never_open_foreign_labels(campaign):
    for h, r in campaign["result"]["results"].items():
        reads = r["_disk_reads"]
        assert [x["purpose"] for x in reads] == ["train", "validation", "test_keys", "test_features", "test_outcomes"], (h, [x["purpose"] for x in reads])
        for x in reads:
            ycols = [c for c in x["columns"] if c.startswith("y_")]
            assert ycols == ([f"y_price_h{h}"] if x["purpose"] in ("train", "validation", "test_outcomes") else []), (h, x["purpose"], ycols)


def test_hgb_pure_manifest_pins_locks_and_receipt(campaign):
    manifest = json.loads((campaign["out"] / "hgb_pure_manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["horizons"]) == {"1", "3", "14"} and manifest["dataset_name"] == "ds_synth" and manifest["config_sha256"] == campaign["cfg"]["config_sha256"]
    for h, entry in manifest["horizons"].items():
        assert entry["status"] == "ok" and entry["hgb_pure"]["role"] == "hgb_pure" and entry["tune_lock_sha256"] and entry["test_pred_receipt_entry"]["role"] == "hgb_pure"
        assert entry["test_pred_receipt_entry"]["file"] == "hgb_pure.parquet" and entry["test_pred_receipt_entry"]["path"] == f"test_pred/h{h}/hgb_pure.parquet"
    assert manifest["horizons"]["14"]["branch_mode"] == "fixed" and manifest["horizons"]["1"]["branch"] == "cv"


def test_comparator_snapshot_is_validation_only(campaign):
    snap = json.loads((campaign["out"] / "comparator_snapshot.json").read_text(encoding="utf-8"))
    text = json.dumps(snap)
    assert "test" not in {k for h in snap["horizons"].values() for k in h if k in ("test", "test_table")}
    assert snap["horizons"]["1"]["status"] == "ok" and snap["horizons"]["1"]["champions_validation"]["A"] and snap["horizons"]["14"]["champions_validation"] is None
    assert all(set(s) == {"lift_vnd", "lift_log"} for h in snap["horizons"].values() for s in h["scores_validation_only"].values())
    assert "pred_price" not in text and "mae_vnd" not in text


def test_primary_selection_info_filled_after_run(campaign):
    rep = json.loads((campaign["out"] / "h1_report.json").read_text(encoding="utf-8"))
    assert rep["primary_selection"]["primary_requires_seen_hotel"] is True and rep["primary_selection"]["excluded_unseen_hotels"]["validation"] >= 1


def test_infeasible_cv_reads_only_train_from_disk(synth, tmp_path):
    short = tmp_path / "short.parquet"
    samples = _samples(short, train_days=12)
    meta = {"dataset_name": "ds_synth", "samples_content_sha256": "c" * 64, "declared_rows": len(samples)}
    res = run_campaign(cfg=small_cfg_v4(), mode="official", horizons=[1, 3, 14], samples_path=short, features=FEATURES, meta=meta, dataset_dir=tmp_path, out_dir=tmp_path / "run",
                       device="cpu", dataset_summary=_summary)
    r1 = res["results"][1]
    assert r1["status"] == "not_evaluated" and r1["_disk_reads_in_order"] == ["train"]
    assert res["results"][14]["branch_mode"] == "persistence_only"                              # khong co donor hop le => persistence-only
    snap = res["comparator_snapshot"]["horizons"]
    assert snap["1"]["status"] == "not_evaluable" and snap["3"]["status"] == "not_evaluable"
    assert res["hgb_pure_manifest"]["horizons"]["14"]["hgb_pure"] is None


def test_research_h7_mode_runs_cv_branch_with_c2_ceiling_and_is_never_a_donor(tmp_path):
    cfg = small_cfg_v4()
    path = tmp_path / "wide.parquet"
    samples = _samples(path, n_hotels=90)                                                           # h7: moi fold OOF it ngay hon => can nhieu hang de qua preflight
    meta = {"dataset_name": "ds_synth", "samples_content_sha256": "c" * 64, "declared_rows": len(samples)}
    res = run_campaign(cfg=cfg, mode="research_h7", horizons=[7], samples_path=path, features=FEATURES, meta=meta, dataset_dir=tmp_path, out_dir=tmp_path / "h7",
                       device="cpu", dataset_summary=_summary)
    r7 = res["results"][7]
    assert r7["status"] == "ok" and r7["branch"] == "cv" and r7["research"] is True and r7["claim_ceiling"] == "C2_exploratory" and r7["mode"] == "research_h7"
    assert r7["preflight"]["research"] is True and r7["preflight"]["n_splits"] == 2
    from reg_v4.contract import donor_for
    assert donor_for(14, cfg, {7: r7}) is None                                                      # h7 khong bao gio la donor
    assert res["hgb_pure_manifest"]["horizons"]["7"]["hgb_pure"]["horizon"] == 7
