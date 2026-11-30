"""R-P1.78: is a balanced partition enough for one query to resolve?

Frozen card: docs/2026-11-28-PREREG-R-P1.78-balanced-partition.md, pushed at
`1484852` before this file existed. Claim
`77bf0998-3d3c-4705-8276-a02c8cd2b438`.

R-P1.77 falsified "world count" and named "partition structure", with one seed of
evidence: the most balanced candidate edge splits 12 worlds **1 vs 11**. This
builds a fixture where each candidate appears in about half the worlds and asks
whether one query then resolves.

Balancing is ENFORCED by rejection and then MEASURED — the receipt prints the
observed per-edge frequencies, so the balanced arm cannot quietly run unbalanced.
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import math
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pa = _load("priced63", ROOT / "scripts/priced-acquisition-prereg.py")
sp = _load("soft64", ROOT / "scripts/soft-posterior-prereg.py")
pool67 = _load("pool67", ROOT / "scripts/pool-size-prereg.py")

CLAIM = "77bf0998-3d3c-4705-8276-a02c8cd2b438"
N_ENTITIES = (3, 4)
MISSING = (1, 2)
OBSERVED = 2
HELDOUT = 120
DEV = 12
SENSOR_TPR, SENSOR_FPR = 0.8, 0.2
BAND = 0.25          # per-edge frequency within N/2 +- BAND*N
TARGET_WORLDS = {1: 12, 2: 24}


def entities(n: int) -> list[str]:
    return [f"node:{i}" for i in range(n)] + [f"port:{i}" for i in range(n)]


def repair_fixture(seed: int, n: int, missing: int):
    """Fixture A: `observed + {missing edges}` from the real generator.

    This is the R-P1.77 fixture: with `missing = 1` each candidate edge is in
    exactly one world, so the most balanced split is 1 vs N-1.
    """
    pool = pool67.admissible(n)
    rng = random.Random(seed)
    size = OBSERVED + missing
    for _ in range(4000):
        truth = set(rng.sample(pool, size))
        if pool67.within_caps(truth):
            break
    else:
        return None
    observed = set(rng.sample(sorted(truth), OBSERVED))
    rest = [e for e in pool if e not in observed]
    worlds = [frozenset(observed | set(c))
              for c in itertools.combinations(rest, missing)
              if pool67.within_caps(observed | set(c))]
    if not worlds:
        return None
    return {"seed": seed, "n": n, "kind": "repair", "truth": truth,
            "observed": observed, "worlds": worlds, "entities": entities(n)}


def balanced_fixture(seed: int, n: int, missing: int):
    """Fixture B: worlds chosen so each candidate edge appears in ~half of them.

    Every world is a `missing`-edge subset of the same pool. A subset is accepted
    only while every edge's running count stays inside the band the *final* world
    count allows, so balance is a property of the construction and the receipt
    checks it afterwards rather than trusting it.
    """
    pool = pool67.admissible(n)
    rng = random.Random(seed)
    target = TARGET_WORLDS[missing]
    candidates = sorted(pool)
    chosen: list[frozenset] = []
    freq = {e: 0 for e in candidates}
    lo = target / 2 - BAND * target
    hi = target / 2 + BAND * target
    attempts = 0
    while len(chosen) < target and attempts < 40000:
        attempts += 1
        subset = set(rng.sample(candidates, missing))
        if not pool67.within_caps(subset):
            continue
        trial = dict(freq)
        for e in subset:
            trial[e] += 1
        n_after = len(chosen) + 1
        remaining = target - n_after
        # no edge may exceed the ceiling, and none may be left unable to reach the
        # floor even if every remaining world contained it
        if any(trial[e] > hi for e in candidates):
            continue
        if any(trial[e] + remaining < lo for e in candidates):
            continue
        chosen.append(frozenset(subset))
        freq = trial
    if len(chosen) < target:
        return None
    return {"seed": seed, "n": n, "kind": "balanced", "truth": None,
            "observed": set(), "worlds": chosen, "entities": entities(n)}


def decoder_pool(state) -> set:
    from psychopomp.graph_patch import decode
    from psychopomp.physis_snapshot import Edge, Snapshot
    snap = Snapshot(entities={e: e.split(":")[0] for e in state["entities"]},
                    edges=[Edge(*e) for e in sorted(state["observed"])])
    plan = decode(snap, [set(w) for w in state["worlds"]])
    return {tuple(op[k] for k in ("source", "predicate", "target"))
            for op in plan["operations"] if op["op"] == "propose_edge"}


def best_edge(worlds, pool):
    n = len(worlds)
    best = None
    for edge in sorted(pool):
        split = sum(1 for w in worlds if edge in w)
        if split in (0, n):
            continue
        p = split / n
        gain = -(p * math.log(p) + (1 - p) * math.log(1 - p))
        if best is None or gain > best[0]:
            best = (gain, edge, split)
    return best


def profile(worlds, pool) -> dict:
    n = len(worlds)
    freqs = {e: sum(1 for w in worlds if e in w) for e in pool}
    if not freqs:
        return {"worlds": n, "band_ok": False, "worst_share": None}
    worst = min(min(f, n - f) / n for f in freqs.values())
    return {"worlds": n,
            "band_ok": all(abs(f - n / 2) <= BAND * n for f in freqs.values()),
            "worst_share": worst,
            "min_freq": min(freqs.values()), "max_freq": max(freqs.values())}


def run_cell(fixture, n: int, missing: int, arm: str, seeds, shuffle=False) -> dict:
    top_mass, before, after, profiles = [], [], [], []
    for seed in seeds:
        state = fixture(seed, n, missing)
        if state is None:
            continue
        pool = decoder_pool(state)
        if not pool:
            continue
        worlds = list(state["worlds"])
        before.append(len(worlds))
        profiles.append(profile(worlds, pool))
        if arm in ("active", "shuffle"):
            pick = best_edge(worlds, pool)
            if pick is None:
                continue
            _gain, edge, split = pick
            present = (random.Random(seed).random() < 0.5) if shuffle else (split > len(worlds) / 2)
            reading = random.Random(seed * 7919 + 3).random() < (
                SENSOR_TPR if present else SENSOR_FPR)
            filtered = [w for w in worlds if (edge in w) == reading]
            if filtered:
                worlds = filtered
        after.append(len(worlds))
        masses = sp.Posterior(worlds).masses(pool)
        top_mass.append(max(masses.values()) if masses else 0.0)
    return {"n": n, "missing": missing, "arm": arm, "shuffle": shuffle,
            "score": statistics.fmean(top_mass) if top_mass else None,
            "cases": len(top_mass),
            "mean_worlds_before": statistics.fmean(before) if before else None,
            "mean_worlds_after": statistics.fmean(after) if after else None,
            "profiles": profiles}


def main() -> int:
    held = range(DEV, DEV + HELDOUT)
    cells = {}
    for n in N_ENTITIES:
        for missing in MISSING:
            for arm in ("passive", "active", "shuffle"):
                cells[f"{n}@{missing}@repair@{arm}"] = run_cell(
                    repair_fixture, n, missing, arm, held, shuffle=(arm == "shuffle"))
                cells[f"{n}@{missing}@balanced@{arm}"] = run_cell(
                    balanced_fixture, n, missing, arm, held, shuffle=(arm == "shuffle"))

    def c(n, m, kind, arm):
        return cells[f"{n}@{m}@{kind}@{arm}"]

    gain = {(n, m, k): ((c(n, m, k, "active")["score"] or 0)
                        - (c(n, m, k, "passive")["score"] or 0))
            for n in N_ENTITIES for m in MISSING for k in ("repair", "balanced")}

    # P1: the repair anchor shows little gain.
    p1 = all(gain[(n, m, "repair")] <= 0.05 for n in N_ENTITIES for m in MISSING)

    # P2: the balanced fixture is actually balanced, measured on every case.
    balanced_ok = []
    for n in N_ENTITIES:
        for m in MISSING:
            profiles = c(n, m, "balanced", "passive")["profiles"]
            balanced_ok.append(bool(profiles) and all(p["band_ok"] for p in profiles))
    p2 = all(balanced_ok) and bool(balanced_ok)

    # P3: the structural split converts into resolution.
    halved = all((c(n, m, "balanced", "active")["mean_worlds_after"] or 99)
                 <= 0.6 * (c(n, m, "balanced", "active")["mean_worlds_before"] or 1)
                 for n in N_ENTITIES for m in MISSING)
    p3 = any(gain[(n, m, "balanced")] >= 0.10 for n in N_ENTITIES for m in MISSING) and halved

    # P4: not the size — the balanced fixture is within 2x of the repair one.
    ratios = []
    for n in N_ENTITIES:
        for m in MISSING:
            a = c(n, m, "repair", "passive")["mean_worlds_before"]
            b = c(n, m, "balanced", "passive")["mean_worlds_before"]
            if a and b:
                ratios.append(max(a, b) / min(a, b))
    p4 = bool(ratios) and all(r <= 2.0 for r in ratios)

    # P5: the shuffled probe stays at passive.
    p5 = all((c(n, m, k, "shuffle")["score"] or 0)
             <= (c(n, m, k, "passive")["score"] or 0) + 1e-9
             for n in N_ENTITIES for m in MISSING for k in ("repair", "balanced"))

    verdict = ", ".join(
        f"{name}={'HELD' if ok else 'FAILED'}"
        for name, ok in (("P1", p1), ("P2", p2), ("P3", p3), ("P4", p4), ("P5", p5))
    )
    if not p2:
        verdict += "; UNVERIFIABLE (the balanced fixture did not balance)"

    slim = {k: {kk: v[kk] for kk in ("score", "cases", "mean_worlds_before",
                                     "mean_worlds_after")}
            for k, v in cells.items()}
    receipt = {
        "card": "R-P1.78", "claim_id": CLAIM,
        "prereg": "docs/2026-11-28-PREREG-R-P1.78-balanced-partition.md",
        "command": "python3 scripts/balanced-partition-prereg.py",
        "entities": list(N_ENTITIES), "missing": list(MISSING),
        "heldout": HELDOUT, "band": BAND,
        "cells": slim,
        "gains": {f"{n}@{m}@{k}": g for (n, m, k), g in gain.items()},
        "profiles_balanced": {f"{n}@{m}": c(n, m, "balanced", "passive")["profiles"][:3]
                              for n in N_ENTITIES for m in MISSING},
        "profiles_repair": {f"{n}@{m}": c(n, m, "repair", "passive")["profiles"][:3]
                            for n in N_ENTITIES for m in MISSING},
        "world_ratios": ratios,
        "verdict": verdict,
    }
    out = ROOT / "research/loops/results/balanced-partition-20261130"
    out.mkdir(parents=True, exist_ok=True)
    (out / "receipt.json").write_text(json.dumps(receipt, indent=1, sort_keys=True) + "\n")
    print(json.dumps({"verdict": verdict, "gains": receipt["gains"],
                      "worlds": {k: [v["mean_worlds_before"], v["mean_worlds_after"]]
                                 for k, v in slim.items() if k.endswith("@active")},
                      "ratios": [round(r, 2) for r in ratios]}, indent=1))
    print(f"receipt: {out.relative_to(ROOT)}/receipt.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
