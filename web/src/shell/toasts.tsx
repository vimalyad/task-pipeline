// Live-event toasts. Quiet by default: only outcomes and problems toast, and updates are grouped per task
// (one toast per task that updates in place) so bursts never stack up.
import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { familyLink, Row } from "@/lib/api";
import { describeEvent } from "@/lib/glossary";
import { subscribe } from "@/lib/live";
import { keys, queryClient } from "@/lib/query";

const TOAST_TYPES = new Set([
  "family.created",
  "family.error",
  "family.final",
  "tier.decided",
  "qc.completed",
  "budget.paused",
  "limit.wait",
  "research.scouted",
  "research.failed",
  "proposal.approved",
  "queue.started",
  "instruction.submitted",
]);

const nameOf = (id: string) => {
  const fams = queryClient.getQueryData<Row[]>(keys.families);
  return fams?.find((f) => f.id === id)?.name || id;
};
/** Problems are reported by notifications once the server sends them, so don't double-toast. */
const notificationsLive = () => Array.isArray(queryClient.getQueryData(keys.notifications));

export function LiveToasts() {
  const nav = useNavigate();
  useEffect(() => {
    const perTask = new Map<string, { n: number; at: number }>();
    let notes = 0;
    let notesAt = 0;
    return subscribe((ev) => {
      const t = String(ev.type || "");
      if (t === "notification.created") {
        const n = ev.payload || {};
        const opts = {
          id: `n-${n.id ?? Math.random()}`,
          description: n.family_id ? nameOf(n.family_id) : undefined,
          action: n.family_id ? { label: "Open", onClick: () => nav(familyLink(n.family_id)) } : undefined,
          duration: 10_000,
        };
        if (n.level === "error") toast.error(n.text || "Something needs your attention", opts);
        else if (n.level === "warn" || n.level === "warning") toast.warning(n.text || "Something needs your attention", opts);
        return;
      }
      if (t === "finding.created") {
        // Notes arrive in bursts: one toast that counts up.
        notes = Date.now() - notesAt < 30_000 ? notes + 1 : 1;
        notesAt = Date.now();
        toast(`${notes} new ${notes === 1 ? "note" : "notes"} from test runs`, {
          id: "live-notes",
          action: { label: "View", onClick: () => nav("/findings") },
        });
        return;
      }
      if (!TOAST_TYPES.has(t)) return;
      const d = describeEvent(ev);
      const problem = d.tone === "danger" || d.tone === "warning";
      if (problem && notificationsLive()) return;
      const fid: string | undefined = ev.family_id && !String(ev.family_id).startsWith("research-") ? ev.family_id : undefined;
      const group = fid || t.split(".")[0];
      const prev = perTask.get(group);
      const n = prev && Date.now() - prev.at < 60_000 ? prev.n + 1 : 1;
      perTask.set(group, { n, at: Date.now() });
      const opts = {
        id: `live-${group}`,
        description: [fid ? nameOf(fid) : null, n > 1 ? `${n} updates` : null].filter(Boolean).join(" · ") || undefined,
        action: fid ? { label: "Open", onClick: () => nav(familyLink(fid)) } : t.startsWith("research") ? { label: "Open", onClick: () => nav("/research") } : undefined,
      };
      if (d.tone === "danger") toast.error(d.text, opts);
      else if (d.tone === "warning") toast.warning(d.text, opts);
      else if (d.tone === "success") toast.success(d.text, opts);
      else toast.info(d.text, opts);
    });
  }, [nav]);
  return null;
}
