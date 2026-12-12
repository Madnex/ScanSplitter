import { usageLine } from "@/lib/cloudUsage";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Check, ChevronLeft, ChevronRight, ExternalLink, Trash2, Undo2 } from "lucide-react";
import { ImageCanvas } from "@/components/ImageCanvas";
import { Button } from "@/components/ui/button";
import { Toast } from "@/components/Toast";
import { useToast } from "@/hooks/useToast";
import { datasetsApi, DatasetsApiError, NEGATIVE_KINDS } from "@/lib/datasetsApi";
import { cn } from "@/lib/utils";
import type { BoundingBox } from "@/types";
import type { Item, Negative, NegativeKind, Rect } from "@/types/datasets";
import { DETECTOR_COLORS } from "./lib";
import { Kbd, Notice, PrivacyBadge, StatusBadge, TierBadge } from "./shared";

const SUGGESTED_TAGS = [
  "color_print", "polaroid", "loose_open_lid", "loose_closed_lid", "dark_page", "glassine",
  "empty_sleeve", "light_sky", "scalloped", "borderless", "packed", "phone",
];
const newId = () => crypto.randomUUID().slice(0, 8);
const toBox = (rect: Rect): BoundingBox => ({ id: newId(), centerX: rect[0], centerY: rect[1], width: rect[2], height: rect[3], angle: rect[4] });
const toRect = (box: BoundingBox): Rect => [box.centerX, box.centerY, box.width, box.height, box.angle].map((v) => Math.round(v * 100) / 100) as Rect;

function isTyping(target: EventTarget | null) {
  return target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement
    || (target instanceof HTMLElement && target.isContentEditable);
}

