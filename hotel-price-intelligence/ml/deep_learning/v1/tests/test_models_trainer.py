"""T6, T10, T12, T13, T14, T15, T24, T25, T31, T36, T37, T38: mo hinh, mask, tat dinh CPU, huan luyen."""
from __future__ import annotations

import numpy as np
import pytest
import torch
from torch import nn

from dl_training import models as M
from dl_training import trainer as T
from dl_training.artifact import load_weights, model_shapes, save_weights
from dl_training.common import DLFailed, DLInvalid, sha256_file
from dl_training.config import load_config

CAPS = {"mlp_static": [64, 32], "mlp_flat": [64, 32], "lstm": {"hidden": 32}, "transformer": {"d_model": 32, "nhead": 2}}
CPU = torch.device("cpu")


def data(n=96, static_dim=80, seed=0, lengths=None):
    rng = np.random.default_rng(seed)
    lengths = rng.integers(1, 15, n) if lengths is None else np.asarray(lengths)
    mask = np.arange(14)[None, :] < lengths[:, None]
    seq = (rng.normal(size=(n, 14, 8)) * mask[:, :, None]).astype(np.float32)
    static = rng.normal(size=(n, static_dim)).astype(np.float32)
    age = (rng.integers(0, 30, (n, 14)) * mask).astype(np.float32)
    z = (0.3 * static[:, 0] + 0.2 * seq[np.arange(n), lengths - 1, 0]).astype(np.float64)
    return T.DataArrays(static, seq, mask, lengths.astype(np.int64), age, z)


def build(family, dropout=0.1):
    torch.manual_seed(1)
    return M.build_model(family, CAPS[family], 80, dropout=dropout, proj=64, head_hidden=64)


def batch_of(d, sl=slice(None)):
    return M.make_batch(d.static[sl], d.seq[sl], d.mask[sl], d.lengths[sl], d.age[sl], CPU)


@pytest.mark.parametrize("family", ["lstm", "transformer"])
def test_T4_T6_pad_poison_invariance_forward_and_gradient_no_all_mask(family):
    d = data(32)
    m = build(family, dropout=0.0).eval()
    d2 = T.DataArrays(d.static, d.seq.copy(), d.mask, d.lengths, d.age.copy(), d.z)
    d2.seq[~d2.mask] = 1e3
    d2.age[~d2.mask] = 777.0
    b1, b2 = batch_of(d), batch_of(d2)
    assert torch.equal(m(b1), m(b2))
    # gradient theo tham so cung khong phu thuoc gia tri dem
    def grads(b):
        m.zero_grad()
        m(b).abs().sum().backward()
        return [p.grad.clone() for p in m.parameters() if p.grad is not None]
    for g1, g2 in zip(grads(b1), grads(b2)):
        assert torch.allclose(g1, g2, atol=1e-6)
    # length 1 va length 14, khong all-mask (khong NaN)
    for lengths in (np.ones(8, int), np.full(8, 14)):
        dd = data(8, lengths=lengths)
        out = m(batch_of(dd))
        assert torch.isfinite(out).all()


def test_T24_mlp_flat_reads_same_tokens_and_mask_as_sequence_models():
    d = data(16)
    m = build("mlp_flat", dropout=0.0).eval()
    b = batch_of(d)
    base = m(b)
    d2 = T.DataArrays(d.static, d.seq.copy(), d.mask, d.lengths, d.age, d.z)
    d2.seq[d.mask] += 0.5                                 # doi token hop le -> dau ra doi
    assert not torch.equal(base, m(batch_of(d2)))
    d3 = T.DataArrays(d.static, d.seq, d.mask.copy(), d.lengths, d.age, d.z)
    d3.mask[0, 0] = not d3.mask[0, 0]
    assert not torch.equal(base, m(batch_of(d3)))         # mask la dau vao cua MLP-flat
    assert m.net[0].in_features == 80 + 14 * 8 + 14


