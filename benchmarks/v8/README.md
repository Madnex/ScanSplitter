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

#### Second query, 2026-12-30

The `v8-portrait-01` configuration (detector code at `c9c99d5`, combined
area limits) scored **0.89**, up from 0.87, against 0.94 for the cloud
hybrid. The ladder rejected it. This is query 4 of 100. The exact config
is in `hillclimb/v8-gate-02/config.json`. Before the query, the same
adapter and evaluator reproduced all 68 public page scores. The sealed
set was not queried. Dev and public results do not establish release
readiness. Keep v7 as the default.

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

## Internet Archive study, 2026-12-29

The [Internet Archive](https://archive.org/) supplied 69 additional page
scans from 14 albums marked [Public Domain Mark 1.0](https://creativecommons.org/publicdomain/mark/1.0/)
in the source metadata. Examples include the [Clift album](https://archive.org/details/Clift43252),
[Morton family album](https://archive.org/details/cua_000502), and
[Cuffe Ranch album](https://archive.org/details/calopmwf_000002).
The sample was selected for layout diversity. It includes faded prints,
black mounts, captions, overlapping prints, grids, and three negative pages.
One repeated back cover was excluded. The 252 boxes are agent prelabels
placed from page grids and refined with classical edge snapping before
scoring. They have been visually checked but lack human review. They are
unsuitable for gold evaluation. No source JPEG matched an existing catalog
SHA-256. This does not rule out differently encoded copies.

The separate `v8-archive-01/pages.json` includes the source URL, attribution,
license link, leaf number, SHA-256, dimensions and rotated boxes for each
local JPEG. Keep it alongside the images. These pages were never added to
the locked benchmark or app catalog.

Two five-fold studies use album groups. On the archive pages, compare
the existing full-dev head to a new one trained on dev plus the other
archive folds. On original dev pages, compare each original held-out
head to a new one trained on the same training albums plus all archive
pages. Features are cached before compact export. The reference head never
sees a test album during fitting.

| Evaluation | Original mean BQ | Expanded mean BQ | Correct count | Zero edit |
| --- | ---: | ---: | ---: | ---: |
| 69 archive pages | 92.32% | 92.38% | 65 → 64 | 42 → 38 |
| 185 dev pages | 94.35% | 94.14% | 180 → 178 | 115 → 122 |

The paired scan bootstrap 95% intervals for the change in BQ were
−1.49 to +1.71 percentage points on archive and −0.75 to +0.24 on dev.
The expanded heads did not establish a generalization improvement. Keep
the original weights. Neither protected tier was queried for this study.

To repeat, use the DINOv2 environment and function above with a new feature
directory on External (about 4 GB). Here `run` is the original DINOv2
run including the fold heads and `full.pt`.

```sh
archive="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb/v8-archive-01"
trial="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb/v8-archive-replication"
run_experiment transfer "$scratch/combined" "$scratch/dino.pt" --device mps --archive "$archive"
run_experiment archive_study "$scratch/combined" "$archive" "$run" "$trial" --device mps
```

### Exploratory filter follow-up

With the original weights, `archive_filter=True` in the candidate adapter
rejects a lone weak mask only when its contrast and border evidence are
also low. The cutout rule now keeps high-contrast photo candidates in
this variant. A decorated cover and two photos with pale backgrounds
prompted these changes. The filter was tuned on the archive sample, so
the resulting 94.21% BQ, 67/69 correct counts and 44/69 zero-edit pages
are exploratory. The original dev set retained 94.35% BQ, 180/185 correct
counts and 115/185 zero-edit pages with cached features. This is separate
from the compact CPU run. The follow-up results are in `filters.json` in
the first study directory and under `filtered` in new study reports.
The production detector and candidate defaults are unchanged.

## Learned crop boundaries and dense grids, 2026-12-29

The opt-in candidate takes `boundary_directory` pointing to the new run.
Use `archive_filter=True` for the configuration below. The base model is
unchanged. A 1D convolutional network predicts the location of each print
edge from grayscale strips sampled perpendicular to it. Training shifts
the sampling window around each annotated edge. At inference the posterior
median can move a side up to 12% of the box dimension. Ignore shifts of
0.5% or less. Before this pass, repeated small mask components can suggest
a dense grid. Require strong support in at least 80% of cells and some
local mask evidence in each recovered cell.

| 185 dev scans | Mean BQ | Correct count | Zero edit | F1@.85 |
| --- | ---: | ---: | ---: | ---: |
| Compact DINOv2 + archive filter | 94.34% | 180 | 115 | 89.24% |
| Grid alone | 94.76% | 182 | 115 | 91.03% |
| Edge model alone | 95.03% | 180 | 128 | 90.43% |
| Both | 95.46% | 182 | 128 | 92.20% |
| Both with 2%–80% area limits | 94.22% | 177 | 127 | 87.35% |

Both together improved all five fold means. The paired scan bootstrap
95% interval for the mean gain was +0.52 to +2.08 points. Worst loss
was 10.57 points vs the filtered baseline and 10.83 vs v7. Grid recovery
triggered on only two scans across both collections, correcting counts
from 3 to 18 and 40 to 48. This result is sensitive to the mix of layouts.
The model files total 44,477,908 bytes. Estimated CPU p95 was 2.27 s
using cached per-scan CPU inference times plus newly timed grayscale
conversion and postprocessing, excluding file decoding. The synthetic
guard passed all three suites. See the run's separate `guard.json`.

On 69 archive scans, mean BQ rose from 94.21% to 94.73% and zero-edit
pages from 44 to 50. Counts stayed at 67 correct. The compact encoder
and segmentation head ran on MPS here. No archive labels entered the
edge training. Both collections informed design choices, including the
offset prior. These are exploratory results. No new gate or sealed query
was made. The earlier 87% gate score applies only to the earlier model.

A second edge pass reduced dev BQ to 95.39% and left archive BQ flat.
Taking tighter masks at 95% confidence when borders were weak fixed a
dark mount but lost about 15 points on another page. Neither is enabled.
Loose boxes still account for 55% of dev error mass. A useful next test
is to rank competing crop boundaries using both the image and the mask,
with training proposals generated within each training fold.

To reproduce, use the DINOv2 environment, base run and archive above.
Start with a fresh trial directory. Add `--reuse` to rescore saved edge
weights after checking the fold IDs. Heads 0–4 exclude their test albums.
Head 5 uses all dev albums and is for external evaluation only.

```sh
trial="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb/v8-boundary-replication"
run_experiment boundary_study "$run" "$archive" "$trial" --device mps
run_experiment guard "$run" --boundary "$trial"
```

## Frozen public test sample, 2026-12-29

`v8-blind-01.zip` beside the runs on External contains 68 JPEGs, a
label overview, a manifest and its SHA-256. Unzip alongside the model
directories. The 18 new [Internet Archive](https://archive.org/) items
carry Public Domain Mark 1.0 in their metadata. The manifest records
per-image source links, attribution, leaf, checksum and rotated boxes.
This is a convenience sample of historical albums, scrapbooks and
illustrated photo books. Some institutions and families may recur.

Selected items from a search for public-domain-marked photo albums
before looking at predictions. Requested zero-based leaves 6, 11, 16
and 21 from each. Dropped one repeated scan from ms-434-001 and three
from scrapbook_lb. No exact matches or 63-bit DCT hash distances ≤8
against 328 catalog images and 69 prior archive pages. This cannot
exclude every differently scanned or cropped copy.

The 177 boxes are agent prelabels. They were placed on page grids,
refined with a separate grayscale gradient search and visually checked
before running any detector. Count visible photo cutouts, oval openings
and printed photographs. Collages, obscured edges and irregular cutouts
especially need human review. Preserve the frozen original for comparisons.
Do not use these pages to train or tune models. The protected benchmark
and its query budget are separate.

Run in the DINOv2 environment above with a new output directory.

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
run_experiment blind_study "$root/v8-dino-01" "$root/v8-boundary-01" \
  "$root/v8-blind-01" "$root/v8-blind-replication"
```

| Adaptive local variant | Mean BQ | Correct count | Zero edit | F1@.85 |
| --- | ---: | ---: | ---: | ---: |
| Original compact v8 | 89.10% | 60/68 | 44/68 | 78.41% |
| With archive filter | 89.10% | 60/68 | 44/68 | 78.41% |
| Filter + grid + boundaries | 89.14% | 60/68 | 42/68 | 81.25% |

The paired change was +0.05 points (95% interval −0.59 to +0.74,
10,000 resamples of whole albums). Combined BQ was 82.92–94.23%
at 95% confidence under that bootstrap. With 2%–80% area limits
the mean fell to 89.00%. Combined CPU p95 was 1.27 seconds excluding
file decoding and model load. Scores include eight negatives, two of
which triggered false detections. Mean BQ was 95.45% on 24 single-print
pages and 88.08% on 36 multi-print pages. Illustrated collages and small
cyanotype cutouts were difficult. The sample has no paired cloud run.

## Claude Code comparison on the frozen sample, 2026-12-30

The benchmark-only adapter runs GridZoom's overview, crop rendering,
refinement and conversion to rectangles with Claude Code 2.1.358 on a
Claude Max login. It passes only prompts, captions and rendered public
images to restricted sessions with tools disabled. The CLI supplies the
model responses in place of the app's OpenRouter transport. No API key
or Gemini run is involved. The CLI and the production service may handle
images and model settings differently.

Use the original unpacked test directory with its local `scores.json`.
To rescore existing predictions offline on Vulcan, run

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
uv run python -m benchmarks.v8.claude_study "$root/v8-blind-01" "$root/v8-claude-01" --score-only
```

Omitting `--score-only` invokes Claude Code for missing responses and
uses subscription capacity. A fresh comparison needs a new empty output
directory. Identical calls share a cache, including the Haiku overview
for the mixed preset. Run times therefore aren't comparable. The scorer
checks the pinned manifest, image hashes, page order and preset identity.
It requires all 272 results. It also recomputes scores using the app's
2%–80% area limits. Both sets of per-page scores are saved alongside the
aggregate report. The intervals for differences resample whole albums
in pairs using the same pages in each draw.

| Detector | Mean BQ | Correct count | Zero edit | BQ with area limits |
| --- | ---: | ---: | ---: | ---: |
| Opus 5.5 | 94.94% | 64 | 55 | 94.28% |
| Sonnet 5.5 | 93.82% | 66 | 46 | 93.21% |
| Local v8 with boundaries | 89.14% | 60 | 42 | 89.00% |
| Haiku 5.5 overview + Opus 5.5 refinement | 54.78% | 37 | 18 | 54.70% |
| Haiku 5.5 | 48.10% | 43 | 13 | 47.81% |

All configurations completed 68 pages. Two Sonnet pages needed retries
after unparseable responses. No valid result was selected by score.
Opus gained 5.80 points over local (paired 95% interval +0.61 to +11.98).
Sonnet gained 4.68 points (−0.83 to +11.17). All Claude variants passed
the eight negative pages. Local returned boxes on two, accounting for
2.94 points of the overall gap. Among the 60 positive pages local reached
91.03% and Opus 94.27%. Of 36 multi-print pages, the respective means
were 88.08% and 92.64%. These are exploratory subgroup results on
agent prelabels. Haiku's overview sometimes used the displayed image
scale instead of the original pixel grid. The mixed preset can only
refine crops around proposed boxes. These results do not evaluate the
older Haiku hybrid, which used a different coordinate convention.

## Empty pages and complex layouts, 2026-12-30

The opt-in candidate at `1758259` adds `enhanced=True` to the boundary
experiment with `archive_filter=True`. Model weights and size are unchanged.
It checks page and crop contrast, the number of high-confidence mask cells
and print-edge strength before accepting a page. On crowded pages it looks
for aligned, similarly sized faint neighbors, checks for tissue, and drops
weak border outliers. For overlapping pairs it requires two distinct,
sharper interiors. A textured dark image inside a bright mount and an
oval opening with a sharp rim have separate geometric checks.

The original dev set has no empty pages. The new `v8-covers-01` directory
on External contains 24 agent-labeled negatives from 12 of the previous
Internet Archive albums. Visually screened leaves 0, 1 and 2 of all 14
development albums, retaining covers, endpapers and other photo-free
pages after excluding an exact duplicate. The manifest includes sources,
licenses and SHA-256 hashes. The 69 original pages and 24 negatives
informed the rules. Neither collection is a fresh test.

Using the DINOv2 environment and existing directories on Vulcan, run

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
trial="$root/v8-evidence-replication"
run_experiment evidence_study "$root" "$trial" --device mps
run_experiment guard "$root/v8-dino-01" --boundary "$root/v8-boundary-01" --enhanced-output "$trial"
```

The study checks fold IDs and reuses out-of-fold CPU masks on dev.
The archive and covers use MPS for the segmentation model. The public
test uses CPU inference and checks that the original local scores
reproduce before comparison with the saved Claude Code results.
No new cloud calls or protected-tier queries are needed.

| Collection | Previous mean BQ | Enhanced mean BQ | Correct count | Zero edit |
| --- | ---: | ---: | ---: | ---: |
| 185 dev scans | 95.46% | 95.84% | 182 → 184 | 128 → 131 |
| 69 archive scans | 94.73% | 96.10% | 67 → 68 | 50 → 51 |
| 24 additional negatives | 87.50% | 100% | 21 → 24 | 21 → 24 |
| 68 frozen public scans | 89.14% | 90.62% | 60 → 61 | 42 → 43 |

The development comparison passed the paired checks and the separate
synthetic guard. Estimated dev CPU p95 was 2.29 s. CPU p95 on the public
test was 1.89 s excluding file decoding. With explicit 2%–80% limits,
public BQ was 90.48% with 60 correct counts.

The previous public results motivated the work. The rules were frozen
before this rerun. Two test pages improved and the rest were unchanged.
One fewer false positive page brought empty-page accuracy to 7/8.
Single-print BQ stayed at 95.45%. Multiple-print BQ moved from 88.08%
to 88.10% from one nine-photo page. The archive layout improvement
came from just two dark pages in one album. Generalization remains
uncertain. Paired 95% album bootstrap intervals on the public sample
were 0.00 to +4.57 points for the local improvement and −0.39 to +10.23
for the remaining 4.32-point Opus lead. Preserve this sample for reporting,
and use separate development data for any further changes.

## Learned photo verification, 2026-12-30

The candidate at `131f91f` adds a 4,740-byte NumPy weight file. Pass
`verifier_path` pointing to `full.npy` along with the enhanced boundary
configuration. It reuses the 1,152 DINOv2 channels from the segmentation
pass. Each proposed crop contributes an average of cells in the central
84% of its width and height, respecting orientation and page padding.
The verifier rejects the page only if every crop has a raw logit below
0.5. A crop with fewer than four cells keeps the page. A crop-by-crop
veto would have removed genuine portraits from crowded pages. The
page-level decision cannot fix individual boxes or remove a drawing
beside a real photo.

Training used 1,022 positive print regions and 4,375 negative windows
from 185 dev scans, 69 archive pages, 24 covers and 83 book pages.
Negative windows came from regular grids masked against the annotations.
The linear logistic model uses class balancing, L2 regularization and
feature normalization fitted within each training fold. Five folds keep
album siblings together, including covers. The grid and threshold were
assessed on development data. Only the full fitted verifier is used on
the external samples. Repeating training on Vulcan produced identical
weights.

The additional book scans came from Internet Archive items marked
Public Domain Mark 1.0, with provenance and hashes in each pages.json.
The development set `v8-drawings-01` has 21 books (leaves 4, 7, 10, 13,
one duplicate removed). The separate `v8-woodcuts-01` has 13 other books
(leaves 15, 21, 32, 40). Both include text and blank pages alongside
illustrations. All were visually screened as photo-free by the agent.
Neither external set shared a group or image ID with verifier training.

| Collection | Pages with false detections before | After |
| --- | ---: | ---: |
| 83 development book pages, out of fold | 27 | 6 |
| 52 external book pages | 11 | 2 |
| 8 empty pages in the frozen album sample | 1 | 0 |

On the external books the paired 95% book bootstrap interval for the
gain in correct rejections was +5.77 to +30.77 points. No dev, archive
or cover BQ changed. On the 68 frozen pages the only change was one
empty page. Mean BQ rose from 90.62% to 92.09% (change interval 0 to
+4.55 points), correct counts from 61 to 62 and zero-edit pages from
43 to 44. The saved Opus result leads by 2.85 points (interval −0.99
to +8.35). This sample has agent prelabels and has informed priorities.
It cannot establish parity. With standard area limits BQ was 91.95%.
Measured CPU p95 was 2.29 s excluding decode, during other benchmark
work. The synthetic guard passed vs v7. Compared with the enhanced local
predecessor, robust-dev and robust-holdout micro BQ fell by 0.32 and
0.88 points respectively. Keep the verifier opt-in.

To repeat with the DINOv2 environment, use a fresh output directory.
The prior local and Claude Code reports are read from External.
No cloud inference or protected-tier queries are involved.

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
trial="$root/v8-verifier-replication"
run_experiment verifier_study "$root" "$trial" --device mps
run_experiment verifier_study "$root" "$trial" --external
run_experiment verifier_study "$root" "$trial" --woodcuts
run_experiment guard "$root/v8-dino-01" --boundary "$root/v8-boundary-01" --enhanced-output "$trial" --verifier-path "$trial/full.npy"
```

## Crop precision and neighboring prints

Frozen at `14bb14a` before scoring the 68 public pages. This opt-in
experiment adds `precision_directory` to the verified configuration.
Use `v8-precision-01` for that directory and keep the original boundary
directory and verifier path. No product defaults changed.

A second boundary classifier sees each training print at its annotated
angle and with two random angle perturbations (standard deviations 0.6°
and 1.3°). Both classifiers share one set of sampled strips. Average
their logits, leave convolution context beyond the search window, and
allow small median corrections on each side. The angle stays fixed.
On pages with multiple prints, allow one larger repair per print, up
to 45% of its original dimension from the original edge. This requires
a strong transition and a size supported by other prints. Reject repairs
that overlap a neighbor by more than 9% of the smaller box, and reject
expansions that disrupt center alignment. Unconditionally widening the
edge search hurt development quality.

The five held-out development folds use the original CPU mask predictions,
both corresponding edge heads and the verifier trained without that album.
The 69 archive pages use full segmentation and edge heads and held-out
verifier weights. The pretrained encoder ran on MPS for verifier features
and archive masks. Development p95 of 2.31 s combines saved CPU inference
with measured postprocessing, excluding image decode. The complete model
is 44,584,437 bytes. The synthetic guard passed against v7. Micro BQ rose
against the verifier by 0.85, 0.42 and 0.67 points on the original,
robust-dev and robust-holdout suites.

| Sample | Previous BQ | New BQ | Zero-edit pages | Correct counts |
| --- | ---: | ---: | ---: | ---: |
| Development | 95.84% | 96.22% | 131 → 140 | 184/185 |
| Exploratory archive | 96.10% | 96.16% | 51 → 52 | 68/69 |
| Frozen public | 92.09% | 92.24% | 44 → 44 | 62/68 |

The paired 95% album bootstrap intervals for the change in BQ were
+0.15 to +0.65 points on dev, −0.12 to +0.25 on archive and −0.25 to
+0.55 on the public sample. Counts were unchanged on every page.
The public run gained one zero-edit page and lost another. Tightness
rose from 93.77% to 94.09% while coverage fell from 96.72% to 96.55%.
All eight empty pages remained clear. CPU p95 was 1.62 s excluding
decode. Applying 2–80% area limits gives 92.10% BQ and 61 correct counts.

The saved Claude Code Opus result leads by 2.70 points (paired interval
−1.19 to +8.23) and 11 zero-edit pages. Summing paired BQ differences
on the six pages with incorrect local counts and dividing by 68 accounts
for 2.25 points of that gap. This descriptive breakdown includes geometry
errors on those pages. Prioritize missed prints and merged regions on
development data. The agent-labeled public sample has informed priorities
and cannot establish parity. No gate or sealed queries were made.

To repeat with the DINOv2 environment and existing verifier artifacts:

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
trial="$root/v8-precision-replication"
run_experiment precision_study "$root" "$trial" --device mps
run_experiment guard "$root/v8-dino-01" --boundary "$root/v8-boundary-01" --enhanced-output "$trial" --verifier-path "$root/v8-verifier-01/full.npy" --precision-directory "$trial"
run_experiment precision_study "$root" "$trial" --external
```

## Individual crop checks and small photo recovery

Opt-in experiment frozen at `63cb353`. Add `crop_directory` pointing to
`v8-crops-01` to the precision configuration. This also requires the page
verifier. The app and its area limits are unchanged.

The same frozen DINOv2 encoder sees individual 140 × 140 RGB crops, including
their original rotation relative to the predicted box. A linear classifier
trained on 1,022 positive and 1,712 negative regions uses the same held-out
album folds as the page verifier. Negatives include drawings, covers and
empty page regions. The zoom and page scores are logits, not probabilities.

* On pages with 3–10 detections, only consider removing a crop if another
  crop scores above 2. Require a negative zoom score plus either weak page
  context or a tilt over 15° from the nearest axis. Protect pairs after
  seeing genuine faint portraits removed in development.
* On pages with 1–10 detections, look for isolated silhouettes using closed
  Canny edges and deviations from local paper color. Limit new boxes to
  0.1–2% of the scan, exclude overlaps with existing boxes and check the
  surrounding paper. Require positive page context and a zoom score over 2.
  This cannot rescue a page the previous detector rejected entirely.
  The app's 2% minimum discards almost all such recoveries.

A diagnostic stress test puts two larger and three small prints on each of
40 illustrated book pages. Donors and backgrounds come from the same
held-out fold. The small prints alternate between rectangular and elliptical
shapes. This constructed test informed development and cannot establish
real album quality. At 0.5 IoU, matched photos increased from 77 to 130 of
200 and false positives fell from 24 to 15. Mean BQ rose from 50.02% to
70.55%.

For the first version (`v8-crops-01`), all 185 development scores and 69
archive scores stayed unchanged. Development p95 was 2.59 s on repeat,
over budget. Only one public page changed. The crop classifier removed one
of two floral decorations. The contour search added no photos. Mean BQ
rose from 92.24% to 92.45%, with 44/68 zero-edit pages. The diagnostic
gain on composites did not transfer to real small cutouts.

### Search the page verifier scores

The follow-up (`32bd60e`, `v8-crops-02`) reuses those same weights.
Apply the page verifier to each feature cell and average inside each
crop. For a linear classifier this gives the same score as classifying
the mean feature vector up to floating-point rounding. Use connected
regions above a logit of 1 as additional candidates. Require at least
five cells, contrast with surrounding paper, no substantial overlap and
the same 2% maximum size. Include part of the surrounding cells because
the threshold tends to leave only the object's core. This avoids
requiring an unbroken outline around an irregular cutout.

This version matched 147/200 photos with 17 false positives on the
constructed pages, for 74.01% BQ. Development BQ stayed at 96.22%.
The measured development p95 was 2.62 s, above the 2.5 s target.
This estimate uses cached CPU mask timings plus measured postprocessing,
including CPU crop embeddings. The page encoder for verifier features
ran on MPS. Model size including both verifiers was 44,589,177 bytes.

No individual development or exploratory archive score changed. The new
search produced the same public result as the first version. On the blue
album page it proposed the two smallest cutouts, but neither passed the
zoom check. Even with their reference boxes supplied, their zoom logits
were −0.28 and −0.68. The larger middle cutout occupies 2.6% of the page,
above the recovery range. The remaining false floral detection scored
+0.70 on the zoom check. Reducing the threshold for accepting all small
crops risks more confusion with illustrations. A useful next test would
train on real small, irregular prints and matched decorative negatives
from separate development albums.

Across 68 public pages, the two versions each matched 166 of 177 photos
at IoU ≥ 0.5, with five false positives (previously six). All eight empty
pages stayed clear. Counts were correct on 62 pages. The paired 95% album
bootstrap interval for the BQ change was 0 to +0.68 points. The saved
Claude Code Opus result led by 2.49 points (interval −1.20 to +7.55).
CPU p95 on this sample was 1.35 s excluding image decode. Standard area
limits gave 92.32% BQ. This is a repeatedly inspected, agent-labeled
sample, including examples that motivated the work. Neither version met
the development acceptance criteria. Both passed the synthetic guard
against v7. No gate or sealed tier was queried.

To reproduce the second version from the DINOv2 environment, with the
prior precision and verifier artifacts in place, use a fresh directory.
For the first version use commit `63cb353`. Both runs on Vulcan shared
the exact same fitted weights. Use `--reuse` to skip fitting.

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
trial="$root/v8-crops-replication"
run_experiment crop_study "$root" "$trial" --device mps
run_experiment crop_study "$root" "$trial" --device mps --stress
run_experiment crop_study "$root" "$trial" --external
run_experiment guard "$root/v8-dino-01" --boundary "$root/v8-boundary-01" --enhanced-output "$trial" --verifier-path "$root/v8-verifier-01/full.npy" --precision-directory "$root/v8-precision-01" --crop-directory "$trial"
```

## Retraining on archive portraits and decorative artwork

The new data is **partially labeled for crop classification**. Do not treat
unmarked regions as negatives or score whole-page precision on these
annotations. The two archives on Vulcan contain the selected JPEG pages
and a pages.json with source URLs, source rights metadata, checksums,
volume-level splits and agent-labeled boxes. The Internet Archive items
were marked public domain by their contributors. Each split keeps whole
volumes together. The loader rejects overlap by item ID or image hash
with existing dev and public collections, and between the new datasets.

| Collection | Pages | Volumes | Training crops | Test crops |
| --- | ---: | ---: | ---: | ---: |
| v8-portrait-data-01 | 76 | 19 | 172 photos, 94 other | 59 photos, 16 other |
| v8-cutout-data-01 | 34 | 6 | 170 photos, 13 other | 18 photos, 4 other |

Examples include [Charlotte Roese's album](https://archive.org/details/cmlpl_000893),
[the 1919 BCHS yearbook](https://archive.org/details/1919-bchs-yearbook),
[The Floral Art of Japan](https://archive.org/details/Conder47799) and
[architectural ornaments](https://archive.org/details/1872ArchitecturalOrnamentsPapierMacheCompany).
The second collection adds 122 training photos below 2% of their page.
Many are from the same few books. Printed yearbook portraits are a harder
layout task than isolated rectangular prints in conventional albums.

The first run (`e7259b3`, `v8-portrait-01`) added the first collection to
the existing 2,734 training regions. The second (`7f88724`,
`v8-portrait-02`) used both. The encoder, proposal rules and thresholds
stayed fixed. Both runs fit five album-held-out classifiers for the
original dev and archive evaluation and one full classifier for independent
inputs. The 97 new test crops from eight volumes never enter fitting.
The six first-round test sources had already been evaluated once.

On 449 new training crops, five-fold validation by volume compared the
old model, adding real crops, and adding two transformed views per crop.
Photo transformations simulate low resolution, paper around hand-cut
outlines and neutral, sepia or blue tones. Other crops get quarter turns.
At the existing admission threshold (logit > 2), these variants accepted
340, 341 and 340 of 342 photos and 8, 6 and 4 of 107 non-photos. The
augmented version went forward to the page tests.

On the combined held-out crops, the original and both retrained models
accepted 75/77 supplied photos and 0/20 non-photos. At the separate veto
threshold (logit < 0), 13, 17 and 19 non-photos respectively qualified
for removal and no photos did. Actual removal also requires page-level
evidence. The final model passed all 19 tiny photos when given the boxes,
as did the original. On the full scans, only 13/77 labeled photos had
any candidate at IoU ≥ 0.5, including 0/19 tiny photos. Both models found
the same 13. This MPS diagnostic counts matches only, before area limits.

Both retrained versions had identical scores on all 68 public album pages.
Compared with `v8-crops-02`, only the decorated portrait page changed.
The remaining floral detection disappeared. Mean BQ rose from 92.45% to
92.89% (paired 95% album bootstrap change 0 to +1.37 points), correct
counts rose from 62 to 63 and false positives fell from five to four.
Both matched 166/177 photos and left 44 pages edit-free. Applying the app
area limits gave 92.75%. The saved Claude Code Opus result was 94.94%,
173 matches and 55 edit-free pages. These agent-labeled public pages
informed the experiment. No new cloud calls or protected-tier queries
were made. The `previous` field in crop_study reports refers to the older
precision detector. For the retraining comparison, use the `crops` rows
from each run's blind-scores.json, paired by page ID.

Both runs tied the prior 96.22% BQ on 185 dev scans. Dev p95 estimates
of 2.60 and 2.79 s exceeded the target. CPU p95 on the public set was
1.28 and 1.39 s excluding image decode. On the exploratory archive the
first run preserved all 69 scores (96.16% BQ), while the second lost a
real print on a nine-photo Morton family page (96.08% BQ). Prefer the
first checkpoint for further offline comparisons. Neither qualifies
for promotion. Both passed the synthetic guard against v7. Small-print recall needs better region proposals.

To reproduce, unpack both matching dataset ZIPs under the hillclimb root
on External alongside the original verifier, precision and crop studies.
Use the DINOv2 environment and fresh output directories. Run the first
study before the second to provide the first checkpoint for comparison.

```sh
root="$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb"
for number in 01 02; do
  trial="$root/v8-portrait-$number"
  extra=()
  if [ "$number" = 02 ]; then extra=(--cutouts); fi
  run_experiment portrait_study "$root" "$trial" --device mps --augmented "${extra[@]}"
  run_experiment portrait_study "$root" "$trial" --device mps --test
  run_experiment portrait_recall "$root" "$trial" --device mps
  run_experiment crop_study "$root" "$trial" --device mps --reuse
  run_experiment crop_study "$root" "$trial" --device mps --stress
  run_experiment crop_study "$root" "$trial" --external
  run_experiment guard "$root/v8-dino-01" --boundary "$root/v8-boundary-01" --enhanced-output "$trial" --verifier-path "$root/v8-verifier-01/full.npy" --precision-directory "$root/v8-precision-01" --crop-directory "$trial"
done
```

## Packaging

The current configuration (`v8-portrait-01` heads) is available in the app as
`scansplitterv8`. The inference modules moved from this directory to
`src/scansplitter/detector_v8/` and the studies import them from there. Export
with torch 2.16.0, timm 1.0.32, onnx and onnxscript on `PYTHONPATH`:

```sh
python -m benchmarks.v8.export_onnx "$SCANSPLITTER_REAL_BENCHMARK_DIR/hillclimb" \
  encoder.onnx src/scansplitter/detector_v8
```

Update the encoder checksum in `models.py` if the file changes. See
`docs/specs/detector-v8.md`. The packaged heads were trained on all dev albums,
so never score them on dev.
