import { useState } from "react";
import { Download, FileDiff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { datasetsApi } from "@/lib/datasetsApi";
import type { ExportPlan } from "@/types/datasets";
import { Card, Notice, TierBadge } from "./shared";

function IdList({ title, ids }: { title: string; ids: string[] }) {
  if (!ids.length) return null;
  return (
    <details className="text-sm">
      <summary className="cursor-pointer">{title} ({ids.length})</summary>
      <ul className="mt-1 max-h-40 overflow-y-auto font-mono text-xs text-muted-foreground">{ids.map((id) => <li key={id}>{id}</li>)}</ul>
    </details>
  );
}

export function ExportPanel() {
  const [includeSilver, setIncludeSilver] = useState(false);
  const [plan, setPlan] = useState<ExportPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);

  const dryRun = async () => {
    setBusy(true);
    setError(null);
    try { setPlan(await datasetsApi.exportDryRun(includeSilver)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };
  const write = async () => {
    setConfirm(false);
    setBusy(true);
    try { setPlan(await datasetsApi.exportWrite(includeSilver)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };

  return (
    <div className="mx-auto max-w-4xl space-y-5">
      <Card title="Export to the hill-climb manifest v2">
        <p className="text-sm text-muted-foreground">
          Writes <code className="font-mono text-xs">manifest-v2.json</code> for <code className="font-mono text-xs">benchmarks.hillclimb</code>: one case per labeled item with its group, tier, rectangles, negatives and annotation status.
          Gate and sealed take gold only; items outside a tier or without a group are skipped. The previous manifest is backed up.
        </p>
        <label className="mt-3 flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={includeSilver} onChange={(e) => { setIncludeSilver(e.target.checked); setPlan(null); }} />
          <span>Include silver items in dev. Silver comes from the detectors themselves, so leave this off when the labels are used to judge them.</span>
        </label>
        <div className="mt-4 flex gap-2">
          <Button variant="secondary" disabled={busy} onClick={() => void dryRun()}><FileDiff className="h-4 w-4" /> Dry run</Button>
          <Button disabled={busy || !plan?.can_write || plan.written} onClick={() => setConfirm(true)}><Download className="h-4 w-4" /> Write manifest</Button>
        </div>
      </Card>
      {error && <Notice tone="error">{error}</Notice>}
      {plan && (
        <Card title={plan.written ? "Written" : "Dry-run diff"}>
          <div className="space-y-3">
            <p className="break-all font-mono text-xs text-muted-foreground">{plan.target}{plan.diff.current_exists ? "" : " (does not exist yet)"}</p>
            {plan.blockers.map((b) => <Notice key={b} tone="error">{b}</Notice>)}
            {plan.written && <Notice>Written and verified with the harness loader.{plan.backup ? ` Backup: ${plan.backup}` : ""}</Notice>}
            <div className="grid grid-cols-3 gap-3 text-center">
              {(["dev", "gate", "sealed"] as const).map((tier) => (
                <div key={tier} className="rounded-lg border p-2">
                  <TierBadge tier={tier} />
                  <div className="mt-1 text-lg font-semibold tabular-nums">{plan.diff.counts_before[tier]} → {plan.diff.counts_after[tier]}</div>
                </div>
              ))}
            </div>
            <p className="text-sm tabular-nums">
              <strong>{plan.cases}</strong> cases · {plan.diff.added.length} added · {plan.diff.removed.length} removed · {plan.diff.changed.length} changed · {plan.diff.unchanged} unchanged
            </p>
            <IdList title="Added" ids={plan.diff.added} />
            <IdList title="Removed" ids={plan.diff.removed.map((id) => `${id} (${plan.diff.removed_tiers?.[id] ?? "?"})`)} />
            <IdList title="Changed" ids={plan.diff.changed.map((c) => `${c.id}: ${c.fields.join(", ")}`)} />
            <p className="text-xs text-muted-foreground">
              Skipped: {Object.entries(plan.skipped).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(", ")}
              {plan.dropped_negatives ? ` · ${plan.dropped_negatives} "other" negatives dropped (not in the manifest format)` : ""}
            </p>
            <p className="break-all font-mono text-[11px] text-muted-foreground">assignment sha256: {plan.diff.assignment_before?.slice(0, 16) ?? "none"} → {plan.diff.assignment_after?.slice(0, 16)}</p>
          </div>
        </Card>
      )}
      {confirm && plan && (
        <Modal title="Write manifest" onClose={() => setConfirm(false)}>
          <h3 className="text-lg font-semibold">Write {plan.cases} cases?</h3>
          <p className="mt-2 text-sm text-muted-foreground">This replaces the current manifest ({plan.diff.added.length} added, {plan.diff.removed.length} removed, {plan.diff.changed.length} changed). A backup copy is kept next to it.</p>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirm(false)}>Cancel</Button>
            <Button onClick={() => void write()} data-autofocus>Write manifest</Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
