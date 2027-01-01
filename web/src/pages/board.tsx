import { useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Check, CirclePause, Clock3, Inbox, Play, UserRound } from "lucide-react";
import { api, enc, errorText, familyLink, fmtTime, toMs, type Row } from "@/lib/api";
import { attentionReason, groupOf, isDryRun, isExternal, stageText } from "@/lib/glossary";
import { keys, queryClient, useFamilies, useMeta, useQueue } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/basic";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/overlay";
import { ErrorState, LoadingRows, TierBadge } from "@/components/common";

const PAGE = 12;
const NAME_KEY = "pipeline.pick.displayName";
const familyName = (f: Row) => f.name || f.id;
const stamp = (f: Row) => toMs(f.updated_at || f.created_at) || 0;

export default function Board() {
  const families = useFamilies();
  const queue = useQueue(false);
  const { data: meta } = useMeta();
  const [search, setSearch] = useState("");
  const [pickup, setPickup] = useState("all");
  const [limit, setLimit] = useState(PAGE);
  const [selection, setSelection] = useState<Row | null>(null);
  const rows = (families.data || []).filter((f) => !f.legacy && !isDryRun(f) && !isExternal(f));
  const running = rows.filter((f) => !["final", "failed", "dropped", "rejected"].includes(f.status)).sort((a, b) => {
    const priority = (f: Row) => groupOf(f) === "running" ? 0 : groupOf(f) === "attention" ? 1 : 2;
    return priority(a) - priority(b) || stamp(b) - stamp(a);
  });
  const working = running.filter((f) => groupOf(f) === "running").length;
  const waiting: Row[] = [...(queue.data?.items || [])].filter((i) => !i.status || i.status === "queued").sort((a, b) => Number(a.position) - Number(b.position));
  const done = rows.filter((f) => f.status === "final").sort((a, b) => stamp(b) - stamp(a));
  const finished = done.filter((f) => String(familyName(f)).toLowerCase().includes(search.trim().toLowerCase()) &&
    (pickup === "all" || (pickup === "picked") === !!f.picked_by));
  const stopped = rows.filter((f) => ["failed", "dropped", "rejected"].includes(f.status)).length;
  const globalPaused = meta?.global_paused ?? queue.data?.global_paused;
  const intakePaused = queue.data?.intake_paused;
  const refresh = () => { void families.refetch(); void queue.refetch(); };

  return (
    <div className="mx-auto max-w-5xl">
      <div className="mb-8 flex flex-wrap items-end justify-between gap-4 border-b pb-6">
        <div>
          <p className="mb-2 text-xs font-semibold tracking-widest text-muted-foreground uppercase">TerminalBench</p>
          <h1 className="text-3xl font-semibold tracking-tight md:text-4xl">Pipeline</h1>
          <p className="mt-2 text-sm text-muted-foreground">What’s running, what’s next, and which finished tasks are available.</p>
        </div>
        <div className="inline-flex items-center gap-2 rounded-full border bg-card px-3 py-1.5 text-sm" role="status">
          {globalPaused ? <CirclePause className="size-4" aria-hidden /> : <Play className="size-3.5" aria-hidden />}
          {globalPaused == null ? "Checking status…" : globalPaused ? "Pipeline paused" : "Pipeline enabled"}
        </div>
      </div>
      {families.error && <ErrorState error={families.error} onRetry={refresh} stale={!!families.data} what="tasks" />}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <Panel id="now" title="Now" summary={families.data && `${working} in progress · ${running.length - working} waiting or paused`}>
          {families.isPending ? <LoadingRows rows={3} /> : running.length ? <ul className="divide-y">
            {running.map((f) => {
              const group = groupOf(f);
              return <li key={f.id} className="flex min-w-0 items-start gap-3 px-4 py-3.5">
                {group === "running" ? <Play className="mt-1 size-3.5 shrink-0 text-muted-foreground" aria-hidden /> : <CirclePause className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />}
                <div className="min-w-0">
                  <TaskLink f={f} />
                  <p className="mt-0.5 text-xs text-muted-foreground">{group === "attention" ? attentionReason(f) : group === "paused" ? "Paused" : stageText(f.stage, f.status) || "In progress"}</p>
                </div>
              </li>;
            })}
          </ul> : families.data && <Empty>No work in progress.</Empty>}
        </Panel>
        <Panel id="next" title="Up next" summary={queue.data && `${waiting.length} queued${intakePaused ? " · Intake paused" : ""}`} action={<More to="/queue">Manage queue</More>}>
          {!!queue.error && <ErrorState error={queue.error} onRetry={refresh} stale={!!queue.data} what="the queue" />}
          {queue.isPending ? <LoadingRows rows={2} /> : waiting.length ? <ol className="divide-y">
            {waiting.slice(0, 5).map((i, n) => <li key={i.id} className="flex items-start gap-3 px-4 py-3.5">
              <span aria-hidden className="pt-0.5 text-xs tabular-nums text-muted-foreground">{n + 1}.</span>
              <div className="min-w-0"><p className="break-words text-sm font-medium">{i.title}</p>
                {i.licence_confirmed === false && <p className="mt-0.5 text-xs text-muted-foreground">Waiting for licence confirmation</p>}
              </div>
            </li>)}
          </ol> : queue.data && <Empty>No tasks queued.</Empty>}
          {waiting.length > 5 && <p className="border-t px-4 py-3 text-xs text-muted-foreground">{waiting.length - 5} more in the queue</p>}
        </Panel>
      </div>
      <div className="mt-8">
        <Panel id="done" title="Done" summary={families.data && `${done.length} finished · ${done.filter((f) => !!f.picked_by).length} picked`} action={<More to="/families">All tasks{stopped > 0 ? ` (${stopped} stopped)` : ""}</More>}>
          <div className="flex flex-wrap gap-2 border-b px-4 py-3">
            <Input type="search" value={search} onChange={(e) => { setSearch(e.target.value); setLimit(PAGE); }} placeholder="Find a finished task" aria-label="Search finished tasks" className="w-full sm:w-64" />
            <select aria-label="Pickup status" value={pickup} onChange={(e) => { setPickup(e.target.value); setLimit(PAGE); }} className="h-9 max-w-full rounded-md border bg-background px-3 text-sm">
              <option value="all">All finished</option><option value="available">Available</option><option value="picked">Picked</option>
            </select>
          </div>
          {families.isPending ? <LoadingRows rows={3} /> : finished.length ? <ul className="divide-y">
            {finished.slice(0, limit).map((f) => <li key={f.id} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3.5">
              <div className="min-w-0 flex-1 basis-52">
                <TaskLink f={f} />
                <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                  <TierBadge tier={f.tier} />
                  {f.picked_by ? <span className="inline-flex max-w-full items-start gap-1"><UserRound className="mt-0.5 size-3.5 shrink-0" aria-hidden /><span className="break-all">Picked by {f.picked_by}{f.picked_at ? ` · ${fmtTime(f.picked_at)}` : ""}</span></span>
                    : <span className="inline-flex items-center gap-1"><Check className="size-3.5" aria-hidden />Available</span>}
                </div>
              </div>
              <Button size="sm" variant={f.picked_by ? "ghost" : "outline"} aria-label={`${f.picked_by ? "Release" : "Pick"} ${familyName(f)}`} onClick={() => setSelection(f)}>{f.picked_by ? "Release" : "Pick task"}</Button>
            </li>)}
          </ul> : families.data && <Empty>{done.length ? "No finished tasks match." : "No finished tasks yet."}</Empty>}
          {finished.length > limit && <div className="border-t px-4 py-3"><Button variant="ghost" size="sm" onClick={() => setLimit(limit + PAGE)}>Show more finished tasks</Button></div>}
        </Panel>
      </div>
      <p className="mt-6 flex items-center gap-2 text-xs text-muted-foreground"><Clock3 className="size-3.5 shrink-0" aria-hidden /> For build logs, model results and task history, use MCP or open a task.</p>
      {selection && <PickDialog key={`${selection.id}:${selection.pick_id || "new"}`} task={selection} close={() => setSelection(null)} />}
    </div>
  );
}

