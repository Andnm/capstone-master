"""CLI chay weighted_v1 (protocol WL-PROTO-v4). KHONG chay khi chua co `PASS CODE`.

    C:\\Users\\ADMIN\\anaconda3\\python.exe -B hotel-price-intelligence/ml/regression/weighted_v1/scripts/run_weighted_v1.py --run-id wl_dev_20261110 --code-manifest <CODE_MANIFEST.json>

Mac dinh: config `configs/weighted_v1.yaml`, output `ml/regression/models/weighted_v1/<run_id>/`, horizon 1 va 3.
`--code-manifest` BAT BUOC (ca preflight lan chay that): ma + config duoc doi chieu voi CODE_MANIFEST; config co SHA khac ban da ghim => tu choi TRUOC khi doc du lieu/fit.
Khong co duong CLI nao bo qua manifest/protocol/input (duong bo qua chi ton tai cho harness test trong thu vien va tu gan nhan `test_harness_not_results`).
`--preflight-only`: kiem tra toan bo dau vao + doc du lieu (chi train/validation) + ghi exposure snapshot ra stdout, KHONG fit.
Ma thoat: 0 ok, 1 FAILED, 2 tham so, 3 FAILED_REPRODUCIBILITY.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

WV1 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WV1))

from wl_training import common  # noqa: E402
from wl_training import provenance as prov  # noqa: E402
from wl_training import reader as rd  # noqa: E402
from wl_training.common import WLFailed, WLInvalidInput, WLReproducibilityFailed, validate_horizon_keys, validate_run_id  # noqa: E402
from wl_training.pipeline import preflight_horizon  # noqa: E402
from wl_training.runner import (  # noqa: E402
    load_config,
    load_frozen,
    load_horizon_inputs,
    run_experiment,
    verify_config_binding,
    verify_frozen_inputs,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", type=Path, default=WV1 / "configs" / "weighted_v1.yaml")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--output-root", type=Path, default=common.REG_DIR / "models" / "weighted_v1")
    ap.add_argument("--code-manifest", type=Path, required=True, help="CODE_MANIFEST.json da duoc PASS CODE (bat buoc)")
    ap.add_argument("--horizons", default="1,3")
    ap.add_argument("--preflight-only", action="store_true")
    ap.add_argument("--run-role", choices=["primary_dev", "independent_replication"], default=None, help="vai tro lan chay (bat buoc khi chay that, khong dung cho --preflight-only)")
    ap.add_argument("--prior-exposure-note", action="append", default=[], help="khai bao ket qua da doc truoc lan chay nay (lap duoc)")
    ap.add_argument("--prior-exposure-file", action="append", default=[], type=Path, help="tep ket qua da doc truoc do (ghi duong dan + SHA-256)")
    args = ap.parse_args(argv)
    try:
        validate_run_id(args.run_id)                                       # TRUOC moi viec khac, khong tao thu muc
        cfg = load_config(args.config)
        keys = validate_horizon_keys(args.horizons.split(","), sorted(cfg["horizons"]))      # khong rong / khong lap / duoc ho tro
        if not args.code_manifest.is_file():
            raise WLInvalidInput(f"khong thay CODE_MANIFEST: {args.code_manifest}")
        if not args.preflight_only:
            if args.run_role is None:
                raise WLInvalidInput("--run-role la bat buoc khi chay that")
            if args.run_role == "independent_replication" and not (args.prior_exposure_note or args.prior_exposure_file):
                raise WLInvalidInput("independent_replication phai khai bao --prior-exposure-note/--prior-exposure-file")
    except WLInvalidInput as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    try:
        prior = prov.build_prior_exposure(args.prior_exposure_note, args.prior_exposure_file)
        code = prov.verify_code_manifest(args.code_manifest, WV1)
        binding = verify_config_binding(cfg, args.code_manifest, WV1)      # NOI DUNG config hieu luc phai bang ban da duyet; khac => FAILED truoc khi doc du lieu
        if args.preflight_only:
            ws = common.WORKSPACE_ROOT
            man = prov.verify_input_manifest(ws / cfg["input_manifest_path"], cfg["input_manifest_sha256"], ws)
            frozen_meta = verify_frozen_inputs(cfg, ws)
            rd.AUDIT.clear()
            info = {}
            for k in keys:
                inp, sha = load_horizon_inputs(cfg, k, ws)
                frozen = load_frozen(cfg, k, ws, sha)
                info[k] = preflight_horizon(inp, cfg["horizons"][k], cfg, frozen=frozen, enforce_expected=True)       # bang fold/eligible + cau noi ID, KHONG fit
            snap = prov.exposure_snapshot(config_sha256=cfg["config_sha256"], protocol_sha256=cfg["protocol_sha256"], input_manifest=man, reader_audit=list(rd.AUDIT), code=code, run_role="preflight", prior_exposure=prior,
                                          extra={"horizons": keys, "sample_info": info, "frozen_inputs_verified": frozen_meta, "config_binding": binding, "mode": "preflight_only_no_fit"})
            print(json.dumps(snap, indent=1, ensure_ascii=False, default=str))
            return 0
        res = run_experiment(cfg, run_id=args.run_id, output_root=args.output_root, code_manifest=args.code_manifest, code_root=WV1, horizons=keys,
                             run_role=args.run_role, prior_exposure=prior)
        print(json.dumps({"status": res["status"], "out_dir": res["out_dir"], "class_by_horizon": res["class_by_horizon"]}, indent=1))
        return 0
    except WLReproducibilityFailed as exc:
        print(f"FAILED_REPRODUCIBILITY: {exc}", file=sys.stderr)
        return 3
    except WLInvalidInput as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    except WLFailed as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
