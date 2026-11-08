# Detector improvement program (long hill-climbing run)

Status: PLAN, not yet executed (written 2026-11-08). This file is the contract
for the long optimization run. Update it when the run deviates.

Goal: a local, CPU-only detector (target p95 ≤ 2.5 s per 6000 px scan) that
finds the **inner photo** of every print across many kinds of albums and loose
prints, and whose measured gains on the dev data **carry over** to scans the
optimizer has never seen.

## 1. Where we stand (measured 2026-11-08)

The numbers below are v7 on the private real benchmark, 40 scans and 158 prints.

| Suite | Scans | v7 box quality | v5 | v7−v5, 95% paired-bootstrap CI |
|---|---|---|---|---|
| real-dev | 26 | .902 | .752 | +.149 [+.088, +.218] |
| real-holdout | 14 | .897 | .807 | +.090 [+.042, +.153] |

- **The benchmark is too small and too narrow to steer a long run.**
  - On the holdout, the smallest improvement we can detect is about **5.8 BQ points**. Detecting it reliably (80% power) takes about **8 points**.
  - Every gain still available from v7 is smaller than that.
  - All 40 scans come from essentially **two albums** of one family collection: 6d449e has 26 scans and 959d49 has 12.
  - Dev and holdout share those albums, so the holdout is not an independent measure of generalization. It mostly tests "other pages of the same album".
- **This is the root cause of the earlier experience**, where training improved but the holdout stayed flat or got worse. Three effects add up:
  - Synthetic data did not represent real scans. v6 scored 94% on synthetic and 0.52 on real.
  - Real-holdout differences were mostly noise.
  - Repeatedly looking at the same 14 scans overfits them adaptively.
- **v7 error mass**, measured as the sum of (1−BQ):
  - 40% is count errors: 20% missed boxes and 20% extra boxes (ghost prints, empty sleeves).
  - 30% is geometry: 19% clipped, 11% shifted.
  - 6% is loose crops.
  - 23% is small IoU loss spread across scans that are already good.
  - Holdout count accuracy is only .64, against .92 on dev.
- v7 runtime is a mean of 1.3 s and p95 of 1.9 s.

Consequence: **data and evaluation come before any optimization.** A long run
against the current benchmark would mostly fit noise.

## 2. Principles

1. **Real scans are the only judge.**
   - Synthetic data may be used for *training* and as a *regression guard*.
   - Synthetic data must never be used as an *acceptance criterion* unless it has passed the validity gate in §5.
2. **Split by album, never by page.** Pages of one album share print type, sleeve, scanner and lighting. "Group" means the album or scanning session.
3. **Three tiers of real data, with strictly decreasing access.**
   - **dev pool**: the optimizer sees everything here.
   - **gate**: the optimizer sees one ladder-gated scalar.
   - **sealed**: humans look at it only at milestones, at most about 5 times for the whole run.
4. **Accept only what exceeds the noise.**
   - Use paired, scan-level bootstrap comparisons.
   - Use a ladder step on the gate set (Blum & Hardt 2015, "The Ladder").
   - Veto any change that causes large per-scan regressions.
5. **Prefer learned components that need few labels**, and keep classical proposals as the backbone. With hundreds of labeled prints, a small model trained on *each print* (or *each proposal*) as a sample uses the data far better than an end-to-end detector does.
6. **Everything is logged and reproducible.**
   - Every candidate is a git commit plus a ledger row containing: config, dev scores, gate query result, runtime and rationale.

## 3. Phase 0 — Data (do this first; highest leverage)

Targets before the big run starts:

| Tier | Scans | Distinct albums / sources | Notes |
|---|---|---|---|
| dev pool | ≥ 120 | ≥ 6 | current 40 scans go here (both old splits) |
| gate | ≥ 40 | ≥ 4 albums **not** in dev | used by the ladder |
| sealed | ≥ 40 | ≥ 4 albums **not** in dev or gate | never seen by optimizer or by the agent |

Cover the known gaps:
- colour prints (the 1970s–90s glossy kind)
- Polaroid and instant prints
- loose prints on a flatbed with the lid open and with it closed
- dark or black album pages
- glassine sleeves, including empty sleeves
- light-sky and snow photos
- scalloped borders
- borderless prints
- tightly packed layouts and overlapping prints
- phone-captured scans, if those should be supported

