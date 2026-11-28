import { useState } from "react";
import { Button } from "@/components/ui/button";

type CleanupFile = { area: "inbox" | "output"; name: string; snapshot: string };
type Preview = { files: CleanupFile[]; folders: Record<CleanupFile["area"], string>; skipped: number };

export function LocalCleanup({ showToast }: {
  showToast: (message: string, type: "success" | "error") => void;
}) {
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);

  async function check() {
    setBusy(true);
    try {
      const response = await fetch("/api/local-cleanup");
      if (!response.ok) throw new Error((await response.json()).detail || "Cleanup check failed");
      setPreview(await response.json());
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Cleanup check failed", "error");
    } finally {
      setBusy(false);
    }
  }

  async function apply() {
    if (!preview) return;
    setBusy(true);
    try {
      const response = await fetch("/api/local-cleanup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(preview.files),
      });
      if (!response.ok) throw new Error((await response.json()).detail || "Cleanup failed");
      const result = await response.json();
      setPreview(null);
      showToast(`Removed ${result.deleted} local files. Skipped ${result.skipped}.`, "success");
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Cleanup failed", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button variant="outline" disabled={busy || preview !== null} onClick={() => void check()}>
        {busy && !preview ? "Reading local folders…" : "Clean up"}
      </Button>
      {preview && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="cleanup-title"
            className="w-full max-w-xl space-y-3 rounded-lg border bg-background p-4">
            <h2 id="cleanup-title" className="font-semibold">Clean up local files</h2>
            <p>{preview.files.length} local files will be deleted, including files that have not been uploaded.</p>
            <p>OneDrive is unaffected. {preview.skipped} unavailable files will be kept.</p>
            {!!preview.files.length && (
              <ul className="max-h-64 overflow-auto break-all text-sm">
                {preview.files.map((file) => (
                  <li key={`${file.area}/${file.name}`}>{preview.folders[file.area]}/{file.name}</li>
                ))}
              </ul>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="outline" disabled={busy} onClick={() => setPreview(null)}>
                Cancel
              </Button>
              <Button variant="destructive" disabled={busy || !preview.files.length}
                onClick={() => void apply()}>
                {busy ? "Rechecking and removing…" : "Delete local files"}
              </Button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
