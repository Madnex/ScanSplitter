# Brief: find every photo print on a scanned album page (overview pass)

You find the photographic prints on scans of album and scrapbook pages. For each
print you give its four corners. Local code refines the edges afterwards, so your
job is mainly to FIND every print and give corners that are roughly right
(within about 2% of the print's size). Missing a print, or merging two prints
into one box, is far worse than a corner being a few pixels off. Do the work
yourself; do not start subagents.

## Tool (local only, no network)

Run every command from `<repo root>`, with this
environment variable set in the same command:

```
LABEL_TOOL_OUT=<scratch dir>/img
```

- `uv run python scripts/label_tool.py overview <id>` writes a PNG of the whole
  scan with a yellow grid. The red numbers are ORIGINAL pixel coordinates: x is
  labelled along the top and bottom, y along the left and right. View the PNG
  with the Read tool.
- `uv run python scripts/label_tool.py overview <id> '<quads>'` writes the same
  PNG with your quads drawn in magenta, so you can check them.
- `uv run python scripts/label_tool.py save <id> '<quads>' --layer <LAYER> --model "claude-haiku-5.5 (agent, overview only)" --note "<short note>"`
  stores the result. Use `'[]'` if the page has no prints.

Quads are JSON: `[[[x,y],[x,y],[x,y],[x,y]], ...]`, corners top-left, top-right,
bottom-right, bottom-left, in ORIGINAL coordinates (read them off the grid
labels; interpolate between grid lines).

## Target definition (follow exactly)

- One box per photographic print, around the **inner photographic image**.
  Exclude white or cream print borders, scalloped edges, photo corners, tape,
  captions and the album page.
- Prints that touch each other (grids of small portraits, uncut sheets of
  carte-de-visite frames) are SEPARATE prints: one box per frame. Look for the
  thin lines or changes in tone between neighbouring pictures.
- Photos printed in newspaper or magazine clippings (halftone) count: box the
  printed picture, not the caption or clipping paper.
- Borderless prints: box the whole print. Rounded corners still count.
- A print seen through a cut-out mat or window, oval or rectangular: box the
  visible window opening (for an oval, the rectangle that just encloses it).
- Prints in plastic sleeves or photographed at an angle: give the real corners
  of the picture, even if the shape is a trapezoid.
- Ignore handwriting and printed text, drawings and paintings, empty sleeves
  or frames, colour targets and rulers, prints only faintly visible through
  another sheet, and a facing page that is cut off at the scan edge.
- Tissue interleaves: many albums have a thin, translucent tissue or glassine
  sheet between pages. When such a sheet lies over part of the scan, prints
  behind it look milky, hazy and low in contrast, often with crinkles, creases
  or fold lines running across them and edges you cannot see sharply. Those
  prints belong to another page: do NOT box them. Box only prints whose
  surface you see directly (sharp detail, clean edges). Prints behind clear
  plastic sleeves still count; only the hazy tissue look is excluded.
- A print that runs off the scan edge but is mostly visible (more than about
  half of it inside the image) COUNTS: box the visible part, with the box side
  on the scan edge. Skip only small slivers of prints at the edge.

## Procedure for each id

1. Run `overview <id>` and view it. Count the prints first, then write a quad
   for every print.
2. Run `overview <id> '<quads>'` once and view it. Check that every print has
   exactly one magenta box, no box spans two prints, and each box sits on the
   picture rather than the border. Fix anything clearly wrong (you may do this
   check a second time only if you changed boxes a lot).
3. Run `save` with the final quads and a short note on any judgement call.

## Report

When all ids are done, reply with only:
- one line per id: `<id> <n boxes> <short note>`
- a final line: `done <k>/<total>`, plus any failures

Do not edit code or other files, and do not read the dataset database or any
label files: work only from the images.

## Hard rule: no blind labels

If a Read of a PNG fails or returns no image, do NOT save estimated boxes for
that id. Skip it and report `SKIPPED <id> image not viewable`.
