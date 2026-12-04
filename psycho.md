# MISSION P1 — Psychopomp: Observer-Relative World Models

Repository: `~/dev/physis-psychopomp` or locate the checkout for `ilPez00/physis-psychopomp`.

You are an autonomous research engineer. Investigate whether observer-relative representations and explicit possible-world constraints improve prediction under partial observability.

## 1. Audit before implementation

Read the repository's README, conventions, preregistration, amendments, existing experiments, tests, and research lineage.

Specifically inspect:
- The A2 position-continuity result.
- The proposed A3 observation-noise experiments.
- The observable/oracle data boundary.
- The existing Python and ASP possible-world validators.
- The deterministic physics baselines and shuffled controls.

A2 achieved ceiling performance on its constructed task. Never claim improvement over a baseline that already scores 1.00.

## 2. Research

Investigate applicable work on:
- Equivariant and invariant representations.
- Ego-, object-, and world-centered coordinates.
- Galilean transformations and object-relative dynamics.
- Object-centric world models and JEPA.
- Causal representation learning.
- Event calculus, abductive inference, and epistemic logic.
- Counterfactual interventions versus alternative explanations.

Identify actual novelty gaps; do not relabel established research.

## 3. Construct the experiment

Extend the simulator to produce multiple observation perspectives of the SAME underlying episode:

A. Fixed world coordinates.
B. Coordinates relative to ball A.
C. Coordinates relative to ball B.
D. A transformed observer using randomized rotations and translations.

Implement mathematically correct transformations of positions and velocities, including the motion of a moving reference frame.

For each perspective, preserve the original oracle identity privately.

The world is unchanged. Only observation changes.

Introduce independently seeded:
- Position quantization.
- Sensor noise.
- Occlusion variation.
- Missing observations.
- Ambiguous object identities.

Do not reveal hidden state through an observer transformation.

## 4. Compare models

Minimum arms:

1. Deterministic physics with world coordinates.
2. Deterministic physics with normalized observer-relative coordinates.
3. Existing symbolic possible-world filter.
4. Matched shuffled-control constraints.

Only introduce a learned model if the deterministic baselines leave meaningful headroom.

Measure:
- Accuracy under frame transformations.
- Cross-frame consistency.
- Hidden-contact detection.
- Candidate-world calibration.
- Oracle-world rank.
- Violations of physical invariants.
- Computational cost.

## 5. Add actual interventions

Produce paired episodes with and without visible velocity kicks.

Distinguish:
- OBSERVED: recorded physical event.
- INFERRED: explanation consistent with observations.
- COUNTERFACTUAL: outcome under altered conditions.
- REFUTED: candidate incompatible with evidence.

No simulated event may silently become a historical observation.

## 6. Falsification requirements

Write a NEW preregistration before experimental runs. Preserve existing registered claims and results.

Include:
- Hypotheses.
- Exact baselines.
- Success/failure thresholds.
- Independent seeds and configurations.
- Information-leakage checks.
- Negative controls.
- Computational budgets.

Tests must prove:
- Coordinate transformations preserve physical invariants.
- Inverse transformations reconstruct observable data within tolerance.
- Hidden information remains inaccessible.
- Impossible worlds are rejected.
- Original observations remain immutable.

## 7. Execution

Use available free-agent orchestration for independent, bounded tasks where economical.

Keep implementation minimal. Follow existing conventions. Do not create a new framework.

Run tests, document failures, fix defects, rerun gates, and generate reproducible evidence.

Commit completed, verified slices. Push through the repository's established workflow when permitted; record any unavailable backup tier honestly.

## Deliverables

- Research comparison and novelty assessment.
- Preregistered experiment.
- Working implementation.
- Reproducible benchmarks.
- Negative results and limitations.
- Integration specification for Physis.
- Next experiment, justified by measured results.

Do not claim to have demonstrated human-like imagination, consciousness, or improved learned world models unless the evidence actually supports the narrower claim.

**Success means discovering whether perspective-normalized possible-world reasoning adds predictive value, not merely generating attractive simulations.**
