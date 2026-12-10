// Turns a task's event history into (1) a horizontal strip of steps with markers and (2) a grouped, collapsible list.
// Pure functions: the components in components/timeline.tsx and pages/family-timeline.tsx only render these.
import { parseJson, plural, Row, toMs, usd } from "./api";
import { describeEvent, EventKind, eventTypeInfo, stageText, stepOfEvent, stepOfStage, tierLabel, TIMELINE_STEPS, Tone } from "./glossary";
import { TERMINAL } from "./tiers";

const P = (ev: Row): Row => parseJson(ev.payload) || {};
const T = (ev: Row) => toMs(ev.ts) ?? 0;

/** "4 s", "12 min", "1 h 20 min", "2 d 3 h". */
export function fmtDuration(ms: number) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 24) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
  const d = Math.floor(h / 24);
  return h % 24 ? `${d} d ${h % 24} h` : `${d} d`;
}

// ---------------------------------------------------------------- imported tasks: real times from run records
const isImported = (f: Row) => !!f.legacy || (Array.isArray(f.tags) && f.tags.includes("imported"));
/** Real start and finish of a run, from its payload or its trials. */
function runTimes(p: Row): { start: number | null; finish: number | null } {
  const trials: Row[] = Array.isArray(p.trials) ? p.trials : [];
  const starts = [p.started_at, ...trials.map((t) => t?.started_at)].map(toMs).filter((x): x is number => x != null);
  const ends = [p.finished_at, ...trials.map((t) => t?.finished_at)].map(toMs).filter((x): x is number => x != null);
  return { start: starts.length ? Math.min(...starts) : null, finish: ends.length ? Math.max(...ends) : starts.length ? Math.max(...starts) : null };
}
export interface Prepared {
  events: Row[];
  /** The task with created_at moved to the real start when times were reconstructed. */
  task: Row;
  reconstructed: boolean;
}
/**
 * Imported tasks had all their events written at import time, so `ts` is the import time. Where run records
 * carry real times, use them: a run at its real finish, other events at the last run before them (or the first
 * real start, before any run; or the last real finish, for the closing events). `recorded_ts` keeps the original.
 */
export function prepareEvents(raw: Row[], f: Row): Prepared {
  if (!isImported(f)) return { events: raw, task: f, reconstructed: false };
  const runs = raw.map((e) => (e.type === "run.finished" ? runTimes(P(e)) : null));
  const starts = runs.map((r) => r?.start).filter((x): x is number => x != null);
  const ends = runs.map((r) => r?.finish).filter((x): x is number => x != null);
  if (!starts.length && !ends.length) return { events: raw, task: f, reconstructed: false };
  const first = Math.min(...starts, ...ends);
  const lastEnd = Math.max(...ends, ...starts);
  const CLOSING = new Set(["family.final", "tier.decided", "notification.created", "family.cleaned"]);
  let carry: number | null = null;
  const out = raw.map((e, i) => {
    let eff: number;
    const r = runs[i];
    if (r && (r.finish ?? r.start) != null) eff = carry = (r.finish ?? r.start)!;
    else if (CLOSING.has(e.type)) eff = lastEnd;
    else eff = carry ?? first;
    return { ...e, ts: new Date(eff).toISOString(), recorded_ts: e.ts, _i: i };
  });
  out.sort((a, b) => T(a) - T(b) || a._i - b._i);
  return { events: out.map(({ _i, ...e }) => e), task: { ...f, created_at: new Date(first).toISOString() }, reconstructed: true };
}
export const RECONSTRUCTED_NOTE = "Times reconstructed from run records";

// ---------------------------------------------------------------- duplicates
/**
 * The backend sends pairs for one change (family.hold + family.paused, family.released + family.resumed).
 * Returns the ids of the second event of each pair, so they can be treated as background noise.
 */
export function duplicateIds(events: Row[]): Set<unknown> {
  const dup = new Set<unknown>();
  for (let i = 0; i < events.length; i++) {
    const e = events[i];
    if (e.type !== "family.paused" && e.type !== "family.resumed") continue;
    const pair = e.type === "family.paused" ? "family.hold" : "family.released";
    for (let j = i - 1; j >= 0 && T(e) - T(events[j]) <= 3000; j--) {
      if (events[j].type !== pair) continue;
      if (e.type === "family.resumed") {
        dup.add(e.id);
        break;
      }
      const kinds: string[] = (Array.isArray(P(e).holds) ? P(e).holds : []).map((h: Row) => String(h.kind));
      if (kinds.length && kinds.every((k) => events.slice(Math.max(0, j - 4), i).some((x) => x.type === "family.hold" && String(P(x).kind) === k))) dup.add(e.id);
      break;
    }
  }
  return dup;
}

