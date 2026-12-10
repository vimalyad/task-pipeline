// Timeline tab of the task page: everything that happened, grouped by draft, with day separators.
import { Fragment, useEffect, useId, useMemo, useRef, useState } from "react";
import { ChevronRight, History } from "lucide-react";
import { fmtTime, parseJson, relTime, Row, toMs } from "@/lib/api";
import { describeEvent, eventTypeInfo, stripState } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { useEvents } from "@/lib/query";
import { buildGroups, buildStrip, Category, CATEGORIES, fmtDuration, Group, groupTitle, Item, prepareEvents, RECONSTRUCTED_NOTE } from "@/lib/timeline";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card, Label, Switch } from "@/components/ui/basic";
import { SegmentList, SegmentTrigger, Select, Tabs } from "@/components/ui/overlay";
import { EmptyState, ErrorState, LoadingRows } from "@/components/common";
import { KIND_ICON, MiniProgress, StripLegend, TimelineStrip, TONE_TEXT } from "@/components/timeline";

const PAGES = [300, 1000, 5000];
const ORDER = [
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
];

export function TimelineTab({ id, f, name }: { id: string; f: Row; name: string }) {
  const [page, setPage] = useState(0);
  const limit = PAGES[page];
  const [showAll, setShowAll] = useState(false);
  const [category, setCategory] = useState<Category>("all");
  const [order, setOrder] = useState<"newest" | "oldest">("newest");
  const [mode, setMode] = useState<"time" | "steps">("time");
  // Polls every 15 s while the tab is open (live SSE doesn't reach the browser through the quick tunnel).
  const q = useEvents(id, limit, { poll: 15_000, staleTime: 10_000 });
  const now = useNow(15_000);
  // Imported tasks: use the real times from their run records where there are any.
  const prep = useMemo(() => prepareEvents(q.data || [], f), [q.data, f]);
  const events: Row[] = prep.events;
  const groups = useMemo(() => buildGroups(events, { showAll, category }), [events, showAll, category]);
  const strip = useMemo(() => (events.length ? buildStrip(events, prep.task, now) : null), [events, prep.task, now]);
  const switchId = useId();

  // Duration since the previous visible step, in time order.
  const since = useMemo(() => {
    const m = new Map<string, number>();
    let prev: number | null = null;
    for (const g of groups)
      for (const it of g.items) {
        const start = it.type === "summary" ? toMs(it.events[0].ts) ?? it.ts : it.ts;
        if (prev != null) m.set(it.key, start - prev);
        prev = it.ts;
      }
    return m;
  }, [groups]);

  // Announce new events politely.
  const seen = useRef<number | null>(null);
  const [announce, setAnnounce] = useState("");
  useEffect(() => {
    const n = events.length;
    if (seen.current != null && n > seen.current) setAnnounce(`${n - seen.current} new ${n - seen.current === 1 ? "event" : "events"} on the timeline`);
    seen.current = n;
  }, [events.length]);

  if (q.isLoading) return <LoadingRows rows={8} />;
  if (q.error && !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} what="the timeline" />;
  if (!events.length)
    return (
      <EmptyState title="Nothing has happened yet" icon={<History />}>
        Steps, drafts, reviews and test results appear here as the task runs.
      </EmptyState>
    );

  const ordered: Group[] = order === "newest" ? [...groups].reverse().map((g) => ({ ...g, items: [...g.items].reverse() })) : groups;
  const more = events.length >= limit && page < PAGES.length - 1;
  const earlier = more && (
    <div className="flex justify-center">
      <Button variant="outline" size="sm" onClick={() => setPage(page + 1)} disabled={q.isFetching}>
        {q.isFetching ? "Loading…" : "Show earlier events"}
      </Button>
    </div>
  );
  const state = stripState(f);

  return (
    <div className="grid gap-6">
      {strip && (
        <Card>
          <div className="grid gap-3 px-5 py-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm">
                {strip.now}
                {prep.reconstructed && (
                  <span className="text-[13px] text-muted-foreground" title="This task was imported, so its events were recorded at import time. Where test runs kept their own start and finish times, those are used instead.">
                    {" "}
                    · {RECONSTRUCTED_NOTE}
                  </span>
                )}
              </p>
              <Tabs value={mode} onValueChange={(v) => setMode(v as "time" | "steps")} className="hidden sm:block">
                <SegmentList aria-label="Timeline scale">
                  <SegmentTrigger value="time">By time</SegmentTrigger>
                  <SegmentTrigger value="steps">Equal steps</SegmentTrigger>
                </SegmentList>
              </Tabs>
            </div>
            <div className="hidden sm:block">
              <TimelineStrip model={strip} mode={mode} state={state} label={`Timeline of ${name}`} now={now} />
            </div>
            <MiniProgress model={strip} state={state} className="sm:hidden" />
            <StripLegend className="hidden sm:flex" />
            {more && <p className="text-xs text-subtle">The strip covers the {events.length} most recent events. Show earlier events below to include the rest.</p>}
          </div>
        </Card>
      )}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Select value={category} onValueChange={(v) => setCategory(v as Category)} options={CATEGORIES} label="Show" className="w-full sm:w-56" />
        <Select value={order} onValueChange={(v) => setOrder(v as "newest" | "oldest")} options={ORDER} label="Order" className="w-full sm:w-40" />
        <span className="flex items-center gap-2">
          <Switch id={switchId} checked={showAll} onCheckedChange={setShowAll} disabled={category !== "all"} />
          <Label htmlFor={switchId} className="font-normal text-muted-foreground">
            Show background entries one by one
          </Label>
        </span>
        <span className="ml-auto text-xs text-subtle" title={q.dataUpdatedAt ? fmtTime(q.dataUpdatedAt) : undefined}>
          {q.isFetching ? "Checking for new events…" : `Checked ${relTime(q.dataUpdatedAt, now)} · every 15 s`}
        </span>
      </div>
      <p className="sr-only" role="status" aria-live="polite">
        {announce}
      </p>
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale what="the timeline" /> : null}

      {order === "oldest" && earlier}
      {!ordered.length ? (
        <EmptyState title="Nothing of this kind yet">Choose “Everything” to see the whole history.</EmptyState>
      ) : (
        <div className="grid gap-8">
          {ordered.map((g) => (
            <GroupView key={g.key} g={g} title={groupTitle(g, events)} since={since} now={now} />
          ))}
        </div>
      )}
      {order === "newest" && earlier}
      {!more && events.length >= PAGES[0] && <p className="text-center text-xs text-subtle">This is the whole history ({events.length} events).</p>}
    </div>
  );
}

