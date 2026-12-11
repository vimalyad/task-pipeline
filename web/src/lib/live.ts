// Live events over SSE (/api/stream). Each event invalidates only the query keys it affects (debounced and
// batched), so pages update in place with their previous data still on screen. Toasts live in toasts.tsx.
import { useEffect, useState, useSyncExternalStore } from "react";
import type { QueryKey } from "@tanstack/react-query";
import { parseJson, Row } from "./api";
import { keys, queryClient } from "./query";

type Listener = (ev: Row) => void;
const listeners = new Set<Listener>();
let source: EventSource | null = null;
let retry: number | null = null;
let backoff = 2000;

export type StreamState = "connecting" | "live" | "offline";
let streamState: StreamState = "connecting";
const stateSubs = new Set<() => void>();
function setStreamState(s: StreamState) {
  if (streamState === s) return;
  const was = streamState;
  streamState = s;
  stateSubs.forEach((f) => f());
  // After a reconnect we may have missed events: refresh whatever is on screen.
  if (s === "live" && was === "offline") queryClient.invalidateQueries({ type: "active" });
}

function ensure() {
  if (source || retry) return;
  setStreamState(streamState === "offline" ? "offline" : "connecting");
  source = new EventSource("/api/stream", { withCredentials: true });
  source.onopen = () => {
    backoff = 2000;
    setStreamState("live");
  };
  source.addEventListener("event", (m) => {
    try {
      const ev = JSON.parse((m as MessageEvent).data);
      if (!ev || typeof ev !== "object") return;
      ev.payload = parseJson(ev.payload) ?? ev.payload;
      route(ev);
      listeners.forEach((l) => l(ev));
    } catch {
      /* ignore malformed events */
    }
  });
  source.onerror = () => {
    source?.close();
    source = null;
    setStreamState("offline");
    retry = window.setTimeout(() => {
      retry = null;
      ensure();
    }, backoff);
    backoff = Math.min(backoff * 2, 30_000);
  };
}

export function startLive() {
  ensure();
}
export function subscribe(l: Listener) {
  ensure();
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}
export function useStreamState(): StreamState {
  return useSyncExternalStore(
    (cb) => {
      stateSubs.add(cb);
      return () => {
        stateSubs.delete(cb);
      };
    },
    () => streamState,
  );
}

// ---------------------------------------------------------------- event → query keys
const pending = new Map<string, QueryKey>();
let flushTimer: number | null = null;
function invalidate(...ks: QueryKey[]) {
  for (const k of ks) pending.set(JSON.stringify(k), k);
  if (flushTimer) return;
  flushTimer = window.setTimeout(() => {
    flushTimer = null;
    const batch = [...pending.values()];
    pending.clear();
    // exact: a family's detail refresh doesn't also refetch its quality review or instruction.
    for (const k of batch) queryClient.invalidateQueries({ queryKey: k, exact: k[0] === "family" && k.length === 2 });
  }, 600);
}
/** Spend events arrive in bursts; refresh cost views at most every 10 s. */
let lastCost = 0;

function route(ev: Row) {
  const t: string = String(ev.type || "");
  const fid: string | undefined = ev.family_id || undefined;
  const fam = fid && !fid.startsWith("research-") ? fid : undefined;

  if (t === "notification.created") {
    const n = ev.payload && typeof ev.payload === "object" ? ev.payload : null;
    if (n && n.id != null) queryClient.setQueryData<Row[]>(keys.notifications, (xs) => (Array.isArray(xs) && !xs.some((x) => x.id === n.id) ? [{ read: false, ...n }, ...xs] : xs));
    invalidate(keys.notifications);
    return;
  }
  if (t === "cost.recorded") {
    if (Date.now() - lastCost > 10_000) {
      lastCost = Date.now();
      invalidate(keys.meta, keys.costs, keys.families, ...(fam ? [keys.family(fam), keys.events(fam)] : []));
    }
    return;
  }
  if (t === "finding.created") {
    invalidate(keys.findings, keys.families, ...(fam ? [keys.family(fam), keys.events(fam)] : []));
    return;
  }
  if (t === "qc.completed") invalidate(...(fam ? [keys.qc(fam)] : []));
  if (t.startsWith("instruction.") && fam) invalidate(keys.instruction(fam));
  if (fam && t.startsWith("micro1.")) invalidate(keys.micro1(fam), keys.family(fam), ...(t === "micro1.rework" || t === "micro1.rework_queued" ? [keys.queueAll] : []));
  if (fam && (t === "agent.finished" || t === "qc.completed")) invalidate(keys.agentRuns(fam));
  if (fam && t.startsWith("file.")) invalidate(["family", fam, "tree"], ["family", fam, "file"], ["family", fam, "file-history"], keys.family(fam));
  if (fam && (t === "tier.overridden" || t === "stage.action" || t === "signal" || t.startsWith("action.") || t === "stage.skipped" || t === "version.used")) invalidate(keys.family(fam), keys.families, keys.qc(fam));
  if (fam && (t === "package.created" || t === "family.continued")) invalidate(keys.micro1(fam));
  if (fam && (t === "settings.changed" || t === "family.stage_settings")) invalidate(keys.taskStages(fam));
  // Every other event about a task (holds, packages, test runs, ...) also belongs on its timeline.
  if (fam) invalidate(keys.events(fam));
  // The desk reads holds, instruction gates, review points and swe holds live, so those events refresh it too.
  if (t.startsWith("desk.") || t.startsWith("swe.build.") || t.startsWith("instruction.") || t === "micro1.point" || ["family.hold", "family.released", "family.final", "family.continued", "family.stage"].includes(t))
    invalidate(keys.desk);
  if (t.startsWith("queue.")) invalidate(keys.queueAll, ...(t === "queue.started" ? [keys.families] : []));
  if (t.startsWith("research.") || t.startsWith("proposal.")) invalidate(keys.research, ...(t === "proposal.approved" ? [keys.queueAll] : []));
  if (t === "settings.changed") invalidate(keys.meta, keys.queueAll, keys.research, keys.stages);
  if (["limit.wait", "budget.paused", "family.final", "family.stage", "family.resumed", "family.paused", "family.error"].includes(t) || t.startsWith("hold.")) invalidate(keys.meta);

  if (fam && (t.startsWith("family.") || t.startsWith("hold.") || t.startsWith("version.") || t.startsWith("instruction.") || ["tier.decided", "qc.completed", "run.finished", "feedback.received", "command.received", "limit.wait", "budget.paused", "agent.finished"].includes(t))) {
    invalidate(keys.family(fam), keys.activity(fam));
    if (t.startsWith("family.") || t.startsWith("hold.") || ["tier.decided", "qc.completed", "run.finished"].includes(t)) invalidate(keys.families, keys.queueAll);
  }
}

/** A clock that ticks every `ms`, for relative timestamps. */
export function useNow(ms = 30000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const i = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(i);
  }, [ms]);
  return now;
}
