import { useEffect, useState } from "react";
import type { CloudDetectors } from "@/lib/cloudUsage";

interface Capabilities { configured: boolean; detectors: CloudDetectors }

let cached: Promise<Capabilities> | null = null;

function fetchCapabilities(): Promise<Capabilities> {
  cached ??= fetch("/api/capabilities")
    .then((response) => (response.ok ? response.json() : {}))
    .then((body: { openrouter_configured?: boolean; cloud_detectors?: CloudDetectors }) => ({
      configured: body.openrouter_configured === true,
      detectors: body.cloud_detectors ?? {},
    }))
    .catch(() => ({ configured: false, detectors: {} }));
  return cached;
}

/** Whether the server has an OpenRouter key (cloud detectors are only offered then). */
export function fetchOpenRouterConfigured(): Promise<boolean> {
  return fetchCapabilities().then((value) => value.configured);
}

export function useOpenRouterConfigured(): boolean {
  const [configured, setConfigured] = useState(false);
  useEffect(() => {
    let active = true;
    void fetchOpenRouterConfigured().then((value) => { if (active) setConfigured(value); });
    return () => { active = false; };
  }, []);
  return configured;
}

/** Configured models and per-page cost estimate of each cloud detector. */
export function useCloudDetectors(): CloudDetectors {
  const [detectors, setDetectors] = useState<CloudDetectors>({});
  useEffect(() => {
    let active = true;
    void fetchCapabilities().then((value) => { if (active) setDetectors(value.detectors); });
    return () => { active = false; };
  }, []);
  return detectors;
}
