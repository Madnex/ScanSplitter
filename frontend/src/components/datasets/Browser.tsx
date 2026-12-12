import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, Layers, Play, Sparkles, Tag, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { datasetsApi } from "@/lib/datasetsApi";
import { cn } from "@/lib/utils";
import type { ItemFilters, ItemSummary } from "@/types/datasets";
import { PrelabelDialog } from "./PrelabelDialog";
import { Notice, PrivacyBadge, StatusBadge, TierBadge } from "./shared";
import { visibleRange } from "./virtual";

const PAGE = 120;
const TILE_MIN = 176;
const TILE_GAP = 12;
const CAPTION = 76;
const PADDING = 24; // scroller p-3 on both sides

const SORTS: Record<string, string> = {
  disagreement: "Disagreement (high first)",
  disagreement_asc: "Disagreement (low first)",
  imported: "Recently imported",
  group: "Group",
  id: "Id",
};

const SELECT = "h-9 rounded-md border border-input bg-background px-2 text-sm";

export function Browser({ filters, setFilters, sort, setSort, onLabel }: {
  filters: ItemFilters;
  setFilters: (filters: ItemFilters) => void;
  sort: string;
  setSort: (sort: string) => void;
  onLabel: (id: string) => void;
}) {
  const [total, setTotal] = useState<number | null>(null);
  const [cache, setCache] = useState<Map<number, ItemSummary>>(new Map());
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [prelabel, setPrelabel] = useState(false);
  const [bulkValue, setBulkValue] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [viewport, setViewport] = useState({ width: 900, height: 600, top: 0 });
  const inflight = useRef(new Set<number>());
  const queryKey = JSON.stringify([filters, sort, version]);
  const queryRef = useRef(queryKey);
  useEffect(() => { queryRef.current = queryKey; }, [queryKey]);

  // Reset when the query changes. The first page doubles as the total count.
  useEffect(() => {
    let cancelled = false;
    inflight.current = new Set();
    datasetsApi.items(filters, sort, 0, PAGE).then((page) => {
      if (cancelled) return;
      setTotal(page.total);
      setCache(new Map(page.items.map((item, i) => [i, item])));
      setError(null);
      inflight.current.add(0);
    }).catch((reason: unknown) => { if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason)); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queryKey]);

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const measure = () => setViewport({ width: element.clientWidth, height: element.clientHeight, top: element.scrollTop });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    element.addEventListener("scroll", measure, { passive: true });
    return () => { observer.disconnect(); element.removeEventListener("scroll", measure); };
  }, []);

  const innerWidth = Math.max(TILE_MIN, viewport.width - PADDING);
  const columns = Math.max(1, Math.floor((innerWidth + TILE_GAP) / (TILE_MIN + TILE_GAP)));
  const tileWidth = (innerWidth - TILE_GAP * (columns - 1)) / columns;
  const rowHeight = Math.round(tileWidth * 0.78) + CAPTION + TILE_GAP;
  const rows = total ? Math.ceil(total / columns) : 0;
  const range = visibleRange(viewport.top, viewport.height, rowHeight, rows, 2);

  // Fetch the pages that the visible window needs.
  useEffect(() => {
    if (total === null || rows === 0) return;
    const first = Math.floor((range.firstRow * columns) / PAGE);
    const last = Math.floor(Math.min(total - 1, (range.lastRow + 1) * columns - 1) / PAGE);
    for (let page = first; page <= last; page += 1) {
      if (inflight.current.has(page)) continue;
      inflight.current.add(page);
      const expected = queryKey;
      datasetsApi.items(filters, sort, page * PAGE, PAGE).then((result) => {
        setCache((previous) => {
          if (expected !== queryRef.current) return previous;
          const next = new Map(previous);
          result.items.forEach((item, i) => next.set(page * PAGE + i, item));
          return next;
        });
      }).catch((reason: unknown) => {
        inflight.current.delete(page);
        setError(reason instanceof Error ? reason.message : String(reason));
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range.firstRow, range.lastRow, columns, total, queryKey]);

  const patch = (changes: Partial<ItemFilters>) => { setFilters({ ...filters, ...changes }); setSelected(new Set()); };
  const toggle = useCallback((id: string) => setSelected((previous) => {
    const next = new Set(previous);
    if (!next.delete(id)) next.add(id);
    return next;
  }), []);

  const selectAllFiltered = async () => {
    const { ids } = await datasetsApi.itemIds(filters, sort);
    setSelected(new Set(ids));
  };

  const bulk = async (action: "add_tags" | "remove_tags" | "reject" | "unreject" | "set_group", value?: unknown) => {
    try {
      const { changed } = await datasetsApi.bulk(Array.from(selected), action, value);
      setMessage(`${changed} item${changed === 1 ? "" : "s"} updated`);
      setSelected(new Set());
      setVersion((v) => v + 1);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const items = useMemo(() => {
    const visible: { index: number; item: ItemSummary | undefined }[] = [];
    for (let index = range.firstRow * columns; index < Math.min(total ?? 0, (range.lastRow + 1) * columns); index += 1) {
      visible.push({ index, item: cache.get(index) });
    }
    return visible;
  }, [range.firstRow, range.lastRow, columns, total, cache]);

  const hasFilters = Object.values(filters).some(Boolean);

  return (
    <div className="flex h-[calc(100vh-9.5rem)] min-h-[420px] flex-col gap-3">
      <div className="flex flex-wrap items-end gap-2">
        <Input className="w-44" placeholder="Search id, title, file" aria-label="Search" value={filters.q ?? ""} onChange={(e) => patch({ q: e.target.value })} />
        <select className={SELECT} aria-label="Source" value={filters.source ?? ""} onChange={(e) => patch({ source: e.target.value })}>
          <option value="">All sources</option>
          <option value="pool">Public pool</option><option value="benchmark">Benchmark</option>
          <option value="project">Projects</option><option value="folder">Folders</option>
        </select>
        <select className={SELECT} aria-label="Privacy" value={filters.privacy ?? ""} onChange={(e) => patch({ privacy: e.target.value })}>
          <option value="">Any privacy</option><option value="private">Private</option><option value="public">Public</option>
        </select>
        <select className={SELECT} aria-label="Tier" value={filters.tier ?? ""} onChange={(e) => patch({ tier: e.target.value })}>
          <option value="">Any tier</option>
          {["unassigned", "dev", "gate", "sealed"].map((t) => <option key={t}>{t}</option>)}
        </select>
        <select className={SELECT} aria-label="Label status" value={filters.status ?? ""} onChange={(e) => patch({ status: e.target.value })}>
          <option value="">Any status</option>
          {["unlabeled", "prelabeled", "silver", "gold", "rejected"].map((t) => <option key={t}>{t}</option>)}
        </select>
        <Input className="w-32" placeholder="Group" aria-label="Group" value={filters.group ?? ""} onChange={(e) => patch({ group: e.target.value })} />
        <Input className="w-28" placeholder="Tag" aria-label="Tag" value={filters.tag ?? ""} onChange={(e) => patch({ tag: e.target.value })} />
        <div className="flex items-center gap-1 text-xs text-muted-foreground">
          disagreement
          <Input className="w-16" type="number" step="0.05" min="0" max="1" aria-label="Minimum disagreement" value={filters.dmin ?? ""} onChange={(e) => patch({ dmin: e.target.value })} />
          to
          <Input className="w-16" type="number" step="0.05" min="0" max="1" aria-label="Maximum disagreement" value={filters.dmax ?? ""} onChange={(e) => patch({ dmax: e.target.value })} />
        </div>
        <select className={cn(SELECT, "ml-auto")} aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value)}>
          {Object.entries(SORTS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        {hasFilters && <Button variant="ghost" size="sm" onClick={() => { setFilters({}); setSelected(new Set()); }}><X className="h-3.5 w-3.5" /> Clear</Button>}
      </div>

      <div className="flex min-h-9 flex-wrap items-center gap-2 text-sm">
        <span className="tabular-nums text-muted-foreground">{total === null ? "Loading…" : `${total} item${total === 1 ? "" : "s"}`}</span>
        <Button size="sm" variant="outline" disabled={!total} onClick={() => void selectAllFiltered()}>Select all {total ?? ""}</Button>
        {selected.size > 0 && (
          <>
            <span className="font-medium">{selected.size} selected</span>
            <Input className="w-36" placeholder="group or tags" aria-label="Bulk value" value={bulkValue} onChange={(e) => setBulkValue(e.target.value)} />
            <Button size="sm" variant="secondary" disabled={!bulkValue.trim()} onClick={() => void bulk("set_group", bulkValue.trim())}><Layers className="h-3.5 w-3.5" /> Set group</Button>
            <Button size="sm" variant="secondary" disabled={!bulkValue.trim()} onClick={() => void bulk("add_tags", bulkValue.split(",").map((t) => t.trim()).filter(Boolean))}><Tag className="h-3.5 w-3.5" /> Add tags</Button>
            <Button size="sm" variant="secondary" disabled={!bulkValue.trim()} onClick={() => void bulk("remove_tags", bulkValue.split(",").map((t) => t.trim()).filter(Boolean))}>Remove tags</Button>
            <Button size="sm" variant="secondary" onClick={() => void bulk("reject")}><Trash2 className="h-3.5 w-3.5" /> Reject</Button>
            <Button size="sm" variant="secondary" onClick={() => setPrelabel(true)}><Sparkles className="h-3.5 w-3.5" /> Pre-label</Button>
            <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>Clear selection</Button>
          </>
        )}
        <Button size="sm" className="ml-auto" disabled={!total} onClick={() => { const first = cache.get(0); if (first) onLabel(first.id); }}>
          <Play className="h-3.5 w-3.5" /> Label this list
        </Button>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {message && <Notice>{message}</Notice>}

      <div ref={scroller} className="relative flex-1 overflow-y-auto rounded-xl border bg-muted/20 p-3" data-testid="browser-scroller">
        {total === 0 && <p className="py-20 text-center text-muted-foreground">No items match. Import data from the Overview tab.</p>}
        <div style={{ height: rows * rowHeight, position: "relative" }}>
          {items.map(({ index, item }) => {
            const row = Math.floor(index / columns);
            const col = index % columns;
            return (
              <div key={index} className="absolute" style={{ top: row * rowHeight, left: col * (tileWidth + TILE_GAP), width: tileWidth, height: rowHeight - TILE_GAP }}>
                {item ? (
                  <Tile item={item} selected={selected.has(item.id)} onToggle={() => toggle(item.id)} onOpen={() => onLabel(item.id)} />
                ) : <div className="h-full animate-pulse rounded-lg bg-muted" />}
              </div>
            );
          })}
        </div>
      </div>
      {prelabel && (
        <PrelabelDialog target={{ ids: Array.from(selected) }} count={selected.size} onClose={() => setPrelabel(false)} onDone={() => setVersion((v) => v + 1)} />
      )}
    </div>
  );
}

function Tile({ item, selected, onToggle, onOpen }: { item: ItemSummary; selected: boolean; onToggle: () => void; onOpen: () => void }) {
  return (
    <div className={cn("group relative flex h-full flex-col overflow-hidden rounded-lg border bg-card shadow-sm", selected && "ring-2 ring-primary")}>
      <button type="button" onClick={onOpen} className="relative min-h-0 flex-1 bg-black/5 dark:bg-white/5" aria-label={`Label ${item.title ?? item.id.slice(0, 8)}`}>
        <img src={datasetsApi.thumbUrl(item.id)} alt="" loading="lazy" decoding="async" className="absolute inset-0 h-full w-full object-contain" />
        {item.disagreement !== null && (
          <span className="absolute bottom-1 right-1 rounded bg-black/70 px-1.5 py-0.5 text-[11px] tabular-nums text-white">d {item.disagreement.toFixed(2)}</span>
        )}
      </button>
      <button type="button" onClick={onToggle} aria-pressed={selected} aria-label={selected ? "Deselect" : "Select"}
        className={cn("absolute left-1.5 top-1.5 flex h-5 w-5 items-center justify-center rounded border bg-background/90 shadow-sm", selected ? "border-primary bg-primary text-primary-foreground" : "opacity-0 group-hover:opacity-100 focus-visible:opacity-100")}>
        {selected && <Check className="h-3.5 w-3.5" />}
      </button>
      <div className="space-y-1 overflow-hidden px-2 py-1.5 text-xs" style={{ height: CAPTION }}>
        <div className="flex flex-wrap items-center gap-1"><StatusBadge status={item.label_status} /><TierBadge tier={item.tier} /><PrivacyBadge privacy={item.privacy} /></div>
        <div className="truncate text-muted-foreground" title={`${item.group || "no group"} · ${item.source}`}>{item.group || "no group"} · {item.n_rects} box{item.n_rects === 1 ? "" : "es"}{item.n_negatives ? ` · ${item.n_negatives} neg` : ""}</div>
      </div>
    </div>
  );
}
