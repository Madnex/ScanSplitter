import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { DetectionControls } from "@/components/DetectionControls";
import type { DetectionSettings } from "@/types";

const base: DetectionSettings = {
  minArea: 2, maxArea: 80, autoRotate: false, edgeCleanupMode: "tight",
  autoDetect: false, detectionMode: "llm-hybrid", albumLayout: "auto",
};

describe("DetectionControls AI mode", () => {
  it("offers AI detection and hides the area limits it ignores", () => {
    const html = renderToStaticMarkup(<DetectionControls settings={base} onChange={() => undefined} />);
    expect(html).toContain('<option value="ai" selected="">AI · Most accurate (your API key)</option>');
    expect(html).toContain("sent to your AI provider");
    expect(html).not.toContain("Minimum photo area");
  });

  it("keeps the area limits for local detection", () => {
    const html = renderToStaticMarkup(<DetectionControls settings={{ ...base, detectionMode: "scansplitterv7" }} onChange={() => undefined} />);
    expect(html).toContain("Minimum photo area");
    expect(html).not.toContain("sent to your AI provider");
  });
});
