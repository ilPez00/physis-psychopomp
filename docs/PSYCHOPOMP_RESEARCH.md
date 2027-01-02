# Psychopomp Autocorrect — P-JEPA bounded experiment

Status: v1 experiment (`scripts/autocorrect.py`), CPU, synthetic typed worlds.
This note supersedes nothing in `README.md`/`docs/LAW.md`; it adds one
pre-registered, falsifiable arm. Prior JEPA lineage was falsified at scale
under shuffled-label control — that control is retained here by design.

## Hypothesis

Given a typed world with constraints (here: a latent type-compatibility
relation per generator family, standing in for Physis ontology/rules), a
joint-embedding model that predicts the latent representation of a missing
edge's endpoints from the observed graph ranks the true repair above
type-compatible alternatives better than frequency and neighborhood-retrieval
baselines, and transfers to an unseen generator family better than chance.
The shuffled-target arm must remain near chance; otherwise supervision is
leaking and no positive claim stands.

## Discrepancy taxonomy (homeostasis target)

Physis compares observed, structurally expected, desired, and actionable
states. Discrepancies are typed, never collapsed into one score:

| Kind | Meaning | Resolution |
|---|---|---|
| structural | invariant violated | repair graph |
| empirical | representation conflicts with observations | get evidence / revise |
| temporal | stale or impossible in time | reobserve / reconcile |
| teleological | actual != desired | plan intervention |
| procedural | action differs from expected process | verify / recompile |
| epistemic | evidence cannot distinguish alternatives | observe more or abstain |

Autocorrect's candidate ranking serves the structural/epistemic rows first:
propose admissible repairs, rank them, abstain or request observation when
evidence cannot decide. Predictions are never observations.

## Protocol

- Worlds: 48 nodes, 6 entity types, 8 relation types, ~90 edges; edges drawn
  from a per-family compatibility matrix with triangle-closure motif bias.
- Corruption: one true edge removed. Candidate pool: 50 type-compatible
  pairs for that relation (eval pools force-include the target for ranking;
  pre-force presence is recorded as `pool_recall`).
- Splits by whole generator family: families 101/202 train and in-domain
  eval; unseen family 303 transfer eval. No overlapping subgraphs across splits.
- Arms: random, type-triple frequency, common-neighbor retrieval, supervised
  relational GNN scorer, JEPA (EMA target encoder + latent prediction +
  ranking loss), JEPA-shuffled (labels permuted per step).
- Metrics: pool recall, top-1/top-5/MRR overall and conditional on presence,
  parameters, per-seed top-1 (3 seeds).
- Sizes (full): 400 train graphs/family, 250 eval graphs/family, 6 epochs.

## Results (2027-01-01, Pansa CPU, torch 2.14.1, 3 seeds)

Machine-readable: `results/autocorrect-v1.json`. Checkpoints retained:
`results/autocorrect-gnn.pt`, `results/autocorrect-jepa.pt` (not ONNX-exported).

| Arm | Split | Pool recall | Top-1 | Top-1 \| present | MRR \| present |
|---|---|---:|---:|---:|---:|
| random | in-domain | 0.062 | 0.017 | 0.054 | 0.119 |
| random | transfer | 0.080 | 0.020 | 0.017 | 0.085 |
| frequency | in-domain | 0.062 | 0.019 | 0.011 | 0.084 |
| frequency | transfer | 0.080 | 0.020 | 0.000 | 0.062 |
| retrieval | in-domain | 0.062 | 0.107 | 0.097 | 0.204 |
| retrieval | transfer | 0.080 | 0.124 | 0.100 | 0.221 |
| gnn (43,585 p) | in-domain | 0.062 | 0.020 | 0.032 | 0.113 |
| gnn (43,585 p) | transfer | 0.080 | 0.012 | 0.000 | 0.057 |
| jepa (70,144 p) | in-domain | 0.062 | 0.019 | 0.021 | 0.083 |
| jepa (70,144 p) | transfer | 0.080 | 0.020 | 0.000 | 0.083 |
| jepa-shuffled | in-domain | 0.062 | 0.023 | 0.043 | 0.127 |
| jepa-shuffled | transfer | 0.080 | 0.017 | 0.000 | 0.080 |

Present counts are small (pool recall 6–8% of 500 in-domain / 250 transfer
graphs), so conditional metrics carry wide intervals. Verdict:

- **Hypothesis not supported at this scale.** Neither learned arm beats
  retrieval in-domain or on transfer; both are at chance on transfer.
- **JEPA ≈ shuffled** (in-domain conditional top-1 0.021 vs 0.043): no
  supervision effect detected. This is the falsification guard working as
  designed — do not scale compute until a signal exists to scale.
- Retrieval's edge plausibly exploits the generator's triangle-closure
  motif; treat it as a generator artifact until an ablation without motif
  bias confirms otherwise.
- Candidate generation is the bottleneck (pool recall 6–8%): ranking
  improvements are capped until generation improves.

Next iteration (not run): forced-pool eval as primary (present = all),
motif-bias ablation, common-neighbor features into the GNN, longer training,
and candidate generation by constraint propagation before ranking.

## v2 ablation (2027-01-01, motif=0, epochs=12)

`results/autocorrect-v2-nomotif.json`. Present counts: 42 in-domain / 17 transfer.

- Retrieval collapses without motif (top-1|present 0.024 / 0.000 vs
  0.097 / 0.100 in v1): **v1 retrieval edge was a generator artifact.** Confirmed.
- GNN: 0.040 / 0.039 top-1|present, MRR|present 0.103 / 0.101 — consistently
  at or above other arms but within noise of frequency on transfer
  (frequency MRR|present 0.117). Weak signal, not promotion-grade.
- JEPA again ≤ shuffled (0.024 vs 0.048 in-domain): **JEPA arm falsified
  twice; dropped.** Do not scale JEPA compute on this evidence.

Direction if pursued: supervised GNN + structural features (common neighbors,
type-pair counts) with forced-pool eval for tighter intervals. Autocorrect
ranker in production remains deterministic retrieval/rules until a learned
arm beats it under shuffled control.

## v3 matched ablation (2027-01-01, controls fixed)

Fixes vs v1/v2: shuffled arm's auxiliary MSE no longer targets the true pair
(leak removed); forced pool insertion at random position (was always index
49); config records motif. Both configs epochs=12, seeds=3 —
`results/autocorrect-v3-nomotif.json`, `results/autocorrect-v3-motif.json`.

- **Motif effect isolated at matched epochs:** retrieval top-1|present
  in-domain 0.024 (motif 0) → 0.097 (motif 0.35); transfer 0.000 → 0.100.
  Retrieval's v1 edge was a generator artifact. Confirmed cleanly.
- GNN (motif 0.35): in-domain 0.097 (ties retrieval), transfer 0.017 —
  learns the motif in-domain, does not transfer. GNN (motif 0): 0.040 / 0.000.
- JEPA: motif 0 transfer 0.059 vs shuffled 0.078; motif 0.35 in-domain
  0.000 vs shuffled 0.043. **JEPA falsified a third time under clean
  controls. Arm dropped permanently.**
- Present counts remain small (~31–42 in-domain, ~17–20 transfer), so
  conditional metrics carry wide intervals. No promotion for any learned arm.

## Limits

Synthetic compatibility stands in for real ontology constraints; transfer
here means a new random compatibility matrix, not a new real domain. The
JEPA arm predicts pair latents from endpoint context — a deliberately small
stand-in for Graph-JEPA/NodeJEPA, not an implementation of their papers.
No claim about arbitrary graph repair, language, or deployment quality.
