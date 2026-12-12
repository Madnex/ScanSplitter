import { useCallback, useEffect, useState } from "react";
import { waitForJob } from "@/lib/datasetsApi";
import type { Job, LabelStatus, Tier } from "@/types/datasets";

export const STATUS_STYLE: Record<LabelStatus, string> = {
  unlabeled: "bg-secondary text-muted-foreground",
  prelabeled: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-300",
  silver: "bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-100",
  gold: "bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-300",
  rejected: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300",
};

export const TIER_STYLE: Record<Tier | "mixed", string> = {
  unassigned: "bg-secondary text-muted-foreground",
  dev: "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-300",
  gate: "bg-violet-100 text-violet-800 dark:bg-violet-950 dark:text-violet-300",
  sealed: "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-300",
  mixed: "bg-red-600 text-white",
};

export const DETECTOR_COLORS: Record<string, string> = {
  claude: "#f97316",
  v7: "#8b5cf6",
  v5: "#ef4444",
  vlm: "#06b6d4",
  project: "#f59e0b",
  consensus: "#22c55e",
  negative: "#f43f5e",
};

/** Run a background job and surface progress; `run` returns the job id. */
export function useJobRunner(onDone?: (job: Job) => void) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  const start = useCallback(async (create: () => Promise<{ job_id: string }>) => {
    setRunning(true);
    setError(null);
    setJob(null);
    try {
      const { job_id } = await create();
      const final = await waitForJob(job_id, setJob);
      setJob(final);
      onDone?.(final);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setRunning(false);
    }
  }, [onDone]);

  return { job, error, running, start };
}

/** Fetch once on mount and expose a reload; avoids setState-in-effect lint churn. */
export function useAsync<T>(load: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let cancelled = false;
    load().then((value) => { if (!cancelled) { setData(value); setError(null); } })
      .catch((reason: unknown) => { if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason)); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, version]);
  return { data, error, reload: () => setVersion((v) => v + 1) };
}
