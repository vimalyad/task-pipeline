import { DragEvent, FormEvent, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ChevronLeft, ChevronRight, LoaderCircle, Plus, ShieldAlert, Telescope, Upload, X } from "lucide-react";
import { api, ApiError, enc, familyLink, fmtBytes, fmtTime, parseJson, plural, relTime, Row, usd } from "@/lib/api";
import { tierLabel, VERDICT } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { act, keys, useResearch, useResearchOne } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input, Textarea } from "@/components/ui/basic";
import { Sheet, SheetContent, SheetDescription, SheetTitle, SheetTrigger } from "@/components/ui/overlay";
import { ConfirmButton, Details, EmptyState, ErrorState, Facts, LoadingRows, PageHeader, SectionTitle } from "@/components/common";
import { Markdown } from "@/components/markdown";

const ACCEPT = ".pdf,.zip,.md,.txt,.csv,.json";
const EXT_OK = /\.(pdf|zip|md|txt|csv|json)$/i;
const researchLink = (id: string) => `/research/${enc(id)}`;
const asList = (v: any): any[] => (Array.isArray(v) ? v : v == null || v === "" ? [] : [v]);
const asText = (v: any) => (typeof v === "string" ? v : v == null ? "" : JSON.stringify(v));

function Verdict({ v }: { v?: string }) {
  const d = VERDICT[String(v || "")];
  return d ? <Badge tone={d.tone}>{d.label}</Badge> : <span className="text-subtle">—</span>;
}

export default function Research() {
  const { id } = useParams();
  return id ? <RequestDetail key={id} id={id} /> : <ResearchHome />;
}

// ---------------------------------------------------------------- list
function ResearchHome() {
  const q = useResearch();
  const now = useNow(30000);
  const reqs: Row[] = q.data?.requests || [];
  const settings: Row = q.data?.settings || {};
  const [starting, setStarting] = useState(false);
  const queued = reqs.filter((r) => r.status === "queued");
  const active = reqs.filter((r) => r.status === "scouting").length;
  const batch = Math.min(10, queued.length);
  async function runNext() {
    if (starting || active || !batch) return;
    setStarting(true);
    try {
      const first = queued[queued.length - 1].id;
      await act(() => api.post(`/api/research/run-next?first=${enc(String(first))}`, {}), {
        loading: "Starting reviews…", success: `Started ${plural(batch, "review")}.`, invalidate: [keys.research],
      });
      await q.refetch();
    } finally {
      setStarting(false);
    }
  }
  return (
    <div>
      <PageHeader
        title="Research"
        description="Send papers, datasets or notes. A research review reads them and suggests task ideas that fit the Micro1 rules. You decide which ideas go to Up next."
        actions={<NewRequest maxSources={Number(settings.max_sources || 10)} maxMb={Number(settings.max_source_mb || 50)} disabled={settings.enabled === false} />}
      />
      {(queued.length > 0 || active > 0) && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4">
          <div aria-live="polite">
            <p className="font-medium tabular-nums">{queued.length} queued · {active} reviewing</p>
            <p className="text-sm text-muted-foreground">
              {active ? "Wait for this batch to finish before starting another." : "Oldest requests run first. Each batch starts only when you click."}
            </p>
          </div>
          {batch > 0 && <Button onClick={runNext} disabled={starting || active > 0 || settings.enabled === false || (q.data?.global_paused && settings.run_while_paused === false)}>
            {starting ? "Starting…" : `Run next ${batch}`}
          </Button>}
        </div>
      )}
      {settings.enabled === false && <p className="mb-4 rounded-lg bg-muted px-4 py-3 text-sm">Research reviews are turned off in the pipeline settings.</p>}
      {q.data?.global_paused && settings.enabled !== false && (
        <p className="mb-4 rounded-lg bg-muted px-4 py-3 text-sm text-muted-foreground">
          {settings.run_while_paused === false
            ? "Everything is paused and research reviews are set not to run while paused, so new requests wait until you resume."
            : "Everything is paused, but research reviews still run: they only read and suggest, and use the Claude subscription first."}
        </p>
      )}
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale={!!q.data} what="research requests" /> : null}
      {q.isLoading ? (
        <LoadingRows rows={5} />
      ) : reqs.length ? (
        <Card className="divide-y">
          {reqs.map((r) => (
            <RequestRow key={r.id} r={r} now={now} />
          ))}
        </Card>
      ) : (
        <EmptyState title="No research yet" icon={<Telescope />}>
          Send a paper, a dataset or some notes with “New request”. Ideas from the review appear here.
        </EmptyState>
      )}
    </div>
  );
}

