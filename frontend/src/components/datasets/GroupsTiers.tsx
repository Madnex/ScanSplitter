import { useState } from "react";
import { Lock, LockOpen, Wand2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { datasetsApi } from "@/lib/datasetsApi";
import type { SplitSuggestion, Tier } from "@/types/datasets";
import { useAsync } from "./lib";
import { Card, Notice, TierBadge } from "./shared";

const SELECT = "h-8 rounded-md border border-input bg-background px-2 text-sm";
const TIERS: Tier[] = ["unassigned", "dev", "gate", "sealed"];

export function GroupsTiers({ onOpenGroup }: { onOpenGroup: (group: string) => void }) {
  const { data, error, reload } = useAsync(() => datasetsApi.groups(), []);
  const events = useAsync(() => datasetsApi.events(25), []);
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [suggestion, setSuggestion] = useState<SplitSuggestion | null>(null);
  const [unlock, setUnlock] = useState<"gate" | "sealed" | null>(null);
  const [reason, setReason] = useState("");
  const [pendingMove, setPendingMove] = useState<{ group: string; tier: Tier } | null>(null);

  const run = async (action: () => Promise<unknown>, success: string) => {
    try {
      await action();
      setMessage({ tone: "info", text: success });
      reload();
      events.reload();
    } catch (reason) {
      setMessage({ tone: "error", text: reason instanceof Error ? reason.message : String(reason) });
    }
  };
  const move = (group: string, tier: Tier) => {
    if (tier === "gate" || tier === "sealed") setPendingMove({ group, tier });
    else void run(() => datasetsApi.setGroupTier(group, tier), `${group} moved to ${tier}`);
  };

  if (error) return <Notice tone="error">{error}</Notice>;
  if (!data) return <p className="py-16 text-center text-muted-foreground">Loading groups…</p>;

  return (
    <div className="space-y-5">
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      {data.problems.map((problem) => <Notice key={problem} tone="error">{problem}</Notice>)}
      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Gate and sealed locks" className="lg:col-span-1">
          <div className="space-y-3">
            {(["gate", "sealed"] as const).map((tier) => (
              <div key={tier} className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-2">{data.locks[tier] ? <Lock className="h-4 w-4" /> : <LockOpen className="h-4 w-4 text-muted-foreground" />}<TierBadge tier={tier} /> {data.locks[tier] ? "locked" : "open"}</span>
                {data.locks[tier]
                  ? <Button size="sm" variant="outline" onClick={() => { setUnlock(tier); setReason(""); }}>Unlock…</Button>
                  : <Button size="sm" variant="secondary" onClick={() => void run(() => datasetsApi.setLock(tier, true), `${tier} locked`)}>Lock</Button>}
              </div>
            ))}
            <p className="text-xs text-muted-foreground">A locked tier refuses label edits, group moves and exports that would change it. Unlocking needs confirmation and is logged.</p>
          </div>
        </Card>

        <Card title="Suggested split" className="lg:col-span-2" action={
          <Button size="sm" variant="outline" onClick={() => void datasetsApi.suggestSplit().then(setSuggestion).catch((e: unknown) => setMessage({ tone: "error", text: String(e) }))}><Wand2 className="h-3.5 w-3.5" /> Suggest</Button>}>
          {!suggestion && <p className="text-sm text-muted-foreground">Balances unassigned groups with gold labels across dev, gate and sealed toward the targets, preferring groups that cover missing tags.</p>}
          {suggestion && (
            <div className="space-y-2">
              {suggestion.suggestions.length === 0 && <p className="text-sm text-muted-foreground">Nothing to suggest: no unassigned group has gold items, or the open tiers are full.</p>}
              <ul className="max-h-48 space-y-1 overflow-y-auto text-sm">
                {suggestion.suggestions.map((s) => (
                  <li key={s.group} className="flex items-center justify-between gap-2">
                    <span className="truncate">{s.group} <span className="text-xs text-muted-foreground">{s.gold} gold · {s.tags.join(", ") || "no tags"}</span></span>
                    <span className="flex items-center gap-2"><TierBadge tier={s.tier} /><Button size="sm" variant="ghost" onClick={() => move(s.group, s.tier)}>Apply</Button></span>
                  </li>
                ))}
              </ul>
              <p className="text-xs text-muted-foreground">{suggestion.note}</p>
            </div>
          )}
        </Card>
      </div>

      <Card title={`Groups (${data.groups.length})`}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-muted-foreground">
              <th className="py-1 pr-3 font-medium">Group</th><th className="px-2 text-right font-medium">Items</th><th className="px-2 text-right font-medium">Gold</th>
              <th className="px-3 font-medium">Tags</th><th className="px-2 font-medium">Tier</th></tr></thead>
            <tbody>
              {data.groups.map((g) => (
                <tr key={g.group} className="border-t align-top">
                  <td className="py-1.5 pr-3"><button type="button" className="text-left hover:underline" onClick={() => onOpenGroup(g.group)}>{g.group}</button>
                    <div className="text-xs text-muted-foreground">{g.sources.join(", ")}</div></td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{g.count}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{g.gold}</td>
                  <td className="px-3 py-1.5"><div className="flex flex-wrap gap-1">{Object.entries(g.tags).map(([tag, n]) => <span key={tag} className="rounded-full bg-secondary px-1.5 py-0.5 text-xs">{tag} {n}</span>)}</div></td>
                  <td className="px-2 py-1.5">
                    <select className={SELECT} aria-label={`Tier of ${g.group}`} value={g.tier === "mixed" ? "" : g.tier} onChange={(e) => move(g.group, e.target.value as Tier)}>
                      {g.tier === "mixed" && <option value="">mixed</option>}
                      {TIERS.map((t) => <option key={t}>{t}</option>)}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.groups.length === 0 && <p className="py-6 text-center text-muted-foreground">No groups yet.</p>}
        </div>
      </Card>

      <Card title="Recent changes">
        <ul className="max-h-60 space-y-1 overflow-y-auto font-mono text-xs text-muted-foreground">
          {events.data?.events.map((e) => (
            <li key={e.id}>{e.ts} · <span className="text-foreground">{e.kind}</span> {e.item_id?.slice(0, 8)} {JSON.stringify(e.payload).slice(0, 110)}</li>
          ))}
        </ul>
      </Card>

      {unlock && (
        <Modal title={`Unlock ${unlock}`} onClose={() => setUnlock(null)}>
          <h3 className="text-lg font-semibold">Unlock {unlock}?</h3>
          <p className="mt-2 text-sm text-muted-foreground">{unlock} is meant to stay fixed so results stay comparable. Unlocking allows edits and re-assignments. This is logged.</p>
          <textarea className="mt-3 w-full rounded-md border border-input bg-transparent px-2 py-1 text-sm" rows={2} placeholder="Reason" aria-label="Reason" value={reason} onChange={(e) => setReason(e.target.value)} data-autofocus />
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="outline" onClick={() => setUnlock(null)}>Keep locked</Button>
            <Button variant="destructive" disabled={!reason.trim()} onClick={() => { const tier = unlock; setUnlock(null); void run(() => datasetsApi.setLock(tier, false, true, reason.trim()), `${tier} unlocked`); }}>Unlock {unlock}</Button>
          </div>
        </Modal>
      )}
      {pendingMove && (
        <Modal title="Confirm tier move" onClose={() => setPendingMove(null)}>
          <h3 className="text-lg font-semibold">Move {pendingMove.group} to {pendingMove.tier}?</h3>
          <p className="mt-2 text-sm text-muted-foreground">Every item of the group moves together. Only gold labels can be exported from {pendingMove.tier}.</p>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="outline" onClick={() => setPendingMove(null)}>Cancel</Button>
            <Button onClick={() => { const m = pendingMove; setPendingMove(null); void run(() => datasetsApi.setGroupTier(m.group, m.tier), `${m.group} moved to ${m.tier}`); }}>Move group</Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