// ---------------------------------------------------------------- strip model
export interface Segment {
  step: number;
  start: number;
  end: number;
  stage?: string;
  version?: number | null;
  current: boolean;
}
export type MarkerKind = "draft" | "wait" | "review" | "tests" | "error" | "done";
export interface Marker {
  id: string;
  ts: number;
  kind: MarkerKind;
  text: string;
  tone: Tone;
  step: number;
}
export interface StripModel {
  start: number;
  end: number;
  segments: Segment[];
  markers: Marker[];
  /** The highlighted step: where the task is now, or Done. */
  current: number;
  /** Steps the task has reached at least once. */
  reached: Set<number>;
  terminal: boolean;
  /** "Now: Model tests · Draft 2" / "Finished: Hard". */
  now: string;
}

const WAIT_TYPES = new Set(["family.hold", "family.paused", "budget.paused", "limit.wait", "quota.wait"]);
const RESUME_TYPES = new Set(["family.resumed", "family.released", "family.stage"]);

export function buildStrip(events: Row[], f: Row, nowMs: number): StripModel {
  const terminal = TERMINAL.includes(f.status);
  const created = toMs(f.created_at) ?? (events.length ? T(events[0]) : nowMs);
  const finalEv = [...events].reverse().find((e) => e.type === "family.final");
  const lastTs = events.length ? T(events[events.length - 1]) : created;
  const end = terminal ? Math.max(finalEv ? T(finalEv) : lastTs, created + 1) : Math.max(nowMs, lastTs, created + 1);

  // Steps: from stage changes when the task has them; otherwise inferred from what happened.
  const stageEvs = events.filter((e) => e.type === "family.stage" && stepOfStage(P(e).stage) >= 0);
  const source = stageEvs.length
    ? stageEvs.map((e) => ({ ts: T(e), step: stepOfStage(P(e).stage), stage: String(P(e).stage), version: e.version || null }))
    : events.filter((e) => stepOfEvent(e) >= 0 && e.type !== "family.final").map((e) => ({ ts: T(e), step: stepOfEvent(e), stage: undefined, version: e.version || null }));
  const segments: Segment[] = [];
  for (const s of source) {
    const prev = segments[segments.length - 1];
    if (prev && prev.step === s.step && (prev.version ?? null) === (s.version ?? prev.version ?? null)) continue;
    if (prev) prev.end = s.ts;
    segments.push({ step: s.step, start: s.ts, end: s.ts, stage: s.stage, version: s.version, current: false });
  }
  if (!segments.length || segments[0].step !== 0) segments.unshift({ step: 0, start: created, end: segments[0]?.start ?? end, current: false });
  if (segments[0].start > created) segments[0].start = created;
  const last = segments[segments.length - 1];
  last.end = end;
  if (terminal && f.status === "final" && last.step !== 9) segments.push({ step: 9, start: end, end, current: false });
  segments[segments.length - 1].current = true;
  const current = terminal && f.status === "final" ? 9 : segments[segments.length - 1].step;
  const reached = new Set(segments.map((s) => s.step));

  const stepAt = (ts: number) => {
    let st = segments[0].step;
    for (const s of segments) if (s.start <= ts) st = s.step;
    return st;
  };

  // Markers.
  const dup = duplicateIds(events);
  const markers: Marker[] = [];
  let revisionTier: string | null = null;
  const testedVersions = new Set(events.filter((e) => e.type === "tier.decided").map((e) => e.version));
  events.forEach((e, i) => {
    const p = P(e);
    if (e.type === "family.revision") revisionTier = p.tier || null;
    let kind: MarkerKind | null = null;
    if (e.type === "version.created") kind = "draft";
    else if (WAIT_TYPES.has(e.type) && !dup.has(e.id)) kind = "wait";
    else if (e.type === "qc.completed") kind = "review";
    else if (e.type === "tier.decided" || (e.type === "run.finished" && p.model !== "oracle" && !testedVersions.has(e.version))) kind = "tests";
    else if (e.type === "family.error") kind = "error";
    else if (e.type === "family.final") kind = "done";
    if (!kind) return;
    const d = describeEvent(e, { revisionTier });
    let text = d.text;
    if (kind === "wait") {
      const back = events.slice(i + 1).find((x) => RESUME_TYPES.has(x.type) && (x.type !== "family.stage" || !String(P(x).stage).startsWith("awaiting")));
      text += back ? ` · waited ${fmtDuration(T(back) - T(e))}` : terminal ? "" : " · still waiting";
    }
    markers.push({ id: String(e.id ?? `${e.type}-${i}`), ts: T(e), kind, text, tone: d.tone, step: stepAt(T(e)) });
  });

  const now = terminal
    ? f.status === "final"
      ? `Finished${f.tier && f.tier !== "NONE" ? `: ${tierLabel(f.tier)}` : ""}`
      : `Stopped: ${f.status}`
    : `Now: ${stageText(f.stage, f.status) || TIMELINE_STEPS[current]}`;
  return { start: created, end, segments, markers, current, reached, terminal, now };
}

