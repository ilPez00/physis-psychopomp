"""Symbolic JEPA ranker over EPEC possible worlds, plus a conditional
diffusion scorer over the same latents. Pre-registered in
docs/2026-12-07-PREREG-symbolic-jepa-ranker.md (Claim-J) before any training run.

Design (all pure stdlib, CPU-phase):
  * Context view: identity-free observable-log event features (kind, t, v,
    pos, side). Event `subjects` are never read — the encoding cannot leak
    simulator identity by construction.
  * World view: candidate-world symbolic features (per-match velocity
    residuals/times/sides pooled, swap momentum residuals, counts).
  * JEPA: context encoder -> predictor -> predicted world latent; target
    world encoder is an EMA stop-gradient copy of the online world encoder
    (LocaLeJEPA skill: stop-gradient + EMA scheduler). Anti-collapse via a
    VICReg-style variance/covariance regularizer on predicted latents (the
    symbolic analogue of distribution matching). A hinge ranking term on
    the online world encoder gives that encoder its gradient and directly
    optimises "true world closer than its rivals".
  * Diffusion arm: conditional epsilon-prediction denoiser over frozen
    JEPA world latents given the predicted context latent; candidates are
    scored by mean denoising error under fixed-seed draws.

The oracle is used ONLY to pick the training-target world and the
evaluation key (fixtures.truth_matches + hidden-contact swaps), never as
an encoder input.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .epec import World, consistent_worlds
from .fixtures import _unique_index, truth_matches
from .mlp import MLP, _zeros_like_W, _zeros_like_b, mse, mse_grad

SIDES = ("left", "right", "top", "bottom")
EVENT_KINDS = ("enter_occ", "exit_occ", "wall_bounce", "ball_collide")
EVENT_DIM = 15  # 5 kind flags + t + vx + vy + speed + posx + posy + 4 side
CTX_DIM = 2 * EVENT_DIM + 1  # mean-pool + max-pool + event count
WORLD_DIM = 2 * 16 + 6  # mean+max pool of match tokens + globals


# --------------------------------------------------------------------------
# Symbolic features (identity-free by construction: subjects never read)
# --------------------------------------------------------------------------

def _side_onehot(side) -> List[float]:
    out = [0.0] * 4
    if side in SIDES:
        out[SIDES.index(side)] = 1.0
    return out


def _vec2(v) -> Tuple[float, float]:
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return float(v[0]), float(v[1])
    return 0.0, 0.0


def event_features(ev, horizon: int) -> List[float]:
    horizon = max(1, horizon)
    flags = [1.0 if ev.kind == k else 0.0 for k in EVENT_KINDS]
    flags.append(0.0 if ev.kind in EVENT_KINDS else 1.0)
    vx, vy = _vec2(ev.attrs.get("v"))
    px, py = _vec2(ev.attrs.get("pos"))
    speed = math.hypot(vx, vy)
    return (
        flags
        + [min(1.0, ev.t / horizon), vx / 6.0, vy / 6.0, speed / 6.0, px / 100.0, py / 100.0]
        + _side_onehot(ev.attrs.get("side"))
    )


def _pool(feats: List[List[float]], dim: int) -> List[float]:
    if not feats:
        return [0.0] * (2 * dim)
    mean = [sum(f[i] for f in feats) / len(feats) for i in range(dim)]
    mx = [max(f[i] for f in feats) for i in range(dim)]
    return mean + mx


def log_features(log, horizon: int) -> List[float]:
    """Context vector for an observable log: mean+max pooled event features."""
    feats = [event_features(e, horizon) for e in log]
    return _pool(feats, EVENT_DIM) + [min(len(feats), 50) / 50.0]


def _match_token(ent, ext, horizon: int) -> List[float]:
    evx, evy = _vec2(ent.attrs.get("v"))
    xvx, xvy = _vec2(ext.attrs.get("v"))
    dvx, dvy = xvx - evx, xvy - evy
    return (
        [dvx / 6.0, dvy / 6.0, math.hypot(dvx, dvy) / 6.0,
         (ext.t - ent.t) / max(1, horizon),
         evx / 6.0, evy / 6.0, xvx / 6.0, xvy / 6.0]
        + _side_onehot(ent.attrs.get("side"))
        + _side_onehot(ext.attrs.get("side"))
    )


def world_features(world: World, enters: List, exits: List, horizon: int) -> List[float]:
    """Candidate-world vector from observable events + world structure only."""
    tokens = [_match_token(enters[a], exits[b], horizon) for a, b in world.matches]
    match_of = {a: b for a, b in world.matches}
    mom_res = 0.0
    rel_res = 0.0
    for pa, pb in world.swaps:
        if pa not in match_of or pb not in match_of:
            continue
        ea, eb = _vec2(enters[pa].attrs.get("v")), _vec2(enters[pb].attrs.get("v"))
        xa, xb = _vec2(exits[match_of[pa]].attrs.get("v")), _vec2(exits[match_of[pb]].attrs.get("v"))
        mom_res += math.hypot((ea[0] + eb[0]) - (xa[0] + xb[0]), (ea[1] + eb[1]) - (xa[1] + xb[1])) / 6.0
        rel_res += abs(math.hypot(ea[0] - eb[0], ea[1] - eb[1]) - math.hypot(xa[0] - xb[0], xa[1] - xb[1])) / 6.0
    dv_sum = sum(t[2] for t in tokens)
    globals_ = [
        float(len(world.swaps)),
        1.0 if world.swaps else 0.0,
        float(len(world.unmatched)),
        min(dv_sum, 10.0),
        mom_res,
        rel_res,
    ]
    return _pool(tokens, 16) + globals_


# --------------------------------------------------------------------------
# Episode preparation / oracle truth (evaluation key only)
# --------------------------------------------------------------------------

def _oracle_swaps(ep, obs) -> Tuple[Tuple[int, int], ...]:
    """Hidden-contact enter-pairs (canonical enter indices) from the oracle."""
    canon_enters = [e for e in obs if e.kind == "enter_occ"]
    oracle = ep.oracle_log()
    pairs = set()
    for e in oracle:
        if e.kind != "ball_collide" or e.observable or len(e.subjects) < 2:
            continue
        idx = []
        for ball in e.subjects[:2]:
            times = sorted(
                x.t for x in oracle
                if x.kind == "enter_occ" and x.subjects and x.subjects[0] == ball
            )
            prior = [t for t in times if t <= e.t]
            if not prior:
                raise ValueError("hidden contact before any oracle enter")
            idx.append(_unique_index(canon_enters, prior[-1], "enter"))
        pairs.add(tuple(sorted(idx)))
    return tuple(sorted(pairs))


def true_world(ep) -> Tuple[World, List[World]]:
    """The oracle-true consistent world. Raises ValueError with the reason
    when the episode must be excluded (counted upstream, never guessed)."""
    obs = ep.observable_log()
    worlds = consistent_worlds(obs)
    if not worlds:
        raise ValueError("no consistent worlds")
    truth = truth_matches(ep)  # raises on ambiguous attribution
    cand = [w for w in worlds if w.matches == truth]
    if not cand:
        raise ValueError("true pairing not among consistent worlds")
    if len(cand) == 1:
        return cand[0], worlds
    swaps = _oracle_swaps(ep, obs)
    cand = [w for w in cand if tuple(sorted(tuple(sorted(p)) for p in w.swaps)) == swaps]
    if len(cand) != 1:
        raise ValueError("ambiguous true world: matches and swaps tie")
    return cand[0], worlds


@dataclass
class EpisodeData:
    x_ctx: List[float]
    x_worlds: List[List[float]]
    true_idx: int
    n_worlds: int


def episode_data(ep) -> EpisodeData:
    obs = ep.observable_log()
    horizon = ep.config.steps
    tw, worlds = true_world(ep)
    enters = [e for e in obs.events if e.kind == "enter_occ"]
    exits = [e for e in obs.events if e.kind == "exit_occ"]
    return EpisodeData(
        x_ctx=log_features(obs, horizon),
        x_worlds=[world_features(w, enters, exits, horizon) for w in worlds],
        true_idx=worlds.index(tw),
        n_worlds=len(worlds),
    )


def episode_data_for_log(log, true_matches, horizon: int) -> EpisodeData:
    """EpisodeData for a (possibly deranged) log whose truth is given as
    matches indices — the shuffled-control construction. The default
    swaps are the empty tuple's world chosen by matches alone; when
    several worlds share the matches, the first is the target and the
    ambiguity is part of the destroyed signal (documented in the PREREG)."""
    worlds = consistent_worlds(log)
    if not worlds:
        raise ValueError("no consistent worlds")
    cand = [i for i, w in enumerate(worlds) if w.matches == true_matches]
    if not cand:
        raise ValueError("truth pairing absent after derangement")
    enters = [e for e in log.events if e.kind == "enter_occ"]
    exits = [e for e in log.events if e.kind == "exit_occ"]
    return EpisodeData(
        x_ctx=log_features(log, horizon),
        x_worlds=[world_features(w, enters, exits, horizon) for w in worlds],
        true_idx=cand[0],
        n_worlds=len(worlds),
    )


# --------------------------------------------------------------------------
# Anti-collapse regularizer (variance hinge + covariance), batch level
# --------------------------------------------------------------------------

def var_cov_loss_and_grad(
    zs: List[List[float]], var_w: float = 1.0, cov_w: float = 0.1
) -> Tuple[float, List[List[float]]]:
    """VICReg-style penalty on a batch of predicted latents.

    Returns (loss, grads) with grads shaped like zs. Finite-difference
    checked in tests/test_symbolic_jepa.py.
    """
    n = len(zs)
    d = len(zs[0])
    grads = [[0.0] * d for _ in range(n)]
    if n < 2:
        return 0.0, grads
    means = [sum(z[j] for z in zs) / n for j in range(d)]
    centered = [[z[j] - means[j] for j in range(d)] for z in zs]
    loss = 0.0
    # Variance hinge: relu(1 - std) per dimension.
    for j in range(d):
        var = sum(centered[i][j] ** 2 for i in range(n)) / n
        std = math.sqrt(var)
        if std < 1.0:
            loss += var_w * (1.0 - std) ** 2
            if std > 1e-8:
                coef = var_w * (-2.0) * (1.0 - std) / (n * std)
                for i in range(n):
                    grads[i][j] += coef * centered[i][j]
    # Covariance: off-diagonal squared mass, scaled by var weight of VICReg.
    cov = [
        [sum(centered[i][a] * centered[i][b] for i in range(n)) / n for b in range(d)]
        for a in range(d)
    ]
    off = sum(cov[a][b] ** 2 for a in range(d) for b in range(d) if a != b)
    loss += cov_w * off / d
    if cov_w:
        # d/dZc [ sum_{a!=b} C_ab^2 ] = (4/n) * Zc @ (C with zero diagonal)
        factor = cov_w * 4.0 / (n * d)
        for i in range(n):
            for a in range(d):
                s = 0.0
                for b in range(d):
                    if b != a:
                        s += centered[i][b] * cov[b][a]
                grads[i][a] += factor * s
    return loss, grads


# --------------------------------------------------------------------------
# JEPA model + trainer
# --------------------------------------------------------------------------

def _add_grads(acc_W, acc_b, gW, gb, scale: float = 1.0) -> None:
    for li in range(len(acc_W)):
        for o in range(len(acc_W[li])):
            arow, grow = acc_W[li][o], gW[li][o]
            for i in range(len(arow)):
                arow[i] += scale * grow[i]
        for o in range(len(acc_b[li])):
            acc_b[li][o] += scale * gb[li][o]


def _zero_grads(net: MLP):
    return _zeros_like_W(net.W), _zeros_like_b(net.b)


class SymbolicJEPA:
    def __init__(self, seed: int = 0, hidden: int = 32, z_dim: int = 16, tau: float = 0.995):
        self.z_dim = z_dim
        self.tau = tau
        self.enc_ctx = MLP([CTX_DIM, hidden, z_dim], seed=seed)
        self.enc_world = MLP([WORLD_DIM, hidden, z_dim], seed=seed + 1000)
        self.tgt_world = MLP([WORLD_DIM, hidden, z_dim], seed=seed + 2000)
        self.tgt_world.copy_from(self.enc_world)
        self.pred = MLP([z_dim, hidden, z_dim], seed=seed + 3000)

    def predict_ctx(self, x_ctx: Sequence[float]) -> List[float]:
        return self.pred.forward(self.enc_ctx.forward(x_ctx))

    def target_world_z(self, x_world: Sequence[float]) -> List[float]:
        return self.tgt_world.forward(x_world)

    def costs(self, data: EpisodeData) -> List[float]:
        """Per-world JEPA cost (lower = more plausible)."""
        zp = self.predict_ctx(data.x_ctx)
        return [mse(zp, self.target_world_z(xw)) for xw in data.x_worlds]

    def snapshot(self) -> Dict[str, MLP]:
        out = {}
        for name in ("enc_ctx", "enc_world", "tgt_world", "pred"):
            net = MLP(getattr(self, name).sizes, seed=0)
            net.copy_from(getattr(self, name))
            out[name] = net
        return out

    def restore(self, snap: Dict[str, MLP]) -> None:
        for name, net in snap.items():
            getattr(self, name).copy_from(net)


def _episode_grads(
    model: SymbolicJEPA,
    data: EpisodeData,
    dz_reg: List[float],
    g_ctx,
    g_world,
    g_pred,
    margin: float = 0.5,
    hinge_w: float = 1.0,
) -> Tuple[float, float]:
    """Accumulate one episode's gradients. Returns (mse_loss, hinge_loss)."""
    enc_ctx, enc_world, pred = model.enc_ctx, model.enc_world, model.pred
    z_ctx = enc_ctx.forward(data.x_ctx)
    z_pred = pred.forward(z_ctx)
    x_true = data.x_worlds[data.true_idx]
    z_tgt = model.tgt_world.forward(x_true)  # stop-gradient target view

    # Online world embeddings (re-forward before each backward: the MLP
    # caches exactly one forward pass).
    z_pos = enc_world.forward(x_true)
    neg_x = [xw for i, xw in enumerate(data.x_worlds) if i != data.true_idx]
    z_negs = [enc_world.forward(xw) for xw in neg_x]

    dz_pred = mse_grad(z_pred, z_tgt)
    for j in range(len(dz_pred)):
        dz_pred[j] += dz_reg[j]
    mse_loss = mse(z_pred, z_tgt)
    hinge_loss = 0.0
    d_pos = mse(z_pred, z_pos)
    dz_pos = [0.0] * model.z_dim
    dz_negs = [[0.0] * model.z_dim for _ in z_negs]
    zd = model.z_dim
    for k, z_neg in enumerate(z_negs):
        viol = d_pos - mse(z_pred, z_neg) + margin
        if viol > 0:
            hinge_loss += viol
            for j in range(zd):
                dz_pred[j] += hinge_w * (2.0 * (z_pred[j] - z_pos[j]) - 2.0 * (z_pred[j] - z_neg[j])) / zd
                dz_pos[j] -= hinge_w * 2.0 * (z_pred[j] - z_pos[j]) / zd
                dz_negs[k][j] += hinge_w * 2.0 * (z_pred[j] - z_neg[j]) / zd
    if z_negs:
        hinge_loss /= len(z_negs)

    gW, gb, dz_ctx = pred.backward(dz_pred)
    _add_grads(g_pred[0], g_pred[1], gW, gb)
    gW, gb, _ = enc_ctx.backward(dz_ctx)
    _add_grads(g_ctx[0], g_ctx[1], gW, gb)

    enc_world.forward(x_true)
    gW, gb, _ = enc_world.backward(dz_pos)
    _add_grads(g_world[0], g_world[1], gW, gb)
    for xw, dz in zip(neg_x, dz_negs):
        if any(v != 0.0 for v in dz):
            enc_world.forward(xw)
            gW, gb, _ = enc_world.backward(dz)
            _add_grads(g_world[0], g_world[1], gW, gb)
    return mse_loss, hinge_loss


