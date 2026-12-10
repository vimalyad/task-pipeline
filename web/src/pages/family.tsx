import { lazy, Suspense, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronsDown, ChevronsUp, CircleCheck, Ellipsis, FastForward, FlaskConical, FolderOpen, Gauge, ListChecks, Pause, Play, RotateCcw, ShieldCheck, SkipForward, Star, Trash2 } from "lucide-react";
import { api, enc, filesLink, fmtTime, parentDir, parseJson, relTime, Row, usd, usd2 } from "@/lib/api";
import { describeEvent, draftMode, draftName, holdsOf, isExternal, qcLabel, stageText, statusLabel, stepInfo, tierLabel } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { act, keys, okOrThrow, useActivity, useFamily, useMeta, useQc } from "@/lib/query";
import { draftCounts, countsLine, evaluate, TERMINAL } from "@/lib/tiers";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Textarea } from "@/components/ui/basic";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/overlay";
import { ConfirmButton, Details, Dot, EmptyState, ErrorState, Facts, LoadingRows, Meter, OriginTag, AiDraftTag, QcBadge, StepProgress, TierBadge } from "@/components/common";
import { Markdown } from "@/components/markdown";
import { AuthorCard, InstructionView, ModelTests, PackagesCard, QcReviews, rewardLine, TaskNotes, WaitingPanel } from "./family-parts";
import { TimelineTab } from "./family-timeline";
import { Downloads } from "@/components/downloads";
import { ActionRequest, StageActionButton, StageActionDialog, TaskSettingsCard, TierOverrideDialog, TierOverrideNote, tierOverrideOf } from "./family-controls";
// The Micro1, Agents and draft-file views load only when their tab is opened.
const Micro1Tab = lazy(() => import("./family-micro1").then((m) => ({ default: m.Micro1Tab })));
const AgentsTab = lazy(() => import("./family-agents").then((m) => ({ default: m.AgentsTab })));
const DraftFiles = lazy(() => import("./family-files").then((m) => ({ default: m.DraftFiles })));

const TABS = ["overview", "timeline", "instruction", "drafts", "review", "micro1", "agents", "notes", "files"] as const;
type Tab = (typeof TABS)[number];

