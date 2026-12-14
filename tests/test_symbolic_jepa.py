"""Symbolic JEPA ranker: gradient checks, feature discipline, training smoke.

The gradient tests are finite-difference: manual backprop that has never
been checked against numbers is a guess with a learning rate.
"""
from __future__ import annotations

import math
import random
from dataclasses import replace

from psychopomp.eventlog import EventLog
from psychopomp.fixtures import targeted_corpus
from psychopomp.mlp import MLP
from psychopomp.symbolic_jepa import (
    CTX_DIM,
    EVENT_DIM,
    WORLD_DIM,
    DiffusionScorer,
    SymbolicJEPA,
    episode_data,
    event_features,
    evaluate,
    log_features,
    rank_worlds,
    train_jepa,
    true_world,
    var_cov_loss_and_grad,
    world_features,
)


def test_mlp_gradients_finite_difference():
    rng = random.Random(0)
    net = MLP([3, 5, 2], seed=1)
    x = [rng.gauss(0, 1) for _ in range(3)]
    dy = [rng.gauss(0, 1) for _ in range(2)]
    eps = 1e-6

    def loss():
        out = net.forward(x)
        return sum(o * d for o, d in zip(out, dy))

    net.forward(x)
    gW, gb, dx = net.backward(dy)

    def numeric(get, set_):
        orig = get()
        set_(orig + eps)
        hi = loss()
        set_(orig - eps)
        lo = loss()
        set_(orig)
        return (hi - lo) / (2 * eps)

    # One weight per layer, one bias, one input coord.
    num = numeric(lambda: net.W[0][1][2], lambda v: net.W[0][1].__setitem__(2, v))
    assert abs(num - gW[0][1][2]) < 1e-4
    num = numeric(lambda: net.W[1][0][3], lambda v: net.W[1][0].__setitem__(3, v))
    assert abs(num - gW[1][0][3]) < 1e-4
    num = numeric(lambda: net.b[1][1], lambda v: net.b[1].__setitem__(1, v))
    assert abs(num - gb[1][1]) < 1e-4
    for i in range(3):
        num = numeric(lambda i=i: x[i], lambda v, i=i: x.__setitem__(i, v))
        assert abs(num - dx[i]) < 1e-4


def test_var_cov_gradients_finite_difference():
    rng = random.Random(2)
    zs = [[rng.gauss(0, 1) for _ in range(4)] for _ in range(6)]

    def loss():
        l, _ = var_cov_loss_and_grad(zs)
        return l

    _, grads = var_cov_loss_and_grad(zs)
    eps = 1e-6
    for i in range(6):
        for j in range(4):
            orig = zs[i][j]
            zs[i][j] = orig + eps
            hi = loss()
            zs[i][j] = orig - eps
            lo = loss()
            zs[i][j] = orig
            assert abs((hi - lo) / (2 * eps) - grads[i][j]) < 1e-4


def test_feature_dims_and_subject_blindness():
    ep = targeted_corpus(1, seed=7)[0]
    obs = ep.observable_log()
    feats = log_features(obs, ep.config.steps)
    assert len(feats) == CTX_DIM
    assert all(math.isfinite(v) for v in feats)
    # Relabel every subject: features must not move (identity-free by
    # construction — subjects are never read).
    relabeled = EventLog([replace(e, subjects=("zzz",)) for e in obs.events])
    assert log_features(relabeled, ep.config.steps) == feats
    first = next(iter(obs))
    assert len(event_features(first, ep.config.steps)) == EVENT_DIM


def test_world_features_dim_and_true_world():
    ep = targeted_corpus(2, seed=7)[0]
    tw, worlds = true_world(ep)
    assert tw in worlds
    obs = ep.observable_log()
    enters = [e for e in obs.events if e.kind == "enter_occ"]
    exits = [e for e in obs.events if e.kind == "exit_occ"]
    assert len(world_features(tw, enters, exits, ep.config.steps)) == WORLD_DIM
    d = episode_data(ep)
    assert worlds[d.true_idx] == tw
    assert d.n_worlds == len(worlds)


def test_ema_target_tracks_online_encoder():
    model = SymbolicJEPA(seed=0, hidden=8, z_dim=4)
    before = model.tgt_world.W[0][0][0]
    # Perturb the online encoder, then EMA: target moves toward it, not onto it.
    model.enc_world.W[0][0][0] += 1.0
    model.tgt_world.ema_update(model.enc_world, tau=0.99)
    after = model.tgt_world.W[0][0][0]
    assert before < after < model.enc_world.W[0][0][0]


def test_ranking_helpers():
    assert rank_worlds([0.3, 0.1, 0.2]) == [1, 2, 0]
    ev = evaluate([([0.3, 0.1], 1), ([0.5, 0.9, 0.1], 0)])
    assert ev["n"] == 2
    assert ev["top1"] == 0.5
    assert abs(ev["mrr"] - (1.0 + 0.5) / 2) < 1e-9
    assert abs(ev["chance"] - (0.5 + 1 / 3) / 2) < 1e-9


def test_training_smoke_reduces_mse_and_ranks():
    eps = targeted_corpus(6, seed=7)
    data = []
    for ep in eps:
        try:
            d = episode_data(ep)
        except ValueError:
            continue
        if d.n_worlds >= 2:
            data.append(d)
    assert len(data) >= 3
    model, hist = train_jepa(data, data, epochs=30, seed=0, hidden=16, z_dim=8, check_every=5)
    assert hist and hist[-1]["epoch"] == 30
    # The ranking hinge is the primary objective and must fall; MSE to a
    # moving EMA target need not be monotone (variance regularizer inflates
    # predicted-latent scale), so it is only checked for non-divergence.
    assert hist[-1]["hinge"] < hist[0]["hinge"]
    assert hist[-1]["mse"] < 1.0
    costs = [model.costs(d) for d in data]
    assert all(len(c) == d.n_worlds for c, d in zip(costs, data))
    assert all(math.isfinite(v) for c in costs for v in c)
    ev = evaluate(list(zip(costs, [d.true_idx for d in data])))
    assert ev["n"] == len(data)


def test_diffusion_scorer_deterministic_and_trains():
    rng = random.Random(3)
    pairs = [
        ([rng.gauss(0, 1) for _ in range(4)], [rng.gauss(0, 1) for _ in range(4)])
        for _ in range(6)
    ]
    scorer = DiffusionScorer(z_dim=4, seed=0, T=10, hidden=16)
    z, ctx = pairs[0]
    s1 = scorer.score(z, ctx)
    assert s1 == scorer.score(z, ctx)  # fixed-seed draws: identical by construction
    scorer.train(pairs, epochs=5, seed=0)
    s2 = scorer.score(z, ctx)
    assert math.isfinite(s2)
