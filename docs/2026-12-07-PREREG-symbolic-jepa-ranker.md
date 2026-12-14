# Pre-registration — Symbolic JEPA ranker over possible worlds (Claim-J)

Claim `71db9ef6-aa95-48ee-8293-7e7e3eb430cb`

Written **before** any training run of this arm. Code:
`psychopomp/mlp.py` (pure-stdlib MLP+Adam), `psychopomp/symbolic_jepa.py`
(symbolic encoders, JEPA trainer, diffusion scorer),
`scripts/jepa-ranker.py` (interface + arms + gate).
Design lineage: the JEPA task named in `psychopomp/sim.py` and the README
("ranking [the true world] higher is the pre-registered JEPA task"), the
Phase 11D falsification lesson (a JEPA-derived latent won on a toy task and
was chance-level under a shuffled-label control), and the LocaLeJEPA
methodology skill (`e-jepa`: stop-gradient EMA target encoder +
distribution-matching anti-collapse regularizer, verified downstream).

## Task

Given an identity-free observable event log, rank the EPEC-consistent
possible worlds (`consistent_worlds`) so the oracle-true world ranks first.
An episode is rankable iff it is cleared (every enter exits), the oracle
truth is attributable (bijection — `fixtures.truth_matches` must not raise),
the true world (matches + oracle hidden-contact swaps) is among the
consistent worlds, and ≥2 worlds survive. Exclusions are counted and
reported, never silently dropped. Trivial episodes (1 world) are counted
separately and excluded from ranking metrics.

Corpora: `targeted_corpus` (hidden-contact family) with disjoint builder
seeds — train seed 7, validation seed 101, test seed 202. Splits are by
episode-generation stream, never by neighbouring frames (leakage rules).

## Arms

1. **jepa** — symbolic JEPA: context encoder over observable-log event
   features (kind one-hot, t, v, pos, side; subjects never read), target
   encoder over candidate-world symbolic features (pending-match velocity
   residuals, times, sides, swap/momentum residuals), EMA stop-gradient
   target (τ=0.99), predictor, VICReg-style variance/covariance
   anti-collapse regularizer on predicted latents (the symbolic analogue of
   distribution matching). Checkpoint selected by validation MRR every 25
   epochs (pre-registered selection rule, test untouched).
2. **diffusion** — conditional ε-prediction denoiser over frozen JEPA
   world latents, conditioned on the predicted context latent (cosine-style
   linear β schedule, T=50). Candidates scored by mean denoising error over
   8 fixed-seed draws. Ranks worlds independently of the JEPA distance.
3. **shuffled-control** — the Phase 11D construction: training **labels**
   deranged across episodes (episode i keeps its context and candidate
   worlds; its target becomes another episode's true index, no fixed
   points). Input distributions and candidate sets unchanged; only the
   context→target alignment is destroyed. Trained identically to arm 1.
   **Any positive claim must beat this arm; this arm is expected at chance.**
   *Amendment 2026-12-07 (before any control results): the originally
   drafted payload-derangement (`controls.shuffle_rules` on training logs)
   starves structurally — a cross-episode payload derangement leaves most
   episodes with no in-episode consistent world carrying the original
   pairing, so no target exists to train on. Label derangement is the
   literal Phase 11D control ("shuffled-label") and preserves the
   construction-matched property.*
4. **marginal** — score by train-frequency prior over (has-swap, n-matches).
5. **restart** — oracle-free physics reference (`recoverability.py`
   construction): re-simulate from the visible frame-0 state, rank the
   restart pairing first. Uses known simulator physics; it is the
   well-posedness ceiling, not a competitor. Aborts (counted) when the
   restart truth is not attributable.

No arm reads oracle events, simulator identity, or `subjects` at inference
or training; oracle enters only as the training target world and the
evaluation key, per the leakage rules.

## Metrics and failure criteria

Per arm on the test split: top-1 accuracy, MRR, mean chance level
(mean of 1/n_worlds), n ranked, n excluded by reason.

- **C-J1 (signal, gate):** jepa top-1 ≥ chance + 0.15 **and** ≥ shuffled
  top-1 + 0.10. Failure of either conjunct falsifies the claim; the result
  is recorded as a negative, in the Phase 11D pattern.
- **C-J2 (diffusion competitive):** diffusion top-1 ≥ jepa top-1 − 0.05.
  Failure records diffusion-over-these-latents as not competitive (the
  ε-net, schedule, or latent geometry is wrong — named, not hidden).
- **C-J3 (surrogate ceiling, informational):** restart top-1 reported;
  jepa within 0.20 of restart reads as "learned surrogate of the
  well-posedness reference"; far below reads as a negative for the learned
  approach on this family, whatever C-J1 says.

`scripts/jepa-ranker.py --gate` exits non-zero iff C-J1 fails. The
verify-all step runs without `--gate` (a falsified claim is a recorded
result, not a broken build — same treatment as the prior-art step).

## Implementation constraints (pre-registered)

Pure stdlib (repo core is dependency-free; numpy/torch remain the deferred
GPU phase). Deterministic given seeds (default seed 0; evaluation draws
seeded separately). `--quick` = train 12 / val 6 / test 8, 60 epochs;
default = train 24 / val 8 / test 16, 150 epochs, diffusion 120 epochs.

## Results (full run, 2026-12-07)

Command: `.venv/bin/python scripts/jepa-ranker.py` (train 24 / val 8 /
test 16, builder seeds 7/101/202; 150 JEPA epochs, 120 diffusion epochs;
exclusions 0, trivial 0 in all splits; every test episode is binary —
exactly 2 consistent worlds, chance top-1 = 0.500. JSON: full-run output
archived with the PR).

| arm | top-1 | MRR |
|---|---|---|
| jepa | 0.688 (11/16) | 0.844 |
| diffusion | 0.750 (12/16) | 0.875 |
| shuffled-control | 0.625 (10/16) | 0.812 |
| marginal | 0.562 (9/16) | 0.781 |
| restart (physics reference) | 1.000 (16/16) | 1.000 |

Verdicts: **C-J1 FAIL** — 0.688 ≥ chance+0.15 holds, but
0.688 < shuffled+0.10 = 0.725 (fails by one episode). **C-J2 PASS**
(diffusion ≥ jepa−0.05). **C-J3 negative** (gap +0.312 > 0.20: far below
the restart reference).

Reading, kept honest: at n=16 binary-choice episodes, arm differences of
1–2 episodes are within binomial noise (SE ≈ 0.12). The learned arms are
numerically above chance but not distinguishable from the
label-derangement control by the pre-registered margin — the Phase 11D
discipline exists to say exactly this. The shuffled arm itself sits above
chance (10/16), consistent with candidate-set priors (marginal arm 9/16)
plus small-sample variation. The restart reference at 16/16 confirms the
observable history identifies the truth; the learned surrogate at this
scale, with pooled event features, does not reliably extract it.
**Claim-J is falsified as stated and kept on the record.** A successor
(Claim-J2: ≥64-episode test split, trajectory-track features, sequence
encoder in place of pooling) would be a new pre-registration, not a
rescue of this one. The quick-mode smoke run (n=8) printed PASS on
C-J1/C-J2; the full run supersedes it as the measurement of record.