export default function Family() {
  const { id = "" } = useParams();
  const fq = useFamily(id);
  const qc = useQc(id);
  const [params, setParams] = useSearchParams();
  const tab = (TABS as readonly string[]).includes(params.get("tab") || "") ? (params.get("tab") as Tab) : "overview";
  const setTab = (t: string, extra?: Record<string, string>) => {
    const p = new URLSearchParams(params);
    if (t === "overview") p.delete("tab");
    else p.set("tab", t);
    for (const [k, v] of Object.entries(extra || {})) p.set(k, v);
    setParams(p, { replace: true });
  };
  const now = useNow(30000);
  const fromTasks = (useLocation().state as { from?: string } | null)?.from === "tasks";

  if (fq.isLoading)
    return (
      <div className="grid gap-6">
        <LoadingRows rows={2} className="max-w-md" />
        <LoadingRows rows={6} />
      </div>
    );
  if (fq.error && !fq.data) return <ErrorState error={fq.error} onRetry={() => fq.refetch()} what="this task" />;
  const data: Row = fq.data || {};
  if (!data.family)
    return (
      <EmptyState title="This task doesn't exist">
        <Link to="/" className="text-primary hover:underline">
          Back to the overview
        </Link>
      </EmptyState>
    );

  const f: Row = data.family;
  const live: Row | null = data.live;
  const versions: Row[] = data.versions || [];
  const trials: Row[] = data.trials || [];
  const qcRows: Row[] = qc.data || [];
  const holds = holdsOf(data).length ? holdsOf(data) : holdsOf(f);
  const author = "author" in data ? data.author : "author" in f ? f.author : undefined;
  const packages: Row[] | undefined = data.packages ?? f.packages;
  const status = live?.status || f.status;
  const paused = live?.paused ?? f.paused;
  const finished = TERMINAL.includes(status);
  const canCommand = !f.legacy && !finished && !!live;
  const latest = versions.length ? versions[versions.length - 1].version : null;
  const best = live?.best_version || f.best_version || null;
  const st = statusLabel({ ...f, status, paused, holds, attention: data.attention ?? f.attention });
  const waitingForInstruction = holds.some((h) => h.kind === "instruction");
  const last = f.updated_at;
  const external = isExternal({ ...f, tags: data.tags ?? f.tags });
  const override = tierOverrideOf(data, f);
  const versionNums = versions.map((v) => Number(v.version));
  const stopped = status === "error" ? stageText(live?.stage || f.stage) : undefined;
  // Stage actions: a finished task accepts only use_version, and only with a draft made by hand (mode "manual").
  const finishedRun = !live && ["final", "failed"].includes(String(f.status));
  const manual = versions.filter((v) => v.mode === "manual").map((v) => Number(v.version));

  return (
    <div className="grid gap-6">
      <div>
        <Link to={fromTasks ? "/families" : "/"} className="mb-3 inline-flex items-center gap-1 text-[13px] text-muted-foreground hover:text-foreground">
          <ChevronLeft className="size-4" /> {fromTasks ? "Tasks" : "Overview"}
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1 basis-96">
            <h1 className="text-xl font-semibold tracking-tight md:text-2xl">{f.name || id}</h1>
            <p className="mt-1 flex flex-wrap items-center gap-x-2 text-[13px] text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <Dot tone={st.tone} /> {st.text}
              </span>
              <span>·</span>
              <span>{f.domain}</span>
              <OriginTag f={{ ...f, tags: data.tags ?? f.tags }} />
              <AiDraftTag show={!!(data.instruction_ai_drafted ?? f.instruction_ai_drafted)} />
              {versions.some((v) => v.hard_candidate) && (
                <Badge tone="primary" title="A draft no model passed is kept as a Hard candidate (never deleted)">
                  Hard candidate: {versions.filter((v) => v.hard_candidate).map((v) => draftName(v.version)).join(", ")}
                </Badge>
              )}
              {override && (
                <>
                  <span>·</span>
                  <TierOverrideNote o={override} />
                </>
              )}
              {f.legacy && <span>read-only</span>}
              <span>·</span>
              <span title={fmtTime(last)}>updated {relTime(last, now)}</span>
            </p>
          </div>
          <div className="flex items-center gap-2">
            {waitingForInstruction ? (
              <Button onClick={() => setTab("instruction")}>Write the instruction</Button>
            ) : canCommand && paused && !holds.length ? (
              <ConfirmButton
                variant="default"
                title="Continue this task?"
                confirmLabel="Continue"
                body={<p>The task continues from {stageText(live?.stage || f.stage).toLowerCase() || "where it stopped"} and starts spending BetterRate budget and Claude usage again.</p>}
                onConfirm={() => command(id, "resume", "Continuing…", "Task continued")}
              >
                <Play /> Continue
              </ConfirmButton>
            ) : null}
            {status === "error" && !f.legacy && (
              <StageActionButton id={id} req={{ action: "retry_stage", stage: live?.stage || f.stage }} versions={versionNums} stopped={stopped} size="default" finished={finishedRun} manual={manual}>
                <RotateCcw /> Retry the step that stopped
              </StageActionButton>
            )}
            <TaskMenu id={id} f={f} live={live} enabled={canCommand} paused={!!paused} versions={versionNums} latest={latest} best={best} status={status} stopped={stopped} override={override} finished={finishedRun} manual={manual} />
          </div>
        </div>
      </div>

      <div className="grid gap-2">
        <StepProgress info={stepInfo(live?.stage || f.stage, status, paused)} />
        <p className="text-sm">
          <span className="text-muted-foreground">Now: </span>
          {stageText(live?.stage || f.stage, status) || "Not started"}
          {live?.note && <span className="text-muted-foreground"> · {live.note}</span>}
        </p>
      </div>

      {fq.error ? <ErrorState error={fq.error} onRetry={() => fq.refetch()} stale what="this task" /> : null}

      <WaitingPanel id={id} holds={holds} onWrite={() => setTab("instruction")} />
      {!f.legacy && ["final", "failed"].includes(String(f.status)) && best && !(packages || []).some((p: Row) => Number(p.version) === Number(best)) && (
        <FinalizePackage id={id} version={Number(best)} />
      )}
      {!f.legacy && holds.some((h: Row) => h.kind === "qc" || h.kind === "design_rethink") && (
        <RepairFromHold id={id} live={live} rethink={holds.some((h: Row) => h.kind === "design_rethink")} />
      )}

      <Tabs value={tab} onValueChange={(t) => setTab(t)}>
        <TabsList aria-label="Task sections">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="timeline">Timeline</TabsTrigger>
          <TabsTrigger value="instruction">
            Instruction {waitingForInstruction && <Dot tone="warning" />}
          </TabsTrigger>
          <TabsTrigger value="drafts">
            Drafts <span className="text-subtle tabular-nums">{versions.length}</span>
          </TabsTrigger>
          <TabsTrigger value="review">Quality review</TabsTrigger>
          <TabsTrigger value="micro1">Micro1</TabsTrigger>
          <TabsTrigger value="agents">Agents</TabsTrigger>
          <TabsTrigger value="notes">
            Notes <span className="text-subtle tabular-nums">{(data.findings || []).length}</span>
          </TabsTrigger>
          <TabsTrigger value="files">Files</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="pt-6">
          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
            <div className="grid min-w-0 gap-6">
              <ResultCard id={id} f={f} live={live} versions={versions} trials={trials} best={best} latest={latest} qcRows={qcRows} external={external} override={override} onDrafts={() => setTab("drafts")} ladderEffort={data.ladder_effort} />
              <PackagesCard id={id} packages={packages} />
              {canCommand && <FeedbackCard id={id} feedback={data.feedback || []} />}
              {!canCommand && (data.feedback || []).length > 0 && <FeedbackCard id={id} feedback={data.feedback || []} readOnly />}
              {!f.legacy && <TaskSettingsCard id={id} finished={finished} />}
              <Card>
                <CardContent>
                  <Details label="Recent activity">
                    <Activity id={id} now={now} />
                  </Details>
                </CardContent>
              </Card>
            </div>
            <aside className="grid min-w-0 gap-6">
              <AuthorCard id={id} author={author} />
              <SpendCard costs={data.costs || []} />
              <AboutCard f={f} />
            </aside>
          </div>
        </TabsContent>

        <TabsContent value="timeline" className="pt-6">
          {tab === "timeline" && <TimelineTab id={id} f={{ ...f, status, paused, holds, attention: data.attention ?? f.attention }} name={f.name || id} />}
        </TabsContent>

        <TabsContent value="instruction" className="pt-6">
          <InstructionView id={id} />
        </TabsContent>

        <TabsContent value="drafts" className="pt-6">
          <Drafts id={id} actions={!f.legacy} imported={!!f.legacy} finished={finishedRun} manual={manual} versions={versions} trials={trials} qcRows={qcRows} best={best} live={live} external={external} selected={Number(params.get("draft")) || best || latest} onSelect={(v) => setTab("drafts", { draft: String(v) })} ladderEffort={data.ladder_effort} />
        </TabsContent>

        <TabsContent value="review" className="pt-6">
          <QcReviews
            rows={qcRows}
            loading={qc.isLoading}
            error={qc.error}
            onRetry={() => qc.refetch()}
            actions={
              !f.legacy && versionNums.length > 0 ? (
                <>
                  <StageActionButton id={id} req={{ action: "rerun_qc", version: latest }} versions={versionNums} finished={finishedRun}>
                    <ShieldCheck /> Re-run quality review…
                  </StageActionButton>
                  <StageActionButton id={id} req={{ action: "skip_stage", stage: "qc", version: latest }} versions={versionNums} variant="ghost" finished={finishedRun}>
                    <SkipForward /> Skip quality review…
                  </StageActionButton>
                </>
              ) : null
            }
          />
        </TabsContent>

        <TabsContent value="micro1" className="pt-6">
          {tab === "micro1" && (
            <Suspense fallback={<LoadingRows rows={6} />}>
              <Micro1Tab id={id} versions={versions} packages={packages} best={best} legacy={!!f.legacy} />
            </Suspense>
          )}
        </TabsContent>

        <TabsContent value="agents" className="pt-6">
          {tab === "agents" && (
            <Suspense fallback={<LoadingRows rows={6} />}>
              <AgentsTab id={id} legacy={!!f.legacy} />
            </Suspense>
          )}
        </TabsContent>

        <TabsContent value="notes" className="pt-6">
          <TaskNotes rows={data.findings || []} versions={versions.map((v) => v.version)} />
        </TabsContent>

        <TabsContent value="files" className="pt-6">
          {tab === "files" && (
            <div className="grid gap-8">
              <Suspense fallback={<LoadingRows rows={6} />}>
                <DraftFiles id={id} versions={versions} trials={trials} runs={data.runs || []} initial={best ?? latest} onInstruction={() => setTab("instruction")} />
              </Suspense>
              <TaskFiles id={id} versions={versions} runs={data.runs || []} hasQc={qcRows.length > 0} packages={packages} />
            </div>
          )}
        </TabsContent>
      </Tabs>
    </div>
  );
}

