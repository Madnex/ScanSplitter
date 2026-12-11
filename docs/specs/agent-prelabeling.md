# Agent pre-labeling: grid + zoom (the "claude" layer)

Status: method record, written 2026-11-08. It produced the most accurate
pre-labels ScanSplitter has had so far. This file documents exactly what was
done, so the method can be reproduced, run on cheaper models, and improved.
The verbatim instructions each labeling agent received are in
[`agent-prelabeling-brief.md`](agent-prelabeling-brief.md).

## 1. Core idea

A vision-language model is poor at reporting pixel coordinates from a bare
image. It is good at three things:

- deciding *what* is a print
- reading numbers printed on an image
- judging whether a drawn line sits on a visible edge

The method turns box-drawing into those three skills:

1. **Coordinate grid with labels.** Every image the model sees has a yellow
   grid. Its red numeric labels are in **original pixel coordinates**: x is
   labelled along the top and bottom, y along the left and right. The model
   never converts scales; it reads coordinates off the image and interpolates
   between grid lines.
2. **Coarse to fine.** The first pass uses an overview of the whole page with
   a coarse grid. The model returns rough corner quads for every print. In the
   second pass, each quad is re-rendered as a zoomed crop, with a finer grid
   and the current quad drawn in magenta.
3. **Edge check against the image.** In the zoomed crop, the model compares
   each side of the magenta quad with the real edge of the inner photo and
   corrects each corner. It repeats this only if a side was off by more than
   about 1% of the print size.
4. **Corners, not boxes.** The model gives 4 corners (TL, TR, BR, BL), never a
   centre, size or angle. Rotation and slight trapezoids then come for free,
   and `cv2.minAreaRect` fits the stored rotated rectangle.
5. **A precise target definition.** It is stated identically in every prompt
   (see the brief). It covers the cases that would otherwise be ambiguous:
   - inner photo vs. border
   - mat windows: oval and arched windows are boxed at the window opening
   - halftone clipping photos count; drawings and colour targets are excluded
   - prints cut off at the scan edge
6. **A note per page.** Every save carries a free-text note recording the
   judgement call made on that page, for example "oval mats: window opening"
   or "skipped clippings". This is what made the human review fast.

## 2. Tooling

`scripts/label_tool.py` is local only and makes no network calls. It is the
entire interface the agents used.

| Command | What it does |
|---|---|
| `overview <id> ['<quads>']` | Renders the whole scan at 1500 px on its long side, with a grid of about 14 lines in original coordinates. Can optionally draw quads. |
| `refine <id> '<quads>'` | Writes one PNG per quad: the crop is the quad's bounds plus an 8% margin and 15 px, rendered at 1100 px with a finer grid and the quad drawn in magenta. Prints each crop's coordinate range. |
| `save <id> '<quads>' --note …` | Fits the rotated rectangles and stores them as pre-label layer `claude` through `Catalog.apply_prelabels`. Never touches gold or silver labels. |

Rendering details that matter:
- The grid step is picked from 5, 10, 20, 25, 50 … 2000 px, so each axis gets
  at most about 14 lines.
- Labels are drawn red with a black outline, so they stay legible on any
  background.
- Quads are drawn 1 px thick, so they do not hide the edge being judged.

## 3. Procedure per page (what each agent did)

1. Run `overview` and view it. Write rough quads for all prints.
2. Run `refine` with those quads and view every crop. Correct each corner to
   within about 0.5% of the image size. If any side moved by more than about
   1% of the print size, run `refine` again.
3. Optionally run `overview` with the quads drawn, to catch missed or
   duplicated prints. Agents mostly skipped this step to save image budget,
   and quality held up.
4. Run `save` with the final quads and a short note.

A page took 2–4 image views per print plus one overview: about 5–35 images,
depending on how many prints the page held.

## 4. Orchestration (what worked and what failed)

- **Model:** Opus (`claude-opus-5.5`) as Claude Code subagents. They used only
  the local tool and the Read tool for images.
