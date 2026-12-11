import { useCloudDetectors } from "@/lib/capabilities";
import {
  detectorLabel, estimateLine, isCloudDetector, totalLine, usageLine,
  type CloudDetectorInfo, type CloudTotal, type CloudUsage,
} from "@/lib/cloudUsage";

/** Before a run: which model(s) the selected cloud detector will use and the per-page estimate. */
export function CloudModelNote({ info, detector, className = "" }: {
  info: CloudDetectorInfo | undefined; detector: string; className?: string;
}) {
  if (!info) return null;
  return <p data-testid="cloud-model-note" className={`text-sm text-muted-foreground ${className}`}>
    <span className="font-medium text-foreground">{detectorLabel(detector)}</span> · {estimateLine(info)}
  </p>;
}

/** Same note, looked up from /api/capabilities for the selected detection mode. */
export function CloudModelNoteForMode({ mode, className }: { mode: string; className?: string }) {
  const detectors = useCloudDetectors();
  return isCloudDetector(mode) ? <CloudModelNote info={detectors[mode]} detector={mode} className={className} /> : null;
}

/** After a run: model, requests and actual cost. */
export function CloudUsageLine({ usage, total, totalLabel = "Session", className = "" }: {
  usage: CloudUsage | null | undefined; total?: CloudTotal; totalLabel?: string; className?: string;
}) {
  if (!usage && !(total && total.runs > 0)) return null;
  return <p data-testid="cloud-usage-line" className={`text-xs text-muted-foreground ${className}`}>
    {usage && <span>{usageLine(usage)}</span>}
    {total && total.runs > 0 && <span>{usage ? " · " : ""}{totalLabel}: {totalLine(total)}</span>}
  </p>;
}
