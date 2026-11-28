import { useState } from "react";
import { Button } from "@/components/ui/button";

interface ScannerOriginalActionsProps {
  filename: string;
  disabled: boolean;
  onDone: (filename: string) => void;
  showToast: (message: string, type: "success" | "error") => void;
}

export function ScannerOriginalActions({
  filename, disabled, onDone, showToast,
}: ScannerOriginalActionsProps) {
  const [busy, setBusy] = useState(false);

  async function run(action: "archive" | "delete") {
    const message = action === "archive"
      ? `Move "${filename}" to the configured OneDrive archive?`
      : `Permanently delete "${filename}" from the scanner folder?`;
    if (!window.confirm(message)) return;

    setBusy(true);
    try {
      const response = await fetch("/api/scanner-files/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, action }),
      });
      if (!response.ok) throw new Error((await response.json()).detail || "Scanner action failed");
      onDone(filename);
      showToast(action === "archive" ? "Original archived" : "Original deleted", "success");
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Scanner action failed", "error");
    } finally {
      setBusy(false);
    }
  }

  if (!filename) return null;
  return (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" disabled={disabled || busy} onClick={() => void run("archive")}>
        Archive original
      </Button>
      <Button variant="destructive" disabled={disabled || busy} onClick={() => void run("delete")}>
        Delete original
      </Button>
    </div>
  );
}