// ---------------------------------------------------------------- commands
function command(id: string, kind: string, loading: string, success: string, text = "") {
  return act(() => api.post(`/api/families/${enc(id)}/command`, { kind, text }).then(okOrThrow), {
    loading,
    success,
    invalidate: [keys.family(id), keys.families],
  });
}

type MenuAction = "accept" | "drop" | "harden" | "soften";
function TaskMenu({
  id,
  f,
  live,
  enabled,
  paused,
  versions,
  latest,
  best,
  status,
  stopped,
  override,
  finished,
  manual,
}: {
  id: string;
  f: Row;
  live: Row | null;
  enabled: boolean;
  paused: boolean;
  versions: number[];
  latest: number | null;
  best: number | null;
  status: string;
  stopped?: string;
  override: { tier: string; reason: string } | null;
  finished: boolean;
  manual: number[];
}) {
  const [confirm, setConfirm] = useState<MenuAction | null>(null);
  const [stageReq, setStageReq] = useState<ActionRequest | null>(null);
  const [tierOpen, setTierOpen] = useState(false);
  const bestV = live?.best_version ?? f.best_version;
  const bestT = live?.best_tier || f.tier;
  const controls = !f.legacy;
  const why = enabled ? undefined : f.legacy ? "Tasks built outside the pipeline are read-only" : "Available while the task is running";
  const C: Record<MenuAction, { title: string; body: string; label: string; destructive?: boolean; run: () => unknown }> = {
    accept: {
      title: "Finish with the best draft?",
      body: `The task finishes with ${draftName(bestV)} (${tierLabel(bestT)}) after the current step. No more drafts are made.`,
      label: "Finish task",
      run: () => command(id, "accept", "Sending…", "The task will finish after the current step"),
    },
    drop: {
      title: "Drop this task?",
      body: "The task stops after the current step and is marked as dropped. This can't be undone.",
      label: "Drop task",
      destructive: true,
      run: () => command(id, "drop", "Dropping…", "The task will stop after the current step"),
    },
    harden: {
      title: "Make the next draft harder?",
      body: "After the current model tests, the next draft will be made harder, whatever the result.",
      label: "Make harder",
      run: () => command(id, "harden", "Sending…", "The next draft will be made harder"),
    },
    soften: {
      title: "Make the next draft easier?",
      body: "After the current model tests, the next draft will be made easier, whatever the result.",
      label: "Make easier",
      run: () => command(id, "soften", "Sending…", "The next draft will be made easier"),
    },
  };
  const c = confirm ? C[confirm] : null;
  const stage = (action: ActionRequest["action"], extra: Partial<ActionRequest> = {}) => setStageReq({ action, version: latest, ...extra });
  return (
    <>
      <DropdownMenu modal={false}>
        <DropdownMenuTrigger asChild>
          <Button variant="outline" size="icon" aria-label="More actions">
            <Ellipsis />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent className="min-w-64">
          {!paused && (
            <DropdownMenuItem disabled={!enabled} title={why} onSelect={() => command(id, "pause", "Pausing…", "The task will pause after the current step")}>
              <Pause /> Pause this task
            </DropdownMenuItem>
          )}
          <DropdownMenuItem disabled={!enabled} title={why} onSelect={() => setConfirm("harden")}>
            <ChevronsUp /> Make next draft harder…
          </DropdownMenuItem>
          <DropdownMenuItem disabled={!enabled} title={why} onSelect={() => setConfirm("soften")}>
            <ChevronsDown /> Make next draft easier…
          </DropdownMenuItem>
          <DropdownMenuItem disabled={!enabled} title={why} onSelect={() => setConfirm("accept")}>
            <CircleCheck /> Finish with best draft…
          </DropdownMenuItem>
          {controls && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>Run a step again</DropdownMenuLabel>
              <DropdownMenuItem disabled={!versions.length} onSelect={() => stage("rerun_validate")}>
                <ListChecks /> Re-run checks…
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!versions.length} onSelect={() => stage("rerun_oracle")}>
                <FlaskConical /> Re-run reference solution check…
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!versions.length} onSelect={() => stage("rerun_qc")}>
                <ShieldCheck /> Re-run quality review…
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!versions.length} onSelect={() => stage("rerun_ladder_stage", { stage: "luna_haiku" })}>
                <Gauge /> Re-run a model-test step…
              </DropdownMenuItem>
              <DropdownMenuItem disabled={status !== "error"} title={status !== "error" ? "Only when a step has stopped after an error" : undefined} onSelect={() => setStageReq({ action: "retry_stage", stage: live?.stage || f.stage })}>
                <RotateCcw /> Retry the step that stopped…
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!versions.length} onSelect={() => stage("skip_stage", { stage: "qc" })}>
                <SkipForward /> Skip quality review…
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!versions.length} onSelect={() => stage("use_version", { version: manual[manual.length - 1] ?? best ?? latest })}>
                <FastForward /> Continue with a chosen draft…
              </DropdownMenuItem>
            </>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => setTierOpen(true)}>
            <Gauge /> Set difficulty manually…
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem destructive disabled={!enabled} title={why} onSelect={() => setConfirm("drop")}>
            <Trash2 /> Drop task…
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <AlertDialog open={!!c} onOpenChange={(o) => !o && setConfirm(null)}>
        <AlertDialogContent>
          <AlertDialogTitle>{c?.title}</AlertDialogTitle>
          <AlertDialogDescription>{c?.body}</AlertDialogDescription>
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction destructive={c?.destructive} onClick={() => c?.run()}>
              {c?.label}
            </AlertDialogAction>
          </div>
        </AlertDialogContent>
      </AlertDialog>
      <StageActionDialog id={id} req={stageReq} versions={versions} stopped={stopped} finished={finished} manual={manual} onClose={() => setStageReq(null)} />
      <TierOverrideDialog id={id} open={tierOpen} onOpenChange={setTierOpen} computed={bestT} current={override} />
    </>
  );
}

