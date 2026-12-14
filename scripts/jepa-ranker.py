"""Symbolic JEPA ranker — trainer + interface + pre-registered gate.

Implements docs/2026-12-07-PREREG-symbolic-jepa-ranker.md (Claim-J): ranks EPEC-consistent possible
worlds for observable logs with a symbolic JEPA (EMA stop-gradient target
encoder + anti-collapse regularizer), a conditional diffusion scorer over
the same latents, the Phase 11D shuffled control arm, a marginal prior
baseline, and the oracle-free restart-physics reference.

Usage:
  .venv/bin/python scripts/jepa-ranker.py [--quick] [--json out.json] [--gate]

--gate exits non-zero iff claim C-J1 fails. Without --gate the verdict is
printed and exit is 0 (a falsified claim is a recorded result, not a broken
build; verify-all runs it without --gate).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from dataclasses import replace

sys.path.insert(0, ".")

from psychopomp.epec import consistent_worlds
from psychopomp.fixtures import targeted_corpus, truth_matches
from psychopomp.sim import Init, run
from psychopomp.symbolic_jepa import (
    DiffusionScorer,
    episode_data,
    evaluate,
    train_jepa,
    true_world,
)

SEEDS = {"train": 7, "val": 101, "test": 202}


def build_split(name: str, n: int):
    """Return (rankable EpisodeData list, trivial count, exclusion Counter)."""
    eps = targeted_corpus(n, seed=SEEDS[name])
    data, trivial, excluded = [], 0, Counter()
    for ep in eps:
        try:
            d = episode_data(ep)
        except ValueError as e:
            excluded[str(e)] += 1
            continue
        if d.n_worlds < 2:
            trivial += 1
            continue
        data.append(d)
    return data, trivial, excluded, eps


def label_deranged_episodes(data, seed: int):
    """Phase 11D label derangement: episode i keeps its context and its own
    candidate worlds, but its training target becomes the true index of a
    different episode (Sattolo-style derangement, no fixed points).
    Input distributions and candidate sets are unchanged; only the
    context->target alignment is destroyed. A clean-test win for the
    clean arm over this arm cannot be an alignment artifact."""
    import random as _random

    rng = _random.Random(seed)
    perm = list(range(len(data)))
    for i in range(len(perm) - 1, 0, -1):
        j = rng.randrange(i)
        perm[i], perm[j] = perm[j], perm[i]
    if len(data) >= 2:
        for i in range(len(data)):
            if perm[i] == i:
                perm[i], perm[(i + 1) % len(data)] = perm[(i + 1) % len(data)], perm[i]
    return [
        replace(d, true_idx=data[perm[i]].true_idx % d.n_worlds)
        for i, d in enumerate(data)
    ]


def restart_costs(ep, worlds) -> tuple[list[float], bool]:
    """Restart-physics baseline costs. Returns (costs, abstained)."""
    init = Init(
        x=tuple(tr.x[0] for tr in ep.trajs),
        y=tuple(tr.y[0] for tr in ep.trajs),
        v=tuple((tr.vx[0], tr.vy[0]) for tr in ep.trajs),
    )
    pred = run(ep.config, seed=0, init=init)
    try:
        pred_matches = truth_matches(pred)
    except ValueError:
        return [float(i) for i in range(len(worlds))], True
    out = []
    for w in worlds:
        diff = len(set(w.matches) ^ set(pred_matches))
        out.append(0.0 if w.matches == pred_matches else 1.0 + 0.01 * diff)
    return out, False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--quick", action="store_true", help="small corpora/epochs (verify-all mode)")
    ap.add_argument("--json", default=None, help="write full results JSON here")
    ap.add_argument("--gate", action="store_true", help="exit non-zero iff C-J1 fails")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    if args.quick:
        n_train, n_val, n_test, epochs, diff_epochs = 12, 6, 8, 60, 60
    else:
        n_train, n_val, n_test, epochs, diff_epochs = 24, 8, 16, 150, 120

    train, triv_tr, excl_tr, eps_tr = build_split("train", n_train)
    val, triv_va, excl_va, eps_va = build_split("val", n_val)
    test, triv_te, excl_te, eps_te = build_split("test", n_test)
    rankable_test_eps = []
    # Rebuild test-episode alignment: episode_data order == eps order minus
    # exclusions/trivial — restart arm needs the episode objects, so rebuild
    # the pairing by replaying the same filter.
    rankable_test_eps = []
    for ep in eps_te:
        try:
            d = episode_data(ep)
        except ValueError:
            continue
        if d.n_worlds >= 2:
            rankable_test_eps.append(ep)
    assert len(rankable_test_eps) == len(test), "test pairing drift"

    report = {
        "mode": "quick" if args.quick else "full",
        "seed": args.seed,
        "counts": {
            "train": len(train), "val": len(val), "test": len(test),
            "trivial": {"train": triv_tr, "val": triv_va, "test": triv_te},
            "excluded": {
                "train": dict(excl_tr), "val": dict(excl_va), "test": dict(excl_te),
            },
        },
        "arms": {},
    }

    def scored(name, costs_list):
        ev = evaluate(costs_list)
        report["arms"][name] = ev
        print(f"[{name}] top1={ev['top1']:.3f} mrr={ev['mrr']:.3f} "
              f"chance={ev['chance']:.3f} n={ev['n']}")
        return ev

    # --- arm 1: symbolic JEPA ----------------------------------------------
    model, hist = train_jepa(train, val, epochs=epochs, seed=args.seed)
    report["jepa_history"] = hist
    ev_jepa = scored("jepa", [(model.costs(d), d.true_idx) for d in test])

    # --- arm 2: conditional diffusion scorer over frozen JEPA latents -------
    pairs = []
    for d in train:
        z_ctx = model.predict_ctx(d.x_ctx)
        z_true = model.target_world_z(d.x_worlds[d.true_idx])
        pairs.append((z_true, z_ctx))
    scorer = DiffusionScorer(z_dim=model.z_dim, seed=args.seed)
    scorer.train(pairs, epochs=diff_epochs, seed=args.seed)
    diff_costs = []
    for d in test:
        z_ctx = model.predict_ctx(d.x_ctx)
        diff_costs.append(
            ([scorer.score(model.target_world_z(xw), z_ctx) for xw in d.x_worlds], d.true_idx)
        )
    ev_diff = scored("diffusion", diff_costs)

    # --- arm 3: shuffled control (Phase 11D label derangement)--------------
    sh_train = label_deranged_episodes(train, seed=12345)
    sh_val = label_deranged_episodes(val, seed=54321)
    sh_model, _ = train_jepa(sh_train, sh_val, epochs=epochs, seed=args.seed)
    ev_shuf = scored("shuffled_control", [(sh_model.costs(d), d.true_idx) for d in test])

    # --- arm 4: marginal prior ----------------------------------------------
    # Prior over (has_swap, n_matches) of the TRUE world over the train
    # rankable episodes (the same set the JEPA arm trained on).
    rankable_train_eps = []
    for ep in eps_tr:
        try:
            d = episode_data(ep)
        except ValueError:
            continue
        if d.n_worlds >= 2:
            rankable_train_eps.append(ep)
    cell_counts = Counter()
    for ep in rankable_train_eps:
        tw, _worlds = true_world(ep)  # cannot raise: episode_data succeeded
        cell_counts[(bool(tw.swaps), len(tw.matches))] += 1
    total_prior = sum(cell_counts.values()) or 1
    marg_costs = []
    for ep, d in zip(rankable_test_eps, test):
        worlds = consistent_worlds(ep.observable_log())
        costs = []
        for w in worlds:
            p = (cell_counts[(bool(w.swaps), len(w.matches))] + 1) / (total_prior + 2)
            costs.append(-math.log(p))
        marg_costs.append((costs, d.true_idx))
    ev_marg = scored("marginal", marg_costs)

    # --- arm 5: restart-physics reference ------------------------------------
    restart_costs_list = []
    abstained = 0
    for ep, d in zip(rankable_test_eps, test):
        worlds = consistent_worlds(ep.observable_log())
        costs, abst = restart_costs(ep, worlds)
        abstained += int(abst)
        restart_costs_list.append((costs, d.true_idx))
    ev_restart = scored("restart", restart_costs_list)
    report["restart_abstentions"] = abstained

    # --- verdicts (PREREG) ----------------------------------------------------
    c_j1 = (
        ev_jepa["top1"] >= ev_jepa["chance"] + 0.15
        and ev_jepa["top1"] >= ev_shuf["top1"] + 0.10
    )
    c_j2 = ev_diff["top1"] >= ev_jepa["top1"] - 0.05
    within = ev_restart["top1"] - ev_jepa["top1"]
    report["verdicts"] = {
        "C-J1_signal": bool(c_j1),
        "C-J2_diffusion_competitive": bool(c_j2),
        "C-J3_restart_gap": within,
        "C-J3_reading": (
            "learned surrogate of the restart reference"
            if within <= 0.20
            else "far below restart reference (negative for learned arm)"
        ),
    }
    print(f"C-J1 (jepa signal vs chance+control): {'PASS' if c_j1 else 'FAIL'}")
    print(f"C-J2 (diffusion competitive): {'PASS' if c_j2 else 'FAIL'}")
    print(f"C-J3 (restart gap {within:+.3f}): {report['verdicts']['C-J3_reading']}")
    print(f"counts: {report['counts']}")

    if args.json:
        with open(args.json, "w") as f:
            json.dump(report, f, indent=2, sort_keys=True)
        print(f"wrote {args.json}")

    if args.gate and not c_j1:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
