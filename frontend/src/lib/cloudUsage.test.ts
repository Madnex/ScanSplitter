import { describe, expect, it } from "vitest";
import { describeModels, estimateLine, infoForPreset, selectedPreset, prelabelCostText, totalLine, totalUsage, usageLine, type CloudUsage } from "@/lib/cloudUsage";

const gridzoom: CloudUsage = {
  detector: "gridzoom", models: { overview: "anthropic/claude-opus-5.5", refine: "anthropic/claude-opus-5.5" },
  requests: 2, cost_usd: 0.087, cached: false,
};

describe("cloud usage text", () => {
  it("shows model, requests and cost", () => {
    expect(usageLine(gridzoom)).toBe("Grid + zoom · anthropic/claude-opus-5.5 · 2 requests · $0.087");
  });
  it("marks cached runs as free and missing costs as unreported", () => {
    expect(usageLine({ ...gridzoom, cached: true, cost_usd: 0, requests: 0 })).toContain("cached · $0.00");
    expect(usageLine({ ...gridzoom, cost_usd: null })).toContain("cost not reported");
    expect(usageLine({ ...gridzoom, requests: 1, models: { detect: "g/flash" }, detector: "openrouter" }))
      .toBe("Cloud AI · g/flash · 1 request · $0.087");
  });
  it("names both gridzoom models when they differ", () => {
    expect(describeModels({ overview: "a/big", refine: "b/small" })).toBe("finds photos a/big · fixes edges b/small");
    expect(estimateLine({ models: { overview: "a/big", refine: "b/small" }, estimated_cost_per_page_usd: 0.09 }))
      .toContain("about $0.090 per page");
  });
  it("totals costs and counts runs without a reported cost", () => {
    const total = totalUsage([gridzoom, { ...gridzoom, cost_usd: null }, null, { ...gridzoom, cost_usd: 0.1, cached: false }]);
    expect(total.runs).toBe(3);
    expect(total.costUsd).toBeCloseTo(0.187);
    expect(totalLine(total)).toBe("3 cloud pages · $0.19 (+1 without a reported cost)");
  });
  it("compares actual and estimated cost for a pre-label job", () => {
    expect(prelabelCostText({ estimated_usd: 0.18, actual_usd: 0.07, reported: true, requests: 4, cached_pages: 1, pages: 2, model: "a/m" }))
      .toBe("Actual cost $0.070 vs estimated $0.18 · 4 requests · 1 cached · a/m");
  });
});

describe("grid+zoom presets", () => {
  const preset = (id: string, cost: number) => ({ id, label: id, models: { overview: `${id}/m`, refine: `${id}/m` }, estimated_cost_per_page_usd: cost });
  const info = { models: { overview: "x", refine: "x" }, estimated_cost_per_page_usd: 0.09, default_preset: "opus", presets: [preset("sonnet", 0.045), preset("opus", 0.09)] };
  it("selects the id, else the server default, else the first", () => {
    expect(selectedPreset(info, "sonnet")?.id).toBe("sonnet");
    expect(selectedPreset(info, "gone")?.id).toBe("opus");
    expect(selectedPreset({ ...info, default_preset: undefined }, null)?.id).toBe("sonnet");
    expect(selectedPreset({ models: {}, estimated_cost_per_page_usd: 0 }, "x")).toBeUndefined();
  });
  it("shows the models and estimate of the chosen preset", () => {
    expect(estimateLine(infoForPreset(info, "sonnet")!)).toContain("sonnet/m · about $0.045 per page");
  });
});