// ---------------------------------------------------------------- overview cards
function ResultCard({
  id,
  f,
  live,
  versions,
  trials,
  best,
  latest,
  qcRows,
  external,
  override,
  onDrafts,
  ladderEffort,
}: {
  ladderEffort?: Record<string, Record<string, string>>;
  id: string;
  f: Row;
  live: Row | null;
  versions: Row[];
  trials: Row[];
  best: number | null;
  latest: number | null;
  qcRows: Row[];
  external: boolean;
  override: { tier: string; reason: string } | null;
  onDrafts: () => void;
}) {
  const shown = versions.find((v) => v.version === (best ?? latest));
  const fin = parseJson(f.final);
  const [tierOpen, setTierOpen] = useState(false);
  return (
    <Card>
      <CardHeader>
        <CardTitle>{TERMINAL.includes(f.status) ? "Outcome" : "Best result so far"}</CardTitle>
        {versions.length > 0 && (
          <Button variant="link" size="sm" onClick={onDrafts}>
            All drafts
          </Button>
        )}
      </CardHeader>
      <CardContent className="grid gap-4">
        {fin?.reason && <p className="text-sm">{fin.reason}</p>}
        {shown ? (
          <>
            <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
              <span className="font-medium text-foreground">{draftName(shown.version)}</span>
              {best === shown.version && versions.length > 1 && <span>(best of {versions.length})</span>}
              <TierBadge tier={shown.tier || live?.best_tier} />
              {qcRows.find((r) => r.version === shown.version) && <QcBadge rec={qcRows.find((r) => r.version === shown.version)!.recommendation} />}
              <TierOverrideNote o={override} />
              {!external && (
                <Button variant="link" size="sm" className="text-[13px]" onClick={() => setTierOpen(true)}>
                  {override ? "Change" : "Set difficulty manually"}
                </Button>
              )}
            </p>
            <TierOverrideDialog id={id} open={tierOpen} onOpenChange={setTierOpen} computed={shown.tier || live?.best_tier} current={override} />
            {(() => {
              const { counts, derived } = draftCounts(shown, trials, live?.ladders?.[`v${shown.version}`]);
              return <ModelTests counts={counts} trials={trials} version={shown.version} recorded={shown.tier} derived={derived} external={external} effort={ladderEffort?.[`v${shown.version}`]} />;
            })()}
          </>
        ) : (
          <p className="text-sm text-muted-foreground">No draft yet. The first draft is built after the task design step.</p>
        )}
      </CardContent>
    </Card>
  );
}