Ways to get labels cheaply:
- **App flywheel.** Scan the album → v7 proposes boxes → correct them in the Projects review queue → the approved boxes become ground truth. Add a small exporter that converts approved project scans into benchmark cases. It must assign each case a group (album) and a tier.
- **Physical re-arrangement.** The same 20 loose prints, rearranged 10 times on the scanner, give 10 genuinely *real* scans with different layouts, gaps, rotations and overlaps. Annotating them costs only a quick review in the app.
  - Caveat: all scans in one arrangement series share their prints, so the whole series belongs to *one* group and one tier.
- **Disagreement-first labeling (active learning).** For a large unlabeled pile, label first the scans where v5, v7 and the candidate disagree most, or where the confidence flags fire.
- **Annotation rule.** Use the existing inner-photo target definition. Label borders and ghost prints explicitly as negatives in the manifest. A stored "ghost" or "border" box is a free hard negative for the re-ranker.

## 4. Phase 1 — Evaluation harness (prepare before the run)

Location: `benchmarks/hillclimb/`, with code only. Real data and results stay
under `~/.scansplitter/real-benchmark/`.

- **Manifest v2.**
  - Every case gets a `group` (album id) and a `tier` (dev, gate or sealed).
  - Hard negatives (ghost, border, empty sleeve) are recorded as tagged rectangles.
  - The tier assignment is generated once and hashed into the manifest.
- **Read-only evaluator.**
  - The metrics, matching, splits and acceptance rule live in files the optimizer may not edit. CI checks their hashes.
- **Metrics.** For each candidate:
  - Primary: mean box quality per scan, plus the **zero-edit rate**, the share of scans with the correct count and every box at IoU ≥ .90. The zero-edit rate is the product metric, because it measures what you actually feel while reviewing.
  - Secondary: F1@.5, F1@.85, count accuracy, coverage and tightness, and the error-mass breakdown (missed, extra, clipped, shifted, loose).
- **Group k-fold on the dev pool.** Use k=5 by album for anything that is *trained* or whose parameters are *tuned*. Report the mean and std over folds.
- **Acceptance rule (ladder).** A candidate C replaces the incumbent I only if all of the following hold:
  1. On the dev pool, the paired bootstrap of mean(BQ_C − BQ_I) has a 90% lower bound above 0. With learned parts, score on out-of-fold predictions.
  2. No dev scan loses more than .15 BQ, and the total BQ lost on regressing scans is at most 1/3 of the total gained.
  3. Runtime p95 is at most 2.5 s, and the model files total at most 50 MB.
  4. Synthetic guard suites do not drop by more than 2 points.
  5. **Gate query.** The harness returns only "accept" or "reject" plus the gate score rounded to 0.01. It accepts only if the gate score is at least the best gate score + step, where step is about max(0.01, 1/n_gate^(1/3) × 0.1). Every gate query is counted. Budget: about 1 gate query per 5 accepted dev steps, and at most about 100 for the whole run.
- **Sealed evaluation.** A separate command that a human runs at milestones. It writes to a sealed-results log. The agent never runs it.
- **Ledger.** `ledger.jsonl` in the real-benchmark directory, with one row per candidate. Accepted candidates are tagged in git (`hc/NNNN`).
- **Cache.** Cache v5/v7 proposals and MobileSAM embeddings per scan, so a full dev evaluation takes seconds. Then thousands of parameter trials become feasible.

## 5. Synthetic data: only with a validity gate

Synthetic data is allowed for training the learned stages (§6), but only in this form:

- **Build it from real parts.**
  - Use cutouts of real prints, taken *only from dev-pool scans* so nothing leaks.
  - Use real album-page and sleeve textures cut from empty areas of real scans.
  - Use real scalloped and white borders.
  - Paste with the Simple Copy-Paste method (Ghiasi 2021), and add scanner-noise, JPEG and lighting augmentation.
- **Validity gate.**
  - Score N detector variants on both the synthetic set and the real dev pool. Use v3, v4, v5, the removed v6 (from git `8e96408`), v7 and several Optuna variants.
  - Synthetic results may *rank candidates* only if Kendall τ is at least 0.6.
  - **v6 is the canary.** A valid synthetic set must rank v6 below v5. The current synthetic suites rank it above.
- **Training rule.** Pretrain on synthetic data, then fine-tune on real dev data. Report the "real-only" and "synthetic + real" variants side by side with group-k-fold. Keep synthetic data only if it helps out-of-fold.

## 6. Phase 2 — The run: staged search space

Run these in order. Each stage starts from the incumbent of the previous one.

