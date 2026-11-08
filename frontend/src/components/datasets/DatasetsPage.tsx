import { useCallback, useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { cn } from "@/lib/utils";
import { datasetsApi } from "@/lib/datasetsApi";
import type { ItemFilters } from "@/types/datasets";
import { Browser } from "./Browser";
import { ExportPanel } from "./ExportPanel";
import { GroupsTiers } from "./GroupsTiers";
import { LabelingView } from "./LabelingView";
import { Overview } from "./Overview";
import { Notice } from "./shared";

type Tab = "overview" | "browser" | "label" | "groups" | "export";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "browser", label: "Browser" },
  { id: "label", label: "Labeling" },
  { id: "groups", label: "Groups & tiers" },
  { id: "export", label: "Export" },
];

function tabFromHash(): Tab {
  const hash = window.location.hash.replace("#", "") as Tab;
  return TABS.some((t) => t.id === hash) ? hash : "overview";
}

/** Developer page: collect, pre-label, label, split and export the real-scan dataset. */
export function DatasetsPage() {
  const [tab, setTabState] = useState<Tab>(tabFromHash);
  const [filters, setFilters] = useState<ItemFilters>({});
  const [sort, setSort] = useState("disagreement");
  const [queue, setQueue] = useState<string[]>([]);
  const [index, setIndex] = useState(0);
  const [status, setStatus] = useState<"loading" | "ready" | "disabled">("loading");

  const setTab = useCallback((next: Tab) => { window.location.hash = next; setTabState(next); }, []);

  useEffect(() => {
    datasetsApi.status().then(() => setStatus("ready")).catch(() => setStatus("disabled"));
    const onHash = () => setTabState(tabFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const openBrowser = (next: ItemFilters) => { setFilters(next); setTab("browser"); };

  // The labeling queue is the browser's current list (same filters and sort).
  const startLabeling = async (firstId: string) => {
    const { ids } = await datasetsApi.itemIds(filters, sort);
    const list = ids.length ? ids : [firstId];
    setQueue(list);
    setIndex(Math.max(0, list.indexOf(firstId)));
    setTab("label");
  };

  if (status === "disabled") {
    return (
      <main className="mx-auto max-w-xl p-10">
        <Notice tone="warn">Dataset management is disabled. Start the server in local mode with <code className="font-mono">SCANSPLITTER_DATASETS=1</code>.</Notice>
        <a href="/" className="mt-4 inline-block text-sm underline">Back to ScanSplitter</a>
      </main>
    );
  }

  return (
    <main className="min-h-screen bg-muted/30">
      <header className="sticky top-0 z-20 border-b bg-background/95 backdrop-blur">
        <div className="mx-auto flex max-w-[1800px] flex-wrap items-center gap-x-6 gap-y-2 px-6 py-3">
          <a href="/" className="rounded-lg p-2 hover:bg-muted" aria-label="Back to ScanSplitter"><ArrowLeft className="h-4 w-4" /></a>
          <div>
            <h1 className="text-lg font-semibold tracking-tight">Datasets</h1>
            <p className="text-xs text-muted-foreground">Collect, label, split and export the real scans behind detector work</p>
          </div>
          <nav aria-label="Datasets sections" className="flex gap-1 rounded-lg bg-muted p-1 sm:ml-6">
            {TABS.map((t) => (
              <button key={t.id} type="button" aria-current={tab === t.id ? "page" : undefined} onClick={() => setTab(t.id)}
                className={cn("rounded-md px-3 py-1.5 text-sm transition-colors", tab === t.id ? "bg-background font-medium shadow-sm" : "text-muted-foreground hover:text-foreground")}>
                {t.label}
              </button>
            ))}
          </nav>
        </div>
      </header>
      <div className="mx-auto max-w-[1800px] px-6 py-5">
        {tab === "overview" && <Overview onOpenBrowser={(f) => openBrowser(f)} />}
        {tab === "browser" && <Browser filters={filters} setFilters={setFilters} sort={sort} setSort={setSort} onLabel={(id) => void startLabeling(id)} />}
        {tab === "label" && (queue.length
          ? <LabelingView queue={queue} index={index} setIndex={setIndex} onExit={() => setTab("browser")} />
          : <Notice>Choose an item in the Browser to start labeling; the queue follows the browser filters, disagreement first.</Notice>)}
        {tab === "groups" && <GroupsTiers onOpenGroup={(group) => openBrowser({ group })} />}
        {tab === "export" && <ExportPanel />}
      </div>
    </main>
  );
}