/** Layout for the strip: each block gets a share of the width, with a floor so short steps stay visible and focusable. */
export interface Block {
  key: string;
  step: number;
  from: number; // 0..1
  to: number; // 0..1
  start: number;
  end: number;
  current: boolean;
  reached: boolean;
  version?: number | null;
}
export function layoutStrip(m: StripModel, mode: "time" | "steps"): { blocks: Block[]; x: (mk: Marker) => number } {
  if (mode === "steps") {
    const n = TIMELINE_STEPS.length;
    const blocks: Block[] = TIMELINE_STEPS.map((_, i) => {
      const segs = m.segments.filter((s) => s.step === i);
      return {
        key: `s${i}`,
        step: i,
        from: i / n,
        to: (i + 1) / n,
        start: segs[0]?.start ?? 0,
        end: segs.length ? segs[segs.length - 1].end : 0,
        current: i === m.current,
        reached: m.reached.has(i),
      };
    });
    const byStep = new Map<number, Marker[]>();
    for (const mk of m.markers) byStep.set(mk.step, [...(byStep.get(mk.step) || []), mk]);
    return {
      blocks,
      x: (mk) => {
        const xs = byStep.get(mk.step) || [mk];
        const k = xs.indexOf(mk);
        return (mk.step + (k + 1) / (xs.length + 1)) / n;
      },
    };
  }
  const total = Math.max(1, m.end - m.start);
  const floor = 0.02;
  const raw = m.segments.map((s) => Math.max(floor, (s.end - s.start) / total));
  const sum = raw.reduce((a, b) => a + b, 0);
  let acc = 0;
  const blocks: Block[] = m.segments.map((s, i) => {
    const from = acc;
    acc += raw[i] / sum;
    return { key: `t${i}`, step: s.step, from, to: acc, start: s.start, end: s.end, current: s.current, reached: true, version: s.version };
  });
  return {
    blocks,
    x: (mk) => {
      // Piecewise-linear: find the block whose time span holds the marker.
      let b = blocks[0];
      for (const bl of blocks) if (bl.start <= mk.ts) b = bl;
      const span = b.end - b.start;
      const f = span > 0 ? Math.min(1, Math.max(0, (mk.ts - b.start) / span)) : 0.5;
      return b.from + (b.to - b.from) * f;
    },
  };
}

// ---------------------------------------------------------------- list model
export type Category = "all" | "drafts" | "waits" | "review" | "tests" | "problems" | "notes";
export const CATEGORIES: { value: Category; label: string }[] = [
  { value: "all", label: "Everything" },
  { value: "drafts", label: "Drafts and checks" },
  { value: "waits", label: "Waiting and your actions" },
  { value: "review", label: "Quality review" },
  { value: "tests", label: "Model tests" },
  { value: "problems", label: "Problems" },
  { value: "notes", label: "Notes from test runs" },
];
const CAT_KINDS: Record<Exclude<Category, "all">, EventKind[]> = {
  drafts: ["draft", "check", "start", "stage", "done"],
  waits: ["wait", "resume", "you"],
  review: ["review"],
  tests: ["tests"],
  problems: ["error"],
  notes: ["note"],
};

export interface EventItem {
  type: "event";
  key: string;
  ev: Row;
  ts: number;
  text: string;
  tone: Tone;
  kind: EventKind;
}
export interface SummaryItem {
  type: "summary";
  key: string;
  ts: number;
  events: Row[];
  text: string;
  kind: EventKind;
}
export type Item = EventItem | SummaryItem;
export interface Group {
  key: string;
  version: number | null;
  items: Item[];
}

/** One line for a run of background events: "3 cost entries, $0.42 · 2 test run files saved". */
export function summarize(evs: Row[]) {
  const by = new Map<string, Row[]>();
  for (const e of evs) by.set(e.type, [...(by.get(e.type) || []), e]);
  const parts: string[] = [];
  for (const [t, xs] of by) {
    const n = xs.length;
    if (t === "cost.recorded") parts.push(`${plural(n, "cost entry", "cost entries")}, ${usd(xs.reduce((s, x) => s + Number(P(x).usd || 0), 0))}`);
    else if (t === "budget.reserved" || t === "budget.settled") {
      if (!parts.some((x) => x.includes("budget"))) {
        const all = evs.filter((x) => x.type.startsWith("budget.") && x.type !== "budget.paused");
        const spent = all.filter((x) => x.type === "budget.settled").reduce((s, x) => s + Number(P(x).actual_usd || 0), 0);
        parts.push(`${plural(all.length, "budget entry", "budget entries")}, ${usd(spent)} spent`);
      }
    } else if (t === "job.archived") parts.push(`${plural(n, "test run")} saved`);
    else if (t === "agent.finished") parts.push(`${plural(n, "AI step")} finished`);
    else if (t === "notification.created") parts.push(plural(n, "notification"));
    else if (t === "snapshots.deleted") parts.push(`${plural(n, "snapshot clean-up")}`);
    else if (t === "instruction.applied") parts.push(`instruction added ${n === 1 ? "once" : `${n} times`}`);
    else if (t === "family.cleaned") parts.push("clean-up");
    else if (t === "family.tagged") parts.push("labels added");
    else if (t === "legacy.archived") parts.push(`${plural(n, "earlier folder or run", "earlier folders and runs")} archived`);
    else if (t === "family.paused" || t === "family.resumed") {
      if (!parts.some((x) => x.includes("status update"))) parts.push(plural(evs.filter((x) => x.type === "family.paused" || x.type === "family.resumed").length, "status update"));
    }
    else if (t === "finding.created") parts.push(plural(n, "note from test runs", "notes from test runs"));
    else parts.push(`${n} × ${eventTypeInfo(t).label.toLowerCase()}`);
  }
  return parts.join(" · ");
}