function FeedbackCard({ id, feedback, readOnly }: { id: string; feedback: Row[]; readOnly?: boolean }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!text.trim()) return;
    setBusy(true);
    const r = await command(id, "feedback", "Sending feedback…", "Feedback sent. The next draft will use it.", text.trim());
    setBusy(false);
    if (r.ok) setText("");
  };
  const history = [...feedback].reverse();
  return (
    <Card>
      <CardHeader>
        <CardTitle>Your feedback</CardTitle>
        {!readOnly && <p className="basis-full text-[13px] text-muted-foreground">Tell the task what to change. It's saved as a note and given to the next draft.</p>}
      </CardHeader>
      <CardContent className="grid gap-3">
        {!readOnly && (
          <>
            <Textarea
              aria-label="Feedback for the next draft"
              placeholder="For example: the data files are too small to make it hard"
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
              }}
            />
            <div className="flex items-center justify-between gap-3">
              <span className="text-xs text-subtle">Ctrl+Enter to send</span>
              <Button variant="outline" size="sm" disabled={busy || !text.trim()} onClick={send}>
                Send feedback
              </Button>
            </div>
          </>
        )}
        {history.length > 0 && (
          <Details label={`Sent earlier (${history.length})`} defaultOpen={readOnly}>
            <ul className="grid gap-3">
              {history.map((x) => (
                <li key={x.id} className="text-sm">
                  <span className="text-xs text-muted-foreground">{fmtTime(x.ts)}</span>
                  <p className="whitespace-pre-wrap wrap-anywhere">{x.text}</p>
                </li>
              ))}
            </ul>
          </Details>
        )}
      </CardContent>
    </Card>
  );
}

function Activity({ id, now }: { id: string; now: number }) {
  const q = useActivity(id);
  if (q.isLoading) return <LoadingRows rows={4} />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} what="recent activity" />;
  const rows = (q.data || []).filter((r) => r.type !== "finding.created" && r.type !== "cost.recorded").slice(0, 20);
  if (!rows.length) return <p className="text-sm text-muted-foreground">Nothing yet.</p>;
  return (
    <ul className="grid gap-2">
      {rows.map((r) => (
        <li key={r.id} className="grid grid-cols-[5.5rem_1fr] gap-3 text-sm">
          <span className="text-[13px] text-subtle tabular-nums" title={fmtTime(r.ts)}>
            {relTime(r.ts, now)}
          </span>
          <span>{describeEvent(r).text}</span>
        </li>
      ))}
    </ul>
  );
}

function SpendCard({ costs }: { costs: Row[] }) {
  const { data: meta } = useMeta();
  const cap = Number(meta?.family_cap_usd || 60);
  const billed = costs.filter((c) => c.billed).reduce((s, c) => s + Number(c.usd || 0), 0);
  const sub = costs.filter((c) => !c.billed).reduce((s, c) => s + Number(c.usd || 0), 0);
  const frac = cap ? billed / cap : 0;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Spending</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        <div>
          <p className="text-sm">
            <span className="text-lg font-semibold tabular-nums">{usd(billed)}</span> <span className="text-muted-foreground">of the {usd(cap)} limit for one task</span>
          </p>
          <Meter className="mt-2" value={billed} max={cap} tone={frac >= 1 ? "danger" : frac >= 0.8 ? "warning" : "primary"} label={`${usd(billed)} of ${usd(cap)}`} />
        </div>
        {sub > 0 && <p className="text-[13px] text-muted-foreground">Plus {usd(sub)} of Claude subscription use (not billed).</p>}
        {costs.length > 0 && (
          <Details label="By model">
            <ul className="grid gap-1.5 text-[13px]">
              {costs.map((c, i) => (
                <li key={i} className="flex justify-between gap-3">
                  <span className="min-w-0 truncate text-muted-foreground">
                    {c.model} · {c.kind}
                  </span>
                  <span className="tabular-nums">
                    {usd2(c.usd)}
                    {!c.billed && <span className="text-subtle"> sub.</span>}
                  </span>
                </li>
              ))}
            </ul>
          </Details>
        )}
      </CardContent>
    </Card>
  );
}

