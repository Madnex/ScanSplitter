import { describe, expect, it } from "vitest";
import { detectionModelKeys, modeForChoice } from "@/lib/detectionModels";

describe("detectionModelKeys", () => {
  it("downloads only the models the selected detector uses", () => {
    expect(detectionModelKeys("scansplitterv8")).toEqual(["v8_encoder"]);
    expect(detectionModelKeys("scansplitterv7")).toEqual(["mobilesam_encoder", "mobilesam_decoder"]);
    expect(detectionModelKeys("scansplitterv3")).toEqual([]);
    expect(detectionModelKeys("openrouter")).toEqual([]);
  });
});

describe("modeForChoice", () => {
  it("returns to the recommended local detector after cloud or album modes", () => {
    expect(modeForChoice("local")).toBe("scansplitterv8");
    expect(modeForChoice("photos")).toBe("scansplitterv8");
    expect(modeForChoice("cloud")).toBe("openrouter");
    expect(modeForChoice("gridzoom")).toBe("gridzoom");
    expect(modeForChoice("album")).toBe("album-splitter");
  });
});