export function LabelingView({ queue, index, setIndex, onExit }: {
  queue: string[];
  index: number;
  setIndex: (index: number) => void;
  onExit: () => void;
}) {
  const itemId = queue[index];
  const [item, setItem] = useState<Item | null>(null);
  const [boxes, setBoxes] = useState<BoundingBox[]>([]);
  const [negatives, setNegatives] = useState<Negative[]>([]);
  const [tags, setTags] = useState<string[]>([]);
  const [notes, setNotes] = useState("");
  const [dirty, setDirty] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [pickKind, setPickKind] = useState(false);
  const [visible, setVisible] = useState<Record<string, boolean>>({ claude: true, v7: false, v5: false, vlm: false, project: false, consensus: false });
  const [error, setError] = useState<string | null>(null);
  const [edgeUrl, setEdgeUrl] = useState<string | null>(null);
  const [doneCount, setDoneCount] = useState(0);
  const busy = useRef(false);
  const tagInput = useRef<HTMLInputElement>(null);
  const { toast, showToast, clearToast } = useToast();

  // Load the item and seed the editor: gold boxes first, then Claude's pre-label,
  // then saved (silver) boxes, the consensus, and finally v7.
  useEffect(() => {
    let cancelled = false;
    if (!itemId) return;
    datasetsApi.item(itemId).then((loaded) => {
      if (cancelled) return;
      const claude = loaded.prelabels.claude?.rects;
      const seed = loaded.label_status === "gold" && loaded.gt_rects.length ? loaded.gt_rects
        : claude ? claude
        : loaded.gt_rects.length ? loaded.gt_rects
        : loaded.consensus.length ? loaded.consensus
        : (loaded.prelabels.v7?.rects ?? []);
      setItem(loaded);
      setBoxes(seed.map(toBox));
      setNegatives(loaded.negatives);
      setTags(loaded.tags);
      setNotes(loaded.notes);
      setDirty(false);
      setSelected([]);
      setPickKind(false);
      setError(null);
    }).catch((reason: unknown) => { if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason)); });
    const next = queue[index + 1];
    if (next) new Image().src = datasetsApi.previewUrl(next);
    return () => { cancelled = true; };
  }, [itemId, queue, index]);

  // Edge-check strip: zoomed crops of each box side from the full-resolution scan.
  useEffect(() => {
    if (!item || boxes.length === 0) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      datasetsApi.edgeStrip(item.id, boxes.slice(0, 12).map(toRect)).then((blob) => {
        if (controller.signal.aborted) return;
        setEdgeUrl((previous) => { if (previous) URL.revokeObjectURL(previous); return URL.createObjectURL(blob); });
      }).catch(() => { if (!controller.signal.aborted) setEdgeUrl(null); });
    }, 350);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [item, boxes]);

  const payload = useCallback(() => ({
    gt_rects: boxes.map(toRect), negatives, tags, notes,
  }), [boxes, negatives, tags, notes]);

  const report = useCallback((reason: unknown) => {
    const message = reason instanceof DatasetsApiError && reason.status === 423
      ? `${reason.message}`
      : reason instanceof Error ? reason.message : String(reason);
    setError(message);
    showToast(message, "error");
  }, [showToast]);

  const go = useCallback(async (target: number) => {
    if (busy.current || !item || target < 0 || target >= queue.length) return;
    busy.current = true;
    try {
      if (dirty) await datasetsApi.patchItem(item.id, payload()); // keep edits as a draft, status unchanged
      setIndex(target);
    } catch (reason) { report(reason); } finally { busy.current = false; }
  }, [dirty, item, payload, queue.length, report, setIndex]);

  const finish = useCallback(async (status: "gold" | "rejected", allowEmpty = false) => {
    if (busy.current || !item) return;
    if (status === "gold" && boxes.length === 0 && !allowEmpty) {
      showToast("No boxes. Draw one, or press Shift+Enter to accept a scan with no photos.", "info");
      return;
    }
    busy.current = true;
    try {
      await datasetsApi.patchItem(item.id, status === "gold"
        ? { ...payload(), label_status: "gold", allow_empty: allowEmpty }
        : { label_status: "rejected" });
      setDoneCount((n) => n + 1);
      showToast(status === "gold" ? "Accepted as gold" : "Rejected", "success");
      if (index + 1 < queue.length) setIndex(index + 1);
      else { setDirty(false); showToast("End of the queue", "info"); }
    } catch (reason) { report(reason); } finally { busy.current = false; }
  }, [boxes.length, index, item, payload, queue.length, report, setIndex, showToast]);

  const commitNegative = useCallback((kind: NegativeKind) => {
    const chosen = boxes.filter((b) => selected.includes(b.id));
    if (!chosen.length) return;
    setNegatives((previous) => [...previous, ...chosen.map((b) => ({ kind, rect: toRect(b) }))]);
    setBoxes((previous) => previous.filter((b) => !selected.includes(b.id)));
    setSelected([]);
    setPickKind(false);
    setDirty(true);
  }, [boxes, selected]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (document.querySelector("dialog[open]") || event.metaKey || event.ctrlKey || event.altKey) return;
      if (isTyping(event.target)) {
        if (event.key === "Escape" && event.target instanceof HTMLElement) event.target.blur();
        return;
      }
      if (pickKind) {
        const kind = NEGATIVE_KINDS[Number(event.key) - 1];
        if (kind) { event.preventDefault(); commitNegative(kind); }
        else if (event.key === "Escape") { event.preventDefault(); setPickKind(false); }
        return;
      }
      switch (event.key) {
        case "Enter": event.preventDefault(); void finish("gold", event.shiftKey); break;
        case "j": case "J": event.preventDefault(); void go(index + 1); break;
        case "k": case "K": event.preventDefault(); void go(index - 1); break;
        case "x": case "X": event.preventDefault(); void finish("rejected"); break;
        case "t": case "T": event.preventDefault(); tagInput.current?.focus(); break;
        case "n": case "N":
          event.preventDefault();
          if (selected.length) setPickKind(true);
          else showToast("Select a box first, then press N to mark it as a negative.", "info");
          break;
        case "Escape": if (!selected.length) onExit(); break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [commitNegative, finish, go, index, onExit, pickKind, selected.length, showToast]);

  const overlays = useMemo(() => {
    if (!item) return [];
    const layers = Object.entries(item.prelabels)
      .filter(([name]) => visible[name])
      .map(([name, p]) => ({ key: name, color: DETECTOR_COLORS[name] ?? "#94a3b8", rects: p.rects, dashed: true }));
    if (visible.consensus && item.consensus.length) layers.push({ key: "consensus", color: DETECTOR_COLORS.consensus, rects: item.consensus, dashed: true });
    if (negatives.length) layers.push({ key: "negatives", color: DETECTOR_COLORS.negative, rects: negatives.map((n) => n.rect), dashed: false });
    return layers;
  }, [item, negatives, visible]);

  const edit = <T,>(setter: (value: T) => void) => (value: T) => { setter(value); setDirty(true); };
  const applyRects = (rects: Rect[]) => { setBoxes(rects.map(toBox)); setSelected([]); setDirty(true); };
  const toggleTag = (tag: string) => edit(setTags)(tags.includes(tag) ? tags.filter((t) => t !== tag) : [...tags, tag]);

  if (!itemId) return <Notice>The queue is empty. Pick items in the Browser first.</Notice>;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="outline" size="sm" onClick={onExit}><ArrowLeft className="h-4 w-4" /> Browser</Button>
        <div className="flex items-center gap-1">
          <Button variant="outline" size="icon" aria-label="Previous (K)" onClick={() => void go(index - 1)} disabled={index === 0}><ChevronLeft className="h-4 w-4" /></Button>
          <span className="min-w-20 text-center text-sm tabular-nums" data-testid="queue-position">{index + 1} / {queue.length}</span>
          <Button variant="outline" size="icon" aria-label="Next (J)" onClick={() => void go(index + 1)} disabled={index + 1 >= queue.length}><ChevronRight className="h-4 w-4" /></Button>
        </div>
        {item && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <StatusBadge status={item.label_status} /><TierBadge tier={item.tier} /><PrivacyBadge privacy={item.privacy} />
            <span className="text-muted-foreground">{item.group || "no group"} · {item.source}</span>
            {item.disagreement !== null && <span className="rounded bg-muted px-1.5 py-0.5 text-xs tabular-nums">disagreement {item.disagreement.toFixed(2)}</span>}
            {dirty && <span className="text-xs text-amber-600">unsaved edits</span>}
          </div>
        )}
        <div className="ml-auto flex items-center gap-2">
          <span className="text-xs text-muted-foreground">{doneCount} done this session</span>
          <Button variant="secondary" size="sm" onClick={() => void finish("rejected")}><Trash2 className="h-4 w-4" /> Reject <Kbd>X</Kbd></Button>
          <Button size="sm" onClick={() => void finish("gold")}><Check className="h-4 w-4" /> Accept as gold <Kbd>Enter</Kbd></Button>
        </div>
      </div>
      {error && <Notice tone="error">{error}</Notice>}

      <div className="grid gap-4 lg:h-[calc(100vh-13rem)] lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="h-[60vh] min-h-[360px] rounded-xl border bg-card p-3 lg:h-full" data-testid="label-canvas">
          <ImageCanvas
            imageUrl={item ? datasetsApi.previewUrl(item.id) : null}
            originalImageSize={item?.width && item.height ? { width: item.width, height: item.height } : undefined}
            boxes={boxes}
            onBoxesChange={edit(setBoxes)}
            onSelectionChange={setSelected}
            overlays={overlays}
          />
        </div>

        <aside className="space-y-3 overflow-y-auto pr-1 lg:h-full">
          {pickKind && (
            <Notice tone="warn">
              Negative type for {selected.length} box{selected.length === 1 ? "" : "es"}:{" "}
              {NEGATIVE_KINDS.map((kind, i) => <button key={kind} type="button" className="mr-2 underline" onClick={() => commitNegative(kind)}><Kbd>{i + 1}</Kbd> {kind.replace("_", " ")}</button>)}
              <span className="text-xs">Esc cancels</span>
            </Notice>
          )}

          <Panel title="Pre-label overlays">
            {item && Object.keys(item.prelabels).length === 0 && !item.consensus.length && <p className="text-xs text-muted-foreground">No pre-labels yet. Queue a pre-label from the Browser.</p>}
            {item && Object.entries(item.prelabels).map(([name, p]) => (
              <div key={name} className="flex items-center gap-2 text-sm" title={p.usage ? usageLine(p.usage) : p.model ?? undefined}>
                <label className="flex flex-1 flex-wrap items-center gap-x-2">
                  <input type="checkbox" checked={!!visible[name]} onChange={(e) => setVisible({ ...visible, [name]: e.target.checked })} />
                  <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: DETECTOR_COLORS[name] }} />
                  {name} <span className="text-xs text-muted-foreground">{p.rects.length} box{p.rects.length === 1 ? "" : "es"}{p.runtime ? ` · ${p.runtime}s` : ""}</span>
                  {p.usage && <span data-testid="layer-usage" className="basis-full pl-6 text-[11px] text-muted-foreground">{usageLine(p.usage)}</span>}
                </label>
                <button type="button" className="text-xs underline" onClick={() => applyRects(p.rects)}>use</button>
              </div>
            ))}
            {item && item.consensus.length > 0 && (
              <div className="flex items-center gap-2 text-sm">
                <label className="flex flex-1 items-center gap-2">
                  <input type="checkbox" checked={!!visible.consensus} onChange={(e) => setVisible({ ...visible, consensus: e.target.checked })} />
                  <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: DETECTOR_COLORS.consensus }} />
                  consensus <span className="text-xs text-muted-foreground">{item.consensus.length}</span>
                </label>
                <button type="button" className="text-xs underline" onClick={() => applyRects(item.consensus)}>use</button>
              </div>
            )}
          </Panel>

          <Panel title={`Boxes (${boxes.length})`}>
            {boxes.map((box, i) => (
              <div key={box.id} className={cn("flex items-center justify-between rounded px-1.5 py-0.5 text-xs", selected.includes(box.id) && "bg-primary/10")}>
                <span>#{i + 1} · {Math.round(box.width)} x {Math.round(box.height)} · {box.angle.toFixed(1)}°</span>
                <button type="button" className="underline" onClick={() => { setSelected([box.id]); setPickKind(true); }}>negative</button>
              </div>
            ))}
            {negatives.map((neg, i) => (
              <div key={i} className="flex items-center justify-between rounded bg-rose-500/10 px-1.5 py-0.5 text-xs">
                <span className="text-rose-700 dark:text-rose-300">negative: {neg.kind.replace("_", " ")} · {Math.round(neg.rect[2])} x {Math.round(neg.rect[3])}</span>
                <span className="flex gap-2">
                  <button type="button" aria-label="Restore as box" onClick={() => { setBoxes([...boxes, toBox(neg.rect)]); setNegatives(negatives.filter((_, j) => j !== i)); setDirty(true); }}><Undo2 className="h-3.5 w-3.5" /></button>
                  <button type="button" aria-label="Delete negative" onClick={() => { setNegatives(negatives.filter((_, j) => j !== i)); setDirty(true); }}><Trash2 className="h-3.5 w-3.5" /></button>
                </span>
              </div>
            ))}
          </Panel>

          <Panel title="Edge check">
            {edgeUrl && boxes.length ? (
              <div>
                <div className="grid grid-cols-4 gap-px text-center text-[10px] text-muted-foreground"><span>left</span><span>right</span><span>top</span><span>bottom</span></div>
                <img src={edgeUrl} alt="Zoomed crops of each box edge" className="w-full rounded border [image-rendering:pixelated]" />
                <p className="mt-1 text-xs text-muted-foreground">The box edge runs through the middle of each tile. Only the photo should be on the inside.</p>
              </div>
            ) : <p className="text-xs text-muted-foreground">Appears once there is a box.</p>}
          </Panel>

          <Panel title="Tags">
            <div className="flex flex-wrap gap-1">
              {Array.from(new Set([...SUGGESTED_TAGS, ...tags])).map((tag) => (
                <button key={tag} type="button" onClick={() => toggleTag(tag)} aria-pressed={tags.includes(tag)}
                  className={cn("rounded-full border px-2 py-0.5 text-xs", tags.includes(tag) ? "border-primary bg-primary text-primary-foreground" : "hover:bg-muted")}>{tag.replaceAll("_", " ")}</button>
              ))}
            </div>
            <input ref={tagInput} placeholder="Add tag, then Enter (T focuses)" aria-label="Add tag"
              className="mt-2 h-8 w-full rounded-md border border-input bg-transparent px-2 text-sm"
              onKeyDown={(e) => {
                if (e.key !== "Enter") return;
                e.preventDefault();
                const value = e.currentTarget.value.trim().toLowerCase().replace(/\s+/g, "_");
                if (value && !tags.includes(value)) edit(setTags)([...tags, value]);
                e.currentTarget.value = "";
              }} />
            <textarea value={notes} onChange={(e) => edit(setNotes)(e.target.value)} placeholder="Notes" aria-label="Notes" rows={2}
              className="mt-2 w-full rounded-md border border-input bg-transparent px-2 py-1 text-sm" />
          </Panel>

          {item && (item.attribution || item.page_url) && (
            <Panel title="Provenance">
              <p className="text-xs text-muted-foreground">{item.attribution}</p>
              {item.page_url && <a className="inline-flex items-center gap-1 text-xs underline" href={item.page_url} target="_blank" rel="noreferrer">source page <ExternalLink className="h-3 w-3" /></a>}
            </Panel>
          )}

          <Panel title="Keys">
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs text-muted-foreground">
              <dt><Kbd>Enter</Kbd></dt><dd>accept as gold, next</dd>
              <dt><Kbd>Shift+Enter</Kbd></dt><dd>accept with no photos</dd>
              <dt><Kbd>J</Kbd> <Kbd>K</Kbd></dt><dd>next / previous</dd>
              <dt><Kbd>N</Kbd></dt><dd>selected box becomes a negative (1 to 4 picks type)</dd>
              <dt><Kbd>X</Kbd></dt><dd>reject</dd>
              <dt><Kbd>T</Kbd></dt><dd>tags</dd>
              <dt><Kbd>Del</Kbd></dt><dd>delete selected box</dd>
              <dt><Kbd>Esc</Kbd></dt><dd>back to the browser</dd>
            </dl>
          </Panel>
        </aside>
      </div>
      {toast && <Toast key={toast.id} message={toast.message} type={toast.type} onClose={clearToast} />}
    </div>
  );
}

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-1.5 rounded-xl border bg-card p-3">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</h3>
      {children}
    </section>
  );
}
