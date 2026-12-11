import { useEffect, useState } from "react";
import { CloudModelNote, GridZoomPresetSelect } from "@/components/CloudUsage";
import { infoForPreset, selectedPreset } from "@/lib/cloudUsage";
import { useCloudDetectors } from "@/lib/capabilities";
import { PrelabelCost } from "./PrelabelCost";
import { Modal } from "@/components/ui/modal";
import { Button } from "@/components/ui/button";
import { datasetsApi, type PrelabelBody } from "@/lib/datasetsApi";
import { useJobRunner } from "./lib";
import { JobStatus, Notice } from "./shared";

/** Choose detectors, show the VLM count/cost/privacy plan, then run the pre-label job. */
export function PrelabelDialog({ target, count: initialCount, onClose, onDone }: {
  target: Pick<PrelabelBody, "ids" | "filters">;
  count: number;
  onClose: () => void;
  onDone: () => void;
}) {
  const cloudInfo = useCloudDetectors();
  const [count] = useState(initialCount); // frozen: the job changes the underlying counts
  const [v7, setV7] = useState(true);
  const [v5, setV5] = useState(true);
  const [vlm, setVlm] = useState(false);
  const [gridzoom, setGridzoom] = useState(false);
  const [gridzoomPreset, setGridzoomPreset] = useState<string | null>(() => localStorage.getItem("scansplitter_gridzoom_preset"));
  const preset = selectedPreset(cloudInfo.gridzoom, gridzoomPreset)?.id;
  const external = vlm || gridzoom;
  const [optInPrivate, setOptInPrivate] = useState(false);
  const [plan, setPlan] = useState<Awaited<ReturnType<typeof datasetsApi.prelabelPlan>> | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const { job, error, running, start } = useJobRunner(onDone);
  const targetKey = JSON.stringify(target);

  const detectors = [v7 && "v7", v5 && "v5", vlm && "vlm", gridzoom && "gridzoom"].filter(Boolean) as PrelabelBody["detectors"];
  const body: PrelabelBody = { ...target, detectors, opt_in_private: optInPrivate, ...(gridzoom && preset ? { gridzoom_preset: preset } : {}) };

  useEffect(() => {
    if (!vlm && !gridzoom) return;
    let cancelled = false;
    const planned = [vlm && "vlm", gridzoom && "gridzoom"].filter(Boolean) as PrelabelBody["detectors"];
    datasetsApi.prelabelPlan({ ...(JSON.parse(targetKey) as typeof target), detectors: planned, opt_in_private: optInPrivate, ...(gridzoom && preset ? { gridzoom_preset: preset } : {}) })
      .then((value) => { if (!cancelled) { setPlan(value); setPlanError(null); setConfirmed(false); } })
      .catch((reason: unknown) => { if (!cancelled) setPlanError(reason instanceof Error ? reason.message : String(reason)); });
    return () => { cancelled = true; };
  }, [vlm, gridzoom, preset, optInPrivate, targetKey]);

  const vlmPlan = external ? plan?.vlm : undefined;
  const canRun = detectors.length > 0 && !running && (!external || (vlmPlan?.configured && confirmed && vlmPlan.eligible > 0));

  return (
    <Modal title="Queue pre-label" onClose={onClose} className="max-w-lg">
      <h3 className="text-lg font-semibold">Pre-label {count} item{count === 1 ? "" : "s"}</h3>
      <p className="mt-1 text-sm text-muted-foreground">
        Proposals only. Silver is set automatically when the detectors agree on the count and every box matches at IoU 0.90 or more; gold always needs a human.
      </p>
      <div className="mt-4 space-y-2 text-sm">
        <label className="flex items-center gap-2"><input type="checkbox" checked={v7} onChange={(e) => setV7(e.target.checked)} /> v7 (default detector, runs locally)</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={v5} onChange={(e) => setV5(e.target.checked)} /> v5 (runs locally)</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={vlm} onChange={(e) => setVlm(e.target.checked)} /> VLM via OpenRouter (external, costs money)</label>
        <CloudModelNote info={cloudInfo.openrouter} detector="vlm" className="pl-6 !text-xs" />
        <label className="flex items-center gap-2"><input type="checkbox" checked={gridzoom} onChange={(e) => setGridzoom(e.target.checked)} /> Grid + zoom via OpenRouter (layer "gridzoom"; external, costs money, about 2 requests and tens of seconds per page)</label>
        {gridzoom && <GridZoomPresetSelect info={cloudInfo.gridzoom} value={preset} className="pl-6 text-xs"
          onChange={(id) => { setGridzoomPreset(id); localStorage.setItem("scansplitter_gridzoom_preset", id); }} />}
        <CloudModelNote info={infoForPreset(cloudInfo.gridzoom, preset)} detector="gridzoom" className="pl-6 !text-xs" />
      </div>
      {external && (
        <div className="mt-3 space-y-2">
          {planError && <Notice tone="error">{planError}</Notice>}
          {vlmPlan && !vlmPlan.configured && <Notice tone="error">OPENROUTER_API_KEY is not configured on the server.</Notice>}
          {vlmPlan && (
            <Notice tone="warn">
              <p><strong>{vlmPlan.eligible}</strong> image{vlmPlan.eligible === 1 ? "" : "s"} will be sent to OpenRouter ({vlmPlan.model}), about <strong>${vlmPlan.estimated_cost_usd.toFixed(2)}</strong> at ${vlmPlan.cost_per_image_usd}/image.</p>
              {vlmPlan.blocked_private > 0 && <p className="mt-1">{vlmPlan.blocked_private} private item{vlmPlan.blocked_private === 1 ? " is" : "s are"} excluded.</p>}
            </Notice>
          )}
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={optInPrivate} onChange={(e) => setOptInPrivate(e.target.checked)} />
            <span>Also send <strong>private</strong> items to the external API for this run only.</span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={confirmed} disabled={!vlmPlan || vlmPlan.eligible === 0} onChange={(e) => setConfirmed(e.target.checked)} />
            <span>I confirm sending {vlmPlan?.eligible ?? 0} image{vlmPlan?.eligible === 1 ? "" : "s"} (about ${vlmPlan?.estimated_cost_usd.toFixed(2) ?? "0.00"}).</span>
          </label>
        </div>
      )}
      <PrelabelCost job={job} />
      <div className="mt-4"><JobStatus job={job} error={error} running={running} /></div>
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="outline" onClick={onClose}>{job?.status === "succeeded" ? "Close" : "Cancel"}</Button>
        <Button disabled={!canRun} onClick={() => start(() => datasetsApi.startPrelabel({ ...body, confirm_vlm_count: external ? vlmPlan?.eligible : undefined }))}>
          Run pre-label
        </Button>
      </div>
    </Modal>
  );
}