function RequestState({ status, revising }: { status?: string; revising?: number }) {
  if (status === "queued") return <Badge tone="neutral">Queued</Badge>;
  if (status === "scouting")
    return (
      <Badge tone="primary">
        <LoaderCircle className="animate-spin" /> Reviewing
      </Badge>
    );
  if (status === "error") return <Badge tone="danger">Review failed</Badge>;
  if (revising)
    return (
      <Badge tone="primary">
        <LoaderCircle className="animate-spin" /> Revising {revising}
      </Badge>
    );
  return <Badge tone="neutral">Ready</Badge>;
}

function RequestRow({ r, now }: { r: Row; now: number }) {
  const open = Number(r.open || 0);
  return (
    <Link to={researchLink(r.id)} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-3.5 transition-colors hover:bg-muted/50">
      <span className="min-w-0">
        <span className="block truncate font-medium">{r.title}</span>
        <span className="block truncate text-[13px] text-muted-foreground">
          {[
            plural(Number(r.proposals || 0), "idea"),
            open ? `${open} to decide` : null,
            Number(r.approved) ? `${r.approved} added to Up next` : null,
            plural(Number(r.n_sources || 0), "source"),
            relTime(r.created_at, now),
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
        {r.status === "error" && r.error && <span className="block truncate text-[13px] text-danger">{r.error}</span>}
      </span>
      <span className="flex items-center gap-2">
        {Number(r.n_injection_notes) > 0 && (
          <Badge tone="warning" title="The sources contained text aimed at an AI; the review ignored it">
            <ShieldAlert /> Suspicious text
          </Badge>
        )}
        {open > 0 && <Badge tone="warning">{open} to decide</Badge>}
        <RequestState status={r.status} revising={Number(r.revising || 0)} />
      </span>
    </Link>
  );
}

// ---------------------------------------------------------------- new request
function NewRequest({ maxSources, maxMb, disabled }: { maxSources: number; maxMb: number; disabled: boolean }) {
  const nav = useNavigate();
  const [open, setOpen] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [urlCount, setUrlCount] = useState(0);
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const add = (list: FileList | null) => {
    if (!list) return;
    const next = [...files];
    const bad: string[] = [];
    for (const f of Array.from(list)) {
      if (!EXT_OK.test(f.name)) bad.push(`${f.name} (type not accepted)`);
      else if (f.size > maxMb * 1024 * 1024) bad.push(`${f.name} (over ${maxMb} MB)`);
      else if (!next.some((x) => x.name === f.name && x.size === f.size)) next.push(f);
    }
    setFiles(next);
    setErr(bad.length ? `Not added: ${bad.join(", ")}. Use PDF, ZIP, MD, TXT, CSV or JSON, up to ${maxMb} MB each.` : "");
  };
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const fd = new FormData(form);
    const urls = String(fd.get("urls") || "").split(/\r?\n/).map((u) => u.trim()).filter(Boolean);
    if (!urls.length && !files.length) return setErr("Add at least one link or file.");
    if (urls.length + files.length > maxSources) return setErr(`That's ${urls.length + files.length} sources; the limit is ${maxSources} per request. Remove some and try again.`);
    fd.set("urls", urls.join("\n"));
    fd.delete("files");
    files.forEach((f) => fd.append("files", f, f.name));
    setBusy(true);
    setErr("");
    const r = await act(() => api.form("/api/research", fd), { loading: "Uploading…", success: "Queued. Start the next batch from Research.", invalidate: [keys.research] });
    setBusy(false);
    if (r.ok) {
      form.reset();
      setFiles([]);
      setUrlCount(0);
      setOpen(false);
      nav(researchLink(String((r.data as Row).id)));
    } else if (r.error instanceof ApiError && r.error.status === 400) setErr(r.error.message);
  };
  const total = urlCount + files.length;
  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>
        <Button disabled={disabled}>
          <Plus /> New request
        </Button>
      </SheetTrigger>
      <SheetContent className="max-w-lg" aria-describedby="nr-desc">
        <div className="pr-8">
          <SheetTitle>New research request</SheetTitle>
          <SheetDescription id="nr-desc">The review reads every source and suggests task ideas, or explains why there are none.</SheetDescription>
        </div>
        <form className="grid gap-4" onSubmit={submit}>
          <Field label="Title" htmlFor="r-title">
            <Input id="r-title" name="title" required placeholder="e.g. LSM tree compaction study" />
          </Field>
          <Field label="Notes (optional)" htmlFor="r-notes" hint="What interests you, and what to avoid.">
            <Textarea id="r-notes" name="notes" rows={3} />
          </Field>
          <Field label="Links" htmlFor="r-urls" hint="One per line. arXiv pages are fetched as the PDF. Google Drive links work only when shared with “anyone with the link”.">
            <Textarea
              id="r-urls"
              name="urls"
              rows={4}
              spellCheck={false}
              className="font-mono text-xs"
              placeholder="https://arxiv.org/abs/…"
              onChange={(e) => setUrlCount(e.target.value.split(/\r?\n/).filter((u) => u.trim()).length)}
            />
          </Field>
          <div className="grid gap-1.5">
            <span id="r-files" className="text-[13px] font-medium">
              Files
            </span>
            <div
              onDragEnter={(e) => {
                e.preventDefault();
                setDrag(true);
              }}
              onDragOver={(e) => e.preventDefault()}
              onDragLeave={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node)) setDrag(false);
              }}
              onDrop={(e: DragEvent<HTMLDivElement>) => {
                e.preventDefault();
                setDrag(false);
                add(e.dataTransfer.files);
              }}
              className={cn("grid justify-items-center gap-2 rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground transition-colors", drag && "border-primary bg-primary-soft")}
            >
              <Upload className="size-5" />
              <span>Drop files here, or</span>
              <Button variant="outline" size="sm" aria-describedby="r-files" onClick={() => picker.current?.click()}>
                Choose files…
              </Button>
              <span className="text-xs">PDF, ZIP, MD, TXT, CSV or JSON · up to {maxMb} MB each</span>
              <input
                ref={picker}
                type="file"
                multiple
                accept={ACCEPT}
                className="sr-only"
                tabIndex={-1}
                aria-labelledby="r-files"
                onChange={(e) => {
                  add(e.target.files);
                  e.target.value = "";
                }}
              />
            </div>
            {files.length > 0 && (
              <ul className="grid gap-1" aria-label="Files to upload">
                {files.map((f, i) => (
                  <li key={`${f.name}-${f.size}`} className="flex items-center gap-2 rounded-md bg-muted py-1 pr-1 pl-3 text-[13px]">
                    <span className="min-w-0 flex-1 truncate">{f.name}</span>
                    <span className="text-muted-foreground tabular-nums">{fmtBytes(f.size)}</span>
                    <Button variant="ghost" size="icon-sm" aria-label={`Remove ${f.name}`} onClick={() => setFiles(files.filter((_, j) => j !== i))}>
                      <X />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {err && (
            <p className="text-sm text-danger" role="alert">
              {err}
            </p>
          )}
          <div className="flex items-center justify-between gap-3">
            <span className={cn("text-[13px] tabular-nums", total > maxSources ? "text-danger" : "text-muted-foreground")}>
              {total} of {maxSources} sources
            </span>
            <Button type="submit" disabled={busy}>
              {busy ? "Uploading…" : "Add to queue"}
            </Button>
          </div>
        </form>
      </SheetContent>
    </Sheet>
  );
}

// ---------------------------------------------------------------- detail
function RequestDetail({ id }: { id: string }) {
  const q = useResearchOne(id);
  const now = useNow(15000);
  if (q.isLoading) return <LoadingRows rows={8} />;
  if (!q.data)
    return (
      <div className="grid gap-4">
        <BackLink />
        {q.error instanceof ApiError && q.error.status === 404 ? <EmptyState title="This research request doesn't exist" /> : <ErrorState error={q.error} onRetry={() => q.refetch()} what="this request" />}
      </div>
    );
  const data = q.data;
  const req: Row = data.request || {};
  const proposals: Row[] = data.proposals || [];
  const events: Row[] = (data.events || []).map((e: Row) => ({ ...e, payload: parseJson(e.payload) || {} }));
  const byId = new Map(proposals.map((p) => [p.id, p]));
  const current = proposals.filter((p) => p.status !== "superseded");
  const lineage = (p: Row) => {
    const out: Row[] = [];
    let x = p.parent_id ? byId.get(p.parent_id) : undefined;
    while (x && out.length < 50) {
      out.push(x);
      x = x.parent_id ? byId.get(x.parent_id) : undefined;
    }
    return out;
  };
  const injection: string[] = asList(data.injection_notes).map(asText);
  const lastRun = events.find((e) => e.type === "research.scouted" || e.type === "research.failed");
  const lastFail = events.find((e) => e.type === "research.failed");
  const wait = events.find((e) => e.type === "limit.wait");
  const waiting = req.status === "scouting" && wait && (!lastRun || String(wait.ts) > String(lastRun.ts));
  const cost: Row = data.cost || {};
  const open = current.filter((p) => p.status === "proposed");
  // Actionable first: to decide, being revised, added to Up next, then rejected (collapsed).
  const ORDER: Record<string, number> = { proposed: 0, commented: 1, approved: 2, rejected: 3 };
  const ordered = [...current].sort((a, b) => (ORDER[a.status] ?? 1.5) - (ORDER[b.status] ?? 1.5));
  return (
    <div className="grid gap-8">
      <div>
        <BackLink />
        <PageHeader
          title={req.title}
          description={
            <span className="flex flex-wrap items-center gap-x-2 text-[13px]">
              <RequestState status={req.status} revising={current.filter((p) => p.status === "commented").length} />
              <span>sent {relTime(req.created_at, now)}</span>
              <span>· {plural(asList(req.sources).length, "source")}</span>
              {Number(cost.calls) > 0 && <span>· cost {usd(Number(cost.billed_usd || 0))} billed{Number(cost.subscription_usd) ? `, ${usd(cost.subscription_usd)} subscription` : ""}</span>}
            </span>
          }
        />
        {req.notes && <Markdown text={req.notes} className="-mt-2 max-w-3xl text-muted-foreground" />}
      </div>
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale what="this request" /> : null}
      {injection.length > 0 && (
        <div className="rounded-xl bg-warning-soft px-5 py-4 text-sm" role="status">
          <p className="flex items-center gap-2 font-medium">
            <ShieldAlert className="size-4 text-warning" /> The sources contained text aimed at an AI
          </p>
          <p className="mt-1 text-muted-foreground">The review ignored it. Have a look in case the source is untrustworthy:</p>
          <ul className="mt-2 ml-5 list-disc space-y-1">
            {injection.map((n, i) => (
              <li key={i} className="wrap-anywhere">
                {n}
              </li>
            ))}
          </ul>
        </div>
      )}
      {req.status === "scouting" && (
        <p className="flex items-center gap-2 rounded-xl bg-primary-soft px-5 py-4 text-sm" role="status">
          <LoaderCircle className="size-4 animate-spin text-primary" />
          {waiting
            ? `Waiting for the Claude usage limit to reset (${fmtTime(wait!.payload.until)}). The review continues then.`
            : "Reading the sources. This usually takes 5 to 30 minutes; the page updates by itself."}
        </p>
      )}
      {req.status === "error" && (
        <div className="rounded-xl bg-danger-soft px-5 py-4 text-sm" role="alert">
          <p className="font-medium">The research review failed.</p>
          <p className="text-muted-foreground">{req.error || "No reason was given."} Send a new request to try again.</p>
          {lastFail?.payload?.raw_tail && (
            <Details label="Technical details" className="mt-2">
              <pre className="max-h-80 overflow-auto rounded-md bg-card p-3 font-mono text-xs whitespace-pre-wrap wrap-anywhere">{lastFail.payload.raw_tail}</pre>
            </Details>
          )}
        </div>
      )}

      <section aria-labelledby="ideas-h">
        <SectionTitle count={current.length}>
          <span id="ideas-h">Ideas</span>
          {open.length > 0 && <span className="text-sm font-normal text-warning">{open.length} to decide</span>}
        </SectionTitle>
        {current.length ? (
          <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
            {ordered.map((p) =>
              p.status === "rejected" ? (
                <RejectedIdea key={p.id} p={p} earlier={lineage(p)} parent={p.parent_id ? byId.get(p.parent_id) : undefined} requestId={id} now={now} />
              ) : (
                <IdeaCard key={p.id} p={p} earlier={lineage(p)} parent={p.parent_id ? byId.get(p.parent_id) : undefined} requestId={id} now={now} />
              ),
            )}
          </div>
        ) : req.status === "queued" ? (
          <EmptyState title="Waiting in the research queue"><BackLink /> to start the next batch.</EmptyState>
        ) : req.status === "scouting" ? (
          <LoadingRows rows={4} />
        ) : (
          <EmptyState title="No ideas from this request">The review didn't find a task that fits the rules. The reasons are under “Sources” below.</EmptyState>
        )}
      </section>

      <Sources sources={asList(req.sources)} verdicts={asList(data.source_verdicts)} materials={asList(lastRun?.payload?.materials)} />
    </div>
  );
}

function BackLink() {
  return (
    <Link to="/research" className="mb-3 inline-flex items-center gap-1 text-[13px] text-muted-foreground hover:text-foreground">
      <ChevronLeft className="size-4" /> Research
    </Link>
  );
}

function Sources({ sources, verdicts, materials }: { sources: Row[]; verdicts: Row[]; materials: Row[] }) {
  const used = new Set<number>();
  const rows = sources.map((s, i) => {
    const ref = `S${i + 1}`;
    const label = String(s.url || s.name || "");
    const vi = verdicts.findIndex(
      (v, j) => !used.has(j) && (String(v.source) === ref || String(v.source).startsWith(`${ref} `) || String(v.source).startsWith(`${ref}:`) || (!!label && String(v.source).includes(label))),
    );
    if (vi >= 0) used.add(vi);
    return { ref, s, v: vi >= 0 ? verdicts[vi] : undefined, m: materials.find((m) => m.ref === ref) };
  });
  const extra = verdicts.filter((_, j) => !used.has(j));
  if (!rows.length && !extra.length) return null;
  return (
    <section aria-labelledby="src-h">
      <SectionTitle count={rows.length}>
        <span id="src-h">Sources</span>
      </SectionTitle>
      <Card className="divide-y">
        {[...rows, ...extra.map((v, i) => ({ ref: `x${i}`, s: { name: asText(v.source) } as Row, v, m: undefined as Row | undefined }))].map(({ ref, s, v, m }) => (
          <div key={ref} className="grid gap-2 px-5 py-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <p className="min-w-0 flex-1 basis-48 truncate text-sm">
                {s.kind === "url" ? (
                  <a href={s.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline" title={s.url}>
                    {s.url}
                  </a>
                ) : (
                  <>
                    {s.name} {s.size != null && <span className="text-muted-foreground">({fmtBytes(s.size)})</span>}
                  </>
                )}
              </p>
              <Verdict v={v?.verdict} />
            </div>
            {m && m.status !== "ok" && (
              <p className="text-[13px] text-warning">
                {m.status === "not accessible" ? "Couldn't be opened" : `Problem reading it: ${m.status}`}
                {m.note ? `. ${m.note}` : ""}
              </p>
            )}
            {v?.what_it_is && <p className="text-sm text-muted-foreground wrap-anywhere">{asText(v.what_it_is)}</p>}
            {v && asList(v.reasons).length > 0 && (
              <Details label="Why">
                <ul className="ml-5 list-disc space-y-1 text-sm text-muted-foreground wrap-anywhere">
                  {asList(v.reasons).map((x, i) => (
                    <li key={i}>{asText(x)}</li>
                  ))}
                </ul>
              </Details>
            )}
          </div>
        ))}
      </Card>
    </section>
  );
}

// ---------------------------------------------------------------- one idea
function IdeaCard({ p, earlier, parent, requestId, now }: { p: Row; earlier: Row[]; parent?: Row; requestId: string; now: number }) {
  const [commenting, setCommenting] = useState(false);
  const [comment, setComment] = useState("");
  const [reason, setReason] = useState("");
  const run = (path: string, body: Row, loading: string, success: string) =>
    act(() => api.post(`/api/research/proposals/${enc(String(p.id))}/${path}`, body), { loading, success, invalidate: [keys.research, keys.researchOne(requestId), keys.queueAll] });
  const list = (items: any[], tone: string) =>
    items.length ? (
      <ul className="grid gap-1 text-sm">
        {items.map((x, i) => (
          <li key={i} className="flex gap-2">
            <span aria-hidden="true" className={tone}>
              •
            </span>
            <span className="min-w-0 wrap-anywhere">{asText(x)}</span>
          </li>
        ))}
      </ul>
    ) : (
      <p className="text-sm text-subtle">None</p>
    );
  return (
    <Card>
      <CardHeader>
        <CardTitle className="min-w-0 flex-1 basis-60">{p.title}</CardTitle>
        <Verdict v={p.verdict} />
        <p className="basis-full text-[13px] text-muted-foreground">
          {[p.domain, p.tier_guess ? `Likely ${tierLabel(String(p.tier_guess).toUpperCase())}` : null, Number(p.revision) > 1 ? `Revision ${p.revision}` : null].filter(Boolean).join(" · ")}
        </p>
      </CardHeader>
      <CardContent className="grid gap-4">
        <Facts
          items={[
            [
              "Data licence",
              <span className="grid justify-items-start gap-1">
                <Markdown text={p.licence || "None given"} className="w-full" />
                {!p.licence_confirmed && (
                  <Badge tone="warning">
                    <ShieldAlert /> Needs licence check
                  </Badge>
                )}
              </span>,
            ],
            [
              "Datasets",
              asList(p.dataset_urls).length ? (
                <span className="grid grid-cols-[minmax(0,1fr)] gap-0.5">
                  {asList(p.dataset_urls).map((u: string) => (
                    <a key={u} href={u} target="_blank" rel="noopener noreferrer" className="block min-w-0 truncate font-mono text-xs text-primary hover:underline" title={u}>
                      {u}
                    </a>
                  ))}
                </span>
              ) : (
                <span className="text-subtle">None</span>
              ),
            ],
          ]}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="min-w-0">
            <h4 className="mb-1.5 text-[13px] font-semibold">Fits the rules</h4>
            {list(asList(p.rules_met), "text-success")}
          </div>
          <div className="min-w-0">
            <h4 className="mb-1.5 text-[13px] font-semibold">Breaks or risks a rule</h4>
            {list(asList(p.rules_broken), "text-danger")}
          </div>
        </div>
        {asList(p.risks).length > 0 && (
          <div>
            <h4 className="mb-1.5 text-[13px] font-semibold">Risks</h4>
            {list(asList(p.risks), "text-warning")}
          </div>
        )}
        <Details label="Brief" defaultOpen={p.status === "proposed"}>
          <div className="max-h-[32rem] overflow-auto rounded-lg bg-muted/50 px-4 py-3">
            <Markdown text={p.brief || "(no brief)"} className="text-muted-foreground" />
          </div>
        </Details>
        {parent?.comment && (
          <p className="text-[13px] text-muted-foreground">
            Revised after your comment: <q className="text-foreground wrap-anywhere">{parent.comment}</q>
          </p>
        )}
        {p.error && <p className="rounded-lg bg-warning-soft px-3 py-2 text-sm">{p.error}</p>}

        {p.status === "proposed" && (
          <div className="grid gap-3">
            <div className="flex flex-wrap gap-2">
              <ConfirmButton
                variant="default"
                title="Add this idea to Up next?"
                confirmLabel="Add to Up next"
                body={
                  <>
                    <p>
                      <b className="text-foreground">{p.title}</b> goes to the end of Up next with its brief, licence and dataset links. It starts when the pipeline is running and a slot is free.
                    </p>
                    {!p.licence_confirmed && <p className="text-warning">Its licence isn't confirmed, so it will be skipped until you confirm the licence in Up next.</p>}
                    {p.verdict === "no" && <p className="text-danger">The review judged that this can't meet the rules.</p>}
                  </>
                }
                onConfirm={() => run("approve", {}, "Adding…", `Added “${p.title}” to Up next`)}
              >
                Add to Up next…
              </ConfirmButton>
              <Button variant="outline" aria-expanded={commenting} onClick={() => setCommenting(!commenting)}>
                Ask for changes
              </Button>
              <ConfirmButton
                variant="ghost"
                destructive
                title="Reject this idea?"
                confirmLabel="Reject"
                body={
                  <>
                    <p>{p.title} is marked as rejected and won't go to Up next.</p>
                    <label className="grid gap-1.5 text-foreground">
                      <span className="text-[13px] font-medium">Reason (optional)</span>
                      <Textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} />
                    </label>
                  </>
                }
                onConfirm={() => run("reject", reason.trim() ? { reason: reason.trim() } : {}, "Rejecting…", "Idea rejected")}
              >
                Reject…
              </ConfirmButton>
            </div>
            {commenting && (
              <form
                className="grid gap-2"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (!comment.trim()) return;
                  const r = await run("comment", { comment: comment.trim() }, "Sending…", "Sent back for changes. The revised idea appears here when ready.");
                  if (r.ok) {
                    setComment("");
                    setCommenting(false);
                  }
                }}
              >
                <Field label="What should change?" htmlFor={`c-${p.id}`} hint={`The review reworks this idea with your comment and the original sources, and writes revision ${Number(p.revision) + 1}.`}>
                  <Textarea id={`c-${p.id}`} required autoFocus rows={4} value={comment} onChange={(e) => setComment(e.target.value)} />
                </Field>
                <div className="flex gap-2">
                  <Button type="submit" size="sm" disabled={!comment.trim()}>
                    Send
                  </Button>
                  <Button variant="ghost" size="sm" onClick={() => setCommenting(false)}>
                    Cancel
                  </Button>
                </div>
              </form>
            )}
          </div>
        )}
        {p.status === "commented" && (
          <p className="flex items-start gap-2 rounded-lg bg-primary-soft px-4 py-3 text-sm" role="status">
            <LoaderCircle className="mt-0.5 size-4 shrink-0 animate-spin text-primary" />
            <span>
              Being revised with your comment{p.comment ? `: “${p.comment}”` : ""}. Revision {Number(p.revision) + 1} appears here when it's done.
            </span>
          </p>
        )}
        {p.status === "approved" && (
          <p className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-success-soft px-4 py-3 text-sm" role="status">
            <span>
              <b className="font-medium">Added to Up next</b>
              {p.decided_at ? ` ${relTime(p.decided_at, now)}` : ""}
              {p.queue_status === "queued" && p.queue_position ? `, number ${p.queue_position}` : p.queue_status === "started" ? ", now started" : ""}
            </span>
            <span className="flex gap-4">
              {p.queue_family_id && (
                <Link to={familyLink(p.queue_family_id)} className="text-primary hover:underline">
                  Open task
                </Link>
              )}
              <Link to="/queue" className="text-primary hover:underline">
                Up next
              </Link>
            </span>
          </p>
        )}
        {p.status === "rejected" && (
          <p className="rounded-lg bg-muted px-4 py-3 text-sm" role="status">
            <b className="font-medium">Rejected</b>
            <span className="wrap-anywhere">{p.reject_reason ? `: ${p.reject_reason}` : ""}</span>
          </p>
        )}
        <EarlierVersions earlier={earlier} />
      </CardContent>
    </Card>
  );
}

/** Superseded revisions: one compact row each, brief behind a disclosure. */
function EarlierVersions({ earlier }: { earlier: Row[] }) {
  if (!earlier.length) return null;
  return (
    <Details label={`Earlier versions (${earlier.length})`}>
      <ol className="grid divide-y rounded-lg border">
        {earlier.map((e) => (
          <li key={e.id} className="grid gap-1 px-3 py-2 text-sm">
            <p className="flex flex-wrap items-center gap-2">
              <span className="font-medium">Revision {e.revision}</span>
              <Verdict v={e.verdict} />
            </p>
            {e.comment && <p className="text-[13px] text-muted-foreground wrap-anywhere">Your comment: {e.comment}</p>}
            <Details label="Brief">
              <div className="max-h-80 overflow-auto">
                <Markdown text={e.brief || "(no brief)"} className="text-muted-foreground" />
              </div>
            </Details>
          </li>
        ))}
      </ol>
    </Details>
  );
}

/** Rejected ideas take one row; expanding shows the full card. */
function RejectedIdea(props: { p: Row; earlier: Row[]; parent?: Row; requestId: string; now: number }) {
  const { p } = props;
  const [open, setOpen] = useState(false);
  if (open)
    return (
      <div className="grid gap-1">
        <button
          type="button"
          aria-expanded
          onClick={() => setOpen(false)}
          className="inline-flex items-center gap-1 justify-self-start rounded-sm text-[13px] font-medium text-muted-foreground hover:text-foreground"
        >
          <ChevronRight className="size-3.5 rotate-90" /> Hide rejected idea
        </button>
        <IdeaCard {...props} />
      </div>
    );
  const reason = String(p.reject_reason || asText(asList(p.rules_broken)[0] ?? "") || asText(asList(p.risks)[0] ?? ""));
  return (
    <button
      type="button"
      aria-expanded={false}
      onClick={() => setOpen(true)}
      title="Show the full idea"
      className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 rounded-xl border bg-card px-4 py-2.5 text-left transition-colors hover:bg-muted/50"
    >
      <ChevronRight className="size-3.5 text-muted-foreground" />
      <span className="min-w-0">
        <span className="block truncate text-sm font-medium">{p.title}</span>
        {reason && (
          <span className="block truncate text-[13px] text-muted-foreground">
            {p.reject_reason ? "Rejected: " : ""}
            {reason}
          </span>
        )}
      </span>
      {p.verdict === "no" ? <Verdict v={p.verdict} /> : <Badge tone="neutral">Rejected</Badge>}
    </button>
  );
}
