"""Self-test (protocol muc 11), chay TRUOC khi nap dataset: moi ho forward/backward huu han, save->reload du bao `torch.equal`, lap eval `torch.equal`, lap HUAN LUYEN 20 buoc cung seed/batch.

Lap huan luyen: bao CA `bit_equal` (torch.equal) VA `allclose(atol, rtol)` tren tung tensor huu han/cung shape voi dung sai DA DANG KY (cau hinh); numerical pass = allclose cho moi tensor va moi dau ra;
`bit_equal` la muc chat hon, bao rieng, khong ai chon nhanh sau khi thay sai khac, khong noi dung sai. RuntimeError (thao tac khong tat dinh) KHONG duoc cuu bang dung sai: self-test that bai.
Do toc do (giay/buoc) de uoc luong ngan sach; khong dung de chon gi.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import torch

from .common import utc_now
from .models import FAMILIES, OPERATOR_INVENTORY, build_model, make_batch, n_parameters
from .sequences import N_CHANNELS, SEQ_LEN
from .trainer import DataArrays, fit_predict

CAPS = {"mlp_static": [64, 32], "mlp_flat": [64, 32], "lstm": {"hidden": 32}, "transformer": {"d_model": 32, "nhead": 2}}


def _synthetic(n: int, static_dim: int, seed: int = 0) -> DataArrays:
    rng = np.random.default_rng(seed)
    lengths = rng.integers(1, SEQ_LEN + 1, n)
    mask = np.arange(SEQ_LEN)[None, :] < lengths[:, None]
    seq = (rng.normal(size=(n, SEQ_LEN, N_CHANNELS)) * mask[:, :, None]).astype(np.float32)
    static = rng.normal(size=(n, static_dim)).astype(np.float32)
    age = (rng.integers(0, 30, (n, SEQ_LEN)) * mask).astype(np.float32)
    z = (0.3 * static[:, 0] + 0.2 * seq[np.arange(n), lengths - 1, 0]).astype(np.float64)
    return DataArrays(static, seq, mask, lengths, age, z)


def _compare(a: dict[str, torch.Tensor], b: dict[str, torch.Tensor], atol: float, rtol: float) -> dict[str, Any]:
    keys = sorted(a)
    if keys != sorted(b):
        return {"bit_equal": False, "allclose": False, "reason": "tap khoa khac"}
    bit, close, finite, max_abs = True, True, True, 0.0
    for k in keys:
        x, y = a[k], b[k]
        if x.shape != y.shape:
            return {"bit_equal": False, "allclose": False, "reason": f"shape {k}"}
        if x.is_floating_point():
            finite = finite and bool(torch.isfinite(x).all()) and bool(torch.isfinite(y).all())
            bit = bit and bool(torch.equal(x, y))
            close = close and bool(torch.allclose(x, y, atol=atol, rtol=rtol))
            max_abs = max(max_abs, float((x.double() - y.double()).abs().max()) if x.numel() else 0.0)
        else:
            same = bool(torch.equal(x, y))
            bit, close = bit and same, close and same
    return {"bit_equal": bit, "allclose": bool(close and finite), "finite": finite, "max_abs_diff": max_abs, "atol": atol, "rtol": rtol}


def run_selftest(cfg: dict[str, Any], device: torch.device, *, static_dim: int = 80) -> dict[str, Any]:
    rt, tr = cfg["runtime"], cfg["training"]
    atol, rtol = float(rt["selftest_atol"]), float(rt["selftest_rtol"])
    proj, head = int(cfg["candidates"]["static_projection"]), int(cfg["candidates"]["head_hidden"])
    out: dict[str, Any] = {"at_utc": utc_now(), "device": device.type, "operator_inventory": OPERATOR_INVENTORY, "families": {}, "passed": True}
    data = _synthetic(640, static_dim)
    small_training = {**tr, "batch_size": 32}                    # 640 / 32 = 20 buoc/epoch (selftest_repeat_steps)
    if int(rt["selftest_repeat_steps"]) != 20:
        raise ValueError("selftest_repeat_steps phai la 20 (khoa theo protocol)")
    for family in FAMILIES:
        rec: dict[str, Any] = {"ok": False}
        try:
            torch.manual_seed(1)
            model = build_model(family, CAPS[family], static_dim, dropout=float(tr["dropout"]), proj=proj, head_hidden=head).to(device)
            batch = make_batch(data.static[:64], data.seq[:64], data.mask[:64], data.lengths[:64], data.age[:64], device)
            model.train()
            loss = model(batch).abs().mean()
            loss.backward()
            grads_finite = all(bool(torch.isfinite(p.grad).all()) for p in model.parameters() if p.grad is not None)
            model.eval()
            with torch.no_grad():
                o1, o2 = model(batch), model(batch)
            reload = build_model(family, CAPS[family], static_dim, dropout=float(tr["dropout"]), proj=proj, head_hidden=head).to(device)
            reload.load_state_dict({k: v.detach().cpu().clone() for k, v in model.state_dict().items()})
            reload.eval()
            with torch.no_grad():
                o3 = reload(batch)
            rec.update({"n_params": n_parameters(model), "forward_finite": bool(torch.isfinite(o1).all()), "grads_finite": grads_finite, "eval_repeat_torch_equal": bool(torch.equal(o1, o2)),
                        "reload_torch_equal": bool(torch.equal(o1, o3))})
            t0 = time.perf_counter()
            a = fit_predict(family, CAPS[family], static_dim, data, data, epochs=1, seed=7, training=small_training, proj=proj, head_hidden=head, loss="l1_z", device=device)
            if device.type == "cuda":
                torch.cuda.synchronize()
            seconds = time.perf_counter() - t0
            b = fit_predict(family, CAPS[family], static_dim, data, data, epochs=1, seed=7, training=small_training, proj=proj, head_hidden=head, loss="l1_z", device=device)
            weights = _compare(a.state_dict, b.state_dict, atol, rtol)
            preds = _compare({"z": torch.as_tensor(a.z_score)}, {"z": torch.as_tensor(b.z_score)}, atol, rtol)
            rec.update({"train_repeat_weights": weights, "train_repeat_predictions": preds, "seconds_per_20_steps": float(seconds)})
            rec["ok"] = bool(rec["forward_finite"] and grads_finite and rec["eval_repeat_torch_equal"] and rec["reload_torch_equal"] and weights["allclose"] and preds["allclose"])
        except RuntimeError as exc:                                   # thao tac khong tat dinh/khong ho tro: KHONG cuu bang dung sai
            rec.update({"ok": False, "runtime_error": f"{type(exc).__name__}: {exc}"})
        out["families"][family] = rec
        out["passed"] = bool(out["passed"] and rec["ok"])
    return out
