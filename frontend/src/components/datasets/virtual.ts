/** Rows to render for a vertically virtualized grid (with `overscan` rows on each side). */
export function visibleRange(scrollTop: number, viewportHeight: number, rowHeight: number, rows: number, overscan = 2) {
  if (rows <= 0 || rowHeight <= 0) return { firstRow: 0, lastRow: -1 };
  const first = Math.floor(scrollTop / rowHeight) - overscan;
  const last = Math.ceil((scrollTop + viewportHeight) / rowHeight) + overscan;
  return { firstRow: Math.max(0, first), lastRow: Math.min(rows - 1, last) };
}
