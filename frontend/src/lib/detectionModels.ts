import type { DetectionMode, ModelKey } from "@/types";

/** Local photo detector used by default and when leaving a cloud or album mode. */
export const DEFAULT_LOCAL_MODE: DetectionMode = "scansplitterv7";

/** Detection mode behind a value of the "Split into" and "Detection" menus. */
export function modeForChoice(choice: string): DetectionMode {
  switch (choice) {
    case "album":
      return "album-splitter";
    case "cloud":
      return "openrouter";
    case "gridzoom":
      return "gridzoom";
    default:
      return DEFAULT_LOCAL_MODE;
  }
}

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
