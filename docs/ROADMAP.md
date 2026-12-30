# ScanSplitter Roadmap

*Last updated: 2026-09-13. Status legend: ✅ done · 🔨 in progress · ⬜ planned*

## Vision

ScanSplitter is a "scan splitter" today; the job users actually bring to it is
emptying a shoebox of hundreds of old prints into their photo library,
correctly dated and captioned, in an evening. The unit of work should be the
**project** (the whole collection), not the single scan on screen.

Target user: family archivists and genealogists, mostly non-technical,
privacy-minded, often self-hosted. They repeat the scan→split→fix→tag→file
loop hundreds of times per sitting — every click removed compounds.

## Principles

- **Progressive disclosure** — the simple path (upload → review → export)
  stays untouched; power features stay tucked away until wanted.
- **Keyboard-first** — everything in the review loop reachable without the
  mouse.
- **Non-destructive** — originals are sacred; crops, rotations, and
  enhancements are always reversible.
- **Library-grade output** — valid EXIF/XMP so photos sort by real date and
  place in Apple/Google Photos, Immich, etc.
- **Local & private** — processing stays local; any cloud step must be
  explicit and optional.
- **Trust earned through validation** — detection suggests crops; every new scan requires human approval until representative accuracy measurements justify automatic approval.

## September 2026 audit implementation

✅ Immutable originals and separate proxies; canonical exports and lossless crop references.
✅ Revision-safe jobs/saves, restart recovery, page drafts and retrying polling.
✅ Shared settings, responsive editor, native dialogs, numeric geometry and consolidated export options.
✅ Transactional imports, pixel/queue limits, disk artifacts and resumable confirmed deliveries.
✅ Strict validation, shared processing services, lifecycle/DOM regression tests and reusable CI artifacts.

The [binding hardening contract](specs/audit-hardening-2026-09.md) records migration behavior, limits and acceptance evidence. Automatic approval remains disabled: 9 of 20 synthetic challenge scans would have been falsely approved by the old no-flags rule. A consented representative real-scan dataset, physical-device/screen-reader testing and production-scale delivery/load certification remain future validation work.

## Foundations (done)

- ✅ Security hardening: path-traversal sanitization, upload caps,
  decompression-bomb guard, SHA-256-pinned model downloads, local-mode
  gating of host-filesystem endpoints.
- ✅ Background job system (`jobs.py`): `/api/jobs/*` endpoints with
  progress, stage, cancellation, structured errors; frontend progress bars.
- ✅ EXIF privacy: GPS opt-in on export, clearable dates.
- ✅ Correctness: detection race fix (AbortController + stale-result guard),
  undo for box deletion, duplicate-filename guard, export scope honoring
  the Current/All toggle.
- ✅ CI (ruff + pytest + frontend lint/build + wheel content check),
  Dependabot, release smoke tests.

## Phase 1 — Throughput & trust ✅

*Turns an hour of clicking into ten minutes of review.*
Spec: [docs/specs/phase1-projects-review-queue.md](specs/phase1-projects-review-queue.md)

- Persistent, named projects saved to disk; reopenable across restarts.
- Bulk/folder upload; detection queues in the background per scan.
- Keyboard-first review queue: approve (Enter), navigate (arrows), edit
  boxes only when needed.
- Confidence flagging: auto-approve unambiguous scans, flag the doubtful
  ones (box touching edge, odd aspect ratio, count/area outliers).
- Progress everywhere, powered by the job endpoints.

## Phase 2 — Metadata a genealogist would keep ✅

Spec: [docs/specs/phase2-archival-metadata.md](specs/phase2-archival-metadata.md)

- Batch-apply per scan: one time/place/event written to every crop.
- Per-photo date override for pages that mix dates.
- Approximate dates as first-class ("1975", "circa 1980", "summer '75"),
  written as valid EXIF.
- Place name + coordinates → GPS geotag. Optional name lookup is a later,
  explicitly network-enabled enhancement; metadata editing itself stays local.
- Captions, people tags, album/roll grouping as XMP keywords.
- Front/back pairing: link a scan of a print's reverse side to its front and
  record inscriptions manually in portable caption metadata.

## Phase 3 — Non-destructive restoration ✅

Spec: [docs/specs/phase3-nondestructive-restoration.md](specs/phase3-nondestructive-restoration.md)
and [docs/specs/edge-post-processing.md](specs/edge-post-processing.md)

- ✅ Opt-in auto-deskew for the 1–5° tilt that 90° auto-rotate can't fix.
- ✅ Color & fade restoration (white-balance yellowed prints). Semantic
  colorization is intentionally excluded; see decisions below.
- ✅ Opt-in non-generative 2× archival upscale for low-DPI scans.
- ✅ Conservative post-crop edge cleanup for residual scan whitespace.
- Always before/after; never overwrite the archival crop. Runs as
  background jobs.

## Phase 4 — Land where the memories live ✅

Spec: [docs/specs/phase4-library-delivery.md](specs/phase4-library-delivery.md)

- ✅ Direct library targets: Immich, watched folder for Apple/Google Photos,
  Nextcloud.
- ✅ Optional lossless TIFF/PNG master alongside JPEG.
- ✅ Folder structure from metadata (album/year/event).
- ✅ Digitization manifest (CSV/JSON provenance record).

## Quick wins (schedulable anytime)

- Auto-deskew toggle (~half a day; rotatable-box crop already supports it).
- Persist user settings across sessions.
- First-run scanning tips (dark backing sheet, gaps between prints).
- Low-DPI warning before export.
- Per-scan expected photo count ("I put 4 down") with mismatch warning.
- Click-to-detect a single missed photo.

## Explicitly out of scope / decided against

- Lowering `requires-python` below 3.13 (owner decision, 2026-07-11).
- Hosted/multi-user deployment: no auth layer exists; local-first by design.
  Scanning is a local act — a hosted instance adds little.
- Core semantic colorization: invented colors are not archival facts. A future
  plugin may provide clearly labeled colorized derivatives with provenance.
- Built-in OCR: handwriting quality is poor with general-purpose local OCR;
  users should transcribe manually or use a specialized tool.
- Automatic dust/scratch repair: conservative detection misses common long
  scratches, while aggressive inpainting risks destroying real photo detail.

## Open operational items

- Switch PyPI publishing to Trusted Publishing (requires configuring the
  GitHub repo as a trusted publisher on pypi.org first — owner action).
