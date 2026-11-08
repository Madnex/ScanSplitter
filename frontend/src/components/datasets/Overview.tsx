import { useState } from "react";
import { AlertTriangle, Check, Download, FolderInput, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { datasetsApi } from "@/lib/datasetsApi";
import type { LabelStatus, Tier } from "@/types/datasets";
import { PrelabelDialog } from "./PrelabelDialog";
import { STATUS_STYLE, useAsync, useJobRunner } from "./lib";
import { Bar, Card, JobStatus, Notice, TierBadge } from "./shared";
import { cn } from "@/lib/utils";

const STATUSES: LabelStatus[] = ["unlabeled", "prelabeled", "silver", "gold", "rejected"];
const TIERS: Tier[] = ["unassigned", "dev", "gate", "sealed"];

export function Overview({ onOpenBrowser }: { onOpenBrowser: (filters: Record<string, string>) => void }) {
  const { data, error, reload } = useAsync(() => datasetsApi.overview(), []);
  const [folder, setFolder] = useState("");
  const [prelabel, setPrelabel] = useState(false);
  const importer = useJobRunner(reload);

  if (error) return <Notice tone="error">{error}</Notice>;
  if (!data) return <p className="py-16 text-center text-muted-foreground">Loading overview…</p>;
  const unlabeled = TIERS.reduce((sum, t) => sum + data.tier_status[t].unlabeled, 0);

  return (
    <div className="space-y-5">
      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Catalog" className="lg:col-span-2">
          <div className="mb-4 flex flex-wrap items-baseline gap-x-8 gap-y-2">
            <div><div className="text-3xl font-semibold tabular-nums">{data.total}</div><div className="text-xs text-muted-foreground">items</div></div>
            {Object.entries(data.by_privacy).map(([k, v]) => (
              <div key={k}><div className="text-xl font-semibold tabular-nums">{v}</div><div className="text-xs text-muted-foreground">{k}</div></div>
            ))}
            <div className="ml-auto text-xs text-muted-foreground">schema v{data.schema_version}</div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-muted-foreground">
                  <th className="py-1 pr-3 font-medium">Tier</th>
                  {STATUSES.map((s) => <th key={s} className="px-2 py-1 text-right font-medium">{s}</th>)}
                </tr>
              </thead>
              <tbody>
                {TIERS.map((tier) => (
                  <tr key={tier} className="border-t">
                    <td className="py-1.5 pr-3"><TierBadge tier={tier} /></td>
                    {STATUSES.map((status) => {
                      const n = data.tier_status[tier][status];
                      return (
                        <td key={status} className="px-2 py-1.5 text-right tabular-nums">
                          {n ? (
                            <button type="button" className={cn("rounded px-1.5 hover:underline", status === "gold" && "font-semibold")}
                              onClick={() => onOpenBrowser({ tier, status })}>{n}</button>
                          ) : <span className="text-muted-foreground/50">0</span>}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>

        <Card title="Get data in">
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <Button variant="outline" size="sm" disabled={importer.running} onClick={() => importer.start(() => datasetsApi.startImport({ kind: "pool" }))}>Public pool</Button>
              <Button variant="outline" size="sm" disabled={importer.running} onClick={() => importer.start(() => datasetsApi.startImport({ kind: "benchmark" }))}>Private benchmark</Button>
              <Button variant="outline" size="sm" disabled={importer.running} onClick={() => importer.start(() => datasetsApi.startImport({ kind: "projects" }))}>Projects</Button>
              <Button variant="outline" size="sm" disabled={importer.running || unlabeled === 0} onClick={() => setPrelabel(true)}>
                <Sparkles className="h-3.5 w-3.5" /> Pre-label {unlabeled}
              </Button>
            </div>
            <div className="flex gap-2">
              <Input value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="/path/to/scan/folder" aria-label="Folder to import" />
              <Button size="sm" variant="secondary" disabled={!folder.trim() || importer.running}
                onClick={() => importer.start(() => datasetsApi.startImport({ kind: "folder", path: folder.trim() }))}>
                <FolderInput className="h-4 w-4" /> Import
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">Imports are idempotent (keyed by sha256) and never modify the source files.</p>
            <JobStatus job={importer.job} error={importer.error} running={importer.running} />
          </div>
        </Card>
      </div>

      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Progress against targets" className="lg:col-span-2">
          <div className="space-y-4">
            {Object.entries(data.targets).map(([tier, t]) => (
              <div key={tier}>
                <div className="mb-1 flex items-center justify-between text-sm">
                  <span className="flex items-center gap-2"><TierBadge tier={tier as Tier} />
                    {data.locks[tier] !== undefined && <span className="text-xs text-muted-foreground">{data.locks[tier] ? "locked" : "open"}</span>}
                  </span>
                  <span className="tabular-nums text-muted-foreground">
                    {t.gold}/{t.scans_target} gold scans · {t.groups}/{t.groups_target} groups
                    {t.scans_ok && t.groups_ok && <Check className="ml-1 inline h-4 w-4 text-green-600" />}
                  </span>
                </div>
                <Bar value={t.gold} max={t.scans_target} ok={t.scans_ok} />
                <div className="mt-1"><Bar value={t.groups} max={t.groups_target} ok={t.groups_ok} /></div>
              </div>
            ))}
          </div>
          {data.gaps.length > 0 && (
            <div className="mt-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">
              <div className="mb-1 flex items-center gap-2 text-sm font-medium text-amber-800 dark:text-amber-300">
                <AlertTriangle className="h-4 w-4" /> {data.gaps.length} gaps against program section 3
              </div>
              <ul className="grid gap-x-6 gap-y-0.5 text-xs text-amber-900/80 dark:text-amber-200/80 sm:grid-cols-2">
                {data.gaps.slice(0, 14).map((gap) => <li key={gap}>{gap}</li>)}
              </ul>
              {data.gaps.length > 14 && <p className="mt-1 text-xs text-muted-foreground">+ {data.gaps.length - 14} more</p>}
            </div>
          )}
        </Card>

        <div className="space-y-5">
          <Card title="By source">
            <ul className="space-y-1 text-sm">
              {Object.entries(data.by_source).map(([source, n]) => (
                <li key={source} className="flex justify-between gap-3">
                  <button type="button" className="truncate hover:underline" onClick={() => onOpenBrowser({ source })}>{source}</button>
                  <span className="tabular-nums text-muted-foreground">{n}</span>
                </li>
              ))}
              {Object.keys(data.by_source).length === 0 && <li className="text-muted-foreground">Nothing imported yet.</li>}
            </ul>
          </Card>
          <Card title="By tag">
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(data.by_tag).map(([tag, n]) => (
                <button key={tag} type="button" onClick={() => onOpenBrowser({ tag })}
                  className="rounded-full bg-secondary px-2 py-0.5 text-xs hover:bg-secondary/70">{tag} <span className="text-muted-foreground">{n}</span></button>
              ))}
              {Object.keys(data.by_tag).length === 0 && <span className="text-sm text-muted-foreground">No tags yet. Press T while labeling.</span>}
            </div>
          </Card>
        </div>
      </div>

      <Card title={`Groups (${data.groups.length})`} action={<span className="flex items-center gap-1 text-xs text-muted-foreground"><Download className="h-3 w-3" />Largest first</span>}>
        <div className="grid gap-x-8 gap-y-1 text-sm sm:grid-cols-2 xl:grid-cols-3">
          {data.groups.slice(0, 18).map((g) => (
            <button key={g.group} type="button" onClick={() => onOpenBrowser({ group: g.group })}
              className="flex items-center justify-between gap-2 rounded px-1 py-0.5 text-left hover:bg-muted">
              <span className="truncate">{g.group}</span>
              <span className="flex shrink-0 items-center gap-2"><TierBadge tier={g.tier} /><span className="tabular-nums text-muted-foreground">{g.count}</span></span>
            </button>
          ))}
          {data.groups.length === 0 && <p className="text-muted-foreground">No groups yet.</p>}
        </div>
      </Card>
      <p className="text-xs text-muted-foreground">Status colours: {STATUSES.map((s) => <span key={s} className={cn("mr-1 rounded-full px-2 py-0.5", STATUS_STYLE[s])}>{s}</span>)}</p>
      {prelabel && <PrelabelDialog target={{ filters: { status: "unlabeled" } }} count={unlabeled} onClose={() => setPrelabel(false)} onDone={reload} />}
    </div>
  );
}