def test_T31_dropout_placement_active_in_train_off_in_eval():
    for family in ("mlp_static", "mlp_flat", "lstm", "transformer"):
        m = build(family)
        drops = [mod for mod in m.modules() if isinstance(mod, nn.Dropout)]
        assert drops and all(abs(x.p - 0.1) < 1e-12 for x in drops)
        d = batch_of(data(64))
        m.train()
        a, b = m(d), m(d)
        assert not torch.equal(a, b)                       # dropout bat o train
        m.eval()
        assert torch.equal(m(d), m(d))                     # tat o eval
    lstm = build("lstm")
    assert lstm.lstm.dropout == 0.0 and lstm.lstm.num_layers == 1 and not lstm.lstm.bidirectional
    assert sum(isinstance(x, nn.Dropout) for x in lstm.modules()) >= 3                       # static-projection, sau tom tat, head


def test_T36_cpu_strict_inventory_forward_backward_reload():
    assert torch.are_deterministic_algorithms_enabled() and not torch.is_deterministic_algorithms_warn_only_enabled()
    d = batch_of(data(48))
    for family, ops in M.OPERATOR_INVENTORY.items():
        assert ops
        m = build(family)
        m.train()
        loss = m(d).abs().mean()
        loss.backward()                                    # khong RuntimeError duoi strict
        assert all(torch.isfinite(p.grad).all() for p in m.parameters() if p.grad is not None)
        m.eval()
        with torch.no_grad():
            o = m(d)
        r = build(family)
        r.load_state_dict({k: v.clone() for k, v in m.state_dict().items()})
        r.eval()
        with torch.no_grad():
            assert torch.equal(o, r(d))


def test_T37_transformer_forward_runs_under_sdpa_math(monkeypatch):
    seen = []
    real = M.sdpa_kernel

    class Recorder:
        def __init__(self, backend):
            seen.append(backend)
            self.cm = real(backend)

        def __enter__(self):
            return self.cm.__enter__()

        def __exit__(self, *a):
            return self.cm.__exit__(*a)

    monkeypatch.setattr(M, "sdpa_kernel", Recorder)
    m = build("transformer").eval()
    with torch.no_grad():
        m(batch_of(data(8)))
    assert seen == [M.SDPBackend.MATH]


def test_T38_mask_sum_pooling_equals_gather_values_and_gradients():
    torch.manual_seed(0)
    out = torch.randn(6, 14, 8, requires_grad=True)
    lengths = torch.tensor([1, 14, 5, 3, 14, 2])
    onehot = M.last_valid_onehot(lengths, 14)
    pooled = (out * onehot.unsqueeze(-1)).sum(1)
    gathered = out[torch.arange(6), lengths - 1]
    assert torch.equal(pooled, gathered)
    g1, = torch.autograd.grad(pooled.pow(2).sum(), out, retain_graph=True)
    g2, = torch.autograd.grad(gathered.pow(2).sum(), out)
    assert torch.equal(g1, g2)


def test_sinusoidal_age_formula_and_even_d_model():
    age = torch.tensor([[0.0, 3.0]])
    pe = M.sinusoidal_age(age, 4)
    assert pe.shape == (1, 2, 4)
    freq0, freq1 = 1.0, 10000 ** (2 / 4)
    assert pe[0, 1, 0].item() == pytest.approx(np.sin(3.0 / freq0), abs=1e-6) and pe[0, 1, 1].item() == pytest.approx(np.cos(3.0 / freq0), abs=1e-6)
    assert pe[0, 1, 2].item() == pytest.approx(np.sin(3.0 / freq1), abs=1e-6) and pe[0, 0, 0].item() == 0.0
    with pytest.raises(DLInvalid):
        M.sinusoidal_age(age, 5)


