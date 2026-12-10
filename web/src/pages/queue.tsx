import { FormEvent, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { ArrowDown, ArrowUp, ListOrdered, Minus, Play, Plus, RotateCcw, ShieldAlert, Trash2 } from "lucide-react";
import { api, enc, errorText, familyLink, fmtTime, notAvailable, relTime, Row } from "@/lib/api";
import { stageText, tierLabel } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { act, keys, queryClient, useMeta, useQueue } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input, Switch, Textarea } from "@/components/ui/basic";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogTitle,
  Select,
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
  SheetTrigger,
  Tip,
} from "@/components/ui/overlay";
import { ConfirmButton, Details, EmptyState, ErrorState, LoadingRows, NotAvailable, PageHeader, SectionTitle } from "@/components/common";
import { Markdown } from "@/components/markdown";

const MAX_SLOTS = 5;
const isQueued = (x: Row) => !x.status || x.status === "queued";
const hasLicenceFlag = (x: Row) => "licence_confirmed" in x;
const needsLicence = (x: Row) => (hasLicenceFlag(x) ? !x.licence_confirmed : /^\s*LICENCE CHECK PENDING/i.test(String(x.notes || "")));
const isRework = (x: Row) => x.kind === "rework";
/** Queue items of kind rework carry `rework` {attempt, realm_task_id, submitted_version, version, points, qc_findings, notes}. */
const reworkOf = (x: Row): Row => (x.rework && typeof x.rework === "object" ? x.rework : {});
const reworkAttempt = (x: Row) => reworkOf(x).attempt ?? x.attempt ?? null;
/** A rework item sends an existing task back for a new draft after Micro1's review. */
function ReworkTag({ x }: { x: Row }) {
  if (!isRework(x)) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Badge tone="warning">
        <RotateCcw /> Rework
      </Badge>
      {reworkAttempt(x) != null && <span className="text-[13px] text-muted-foreground">after Micro1 attempt {reworkAttempt(x)}</span>}
      {(x.version ?? reworkOf(x).version) != null && <span className="text-[13px] text-muted-foreground">continues from Draft {x.version ?? reworkOf(x).version}</span>}
      {Array.isArray(reworkOf(x).points) && (
        <span className="text-[13px] text-muted-foreground">
          {reworkOf(x).points.length} {reworkOf(x).points.length === 1 ? "point" : "points"}
          {Array.isArray(reworkOf(x).qc_findings) && reworkOf(x).qc_findings.length ? ` and ${reworkOf(x).qc_findings.length} Realm ${reworkOf(x).qc_findings.length === 1 ? "finding" : "findings"}` : ""} to fix
        </span>
      )}
      {x.family_id && (
        <Link to={familyLink(x.family_id, "micro1")} className="text-[13px] text-primary hover:underline">
          Open task
        </Link>
      )}
    </span>
  );
}
const urlsOf = (x: Row): string[] => (Array.isArray(x.dataset_urls) ? x.dataset_urls.map(String) : typeof x.dataset_urls === "string" ? x.dataset_urls.split(/\s+/).filter(Boolean) : []);

// ---------------------------------------------------------------- optimistic helpers
type QueueData = Row & { items: Row[] };
async function optimistic(update: (d: QueueData) => QueueData, run: () => Promise<unknown>, msg: { loading?: string; success: string }) {
  await queryClient.cancelQueries({ queryKey: keys.queueAll });
  const snapshot = queryClient.getQueriesData<QueueData>({ queryKey: keys.queueAll });
  queryClient.setQueriesData<QueueData>({ queryKey: keys.queueAll }, (d) => (d && Array.isArray(d.items) ? update(d) : d));
  try {
    await run();
    toast.success(msg.success);
  } catch (e) {
    for (const [k, v] of snapshot) queryClient.setQueryData(k, v);
    toast.error(`${errorText(e)} Nothing was changed.`);
  } finally {
    queryClient.invalidateQueries({ queryKey: keys.queueAll });
  }
}

