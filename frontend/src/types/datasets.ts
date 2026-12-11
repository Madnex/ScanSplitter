/** Wire types for /api/datasets (see docs/specs/dataset-management.md). */
import type { CloudUsage } from "@/lib/cloudUsage";

export type Tier = "unassigned" | "dev" | "gate" | "sealed";
export type LabelStatus = "unlabeled" | "prelabeled" | "silver" | "gold" | "rejected";
export type NegativeKind = "ghost" | "border" | "empty_sleeve" | "other";
/** [center_x, center_y, width, height, angle_degrees] in original image pixels. */
export type Rect = [number, number, number, number, number];

export interface Negative {
  kind: NegativeKind;
  rect: Rect;
}

export interface ItemSummary {
  id: string;
  source: string;
  privacy: "private" | "public";
  group: string;
  tier: Tier;
  label_status: LabelStatus;
  tags: string[];
  n_rects: number;
  n_negatives: number;
  disagreement: number | null;
  width: number | null;
  height: number | null;
  title: string | null;
  license: string | null;
  detectors: string[];
}

export interface Prelabel {
  rects: Rect[];
  runtime: number | null;
  model: string | null;
  ts: string | null;
  /** Models and actual cost of a cloud (vlm/gridzoom) run; absent for local detectors. */
  usage?: CloudUsage | null;
}

export interface Item extends Omit<ItemSummary, "n_rects" | "n_negatives" | "detectors"> {
  gt_rects: Rect[];
  negatives: Negative[];
  prelabels: Record<string, Prelabel>;
  consensus: Rect[];
  notes: string;
  attribution: string | null;
  page_url: string | null;
  reviewed_at: string | null;
  annotation_status: string | null;
}

export interface ItemFilters {
  source?: string;
  privacy?: string;
  tier?: string;
  status?: string;
  tag?: string;
  group?: string;
  dmin?: string;
  dmax?: string;
  q?: string;
}

export type TierStatusCounts = Record<Tier, Record<LabelStatus, number>>;

export interface GroupRow {
  group: string;
  tier: Tier | "mixed";
  count: number;
  gold: number;
  tags: Record<string, number>;
  sources: string[];
}

export interface Overview {
  total: number;
  tier_status: TierStatusCounts;
  by_source: Record<string, number>;
  by_privacy: Record<string, number>;
  by_tag: Record<string, number>;
  groups: GroupRow[];
  targets: Record<string, { scans_target: number; groups_target: number; gold: number; groups: number; scans_ok: boolean; groups_ok: boolean }>;
  gaps: string[];
  locks: Record<string, boolean>;
  coverage_tags: string[];
  schema_version: number;
}

export interface Job {
  job_id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  progress: number;
  stage: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
}

export interface VlmPlan {
  model: string;
  configured: boolean;
  eligible: number;
  blocked_private: number;
  cost_per_image_usd: number;
  estimated_cost_usd: number;
  note: string;
}

export interface ExportPlan {
  target: string;
  include_silver: boolean;
  cases: number;
  can_write: boolean;
  blockers: string[];
  skipped: Record<string, number>;
  dropped_negatives: number;
  written?: boolean;
  backup?: string | null;
  diff: {
    added: string[];
    removed: string[];
    removed_tiers?: Record<string, string>;
    changed: { id: string; fields: string[]; tier: string; new_tier: string }[];
    unchanged: number;
    counts_before: Record<string, number>;
    counts_after: Record<string, number>;
    assignment_before: string | null;
    assignment_after: string | null;
    current_exists: boolean;
  };
}

export interface SplitSuggestion {
  suggestions: { group: string; tier: Tier; gold: number; tags: string[] }[];
  projected: Record<string, { scans: number; groups: number; missing_tags: string[] }>;
  note: string;
}

export interface DatasetEvent {
  id: number;
  ts: string;
  kind: string;
  item_id: string | null;
  payload: Record<string, unknown>;
}
