# LLM hybrid detector: Haiku finds, local code places edges

Status: experiment (2026-12-01), not shipped. Branch `feat/detector-accuracy`.

## Idea

The grid+zoom agent method (`agent-prelabeling.md`) is the most accurate labeler we
have, but Opus is expensive and the zoom pass doubles the tokens. Two measurements
point to a cheaper split of work:

- **v7 fails at discovery, not edges.** `benchmarks/diagnose_recall.py` on the 185-scan
  dev tier: of the 196 prints v7 misses (IoU < 0.5), 151 are never proposed by any v7
  stream; perfect selection would lift recall only from 74.5% to 78%. Failure types:
  touching prints in dense grids, oval mat windows, prints with white borders on dark
  pages, phone photos of albums.
- **Haiku is good at discovery, weaker at edges** (`agent-prelabeling.md` §8).

So: one Haiku look at the gridded overview gives rough corners for every print, and
`src/scansplitter/box_refine.py` moves each side onto the image evidence locally
(snap to the strongest straight edge within ±4% of the side, then v7's inner-edge
tightening, each step guarded by IoU ≥ 0.8 against the rough box).

## Result on the dev tier (185 scans, Jan's gold)

Haiku 5.5 subagents, one overview per page plus one overlay check, brief
`llm-overview-brief.md`, layer `haiku_ov` in the dataset catalog. Scored with
`uv run python -m benchmarks.hybrid_eval --layer haiku_ov` (harness `score_rectangles`).

| | Box quality |
|---|---|
| v7 (shipped) | 0.765 |
| Haiku overview, raw | 0.930 |
| + tighten | 0.939 |
| **+ snap + tighten** | **0.943** |
| + SAM box prompt (12-page pilot, full set 0.930 before redos) | worse |
| + v7 ghost filter | 0.933 (worse) |

- Better than v7 on 145 scans, worse on 13. Pages with box quality ≥ 0.95: 130 vs 42.
  Correct count: 174 of 185.
- Cost in the subagent setting: about 15k Haiku tokens and 10–15 s per page, most of it
  subagent overhead. A scripted API call sends one ~1500 px image plus a short prompt;
  to be measured.
- Audit: 782 images loaded, no failed loads, no blind saves.

## Findings

- **Edge-cut prints count.** Jan's gold boxes prints that run off the scan edge when most
  of the print is visible. A first brief version said to skip them; 16 pages were redone
  with the corrected rule (chosen from the agents' own notes, not from gold).
- **Prints under crinkled tissue interleaves are the main remaining error.** On Jan's
  album `6d449e`, gold excludes prints seen through the translucent tissue sheet on the
  facing page; Haiku boxes them (5 of the 13 worst pages). v7's ghost rule fixes those
  pages but drops genuine faded portraits in old public albums, so it is off by default.
  Next: make the brief explicit about tissue interleaves.
- SAM box prompts do not help on top of Haiku boxes.

## Product plan

- New detection mode: one vision-model call per page (overview with coordinate grid →
  JSON quads) followed by `box_refine`, no zoom pass.
- Providers: OpenRouter (existing `llm_detector.py` path) and the Anthropic API with the
  user's own API key. Using a Claude Pro/Max subscription from the app is not offered:
  Anthropic's docs disallow third-party apps routing requests through subscription
  credentials (Agent SDK) and leave driving the user's `claude` CLI unclear.
- Before shipping: measure the scripted call (tokens, latency, $ per page) and evaluate
  once on the gate tier.
