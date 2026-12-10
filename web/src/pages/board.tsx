import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Inbox } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { api, familyLink, fmtTime, relTime, Row, usd } from "@/lib/api";
import { attentionReason, draftName, GroupKey, groupOf, GROUPS, isBuiltBefore, isDryRun, isExternal, originParams, shownByOrigin, stageText, statusLabel, stepInfo, tierGroup } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { useFamilies, useMeta, useQueue } from "@/lib/query";
import { TERMINAL } from "@/lib/tiers";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card, Input } from "@/components/ui/basic";
import { SegmentList, SegmentTrigger, Select, Tabs } from "@/components/ui/overlay";
import { Dot, EmptyState, ErrorState, OriginMenu, OriginTag, AiDraftTag, PageHeader, SectionTitle, StepProgress, TierBadge } from "@/components/common";

const TIER_OPTIONS = [
  { value: "all", label: "Any difficulty" },
  { value: "HARD", label: "Hard" },
  { value: "MEDIUM", label: "Medium" },
  { value: "EASY", label: "Easy" },
  { value: "NONE", label: "Not decided or rejected" },
];

export default function Board() {
  const { data, error, refetch, isLoading } = useFamilies();
  const { data: meta } = useMeta();
  const now = useNow(30000);
  const [params, setParams] = useSearchParams();
  const q = params.get("q") || "";
  const view = (params.get("view") || "all") as GroupKey | "all";
  const tier = params.get("tier") || "all";
  const { hideBefore, hideExternal, showDry } = originParams(params);
  const set = (k: string, v: string | null) => {
    const p = new URLSearchParams(params);
    if (v) p.set(k, v);
    else p.delete(k);
    setParams(p, { replace: true });
  };

  const fams: Row[] = data || [];
  const visible = useMemo(() => fams.filter((f) => shownByOrigin(f, { hideBefore, hideExternal, showDry })), [fams, hideBefore, hideExternal, showDry]);
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return visible.filter(
      (f) =>
        (tier === "all" || tierGroup(f.tier) === tier) &&
        (!needle || [f.name, f.id, f.domain].some((x) => String(x || "").toLowerCase().includes(needle))),
    );
  }, [visible, q, tier]);
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const f of filtered) c[groupOf(f)] = (c[groupOf(f)] || 0) + 1;
    return c;
  }, [filtered]);
  const originCount = { before: fams.filter(isBuiltBefore).length, external: fams.filter(isExternal).length, dry: fams.filter(isDryRun).length };
  const famCap = Number(meta?.family_cap_usd || 60);
  const anyFilter = !!(q || tier !== "all" || view !== "all");

  return (
    <div>
      <PageHeader
        title="Overview"
        description="Every task, grouped by what needs you first."
        actions={
          <>
            <NextUp />
            <Button asChild>
              <Link to="/research">Submit research</Link>
            </Button>
          </>
        }
      />

      <Tabs value={view} onValueChange={(v) => set("view", v === "all" ? null : v)}>
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <SegmentList aria-label="Show">
            <SegmentTrigger value="all">
              All <span className="text-subtle tabular-nums">{filtered.length}</span>
            </SegmentTrigger>
            {GROUPS.map((g) => (
              <SegmentTrigger key={g.key} value={g.key}>
                {g.key === "attention" && (counts.attention || 0) > 0 && <Dot tone="warning" />}
                {g.title} <span className="text-subtle tabular-nums">{counts[g.key] || 0}</span>
              </SegmentTrigger>
            ))}
          </SegmentList>
        </div>
      </Tabs>

      <div className="mb-6 flex flex-wrap items-center gap-2" role="search">
        <Input type="search" placeholder="Search by name or topic" value={q} onChange={(e) => set("q", e.target.value || null)} aria-label="Search tasks" className="w-full sm:w-72" />
        <Select value={tier} onValueChange={(v) => set("tier", v === "all" ? null : v)} options={TIER_OPTIONS} label="Difficulty" className="w-full sm:w-52" />
        <OriginMenu params={params} set={set} count={originCount} />
        {anyFilter && (
          <Button variant="ghost" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
            Clear filters
          </Button>
        )}
      </div>

      {error ? <ErrorState error={error} onRetry={() => refetch()} stale={!!data} what="the task list" /> : null}

      {isLoading ? (
        <BoardSkeleton />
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
      ) : !filtered.length ? (
        <EmptyState title="No tasks match these filters">
          <Button variant="link" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
            Clear filters
          </Button>
        </EmptyState>
      ) : (
        <div className="grid gap-8">
          {GROUPS.filter((g) => view === "all" || g.key === view).map((g) => {
            const items = filtered.filter((f) => groupOf(f) === g.key);
            if (view === "all" && !items.length && g.key !== "attention") return null;
            return (
              <section key={g.key} aria-labelledby={`g-${g.key}`}>
                <SectionTitle count={items.length}>
                  <span id={`g-${g.key}`}>{g.title}</span>
                </SectionTitle>
                {items.length ? (
                  <Card className="divide-y overflow-hidden">
                    {items.map((f) => (
                      <TaskRow key={f.id} f={f} now={now} famCap={famCap} />
                    ))}
                  </Card>
                ) : (
                  <p className="rounded-xl border border-dashed px-4 py-5 text-sm text-muted-foreground">{g.empty}</p>
                )}
              </section>
            );
          })}
        </div>
      )}
      <HealthSection now={now} />
    </div>
  );
}

