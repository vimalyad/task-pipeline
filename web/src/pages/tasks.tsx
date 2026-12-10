// Tasks: every task as a row with its timeline strip. Answers "how did each task get where it is?".
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Inbox, RefreshCw } from "lucide-react";
import { familyLink, fmtTime, relTime, Row, toMs, usd } from "@/lib/api";
import { attentionReason, GroupKey, groupOf, GROUPS, isDryRun, isExternal, isBuiltBefore, originParams, shownByOrigin, stageText, statusLabel, stripState, tierGroup } from "@/lib/glossary";
import { TERMINAL } from "@/lib/tiers";
import { useNow } from "@/lib/live";
import { useEvents, useFamilies } from "@/lib/query";
import { buildStrip, prepareEvents, RECONSTRUCTED_NOTE } from "@/lib/timeline";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card, Input } from "@/components/ui/basic";
import { SegmentList, SegmentTrigger, Select, Tabs } from "@/components/ui/overlay";
import { Dot, EmptyState, ErrorState, OriginMenu, OriginTag, AiDraftTag, PageHeader, TierBadge } from "@/components/common";
import { MiniProgress, StripLegend, TimelineStrip } from "@/components/timeline";

const TIER_OPTIONS = [
  { value: "all", label: "Any difficulty" },
  { value: "HARD", label: "Hard" },
  { value: "MEDIUM", label: "Medium" },
  { value: "EASY", label: "Easy" },
  { value: "NONE", label: "Not decided or rejected" },
];
const STATUS_OPTIONS = [{ value: "all", label: "Any status" }, ...GROUPS.map((g) => ({ value: g.key, label: g.title }))];
const SORT_OPTIONS = [
  { value: "recent", label: "Last activity" },
  { value: "started", label: "Start time" },
];
/** How many events a strip loads. Enough for any task so far; the Timeline tab can load more. */
const STRIP_LIMIT = 2000;