@pytest.mark.parametrize("family", ["mlp_static", "lstm", "transformer"])
def test_T14_cpu_repeat_bit_exact_and_loss_decreases(family):
    cfg = load_config()
    d = data(256)
    kw = dict(epochs=4, seed=3, training={**cfg["training"], "batch_size": 64}, proj=64, head_hidden=64, loss="l1_z", device=CPU)
    a = T.fit_predict(family, CAPS[family], 80, d, d, **kw)
    b = T.fit_predict(family, CAPS[family], 80, d, d, **kw)
    assert np.array_equal(a.z_score, b.z_score)
    assert all(torch.equal(a.state_dict[k], b.state_dict[k]) for k in a.state_dict)
    assert a.train_loss[-1] < a.train_loss[0]
    c = T.fit_predict(family, CAPS[family], 80, d, d, **{**kw, "seed": 4})
    assert not np.array_equal(a.z_score, c.z_score)


def test_T10_last_batch_not_dropped():
    cfg = load_config()
    d = data(130)                                              # 130 = 2*64 + 2
    res = T.fit_predict("mlp_static", CAPS["mlp_static"], 80, d, d, epochs=1, seed=1, training={**cfg["training"], "batch_size": 64}, proj=64, head_hidden=64, loss="l1_z", device=CPU)
    assert res.diagnostics["batches_per_epoch"] == 3 and len(res.z_score) == 130
    seen = []
    orig = T.Batch

    def spy(**kw):
        seen.append(len(kw["static"]))
        return orig(**kw)
    import unittest.mock as mock
    with mock.patch.object(T, "Batch", side_effect=lambda **kw: spy(**kw)):
        T.fit_predict("mlp_static", CAPS["mlp_static"], 80, d, None, epochs=1, seed=1, training={**cfg["training"], "batch_size": 64}, proj=64, head_hidden=64, loss="l1_z", device=CPU)
    assert sorted(seen) == [2, 64, 64] and sum(seen) == 130


def test_T12_nonfinite_target_loss_and_prices_fail_closed():
    cfg = load_config()
    d = data(64)
    bad = T.DataArrays(d.static, d.seq, d.mask, d.lengths, d.age, d.z.copy())
    bad.z[0] = np.nan
    with pytest.raises(DLInvalid):
        T.fit_predict("mlp_static", CAPS["mlp_static"], 80, bad, None, epochs=1, seed=1, training=cfg["training"], proj=64, head_hidden=64, loss="l1_z", device=CPU)
    inf_static = T.DataArrays(d.static.copy(), d.seq, d.mask, d.lengths, d.age, d.z)
    inf_static.static[0, 0] = np.inf
    with pytest.raises(DLFailed):
        T.fit_predict("mlp_static", CAPS["mlp_static"], 80, inf_static, None, epochs=1, seed=1, training=cfg["training"], proj=64, head_hidden=64, loss="l1_z", device=CPU)
    with pytest.raises(DLInvalid):
        T.price_from_z(np.array([1000.0, 1000.0]), np.array([0.1, np.nan]))
    with pytest.raises(DLInvalid):
        T.price_from_z(np.array([1000.0]), np.array([800.0]))                  # exp tran so
    with pytest.raises(DLInvalid):
        T.price_from_z(np.array([0.0]), np.array([0.1]))
    with pytest.raises(DLInvalid):
        T.price_from_z(np.array([1000.0]), np.array([0.1, 0.2]))
    assert T.price_from_z(np.array([1000.0]), np.array([0.0]))[0] == 1000.0


def test_T13_ensemble_is_mean_of_prices_not_exp_of_mean_z():
    from dl_training.pipeline import ensemble_price
    cur = np.array([100.0])
    z = [np.log(0.8), np.log(1.0), np.log(1.2)]
    prices = {s: T.price_from_z(cur, np.array([zz])) for s, zz in zip((1, 2, 3), z)}
    ens = ensemble_price(prices)
    assert ens[0] == pytest.approx(100.0) and ens[0] != pytest.approx(100.0 * np.exp(np.mean(z)))
    # vi du MAE cua GPT: gia that 100, ba seed 80/100/120 => ensemble MAE 0, mean individual MAE 13,33
    e = ensemble_price({1: np.array([80.0]), 2: np.array([100.0]), 3: np.array([120.0])})
    assert abs(e[0] - 100.0) == 0.0 and np.mean([20.0, 0.0, 20.0]) == pytest.approx(13.333, abs=1e-3)


