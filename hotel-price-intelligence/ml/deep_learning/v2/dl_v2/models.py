# PyTorch model families: static MLP, flat MLP, LSTM and Transformer regressors
from __future__ import annotations

from typing import Any, NamedTuple

import torch
from torch import nn
from torch.nn import functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel
from torch.nn.utils.rnn import pack_padded_sequence

from .common import DLInvalid
from .sequences import N_CHANNELS, SEQ_LEN

FAMILIES = ("mlp_static", "mlp_flat", "lstm", "transformer")

OPERATOR_INVENTORY: dict[str, list[str]] = {
    "mlp_static": ["Linear", "ReLU", "Dropout"],
    "mlp_flat": ["Linear", "ReLU", "Dropout", "reshape", "cat"],
    "lstm": ["Linear", "ReLU", "Dropout", "LSTM[packed]", "pack_padded_sequence", "cat"],
    "transformer": ["Linear", "ReLU", "Dropout", "TransformerEncoderLayer[MHA,LayerNorm]", "sdpa[MATH]", "mask_sum_pool", "cat"],
}


class Batch(NamedTuple):
    static: torch.Tensor
    seq: torch.Tensor
    mask: torch.Tensor
    lengths: torch.Tensor
    lengths_cpu: torch.Tensor
    age: torch.Tensor


def sanitize_batch(b: Batch) -> Batch:
    seq = torch.where(b.mask.unsqueeze(-1), b.seq, torch.zeros_like(b.seq))
    age = torch.where(b.mask, b.age, torch.zeros_like(b.age))
    return b._replace(seq=seq, age=age)


def _mlp(in_dim: int, hidden: list[int], dropout: float) -> nn.Sequential:
    layers: list[nn.Module] = []
    prev = in_dim
    for h in hidden:
        layers += [nn.Linear(prev, h), nn.ReLU(), nn.Dropout(dropout)]
        prev = h
    layers.append(nn.Linear(prev, 1))
    return nn.Sequential(*layers)


