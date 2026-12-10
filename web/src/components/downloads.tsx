// Deliverable downloads: GET /api/families/{id}/versions/{v}/download?kind=clean|full returns a ZIP (cookie auth).
// They are plain links with `download`, so the browser fetches the file itself; nothing is pre-fetched. On click a
// HEAD request checks it exists first, so a missing package shows the server's reason instead of a broken file.
import { MouseEvent, ReactNode, useId, useState } from "react";
import { CircleAlert, Download } from "lucide-react";
import { AUTH_EVENT, enc } from "@/lib/api";
import { cn } from "@/lib/utils";
import { buttonVariants } from "./ui/button";
import { Details } from "./common";

export type DownloadKind = "clean" | "full";
export const downloadUrl = (id: string, version: number | string, kind: DownloadKind) => `/api/families/${enc(id)}/versions/${enc(String(version))}/download?kind=${kind}`;

/** Why a download isn't there: the server's `{error}` text, or "not available yet" if the endpoint is missing. */
async function reasonFor(url: string): Promise<string> {
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    const t = await r.text();
    const j = JSON.parse(t);
    const msg = String(j.error || j.message || "");
    if (!msg || msg === "Not Found") return "Downloads aren't available on the server yet. The server is being updated; try again later.";
    return msg[0].toUpperCase() + msg.slice(1);
  } catch {
    return "Downloads aren't available on the server yet. Try again later.";
  }
}

export function DownloadLink({ id, version, kind, children, primary, size = "sm", onError }: { id: string; version: number | string; kind: DownloadKind; children: ReactNode; primary?: boolean; size?: "sm" | "default"; onError: (msg: string) => void }) {
  const [busy, setBusy] = useState(false);
  const url = downloadUrl(id, version, kind);
  const click = async (e: MouseEvent<HTMLAnchorElement>) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    onError("");
    let ok = true;
    try {
      const h = await fetch(url, { method: "HEAD", credentials: "same-origin" });
      if (h.status === 401) {
        window.dispatchEvent(new Event(AUTH_EVENT));
        ok = false;
      } else if ([400, 403, 404, 409, 413].includes(h.status)) {
        ok = false;
        onError(await reasonFor(url));
      } else if ((h.headers.get("content-type") || "").includes("text/html")) {
        // The SPA fallback answered: the endpoint doesn't exist yet.
        ok = false;
        onError("Downloads aren't available on the server yet. Try again later.");
      }
    } catch {
      /* HEAD not supported or the network blipped: let the browser try the link itself */
    }
    setBusy(false);
    if (!ok) return;
    const a = document.createElement("a");
    a.href = url;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  };
  return (
    <a href={url} download onClick={click} aria-busy={busy || undefined} className={cn(buttonVariants({ variant: primary ? "default" : "outline", size }), busy && "opacity-70")}>
      <Download /> {busy ? "Checking…" : children}
    </a>
  );
}

/** A row of download links with the handoff note under them and an inline error for a missing package. */
export function Downloads({
  id,
  version,
  items,
  className,
}: {
  id: string;
  version: number | string;
  items: { kind: DownloadKind; label: string; primary?: boolean }[];
  className?: string;
}) {
  const [err, setErr] = useState("");
  return (
    <div className={cn("grid gap-2", className)}>
      <div className="flex flex-wrap gap-2">
        {items.map((x) => (
          <DownloadLink key={x.kind + x.label} id={id} version={version} kind={x.kind} primary={x.primary} onError={setErr}>
            {x.label}
          </DownloadLink>
        ))}
      </div>
      {err && (
        <p role="alert" className="flex items-start gap-2 rounded-lg bg-danger-soft px-3 py-2 text-[13px]">
          <CircleAlert className="mt-0.5 size-4 shrink-0 text-danger" />
          <span>{err}</span>
        </p>
      )}
      <HandoffNote />
    </div>
  );
}

export function HandoffNote() {
  const id = useId();
  return (
    <div className="grid gap-1 text-[13px] text-muted-foreground">
      <p>
        This is a handoff package, not the Micro1 submission. Bring it into an rv task folder (<code className="font-mono text-xs">rv init</code>), write the instruction and docs yourself in a recorded session, then{" "}
        <code className="font-mono text-xs">rv submit</code>.{" "}
        <a href={`#${id}`} className="text-primary hover:underline" onClick={(e) => (e.preventDefault(), document.getElementById(id)?.querySelector("button")?.click())}>
          What's in HANDOFF.md
        </a>
      </p>
      <div id={id}>
        <Details label="HANDOFF.md">
          <ul className="ml-5 list-disc space-y-1">
            <li>
              <span className="text-foreground">What to write yourself:</span> the instruction and the docs, in your own words, during the recorded rv session.
            </li>
            <li>
              <span className="text-foreground">The rv steps:</span> <code className="font-mono text-xs">rv init</code>, copy the files in, check them (including the reference solution with rv oracle), then <code className="font-mono text-xs">rv submit</code>.
            </li>
            <li>
              <span className="text-foreground">What to declare as built outside rv:</span> the files this pipeline produced before the rv session.
            </li>
          </ul>
          <p className="mt-2">Every zip includes this checklist as HANDOFF.md at its top level.</p>
        </Details>
      </div>
    </div>
  );
}