export function buildGroups(events: Row[], opts: { showAll: boolean; category: Category }): Group[] {
  const dup = duplicateIds(events);
  const groups: Group[] = [];
  let version: number | null = null;
  let revisionTier: string | null = null;
  let pendingNoise: Row[] = [];
  let pendingNotes: Row[] = [];
  const cur = () => {
    let g = groups[groups.length - 1];
    if (!g || g.version !== version) {
      g = { key: `g${groups.length}-${version ?? "pre"}`, version, items: [] };
      groups.push(g);
    }
    return g;
  };
  const flushNoise = () => {
    if (!pendingNoise.length) return;
    const evs = pendingNoise;
    pendingNoise = [];
    cur().items.push({ type: "summary", key: `n-${evs[0].id}`, ts: T(evs[evs.length - 1]), events: evs, text: summarize(evs), kind: "background" });
  };
  const flushNotes = () => {
    if (!pendingNotes.length) return;
    const evs = pendingNotes;
    pendingNotes = [];
    if (evs.length < 3) evs.forEach(pushEvent);
    else cur().items.push({ type: "summary", key: `f-${evs[0].id}`, ts: T(evs[evs.length - 1]), events: evs, text: summarize(evs), kind: "note" });
  };
  const pushEvent = (e: Row) => {
    const d = describeEvent(e, { revisionTier });
    cur().items.push({ type: "event", key: String(e.id ?? `${e.type}-${e.ts}`), ev: e, ts: T(e), text: d.text, tone: d.tone, kind: eventTypeInfo(e.type).kind });
  };

  for (const e of events) {
    const p = P(e);
    const info = eventTypeInfo(e.type);
    const v = Number(e.version) || null;
    // A new draft starts a new group; events without a draft stay with the draft in progress.
    if (v != null && v !== version && (e.type === "version.created" || e.type === "family.stage" || v > (version ?? 0))) {
      flushNoise();
      flushNotes();
      version = v;
    }
    if (e.type === "family.revision") revisionTier = p.tier || null;
    const noisy = info.noisy || dup.has(e.id);
    if (opts.category !== "all") {
      if (!noisy && (CAT_KINDS[opts.category] as EventKind[]).includes(info.kind)) pushEvent(e);
      continue;
    }
    if (opts.showAll) {
      pushEvent(e);
      continue;
    }
    if (noisy) {
      // Background entries pile up quietly and are summarised once per step (at the next step change).
      pendingNoise.push(e);
      continue;
    }
    if (e.type === "finding.created") {
      pendingNotes.push(e);
      continue;
    }
    flushNotes();
    if (e.type === "family.stage" || e.type === "family.final") flushNoise();
    pushEvent(e);
  }
  flushNoise();
  flushNotes();
  // Summaries are flushed late; put every entry back in time order (stable, so ties keep their order).
  for (const g of groups) g.items = g.items.map((it, i) => ({ it, i })).sort((a, b) => a.it.ts - b.it.ts || a.i - b.i).map((x) => x.it);
  return groups.filter((g) => g.items.length);
}

/** Label for a group heading: "Draft 2 · Made harder" or "Before the first draft". */
export function groupTitle(g: Group, events: Row[]) {
  if (g.version == null) return "Before the first draft";
  const created = events.find((e) => e.type === "version.created" && Number(e.version) === g.version);
  const mode = created ? String(P(created).action || P(created).mode || "") : "";
  const how = mode === "harden" ? "made harder" : mode === "soften" ? "made easier" : mode === "repair" ? "fixed problems" : mode === "create" ? "first build" : mode === "legacy" ? "built before the pipeline" : mode === "external" ? "external task, as packaged" : "";
  return `Draft ${g.version}${how ? ` · ${how}` : ""}`;
}
