import type { DetectionMode, ModelKey } from "@/types";

const MOBILE_SAM: ModelKey[] = ["mobilesam_encoder", "mobilesam_decoder"];

/** Models that must be downloaded before a local detection mode can run. */
export function detectionModelKeys(mode: DetectionMode): ModelKey[] {
  switch (mode) {
    case "scansplitterv8":
      return ["v8_encoder"];
    case "scansplitterv7":
    case "scansplitterv5":
    case "scansplitterv4":
      return MOBILE_SAM;
    default:
      return [];
  }
}
