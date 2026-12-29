# Local photo detector pilot

This is an offline experiment. It does not register a product mode or change v7.
Only the verified manifest's dev tier is used. Each of five folds holds out
whole albums. The pretrained ImageNet MobileNetV3 Small backbone stays frozen
in eval mode, so only its features can be shared across folds. Each fold fits
a fresh convolutional head for 15 epochs on the training albums. The saved
checkpoint records both sets of IDs and the evaluator checks them before use.

Inputs preserve aspect ratio with bottom/right padding to 640 px. The head
predicts photo interiors at stride 8 using four scales of backbone features.
Masks are inset by 1.5 cells per side to separate adjacent photos. Connected
components yield rotated boxes, expanded to undo the inset. Refinement searches
both directions for straight edges and uses v7's inner-border tightening.

## Reproduce from the repo root

Use a fresh output directory and keep the optional training packages outside
the application environment. On Vulcan use External for the temporary uv and
Torch caches. Torchvision downloads public ImageNet weights on first use.
No scan leaves the machine. Use CPU instead of MPS on non-Apple hardware.

```sh
uv run python -m benchmarks.hillclimb verify
uv run python -m benchmarks.hillclimb evaluate --detector v7 --no-ledger
run="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb/v8-replication"
scratch=$(mktemp -d /Volumes/External/tmp/ss-v8.XXXXXX)
(
  export UV_CACHE_DIR="$scratch/cache" TORCH_HOME="$scratch/torch"
  uv run --with torch==2.16.0 --with torchvision==0.29.2 python -m benchmarks.v8.train "$run" --device mps
  uv run --with torch==2.16.0 --with torchvision==0.29.2 python -m benchmarks.v8.evaluate "$run"
)
```

Remove the temporary scratch directory after the run. Keep the five small
checkpoints and aggregate report together. Evaluation uses the default v7
prediction cache and runs the learned models serially on CPU (four Torch
threads, one OpenCV thread). Times include preprocessing through box output,
excluding file decoding, loading weights and scoring. No model is trained
on all dev pages or exported for distribution.

## Reading the report

- `mobile` measures unconstrained proposals. The recovered count tests whether
  any proposal reaches IoU 0.5 for each v7 miss, without one-to-one assignment.
  All scored variants use the standard harness matching.
- `refined` adds edge snapping and tightening. `limited` then applies the same
  2%–80% area bounds as default v7. `supported` also requires mean predicted
  probability of at least 0.8 inside the inset rectangle.
- `supplement` adds raw predictions with IoU below 0.05 against every v7 box.
  This tests a simple merge without running a learned selector.
- `mean_bq` weights each scan equally. Fold means and population standard
  deviations weight albums indirectly through the five split sizes.
  The paired bootstrap is by scan. All results are exploratory dev estimates.

## Pilot results on Vulcan, 2026-12-29

185 dev scans from 29 album groups, MPS training and CPU evaluation. All
values below are percentages. Large regressions count scans losing more
than 15 box-quality points relative to default v7.

| Variant | Mean BQ | Fold BQ mean ± SD | Zero edit | Count correct | F1@.5 | Large regressions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v7 | 76.53 | 76.26 ± 6.57 | 22.16 | 63.78 | 80.67 | — |
| mobile | 78.78 | 78.33 ± 9.48 | 21.08 | 61.62 | 86.44 | 42 |
| refined | 81.89 | 81.44 ± 8.61 | 31.35 | 61.62 | 86.68 | 36 |
| limited | 83.21 | 82.81 ± 7.24 | 34.05 | 68.65 | 85.77 | 27 |
| supported | 69.60 | 69.55 ± 5.04 | 25.41 | 37.84 | 73.59 | 62 |
| supplement | 77.12 | 76.58 ± 7.67 | 20.54 | 58.92 | 81.77 | 28 |

Raw proposals cover 153 of 196 v7 misses before applying area limits.
The limited variant's paired mean gain was 6.68 points (95% bootstrap
interval +3.48 to +10.05). CPU median was 152 ms and p95 was 756 ms.
The 27 large regressions fail the dev rule. No gate or sealed query.
Extra detections account for 48% of remaining error mass. A follow-up
could learn to reject extra boxes using edge evidence and layout context,
with training examples generated out of fold inside each training split.