export default function Tasks() {
  // SSE doesn't reach the browser through the quick tunnel, so poll the list a little faster on this page.
  const { data, error, refetch, isLoading } = useFamilies(15_000);
  const now = useNow(30_000);
  const [params, setParams] = useSearchParams();
  const q = params.get("q") || "";
  const status = (params.get("status") || "all") as GroupKey | "all";
  const tier = params.get("tier") || "all";
  const sort = params.get("sort") === "started" ? "started" : "recent";
  const mode = params.get("mode") === "steps" ? "steps" : "time";
  const { hideBefore, hideExternal, showDry } = originParams(params);
  const set = (k: string, v: string | null) => {
    const p = new URLSearchParams(params);
    if (v) p.set(k, v);
    else p.delete(k);
    setParams(p, { replace: true });
  };
  const clearFilters = () => {
    const p = new URLSearchParams(params);
    ["q", "status", "tier"].forEach((k) => p.delete(k));
    setParams(p, { replace: true });
  };

  const fams: Row[] = data || [];
  const visible = useMemo(() => fams.filter((f) => shownByOrigin(f, { hideBefore, hideExternal, showDry })), [fams, hideBefore, hideExternal, showDry]);
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const xs = visible.filter(
      (f) =>
        (status === "all" || groupOf(f) === status) &&
        (tier === "all" || tierGroup(f.tier) === tier) &&
        (!needle || [f.name, f.id, f.domain].some((x) => String(x || "").toLowerCase().includes(needle))),
    );
    const key = (f: Row) => (sort === "started" ? toMs(f.created_at) : toMs(f.last_event_at || f.updated_at)) ?? 0;
    return xs.sort((a, b) => key(b) - key(a));
  }, [visible, q, status, tier, sort]);
  const count = {
    before: fams.filter(isBuiltBefore).length,
    external: fams.filter(isExternal).length,
    dry: fams.filter(isDryRun).length,
  };
  const anyFilter = !!(q || status !== "all" || tier !== "all");

  return (
    <div>
      <PageHeader title="Tasks" description="Every task and how it got where it is. Open one to see its full timeline." />

      <div className="mb-3 flex flex-wrap items-center gap-2" role="search">
        <Input type="search" placeholder="Search by name or topic" value={q} onChange={(e) => set("q", e.target.value || null)} aria-label="Search tasks" className="w-full sm:w-64" />
        <Select value={status} onValueChange={(v) => set("status", v === "all" ? null : v)} options={STATUS_OPTIONS} label="Status" className="w-full sm:w-44" />
        <Select value={tier} onValueChange={(v) => set("tier", v === "all" ? null : v)} options={TIER_OPTIONS} label="Difficulty" className="w-full sm:w-52" />
        <Select value={sort} onValueChange={(v) => set("sort", v === "recent" ? null : v)} options={SORT_OPTIONS.map((o) => ({ ...o, label: `Sort: ${o.label}` }))} label="Sort by" className="w-full sm:w-48" />
        <OriginMenu params={params} set={set} count={count} />
        {anyFilter && (
          <Button variant="ghost" onClick={clearFilters}>
            Clear filters
          </Button>
        )}
      </div>

      <div className="mb-4 hidden flex-wrap items-center justify-between gap-3 sm:flex">
        <Tabs value={mode} onValueChange={(v) => set("mode", v === "time" ? null : v)}>
          <SegmentList aria-label="Timeline scale">
            <SegmentTrigger value="time">By time</SegmentTrigger>
            <SegmentTrigger value="steps">Equal steps</SegmentTrigger>
          </SegmentList>
        </Tabs>
        <StripLegend />
      </div>

      {error ? <ErrorState error={error} onRetry={() => refetch()} stale={!!data} what="the task list" /> : null}

      {isLoading ? (
        <Card className="divide-y" aria-busy="true" aria-label="Loading tasks">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="grid gap-3 px-4 py-4">
              <span className="h-4 animate-pulse rounded bg-muted" style={{ maxWidth: `${50 - i * 4}%` }} />
              <span className="h-2 animate-pulse rounded bg-muted" />
            </div>
          ))}
        </Card>
      ) : !visible.length ? (
        <EmptyState title="No tasks yet" icon={<Inbox />}>
          <Link to="/research" className="text-primary hover:underline">
            Submit research
          </Link>{" "}
          to get task ideas, or{" "}
          <Link to="/queue" className="text-primary hover:underline">
            add an idea to Up next
          </Link>
          .
        </EmptyState>
      ) : !rows.length ? (
        <EmptyState title="No tasks match these filters">
          <Button variant="link" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
            Clear filters
          </Button>
        </EmptyState>
      ) : (
        <>
          <p className="sr-only" role="status">
            {rows.length} {rows.length === 1 ? "task" : "tasks"} shown
          </p>
          <div className="mb-1.5 hidden grid-cols-[minmax(0,1fr)_9rem_8rem_4rem_4.5rem_6.5rem_6.5rem] gap-4 px-4 text-xs text-muted-foreground lg:grid" aria-hidden="true">
            <span>Task</span>
            <span>Status</span>
            <span>Difficulty</span>
            <span className="text-right">Drafts</span>
            <span className="text-right">Spent</span>
            <span className="text-right">Started</span>
            <span className="text-right">Last activity</span>
          </div>
          <Card className="divide-y overflow-hidden">
            {rows.map((f) => (
              <TaskRow key={f.id} f={f} now={now} mode={mode} />
            ))}
          </Card>
        </>
      )}
    </div>
  );
}

/** True once the element has scrolled near the viewport, so strips load their history only when seen. */
function useSeen<T extends Element>() {
  const ref = useRef<T | null>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (seen || !ref.current) return;
    if (typeof IntersectionObserver === "undefined") return setSeen(true);
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && setSeen(true), { rootMargin: "300px" });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [seen]);
  return [ref, seen] as const;
}

