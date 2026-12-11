import { useEffect, useState } from "react";

let cached: Promise<boolean> | null = null;

/** Whether the server has an OpenRouter key (cloud detectors are only offered then). */
export function fetchOpenRouterConfigured(): Promise<boolean> {
  cached ??= fetch("/api/capabilities")
    .then((response) => (response.ok ? response.json() : { openrouter_configured: false }))
    .then((body: { openrouter_configured?: boolean }) => body.openrouter_configured === true)
    .catch(() => false);
  return cached;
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
