"""Huan luyen MOT don vi fit (candidate x fold|full x seed): AdamW + cosine (T_max=epochs, buoc theo epoch) + clip, batch 512 shuffle bang Generator(seed), KHONG bo batch cuoi, FP32.

Khong early stopping, khong chon checkpoint, khong dung nhan validation/test. Loss/gradient khong huu han => DLFailed (fail-closed). `price_from_z` kiem huu han > 0 (khong clip).
[v2] CUONG CHE TRAN THOI GIAN MOI FIT (PLAN-LOCK r1 §5): `max_seconds` + dong ho `clock` (mac dinh `time.monotonic`, thay duoc de test) kiem TRUOC moi epoch, moi `check_every` batch va cuoi epoch;
vuot => `FitTimeout` (loi ky thuat, don vi KHONG COMPLETE). Sai so cuong che <= thoi gian mot cum `check_every` batch (khong phai tran tuc thoi).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import torch
from torch.nn import functional as F

from .common import DLFailed, DLInvalid
from .models import Batch, build_model, make_batch, n_parameters


@dataclass
class DataArrays:
    static: np.ndarray
    seq: np.ndarray
    mask: np.ndarray
    lengths: np.ndarray
    age: np.ndarray
    z: np.ndarray | None = None

    def __len__(self) -> int:
        return int(self.static.shape[0])

    def take(self, idx: np.ndarray) -> "DataArrays":
        return DataArrays(self.static[idx], self.seq[idx], self.mask[idx], self.lengths[idx], self.age[idx], None if self.z is None else self.z[idx])


def validate_arrays(data: "DataArrays", label: str) -> "DataArrays":
    """Fail-closed: static huu han; seq/age huu han o buoc HOP LE; mask la tien to khop lengths. Tra ban da triet dem (where) - khong sua gia tri hop le."""
    k = data.mask.shape[1]
    if not (np.isfinite(data.static).all()):
        raise DLFailed(f"{label}: ma tran tinh khong huu han")
    prefix = np.arange(k)[None, :] < np.asarray(data.lengths)[:, None]
    if not np.array_equal(prefix, data.mask) or (np.asarray(data.lengths) < 1).any():
        raise DLInvalid(f"{label}: mask khong phai tien to khop lengths (>=1)")
    m3 = data.mask[:, :, None]
    if ((~np.isfinite(data.seq)) & m3).any() or ((~np.isfinite(data.age)) & data.mask).any():
        raise DLFailed(f"{label}: chuoi/age khong huu han o buoc hop le")
    return DataArrays(data.static, np.where(m3, data.seq, 0.0).astype(np.float32), data.mask, data.lengths, np.where(data.mask, data.age, 0.0).astype(np.float32), data.z)


class FitTimeout(DLFailed):
    """Mot fit vuot tran thoi gian (cuong che bang dong ho monotonic): loi ky thuat; don vi khong duoc ghi COMPLETE."""


@dataclass
class FitResult:
    z_score: np.ndarray | None
    train_loss: list[float]
    state_dict: dict[str, torch.Tensor]
    n_params: int
    seconds: float
    final_lr: float
    epochs: int
    diagnostics: dict[str, Any] = field(default_factory=dict)


def price_from_z(current: np.ndarray, zhat: np.ndarray, *, label: str = "prediction") -> np.ndarray:
    """gia = current * exp(z): kiem hinh dang, current huu han > 0, z huu han, gia ket qua huu han > 0 (exp tran so/underflow = loi, KHONG clip)."""
    current, zhat = np.asarray(current, float), np.asarray(zhat, float)
    if current.shape != zhat.shape or current.ndim != 1:
        raise DLInvalid(f"{label}: shape current {current.shape} != z {zhat.shape}")
    if not (np.isfinite(current).all() and (current > 0).all()):
        raise DLInvalid(f"{label}: current_price khong huu han/khong duong")
    if not np.isfinite(zhat).all():
        raise DLInvalid(f"{label}: z khong huu han ({int((~np.isfinite(zhat)).sum())} gia tri)")
    with np.errstate(over="ignore", under="ignore"):
        price = current * np.exp(zhat)
    if not (np.isfinite(price).all() and (price > 0).all()):
        raise DLInvalid(f"{label}: gia du bao khong huu han hoac khong duong sau nghich dao")
    return price


def cosine_lr(epoch_index: int, epochs: int, lr: float, eta_min: float) -> float:
    """lr ap dung CHO epoch `epoch_index` (0-based) cua lich CosineAnnealingLR(T_max=epochs): eta_min + (lr-eta_min)*(1+cos(pi*t/T))/2."""
    import math

    return eta_min + (lr - eta_min) * (1 + math.cos(math.pi * epoch_index / epochs)) / 2


@torch.no_grad()
def predict_z(model: torch.nn.Module, data: DataArrays, device: torch.device, *, batch_size: int = 4096) -> np.ndarray:
    data = validate_arrays(data, "predict")
    model.eval()
    out = np.empty(len(data), dtype=np.float64)
    for start in range(0, len(data), batch_size):
        sl = slice(start, min(start + batch_size, len(data)))
        batch = make_batch(data.static[sl], data.seq[sl], data.mask[sl], data.lengths[sl], data.age[sl], device)
        out[sl] = model(batch).detach().to("cpu", dtype=torch.float64).numpy()
    if not np.isfinite(out).all():
        raise DLFailed("du bao z khong huu han")
    return out


def fit_predict(family: str, capacity_spec: Any, static_dim: int, train: DataArrays, score: DataArrays | None, *, epochs: int, seed: int, training: dict[str, Any],
                proj: int, head_hidden: int, loss: str, device: torch.device, max_seconds: float | None = None, check_every: int = 50,
                clock: Callable[[], float] = time.monotonic) -> FitResult:
    """Huan luyen tren `train` (z lam nhan), du bao z tren `score` (tuy chon)."""
    if train.z is None:
        raise DLInvalid("train.z thieu")
    if not np.isfinite(train.z).all():
        raise DLInvalid("nhan z khong huu han")
    t0 = time.perf_counter()
    started = float(clock())

    def _deadline(where: str) -> None:
        if max_seconds is not None and float(clock()) - started > float(max_seconds):
            raise FitTimeout(f"fit vuot tran {max_seconds}s ({where}): da {float(clock()) - started:.3f}s (loi ky thuat; don vi khong COMPLETE)")
    train = validate_arrays(train, "train")
    score = validate_arrays(score, "score") if score is not None else None
    torch.manual_seed(int(seed))
    generator = torch.Generator(device="cpu")
    generator.manual_seed(int(seed))
    model = build_model(family, capacity_spec, static_dim, dropout=float(training["dropout"]), proj=proj, head_hidden=head_hidden).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=float(training["lr"]), weight_decay=float(training["weight_decay"]))
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=int(epochs), eta_min=float(training["eta_min"]))
    n = len(train)
    batch_size = int(training["batch_size"])
    static_t = torch.as_tensor(train.static, dtype=torch.float32, device=device)
    seq_t = torch.as_tensor(train.seq, dtype=torch.float32, device=device)
    mask_t = torch.as_tensor(train.mask, dtype=torch.bool, device=device)
    lengths_cpu = torch.as_tensor(train.lengths, dtype=torch.int64)
    lengths_t = lengths_cpu.to(device)
    age_t = torch.as_tensor(train.age, dtype=torch.float32, device=device)
    z_t = torch.as_tensor(train.z, dtype=torch.float32, device=device)
    params = [p for p in model.parameters()]
    curve: list[float] = []
    for _epoch in range(int(epochs)):
        _deadline(f"truoc epoch {_epoch}")
        model.train()
        perm = torch.randperm(n, generator=generator)
        total = torch.zeros((), dtype=torch.float64, device=device)
        bad = torch.zeros((), dtype=torch.bool, device=device)
        for start in range(0, n, batch_size):                      # KHONG bo batch cuoi
            idx_cpu = perm[start:start + batch_size]
            idx = idx_cpu.to(device)
            batch = Batch(static=static_t[idx], seq=seq_t[idx], mask=mask_t[idx], lengths=lengths_t[idx], lengths_cpu=lengths_cpu[idx_cpu], age=age_t[idx])
            optimizer.zero_grad(set_to_none=True)
            out = model(batch)
            target = z_t[idx]
            value = F.l1_loss(out, target) if loss == "l1_z" else F.mse_loss(out, target)
            value.backward()
            norm = torch.nn.utils.clip_grad_norm_(params, float(training["grad_clip"]))
            bad = bad | ~torch.isfinite(value.detach()) | ~torch.isfinite(norm)
            optimizer.step()
            total = total + value.detach().to(torch.float64) * len(idx_cpu)
            if check_every and ((start // batch_size) + 1) % int(check_every) == 0:
                _deadline(f"epoch {_epoch} batch {(start // batch_size) + 1}")
        scheduler.step()
        _deadline(f"cuoi epoch {_epoch}")
        if bool(bad.item()):
            raise DLFailed("loss/gradient khong huu han trong huan luyen")
        curve.append(float(total.item()) / n)
    z_score = predict_z(model, score, device) if score is not None else None
    state = {k: v.detach().to("cpu").clone() for k, v in model.state_dict().items()}
    return FitResult(z_score=z_score, train_loss=curve, state_dict=state, n_params=n_parameters(model), seconds=time.perf_counter() - t0, final_lr=float(optimizer.param_groups[0]["lr"]),
                     epochs=int(epochs), diagnostics={"batches_per_epoch": int(-(-n // batch_size)), "n_train": n})
