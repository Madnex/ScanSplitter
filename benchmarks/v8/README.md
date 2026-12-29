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

## DINOv2 Small follow-up, 2026-12-29

On Vulcan the compact CPU model reached the historical cloud hybrid's count
accuracy on dev. That cloud reference used a different pipeline and was
measured earlier. These numbers do not estimate the performance of today's
GridZoom presets. The page-level mean weights each scan equally.

| Detector on 185 dev scans | Mean BQ | Fold BQ mean ± SD | Correct count | Zero edit | F1@.5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| v7 default | 76.53% | 76.26 ± 6.57% | 118 | 41 | 80.67% |
| DINOv2 with 2%–80% limits | 93.51% | 93.28 ± 3.03% | 176 | 115 | 94.76% |
| DINOv2 with adaptive filtering | 94.34% | 94.16 ± 2.07% | 180 | 115 | 97.82% |
| Historical Haiku hybrid | 95.1% | — | 180 | — | — |

The reference is the overview + snap + tighten experiment with the tissue
rule in `docs/specs/llm-hybrid-detector.md` on `feat/detector-accuracy`.
Both local variants use the same out-of-fold predictions. Adaptive filtering
uses mean predicted interior probability to admit very small prints and
reject weak candidates. Standard adds the app's explicit output limits.
Neither changes the product defaults.

The adaptive variant gained 17.82 BQ points vs v7 (paired scan bootstrap
95% interval +15.04 to +20.73). Worst loss was 11.79 points. All five
count errors were on crowded layouts or photographs of albums. The
18-print and 48-print cases remain particularly hard. Per-page scores
can hide substantial errors on these layouts. The hand-designed filters
were iterated on dev and can overfit, even though no learned head saw the
albums on which it was scored.

The 1,120 px encoder uses intermediate features from DINOv2 blocks 4, 8
and 12. The frozen backbone is shared across folds. Each independently
trained mask head reuses the pilot optimizer. Postprocessing searches for
a common edge angle, snaps each side and tightens borders. It also checks
for matching portrait windows, oval openings, empty mounts, cutouts and
washed-out photos behind a neighboring tissue sheet. These rules can
mistake genuinely faded prints for unwanted background.

The encoder is stored in float16 and loaded into a float32 model for CPU
inference. Encoder and one head total 44,375,862 bytes, excluding Python
and dependencies. Median 1.39 s and p95 2.24 s on Vulcan sum serial
per-scan CPU mask prediction and a separate timed grayscale + geometry
pass. Timings use six Torch threads and one OpenCV thread and exclude
decoding, model loading and scoring. The development run was on mixed
scan sizes. The model requires optional PyTorch packages.

### Reproduce the DINOv2 run

Use the private dev manifest and populate the v7 prediction cache as above.
Use a fresh scratch directory on External (about 3 GB of feature data).
Torchvision, timm and PyTorch are isolated from the application environment.
The public checkpoint is SHA-256 verified before loading. No uploads are
needed. The experimental model files stay outside git.

```sh
scratch=$(mktemp -d /Volumes/External/tmp/ss-dino.XXXXXX)
run="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb/v8-dino-replication"
(
  export UV_CACHE_DIR="$scratch/cache" TORCH_HOME="$scratch/torch"
  run_experiment() {
    local module="$1"
    shift
    uv run --with torch==2.16.0 --with torchvision==0.29.2 --with timm==1.0.32 python -m "benchmarks.v8.$module" "$@"
  }
  curl -fsSL 'https://dl.fbaipublicfiles.com/dinov2/dinov2_vits14/dinov2_vits14_pretrain.pth' -o "$scratch/dino.pt"
  run_experiment transfer "$scratch/features" "$scratch/dino.pt" --device mps
  run_experiment heads "$scratch/features" "$run" --device mps
  run_experiment heads "$scratch/features" "$run" --device mps --full
  run_experiment inference "$scratch/dino.pt" "$run"
  run_experiment study "$run"
  run_experiment guard "$run"
)
```

Use `--device cpu` for training without Apple Silicon. Keep the run directory
and delete the scratch directory after the run. The report uses only held-out
CPU masks. The separate `full.pt` head uses all dev labels and is reserved
for independent inputs. Use `benchmarks.v8.candidate.detect(pil_image,
directory=run)` with a trusted local run directory for those inputs. The
adapter returns the same DetectedRegion objects as v7. For application-style
limits pass `min_area_ratio=0.02, max_area_ratio=0.8`.

### Independent checks

The full-dev head improved micro box quality over v7 on each synthetic
regression suite. These are checks for regressions, separate from the
real-scan accuracy estimates.

| Synthetic suite | Scans | v7 | DINOv2 |
| --- | ---: | ---: | ---: |
| scansplitter | 10 | 92.72% | 97.26% |
| robust-dev | 47 | 83.43% | 96.92% |
| robust-holdout | 47 | 88.84% | 94.85% |

### Try a single scan locally

Only `encoder.pt` and `full.pt` are needed in the run directory. With the
optional dependencies installed, this prints rotated rectangles without
writing any crops or sending scans to a provider.

```sh
.venv/bin/python - "$run" /path/to/scan.jpg <<'PY'
import sys
from PIL import Image
from benchmarks.v8.candidate import detect

with Image.open(sys.argv[2]) as image:
    for region in detect(image, directory=sys.argv[1]):
        print(*region.center, *region.size, region.angle)
PY
```

### Real album gate

The first adaptive DINOv2 candidate scored **0.87** on the locked real
album gate, compared with historical scores of 0.57 for v7 and 0.94 for
the cloud hybrid. The ladder rejected it. Only the rounded aggregate is
available. No per-page diagnosis can be inferred from that score. The
sealed set was not queried. Keep v7 as the shipped default.

### Scale and orientation study

After the gate evaluation, compare the frozen first candidate with a second
head trained using randomized selection between two views per scan. The extra
view has a deterministic quarter-turn plus small skew, scaling, translation,
padding and brightness variation. Both views use the original album split.
Only training indices enter the optimizer. Test on both the unmodified page
and its alternate view, always using the fold-specific head. This diagnostic
uses cached features from the original backbone before compact CPU export.
The transformed view is a stress test and does not count as another label
or independent album.

With the same scratch directory and function as above, before cleanup, allow
another 3 GB for the second feature cache.

```sh
trial="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb/v8-augmented-replication"
run_experiment transfer "$scratch/alternate" "$scratch/dino.pt" --device mps --augment
run_experiment heads "$scratch/features" "$trial" --device mps --augmented "$scratch/alternate"
run_experiment compare_views "$scratch/alternate" "$run" "$trial"
```

| 185 out-of-fold scans | Original training | With alternate views |
| --- | ---: | ---: |
| Original scans, mean BQ | 94.35% | 93.84% |
| Original scans, correct count | 180 | 175 |
| Original scans, zero edit | 115 | 118 |
| Transformed scans, mean BQ | 89.47% | 88.90% |
| Transformed scans, correct count | 151 | 142 |
| Transformed scans, zero edit | 97 | 91 |

No improvement in the primary metric. The paired 95% intervals for the
change in mean BQ included zero on both views. The augmented heads remain
a dev experiment. No further gate query was made.
