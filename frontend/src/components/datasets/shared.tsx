import { type ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Job, LabelStatus, Tier } from "@/types/datasets";
import { STATUS_STYLE, TIER_STYLE } from "./lib";

const chip = "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium";

export function StatusBadge({ status, className }: { status: LabelStatus; className?: string }) {
  return <span className={cn(chip, STATUS_STYLE[status], className)}>{status}</span>;
}

export function TierBadge({ tier, className }: { tier: Tier | "mixed"; className?: string }) {
  return <span className={cn(chip, TIER_STYLE[tier], className)}>{tier}</span>;
}

export function PrivacyBadge({ privacy }: { privacy: "private" | "public" }) {
  return (
    <span className={cn(chip, privacy === "private"
      ? "bg-orange-100 text-orange-800 dark:bg-orange-950 dark:text-orange-300"
      : "bg-secondary text-muted-foreground")}>
      {privacy}
    </span>
  );
}

export function Card({ title, action, children, className }: {
  title?: string; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={cn("rounded-xl border bg-card p-4 shadow-sm", className)}>
      {(title || action) && (
        <div className="mb-3 flex items-center justify-between gap-3">
          {title && <h2 className="text-sm font-semibold tracking-tight">{title}</h2>}
          {action}
        </div>
      )}
      {children}
    </section>
  );
}

export function Bar({ value, max, ok }: { value: number; max: number; ok?: boolean }) {
  const pct = max > 0 ? Math.min(100, Math.round((value / max) * 100)) : 0;
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-secondary" role="progressbar"
      aria-valuenow={value} aria-valuemax={max}>
      <div className={cn("h-full rounded-full", ok ? "bg-green-500" : "bg-primary/70")} style={{ width: `${pct}%` }} />
    </div>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "error"; children: ReactNode }) {
  const style = {
    info: "border-border bg-muted/40 text-foreground",
    warn: "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300",
    error: "border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300",
  }[tone];
  return <div className={cn("rounded-lg border px-3 py-2 text-sm", style)} role={tone === "error" ? "alert" : undefined}>{children}</div>;
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">{children}</kbd>;
}

export function JobStatus({ job, error, running }: { job: Job | null; error: string | null; running: boolean }) {
  if (error) return <Notice tone="error">{error}</Notice>;
  if (!job) return null;
  return (
    <div className="space-y-1 text-xs text-muted-foreground">
      <div className="flex items-center gap-2">
        {running && <Loader2 className="h-3 w-3 animate-spin" />}
        <span>{job.status === "succeeded" ? "Done" : `${job.stage ?? "working"} · ${job.progress}%`}</span>
      </div>
      {running && <Bar value={job.progress} max={100} />}
      {job.result && (
        <pre className="max-h-32 overflow-auto rounded bg-muted p-2 font-mono text-[11px] text-foreground">
          {JSON.stringify(job.result, null, 1)}
        </pre>
      )}
    </div>
  );
}