- **Batch size: 7 pages per agent.** The first wave used 14 pages per agent at
  10 concurrent agents. Many agents hit an image limit
  (`media removed: request limit`), usually at the start of a batch.
  - Several agents then saved **blind, guessed boxes** and still reported
    success.
  - With 7 pages per agent and staggered starts (8–10 concurrent), there were
    no further failures.
- **Hard rule: no blind labels.** If an image does not load, do not save;
  report the page as `SKIPPED`. This rule was added to the brief after the
  first wave.
- **Do not trust agent reports; audit them.** After each batch:
  1. Grep the agent transcript for `media removed`. One hit means it only
     quoted the brief; more hits mean real failures.
  2. Check the catalog `events` table for the order of `claude` saves on each
     page. A save made during a failure window has to be followed by a later
     re-save.
  3. Spot-check a few pages by rendering the saved boxes with `overview`.

  32 blind pages were found this way. Their `claude` layer was cleared with an
  explicit `prelabel_clear` event, and they were relabeled.
- **Loops:** one agent kept re-saving the same pages (6–10 saves each, more
  than 4 hours). It was stopped and its pages relabeled from scratch.
  Watchdog: flag any page with more than 3 saves.

## 5. Cost, speed and quality

**Cost and speed:**
- About 70k–250k subagent tokens per batch, roughly 9k–20k tokens per page.
  Dense pages (8+ prints, CDV albums) cost the most.
- Wall time per agent is about 30–60 s per page.
- The whole run of 288 public pages, including the redos, took about 7 hours
  with 8–10 agents running in parallel.

**Accuracy:**
- On 5 hand-checked pages, careful manual grid+zoom labeling beat v7 and v5
  by a wide margin (mean IoU of v7 against these labels: 0.06–0.99).
- Jan's review of the full set: "the most accurate result we have ever
  gotten".

**Cheaper variant, already tested:** a scripted one-shot version of the same
loop, using the OpenRouter API, one overview call plus one batched refine
call per page, `temperature 0`, and JSON output.
- Opus 5.5: mean IoU **0.962** against the manual labels on the same 5 pages
  (per page 0.93–0.99), at about **$0.09 per page** and 10–40 s per page.
- The weakest page (min IoU 0.77) was an interpretation difference: a
  borderless print with a white band that the two runs judged differently. It
  was not a localisation error.
- The script was removed from the repo, because the run should not use paid
  APIs. The design is in §6, so it can be rebuilt.

## 6. Making it cheaper or better (next iterations)

All of these are measurable now. Once Jan's gold review is done, the IoU of
any variant against gold is the score. Use the same matching code as the
hill-climb harness (`benchmark_metrics.py`).

1. **Scripted pipeline** instead of agents. Use the §3 loop as fixed code: an
   overview call, then one refine call per page with up to 6 crops each, then
   `minAreaRect`. This removes the orchestration overhead and the image-limit
   failure mode.
2. **Cheaper models:** try Sonnet 5.5 and Haiku 5.5 in the scripted pipeline,
   and compare IoU against gold per album type. A likely split is a cheap
   model for the overview (which prints exist) and a strong model only for
   the refine pass (edges), or the reverse, measured.
3. **Seed with v7.** Start the refine pass from v7 or v5 proposals instead of
   the model's overview quads. Where the detectors are already good, the model
   only has to confirm, which makes for cheaper calls.