function Panel({ id, title, summary, action, children }: { id: string; title: string; summary?: string; action?: ReactNode; children: ReactNode }) {
  return <section aria-labelledby={`${id}-heading`} className="min-w-0 overflow-hidden rounded-xl border bg-card">
    <header className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-4">
      <div><h2 id={`${id}-heading`} className="font-semibold tracking-tight">{title}</h2>{summary && <p className="mt-0.5 text-xs text-muted-foreground">{summary}</p>}</div>
      {action}
    </header>
    {children}
  </section>;
}

function TaskLink({ f }: { f: Row }) {
  return <Link to={familyLink(f.id)} className="break-words text-sm font-medium underline-offset-4 hover:underline">{familyName(f)}</Link>;
}

function More({ to, children }: { to: string; children: ReactNode }) {
  return <Link to={to} className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground">{children}<ArrowRight className="size-3.5" aria-hidden /></Link>;
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="flex items-center gap-2 px-4 py-5 text-sm text-muted-foreground"><Inbox className="size-4" aria-hidden />{children}</p>;
}

function PickDialog({ task, close }: { task: Row; close: () => void }) {
  const release = !!task.picked_by;
  const [name, setName] = useState(() => { try { return localStorage.getItem(NAME_KEY) || ""; } catch { return ""; } });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true); setError("");
    try {
      await api.post(`/api/families/${enc(task.id)}/pick${release ? "/release" : ""}`, { picked_by: name.trim(), ...(release ? { pick_id: task.pick_id } : {}) });
      try { localStorage.setItem(NAME_KEY, name.trim()); } catch { /* optional convenience */ }
      close();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
      void queryClient.invalidateQueries({ queryKey: keys.families });
      void queryClient.invalidateQueries({ queryKey: keys.family(task.id) });
    }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) close(); }}>
    <DialogContent>
      <DialogTitle>{release ? "Release task" : "Pick task"}</DialogTitle>
      <DialogDescription className="break-words">{familyName(task)} stays in Done. {release ? "Enter the original picker’s display name to make it available again." : "Your display name and pickup time will be visible to the team."}</DialogDescription>
      <form className="grid gap-3" onSubmit={submit}>
        <label htmlFor="picker-name" className="text-sm font-medium">Display name</label>
        <Input id="picker-name" maxLength={80} required value={name} onChange={(e) => setName(e.target.value)} disabled={busy} />
        {error && <p role="alert" className="text-sm text-danger">{error}</p>}
        <Button type="submit" className="justify-self-end" disabled={!name.trim() || busy}>{release ? "Release task" : "Pick task"}</Button>
      </form>
    </DialogContent>
  </Dialog>;
}