def rank_worlds(costs: Sequence[float]) -> List[int]:
    return sorted(range(len(costs)), key=lambda i: (costs[i], i))


def evaluate(costs_per_episode: List[Tuple[List[float], int]]) -> Dict:
    top1 = 0
    mrr = 0.0
    chance = 0.0
    n = 0
    for costs, true_idx in costs_per_episode:
        order = rank_worlds(costs)
        rank = order.index(true_idx) + 1
        top1 += int(rank == 1)
        mrr += 1.0 / rank
        chance += 1.0 / len(costs)
        n += 1
    if n == 0:
        return {"top1": 0.0, "mrr": 0.0, "chance": 0.0, "n": 0}
    return {"top1": top1 / n, "mrr": mrr / n, "chance": chance / n, "n": n}


def train_jepa(
    train: List[EpisodeData],
    val: List[EpisodeData],
    epochs: int = 150,
    seed: int = 0,
    lr: float = 3e-3,
    hidden: int = 32,
    z_dim: int = 16,
    tau: float = 0.995,
    check_every: int = 25,
) -> Tuple[SymbolicJEPA, List[Dict]]:
    """Train with the pre-registered validation-MRR checkpoint rule."""
    if not train:
        raise ValueError("train_jepa: empty training split (all episodes excluded?)")
    model = SymbolicJEPA(seed=seed, hidden=hidden, z_dim=z_dim, tau=tau)
    history: List[Dict] = []
    best_mrr = -1.0
    best_snap: Optional[Dict[str, MLP]] = None
    n_train = max(1, len(train))
    for epoch in range(1, epochs + 1):
        # Phase A: predicted latents for the batch regularizer gradient.
        z_preds = [model.predict_ctx(d.x_ctx) for d in train]
        _, reg_grads = var_cov_loss_and_grad(z_preds)
        g_ctx = _zero_grads(model.enc_ctx)
        g_world = _zero_grads(model.enc_world)
        g_pred = _zero_grads(model.pred)
        tot_mse = tot_hinge = 0.0
        for d, dz_reg in zip(train, reg_grads):
            lm, lh = _episode_grads(model, d, dz_reg, g_ctx, g_world, g_pred)
            tot_mse += lm
            tot_hinge += lh
        for net, g in ((model.enc_ctx, g_ctx), (model.enc_world, g_world), (model.pred, g_pred)):
            scaled_W = [[[v / n_train for v in row] for row in layer] for layer in g[0]]
            scaled_b = [[v / n_train for v in layer] for layer in g[1]]
            net.step((scaled_W, scaled_b), lr=lr)
        model.tgt_world.ema_update(model.enc_world, tau)
        if epoch % check_every == 0 or epoch == epochs:
            ev = evaluate([(model.costs(d), d.true_idx) for d in val]) if val else {"mrr": 0.0}
            history.append({"epoch": epoch, "mse": tot_mse / n_train,
                            "hinge": tot_hinge / n_train, "val_mrr": ev.get("mrr", 0.0),
                            "val_top1": ev.get("top1", 0.0)})
            if ev.get("mrr", 0.0) > best_mrr:
                best_mrr = ev["mrr"]
                best_snap = model.snapshot()
    if best_snap is not None:
        model.restore(best_snap)
    return model, history