function swap(a: Row, b: Row, title: string) {
  return optimistic(
    (d) => ({ ...d, items: d.items.map((x) => (x.id === a.id ? { ...x, position: b.position } : x.id === b.id ? { ...x, position: a.position } : x)) }),
    () => api.post(`/api/queue/${enc(String(a.id))}/move`, { position: Number(b.position) }),
    { success: `Moved “${title}”` },
  );
}

// ---------------------------------------------------------------- page
/** limitfb: the manual "pause new starts" switch (settings queue_intake_paused). Separate from the global pause. */
function IntakeToggle({ paused }: { paused: boolean }) {
  return (
    <ConfirmButton
      variant={paused ? "default" : "outline"}
      title={paused ? "Let new tasks start again?" : "Pause new starts?"}
      confirmLabel={paused ? "Allow new starts" : "Pause new starts"}
      body={
        paused ? (
          <p>The next waiting idea starts as soon as a slot is free (and the pipeline isn't paused or Claude-limited).</p>
        ) : (
          <p>Nothing new starts from Up next until you turn this off. Running tasks keep going. This is not the global pause, which stops running work.</p>
        )
      }
      onConfirm={() =>
        act(() => api.post("/api/queue/intake", { paused: !paused }), {
          loading: paused ? "Allowing new starts…" : "Pausing new starts…",
          success: paused ? "New tasks can start again" : "New tasks paused",
          invalidate: [keys.meta, keys.queueAll],
        })
      }
    >
      {paused ? <Play /> : <Minus />} {paused ? "Resume new starts…" : "Pause new starts…"}
    </ConfirmButton>
  );
}

export default function Queue() {
  const [params, setParams] = useSearchParams();
  const showHistory = params.get("history") === "1";
  const q = useQueue(showHistory);
  const { data: meta } = useMeta();
  const now = useNow(30000);
  const data = q.data;
  const all: Row[] = data?.items || [];
  const queued = all.filter(isQueued).sort((a, b) => Number(a.position) - Number(b.position));
  const history = all.filter((x) => !isQueued(x)).sort((a, b) => String(b.started_at || b.created_at || "").localeCompare(String(a.started_at || a.created_at || "")));
  const active: Row[] = data?.active || [];
  const maxActive = Number(data?.max_active ?? meta?.max_active_families ?? 1);
  const paused = !!(data?.global_paused ?? meta?.global_paused);
  const anyLicence = queued.some(needsLicence);

  return (
    <div>
      <PageHeader
        title="Up next"
        description="Task ideas wait here in order. When a running task finishes, the next one starts by itself."
        actions={
          <div className="flex flex-wrap items-center gap-3">
            <IntakeToggle paused={!!(data?.intake_paused ?? meta?.intake_paused)} />
            <AddIdea />
          </div>
        }
      />
      {!!(data?.intake_paused ?? meta?.intake_paused) && (
        <p role="status" className="mb-6 rounded-xl bg-warning-soft px-4 py-3 text-sm">
          <b className="font-medium">New tasks paused.</b>{" "}
          <span className="text-muted-foreground">Nothing new starts from this list until you turn new starts back on. Running tasks keep going.</span>
        </p>
      )}
      {!!data?.claude_limited && (
        <p role="status" className="mb-6 rounded-xl bg-warning-soft px-4 py-3 text-sm">
          <b className="font-medium">Claude limit reached.</b> <span className="text-muted-foreground">Nothing new starts until Claude is available again.</span>
        </p>
      )}
      {q.isLoading ? (
        <LoadingRows rows={6} />
      ) : notAvailable(q.error) && !data ? (
        <NotAvailable what="Up next" onRetry={() => q.refetch()} />
      ) : q.error && !data ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} what="Up next" />
      ) : (
        <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,1fr)_18rem]">
          <div className="grid min-w-0 gap-8">
            {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale what="Up next" /> : null}
            <section aria-labelledby="run-h">
              <SectionTitle count={active.length}>
                <span id="run-h">Running now</span>
              </SectionTitle>
              <div className="grid gap-2 sm:grid-cols-2">
                {active.map((f) => (
                  <Link key={f.family_id} to={familyLink(f.family_id)} className="rounded-xl border bg-card px-4 py-3 transition-colors hover:bg-muted/50">
                    <p className="truncate font-medium">{f.name || f.family_id}</p>
                    <p className="truncate text-[13px] text-muted-foreground">{stageText(f.stage, f.status)}</p>
                  </Link>
                ))}
                {Array.from({ length: Math.max(0, maxActive - active.length) }, (_, i) => (
                  <div key={i} className="flex min-h-16 items-center justify-center rounded-xl border border-dashed text-[13px] text-subtle">
                    {paused ? "Free slot (everything is paused)" : "Free slot"}
                  </div>
                ))}
              </div>
            </section>

            <section aria-labelledby="wait-h">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                <SectionTitle count={queued.length} className="mb-0">
                  <span id="wait-h">Waiting</span>
                </SectionTitle>
                <label className="inline-flex items-center gap-2 text-[13px] text-muted-foreground">
                  <Switch
                    checked={showHistory}
                    onCheckedChange={(v) => {
                      const p = new URLSearchParams(params);
                      if (v) p.set("history", "1");
                      else p.delete("history");
                      setParams(p, { replace: true });
                    }}
                  />
                  Show started and removed
                </label>
              </div>
              {anyLicence && (
                <p className="mb-3 flex items-start gap-2 rounded-lg bg-warning-soft px-4 py-3 text-sm">
                  <ShieldAlert className="mt-0.5 size-4 shrink-0 text-warning" />
                  <span>
                    Ideas marked <b className="font-medium">Needs licence check</b> are skipped when choosing what starts next. Check the data licence, then confirm it on the item.
                  </span>
                </p>
              )}
              {queued.length ? (
                <Card className="divide-y">
                  <ol aria-label="Waiting ideas in start order" className="divide-y">
                    {queued.map((x, i) => (
                      <QueueItem key={x.id} x={x} index={i} prev={queued[i - 1]} next={queued[i + 1]} paused={paused} now={now} />
                    ))}
                  </ol>
                </Card>
              ) : (
                <EmptyState title="Nothing is waiting" icon={<ListOrdered />}>
                  Add an idea yourself, or approve one from{" "}
                  <Link to="/research" className="text-primary hover:underline">
                    Research
                  </Link>
                  .
                </EmptyState>
              )}
            </section>

            {showHistory && (
              <section aria-labelledby="hist-h">
                <SectionTitle count={history.length}>
                  <span id="hist-h">Started and removed</span>
                </SectionTitle>
                {history.length ? (
                  <Card className="divide-y">
                    {history.map((x) => (
                      <div key={x.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-sm">
                        <Badge tone={x.status === "started" ? "success" : "neutral"}>{x.status === "started" ? "Started" : x.status === "removed" ? "Removed" : x.status}</Badge>
                        <span className="min-w-0 flex-1 truncate">{x.title || (isRework(x) ? `Rework: ${x.family_id}` : "")}</span>
                        {isRework(x) && (
                          <Badge tone="warning">
                            <RotateCcw /> Rework{reworkAttempt(x) != null ? ` · attempt ${reworkAttempt(x)}` : ""}
                          </Badge>
                        )}
                        {x.family_id && (
                          <Link to={familyLink(x.family_id)} className="text-[13px] text-primary hover:underline">
                            Open task
                          </Link>
                        )}
                        <span className="text-[13px] text-subtle" title={fmtTime(x.started_at || x.created_at)}>
                          {relTime(x.started_at || x.created_at, now)}
                        </span>
                      </div>
                    ))}
                  </Card>
                ) : (
                  <p className="text-sm text-muted-foreground">Nothing has been started or removed yet.</p>
                )}
              </section>
            )}
          </div>
          <aside className="grid gap-6">
            <SlotsControl current={maxActive} running={active.length} />
          </aside>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- one waiting idea
function QueueItem({ x, index, prev, next, paused, now }: { x: Row; index: number; prev?: Row; next?: Row; paused: boolean; now: number }) {
  const title = x.title || (isRework(x) ? `Rework: ${x.family_name || x.family_id || "a task"}` : `Idea ${x.id}`);
  const [licenceAsk, setLicenceAsk] = useState<boolean | null>(null);
  const licence = needsLicence(x);
  const setLicence = (confirmed: boolean) =>
    optimistic(
      (d) => ({ ...d, items: d.items.map((y) => (y.id === x.id ? { ...y, licence_confirmed: confirmed } : y)) }),
      () => api.post(`/api/queue/${enc(String(x.id))}/licence`, { confirmed }),
      { success: confirmed ? `Licence confirmed for “${title}”` : `“${title}” will be skipped until its licence is confirmed` },
    );
  return (
    <li className="grid gap-3 px-4 py-4">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-3">
        <span className="mt-0.5 w-5 shrink-0 text-right text-sm text-subtle tabular-nums" aria-label={`Number ${index + 1}`}>
          {index + 1}
        </span>
        <div className="min-w-0 flex-1 basis-60">
          <p className="font-medium">{title}</p>
          {isRework(x) && (
            <p className="mt-1">
              <ReworkTag x={x} />
            </p>
          )}
          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[13px] text-muted-foreground">
            {x.domain && (
              <>
                <span>{x.domain}</span>
                <span>·</span>
              </>
            )}
            <span>{isRework(x) ? "Continues the same task with a new draft" : `Aiming for ${tierLabel(x.target_tier)}`}</span>
            {String(x.source || "").startsWith("research:") && (
              <>
                <span>·</span>
                <Link to={`/research/${enc(String(x.source).slice(9))}`} className="hover:text-foreground hover:underline">
                  From research
                </Link>
              </>
            )}
            {x.created_at && (
              <>
                <span>·</span>
                <span title={fmtTime(x.created_at)}>added {relTime(x.created_at, now)}</span>
              </>
            )}
          </p>
          {licence && (
            <p className="mt-1.5">
              <Badge tone="warning">
                <ShieldAlert /> Needs licence check
              </Badge>
            </p>
          )}
        </div>
        <div className="flex items-center gap-1">
          <Tip content="Move up">
            <Button variant="ghost" size="icon-sm" disabled={!prev} aria-label={`Move “${title}” up`} onClick={() => prev && swap(x, prev, title)}>
              <ArrowUp />
            </Button>
          </Tip>
          <Tip content="Move down">
            <Button variant="ghost" size="icon-sm" disabled={!next} aria-label={`Move “${title}” down`} onClick={() => next && swap(x, next, title)}>
              <ArrowDown />
            </Button>
          </Tip>
          <ConfirmButton
            variant="ghost"
            size="sm"
            ariaLabel={`Start “${title}” now`}
            title="Start this idea now?"
            confirmLabel="Start now"
            body={
              <>
                <p>
                  <b className="text-foreground">{title}</b> {isRework(x) ? "continues its task with a new draft" : "becomes a task"} straight away, ahead of the others, even if every slot is in use. It spends BetterRate budget and Claude usage once it
                  runs.
                </p>
                {paused && <p className="text-warning">Everything is paused, so the server will refuse this until you resume.</p>}
                {licence && <p className="text-warning">Its data licence hasn't been confirmed yet.</p>}
              </>
            }
            onConfirm={() => act(() => api.post(`/api/queue/${enc(String(x.id))}/start-now`), { loading: "Starting…", success: `Started “${title}”`, invalidate: [keys.queueAll, keys.families] })}
          >
            <Play /> Start now
          </ConfirmButton>
          <ConfirmButton
            variant="ghost"
            size="icon-sm"
            destructive
            ariaLabel={`Remove “${title}”`}
            title="Remove this idea?"
            confirmLabel="Remove"
            body={<p>{title} is taken out of Up next and won't start. You can still see it under “Show started and removed”.</p>}
            onConfirm={() =>
              optimistic((d) => ({ ...d, items: d.items.filter((y) => y.id !== x.id) }), () => api.post(`/api/queue/${enc(String(x.id))}/remove`), { success: `Removed “${title}”` })
            }
          >
            <Trash2 />
          </ConfirmButton>
        </div>
      </div>
      <div className="grid gap-2 sm:pl-9">
        {hasLicenceFlag(x) && (
          <div className="grid gap-1">
            <label className="inline-flex items-center gap-2 justify-self-start text-[13px] whitespace-nowrap">
              <Switch checked={!!x.licence_confirmed} onCheckedChange={(v) => setLicenceAsk(v)} aria-label={`Licence confirmed for “${title}”`} />
              Licence confirmed
            </label>
            {x.licence && <p className="pl-11 text-[13px] text-muted-foreground wrap-anywhere">{x.licence}</p>}
          </div>
        )}
        {(x.brief || x.notes || urlsOf(x).length > 0 || (x.licence && !hasLicenceFlag(x))) && (
          <Details label="Brief and data">
            <div className="grid gap-3 text-sm">
              {x.brief && (
                <div className="max-h-[50vh] overflow-auto rounded-lg bg-muted/50 px-4 py-3">
                  <Markdown text={x.brief} className="text-muted-foreground" />
                </div>
              )}
              {x.licence && !hasLicenceFlag(x) && <p className="wrap-anywhere"><span className="text-muted-foreground">Licence: </span>{x.licence}</p>}
              {urlsOf(x).map((u) => (
                <a key={u} href={u} target="_blank" rel="noopener noreferrer" className="block min-w-0 truncate font-mono text-xs text-primary hover:underline" title={u}>
                  {u}
                </a>
              ))}
              {x.notes && <Markdown text={x.notes} className="text-muted-foreground" />}
            </div>
          </Details>
        )}
      </div>
      <AlertDialog open={licenceAsk != null} onOpenChange={(o) => !o && setLicenceAsk(null)}>
        <AlertDialogContent>
          <AlertDialogTitle>{licenceAsk ? "Confirm the licence?" : "Mark the licence as unchecked?"}</AlertDialogTitle>
          <AlertDialogDescription>
            {licenceAsk ? (
              <>
                <p>Confirm only if you checked that the data for “{title}” may be used{x.licence ? ` (${x.licence})` : ""}.</p>
                <p>Once confirmed, it can start when its turn comes.</p>
              </>
            ) : (
              <p>“{title}” will be skipped when choosing what starts next, until the licence is confirmed again.</p>
            )}
          </AlertDialogDescription>
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => licenceAsk != null && setLicence(licenceAsk)}>{licenceAsk ? "Confirm licence" : "Mark unchecked"}</AlertDialogAction>
          </div>
        </AlertDialogContent>
      </AlertDialog>
    </li>
  );
}

// ---------------------------------------------------------------- how many at once
function SlotsControl({ current, running }: { current: number; running: number }) {
  const [draft, setDraft] = useState<number | null>(null);
  const value = draft ?? current;
  const clamp = (n: number) => Math.max(1, Math.min(MAX_SLOTS, n));
  return (
    <Card>
      <CardHeader>
        <CardTitle>Tasks at once</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">How many tasks run at the same time.</p>
      </CardHeader>
      <CardContent className="grid gap-3">
        <div className="flex items-center gap-2">
          <div className="inline-flex items-center rounded-md border" role="group" aria-label="Tasks at once">
            <Button variant="ghost" size="icon-sm" aria-label="Fewer" disabled={value <= 1} onClick={() => setDraft(clamp(value - 1))}>
              <Minus />
            </Button>
            <output className="w-8 text-center font-semibold tabular-nums" aria-live="polite">
              {value}
            </output>
            <Button variant="ghost" size="icon-sm" aria-label="More" disabled={value >= MAX_SLOTS} onClick={() => setDraft(clamp(value + 1))}>
              <Plus />
            </Button>
          </div>
          {value !== current && (
            <ConfirmButton
              variant="default"
              size="sm"
              title={`Run up to ${value} ${value === 1 ? "task" : "tasks"} at once?`}
              confirmLabel="Apply"
              body={
                value > current ? (
                  <p>Up to {value - current} more waiting {value - current === 1 ? "idea" : "ideas"} can start as soon as the pipeline is running. Each spends BetterRate budget and Claude usage.</p>
                ) : (
                  <p>No new task starts until fewer than {value} are running.{running > value ? ` The ${running} running now keep going.` : ""}</p>
                )
              }
              onConfirm={async () => {
                const r = await act(() => api.post("/api/settings/max-active", { value }), { loading: "Saving…", success: `Up to ${value} at once`, invalidate: [keys.queueAll, keys.meta] });
                if (r.ok) setDraft(null);
              }}
            >
              Apply…
            </ConfirmButton>
          )}
        </div>
        <p className="text-[13px] text-muted-foreground">{running} running now.</p>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- add an idea
function AddIdea() {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [tier, setTier] = useState("HARD");
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const fd = new FormData(form);
    const s = (k: string) => String(fd.get(k) || "").trim();
    const urls = s("dataset_urls").split(/\r?\n/).map((u) => u.trim()).filter(Boolean);
    const body: Row = { title: s("title"), domain: s("domain"), target_tier: tier, brief: s("brief"), source: "dashboard" };
    if (s("notes")) body.notes = s("notes");
    if (s("licence")) body.licence = s("licence");
    if (urls.length) body.dataset_urls = urls;
    setBusy(true);
    const r = await act(() => api.post("/api/queue", body), { loading: "Adding…", success: `Added “${body.title}” to the end of Up next`, invalidate: [keys.queueAll] });
    setBusy(false);
    if (r.ok) {
      form.reset();
      setOpen(false);
    }
  };
  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>
        <Button>
          <Plus /> Add an idea
        </Button>
      </SheetTrigger>
      <SheetContent aria-describedby="add-desc" className="max-w-lg">
        <div className="pr-8">
          <SheetTitle>Add an idea</SheetTitle>
          <SheetDescription id="add-desc">
            It goes to the end of Up next. To get ideas from papers or datasets, use{" "}
            <Link to="/research" className="text-primary hover:underline" onClick={() => setOpen(false)}>
              Research
            </Link>
            .
          </SheetDescription>
        </div>
        <form className="grid gap-4" onSubmit={submit}>
          <Field label="Title" htmlFor="q-title">
            <Input id="q-title" name="title" required placeholder="e.g. Rebuild grid frequency events from sensor logs" />
          </Field>
          <Field label="Topic" htmlFor="q-domain">
            <Input id="q-domain" name="domain" required placeholder="e.g. power systems" />
          </Field>
          <Field label="Aim for" htmlFor="q-tier">
            <Select
              id="q-tier"
              value={tier}
              onValueChange={setTier}
              label="Target difficulty"
              className="w-full"
              options={[
                { value: "HARD", label: "Hard" },
                { value: "MEDIUM", label: "Medium" },
                { value: "EASY", label: "Easy" },
              ]}
            />
          </Field>
          <Field label="Brief" htmlFor="q-brief" hint="The scenario, what makes it hard, what the result should be, and anything to avoid.">
            <Textarea id="q-brief" name="brief" required rows={7} />
          </Field>
          <Field label="Dataset links (optional)" htmlFor="q-urls" hint="One per line.">
            <Textarea id="q-urls" name="dataset_urls" rows={2} className="font-mono text-xs" spellCheck={false} />
          </Field>
          <Field label="Data licence (optional)" htmlFor="q-lic">
            <Input id="q-lic" name="licence" placeholder="e.g. CC BY 4.0" />
          </Field>
          <Field label="Notes (optional)" htmlFor="q-notes">
            <Textarea id="q-notes" name="notes" rows={2} />
          </Field>
          <div className={cn("flex justify-end gap-2")}>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy}>
              {busy ? "Adding…" : "Add to Up next"}
            </Button>
          </div>
        </form>
      </SheetContent>
    </Sheet>
  );
}
