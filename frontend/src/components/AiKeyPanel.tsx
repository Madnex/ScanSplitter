import { useEffect, useState } from "react";
import { getAiStatus, removeAiKey, saveAiKey, type AiProvider, type AiStatus } from "@/lib/api";

const PROVIDERS: Record<AiProvider, { label: string; keysUrl: string; placeholder: string }> = {
  openrouter: { label: "OpenRouter", keysUrl: "https://openrouter.ai/settings/keys", placeholder: "sk-or-v1-…" },
  anthropic: { label: "Anthropic", keysUrl: "https://platform.claude.com/settings/keys", placeholder: "sk-ant-…" },
};

/** Status and key entry for AI detection. The key goes to the local server's system
 * keychain and is never sent back to the browser. */
export function AiKeyPanel() {
  const [status, setStatus] = useState<AiStatus | null>(null);
  const [editing, setEditing] = useState(false);
  const [provider, setProvider] = useState<AiProvider>("openrouter");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getAiStatus().then((s) => { if (live) setStatus(s); }).catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, []);

  const run = async (action: () => Promise<AiStatus>) => {
    setBusy(true);
    setError(null);
    try {
      setStatus(await action());
      setEditing(false);
      setKey("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!status) return error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null;
  const active = status.active_provider;
  const activeSource = active ? status.providers[active].source : null;
  const showForm = status.can_edit && (editing || !status.configured);

  return <div className="space-y-3 rounded-md border p-3 text-sm" aria-label="AI detection key">
    {status.configured && active && <p>
      Using <strong>{PROVIDERS[active].label}</strong> <span className="text-muted-foreground">({status.model})</span>
      {activeSource === "env" ? <span className="text-muted-foreground"> · key from {status.providers[active].env_var}</span> : <span className="text-muted-foreground"> · key saved in this computer's keychain</span>}
    </p>}
    {!status.configured && <p>AI detection needs your own API key from OpenRouter or Anthropic.</p>}
    {!status.can_edit && !status.configured && <p className="text-muted-foreground">
      {status.storage_available
        ? "Keys can only be added when ScanSplitter runs on this computer. Ask the server owner to set OPENROUTER_API_KEY or ANTHROPIC_API_KEY."
        : "No system keychain is available. Set OPENROUTER_API_KEY or ANTHROPIC_API_KEY before starting ScanSplitter."}
    </p>}
    {showForm && <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (key.trim()) void run(() => saveAiKey(provider, key)); }}>
      <label className="block">Provider
        <select className="mt-1 h-9 w-full rounded-md border bg-background px-2" value={provider} onChange={(e) => setProvider(e.target.value as AiProvider)}>
          <option value="openrouter">OpenRouter</option>
          <option value="anthropic">Anthropic</option>
        </select>
      </label>
      <label className="block">API key
        <input className="mt-1 h-9 w-full rounded-md border bg-background px-2 font-mono" type="password" autoComplete="off" spellCheck={false}
          placeholder={PROVIDERS[provider].placeholder} value={key} onChange={(e) => setKey(e.target.value)} />
      </label>
      <p className="text-xs text-muted-foreground">
        Create one at <a className="underline" href={PROVIDERS[provider].keysUrl} target="_blank" rel="noreferrer">{PROVIDERS[provider].keysUrl.replace("https://", "")}</a>. It is stored in this computer's keychain, not in the browser.
      </p>
      <div className="flex gap-2">
        <button type="submit" className="h-9 rounded-md bg-primary px-3 text-primary-foreground disabled:opacity-50" disabled={busy || !key.trim()}>Save key</button>
        {editing && <button type="button" className="h-9 rounded-md border px-3" onClick={() => { setEditing(false); setKey(""); }}>Cancel</button>}
      </div>
    </form>}
    {status.configured && status.can_edit && !editing && <div className="flex gap-2">
      <button type="button" className="h-8 rounded-md border px-3 text-xs" onClick={() => setEditing(true)}>Change key</button>
      {active && activeSource === "keychain" && <button type="button" className="h-8 rounded-md border px-3 text-xs" disabled={busy} onClick={() => void run(() => removeAiKey(active))}>Remove key</button>}
    </div>}
    <p className="text-xs text-muted-foreground">About $0.0015 per scan with Claude Haiku (1,000 scans ≈ $1.50), billed by your provider. Each complete scan is sent to the provider; answers are cached locally so re-detecting a scan is free.</p>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </div>;
}
