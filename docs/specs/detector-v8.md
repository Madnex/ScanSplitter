# Detector v8 (`scansplitterv8`)

Status: DEFAULT local detector since 0.10.0. v7 stays selectable, and stored
projects keep their detector. Binding: keep this file
updated in the same commit as any change to `src/scansplitter/detector_v8/`.

## Contract

`detect_photos_v8(image, min_area_ratio=0.02, max_area_ratio=0.80) ->
list[DetectedRegion]`. A region is the inner photographic image of one print,
as in v7. Registered as `scansplitterv8` (aliases `v8`, `ScanSplitterv8` in the
API) in `detection.py`, `processor.py`, `cli.py`, `api.py`, `validation.py`,
`projects.py` and the frontend. It does not use MobileSAM.

## Models

| File | Where | Content |
| --- | --- | --- |
| `scansplitter_v8_encoder.onnx` (44 MB) | downloaded to `model_cache/`, SHA-256 pinned in `models.py` | Public DINOv2 ViT-S/14, layers 3, 7 and 11. No ScanSplitter training data. |
| `photo_mask.onnx`, `boundary.onnx`, `weights.npz` (0.5 MB) | in the package | Heads trained for ScanSplitter, plus the position-resampling matrices |

The heads only work with the pinned encoder, so replace them together.
DINOv2 code and weights are Apache-2.0 licensed by Meta.
`benchmarks/v8/export_onnx.py` creates all files from the training runs. Float16
storage of the encoder is lossless because the source weights are float16.

## Pipeline

1. Fit the page into 1120 px and compute features on an 80 x 80 grid.
2. Predict an inset photo mask and turn its components into rectangles
   (`geometry`, `local`, `layout` for dense grids).
3. Snap and filter edges, recover faint neighbors, reject empty pages
   (`postprocess`, `page_evidence`).
4. Move each side with the learned boundary model. Neighboring print sizes can
   support one larger correction (`boundary`, `precision`).
5. Reject pages and single crops that do not look like photographs, and add small
   isolated prints (`verifier`, `crops`).

`benchmarks/v8` imports these modules, so experiments and the app share one
implementation. Only training code needs PyTorch.

## Evidence (2026-12-30)

| Data | v7 | v8 |
| --- | ---: | ---: |
| Real album gate, 72 scans, box quality | 0.57 | 0.89 |
| Sealed albums, 67 scans, box quality | not run | 0.913 |

The sealed run used the packaged detector with its default area limits at commit
`5f1fb57`. An agent ran it at Jan's explicit request and kept only the totals:
correct count on 89.6% of scans, no edits needed on 52.2%, F1 at IoU 0.5 of
0.974 and at 0.85 of 0.852, coverage 0.983. Loose crops make up 60% of the
remaining error, missed prints 21%, extra boxes 16% and clipped prints 3%.

The cloud hybrid scored 0.94 on the same gate. The gate run used the PyTorch
implementation with no area limits. The packaged detector reproduces that
implementation on all 68 public benchmark pages (same counts, largest per-page
box quality difference below 1e-7).

Cost on the 6-core Mac mini, one page at a time: median 2.4 s (v7: 0.8 s) and
about 1.4 GB of memory. Inference is serialized so parallel jobs do not multiply
the memory. ONNX Runtime needs about twice as long as PyTorch for the encoder;
blocked plain attention and other thread counts were not faster.

## Known limits

Overlapping prints, very small cutouts and loose crops around mats. The default
2% area limit also drops tiny photos.

## Release status

- Encoder published on 2026-12-30 in the `models-v2` GitHub release. The app's
  download and checksum check were verified against it.
- Jan made v8 the default on 2026-12-30, based on the sealed result and the
  gate comparison with v7.