def sinusoidal_age(age: torch.Tensor, d_model: int) -> torch.Tensor:
    if d_model % 2:
        raise DLInvalid("d_model phai chan")
    i = torch.arange(d_model // 2, device=age.device, dtype=torch.float32)
    freq = torch.pow(torch.tensor(10000.0, device=age.device), (2.0 * i) / d_model)
    angle = age.unsqueeze(-1) / freq
    return torch.stack([torch.sin(angle), torch.cos(angle)], dim=-1).reshape(*age.shape, d_model)


def last_valid_onehot(lengths: torch.Tensor, seq_len: int) -> torch.Tensor:
    return (torch.arange(seq_len, device=lengths.device).unsqueeze(0) == (lengths - 1).unsqueeze(1)).to(torch.float32)


class _Fusion(nn.Module):

    def __init__(self, static_dim: int, seq_dim: int, proj: int, head_hidden: int, dropout: float):
        super().__init__()
        self.static_enc = nn.Sequential(nn.Linear(static_dim, proj), nn.ReLU(), nn.Dropout(dropout))
        self.seq_drop = nn.Dropout(dropout)
        self.head = nn.Sequential(nn.Linear(proj + seq_dim, head_hidden), nn.ReLU(), nn.Dropout(dropout), nn.Linear(head_hidden, 1))

    def forward(self, static: torch.Tensor, summary: torch.Tensor) -> torch.Tensor:
        return self.head(torch.cat([self.static_enc(static), self.seq_drop(summary)], dim=1)).squeeze(1)


class MLPStatic(nn.Module):
    def __init__(self, static_dim: int, hidden: list[int], dropout: float):
        super().__init__()
        self.net = _mlp(static_dim, hidden, dropout)

    def forward(self, b: Batch) -> torch.Tensor:
        return self.net(b.static).squeeze(1)


class MLPFlat(nn.Module):
    def __init__(self, static_dim: int, hidden: list[int], dropout: float, seq_len: int = SEQ_LEN, channels: int = N_CHANNELS):
        super().__init__()
        self.net = _mlp(static_dim + seq_len * channels + seq_len, hidden, dropout)

    def forward(self, b: Batch) -> torch.Tensor:
        b = sanitize_batch(b)
        flat = b.seq.reshape(b.seq.shape[0], -1)
        return self.net(torch.cat([b.static, flat, b.mask.to(torch.float32)], dim=1)).squeeze(1)


class LSTMModel(nn.Module):
    def __init__(self, static_dim: int, hidden: int, dropout: float, proj: int, head_hidden: int, channels: int = N_CHANNELS):
        super().__init__()
        self.lstm = nn.LSTM(channels, hidden, num_layers=1, batch_first=True, dropout=0.0)
        self.fusion = _Fusion(static_dim, hidden, proj, head_hidden, dropout)

    def forward(self, b: Batch) -> torch.Tensor:
        b = sanitize_batch(b)
        packed = pack_padded_sequence(b.seq, b.lengths_cpu, batch_first=True, enforce_sorted=False)
        _, (h_n, _) = self.lstm(packed)
        return self.fusion(b.static, h_n[-1])


class TransformerModel(nn.Module):
    def __init__(self, static_dim: int, d_model: int, nhead: int, dropout: float, proj: int, head_hidden: int, channels: int = N_CHANNELS, seq_len: int = SEQ_LEN):
        super().__init__()
        self.d_model, self.seq_len = d_model, seq_len
        self.input_proj = nn.Linear(channels, d_model)
        layer = nn.TransformerEncoderLayer(d_model=d_model, nhead=nhead, dim_feedforward=2 * d_model, dropout=dropout, activation="relu", batch_first=True, norm_first=True)
        self.encoder = nn.TransformerEncoder(layer, num_layers=1, norm=nn.LayerNorm(d_model), enable_nested_tensor=False)
        self.fusion = _Fusion(static_dim, d_model, proj, head_hidden, dropout)

    def forward(self, b: Batch) -> torch.Tensor:
        b = sanitize_batch(b)
        x = self.input_proj(b.seq) + sinusoidal_age(b.age, self.d_model)
        x = x * b.mask.unsqueeze(-1).to(x.dtype)
        with sdpa_kernel(SDPBackend.MATH):
            out = self.encoder(x, src_key_padding_mask=~b.mask)
        pooled = (out * last_valid_onehot(b.lengths, self.seq_len).unsqueeze(-1)).sum(dim=1)
        return self.fusion(b.static, pooled)


def build_model(family: str, capacity_spec: Any, static_dim: int, *, dropout: float, proj: int, head_hidden: int) -> nn.Module:
    if family == "mlp_static":
        return MLPStatic(static_dim, list(capacity_spec), dropout)
    if family == "mlp_flat":
        return MLPFlat(static_dim, list(capacity_spec), dropout)
    if family == "lstm":
        return LSTMModel(static_dim, int(capacity_spec["hidden"]), dropout, proj, head_hidden)
    if family == "transformer":
        return TransformerModel(static_dim, int(capacity_spec["d_model"]), int(capacity_spec["nhead"]), dropout, proj, head_hidden)
    raise DLInvalid(f"ho khong biet: {family}")


def n_parameters(model: nn.Module) -> int:
    return int(sum(p.numel() for p in model.parameters()))


def make_batch(static, seq, mask, lengths, age, device: torch.device) -> Batch:
    lengths_cpu = torch.as_tensor(lengths, dtype=torch.int64)
    return Batch(static=torch.as_tensor(static, dtype=torch.float32, device=device), seq=torch.as_tensor(seq, dtype=torch.float32, device=device),
                 mask=torch.as_tensor(mask, dtype=torch.bool, device=device), lengths=lengths_cpu.to(device), lengths_cpu=lengths_cpu,
                 age=torch.as_tensor(age, dtype=torch.float32, device=device))
