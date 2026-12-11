import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CloudModelNote, CloudUsageLine, GridZoomPresetSelect } from "@/components/CloudUsage";
import { ScanThumbnail } from "@/components/projects/ScanThumbnail";
import { PrelabelCost } from "@/components/datasets/PrelabelCost";
import type { ProjectScan } from "@/types/projects";
import type { Job } from "@/types/datasets";

const usage = { detector: "gridzoom", models: { overview: "a/big", refine: "b/small" }, requests: 2, cost_usd: 0.087, cached: false };

describe("cloud usage display", () => {
  it("shows both gridzoom models and the per-page estimate before running", () => {
    const html = renderToStaticMarkup(<CloudModelNote detector="gridzoom" info={{ models: { overview: "a/big", refine: "b/small" }, estimated_cost_per_page_usd: 0.09 }} />);
    expect(html).toContain("finds photos a/big");
    expect(html).toContain("fixes edges b/small");
    expect(html).toContain("$0.090 per page");
  });
  it("lists every preset with its label and per-page estimate and marks the selection", () => {
    const info = {
      models: { overview: "o", refine: "o" }, estimated_cost_per_page_usd: 0.09, default_preset: "opus",
      presets: [
        { id: "opus", label: "Opus 5.5 (most accurate)", models: { overview: "o", refine: "o" }, estimated_cost_per_page_usd: 0.09 },
        { id: "haiku", label: "Haiku 5.5 (cheapest, looser edges)", models: { overview: "h", refine: "h" }, estimated_cost_per_page_usd: 0.0023 },
      ],
    };
    const html = renderToStaticMarkup(<GridZoomPresetSelect info={info} value="haiku" onChange={() => undefined} />);
    expect(html).toContain("Opus 5.5 (most accurate) · ~$0.090 / page");
    expect(html).toContain("Haiku 5.5 (cheapest, looser edges) · ~$0.002 / page");
    expect(html).toMatch(/<option value="haiku" selected/);
    // an unknown remembered id falls back to the server default
    expect(renderToStaticMarkup(<GridZoomPresetSelect info={info} value="gone" onChange={() => undefined} />)).toMatch(/<option value="opus" selected/);
    expect(renderToStaticMarkup(<GridZoomPresetSelect info={undefined} value={null} onChange={() => undefined} />)).toBe("");
  });
  it("renders nothing without capabilities", () => {
    expect(renderToStaticMarkup(<CloudModelNote detector="gridzoom" info={undefined} />)).toBe("");
  });
  it("shows the result line and a running total", () => {
    const html = renderToStaticMarkup(<CloudUsageLine usage={usage} total={{ runs: 3, costUsd: 0.2, unreported: 0 }} />);
    expect(html).toContain("Grid + zoom · finds photos a/big");
    expect(html).toContain("2 requests · $0.087");
    expect(html).toContain("Session: 3 cloud pages · $0.20");
  });
  it("shows cached and unreported states", () => {
    expect(renderToStaticMarkup(<CloudUsageLine usage={{ ...usage, cached: true, cost_usd: 0 }} />)).toContain("cached · $0.00");
    expect(renderToStaticMarkup(<CloudUsageLine usage={{ ...usage, cost_usd: null }} />)).toContain("cost not reported");
    expect(renderToStaticMarkup(<CloudUsageLine usage={null} />)).toBe("");
  });
  it("shows the cost on a project scan thumbnail", () => {
    const scan = { id: "s", original_name: "a.jpg", boxes: [], metadata: {}, status: "needs_review", detection_usage: usage } as unknown as ProjectScan;
    const html = renderToStaticMarkup(<ScanThumbnail projectId="p" scan={scan} onClick={() => undefined} />);
    expect(html).toContain("$0.087");
    expect(html).toContain("a/big");
  });
  it("shows actual vs estimated cost only for finished jobs", () => {
    const result = { cost: { estimated_usd: 0.18, actual_usd: 0.07, reported: true, requests: 4, cached_pages: 0, pages: 2 } };
    const job = (status: Job["status"]) => ({ job_id: "j", status, progress: 100, stage: null, error: null, result }) as Job;
    expect(renderToStaticMarkup(<PrelabelCost job={job("succeeded")} />)).toContain("Actual cost $0.070 vs estimated $0.18");
    expect(renderToStaticMarkup(<PrelabelCost job={job("running")} />)).toBe("");
  });
});
