# Dataset management

Purpose: one place to collect, label, split and export every real scan used for
detector work: private album scans, approved project scans, and the public pool.
Labeling is AI-assisted with pre-labels, then human review. The output feeds the
hill-climbing harness (manifest v2).

## Store
- Location: `~/.scansplitter/datasets/`. `SCANSPLITTER_DATA_DIR` overrides the
  base, as for projects. It is never inside the repo.
- Catalog: SQLite `catalog.db` (stdlib sqlite3), with WAL mode and a schema
  version.
- Files:
  - Public pool images stay where the collector put them
    (`pool/<source>/…`, provenance in `records.jsonl`).
  - Other imports are copied into `items/<sha256>.<ext>`. The original is
    never modified.
- Item fields:
  - identity and file: `id` (sha256), `file`, `width`/`height`
  - origin: `source` (private | project:<id> | pool:<source> | benchmark),
    `privacy` (private | public), `license`, `attribution`, `page_url`
  - splitting: `group` (album or collection), `tier`
    (unassigned | dev | gate | sealed)
  - labeling: `label_status` (unlabeled | prelabeled | silver | gold |
    rejected), `tags`
  - geometry: `gt_rects` (inner photo, [cx,cy,w,h,angle]) and `negatives`
    (tagged rectangles: ghost | border | empty_sleeve | other)
  - pre-labels: `prelabels` per detector (rects, runtime, model, timestamp),
    `disagreement`
  - review: `reviewed_at`, `notes`
- The event log is an append-only `events` table that records label edits,
  tier moves and lock changes.

## Rules
- Tier exclusivity is per group: all items of a group share one tier.
- Gate and sealed accept **gold only** at export. They can be *locked*.
  Unlocking needs an explicit confirmation and is logged.
- Private items are never sent to an external API (OpenRouter) unless the user
  enables a per-run opt-in. Public items may be sent, with a cost estimate
  shown first.
- Silver is set automatically only when the detectors agree: same count, and
  every pair matched at IoU ≥ 0.90. Gold needs a human.

## Imports
- The public pool (`records.jsonl`).
- The existing private benchmark `manifest-inner.json`, imported as gold.
- Projects: approved scans are imported as `prelabeled`, because their boxes
  may not be tight to the inner photo.
- A folder of user scans.

## Pre-label jobs
These run on the existing jobs system.
- Detectors: v7 and v5, plus an optional OpenRouter VLM (existing
  `llm_detector.py`).
- The disagreement score combines count mismatch and 1 − mean matched IoU
  across the detectors.
- A suggested consensus box set seeds the editor.

## UI
New React section `/datasets`, behind a developer flag and local mode only,
like `/benchmark`.

1. **Overview**
   - Counts by tier × label status, by source, by tag and by group.
   - Progress against the program's §3 targets: dev ≥ 120 / 6 groups, gate
     ≥ 40 / 4, sealed ≥ 40 / 4. Gaps are highlighted, for example "no gold
     colour prints in gate".
2. **Browser**
   - A virtualized thumbnail grid.
   - Filters: source, privacy, tier, label status, tags, group, disagreement
     range.
   - Sort by disagreement.
   - Multi-select bulk actions: set group, tier, tags, reject, queue
     pre-label.
3. **Labeling view**
   - Reuse the Fabric rotated-box editor.
   - Pre-label overlays can be toggled per detector, with a consensus seed.
   - Keyboard-first:
     - Enter: accept as gold, then go to the next item.
     - J / K: next / previous.
     - N: mark the selected box as a negative, with its type.
     - X: reject the item.
     - T: tags.
   - An "edge check" strip shows zoomed crops of each box side, to verify
     inner-photo tightness.
   - The queue order comes from the browser filter, with disagreement first
     by default.
4. **Groups and tiers**
   - A list of groups with item counts, tags and tier.
   - Assign or move a group as a whole.
   - Lock and unlock gate and sealed.
   - A suggested split balances tags across tiers.
5. **Export**
   - Writes the harness manifest v2 (fields `group`, `tier`, `negatives`,
     `annotation_status`).
   - Shows a dry-run diff against the current manifest.
   - Enforces gold-only for gate and sealed.

## Implementation notes (as built; deviations from the brief are marked)

Code: `src/scansplitter/datasets/` (catalog, imports, prelabel, splits, export, images, cli),
`src/scansplitter/api_datasets.py` (REST), `frontend/src/components/datasets/` (UI).