4. **Classical edge snapping as a post-step.** After the model's corrections,
   snap each side to the strongest nearby gradient line within ±1% (in the
   style of v7's inner-edge tightening). Accept the snap only if it agrees
   with the model's side.
5. **Self-consistency.** For low-agreement pages only, run 2 refines and
   average the corners. Disagreement between the two runs flags the page for
   human review.
6. **Cost control:** smaller crops (about 800 px) when a print's edges are
   high contrast, and skip the final overview check (it showed no measurable
   benefit).
7. **Keep the target definition and the per-page notes.** Most of the
   remaining "errors" were policy questions, for example clippings, white
   strips that were never exposed, uncut multi-frame sheets, and L-shaped
   prints. Once Jan decides these, put the decisions into the brief.

## 7. Open policy questions found while labeling

- **Decided (from Jan's gold, 2026-11-09): halftone clipping photos count.**
  Jan boxed them on 10 of the 12 clippings-only pages; the brief now says so.
  Pages with only newspaper or magazine clippings (12) were saved with 0
  boxes by the first Opus run.
- Unexposed white strips on snapshot prints: excluded so far.
- Fully faded or blank prints: boxed as prints so far.
- An uncut sheet of 16 carte frames: one box per frame. A stereo pair: one box.
- L-shaped or notched prints: the full bounding rectangle, which can overlap
  neighbouring prints.
- Photos of artworks: counted as prints. Chromolithograph scraps and printed
  cards: excluded.

## 8. Haiku 5.5 run (2026-11-09)

The same brief and tool, run by Haiku 5.5 subagents:
- Layer `haiku`, 7 agents of 6 pages each.
- Sample: 42 public gold pages, 188 prints, stratified across every album
  group and tier.
- The agents were told not to look at existing labels. The transcript audit
  showed no image failures, no catalog reads and no repeated saves.

Scored against Jan's gold with `score_rectangles` (40 scorable pages):

| Layer | Box quality | Mean IoU | Strict F1 | Count correct | Pages with all IoU ≥ 0.95 |
|---|---|---|---|---|---|
| claude (Opus) | 0.949 | 0.949 | 0.950 | 95.0% | 92.5% |
| haiku | 0.896 | 0.905 | 0.867 | 90.0% | 55.0% |
| v7 | 0.601 | 0.689 | 0.413 | 50.0% | 10.0% |
| v5 | 0.511 | 0.598 | 0.310 | 42.5% | 2.5% |

Caveat: Jan's gold labels were made by correcting the Opus layer, so the
Opus score is biased upward. The Haiku and detector scores are unbiased.

Findings:
- **Haiku finds the prints but places edges less precisely.**
  - Counts are nearly as good as Opus.
  - Its losses are edge placement: per-page box quality was 0.80–0.93 on 9
    pages, against 0.96–1.00 for Opus. It struggles most on prints in
    plastic sleeves, arched mat windows and dense overlapping pages.
  - There were a few interpretation slips, for example boxing a whole
    cabinet card face instead of the photo.
- **Both models scored 0 on 2 clippings pages (9414cb24, 36bb1bca),** because
  Jan's gold boxes the halftone clippings there. The brief excludes
  clippings, so this is a policy mismatch. The brief should follow the gold
  decision (see §7).
- **Cost:** about 135k–170k subagent tokens per 6-page batch, about
  25k tokens per page (Opus used 9k–20k per page). Wall time was 4.5–6.5
  minutes per batch.
- **Verdict:** Haiku alone is a usable pre-labeler, at roughly 4x fewer
  manual corrections than v7. It is not at Opus quality. The cheap path most
  likely to close the gap is Haiku for discovery plus a stronger edge pass:
  Opus refine, or classical edge snapping (§6, items 2 and 4).

Sample, scorer and brief are in the session scratchpad (`haiku/`). Rebuild
them from this description if needed.

### 8.1 Haiku discovery + Opus edge pass

In this pass, Opus agents started from Haiku's quads, with 7 pages per agent.
They refined the edges and added or dropped prints only in clear cases. The
clippings rule was updated first (§7).
- Saved to layer `haiku_opus`.
- Audit: clean.

| Layer | Box quality | Mean IoU | Strict F1 | Count correct |
|---|---|---|---|---|
| claude (Opus alone) | 0.949 | 0.949 | 0.950 | 95.0% |
| haiku | 0.896 | 0.905 | 0.867 | 90.0% |
| haiku_opus | 0.942 | 0.965 | 0.944 | 95.0% |

- Without page 975a7d79, the hybrid reaches 0.963 box quality, against 0.948
  for Opus alone. On that page, gold boxes only the albumen print, while the
  edge pass followed the new clippings rule and added 16 clipping photos.
- **The edge pass fixes what Haiku gets wrong.**
  - Prints shot in perspective inside plastic sleeves (6587d958, db514df4).
  - Arched mat tops, raised to the arch peak.
  - White print margins.
  - The clippings pages Haiku had left empty.
- **It does not save Opus tokens.** The edge pass cost about 18k–26k
  Opus tokens per page, the same as Opus labeling from scratch. Starting from
  a cheap model's quads does not make the Opus step cheaper.
- **The cost lever is a selective or non-LLM edge pass instead.**
  - Run the Opus refine only on pages flagged as risky: perspective or
    sleeves, mats, low Haiku/v7 agreement, dense pages.
  - Or use classical edge snapping (§6, item 4).
  - In the run, 15 of 42 pages came back "no change" or with changes under
    1%.

## 9. Edge snapping results (2026-12-11)

Implements the classical post-step from §6, item 4 (`src/scansplitter/edge_snap.py`,
CLI `datasets snap`; scoring is `datasets score`). Verdict: **it is nearly
neutral, and it does not turn Haiku into haiku_opus.**

Method: on a 1600 px grayscale copy, each side of a rotated box is searched in
a band perpendicular to the side. Rows along the middle 80% are averaged in 8
chunks, a signed step is measured per chunk, and a column's strength is the
35th percentile over chunks (consistent edges only). The side moves to the
nearest local peak that is **inward** of the current side, at least 15 gray
levels, and at least 50% of the strongest edge in the band. The box stays a
rotated rectangle; the angle is not changed. Cost is a few ms per page.

Parameters, tuned on the dev tier only (v7 and haiku dev pages; claude is
gold-seeded, so it cannot be tuned on): `search_frac` 0.08 of sqrt(w*h)
(max 40 px at working size), `min_strength` 15, `rel_strength` 0.5,
`grad_halfwidth` 2, inward only.

What the dev analysis showed:
- Snapping to the strongest edge in either direction made things worse: the
  gold edge is the strongest edge in the band only about 50% of the time
  (sleeves, mats, soft prints). Moves improved and worsened a side about
  equally often.
- Gold marks the inner image, and the model and v7 boxes lean slightly
  outward, so inward-only snapping to the nearest strong edge is the one
  variant with a small, consistent gain.
- Sides that are off by more than about 6% of the print size (policy or
  interpretation differences) have no edge at the gold position, so a local
  snap cannot repair them.

Box quality before and after (same pages in both columns):

| Layer | Tier | Pages | Before | After | Sides moved |
|---|---|---|---|---|---|
| v7 | dev (tuned) | 145 | 0.728 | 0.733 | 495/2016 |
| haiku | dev (tuned) | 17 | 0.832 | 0.836 | 58/312 |
| claude | dev (gold-seeded) | 143 | 0.930 | 0.923 | 446/2280 |
| v7 | gate (once) | 72 | 0.575 | 0.575 | 220/900 |
| haiku | gate (once) | 11 | 0.953 | 0.953 | 74/228 |
| claude | gate (once) | 69 | 1.000 | 0.992 | 302/1388 |
| v7 | sealed (once) | 67 | 0.552 | 0.556 | 150/936 |
| haiku | sealed (once) | 12 | 0.934 | 0.936 | 57/216 |
| claude | sealed (once) | 67 | 0.999 | 0.994 | 239/1172 |
| v7 | all gold | 284 | 0.647 | 0.651 | |
| haiku | all gold (40 pages) | 40 | 0.896 | 0.898 | |
| claude | all gold | 279 | 0.964 | 0.957 | |
| haiku_opus | all gold (40 pages) | 40 | 0.942 | | |

- Haiku moves +0.002 against the +0.046 that the Opus edge pass gives.
- v7 gains about +0.004. Its remaining error is mostly count and large
  misplacements, not edge position.
- Claude is already on the edges (its gold was seeded from it), so every move
  is a loss against that gold: -0.007 overall. Do not snap a strong model's
  boxes.
- Layers `v7_snap`, `haiku_snap` and `claude_snap` are in the catalog for all
  tiers (model `edge_snap(<source>)`).
- Conclusion: a classical per-side snap is not a substitute for the model
  edge pass. The remaining lever is the selective Opus refine on risky pages
  (§8.1), or perspective-aware (non-rectangular) boxes for sleeved prints.

## 10. Try it: the scripted pipeline (`gridzoom`)

`src/scansplitter/gridzoom.py` rebuilds the §5 "cheaper variant" as code. It
uses the same renderer as `scripts/label_tool.py` (which now imports it) and the
brief's target definition, including the halftone-clipping rule.

Pipeline per page: one overview call (whole page, yellow grid, red labels in
original pixels, 1500 px) returns JSON corner quads; the quads are then refined
on zoomed crops (quad bounds + 8% + 15 px, 1100 px, finer grid, quad in
magenta), up to 6 crops per request, `temperature 0`, JSON response format
(retried without it if the model rejects it). A second refine round runs only
for prints whose corners moved by more than 1% of the print size
(`GridZoomOptions.extra_rounds`, default 1; `batch_size`, `move_threshold`).
Crops the model flags "not a print" are dropped. `cv2.minAreaRect` of each quad
gives the rotated rectangle. About 2 requests per page; per-call tokens, cost
(when OpenRouter reports it) and runtime are stored with the layer. Responses
use the existing OpenRouter cache, keyed on prompt, model and images, so a
repeat run costs nothing.

**Setup.** Export the key in the shell that starts ScanSplitter (the app does
not read `.env` itself; `set -a; source .env; set +a` works):

```bash
export OPENROUTER_API_KEY=sk-or-...
# Optional: the server's default models (otherwise the default preset is "opus").
export SCANSPLITTER_GRIDZOOM_MODEL=anthropic/claude-opus-5.5        # overview
export SCANSPLITTER_GRIDZOOM_REFINE_MODEL=anthropic/claude-opus-5.5 # refine; default: the overview model
export SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE=0.09                     # optional flat estimate, default preset only
```

**Model presets.** The client never sends a model string, only a preset id from
a backend allowlist (`src/scansplitter/gridzoom_presets.py`); an unknown id is a
400. Use a cheap overview model and a strong refine model to cut cost (§6, item 2).

| id | overview | refine | label |
|---|---|---|---|
| `opus` | `anthropic/claude-opus-5.5` | same | Opus 5.5 (most accurate) |
| `sonnet` | `anthropic/claude-sonnet-5.5` | same | Sonnet 5.5 (untested) |
| `haiku` | `anthropic/claude-haiku-5.5` | same | Haiku 5.5 (cheapest, looser edges) |
| `haiku-opus` | Haiku | Opus | Haiku finds, Opus refines |

If `SCANSPLITTER_GRIDZOOM_MODEL` / `_REFINE_MODEL` are set and match no preset, a
`custom` preset ("Server default") carries them. The default selection
(`default_preset` in `/api/capabilities`) is the env-configured models when set,
else `opus`. Requests without a preset use that default. The preset is a
`gridzoom_preset` field on `POST /api/detect` and `/api/jobs/detect`, on
`POST /api/datasets/prelabel[/plan]`, and a project setting (`gridzoom_preset`,
`null` = server default) so re-runs and the stored `detection_usage` reflect it.
Cache keys contain the model id, so switching presets never returns another
model's cached answer (an identical call, e.g. the same refine model on the same
crop, is correctly shared).

**Price estimate per preset.** `estimated_cost_per_page_usd` = typical tokens per
page times the OpenRouter price of each call's model: overview about 5000 prompt
+ 800 completion tokens, refine (the zoomed crops, about two requests per page
in total) about 11000 prompt + 500 completion, calibrated so Opus comes out at
about the measured $0.09 per page. Prices come from the public
`GET https://openrouter.ai/api/v1/models` (no key; `pricing.prompt` and
`pricing.completion` per token), fetched lazily, cached in-process for 24 h with a
4 s timeout. If the fetch fails, a static table in code is used (and retried after
10 minutes). `SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE`, when set, overrides the
estimate of the default preset only. These are estimates; the after-run display
still shows the real model and OpenRouter cost.

**Dataset CLI.** Writes layer `gridzoom`; it never changes gold or silver.

```bash
# See exactly what would be sent (overview image, prompts, v7-seeded refine crops). No API call.
uv run scansplitter datasets gridzoom --tier dev --limit 2 --dry-run --out ./gz-dry
# Real run: first call prints the plan and the count; repeat with --confirm N.
uv run scansplitter datasets gridzoom --ids dev_ids.txt --model M --refine-model M2
uv run scansplitter datasets gridzoom --ids dev_ids.txt --confirm 42
uv run scansplitter datasets score --layers gridzoom      # compare against gold
```

Options: `--ids FILE` (ids or prefixes, one per line), `--tier`, `--preset`
(opus, sonnet, haiku, haiku-opus), `--model`, `--refine-model`, `--limit`, `--opt-in-private` (private items are otherwise
never sent). Items that already have a `gridzoom` layer are skipped.

**UI.**
- Datasets, "Queue pre-label": tick "Grid + zoom via OpenRouter", then pick a
  model (each option shows "~$X / page"). It shows the same count, cost
  estimate, private opt-in and confirmation as the VLM option.
- Quick and Projects: when the server has `OPENROUTER_API_KEY`, the detection
  menu offers "Cloud AI · Grid + zoom (slower, more precise)". It sends the
  complete scan to OpenRouter, costs money (about 2 requests per page) and takes
  tens of seconds per page. A model select appears under it (label and
  "~$X / page" per option); Quick remembers the last choice in localStorage,
  Projects store it in the project settings.

**Model and cost transparency (both cloud detectors).** `vlm` (the one-shot
`openrouter` detector) and `gridzoom` behave the same way:

- Requests set `"usage": {"include": true}`, so OpenRouter returns `usage.cost`
  (USD) and token counts in each response. A missing cost is never guessed: the
  total is `null` and the UI says "cost not reported".
- Each run is summarised as `{detector, models, requests, cached_requests,
  tokens: {prompt, completion}, cost_usd, cached}` (`src/scansplitter/cloud_usage.py`;
  gridzoom `models` is `{overview, refine}`, vlm `{detect}`). The response cache keeps
  the original response, but a cache hit counts as 0 requests and `$0` now
  (`cached: true`, tokens still shown).
- `GET /api/capabilities` adds `cloud_detectors: {openrouter|gridzoom: {models,
  estimated_cost_per_page_usd}}`; gridzoom also has `default_preset` and
  `presets: [{id, label, models, estimated_cost_per_page_usd}]`. The estimate of
  the selected preset (see above) is shown before running: in the Quick detection controls, the project
  cloud disclosure and the pre-label dialog (both models for gridzoom).
- Quick: `/api/detect` and the detect job result carry `cloud` (null for local
  detectors); the UI shows e.g. "Grid + zoom · finds photos A · fixes edges B · 2
  requests · $0.087" plus a running session total.
- Projects: the scan stores `detection_usage` (see phase1 spec); the review
  panel and thumbnail tooltip show it, and the overview shows a project total.
- Datasets: layers store the same summary under `usage` (vlm now too; gridzoom
  keeps `prompt_tokens`, `completion_tokens`, `refine_rounds`, `runtime`). The
  labeling view shows model and cost per layer; the pre-label job result has
  `cost: {estimated_usd, actual_usd, reported, requests, cached_pages, pages}`,
  shown as actual vs estimated cost.