| Stage | What changes | Targets error mass | Method |
|---|---|---|---|
| S1 | v7 numeric constants (about 20–40 thresholds and margins) | all | Optuna, multi-objective (BQ against runtime). Run TPE first, then CMA-ES on the best region. Objective: out-of-fold group-CV mean − 0.5·std. |
| S2 | **Learned proposal scorer.** A gradient-boosted model, such as LightGBM or sklearn HistGB, predicts the IoU of each proposal with the ground truth. Features: geometry, edge step, sharpness, interior detail, MobileSAM score, overlap, and the relative ghost features. | missed and extra (40%) | Train on all proposals from the dev pool, about 170+ positives plus many negatives. Score with group-CV. Then search the NMS and threshold on top. |
| S3 | **Learned edge refiner.** For each accepted box, a small CNN predicts the inner-photo edge offset per side, or 4 corner heatmaps, from a deskewed crop. MobileNetV3 or ResNet18, Apache/BSD license, ONNX. | clipped and shifted (30%) | Each print gives 4 sides as samples, with heavy augmentation, plus the validated synthetic set. Keep the classical tightening as fallback when model confidence is low. |
| S4 (optional) | **Learned proposal source.** A small oriented-box or segmentation net is added as another proposal stream, with S2 arbitrating. | missed | YOLO11n-obb is about 120 ms on CPU, but its license is AGPL-3.0, so check compatibility with the GPLv3 distribution. Alternative: a permissive segmentation net plus `minAreaRect`. |
| S5 | **Agent-driven code edits** (autoresearch-style). An agent proposes code changes to the detector modules only. | anything | Use the same harness and acceptance rule. Each attempt has a fixed budget. The agent sees dev per-scan results and failure overlays, but never gate or sealed per-scan results. |

Why this order: S1 is cheap and shows the noise floor in practice. S2 and S3
use far more of the scarce labels than an end-to-end detector would, because
every proposal or side is a training sample. Free-form code edits (S5) overfit
the most easily, so they come last and under the strictest gate.

## 7. Guardrails against fooling ourselves

- The optimizer never sees per-scan gate or sealed results. It never edits the evaluator, the manifest or the splits.
- The gate query budget is enforced in code. When it runs out, collect a new gate set; do not reuse the old one.
- **Complexity budget.** Each accepted change records the parameters and code lines it added. Changes that only special-case named dev scans are rejected in review.
- **Milestones.** These come after S1, after S2, after S3, and at the end. At each milestone a human runs the sealed evaluation. If the sealed set is clearly below the gate, the gate is overfit: retire it and promote fresh data.
- **Default change.** As now, change the shipped default only on sealed-set evidence, and update `docs/specs/detector-v7.md` (or a v8 spec) in the same commit.

## 8. Preparation checklist (before starting the run)

1. [ ] Collect and label new scans to the §3 targets, prioritizing new albums and print types.
2. [ ] Manifest v2 (`group`, `tier`, hard negatives) and the exporter from approved projects.
3. [ ] Harness: read-only evaluator, group-CV, paired bootstrap, ladder gate with query budget, ledger, proposal/embedding cache, runtime check.
4. [ ] Restore v6 into a scratch module, *only* to use it as the canary for the synthetic validity gate.
5. [ ] Real-parts synthetic generator plus the validity-gate report.
6. [ ] Make the S1 parameter surface explicit, by moving v7's constants into one config object.
7. [ ] S2 feature extractor and training script, with a group-CV baseline.
8. [ ] A dry run of the whole loop for about 1 hour, to check the throughput and the ledger.

## 9. Harness usage (`benchmarks/hillclimb/`, implemented 2026-11-08)

Run everything as `uv run python -m benchmarks.hillclimb <command>` from the repo root
(`benchmarks` is a package; `optuna` is in the `bench` dependency group, installed by default).
Private data and state live under `~/.scansplitter/real-benchmark/` (override with
`SCANSPLITTER_REAL_BENCHMARK_DIR`); the state dir is `hillclimb/` there.