const dayKey = (ms: number) => new Date(ms).toDateString();
const dayLabel = (ms: number) => new Date(ms).toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric", year: "numeric" });

function GroupView({ g, title, since, now }: { g: Group; title: string; since: Map<string, number>; now: number }) {
  const hid = useId();
  let lastDay = "";
  return (
    <section aria-labelledby={hid}>
      <h3 id={hid} className="mb-3 flex items-baseline gap-2 text-[15px] font-semibold tracking-tight">
        {title}
        <span className="text-sm font-normal text-muted-foreground tabular-nums">{g.items.length}</span>
      </h3>
      <ol className="relative grid gap-0 border-l border-border-strong pl-0">
        {g.items.map((it) => {
          const day = dayKey(it.ts);
          const sep = day !== lastDay;
          lastDay = day;
          return (
            <Fragment key={it.key}>
              {sep && (
                <li className="-ml-px py-1.5 pl-5">
                  <span className="text-xs font-medium text-muted-foreground">{dayLabel(it.ts)}</span>
                </li>
              )}
              <ItemRow it={it} since={since.get(it.key)} now={now} />
            </Fragment>
          );
        })}
      </ol>
    </section>
  );
}

function ItemRow({ it, since, now }: { it: Item; since?: number; now: number }) {
  const [open, setOpen] = useState(false);
  const did = useId();
  const Icon = KIND_ICON[it.kind];
  const tone = it.type === "event" ? it.tone : "neutral";
  const kindWord = it.type === "event" ? eventTypeInfo(it.ev.type).label : "Background entries";
  return (
    <li className="relative py-2 pl-5">
      <span className={cn("absolute top-2.5 -left-[9px] flex size-[18px] items-center justify-center rounded-full border bg-card", TONE_TEXT[tone])} aria-hidden="true">
        <Icon className="size-3" />
      </span>
      <div className="grid gap-x-4 gap-y-0.5 sm:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <p className={cn("text-sm", it.type === "summary" && "text-muted-foreground")}>
            <span className="sr-only">{kindWord}: </span>
            {it.text}
          </p>
          <p className="text-xs text-subtle">
            {since != null && since >= 1000 ? `${fmtDuration(since)} after the previous step` : since != null ? "right after the previous step" : "first entry shown"}
          </p>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={did}
            onClick={() => setOpen(!open)}
            className="mt-0.5 inline-flex items-center gap-1 rounded-sm text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ChevronRight className={cn("size-3 transition-transform", open && "rotate-90")} aria-hidden="true" />
            {it.type === "summary" ? `Show ${it.events.length} entries` : "Details"}
          </button>
          {open && (
            <div id={did} className="mt-2">
              {it.type === "summary" ? (
                <ul className="grid gap-1.5 border-l pl-3">
                  {it.events.map((e) => (
                    <SubRow key={String(e.id)} ev={e} now={now} />
                  ))}
                </ul>
              ) : (
                <Raw ev={it.ev} />
              )}
            </div>
          )}
        </div>
        <time dateTime={new Date(it.ts).toISOString()} className="text-xs text-muted-foreground tabular-nums sm:text-right">
          <span className="block">{relTime(it.ts, now)}</span>
          <span className="block text-subtle">{fmtTime(it.ts)}</span>
        </time>
      </div>
    </li>
  );
}

function SubRow({ ev, now }: { ev: Row; now: number }) {
  const [open, setOpen] = useState(false);
  const info = eventTypeInfo(ev.type);
  return (
    <li className="text-[13px]">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex w-full items-baseline justify-between gap-3 rounded-sm text-left hover:text-foreground">
        <span className="min-w-0 text-muted-foreground">
          <ChevronRight className={cn("mr-1 inline size-3 transition-transform", open && "rotate-90")} aria-hidden="true" />
          {describeLine(ev)}
        </span>
        <span className="shrink-0 text-xs text-subtle tabular-nums" title={fmtTime(ev.ts)}>
          {relTime(ev.ts, now)}
        </span>
      </button>
      {open && (
        <div className="mt-1.5">
          <p className="mb-1 text-xs text-subtle">{info.label}</p>
          <Raw ev={ev} />
        </div>
      )}
    </li>
  );
}
const describeLine = (ev: Row) => describeEvent(ev).text;

function Raw({ ev }: { ev: Row }) {
  const payload = parseJson(ev.payload);
  return (
    <pre className="max-h-80 overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-all">
      {JSON.stringify({ type: ev.type, ts: ev.ts, ...(ev.recorded_ts ? { recorded_ts: ev.recorded_ts } : {}), version: ev.version ?? null, payload }, null, 2)}
    </pre>
  );
}
