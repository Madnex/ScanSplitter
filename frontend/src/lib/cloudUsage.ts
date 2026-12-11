/** Which cloud model ran (or will run) and what it cost; mirrors backend `cloud_usage.py`. */
export type CloudDetectorId = "openrouter" | "gridzoom";

export interface CloudUsage {
  detector: string;
  models: Record<string, string>;
  requests: number;
  cached_requests?: number;
  tokens?: { prompt: number; completion: number };
  /** null/undefined: OpenRouter did not report a cost. */
  cost_usd: number | null;
  cached: boolean;
  ts?: string;
}

/** A backend-defined grid+zoom model choice with its per-page price estimate. */
export interface GridZoomPreset {
  id: string;
  label: string;
  models: Record<string, string>;
  estimated_cost_per_page_usd: number;
}

export interface CloudDetectorInfo {
  models: Record<string, string>;
  estimated_cost_per_page_usd: number;
  /** Grid+zoom only: selectable presets and the server's default selection. */
  presets?: GridZoomPreset[];
  default_preset?: string;
}

export type CloudDetectors = Partial<Record<CloudDetectorId, CloudDetectorInfo>>;

export function isCloudDetector(mode: string | undefined): mode is CloudDetectorId {
  return mode === "openrouter" || mode === "gridzoom";
}

export function detectorLabel(detector: string): string {
  if (detector === "gridzoom") return "Grid + zoom";
  if (detector === "openrouter" || detector === "vlm") return "Cloud AI";
  return detector;
}

export function formatUsd(value: number): string {
  if (value === 0) return "$0.00";
  return value < 0.1 ? `$${value.toFixed(3)}` : `$${value.toFixed(2)}`;
}

/** "a/model", or "finds photos a/x · fixes edges b/y" when gridzoom uses two models. */
export function describeModels(models: Record<string, string>): string {
  const { overview, refine, detect } = models;
  if (overview && refine) {
    return overview === refine ? overview : `finds photos ${overview} · fixes edges ${refine}`;
  }
  return detect ?? overview ?? refine ?? Object.values(models).join(" + ");
}

/** "Grid + zoom · model · 2 requests · $0.087", "... · cached · $0.00" or "... · cost not reported". */
export function usageLine(usage: CloudUsage): string {
  const parts = [detectorLabel(usage.detector), describeModels(usage.models)];
  if (usage.cached) return [...parts, "cached · $0.00"].join(" · ");
  parts.push(`${usage.requests} request${usage.requests === 1 ? "" : "s"}`);
  parts.push(usage.cost_usd == null ? "cost not reported" : formatUsd(usage.cost_usd));
  return parts.join(" · ");
}

/** "Opus 5.5 (most accurate) · ~$0.090 / page" */
export function presetOptionLabel(preset: GridZoomPreset): string {
  return `${preset.label} · ~${formatUsd(preset.estimated_cost_per_page_usd)} / page`;
}

/** The chosen preset, falling back to the server default (and the first one) for stale ids. */
export function selectedPreset(info: CloudDetectorInfo | undefined, id: string | null | undefined): GridZoomPreset | undefined {
  const presets = info?.presets;
  if (!presets?.length) return undefined;
  return presets.find((p) => p.id === id) ?? presets.find((p) => p.id === info?.default_preset) ?? presets[0];
}

/** The detector info with models and estimate of the chosen preset (unchanged for other detectors). */
export function infoForPreset(info: CloudDetectorInfo | undefined, id: string | null | undefined): CloudDetectorInfo | undefined {
  const preset = selectedPreset(info, id);
  if (!info || !preset) return info;
  return { ...info, models: preset.models, estimated_cost_per_page_usd: preset.estimated_cost_per_page_usd };
}

export function estimateLine(info: CloudDetectorInfo): string {
  return `${describeModels(info.models)} · about ${formatUsd(info.estimated_cost_per_page_usd)} per page (estimate)`;
}

export interface CloudTotal { runs: number; costUsd: number; unreported: number }

export function totalUsage(usages: Array<CloudUsage | null | undefined>): CloudTotal {
  const total: CloudTotal = { runs: 0, costUsd: 0, unreported: 0 };
  for (const usage of usages) {
    if (!usage) continue;
    total.runs += 1;
    if (usage.cost_usd == null) total.unreported += 1;
    else total.costUsd += usage.cost_usd;
  }
  return total;
}

export function totalLine(total: CloudTotal, noun = "page"): string {
  const base = `${total.runs} cloud ${noun}${total.runs === 1 ? "" : "s"} · ${formatUsd(total.costUsd)}`;
  return total.unreported > 0 ? `${base} (+${total.unreported} without a reported cost)` : base;
}

export interface PrelabelCostResult {
  estimated_usd: number; actual_usd: number; reported: boolean; requests: number;
  cached_pages: number; pages: number; model?: string;
}

/** Actual vs estimated cost of a finished pre-label job that used a cloud detector. */
export function prelabelCostText(cost: PrelabelCostResult): string {
  const actual = cost.reported ? formatUsd(cost.actual_usd) : `${formatUsd(cost.actual_usd)} (some costs not reported)`;
  const cached = cost.cached_pages > 0 ? ` · ${cost.cached_pages} cached` : "";
  return `Actual cost ${actual} vs estimated ${formatUsd(cost.estimated_usd)} · ${cost.requests} request${cost.requests === 1 ? "" : "s"}${cached}${cost.model ? ` · ${cost.model}` : ""}`;
}