def test_T15_state_dict_save_load_parity_and_hash_before_load(tmp_path):
    m = build("lstm").eval()
    d = batch_of(data(8))
    with torch.no_grad():
        o = m(d)
    sha = save_weights(tmp_path / "w.pt", m.state_dict())
    state = load_weights(tmp_path / "w.pt", sha, expected_shapes=model_shapes(m))
    r = build("lstm")
    r.load_state_dict(state)
    r.eval()
    with torch.no_grad():
        assert torch.equal(o, r(d))
    with pytest.raises(DLInvalid):
        load_weights(tmp_path / "w.pt", "0" * 64)
    # tep bi sua -> bam khong khop
    (tmp_path / "w.pt").write_bytes((tmp_path / "w.pt").read_bytes() + b"x")
    with pytest.raises(DLInvalid):
        load_weights(tmp_path / "w.pt", sha)


def test_load_weights_rejects_non_tensor_nan_wrong_shape_and_keys(tmp_path):
    m = build("mlp_static")
    sd = {k: v.clone() for k, v in m.state_dict().items()}
    key = next(iter(sd))
    bad = {**sd, key: torch.full_like(sd[key], float("nan"))}
    torch.save(bad, tmp_path / "nan.pt")
    with pytest.raises(DLInvalid):
        load_weights(tmp_path / "nan.pt", sha256_file(tmp_path / "nan.pt"))
    torch.save({**sd, key: sd[key][:1]}, tmp_path / "shape.pt")
    with pytest.raises(DLInvalid):
        load_weights(tmp_path / "shape.pt", sha256_file(tmp_path / "shape.pt"), expected_shapes=model_shapes(m))
    torch.save({k: v for k, v in list(sd.items())[:-1]}, tmp_path / "keys.pt")
    with pytest.raises(DLInvalid):
        load_weights(tmp_path / "keys.pt", sha256_file(tmp_path / "keys.pt"), expected_shapes=model_shapes(m))
    torch.save({"a": [1, 2, 3]}, tmp_path / "list.pt")
    with pytest.raises(DLInvalid):
        load_weights(tmp_path / "list.pt", sha256_file(tmp_path / "list.pt"))
    torch.save(m, tmp_path / "obj.pt")                                                            # pickle ca lop: weights_only=True tu choi
    with pytest.raises(Exception):
        load_weights(tmp_path / "obj.pt", sha256_file(tmp_path / "obj.pt"))


def test_T25_cosine_schedule_same_trajectory_for_same_epochs():
    cfg = load_config()
    lr, eta = cfg["training"]["lr"], cfg["training"]["eta_min"]
    # lich cua candidate epochs=E la ham cua E (CV va refit CUNG epochs => cung quy dao)
    for E in (30, 60):
        t1 = [T.cosine_lr(e, E, lr, eta) for e in range(E)]
        t2 = [T.cosine_lr(e, E, lr, eta) for e in range(E)]
        assert t1 == t2 and t1[0] == pytest.approx(lr) and t1[-1] > eta
    assert [T.cosine_lr(e, 30, lr, eta) for e in range(5)] != [T.cosine_lr(e, 60, lr, eta) for e in range(5)]
    # khop voi CosineAnnealingLR that cua torch
    p = nn.Linear(2, 1)
    opt = torch.optim.AdamW(p.parameters(), lr=lr)
    sch = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=30, eta_min=eta)
    real = []
    for _ in range(30):
        real.append(opt.param_groups[0]["lr"])
        opt.step()
        sch.step()
    assert real == pytest.approx([T.cosine_lr(e, 30, lr, eta) for e in range(30)], rel=1e-9)