**Flag and mode.** `SCANSPLITTER_DATASETS=1` enables everything. All `/api/datasets/*` routes and
the `/datasets` page answer 404 when the flag is off and 403 when local mode is off.

**Catalog.** `catalog.db` (WAL, `meta.schema_version = 1`). `events` is append-only, enforced by
SQLite triggers that abort UPDATE and DELETE. Event kinds: `import`, `label`, `tags`, `group`,
`tier`, `lock`, `unlock`, `prelabel`, `export`. Item `id` is the image sha256; extra provenance
(collector `item_id`, `collection`, `date_hint`, `retrieved_at`, `screen`) lives in `meta`.

**Rules.**
- A tier belongs to a group. The only operation that changes tiers is `set_group_tier`; an item
  moved into a group adopts that group's tier, and leaving a group resets it to `unassigned`.
  An item cannot be in a tier without a group. `check_integrity()` verifies it.
- Locked gate/sealed refuse label edits, tag/reject/group changes, tier moves in or out, and new
  imports into that tier. Unlocking requires `confirm=true` and is logged with the reason.
  Pre-label runs (non-destructive) are still allowed.
- Export blocks (409) on any non-gold item in gate or sealed, and blocks (423) if a locked tier
  would change. Dev takes gold; silver only with `include_silver` (DEVIATION: off by default,
  because silver is derived from the detectors under test and would bias the judge).
- Negative kind `other` exists in the catalog but the harness knows only ghost, border and
  empty_sleeve, so `other` negatives are dropped at export and counted in the report.
- Gold with no rectangle needs an explicit `allow_empty` (a scan that truly has no photo).

**Pre-labeling.**
- Detectors v7 and v5 (`detect_regions`, area ratio 2% to 80%) and the optional VLM (OpenRouter).
- Disagreement per detector pair = `min(1, |n_a - n_b| / max(n_a, n_b, 1) + (1 - mean matched IoU))`;
  the item score is the mean over pairs (null with fewer than two detectors).
- Consensus seed = boxes of the first detector (v7, else v5, else VLM) that another detector
  supports at IoU >= 0.5; all of its boxes if none is supported.
- Silver: >= 2 detectors, equal count >= 1, every matched pair of every detector pair at IoU >= 0.90.
  The silver label is the first detector's boxes. A later disagreeing run demotes silver to
  `prelabeled`. Gold, rejected and locked items are never changed by a pre-label.
- Privacy: private items never go to the VLM unless the run sets `opt_in_private`. A VLM run also
  requires `confirm_vlm_count` equal to the eligible image count (the plan shows count and cost;
  cost per image is an estimate, `SCANSPLITTER_VLM_COST_PER_IMAGE`, default $0.003).

**Imports** (idempotent by sha256, sources never modified):
- `pool`: reads `pool/<source>/records.jsonl` in place; unparsable lines and files not yet on
  disk are counted and skipped, so a re-run picks them up. Group = `pool:<source>[:<collection>]`.
- `benchmark`: `manifest-v2.json` if present, else `manifest-inner.json`; gold, private,
  `case_id` preserved so an export round-trips to an empty diff.
- `projects`: approved and auto-approved scans, `prelabeled`, group = first six hex digits of the
  project id (same convention as `export-project --group`).
- `folder`: local mode only; every image becomes a private, unlabeled item.
Non-pool files are hardlinked (copied if that fails) to `items/<sha>.<ext>`.

**Export.** Reuses `benchmarks.hillclimb.manifest` (`finalize`, `save`, `load`); the written file is
verified with the real loader before and after the atomic replace, and the previous manifest is
backed up next to it as `*.bak-<timestamp>`. The target is always the harness manifest path
(`SCANSPLITTER_REAL_BENCHMARK_DIR` honored); clients cannot choose a path.

**CLI.** `uv run scansplitter datasets import pool|benchmark|projects|folder`,
`... prelabel [--detectors v7,v5] [--source pool] [--limit N]`, `... stats [--json]`,
`... export [--write] [--include-silver]`. Export is a dry run unless `--write`.

**UI** (`/datasets`): Overview, Browser (virtualized grid, server-side paging, filters, bulk
actions), Labeling (Fabric editor, per-detector overlays, edge-check strip), Groups and tiers,
Export. Labeling keys: Enter accept as gold and advance, J/K next/previous, N mark the selected
box as a negative (type chosen with 1 to 4), X reject, T edit tags, Esc leave.