/** limitfb: the health agent's last check, its actions and its cost (GET /api/health). */
function HealthSection({ now }: { now: number }) {
  const { data } = useQuery({ queryKey: ["health"], queryFn: () => api.get("/api/health") as Promise<Row>, staleTime: 60_000, refetchInterval: 120_000, retry: false });
  if (!data) return null;
  const last: Row | undefined = data.last;
  const probs: Row[] = Array.isArray(last?.problems) ? last!.problems : [];
  const acts: Row[] = Array.isArray(data.recent_actions) ? data.recent_actions : [];
  return (
    <section aria-labelledby="health-h" className="mt-10">
      <SectionTitle>
        <span id="health-h">Health</span>
      </SectionTitle>
      <Card className="grid gap-3 px-4 py-3 text-sm">
        {!last ? (
          <p className="text-muted-foreground">No health check has run yet.</p>
        ) : (
          <>
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="inline-flex items-center gap-1.5 font-medium">
                <Dot tone={last.status === "ok" ? "success" : "warning"} /> {last.status === "ok" ? "All checks passed" : `${probs.length} ${probs.length === 1 ? "problem" : "problems"}`}
              </span>
              <span className="text-muted-foreground" title={fmtTime(data.last_at)}>
                last check {relTime(data.last_at, now)}
              </span>
              <span className="text-muted-foreground">
                AI diagnosis cost today {usd(Number(data.cost_today_usd || 0))}
                {last.llm?.ran ? ` (this run ${usd(Number(last.llm.cost_usd || 0))})` : last.llm?.skipped ? ` (skipped: ${last.llm.skipped})` : ""}
              </span>
            </p>
            {probs.length > 0 && (
              <ul className="ml-5 list-disc space-y-0.5 text-[13px]">
                {probs.slice(0, 8).map((p, i) => (
                  <li key={i}>{String(p.detail || p.check)}</li>
                ))}
              </ul>
            )}
          </>
        )}
        {acts.length > 0 && (
          <div className="text-[13px]">
            <p className="font-medium">Recent automatic actions</p>
            <ul className="ml-5 list-disc space-y-0.5">
              {acts.slice(0, 6).map((a, i) => (
                <li key={i}>
                  <span className="text-muted-foreground">{relTime(a.ts, now)}:</span> {String(a.type).replace(/_/g, " ")} {a.service || a.family_id || ""}
                  {a.hold ? ` (${a.hold})` : ""} — {a.outcome}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Card>
    </section>
  );
}

function TaskRow({ f, now, famCap }: { f: Row; now: number; famCap: number }) {
  const last = f.last_event_at || f.updated_at;
  const st = statusLabel(f);
  const attention = groupOf(f) === "attention";
  const spent = Number(f.spent_usd || 0);
  return (
    <Link
      to={familyLink(f.id)}
      className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-3.5 transition-colors hover:bg-muted/50 md:grid-cols-[auto_minmax(0,1.6fr)_minmax(0,1.2fr)_6.5rem_5rem_5.5rem]"
    >
      <Dot tone={st.tone} className={cn(attention && "ring-4 ring-warning-soft")} />
      <span className="min-w-0">
        <span className="block truncate font-medium">{f.name || f.id}</span>
        <span className={cn("flex min-w-0 items-center gap-2 text-[13px]", attention ? "text-warning" : "text-muted-foreground")}>
          <span className="truncate">{attention ? attentionReason(f) : f.domain}</span>
          <OriginTag f={f} className="shrink-0" />
          <AiDraftTag show={!!f.instruction_ai_drafted} className="shrink-0" />
        </span>
      </span>
      <span className="col-start-2 row-start-2 flex min-w-0 items-center gap-3 md:col-start-auto md:row-start-auto">
        {!TERMINAL.includes(f.status) && <StepProgress info={stepInfo(f.stage, f.status, f.paused)} compact />}
        <span className="truncate text-[13px] text-muted-foreground">
          {stageText(f.stage, f.status)}
          {f.latest_version ? ` · ${draftName(f.latest_version)}` : ""}
        </span>
      </span>
      <span className="col-start-3 row-start-1 justify-self-end md:col-start-auto md:row-start-auto md:justify-self-start">
        <TierBadge tier={f.tier} predicted={!TERMINAL.includes(f.status) && !!f.tier} />
      </span>
      <span className="hidden text-right text-[13px] text-muted-foreground tabular-nums md:block" title={`Spent ${usd(spent)} of the ${usd(famCap)} per-task limit`}>
        {usd(spent)}
      </span>
      <span className="hidden text-right text-[13px] text-subtle md:block" title={fmtTime(last)}>
        {relTime(last, now)}
      </span>
    </Link>
  );
}

function BoardSkeleton() {
  return (
    <Card className="divide-y" aria-busy="true" aria-label="Loading tasks">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="flex items-center gap-4 px-4 py-4">
          <span className="size-2 rounded-full bg-muted" />
          <span className="h-4 flex-1 animate-pulse rounded bg-muted" style={{ maxWidth: `${50 - i * 4}%` }} />
          <span className="hidden h-4 w-40 animate-pulse rounded bg-muted md:block" />
        </div>
      ))}
    </Card>
  );
}

/** "Up next: <title> +2" link to the queue. Quietly hidden when there's nothing waiting or the queue isn't available. */
function NextUp() {
  const { data } = useQueue(false);
  const items: Row[] = (data?.items || []).filter((x: Row) => !x.status || x.status === "queued");
  if (!items.length) return null;
  const next = [...items].sort((a, b) => Number(a.position) - Number(b.position))[0];
  return (
    <Button variant="ghost" asChild className="max-w-80">
      <Link to="/queue">
        <span className="text-muted-foreground">Up next</span>
        <span className="min-w-0 truncate">{next.title}</span>
        {items.length > 1 && <span className="text-subtle tabular-nums">+{items.length - 1}</span>}
      </Link>
    </Button>
  );
}
