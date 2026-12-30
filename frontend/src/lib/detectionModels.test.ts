import { describe, expect, it } from "vitest";
import { detectionModelKeys } from "@/lib/detectionModels";

describe("detectionModelKeys", () => {
  it("downloads only the models the selected detector uses", () => {
    expect(detectionModelKeys("scansplitterv8")).toEqual(["v8_encoder"]);
    expect(detectionModelKeys("scansplitterv7")).toEqual(["mobilesam_encoder", "mobilesam_decoder"]);
    expect(detectionModelKeys("scansplitterv3")).toEqual([]);
    expect(detectionModelKeys("openrouter")).toEqual([]);
  });
});