function AboutCard({ f }: { f: Row }) {
  const approach = parseJson(f.approach) || {};
  return (
    <Card>
      <CardHeader>
        <CardTitle>About this task</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        <Facts
          items={[
            ["Topic", f.domain || "—"],
            ["Started", fmtTime(f.created_at)],
            ["ID", <span className="font-mono text-xs">{f.id}</span>],
          ]}
        />
        {(approach.brief || Object.keys(approach).length > 0) && (
          <Details label="Original brief">
            {approach.brief ? (
              <div className="max-h-96 overflow-auto rounded-lg bg-muted/50 px-4 py-3">
                <Markdown text={approach.brief} className="text-[13px] text-muted-foreground" />
              </div>
            ) : (
              <pre className="max-h-96 overflow-auto rounded-md bg-muted p-3 font-mono text-xs text-muted-foreground">{JSON.stringify(approach, null, 2)}</pre>
            )}
          </Details>
        )}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- drafts timeline
/** limitfb: on a qc hold, one more repair build with the human's feedback, then validate, oracle and QC again. */
function RepairFromHold({ id, live, rethink }: { id: string; live: Row | null; rethink?: boolean }) {
  const [text, setText] = useState("");
  const supported = !!live?.repair_from_hold_supported;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{rethink ? "Rethink the design, then repair" : "Repair from the quality-review hold"}</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          {rethink && supported
            ? "Automatic repairs stopped because the quality review kept trading a leak for an underspecification. Write the decision: what the solver is told, what it must work out, and which defaults are stated. The repair agent records it in dev/DISCLOSURE.md and repairs once with it; then the checks and the quality review run again. "
            : null}
          {supported
            ? "Tell the repair agent what to fix. It runs one more repair build of this draft with your feedback and the review's required fixes, then validation, the reference-solution check and the quality review run again. If it still fails, the task waits here again."
            : "This task reached its quality-review hold before this feature was deployed, so its workflow can't take the extra repair step. Use Retry, release the hold, or edit the draft and continue from it."}
        </p>
      </CardHeader>
      <CardContent className="grid gap-3">
        <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={4} disabled={!supported} aria-label="Feedback for the repair build" placeholder="What should the repair change? For example: the verifier accepts outputs with the wrong field order; make it strict." />
        <div className="flex justify-end">
          <ConfirmButton
            variant="default"
            disabled={!supported || !text.trim()}
            title="Run a repair build with this feedback?"
            confirmLabel="Repair"
            body={<p>This releases the quality-review hold and runs one repair build on BetterRate (Codex), then validation, the reference-solution check on Daytona and another quality review. It spends money.</p>}
            onConfirm={() =>
              act(() => api.post(`/api/families/${enc(id)}/actions`, { action: "repair_from_hold", feedback: text.trim() }), {
                loading: "Starting the repair…",
                success: "Repair started; the draft is checked again afterwards",
                invalidate: [keys.family(id), keys.families],
              }).then((r) => r.ok && setText(""))
            }
          >
            <RotateCcw /> Repair with feedback…
          </ConfirmButton>
        </div>
      </CardContent>
    </Card>
  );
}

/** Accept bug fix 2: a finished task without a clean package (e.g. accepted before the fix) gets final QC + package. */
function FinalizePackage({ id, version }: { id: string; version: number }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Finish the package for {draftName(version)}</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          This task finished without a clean package (for example it was accepted before final QC and packaging ran). Run the final
          quality review, build the clean package and run the advisory reference-solution check on it. No model tests run again.
        </p>
      </CardHeader>
      <CardContent className="flex justify-end">
        <ConfirmButton
          variant="default"
          title={`Finish the package for ${draftName(version)}?`}
          confirmLabel="Finish the package"
          body={<p>One final quality review on BetterRate (Codex) and the reference-solution check on Daytona on the clean package. It spends a little money. The model tests are not run again.</p>}
          onConfirm={() =>
            act(() => api.post(`/api/families/${enc(id)}/finalize-package`, { version }), {
              loading: "Starting…",
              success: "Started: final review, clean package and its check run now",
              invalidate: [keys.family(id), keys.families],
            })
          }
        >
          <ShieldCheck /> Finish the package…
        </ConfirmButton>
      </CardContent>
    </Card>
  );
}

const ZP_CAUSE: Record<string, string> = {
  missing_information: "Missing information",
  verifier_strictness: "Verifier too strict",
  environment_problem: "Environment problem",
  genuine_difficulty: "Genuinely difficult",
};