function TaskRow({ f, now, mode }: { f: Row; now: number; mode: "time" | "steps" }) {
  const [ref, seen] = useSeen<HTMLDivElement>();
  const ev = useEvents(f.id, STRIP_LIMIT, { enabled: seen, staleTime: 60_000 });
  const last = f.last_event_at || f.updated_at;
  // The list polls; when it says this task moved on, refresh its strip.
  const lastMs = toMs(last) ?? 0;
  useEffect(() => {
    if (ev.data && ev.dataUpdatedAt && lastMs > ev.dataUpdatedAt) ev.refetch();
  }, [lastMs]); // eslint-disable-line react-hooks/exhaustive-deps
  const st = statusLabel(f);
  const attention = groupOf(f) === "attention";
  const state = stripState(f);
  const prep = useMemo(() => (ev.data ? prepareEvents(ev.data, f) : null), [ev.data, f]);
  const model = useMemo(() => (prep ? buildStrip(prep.events, prep.task, now) : null), [prep, now]);
  const name = f.name || f.id;
  // Imported tasks: show when the work really started, not when it was imported.
  const started = prep?.reconstructed ? prep.task.created_at : f.created_at;
  const startedTip = `${fmtTime(started)}${prep?.reconstructed ? ` · ${RECONSTRUCTED_NOTE.toLowerCase()}` : ""}`;

  return (
    <div ref={ref} className="grid gap-2.5 px-4 py-3.5">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-4 gap-y-1 lg:grid-cols-[minmax(0,1fr)_9rem_8rem_4rem_4.5rem_6.5rem_6.5rem] lg:items-center">
        <span className="min-w-0">
          <Link to={familyLink(f.id, "timeline")} state={{ from: "tasks" }} className="block truncate font-medium hover:underline">
            {name}
          </Link>
          <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[13px] text-muted-foreground">
            {f.domain && <span className="truncate">{f.domain}</span>}
            <OriginTag f={f} />
            <AiDraftTag show={!!f.instruction_ai_drafted} />
          </span>
        </span>
        <span className="col-start-1 row-start-2 flex min-w-0 items-center gap-1.5 text-[13px] lg:col-start-auto lg:row-start-auto">
          <Dot tone={st.tone} />
          <span className={cn("truncate", attention && "text-warning")} title={attention ? attentionReason(f) : stageText(f.stage, f.status)}>
            {st.text}
          </span>
        </span>
        <span className="col-start-2 row-start-1 justify-self-end lg:col-start-auto lg:row-start-auto lg:justify-self-start">
          <TierBadge tier={f.tier} predicted={!TERMINAL.includes(f.status) && !!f.tier} />
        </span>
        <span className="hidden text-right text-[13px] tabular-nums lg:block">{f.latest_version ?? 0}</span>
        <span className="hidden text-right text-[13px] text-muted-foreground tabular-nums lg:block">{usd(f.spent_usd)}</span>
        <span className="hidden text-right text-[13px] text-subtle lg:block" title={startedTip}>
          {relTime(started, now)}
          {prep?.reconstructed && <span className="sr-only"> ({RECONSTRUCTED_NOTE.toLowerCase()})</span>}
        </span>
        <span className="hidden text-right text-[13px] text-subtle lg:block" title={fmtTime(last)}>
          {relTime(last, now)}
        </span>
        <span className="col-span-2 row-start-3 text-xs text-subtle lg:hidden">
          {[`${f.latest_version ?? 0} ${f.latest_version === 1 ? "draft" : "drafts"}`, `${usd(f.spent_usd)} spent`, `started ${relTime(started, now)}`, `last activity ${relTime(last, now)}`].join(" · ")}
        </span>
      </div>

      {ev.error && !ev.data ? (
        <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
          Couldn't load this task's timeline.
          <Button variant="ghost" size="sm" onClick={() => ev.refetch()}>
            <RefreshCw /> Try again
          </Button>
        </p>
      ) : !model ? (
        <span className="block h-7 animate-pulse rounded bg-muted/70" aria-hidden="true" />
      ) : (
        <>
          <div className="hidden sm:block">
            <TimelineStrip model={model} mode={mode} state={state} label={`Timeline of ${name}`} now={now} />
          </div>
          <MiniProgress model={model} state={state} className="sm:hidden" />
          <p className="hidden text-[13px] text-muted-foreground sm:block">
            {model.now}
            {prep?.reconstructed && <span className="text-subtle"> · {RECONSTRUCTED_NOTE.toLowerCase()}</span>}
          </p>
        </>
      )}
    </div>
  );
}
