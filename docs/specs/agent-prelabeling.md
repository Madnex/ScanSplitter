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
   - clippings, drawings and colour targets are excluded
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

- Pages with only newspaper or magazine clippings (12) were saved with 0
  boxes. The suggestion is to *reject* these pages instead, so the detector
  is not trained to ignore halftone photos.
- Unexposed white strips on snapshot prints: excluded so far.
- Fully faded or blank prints: boxed as prints so far.
- An uncut sheet of 16 carte frames: one box per frame. A stereo pair: one box.
- L-shaped or notched prints: the full bounding rectangle, which can overlap
  neighbouring prints.
- Photos of artworks: counted as prints. Chromolithograph scraps and printed
  cards: excluded.
