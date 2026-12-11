import { useCloudDetectors } from "@/lib/capabilities";
import {
  detectorLabel, estimateLine, infoForPreset, isCloudDetector, presetOptionLabel, selectedPreset, totalLine, usageLine,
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

/** Model picker for the grid+zoom detector: each option shows its label and per-page estimate. */
export function GridZoomPresetSelect({ info, value, onChange, disabled = false, className = "", selectClassName = "" }: {
  info: CloudDetectorInfo | undefined; value: string | null | undefined; onChange: (id: string) => void;
  disabled?: boolean; className?: string; selectClassName?: string;
}) {
  const presets = info?.presets;
  const current = selectedPreset(info, value);
  if (!presets?.length || !current) return null;
  return <label className={`block ${className}`}>Model
    <select aria-label="Grid + zoom model" data-testid="gridzoom-preset" disabled={disabled} className={selectClassName || "ml-2 h-8 rounded-md border bg-background px-2 text-xs text-foreground"}
      value={current.id} onChange={(e) => onChange(e.target.value)}>
      {presets.map((p) => <option key={p.id} value={p.id}>{presetOptionLabel(p)}</option>)}
    </select>
  </label>;
}

/** Same note, looked up from /api/capabilities for the selected detection mode. */
export function CloudModelNoteForMode({ mode, preset, className }: { mode: string; preset?: string | null; className?: string }) {
  const detectors = useCloudDetectors();
  if (!isCloudDetector(mode)) return null;
  const info = mode === "gridzoom" ? infoForPreset(detectors[mode], preset) : detectors[mode];
  return <CloudModelNote info={info} detector={mode} className={className} />;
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