| Command | Purpose |
|---|---|
| `build-manifest` | `manifest-inner.json` to `manifest-v2.json`. Group = project id; all 40 cases go to `dev` (groups 6d449e, 959d49, 47e12e, extra). Refuses to overwrite without `--force`. |
| `export-project --project ID --group G --tier T` | Add the approved / auto-approved scans of a project as cases. Tier is mandatory (never defaulted, never auto-assigned to gate/sealed). Refuses a group that already lives in another tier. |
| `evaluate [--config JSON] [--detector D] [--per-scan]` | Dev tier only. Per scan: BQ, F1@.5, F1@.85, count, coverage, tightness, error class (ok/missed/extra/clipped/shifted/loose). Aggregates: mean BQ, zero-edit rate, error-mass breakdown, runtime p50/p95. Appends an `evaluated` ledger row. |
| `compare` / `accept` | Dev acceptance rule (section 4, rules 1 to 4) against the incumbent (`incumbent.json`, default v7 defaults). `accept` also writes a ledger row, optionally queries the gate (`--use-gate`), updates the incumbent and tags git `hc/NNNN` (`--tag`). `--synthetic-guard` adds the optional synthetic check. |
| `gate [--baseline]` | Ladder gate. Prints only `accept|reject <score>` (rounded to 0.01). `--baseline` records the first rung. Budget 100 queries (`--budget` to change), enforced in `gate_state.json`; every query counts, also when it crashes. |
| `sealed --confirm-human-milestone` | Human milestone only. Full per-scan results, appended to `sealed_log.jsonl`. |
| `verify` | Check protected-file hashes. `verify --update --human` re-pins them after a reviewed change. |
| `optimize-s1` | Optuna study over the v7 space (`v7_space.py`), SQLite-resumable. |
| `ledger` | Show recent ledger rows. |

A candidate is a detector id plus a JSON config: `v3`, `v4`, `v5`, `v7` (config = `V7Config`
overrides), or `module:function` (config = kwargs).

Notes on the implementation:

- **Manifest.** Each case has `group`, `tier`, optional `negatives` (`{kind: ghost|border|empty_sleeve, rect}`) and `annotation_status`.
  The manifest stores a sha256 of the sorted `(id, tier, group)` list. Every loader verifies it, so a hand edit of a tier fails.
- **Annotation status.** `inner_photo_verified` marks the hand re-annotated cases. `manifest-inner.json` was re-annotated by hand from the approved project boxes; no script for it exists. Project boxes are looser (they include the print border), so exports default to `project_boxes_unverified`. Review them before relying on them.
- **Cache.** The prediction cache is keyed by image sha, detector id, config hash and a hash of `detector.py` and `detector_v7.py`. The MobileSAM *encoder* output depends only on the scan, so it is cached per scan (npz keyed by the sha of the encoder input, with the encode time stored). Gate and sealed evaluations are never cached to disk.
- **Speed.** A full dev evaluation (40 scans, 90 MP each) takes about 19 s of wall time with 6 workers on a warm embedding cache, and about 32 s cold. A fully cached repeat takes under 1 s. The scans are 90 MP, so JPEG decoding and memory bandwidth, not the SAM encoder, dominate; the embedding cache saves little. Scaling beyond about 3 workers is poor.
- **Runtime.** Per-scan runtimes measured in the parallel pool are inflated about 3x. `compare` / `accept` therefore judge the 2.5 s p95 limit on a serial re-timing. The S1 study uses a constraint relative to the default's parallel p95 (`RUNTIME_RATIO_LIMIT`).
- **Integrity.** The evaluator, metrics, stats, gate, sealed, manifest loader, cache, guard, CLI, `benchmarks/evaluate.py` and `benchmark_metrics.py` are hash-pinned in `protected_hashes.json`. `tests/test_hillclimb.py::test_protected_files_unchanged` and the `gate` / `sealed` / `accept` commands enforce it. This stops accidental edits; a determined agent could also edit the hash file, so CI and review must watch that file.
- **Gate leakage.** `gate_state.json` holds only rounded scores. An agent that can read the file system can still read it; run agents without access to `~/.scansplitter/real-benchmark/` outside the CLI when that matters.
- **Error classes.** One class per scan, assigned by priority: more unmatched wanted prints than extras is `missed`; the reverse is `extra`; equal non-zero counts are `shifted`; with everything matched, clearly lower coverage than tightness is `clipped`, the reverse is `loose`, otherwise `shifted`. Error mass is the sum of (1 − BQ) over scans of a class. The program's per-box breakdown in section 1 is not reproduced exactly.
- **S1 objective.** Group-CV mean BQ minus 0.5 · std over folds. Nothing is trained in S1, so the folds are just a stability penalty over the same predictions. With fewer than k groups the folds fall back to leave-one-group-out with a warning (dev currently has 4 groups).
- **Not done.** The 50 MB model-size check exists in the rule but nothing supplies `model_bytes` yet. The v5 constants that v7 reuses beyond the two v5 knobs in `V7Config` are not threaded (v5 internals are not clean to thread). Real-parts synthetic data and the v6 canary (items 4 and 5) are not part of this harness.