/** Lessons build D.1: why every model failed a zero-pass draft (automatic, cheap Codex analysis of the trial logs). */
function ZeroPassAnalysis({ v }: { v: Row }) {
  const z = parseJson(v.zero_pass_analysis) || {};
  const a: Row = z.analysis || {};
  if (!a.verdict)
    return <p className="text-[13px] text-muted-foreground">No model passed this draft. The analysis of why is being written (it runs before the next softening round).</p>;
  const per: Row = a.per_model || {};
  return (
    <div className="grid gap-2 rounded-lg border p-3">
      <p className="flex flex-wrap items-center gap-2 text-sm font-medium">
        Why every model failed <Badge tone="outline">{ZP_CAUSE[a.verdict] || String(a.verdict)}</Badge>
        {a.confidence && <span className="text-[13px] font-normal text-muted-foreground">confidence {String(a.confidence)}</span>}
        {z.mock && <Badge tone="neutral">dry run</Badge>}
      </p>
      {a.summary && <p className="text-[13px]">{String(a.summary)}</p>}
      {Object.keys(per).length > 0 && (
        <ul className="grid gap-1 text-[13px] text-muted-foreground">
          {Object.entries(per).map(([m, x]: [string, any]) => (
            <li key={m}>
              <span className="font-medium text-foreground">{m}</span>: {ZP_CAUSE[x?.cause] || String(x?.cause || "")} — {String(x?.evidence || "")}
            </li>
          ))}
        </ul>
      )}
      {Array.isArray(a.stuck_points) && a.stuck_points.length > 0 && (
        <Details label={`Where the attempts got stuck (${a.stuck_points.length})`}>
          <ul className="list-disc pl-5 text-[13px]">
            {a.stuck_points.map((s: any, i: number) => (
              <li key={i}>{String(s)}</li>
            ))}
          </ul>
        </Details>
      )}
      {a.smallest_lever && (
        <p className="text-[13px]">
          <span className="text-muted-foreground">Smallest lever: </span>
          {String(a.smallest_lever)}
        </p>
      )}
    </div>
  );
}

