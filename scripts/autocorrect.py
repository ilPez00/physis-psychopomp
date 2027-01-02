#!/usr/bin/env python3
"""P-JEPA bounded experiment: rank admissible graph repairs under corruption.

Symbolic side (here: type-compatibility oracle from the generator family, as a
stand-in for Physis constraints) enumerates a candidate pool. Learned arms only
rank the pool. A shuffled-target arm must stay near chance; if it does not,
supervision is leaking and no positive claim stands.

Split is by generator family (whole worlds), never by overlapping subgraphs.
Metrics: pool recall, top-1, top-5, MRR of the true removed edge.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import random
import time
from collections import Counter, defaultdict
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

NTYPE, NREL, POOL = 6, 8, 50


def gen_family(rng):
    # compat[src_type][rel][dst_type]
    return [[[rng.random() < 0.32 for _ in range(NTYPE)] for _ in range(NREL)] for _ in range(NTYPE)]


def gen_world(rng, compat, n=48, nedges=90, motif_p=0.35):
    types = [rng.randrange(NTYPE) for _ in range(n)]
    edges = set()
    nbrs = defaultdict(set)
    tries = 0
    while len(edges) < nedges and tries < 4000:
        tries += 1
        r = rng.randrange(NREL)
        u = rng.randrange(n)
        v = rng.randrange(n)
        if motif_p and rng.random() < motif_p and nbrs[u]:
            pool = [w for x in nbrs[u] for w in nbrs[x] if w != u]
            if pool:
                v = rng.choice(pool)
        if u == v or (u, r, v) in edges or not compat[types[u]][r][types[v]]:
            continue
        edges.add((u, r, v))
        nbrs[u].add(v)
        nbrs[v].add(u)
    return types, edges


def corrupt(rng, types, edges, compat, force=False):
    target = rng.choice(sorted(edges))
    observed = edges - {target}
    u, r, v = target
    cand = [(a, rr, b) for rr in [r] for a in range(len(types)) for b in range(len(types))
            if a != b and (a, rr, b) not in observed and compat[types[a]][rr][types[b]]]
    rng.shuffle(cand)
    pool = cand[:POOL]
    was_present = target in pool
    if force and not was_present and pool:
        pool[rng.randrange(len(pool))] = target
    return target, observed, pool, was_present


def pair_features(types, observed):
    n = len(types)
    nbrs = [set() for _ in range(n)]
    deg = [[0.0] * 4 for _ in range(n)]
    for a, _, b in observed:
        nbrs[a].add(b)
        nbrs[b].add(a)
        deg[a][0] += 1
        deg[b][1] += 1
        deg[a][2] += 1
        deg[b][2] += 1
    for i in range(n):
        deg[i][3] = math.log1p(deg[i][2])
    return nbrs, deg


def rank_of(scores, idx):
    if idx < 0:
        return POOL + 1
    s = scores[idx]
    return 1 + sum(1 for j, x in enumerate(scores) if x > s or (x == s and j < idx))


def metrics(ranks, present):
    n = len(ranks)
    p = sum(present)
    pr = [r for r, ok in zip(ranks, present) if ok]
    return {
        "pool_recall": round(p / n, 4) if n else 0.0,
        "top1": round(sum(r == 1 for r in ranks) / n, 4) if n else 0.0,
        "top5": round(sum(r <= 5 for r in ranks) / n, 4) if n else 0.0,
        "mrr": round(sum(1.0 / r for r in ranks) / n, 4) if n else 0.0,
        "top1_present": round(sum(r == 1 for r in pr) / p, 4) if p else 0.0,
        "mrr_present": round(sum(1.0 / r for r in pr) / p, 4) if p else 0.0,
        "n": n,
        "n_present": p,
    }


class RelGNN(nn.Module):
    def __init__(self, d=64, layers=3):
        super().__init__()
        self.d = d
        self.type_emb = nn.Embedding(NTYPE, d)
        self.rel_emb = nn.Embedding(NREL, d)
        self.deg_proj = nn.Linear(4, d)
        self.ws = nn.ModuleList([nn.Linear(d, d) for _ in range(layers)])
        self.wr = nn.ModuleList([nn.Linear(d, d) for _ in range(layers)])
        self.norms = nn.ModuleList([nn.LayerNorm(d) for _ in range(layers)])

    def forward(self, types, deg, edges):
        h = self.type_emb(types) + self.deg_proj(deg)
        if not edges:
            return h
        src = torch.tensor([e[0] for e in edges], dtype=torch.long)
        dst = torch.tensor([e[2] for e in edges], dtype=torch.long)
        rel = torch.tensor([e[1] for e in edges], dtype=torch.long)
        both_src = torch.cat([src, dst])
        both_dst = torch.cat([dst, src])
        both_rel = torch.cat([rel, rel])
        for ws, wr, norm in zip(self.ws, self.wr, self.norms):
            msg = h[both_src] + self.rel_emb(both_rel)
            agg = torch.zeros_like(h)
            agg.index_add_(0, both_dst, msg)
            cnt = torch.zeros(h.size(0), 1)
            cnt.index_add_(0, both_dst, torch.ones(both_dst.size(0), 1))
            agg = agg / cnt.clamp(min=1)
            h = norm(h + torch.tanh(ws(agg) + wr(h)))
        return h


class Ctx:
    def __init__(self, types, observed):
        self.types = torch.tensor(types, dtype=torch.long)
        self.nbrs, deg = pair_features(types, observed)
        self.deg = torch.tensor(deg, dtype=torch.float32)
        self.edges = sorted(observed)
        self.freq = Counter((types[a], r, types[b]) for a, r, b in observed)


def baseline_scores(kind, ctx: Ctx, pool, rng):
    if kind == "random":
        return [rng.random() for _ in pool]
    if kind == "frequency":
        return [ctx.freq[(ctx.types[a].item(), r, ctx.types[b].item())] + rng.random() * 1e-6 for a, r, b in pool]
    if kind == "retrieval":
        out = []
        for a, r, b in pool:
            na, nb = ctx.nbrs[a], ctx.nbrs[b]
            jac = len(na & nb) / max(1, len(na | nb))
            out.append(jac + 1e-4 * len(na) * len(nb) + rng.random() * 1e-9)
        return out
    raise ValueError(kind)


class Scorer(nn.Module):
    def __init__(self, d=64):
        super().__init__()
        self.enc = RelGNN(d)
        self.rel_emb = nn.Embedding(NREL, d)
        self.mlp = nn.Sequential(nn.Linear(3 * d + d, d), nn.Tanh(), nn.Linear(d, 1))

    def pair_rep(self, h, a, b, r):
        return torch.tanh((h[a] + h[b]) / 2 + self.rel_emb.weight[r])

    def scores(self, ctx: Ctx, pool, complete_edges=None):
        h = self.enc(ctx.types, ctx.deg, ctx.edges)
        reps = []
        for (a, r, b) in pool:
            reps.append(self.pair_rep(h, a, b, r))
        reps = torch.stack(reps)
        if complete_edges is None:
            hu = h[[a for a, _, _ in pool]]
            hv = h[[b for _, _, b in pool]]
            re_ = self.rel_emb(torch.tensor([r for _, r, _ in pool]))
            return self.mlp(torch.cat([hu, hv, hu * hv, re_], dim=-1)).squeeze(-1)
        return reps


class JepaArm(nn.Module):
    def __init__(self, d=64):
        super().__init__()
        self.online = RelGNN(d)
        self.target = copy.deepcopy(self.online)
        for p in self.target.parameters():
            p.requires_grad_(False)
        self.rel_emb = nn.Embedding(NREL, d)
        self.pred = nn.Sequential(nn.Linear(3 * d, d), nn.Tanh(), nn.Linear(d, d))

    def pair_rep(self, enc, ctx, a, b, r, complete=False):
        h = enc(ctx.types, ctx.deg, ctx.edges if not complete else complete)
        return torch.tanh((h[a] + h[b]) / 2 + self.rel_emb.weight[r])

    def scores(self, ctx: Ctx, pool):
        h = self.online(ctx.types, ctx.deg, ctx.edges)
        out = []
        with torch.no_grad():
            th = self.target(ctx.types, ctx.deg, ctx.edges)
        for (a, r, b) in pool:
            crep = torch.tanh((h[a] + h[b]) / 2 + self.rel_emb.weight[r])
            pred = self.pred(torch.cat([h[a], h[b], self.rel_emb.weight[r]]).unsqueeze(0)).squeeze(0)
            trep = torch.tanh((th[a] + th[b]) / 2 + self.rel_emb.weight[r])
            out.append(-F.mse_loss(pred, trep).item() if False else -torch.sum((pred - trep) ** 2))
        return torch.stack(out)

    @torch.no_grad()
    def ema(self, decay=0.99):
        for pt, po in zip(self.target.parameters(), self.online.parameters()):
            pt.mul_(decay).add_(po.detach(), alpha=1 - decay)


def train_arm(kind, train_data, seed, epochs):
    torch.manual_seed(seed)
    rng = random.Random(seed * 7919 + 5)
    model = Scorer() if kind == "gnn" else JepaArm()
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=3e-3)
    for _ in range(epochs):
        rng.shuffle(train_data)
        for ctx, pool, tidx, complete, *_rest in train_data:
            if tidx < 0:
                continue
            opt.zero_grad()
            if kind == "gnn":
                s = model.scores(ctx, pool)
                loss = F.cross_entropy(s.unsqueeze(0), torch.tensor([tidx]))
            else:
                h = model.online(ctx.types, ctx.deg, ctx.edges)
                with torch.no_grad():
                    th = model.target(ctx.types, ctx.deg, complete)
                a, r, b = pool[tidx]
                y = rng.randrange(len(pool)) if kind == "jepa-shuffled" else tidx
                ya, yr, yb = pool[y]
                pred = model.pred(torch.cat([h[a], h[b], model.rel_emb.weight[r]]).unsqueeze(0)).squeeze(0)
                trep_true = torch.tanh((th[ya] + th[yb]) / 2 + model.rel_emb.weight[yr])
                s_list = []
                for (aa, rr, bb) in pool:
                    trep = torch.tanh((th[aa] + th[bb]) / 2 + model.rel_emb.weight[rr])
                    s_list.append(-torch.sum((pred - trep) ** 2))
                s = torch.stack(s_list)
                label = y if kind == "jepa-shuffled" else tidx
                loss = F.cross_entropy(s.unsqueeze(0), torch.tensor([label])) + 0.1 * F.mse_loss(pred, trep_true)
            loss.backward()
            opt.step()
            if isinstance(model, JepaArm):
                model.ema()
    return model


@torch.no_grad()
def eval_arm(kind, model, data, base_seed):
    rng = random.Random(base_seed)
    ranks, present = [], []
    for ctx, pool, tidx, _complete, was_present in data:
        present.append(was_present)
        if kind in ("random", "frequency", "retrieval"):
            scores = baseline_scores(kind, ctx, pool, rng)
        elif kind == "gnn":
            scores = model.scores(ctx, pool).tolist()
        else:
            scores = model.scores(ctx, pool).tolist()
        ranks.append(rank_of(scores, tidx))
    m = metrics(ranks, present)
    m["params"] = sum(p.numel() for p in model.parameters()) if model is not None else 0
    return m


def build_split(family_seed, n_graphs, seed0, motif_p=0.35, force=False):
    rng = random.Random(family_seed)
    compat = gen_family(rng)
    data = []
    for i in range(n_graphs):
        r = random.Random(seed0 + i)
        types, edges = gen_world(r, compat, motif_p=motif_p)
        target, observed, pool, was_present = corrupt(r, types, edges, compat, force=force)
        tidx = pool.index(target) if target in pool else -1
        data.append((Ctx(types, observed), pool, tidx, sorted(edges), was_present))
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--motif", type=float, default=0.35)
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--out", type=Path, default=Path("results/autocorrect-v1.json"))
    ap.add_argument("--seeds", type=int, default=3)
    args = ap.parse_args()
    torch.set_num_threads(2)
    if args.quick:
        n_train, n_eval, epochs, seeds = 60, 30, 2, 1
    else:
        n_train, n_eval, epochs, seeds = 400, 250, args.epochs, args.seeds
    splits = {
        "in_domain": [(101, 1000), (202, 2000)],
        "transfer": [(303, 3000)],
    }
    train = []
    for fs, s0 in splits["in_domain"]:
        train += build_split(fs, n_train, s0, force=True, motif_p=args.motif)
    evals = {name: [d for fs, s0 in fams for d in build_split(fs, n_eval, s0 + 50000, force=True, motif_p=args.motif)] for name, fams in splits.items()}
    results = {"config": {"n_train": n_train, "n_eval_each": n_eval, "epochs": epochs, "pool": POOL,
                          "motif": args.motif,
                          "device": "cpu", "torch": torch.__version__}, "arms": {}}
    # non-learned arms (seed-averaged where stochastic)
    for kind in ("random", "frequency", "retrieval"):
        results["arms"][kind] = {}
        for sname, data in evals.items():
            ms = [eval_arm(kind, None, data, 9000 + s) for s in range(3)]
            results["arms"][kind][sname] = {k: round(sum(m[k] for m in ms) / len(ms), 4) if isinstance(ms[0][k], float) else ms[0][k] for k in ms[0]}
    for kind in ("gnn", "jepa", "jepa-shuffled"):
        results["arms"][kind] = {}
        t0 = time.time()
        per_seed = []
        for s in range(seeds):
            model = train_arm(kind, list(train), 100 + s, epochs)
            per_seed.append(model)
        for sname, data in evals.items():
            ms = [eval_arm(kind, m, data, 7000) for m in per_seed]
            agg = {}
            for k in ("pool_recall", "top1", "top5", "mrr", "top1_present", "mrr_present"):
                agg[k] = round(sum(m[k] for m in ms) / len(ms), 4)
            agg["params"] = ms[0]["params"]
            agg["per_seed_top1"] = [m["top1"] for m in ms]
            results["arms"][kind][sname] = agg
        results["arms"][kind]["train_seconds"] = round(time.time() - t0, 1)
        # keep last seed checkpoint for inspection
        last = per_seed[-1]
        ck = args.out.parent / f"autocorrect-{kind}.pt"
        ck.parent.mkdir(parents=True, exist_ok=True)
        torch.save({k: v.detach().cpu() for k, v in last.state_dict().items()}, ck)
        results["arms"][kind]["checkpoint"] = str(ck.name)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
