import type { Job } from "@/types/datasets";
import { prelabelCostText, type PrelabelCostResult } from "@/lib/cloudUsage";

export function PrelabelCost({ job }: { job: Job | null }) {
  const cost = job?.status === "succeeded" ? (job.result?.cost as PrelabelCostResult | undefined) : undefined;
  if (!cost) return null;
  return <p data-testid="prelabel-cost" className="mt-3 text-sm font-medium">{prelabelCostText(cost)}</p>;
}