# --------------------------------------------------------------------------
# Conditional diffusion scorer over frozen JEPA latents
# --------------------------------------------------------------------------

def _beta_schedule(T: int) -> List[float]:
    lo, hi = 1e-4, 0.02
    return [lo + (hi - lo) * i / max(1, T - 1) for i in range(T)]


def _time_embedding(t: int, T: int, dim: int = 8) -> List[float]:
    out = []
    for k in range(dim // 2):
        ang = 2.0 * math.pi * (k + 1) * t / max(1, T)
        out += [math.sin(ang), math.cos(ang)]
    return out


class DiffusionScorer:
    def __init__(self, z_dim: int, seed: int = 0, T: int = 50, hidden: int = 48):
        self.z_dim = z_dim
        self.T = T
        betas = _beta_schedule(T)
        self.alphas_bar: List[float] = []
        acc = 1.0
        for b in betas:
            acc *= 1.0 - b
            self.alphas_bar.append(acc)
        self.net = MLP([z_dim + 8 + z_dim, hidden, hidden, z_dim], seed=seed + 7000)

    def _noisy(self, z, t: int, eps: List[float]) -> List[float]:
        ab = self.alphas_bar[t]
        sa, sb = math.sqrt(ab), math.sqrt(1.0 - ab)
        return [sa * v + sb * e for v, e in zip(z, eps)]

    def train(self, pairs: List[Tuple[List[float], List[float]]], epochs: int = 120,
              lr: float = 3e-3, seed: int = 0) -> None:
        rng = random.Random(seed)
        n = max(1, len(pairs))
        for _epoch in range(epochs):
            gW, gb = _zero_grads(self.net)
            for z_world, z_ctx in pairs:
                t = rng.randrange(self.T)
                eps = [rng.gauss(0.0, 1.0) for _ in range(self.z_dim)]
                x_t = self._noisy(z_world, t, eps)
                inp = x_t + _time_embedding(t, self.T) + list(z_ctx)
                pred = self.net.forward(inp)
                gW1, gb1, _ = self.net.backward(mse_grad(pred, eps))
                _add_grads(gW, gb, gW1, gb1)
            scaled_W = [[[v / n for v in row] for row in layer] for layer in gW]
            scaled_b = [[v / n for v in layer] for layer in gb]
            self.net.step((scaled_W, scaled_b), lr=lr)

    def score(self, z_world: Sequence[float], z_ctx: Sequence[float],
              seed: int = 999, draws: int = 8) -> float:
        """Mean denoising error under fixed-seed (t, eps) draws (lower =
        more plausible). Same seed for every candidate: comparable draws."""
        rng = random.Random(seed)
        total = 0.0
        for _ in range(draws):
            t = rng.randrange(self.T)
            eps = [rng.gauss(0.0, 1.0) for _ in range(self.z_dim)]
            x_t = self._noisy(list(z_world), t, eps)
            inp = x_t + _time_embedding(t, self.T) + list(z_ctx)
            total += mse(self.net.forward(inp), eps)
        return total / draws
