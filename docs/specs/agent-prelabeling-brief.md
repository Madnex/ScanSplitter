# Labeling brief: inner-photo boxes for the ScanSplitter dataset

You label scans of album and scrapbook pages from public archives. For every
photographic print on a page, you produce a precise box. Your labels become
pre-labels that a human corrects afterwards, so accuracy matters more than
speed. Do the work yourself; do not start subagents.

## Tool (local only, no network)

Run every command from `/Users/jan/Development/ScanSplitter`, with this
environment variable set:

```
LABEL_TOOL_OUT=<scratch dir>/img
```

- `uv run python scripts/label_tool.py overview <id>` writes a PNG of the
  whole scan with a yellow grid. The red numbers are ORIGINAL pixel
  coordinates: x is labelled along the top and bottom, y along the left and
  right. View it with the Read tool.
- `uv run python scripts/label_tool.py refine <id> '<quads>'` writes one
  zoomed PNG per quad, with that quad drawn in magenta and a finer grid. It
  prints each crop's coordinate range.
- `uv run python scripts/label_tool.py save <id> '<quads>' --note "<short note>"`
  stores the result. Use `'[]'` if the page has no prints.

Quads are JSON: `[[[x,y],[x,y],[x,y],[x,y]], ...]`, giving the corners
top-left, top-right, bottom-right, bottom-left, in ORIGINAL coordinates. The
tool fits a rotated rectangle to each quad.

## Target definition

Follow it exactly.

- Make one box per photographic print. The box marks the **inner
  photographic image**. Exclude:
  - white or cream print borders and scalloped edges
  - photo corners and tape
  - captions
  - the album page
- Photos printed in newspaper or magazine clippings (halftone) count as
  photos: box the printed picture, not the caption or the clipping paper.
- Borderless prints: box the whole print. Rounded corners still count as
  the print.
- A print seen through a cut-out mat or window, oval or rectangular: box the
  visible window opening.
- Ignore:
  - handwriting and printed text
  - drawings and paintings
  - empty sleeves or frames
  - colour targets and rulers at the scan edge
  - prints only faintly visible through another sheet
  - the facing page if it is cut off at the scan edge and holds no full
    print. A full print that is fully visible does count.
- A print may be slightly rotated or trapezoidal (hand-trimmed). Give its
  real corners.

## Procedure for each id

1. Run `overview`, view it, and write rough quads for all prints, reading
   coordinates off the grid labels.
2. Run `refine` with those quads and view every crop. Check each of the 4
   sides against the real edge of the inner image, and correct each corner
   to within about 0.5% of the image size. If a side was off by more than
   about 1% of the print size, run `refine` again on the corrected quads.
   Finish with a check of the full overview, using
   `overview <id> '<quads>'`, to confirm no print was missed or duplicated.
3. Run `save` with the final quads. In the note, record any judgement call,
   for example "oval mats: window opening", "clipping photos boxed", or
   "facing page cut off".

To save context, you do not need to re-view a crop after a tiny correction.
Always view the overview once, and every crop at least once.

## Report

When all ids in your batch are done, reply with only these lines:

- one line per id: `<id> <n boxes> <short note>`
- a final line: `done <k>/<total>`, plus any failures

Do not edit any code or other files.

## Hard rule: no blind labels

If a Read of a PNG fails or returns no image (for example "media removed:
request limit"), do NOT save estimated boxes for that id. Skip it and report
`SKIPPED <id> image not viewable`. To save image budget, view each crop only
once and don't re-view the overview after small corrections.
