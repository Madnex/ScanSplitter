# LLM hybrid detector: Haiku finds, local code places edges

Status: shipped as detection mode `llm-hybrid` (backend, frontend, CLI), 2026-12-02.
Branch `feat/detector-accuracy`. Code: `src/scansplitter/llm_hybrid.py`.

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
- **Prints under tissue interleaves do not count.** On Jan's album `6d449e`, gold excludes
  prints seen through the translucent tissue sheet on the facing page. The brief now says
  so explicitly; rerunning the album's 26 pages raised it to 0.960 with the right count
  on 25 of 26, and full dev from 0.943 to **0.951** (right count on 180 of 185).
  v7's ghost rule is not a substitute: it also drops genuine faded portraits.
- SAM box prompts do not help on top of Haiku boxes.

## Scripted mode (`llm-hybrid`)

One request with the gridded overview (long side 1500 px) returning JSON corners
(structured output), optionally a second request in the same conversation that shows the
boxes drawn and numbered on the overview and asks for the corrected full list, then
`box_refine` snap+tighten. Providers: Anthropic API (`ANTHROPIC_API_KEY`) or OpenRouter
(`OPENROUTER_API_KEY`, model `anthropic/claude-haiku-5.5`); override with
`SCANSPLITTER_HYBRID_PROVIDER` / `SCANSPLITTER_HYBRID_MODEL`. Responses are cached in
`llm-cache/hybrid-*.json`. Area limits are ignored for this mode (the model decides;
2% would drop prints in dense grids).

**Grid labels must be in the shown image's pixels.** Labelling the grid in original scan
coordinates made Haiku answer in the 1500 px image's own pixels on some large scans
(boxes at half scale, box quality near 0). The grid is now labelled in shown-image pixels
and the answer is scaled back locally.

Dev measurements, Claude Haiku 5.5 via OpenRouter (`benchmarks/hybrid_api_eval.py`,
seed 7; refined = after snap+tighten; costs as reported by OpenRouter):

| Pages | Setting | Box quality | Right count | $/page | Median latency |
|---|---|---|---|---|---|
| 40 | effort low, one call | 0.921 | 34/40 | 0.00053 | 3.0 s |
| 40 | effort medium, one call | 0.924 | 37/40 | 0.00059 | 3.2 s |
| 40 | effort low, + check call | 0.923 | 34/40 | 0.00131 | 7.2 s |
| 40 | **effort medium, + check call** | **0.941** | 39/40 | 0.00145 | 8.0 s |
| 50 (other pages) | effort medium, one call | 0.920 | 43/50 | 0.00059 | 3.4 s |
| 50 (other pages) | **effort medium, + check call** | **0.938** | 46/50 | 0.00146 | 8.2 s |

For comparison on the same 40 / 50 pages: Haiku subagents 0.948 / 0.955, v7 0.779 / 0.792.
Default: effort medium with the check call, about **$0.0015 per page** (1,000 pages
cost about $1.50).

**Gate tier (72 held-out scans, one query, LLM cache off):** mean box quality
**0.94** for `llm-hybrid` vs **0.57** for v7.

## Product plan

- New detection mode: one vision-model call per page (overview with coordinate grid →
  JSON quads) followed by `box_refine`, no zoom pass.
- Providers: OpenRouter (existing `llm_detector.py` path) and the Anthropic API with the
  user's own API key. Using a Claude Pro/Max subscription from the app is not offered:
  Anthropic's docs disallow third-party apps routing requests through subscription
  credentials (Agent SDK) and leave driving the user's `claude` CLI unclear.
- Done: scripted call measured, gate evaluated (above).
- Done: frontend option *AI · Most accurate* with a key panel; keys in the system
  keychain (`PUT/DELETE /api/ai/key`, local mode only; `GET /api/ai/status` never returns
  a key) or env vars (env wins); `scansplitter ai-key set|remove|status`;
  `process --detection-mode llm-hybrid`.
- Decided (Jan): no automatic fallback to v7 when the provider fails; the error is shown.
- Open: a review flag for pages where the check call changed the count.
