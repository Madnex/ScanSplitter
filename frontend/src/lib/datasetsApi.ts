import type {
  DatasetEvent, ExportPlan, GroupRow, Item, ItemFilters, ItemSummary, Job, Negative,
  NegativeKind, Overview, Rect, SplitSuggestion, Tier, VlmPlan,
} from "@/types/datasets";

const BASE = "/api/datasets";

export class DatasetsApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    const text = typeof detail === "string" ? detail
      : detail && typeof detail === "object" && "message" in detail ? String((detail as { message: unknown }).message)
      : `Request failed (${status})`;
    super(text);
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, init);
  if (!response.ok) {
    let detail: unknown = response.statusText;
    try { detail = (await response.json() as { detail?: unknown }).detail ?? detail; } catch { /* non-JSON error */ }
    throw new DatasetsApiError(response.status, detail);
  }
  return response.json() as Promise<T>;
}

const json = (method: string, body: unknown): RequestInit => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

export function filterQuery(filters: ItemFilters, sort?: string): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  if (sort) params.set("sort", sort);
  return params.toString();
}

export const datasetsApi = {
  status: () => request<{ enabled: boolean; openrouter_configured: boolean; root: string }>("/status"),
  overview: () => request<Overview>("/overview"),
  items: (filters: ItemFilters, sort: string, offset: number, limit: number) =>
    request<{ total: number; items: ItemSummary[] }>(`/items?${filterQuery(filters, sort)}&offset=${offset}&limit=${limit}`),
  itemIds: (filters: ItemFilters, sort: string) =>
    request<{ ids: string[]; total: number }>(`/items/ids?${filterQuery(filters, sort)}`),
  item: (id: string) => request<Item>(`/items/${id}`),
  patchItem: (id: string, patch: {
    gt_rects?: Rect[]; negatives?: Negative[]; tags?: string[]; notes?: string;
    label_status?: "gold" | "rejected" | "unlabeled" | "prelabeled"; allow_empty?: boolean;
  }) => request<Item>(`/items/${id}`, json("PATCH", patch)),
  bulk: (ids: string[], action: "add_tags" | "remove_tags" | "reject" | "unreject" | "set_group", value?: unknown) =>
    request<{ changed: number }>("/items/bulk", json("POST", { ids, action, value })),
  thumbUrl: (id: string) => `${BASE}/thumb/${id}`,
  previewUrl: (id: string) => `${BASE}/preview/${id}`,
  edgeStrip: async (id: string, rects: Rect[]): Promise<Blob> => {
    const response = await fetch(`${BASE}/items/${id}/edge-strip`, json("POST", { rects }));
    if (!response.ok) throw new DatasetsApiError(response.status, response.statusText);
    return response.blob();
  },
  groups: () => request<{ groups: GroupRow[]; locks: Record<string, boolean>; problems: string[] }>("/groups"),
  setGroupTier: (group: string, tier: Tier) =>
    request<{ moved: number }>(`/groups/${encodeURIComponent(group)}/tier`, json("POST", { tier })),
  suggestSplit: () => request<SplitSuggestion>("/split/suggest"),
  setLock: (tier: "gate" | "sealed", locked: boolean, confirm = false, reason = "") =>
    request<{ locks: Record<string, boolean> }>("/locks", json("POST", { tier, locked, confirm, reason })),
  events: (limit = 30) => request<{ events: DatasetEvent[] }>(`/events?limit=${limit}`),
  startImport: (body: { kind: "pool" | "benchmark" | "projects" | "folder"; path?: string; group?: string }) =>
    request<{ job_id: string }>("/import", json("POST", body)),
  prelabelPlan: (body: PrelabelBody) =>
    request<{ items: number; uses_vlm: boolean; vlm: VlmPlan }>("/prelabel/plan", json("POST", body)),
  startPrelabel: (body: PrelabelBody) => request<{ job_id: string }>("/prelabel", json("POST", body)),
  exportDryRun: (include_silver: boolean) => request<ExportPlan>("/export/dry-run", json("POST", { include_silver })),
  exportWrite: (include_silver: boolean) =>
    request<ExportPlan>("/export", json("POST", { include_silver, confirm: true })),
  job: async (jobId: string): Promise<Job> => {
    const response = await fetch(`/api/jobs/${jobId}`);
    if (!response.ok) throw new DatasetsApiError(response.status, response.statusText);
    return response.json() as Promise<Job>;
  },
};

export interface PrelabelBody {
  ids?: string[];
  filters?: Record<string, unknown>;
  detectors: ("v7" | "v5" | "vlm" | "gridzoom")[];
  opt_in_private?: boolean;
  confirm_vlm_count?: number;
  /** Grid + zoom model preset id (backend allowlist); omitted = the server default. */
  gridzoom_preset?: string;
}

/** Poll a job until it ends; resolves with the final job (rejects on failure). */
export async function waitForJob(jobId: string, onProgress?: (job: Job) => void): Promise<Job> {
  for (;;) {
    const job = await datasetsApi.job(jobId);
    onProgress?.(job);
    if (job.status === "succeeded") return job;
    if (job.status === "failed" || job.status === "cancelled") throw new Error(job.error ?? `Job ${job.status}`);
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
}

export const NEGATIVE_KINDS: NegativeKind[] = ["ghost", "border", "empty_sleeve", "other"];