function Drafts({
  id,
  actions,
  imported,
  finished,
  manual,
  versions,
  trials,
  qcRows,
  best,
  live,
  external,
  selected,
  onSelect,
  ladderEffort,
}: {
  ladderEffort?: Record<string, Record<string, string>>;
  id: string;
  actions: boolean;
  imported: boolean;
  finished: boolean;
  manual: number[];
  versions: Row[];
  trials: Row[];
  qcRows: Row[];
  best: number | null;
  live: Row | null;
  external: boolean;
  selected: number | null;
  onSelect: (v: number) => void;
}) {
  const nums = versions.map((v) => Number(v.version));
  if (!versions.length) return <EmptyState title="No drafts yet">The first draft is built after the task design step.</EmptyState>;
  const sel = versions.find((v) => v.version === selected) || versions[versions.length - 1];
  return (
    <div className="grid items-start gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
      <ol className="grid gap-1" aria-label="Drafts, newest first">
        {[...versions].reverse().map((v) => {
          const { counts } = draftCounts(v, trials, live?.ladders?.[`v${v.version}`]);
          const verdict = evaluate(counts);
          const qc = qcRows.find((r) => r.version === v.version);
          const problems = parseJson(v.problems);
          const on = v.version === sel.version;
          return (
            <li key={v.version}>
              <button
                type="button"
                aria-pressed={on}
                onClick={() => onSelect(v.version)}
                className={cn("grid w-full gap-0.5 rounded-lg px-3 py-2.5 text-left transition-colors", on ? "bg-accent" : "hover:bg-muted/60")}
              >
                <span className="flex items-center gap-2 font-medium">
                  {draftName(v.version)}
                  {best === v.version && <Star className="size-3.5 fill-current text-warning" aria-label="best draft" />}
                  {v.hard_candidate && <Badge tone="primary">Hard candidate</Badge>}
                  <span className="ml-auto">
                    <TierBadge tier={v.tier || verdict.tier} />
                  </span>
                </span>
                <span className="text-[13px] text-muted-foreground">
                  {[draftMode(v.mode), v.parent ? `from ${draftName(v.parent)}` : null, fmtTime(v.created_at)].filter(Boolean).join(" · ")}
                </span>
                <span className="text-[13px] text-muted-foreground">
                  {[
                    v.validated == null ? "Not checked yet" : v.validated ? "Checks passed" : "Checks failed",
                    qc ? `Review: ${qcLabel(qc.recommendation).toLowerCase()}` : null,
                    Array.isArray(problems) && problems.length ? `${problems.length} problems` : null,
                    (external ? rewardLine(trials, v.version) : countsLine(counts)) || null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
      <Card>
        <CardHeader>
          <CardTitle>Model tests · {draftName(sel.version)}</CardTitle>
          {best === sel.version && <Badge tone="warning">Best draft</Badge>}
          {sel.hard_candidate && <Badge tone="primary">Hard candidate · kept, never deleted</Badge>}
          {actions && (
            <div className="flex basis-full flex-wrap gap-2 pt-2">
              <StageActionButton id={id} req={{ action: "use_version", version: sel.version }} versions={nums} finished={finished} manual={manual}>
                <FastForward /> Continue with this draft…
              </StageActionButton>
              <StageActionButton id={id} req={{ action: "rerun_validate", version: sel.version }} versions={nums} variant="ghost" finished={finished}>
                <ListChecks /> Re-run checks…
              </StageActionButton>
              <StageActionButton id={id} req={{ action: "rerun_oracle", version: sel.version }} versions={nums} variant="ghost" finished={finished}>
                <FlaskConical /> Re-run reference solution check…
              </StageActionButton>
              <StageActionButton id={id} req={{ action: "rerun_ladder_stage", version: sel.version, stage: "luna_haiku" }} versions={nums} variant="ghost" finished={finished}>
                <Gauge /> Re-run a model-test step…
              </StageActionButton>
            </div>
          )}
        </CardHeader>
        <CardContent className="grid gap-4">
          {(() => {
            const { counts, derived } = draftCounts(sel, trials, live?.ladders?.[`v${sel.version}`]);
            return <ModelTests counts={counts} trials={trials} version={sel.version} recorded={sel.tier} derived={derived} external={external} effort={ladderEffort?.[`v${sel.version}`]} />;
          })()}
          {sel.hard_candidate && <ZeroPassAnalysis v={sel} />}
          <Downloads
            id={id}
            version={sel.version}
            items={
              imported
                ? [{ kind: "full", label: "Download task folder" }]
                : [
                    { kind: "clean", label: "Download clean package" },
                    { kind: "full", label: "Download full draft" },
                  ]
            }
          />
          {Array.isArray(parseJson(sel.problems)) && parseJson(sel.problems).length > 0 && (
            <Details label="Problems found in the checks">
              <ul className="ml-5 list-disc space-y-1 text-sm">
                {parseJson(sel.problems).map((p: any, i: number) => (
                  <li key={i}>{typeof p === "string" ? p : JSON.stringify(p)}</li>
                ))}
              </ul>
            </Details>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------- files
function TaskFiles({ id, versions, runs, hasQc, packages }: { id: string; versions: Row[]; runs: Row[]; hasQc: boolean; packages?: Row[] }) {
  const jobsByV = new Map<number, string[]>();
  for (const r of runs) jobsByV.set(r.version, [...(jobsByV.get(r.version) || []), ...((parseJson(r.jobs) || []) as string[])]);
  if (!versions.length && !hasQc) return <EmptyState title="No files yet">Files appear once the first draft is built.</EmptyState>;
  const link = (to: string, label: string) => (
    <Link to={to} className="inline-flex items-center gap-1.5 text-sm text-primary hover:underline">
      <FolderOpen className="size-4" /> {label}
    </Link>
  );
  return (
    <div className="grid gap-6">
      <PackagesCard id={id} packages={packages} />
      <Card className="divide-y">
        {[...versions].reverse().map((v) => {
          const jobs = [...new Set(jobsByV.get(v.version) || [])];
          return (
            <div key={v.version} className="grid gap-2 px-5 py-4">
              <p className="font-medium">{draftName(v.version)}</p>
              <div className="flex flex-wrap gap-x-5 gap-y-1">
                {v.path && link(filesLink(v.path), "Task folder")}
                {v.archive && link(filesLink(parentDir(v.archive)), "Archive")}
                {v.sha256 && (
                  <span className="text-[13px] text-muted-foreground" title={`SHA-256 ${v.sha256}`}>
                    Fingerprint <span className="font-mono">{String(v.sha256).slice(0, 12)}</span>
                  </span>
                )}
              </div>
              {jobs.length > 0 && (
                <Details label={`Model test runs (${jobs.length})`}>
                  <div className="flex flex-wrap gap-x-4 gap-y-1">
                    {jobs.map((j) => (
                      <Link key={j} to={filesLink(`/home/coder/pipeline/data/jobs/${j}`)} className="font-mono text-xs text-primary hover:underline">
                        {j}
                      </Link>
                    ))}
                  </div>
                </Details>
              )}
            </div>
          );
        })}
        {hasQc && <div className="px-5 py-4">{link(filesLink(`/home/coder/pipeline/data/store/qc/${id}`), "Quality review reports")}</div>}
      </Card>
      {runs.length > 0 && (
        <Details label={`Test run log (${runs.length})`}>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-4 font-medium">When</th>
                  <th className="py-2 pr-4 font-medium">Draft</th>
                  <th className="py-2 pr-4 font-medium">Model</th>
                  <th className="py-2 pr-4 font-medium">Solved</th>
                  <th className="py-2 font-medium">Not scored / blocked</th>
                </tr>
              </thead>
              <tbody>
                {[...runs].reverse().map((r) => (
                  <tr key={r.id} className="border-b last:border-0">
                    <td className="py-2 pr-4 whitespace-nowrap">{fmtTime(r.ts)}</td>
                    <td className="py-2 pr-4">{draftName(r.version)}</td>
                    <td className="py-2 pr-4">{r.model}</td>
                    <td className="py-2 pr-4 tabular-nums">
                      {r.passes} of {Number(r.passes || 0) + Number(r.fails || 0)}
                    </td>
                    <td className="py-2 tabular-nums">
                      {r.unscored || 0} / {r.blocked || 0}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Details>
      )}
    </div>
  );
}

