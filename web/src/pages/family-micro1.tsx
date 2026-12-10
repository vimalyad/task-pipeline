// Micro1 tab: where the task stands with Micro1 (Realm), each submission attempt, Realm's results, your run
// verdicts, reviewer points, and the actions to record them. GET /api/families/{id}/micro1 and friends.
import { Fragment, ReactNode, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Check, ClipboardPaste, ExternalLink, Flag, MessageSquarePlus, RotateCcw, Send, Upload } from "lucide-react";
import { api, ApiError, enc, errorText, filesLink, fmtTime, notAvailable, parseJson, plural, relTime, Row } from "@/lib/api";
import { draftName, humanize, MICRO1_STEPS, micro1Status, OUTCOMES, POINT_SOURCE, POINT_STATUS, REALISM_TIER, RUN_VERDICTS, tierLabel, Tone } from "@/lib/glossary";
import { act, keys, queryClient, useMicro1 } from "@/lib/query";
import { MODELS } from "@/lib/tiers";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input, Textarea } from "@/components/ui/basic";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, Select } from "@/components/ui/overlay";
import { ConfirmButton, Details, EmptyState, ErrorState, LoadingRows, NotAvailable } from "@/components/common";
import { CopyButton } from "./family-parts";
import { Downloads } from "@/components/downloads";

type DialogKind = "submit" | "paste" | "point" | "outcome" | "rework";
const RATIONALE_LABEL = "Your rationale — write it yourself (Micro1 requires your own words, no AI)";
/** Turn off writing assistants on fields Micro1 requires a person to write. */
const NO_ASSIST = { autoComplete: "off", "data-gramm": "false", "data-gramm_editor": "false", "data-enable-grammarly": "false", "data-lt-active": "false" } as const;

const resultsOf = (s: Row): Row => parseJson(s?.results) || {};
const findingsOf = (x: unknown): string[] => {
  const v = parseJson(x);
  if (Array.isArray(v)) return v.map((f) => (typeof f === "string" ? f : f?.text || f?.finding || f?.note || JSON.stringify(f)));
  return typeof v === "string" && v.trim() ? [v] : [];
};
const lines = (s: string) => s.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
const toneOfVerdict = (v?: string | null): Tone => {
  const x = String(v || "").toLowerCase();
  if (/^(pass|ok|good|accept)/.test(x)) return "success";
  if (/^(fail|reject|bad)/.test(x)) return "danger";
  return x ? "warning" : "neutral";
};

// ---------------------------------------------------------------- tab
/** Before submitting to Micro1: blocking items first (an AI pre-screen draft of the instruction must be rewritten in rv). */
function SubmitChecklist({ items }: { items: Row[] }) {
  if (!items.length) return null;
  const open = items.filter((c) => c.blocking && !c.done);
  return (
    <section aria-labelledby="m1-check" className={cn("rounded-xl px-5 py-4", open.length ? "bg-warning-soft" : "bg-muted")}>
      <h2 id="m1-check" className="text-[15px] font-semibold tracking-tight">
        {open.length ? "Before you submit" : "Ready to submit"}
      </h2>
      <ul className="mt-2 grid gap-1.5">
        {items.map((c) => (
          <li key={String(c.id)} className="flex items-start gap-2 text-sm">
            <span aria-hidden className={cn("mt-0.5 font-semibold", c.done ? "text-success" : "text-warning")}>
              {c.done ? "✓" : "!"}
            </span>
            <span>
              {c.blocking && !c.done && <span className="sr-only">Blocking: </span>}
              {String(c.text)}
              {c.blocking && !c.done && Array.isArray(c.versions) && c.versions.length > 0 && (
                <span className="text-muted-foreground"> ({c.versions.map((v: number) => `Draft ${v}`).join(", ")})</span>
              )}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function Micro1Tab({ id, versions, packages: familyPackages, best, legacy }: { id: string; versions: Row[]; packages?: Row[]; best: number | null; legacy?: boolean }) {
  const q = useMicro1(id);
  const [dialog, setDialog] = useState<DialogKind | null>(null);
  if (q.isLoading) return <LoadingRows rows={6} />;
  if (q.error && !q.data) return notAvailable(q.error) ? <NotAvailable what="The Micro1 review" onRetry={() => q.refetch()} /> : <ErrorState error={q.error} onRetry={() => q.refetch()} what="the Micro1 review" />;
  const d: Row = q.data || {};
  const subs: Row[] = [...(Array.isArray(d.submissions) ? d.submissions : [])].sort((a, b) => Number(b.attempt) - Number(a.attempt));
  const points: Row[] = Array.isArray(d.points) ? d.points : [];
  const status = String(d.status || (subs.length ? "submitted" : "not_submitted"));
  const has = subs.length > 0;
  // The server's own view first (packages with the advisory oracle note, next attempt, open points); the family detail as fallback.
  const packages: Row[] = Array.isArray(d.packages) ? d.packages : familyPackages || [];
  const nextAttempt = Number(d.next_attempt) || (Number(subs[0]?.attempt) || 0) + 1;
  const openPoints = d.open_points != null ? Number(d.open_points) : points.filter((p) => p.status === "open").length;
  const rework: Row | null = d.rework && typeof d.rework === "object" ? d.rework : null;
  const reworkQueued = rework?.status === "queued";
  const familyStatus = String(d.family_status || "");
  // POST /micro1/rework is only for finished (final or failed) tasks built by the pipeline.
  const reworkBlock = legacy
    ? "This task was built before the pipeline, so it can't be rebuilt here. Rework it by hand, then record the next attempt."
    : reworkQueued
      ? "A rework of this task is already waiting in Up next."
      : familyStatus && !["final", "failed"].includes(familyStatus)
        ? "A rework continues a finished task. This task is still running."
        : !has
          ? "Record a submission first"
          : "";
  const primary: DialogKind | null =
    status === "ready" ? null : status === "not_submitted" ? "submit" : status === "submitted" || status === "under_review" ? "paste" : status === "rework_requested" ? (reworkBlock ? "submit" : "rework") : null;
  const btn = (k: DialogKind, icon: ReactNode, label: string, needsSub = true, block = "") => (
    <Button key={k} variant={primary === k ? "default" : "outline"} size="sm" disabled={(needsSub && !has) || !!block} title={block || (needsSub && !has ? "Record a submission first" : undefined)} onClick={() => setDialog(k)}>
      {icon} {label}
    </Button>
  );
  const unattached = points.filter((p) => p.attempt == null || !subs.some((s) => Number(s.attempt) === Number(p.attempt)));
  const versionNums = versions.map((v) => Number(v.version));
  const packaged = [...packages].sort((a, b) => Number(b.version) - Number(a.version))[0]?.version;
  // "Ready" means a clean package newer than the last submission: the server names it as ready_version.
  const rvVersion: number | null = d.ready_version != null ? Number(d.ready_version) : (packaged ?? best ?? versionNums[versionNums.length - 1] ?? null);
  const rvPackage = packages.find((x) => Number(x.version) === rvVersion);

  return (
    <div className="grid gap-6">
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale what="the Micro1 review" /> : null}
      <SubmitChecklist items={Array.isArray(d.checklist) ? d.checklist : []} />
      <section aria-labelledby="m1-status" className="grid gap-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 id="m1-status" className="text-[15px] font-semibold tracking-tight">
              Micro1 review
            </h2>
            <p className="text-[13px] text-muted-foreground">
              {has ? (
                <>
                  {plural(subs.length, "attempt")} on Realm ·{" "}
                  <span className={cn(openPoints > 0 && "font-medium text-warning")}>{plural(openPoints, "open point")}</span>
                  {` · the next one is attempt ${nextAttempt}`}
                </>
              ) : (
                "Not on Realm yet. Record the submission once you've uploaded the package."
              )}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {btn("submit", <Upload />, "Record a submission", false)}
            {btn("paste", <ClipboardPaste />, "Paste results from Realm")}
            {btn("point", <MessageSquarePlus />, "Add reviewer point")}
            {btn("outcome", <Flag />, "Set outcome")}
            {btn("rework", <RotateCcw />, "Send back for rework", true, reworkBlock)}
          </div>
        </div>
        <Micro1Steps status={status} />
        {status === "ready" && rvVersion != null && (
          <div className="grid gap-1 rounded-lg bg-primary-soft/60 px-4 py-3">
            <p className="text-sm">
              <span className="font-medium">{draftName(rvVersion)} is ready to submit</span>
              <span className="text-muted-foreground">{has ? ` as attempt ${nextAttempt}: its clean package is newer than the last submission.` : "."} Download it, then carry it into rv.</span>
            </p>
            {rvPackage?.oracle_advisory && (
              <p className="text-[13px] text-warning">
                Check this with <code className="font-mono text-xs">rv oracle</code> on a Docker host: our reference solution check on the clean package is only a guide{rvPackage.oracle_runs ? ` (it passed ${rvPackage.oracle_passes ?? 0} of ${rvPackage.oracle_runs})` : ""}.
              </p>
            )}
            <Downloads id={id} version={rvVersion} items={[{ kind: "clean", label: "Download for rv", primary: true }]} />
          </div>
        )}
        {status === "rework_requested" && legacy && (
          <p className="rounded-lg bg-warning-soft px-4 py-3 text-sm">
            <span className="font-medium">Micro1 asked for changes.</span> <span className="text-muted-foreground">This task was built before the pipeline, so the rework is done by hand. When the revised package is on Realm, record it as attempt {nextAttempt}.</span>
          </p>
        )}
        {rework && <ReworkNote r={rework} />}
      </section>

      <PrescreenCompare p={parseJson(d.prescreen_vs_realm)} />

      {has ? (
        <div className="grid gap-4">
          {subs.map((s, i) => (
            <AttemptCard key={s.attempt} id={id} s={s} points={points.filter((p) => Number(p.attempt) === Number(s.attempt))} latest={i === 0} />
          ))}
        </div>
      ) : (
        <EmptyState title="Nothing submitted yet" icon={<Upload />}>
          When a draft's clean package is ready, upload it to Realm, then use “Record a submission” with the Realm task ID. Realm's results, your run verdicts and the reviewer's points then appear here.
        </EmptyState>
      )}
      {unattached.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Other points</CardTitle>
          </CardHeader>
          <CardContent>
            <Points id={id} points={unattached} />
          </CardContent>
        </Card>
      )}

      <RecordSubmission id={id} open={dialog === "submit"} onOpenChange={(o) => setDialog(o ? "submit" : null)} versions={versionNums} packages={packages} best={d.ready_version ?? best} nextAttempt={nextAttempt} />
      <PasteResults id={id} open={dialog === "paste"} onOpenChange={(o) => setDialog(o ? "paste" : null)} subs={subs} />
      <AddPoint id={id} open={dialog === "point"} onOpenChange={(o) => setDialog(o ? "point" : null)} subs={subs} />
      <SetOutcome id={id} open={dialog === "outcome"} onOpenChange={(o) => setDialog(o ? "outcome" : null)} subs={subs} />
      <Rework id={id} open={dialog === "rework"} onOpenChange={(o) => setDialog(o ? "rework" : null)} subs={subs} openPoints={openPoints} nextAttempt={nextAttempt} />
    </div>
  );
}

const inv = (id: string) => [keys.micro1(id), keys.family(id), keys.events(id)];

/** The rework item in Up next for this task (`rework` from GET /micro1: the latest queue item of kind rework). */
function ReworkNote({ r }: { r: Row }) {
  const rw: Row = parseJson(r.rework) || {};
  const st = String(r.status || "");
  const n = Array.isArray(rw.points) ? rw.points.length : 0;
  const f = Array.isArray(rw.qc_findings) ? rw.qc_findings.length : 0;
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg bg-muted/60 px-4 py-3 text-sm">
      <Badge tone="warning">
        <RotateCcw /> Rework
      </Badge>
      <span>
        {st === "queued" ? `Waiting in Up next${r.position ? ` at number ${r.position}` : ""}` : st === "started" ? `Started ${relTime(r.started_at)}: it builds a new draft from Draft ${rw.version ?? r.version ?? "?"}` : st === "removed" ? "Removed from Up next" : humanize(st)}
        {rw.attempt != null ? ` · after attempt ${rw.attempt}` : ""}
        {n || f ? ` · ${plural(n, "point")}${f ? `, ${plural(f, "Realm finding")}` : ""} to fix` : ""}
      </span>
      <Link to="/queue" className="text-primary hover:underline">
        Open Up next
      </Link>
    </p>
  );
}

// ---------------------------------------------------------------- status strip
function Micro1Steps({ status }: { status: string }) {
  const at = status === "accepted" || status === "rejected" ? 5 : Math.max(0, MICRO1_STEPS.findIndex((s) => s.key === status));
  const end = status === "accepted" ? "Accepted" : status === "rejected" ? "Rejected" : "Accepted / Rejected";
  const now = micro1Status(status);
  return (
    <div className="grid gap-2">
      <ol className="grid grid-cols-6 gap-1.5" aria-label={`Micro1 status: ${now.label} (step ${at + 1} of 6)`}>
        {MICRO1_STEPS.map((s, i) => {
          const done = i < at;
          const cur = i === at;
          const bar = cur ? (status === "rejected" ? "bg-danger" : status === "accepted" ? "bg-success" : status === "rework_requested" ? "bg-warning" : "bg-primary") : done ? "bg-foreground/70" : "bg-border-strong";
          return (
            <li key={s.key} className="grid min-w-0 gap-1.5" aria-current={cur ? "step" : undefined}>
              <span className={cn("h-1 rounded-full", bar)} />
              <span className={cn("hidden items-center gap-1 text-xs sm:flex", cur ? "font-medium text-foreground" : done ? "text-muted-foreground" : "text-subtle")}>
                {done && <Check className="size-3 shrink-0" />}
                <span className="truncate">{i === 5 ? end : s.label}</span>
              </span>
            </li>
          );
        })}
      </ol>
      <p className="text-sm sm:hidden">
        <span className="text-muted-foreground">Now: </span>
        {now.label}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------- pre-screen vs Micro1
type Pair = { passes: number | null; total: number | null };
function pair(x: unknown, p?: unknown, t?: unknown): Pair {
  const o = x && typeof x === "object" ? (x as Row) : {};
  const n = (v: unknown) => (v == null || v === "" || isNaN(Number(v)) ? null : Number(v));
  return { passes: n(o.passes ?? p), total: n(o.total ?? o.attempts ?? t) };
}
export function normCompare(p: Row | null) {
  if (!p || typeof p !== "object") return null;
  const src: Row = p.models || p.per_model || p.runs || p;
  const rows = MODELS.map((m) => {
    const r: Row | undefined = src[m.key];
    if (!r || typeof r !== "object") return null;
    const ours = pair(r.ours ?? r.our ?? r.prescreen ?? r.pre_screen, r.our_passes ?? r.ours_passes ?? r.prescreen_passes, r.our_total ?? r.ours_total ?? r.prescreen_total);
    const theirs = pair(r.realm ?? r.theirs ?? r.micro1, r.realm_passes ?? r.their_passes ?? r.theirs_passes, r.realm_total ?? r.their_total ?? r.theirs_total);
    const mismatch = r.mismatch != null ? !!r.mismatch : ours.passes != null && theirs.passes != null && ours.passes !== theirs.passes;
    return { m, ours, theirs, mismatch };
  }).filter((x): x is NonNullable<typeof x> => !!x);
  // The server shape: {ours: {tier, tier_override}, realm: {tier}} with "" for "none"; older shapes kept as fallbacks.
  const t: Row = (typeof p.tier === "object" && p.tier) || (typeof p.tiers === "object" && p.tiers) || {};
  const str = (x: unknown) => (x == null || x === "" || typeof x === "object" ? null : String(x));
  const ourTier = str(p.ours?.tier) ?? str(p.our_tier ?? p.ours_tier ?? p.prescreen_tier ?? t.ours ?? t.our ?? t.prescreen);
  const realmTier = str(p.realm?.tier) ?? str(p.realm_tier ?? p.their_tier ?? t.realm ?? t.theirs);
  const ov: Row = parseJson(p.ours?.tier_override) || {};
  const override = ov && ov.tier ? String(ov.tier) : null;
  const tierMismatch = p.tier_mismatch != null ? !!p.tier_mismatch : !!ourTier && !!realmTier && ourTier !== realmTier;
  const realmRuns = rows.filter((r) => r.theirs.passes != null).length;
  if (!rows.length && !ourTier && !realmTier) return null;
  return { rows: rows.filter((r) => r.ours.passes != null || r.theirs.passes != null), ourTier, realmTier, override, tierMismatch, realmRuns, attempt: p.attempt ?? null, version: p.compared_version ?? p.version ?? null, submittedOutside: p.attempt != null && p.version == null };
}
const fmtPair = (x: Pair) => (x.passes == null ? "—" : `${x.passes}${x.total != null ? ` of ${x.total}` : ""}`);

function PrescreenCompare({ p }: { p: Row | null }) {
  const c = normCompare(p);
  if (!c) return null;
  const n = c.rows.filter((r) => r.mismatch).length + (c.tierMismatch ? 1 : 0);
  const which = [c.version != null ? `our model tests on ${draftName(c.version)}` : "our model tests", c.attempt != null ? `Realm's runs for attempt ${c.attempt}` : "Realm's runs"].join(", against ");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Pre-screen vs Micro1</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          How often each model solved it: {which}.{" "}
          {!c.realmRuns ? "Realm's runs aren't recorded yet; paste them from Realm to compare." : n ? `${plural(n, "difference")} highlighted.` : "They agree."}
          {c.submittedOutside ? ` The submitted package came from outside the pipeline, so ours is the task's best draft.` : ""}
        </p>
      </CardHeader>
      <CardContent>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs text-muted-foreground">
                <th className="py-2 pr-4 font-medium">Model</th>
                <th className="py-2 pr-4 font-medium">Our pre-screen</th>
                <th className="py-2 pr-4 font-medium">Realm</th>
                <th className="py-2 font-medium">
                  <span className="sr-only">Match</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {c.rows.map((r) => (
                <tr key={r.m.key} className={cn("border-b last:border-0", r.mismatch && "bg-warning-soft")}>
                  <td className="py-2 pr-4 pl-2">{r.m.label}</td>
                  <td className="py-2 pr-4 tabular-nums">{fmtPair(r.ours)}</td>
                  <td className="py-2 pr-4 tabular-nums">{fmtPair(r.theirs)}</td>
                  <td className="py-2 pr-2 text-right">{r.mismatch ? <Badge tone="warning">Differs</Badge> : r.theirs.passes == null || r.ours.passes == null ? <span className="text-[13px] text-subtle">Not run on both</span> : <span className="text-[13px] text-subtle">Same</span>}</td>
                </tr>
              ))}
              {(c.ourTier || c.realmTier) && (
                <tr className={cn(c.tierMismatch && "bg-warning-soft")}>
                  <td className="py-2 pr-4 pl-2 font-medium">Difficulty</td>
                  <td className="py-2 pr-4">
                    {c.ourTier ? tierLabel(String(c.ourTier)) : "—"}
                    {c.override && <span className="ml-1 text-[13px] text-muted-foreground">(set by you: {tierLabel(c.override)})</span>}
                  </td>
                  <td className="py-2 pr-4">{c.realmTier ? tierLabel(String(c.realmTier)) : "—"}</td>
                  <td className="py-2 pr-2 text-right">{c.tierMismatch ? <Badge tone="warning">Differs</Badge> : <span className="text-[13px] text-subtle">Same</span>}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- one attempt
function AttemptCard({ id, s, points, latest }: { id: string; s: Row; points: Row[]; latest: boolean }) {
  const r = resultsOf(s);
  const runs: Row = parseJson(r.runs) || {};
  const oracle: Row | null = parseJson(r.oracle);
  const qc: Row = parseJson(r.qc) || {};
  const out = s.outcome ? micro1Status(s.outcome) : null;
  const runLine = MODELS.filter((m) => runs[m.key]).map((m) => ({ m, c: runs[m.key] as Row }));
  const notes = typeof r.notes === "string" ? r.notes.trim() : "";
  const hasResults = !!oracle || runLine.length > 0 || Object.keys(qc).length > 0 || !!notes;
  const body = (
    <div className="grid gap-5">
      <section className="grid gap-1.5" aria-label="Realm's results">
        <h3 className="text-[13px] font-semibold">Realm's results</h3>
        {!hasResults && <p className="text-sm text-muted-foreground">Nothing recorded yet. When Realm has run it, use “Paste results from Realm”.</p>}
        {oracle && (
          <p className="text-sm">
            <span className="text-muted-foreground">Reference solution check: </span>
            {oracle.passed == null ? "not reported" : oracle.passed ? <span className="text-success">passed</span> : <span className="text-danger">failed</span>}
            {oracle.score != null && !isNaN(Number(oracle.score)) && <span className="text-muted-foreground tabular-nums"> · score {Number(oracle.score).toFixed(2)}</span>}
          </p>
        )}
        {notes && <p className="text-sm whitespace-pre-wrap"><span className="text-muted-foreground">Notes: </span>{notes}</p>}
        {runLine.length > 0 && (
          <p className="text-[15px]">
            {runLine.map(({ m, c }, i) => (
              <Fragment key={m.key}>
                {i > 0 && <span className="mx-2 text-subtle">·</span>}
                <span title={m.full}>
                  {m.label}{" "}
                  <span className="font-medium tabular-nums">
                    {Number(c.passes ?? 0)}/{Number(c.total ?? c.attempts ?? m.attempts)}
                  </span>
                </span>
              </Fragment>
            ))}
            <span className="ml-2 text-[13px] text-muted-foreground">solved on Realm</span>
          </p>
        )}
      </section>
      {Object.keys(qc).length > 0 && <QcPanels id={id} attempt={Number(s.attempt)} qc={qc} />}
      <RunVerdicts id={id} attempt={Number(s.attempt)} results={r} />
      <section className="grid gap-2" aria-label="Reviewer points">
        <h3 className="text-[13px] font-semibold">Reviewer points {points.length > 0 && <span className="font-normal text-muted-foreground tabular-nums">{points.length}</span>}</h3>
        {points.length ? <Points id={id} points={points} /> : <p className="text-sm text-muted-foreground">No points for this attempt. Add one with “Add reviewer point”.</p>}
      </section>
    </div>
  );
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Attempt {s.attempt}
          {out && <Badge tone={out.tone}>{out.label}</Badge>}
        </CardTitle>
        <span className="text-[13px] text-muted-foreground">{fmtTime(s.submitted_at)}</span>
        <div className="flex basis-full flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-muted-foreground">
          <span className="inline-flex items-center gap-1">
            Realm task <span className="font-mono text-xs text-foreground">{s.realm_task_id || "—"}</span>
            {s.realm_task_id && <CopyButton text={String(s.realm_task_id)} label="Copy the Realm task ID" />}
          </span>
          {s.realm_url && (
            <a href={String(s.realm_url)} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-primary hover:underline">
              Open in Realm <ExternalLink className="size-3.5" />
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          )}
          <span title={s.package_path || undefined}>
            {s.version != null ? `from ${draftName(s.version)}` : "from a package made outside the pipeline"}
            {s.package_path && (
              <>
                {" · "}
                <Link to={filesLink(String(s.package_path))} className="text-primary hover:underline">
                  package files
                </Link>
              </>
            )}
          </span>
          {s.rework_queue_item_id && (
            <span className="inline-flex items-center gap-1">
              <RotateCcw className="size-3.5" /> sent back for rework
            </span>
          )}
          {s.package_sha256 && (
            <span className="inline-flex items-center gap-1" title={`SHA-256 ${s.package_sha256}`}>
              Package fingerprint <span className="font-mono text-xs">{String(s.package_sha256).slice(0, 12)}</span>
              <CopyButton text={String(s.package_sha256)} label="Copy the package fingerprint" />
            </span>
          )}
        </div>
      </CardHeader>
      <CardContent className="grid gap-4">
        {s.note && <p className="text-[13px] whitespace-pre-wrap text-muted-foreground">{String(s.note)}</p>}
        {latest ? body : <Details label="Show this attempt">{body}</Details>}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- quality review panels (Realm's)
function QcPanels({ id, attempt, qc }: { id: string; attempt: number; qc: Row }) {
  const pq: Row = parseJson(qc.prompt_quality) || {};
  const re: Row = parseJson(qc.realism) || {};
  const sc: Row = parseJson(qc.scope) || {};
  const [reason, setReason] = useState(String(re.override_reason || ""));
  const [busy, setBusy] = useState(false);
  useEffect(() => setReason(String(re.override_reason || "")), [re.override_reason]);
  const saveReason = async () => {
    setBusy(true);
    // The server deep-merges results, so only the changed field is sent.
    await act(() => api.put(`/api/families/${enc(id)}/micro1/submissions/${attempt}/results`, { qc: { realism: { override_reason: reason.trim() || null } } }), {
      loading: "Saving…",
      success: "Override reason saved",
      invalidate: inv(id),
    });
    setBusy(false);
  };
  const panel = (title: string, verdict: ReactNode, findings: string[], extra?: ReactNode) => (
    <div className="grid content-start gap-2 rounded-lg bg-muted/60 px-4 py-3">
      <p className="flex flex-wrap items-center justify-between gap-2 text-sm font-medium">
        {title} {verdict}
      </p>
      {findings.length ? (
        <ul className="ml-4 list-disc space-y-1 text-[13px]">
          {findings.map((f, i) => (
            <li key={i}>{f}</li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-muted-foreground">No findings.</p>
      )}
      {extra}
    </div>
  );
  const v = (x?: string) => (x ? <Badge tone={toneOfVerdict(x)}>{humanize(x)}</Badge> : <span className="text-[13px] font-normal text-subtle">Not reported</span>);
  const tier = re.tier != null ? String(re.tier) : "";
  return (
    <section className="grid gap-2" aria-label="Realm's quality review">
      <h3 className="text-[13px] font-semibold">Realm's quality review</h3>
      <div className="grid items-start gap-3 md:grid-cols-3">
        {panel("Prompt quality", v(pq.verdict), findingsOf(pq.findings))}
        {panel(
          "Realism",
          tier ? (
            <span className="flex flex-wrap items-center gap-1.5">
              <Badge tone={tier === "1" ? "success" : tier === "2" ? "warning" : "danger"}>{REALISM_TIER[tier] || `Tier ${tier}`}</Badge>
              {re.verdict && <Badge tone={toneOfVerdict(re.verdict)}>{humanize(String(re.verdict))}</Badge>}
            </span>
          ) : (
            v(re.verdict)
          ),
          findingsOf(re.findings),
          <div className="grid gap-1.5 pt-1">
            <label htmlFor={`ovr-${attempt}`} className="text-xs font-medium">
              Override reason (if you disagree with the tier)
            </label>
            <Textarea id={`ovr-${attempt}`} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} className="min-h-14 text-[13px]" {...NO_ASSIST} />
            {reason.trim() !== String(re.override_reason || "").trim() && (
              <Button size="sm" variant="outline" className="justify-self-start" disabled={busy} onClick={saveReason}>
                Save reason
              </Button>
            )}
          </div>,
        )}
        {panel("Scope", v(sc.verdict), findingsOf(sc.findings))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- run verdicts (written by you)
type Slot = { model: string; run_ref: string; verdict: string; rationale: string };
export function slotsOf(results: Row): Slot[] {
  const runs: Row = parseJson(results.runs) || {};
  const saved: Row[] = Array.isArray(results.run_verdicts) ? results.run_verdicts : [];
  const out: Slot[] = [];
  for (const m of MODELS) {
    const total = Number(runs[m.key]?.total ?? runs[m.key]?.attempts ?? 0);
    // run_ref is Realm's run id or number; the slots are numbered 1..total per model, as Realm numbers them.
    for (let i = 1; i <= total; i++) {
      const ref = String(i);
      const x = saved.find((v) => v.model === m.key && String(v.run_ref) === ref);
      out.push({ model: m.key, run_ref: ref, verdict: x?.verdict || "", rationale: x?.rationale || "" });
    }
  }
  for (const v of saved) if (!out.some((s) => s.model === v.model && s.run_ref === String(v.run_ref))) out.push({ model: String(v.model), run_ref: String(v.run_ref), verdict: v.verdict || "", rationale: v.rationale || "" });
  return out;
}
function RunVerdicts({ id, attempt, results }: { id: string; attempt: number; results: Row }) {
  // Keyed on the saved content, not object identity, so typing isn't reset by a refresh that changed nothing.
  const savedJson = JSON.stringify(slotsOf(results));
  const saved = useMemo(() => JSON.parse(savedJson) as Slot[], [savedJson]);
  const [slots, setSlots] = useState<Slot[]>(saved);
  const [busy, setBusy] = useState(false);
  useEffect(() => setSlots(saved), [saved]);
  if (!saved.length)
    return (
      <section className="grid gap-1.5">
        <h3 className="text-[13px] font-semibold">Run verdicts</h3>
        <p className="text-sm text-muted-foreground">Once Realm's model runs are recorded, you mark each run here as a true or false pass or fail, with your reason.</p>
      </section>
    );
  const dirty = JSON.stringify(slots) !== JSON.stringify(saved);
  const set = (i: number, patch: Partial<Slot>) => setSlots(slots.map((s, j) => (j === i ? { ...s, ...patch } : s)));
  const done = slots.filter((s) => s.verdict && s.rationale.trim()).length;
  const save = async () => {
    setBusy(true);
    const run_verdicts = slots.filter((s) => s.verdict || s.rationale.trim()).map((s) => ({ model: s.model, run_ref: s.run_ref, verdict: s.verdict || null, rationale: s.rationale }));
    await act(() => api.put(`/api/families/${enc(id)}/micro1/submissions/${attempt}/results`, { run_verdicts }), { loading: "Saving verdicts…", success: "Run verdicts saved", invalidate: inv(id) });
    setBusy(false);
  };
  const m = (k: string) => MODELS.find((x) => x.key === k)?.label || humanize(k);
  return (
    <section className="grid gap-2" aria-label="Run verdicts">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-[13px] font-semibold">
          Run verdicts <span className="font-normal text-muted-foreground tabular-nums">{done} of {slots.length} done</span>
        </h3>
        <p className="text-xs text-muted-foreground">Nothing here is filled in for you.</p>
      </div>
      <Details label={done === slots.length ? "Show the verdicts" : "Write the verdicts"} defaultOpen={done < slots.length}>
        <ol className="grid gap-4">
          {slots.map((s, i) => (
            <li key={`${s.model}-${s.run_ref}`} className="grid gap-2 border-b pb-4 last:border-0 last:pb-0 md:grid-cols-[12rem_minmax(0,1fr)] md:gap-4">
              <div className="grid content-start gap-1.5">
                <p className="text-sm font-medium">
                  {m(s.model)} · run {s.run_ref}
                </p>
                <Select
                  value={s.verdict || "none"}
                  onValueChange={(v) => set(i, { verdict: v === "none" ? "" : v })}
                  label={`Verdict for ${m(s.model)} run ${s.run_ref}`}
                  className="w-full"
                  options={[{ value: "none", label: "Choose a verdict" }, ...RUN_VERDICTS]}
                />
              </div>
              <div className="grid gap-1.5">
                <label htmlFor={`rat-${attempt}-${i}`} className="text-xs font-medium">
                  {RATIONALE_LABEL}
                </label>
                <Textarea id={`rat-${attempt}-${i}`} rows={3} value={s.rationale} onChange={(e) => set(i, { rationale: e.target.value })} {...NO_ASSIST} />
              </div>
            </li>
          ))}
        </ol>
        <div className="mt-4 flex items-center justify-end gap-2">
          {dirty && (
            <Button variant="ghost" size="sm" onClick={() => setSlots(saved)}>
              Discard
            </Button>
          )}
          <Button variant="outline" size="sm" disabled={!dirty || busy} onClick={save}>
            {busy ? "Saving…" : "Save verdicts"}
          </Button>
        </div>
      </Details>
    </section>
  );
}

// ---------------------------------------------------------------- reviewer points
function Points({ id, points }: { id: string; points: Row[] }) {
  return (
    <ul className="divide-y">
      {points.map((p) => (
        <PointItem key={p.id} id={id} p={p} />
      ))}
    </ul>
  );
}
function PointItem({ id, p }: { id: string; p: Row }) {
  const [replying, setReplying] = useState(false);
  const [reply, setReply] = useState("");
  const [busy, setBusy] = useState(false);
  const st = POINT_STATUS[String(p.status)] || { label: humanize(String(p.status || "open")), tone: "neutral" as Tone };
  const put = (body: Row, success: string) =>
    act(() => api.put(`/api/families/${enc(id)}/micro1/points/${enc(String(p.id))}`, body), { loading: "Saving…", success, invalidate: inv(id) });
  const setStatus = (status: string) => {
    queryClient.setQueryData<Row>(keys.micro1(id), (d) => (d && Array.isArray(d.points) ? { ...d, points: d.points.map((x: Row) => (x.id === p.id ? { ...x, status } : x)) } : d));
    put({ status }, `Marked ${POINT_STATUS[status]?.label.toLowerCase() || status}`);
  };
  const send = async () => {
    setBusy(true);
    const r = await put({ reply: reply.trim(), ...(p.status === "open" ? { status: "replied" } : {}) }, "Reply saved");
    setBusy(false);
    if (r.ok) {
      setReplying(false);
      setReply("");
    }
  };
  return (
    <li className="grid gap-2 py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1 basis-72">
          <p className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
            <Badge tone={st.tone}>{st.label}</Badge>
            <span>{POINT_SOURCE[String(p.source)] || humanize(String(p.source || "reviewer"))}</span>
            {p.ts && <span>{fmtTime(p.ts)}</span>}
          </p>
          <p className="mt-1 text-sm whitespace-pre-wrap">{p.text}</p>
          {p.reply && (
            <p className="mt-2 border-l-2 pl-3 text-sm whitespace-pre-wrap text-muted-foreground">
              <span className="text-xs font-medium text-foreground">Your reply: </span>
              {p.reply}
            </p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Select value={String(p.status || "open")} onValueChange={setStatus} label="Point status" className="h-8 w-36" options={Object.entries(POINT_STATUS).map(([value, x]) => ({ value, label: x.label }))} />
          <Button variant="ghost" size="sm" onClick={() => setReplying(!replying)} aria-expanded={replying}>
            <Send /> Reply
          </Button>
        </div>
      </div>
      {replying && (
        <div className="grid gap-2">
          <label htmlFor={`rep-${p.id}`} className="text-xs font-medium">
            Your reply (in your own words)
          </label>
          <Textarea id={`rep-${p.id}`} rows={3} value={reply} onChange={(e) => setReply(e.target.value)} {...NO_ASSIST} />
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setReplying(false)}>
              Cancel
            </Button>
            <Button variant="outline" size="sm" disabled={busy || !reply.trim()} onClick={send}>
              {busy ? "Saving…" : "Save reply"}
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}

// ---------------------------------------------------------------- dialogs
function AttemptSelect({ subs, value, onChange, id }: { subs: Row[]; value: string; onChange: (v: string) => void; id: string }) {
  return (
    <Field label="Attempt" htmlFor={id}>
      <Select id={id} value={value} onValueChange={onChange} label="Attempt" className="w-full" options={subs.map((s) => ({ value: String(s.attempt), label: `Attempt ${s.attempt} · ${draftName(s.version)}${s.realm_task_id ? ` · ${s.realm_task_id}` : ""}` }))} />
    </Field>
  );
}
const useAttempt = (subs: Row[], open: boolean) => {
  const [a, setA] = useState("");
  const first = String(subs[0]?.attempt ?? "");
  useEffect(() => {
    if (open) setA(first);
    // Only when the dialog opens, so a refresh doesn't change your choice.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  return [a, setA] as const;
};
const today = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

const OUTSIDE = "outside";
function RecordSubmission({ id, open, onOpenChange, versions, packages, best, nextAttempt }: { id: string; open: boolean; onOpenChange: (o: boolean) => void; versions: number[]; packages: Row[]; best: number | null; nextAttempt: number }) {
  const [taskId, setTaskId] = useState("");
  const [url, setUrl] = useState("");
  const [ver, setVer] = useState("");
  const [pkgPath, setPkgPath] = useState("");
  const [note, setNote] = useState("");
  const [date, setDate] = useState(today());
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setTaskId("");
    setUrl("");
    setNote("");
    setPkgPath("");
    setDate(today());
    const pk = [...packages].sort((a, b) => Number(b.version) - Number(a.version))[0]?.version;
    setVer(String(best ?? pk ?? versions[versions.length - 1] ?? OUTSIDE));
    // Only when the dialog opens, so a refresh doesn't clear what you typed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const outside = ver === OUTSIDE;
  const pkg = outside ? undefined : packages.find((p) => String(p.version) === ver);
  const idOk = /^[0-9]{1,12}$/.test(taskId.trim());
  const urlOk = !url.trim() || /^https:\/\/\S+$/.test(url.trim());
  const save = async () => {
    setBusy(true);
    const body: Row = { realm_task_id: taskId.trim(), version: outside ? null : Number(ver) };
    if (outside && pkgPath.trim()) body.package_path = pkgPath.trim();
    if (url.trim()) body.realm_url = url.trim();
    if (note.trim()) body.note = note.trim();
    if (date) body.submitted_at = new Date(`${date}T12:00:00`).toISOString();
    const r = await act(() => api.post(`/api/families/${enc(id)}/micro1/submissions`, body) as Promise<Row>, {
      loading: "Recording the submission…",
      success: (x: Row) => `Attempt ${x?.attempt ?? nextAttempt} recorded${x?.package_sha256 ? `; package fingerprint ${String(x.package_sha256).slice(0, 12)}` : x?.note ? ` (${x.note})` : ""}`,
      invalidate: [...inv(id), keys.families],
    });
    setBusy(false);
    if (r.ok) onOpenChange(false);
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby="rs-desc">
        <DialogTitle>Record a submission</DialogTitle>
        <DialogDescription id="rs-desc">Note what you uploaded to Realm. This is attempt {nextAttempt}. Nothing is sent to Realm from here.</DialogDescription>
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <Field label="Realm task ID" htmlFor="rs-id" hint="The number in the Realm task's address.">
            <Input id="rs-id" required inputMode="numeric" value={taskId} onChange={(e) => setTaskId(e.target.value)} spellCheck={false} className="font-mono text-[13px]" aria-invalid={!!taskId.trim() && !idOk} />
          </Field>
          {taskId.trim() && !idOk && <p className="text-[13px] text-danger">Use the number only, for example 11605.</p>}
          <Field label="Link (optional)" htmlFor="rs-url">
            <Input id="rs-url" type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" spellCheck={false} aria-invalid={!urlOk} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="What you uploaded" htmlFor="rs-v">
              <Select
                id="rs-v"
                value={ver}
                onValueChange={setVer}
                label="What you uploaded"
                className="w-full"
                options={[...[...versions].reverse().map((v) => ({ value: String(v), label: `${draftName(v)}${packages.some((p) => Number(p.version) === v) ? " · clean package" : ""}` })), { value: OUTSIDE, label: "A package made outside the pipeline" }]}
              />
            </Field>
            <Field label="Submitted on" htmlFor="rs-d">
              <Input id="rs-d" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            </Field>
          </div>
          {outside && (
            <Field label="Package folder (optional)" htmlFor="rs-pp" hint="Under ~/evals/tasks, ~/runs/tasks or the pipeline's packages folder. Its fingerprint is recorded.">
              <Input id="rs-pp" value={pkgPath} onChange={(e) => setPkgPath(e.target.value)} spellCheck={false} className="font-mono text-xs" placeholder="/home/coder/evals/tasks/ready/…" />
            </Field>
          )}
          {!outside && ver && (
            pkg ? (
              <p className="text-[13px] text-muted-foreground">The fingerprint of {draftName(ver)}'s clean package is recorded with the attempt, so you can check later that it's what you uploaded.</p>
            ) : (
              <p className="text-[13px] text-warning">{draftName(ver)} has no clean package, so no fingerprint is recorded. Make sure you uploaded the right files.</p>
            )
          )}
          {pkg?.oracle_advisory && <p className="text-[13px] text-warning">Check this with rv oracle on a Docker host before submitting: our check on the clean package is only a guide.</p>}
          <Field label="Note (optional)" htmlFor="rs-n">
            <Textarea id="rs-n" rows={2} value={note} onChange={(e) => setNote(e.target.value)} />
          </Field>
          <DialogFooter>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || !idOk || !urlOk || !ver}>
              {busy ? "Recording…" : "Record submission"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// Suggestion form state (everything as text so empty means "not in the pasted text").
type RunForm = Record<string, { passes: string; total: string }>;
type PointForm = { text: string; source: string; include: boolean };
type QcForm = { pq_verdict: string; pq_findings: string; re_tier: string; re_findings: string; sc_verdict: string; sc_findings: string };
const emptyQc: QcForm = { pq_verdict: "", pq_findings: "", re_tier: "none", re_findings: "", sc_verdict: "", sc_findings: "" };

function PasteResults({ id, open, onOpenChange, subs }: { id: string; open: boolean; onOpenChange: (o: boolean) => void; subs: Row[] }) {
  const [attempt, setAttempt] = useAttempt(subs, open);
  const [text, setText] = useState("");
  const [step, setStep] = useState<"paste" | "check">("paste");
  const [busy, setBusy] = useState(false);
  const [runs, setRuns] = useState<RunForm>({});
  const [oracle, setOracle] = useState("none");
  const [qc, setQc] = useState<QcForm>(emptyQc);
  const [pts, setPts] = useState<PointForm[]>([]);
  const [score, setScore] = useState("");
  const [notes, setNotes] = useState("");
  const [how, setHow] = useState<{ method: string; model: string | null; dropped: number }>({ method: "", model: null, dropped: 0 });
  useEffect(() => {
    if (open) setStep("paste");
  }, [open]);
  const read = async () => {
    setBusy(true);
    const r = await act(() => api.post(`/api/families/${enc(id)}/micro1/parse`, { text }) as Promise<Row>, {
      loading: "Reading the pasted text…",
      success: "Read. Check every field before saving.",
      error: (e) => (e instanceof ApiError && e.status === 409 ? `Not read: ${e.message || "the BetterRate budget doesn't allow it"}. Fill in the results by hand instead.` : errorText(e)),
    });
    setBusy(false);
    if (!r.ok) return;
    // POST /micro1/parse -> {suggestion: {runs, qc, points, run_verdicts}, method, model, dropped, saved: false}.
    const res: Row = r.data || {};
    const s: Row = parseJson(res.suggestion) || res;
    setHow({ method: String(res.method || ""), model: res.model ? String(res.model) : null, dropped: Array.isArray(res.dropped) ? res.dropped.length : 0 });
    setScore("");
    setNotes("");
    // Only what the parser copied from the text: runs, quality review, points. Run verdicts and rationale are never taken from it.
    const sr: Row = parseJson(s.runs) || {};
    setRuns(Object.fromEntries(MODELS.map((m) => [m.key, { passes: sr[m.key]?.passes != null ? String(sr[m.key].passes) : "", total: sr[m.key]?.total != null ? String(sr[m.key].total) : "" }])));
    const so = parseJson(s.oracle);
    setOracle(so && so.passed != null ? (so.passed ? "passed" : "failed") : "none");
    const sq: Row = parseJson(s.qc) || {};
    setQc({
      pq_verdict: String(sq.prompt_quality?.verdict || ""),
      pq_findings: findingsOf(sq.prompt_quality?.findings).join("\n"),
      re_tier: sq.realism?.tier != null && ["1", "2", "3"].includes(String(sq.realism.tier)) ? String(sq.realism.tier) : "none",
      re_findings: findingsOf(sq.realism?.findings).join("\n"),
      sc_verdict: String(sq.scope?.verdict || ""),
      sc_findings: findingsOf(sq.scope?.findings).join("\n"),
    });
    const sp: Row[] = Array.isArray(s.points) ? s.points : [];
    setPts(sp.map((p) => ({ text: typeof p === "string" ? p : String(p.text || ""), source: typeof p === "object" && p.source && POINT_SOURCE[p.source] ? p.source : "reviewer", include: true })).filter((p) => p.text.trim()));
    setStep("check");
  };
  const save = async () => {
    setBusy(true);
    const body: Row = {};
    const rr: Row = {};
    for (const m of MODELS) {
      const x = runs[m.key];
      if (x && (x.passes !== "" || x.total !== "")) rr[m.key] = { passes: Number(x.passes || 0), total: Number(x.total || m.attempts) };
    }
    if (Object.keys(rr).length) body.runs = rr;
    if (oracle !== "none") body.oracle = { passed: oracle === "passed", ...(score.trim() && !isNaN(Number(score)) ? { score: Number(score) } : {}) };
    if (notes.trim()) body.notes = notes.trim();
    const q: Row = {};
    if (qc.pq_verdict || qc.pq_findings.trim()) q.prompt_quality = { verdict: qc.pq_verdict.trim() || null, findings: lines(qc.pq_findings) };
    if (qc.re_tier !== "none" || qc.re_findings.trim()) q.realism = { tier: qc.re_tier === "none" ? null : Number(qc.re_tier), findings: lines(qc.re_findings) };
    if (qc.sc_verdict || qc.sc_findings.trim()) q.scope = { verdict: qc.sc_verdict.trim() || null, findings: lines(qc.sc_findings) };
    if (Object.keys(q).length) body.qc = q;
    const chosen = pts.filter((p) => p.include && p.text.trim());
    const r = await act(
      async () => {
        await api.put(`/api/families/${enc(id)}/micro1/submissions/${enc(attempt)}/results`, body);
        for (const p of chosen) await api.post(`/api/families/${enc(id)}/micro1/points`, { attempt: Number(attempt), text: p.text.trim(), source: p.source });
      },
      { loading: "Saving Realm's results…", success: `Saved to attempt ${attempt}${chosen.length ? ` with ${plural(chosen.length, "point")}` : ""}`, invalidate: inv(id) },
    );
    setBusy(false);
    if (r.ok) {
      setText("");
      onOpenChange(false);
    }
  };
  const qf = (k: keyof QcForm) => ({ value: qc[k], onChange: (e: { target: { value: string } }) => setQc({ ...qc, [k]: e.target.value }) });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl" aria-describedby="pr-desc">
        <DialogTitle>Paste results from Realm</DialogTitle>
        {step === "paste" ? (
          <>
            <DialogDescription id="pr-desc">Copy Realm's result page (runs, quality review and reviewer comments) and paste it below. The text is read into a form you check before anything is saved.</DialogDescription>
            <AttemptSelect id="pr-a" subs={subs} value={attempt} onChange={setAttempt} />
            <Field label="Text from Realm" htmlFor="pr-t">
              <Textarea id="pr-t" rows={16} value={text} onChange={(e) => setText(e.target.value)} className="min-h-[40vh] font-mono text-xs" spellCheck={false} />
            </Field>
            <p className="rounded-lg bg-muted px-3 py-2 text-[13px] text-muted-foreground">
              Reading costs a little: one short AI call on the “Reading Realm results” model, paid from BetterRate (dry-run tasks use free built-in rules instead). The reader only copies what the text says: anything it suggests that isn't written in your text is dropped. It doesn't judge, guess or add anything, and it never writes rationale for you. Nothing is saved until you press Save.
            </p>
            <DialogFooter>
              <Button variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button disabled={busy || text.trim().length < 20 || !attempt} onClick={read}>
                {busy ? "Reading…" : "Read it"}
              </Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <DialogDescription id="pr-desc">This is what the reader copied from your text. Correct anything that's wrong, then save it to attempt {attempt}. Empty fields are left as they are. Nothing has been saved yet.</DialogDescription>
            <p className="text-[13px] text-muted-foreground">
              {how.method === "model" ? `Read by ${how.model || "the reading model"}` : how.method === "mock" ? "Read by the built-in rules (dry run, free)" : how.method ? `Read by the built-in rules${how.method.includes("failed") ? " because the reading model failed" : ""} (free)` : "Read"}
              {how.dropped ? `. ${plural(how.dropped, "item")} it suggested ${how.dropped === 1 ? "wasn't" : "weren't"} written in your text, so ${how.dropped === 1 ? "it was" : "they were"} left out.` : "."}
            </p>
            <section className="grid gap-2">
              <h3 className="text-[13px] font-semibold">Runs on Realm</h3>
              <div className="grid gap-3 sm:grid-cols-2">
                {MODELS.map((m) => (
                  <div key={m.key} className="flex items-center gap-2 text-sm">
                    <span className="w-14">{m.label}</span>
                    <Input aria-label={`${m.label}: runs solved`} inputMode="numeric" className="w-16 tabular-nums" value={runs[m.key]?.passes ?? ""} onChange={(e) => setRuns({ ...runs, [m.key]: { ...runs[m.key], passes: e.target.value.replace(/\D/g, "") } })} />
                    <span className="text-muted-foreground">of</span>
                    <Input aria-label={`${m.label}: runs in total`} inputMode="numeric" className="w-16 tabular-nums" value={runs[m.key]?.total ?? ""} onChange={(e) => setRuns({ ...runs, [m.key]: { ...runs[m.key], total: e.target.value.replace(/\D/g, "") } })} />
                  </div>
                ))}
              </div>
              <div className="grid gap-3 sm:grid-cols-[minmax(0,16rem)_8rem]">
                <Field label="Reference solution check" htmlFor="pr-o">
                  <Select id="pr-o" value={oracle} onValueChange={setOracle} label="Reference solution check" className="w-full" options={[{ value: "none", label: "Not in the text" }, { value: "passed", label: "Passed" }, { value: "failed", label: "Failed" }]} />
                </Field>
                {oracle !== "none" && (
                  <Field label="Score (optional)" htmlFor="pr-os">
                    <Input id="pr-os" inputMode="decimal" value={score} onChange={(e) => setScore(e.target.value.replace(/[^0-9.]/g, ""))} placeholder="1.00" className="tabular-nums" />
                  </Field>
                )}
              </div>
            </section>
            <section className="grid gap-3">
              <h3 className="text-[13px] font-semibold">Realm's quality review</h3>
              <div className="grid gap-3 md:grid-cols-3">
                <div className="grid content-start gap-2">
                  <Field label="Prompt quality" htmlFor="pr-pq">
                    <Input id="pr-pq" {...qf("pq_verdict")} placeholder="verdict" />
                  </Field>
                  <Textarea aria-label="Prompt quality findings, one per line" rows={4} {...qf("pq_findings")} className="text-[13px]" />
                </div>
                <div className="grid content-start gap-2">
                  <Field label="Realism tier" htmlFor="pr-re">
                    <Select id="pr-re" value={qc.re_tier} onValueChange={(v) => setQc({ ...qc, re_tier: v })} label="Realism tier" className="w-full" options={[{ value: "none", label: "Not in the text" }, ...["1", "2", "3"].map((t) => ({ value: t, label: REALISM_TIER[t] }))]} />
                  </Field>
                  <Textarea aria-label="Realism findings, one per line" rows={4} {...qf("re_findings")} className="text-[13px]" />
                </div>
                <div className="grid content-start gap-2">
                  <Field label="Scope" htmlFor="pr-sc">
                    <Input id="pr-sc" {...qf("sc_verdict")} placeholder="verdict" />
                  </Field>
                  <Textarea aria-label="Scope findings, one per line" rows={4} {...qf("sc_findings")} className="text-[13px]" />
                </div>
              </div>
              <p className="text-xs text-muted-foreground">Findings: one per line.</p>
            </section>
            <section className="grid gap-2">
              <h3 className="text-[13px] font-semibold">Reviewer points found ({pts.length})</h3>
              {pts.length ? (
                <ul className="grid gap-3">
                  {pts.map((p, i) => (
                    <li key={i} className="grid gap-2 sm:grid-cols-[auto_minmax(0,1fr)_12rem] sm:items-start">
                      <input type="checkbox" className="mt-2.5 size-4 accent-[var(--primary)]" checked={p.include} aria-label={`Add point ${i + 1}`} onChange={(e) => setPts(pts.map((x, j) => (j === i ? { ...x, include: e.target.checked } : x)))} />
                      <Textarea aria-label={`Point ${i + 1}`} rows={2} value={p.text} onChange={(e) => setPts(pts.map((x, j) => (j === i ? { ...x, text: e.target.value } : x)))} className="text-[13px]" />
                      <Select value={p.source} onValueChange={(v) => setPts(pts.map((x, j) => (j === i ? { ...x, source: v } : x)))} label={`Point ${i + 1}: from`} className="w-full" options={Object.entries(POINT_SOURCE).map(([value, label]) => ({ value, label }))} />
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-muted-foreground">None found in the text.</p>
              )}
            </section>
            <Field label="Notes (optional)" htmlFor="pr-nt">
              <Textarea id="pr-nt" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
            <p className="text-[13px] text-muted-foreground">Run verdicts and their rationale aren't read from the text. Write them yourself on the attempt.</p>
            <DialogFooter>
              <Button variant="outline" onClick={() => setStep("paste")}>
                Back
              </Button>
              <Button disabled={busy} onClick={save}>
                {busy ? "Saving…" : `Save to attempt ${attempt}`}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function AddPoint({ id, open, onOpenChange, subs }: { id: string; open: boolean; onOpenChange: (o: boolean) => void; subs: Row[] }) {
  const [attempt, setAttempt] = useAttempt(subs, open);
  const [text, setText] = useState("");
  const [source, setSource] = useState("reviewer");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    const r = await act(() => api.post(`/api/families/${enc(id)}/micro1/points`, { attempt: Number(attempt), text: text.trim(), source }), { loading: "Adding the point…", success: "Point added", invalidate: inv(id) });
    setBusy(false);
    if (r.ok) {
      setText("");
      onOpenChange(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby="ap-desc">
        <DialogTitle>Add reviewer point</DialogTitle>
        <DialogDescription id="ap-desc">Something the reviewer asked to change. Open points are given to the next draft if you send the task back for rework.</DialogDescription>
        <div className="grid gap-4 sm:grid-cols-2">
          <AttemptSelect id="ap-a" subs={subs} value={attempt} onChange={setAttempt} />
          <Field label="From" htmlFor="ap-s">
            <Select id="ap-s" value={source} onValueChange={setSource} label="From" className="w-full" options={Object.entries(POINT_SOURCE).map(([value, label]) => ({ value, label }))} />
          </Field>
        </div>
        <Field label="Point" htmlFor="ap-t">
          <Textarea id="ap-t" rows={4} value={text} onChange={(e) => setText(e.target.value)} />
        </Field>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button disabled={busy || !text.trim() || !attempt} onClick={save}>
            {busy ? "Adding…" : "Add point"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SetOutcome({ id, open, onOpenChange, subs }: { id: string; open: boolean; onOpenChange: (o: boolean) => void; subs: Row[] }) {
  const [attempt, setAttempt] = useAttempt(subs, open);
  const [outcome, setOutcome] = useState("accepted");
  const [busy, setBusy] = useState(false);
  const label = OUTCOMES.find((o) => o.value === outcome)?.label || outcome;
  const save = async () => {
    setBusy(true);
    const r = await act(() => api.put(`/api/families/${enc(id)}/micro1/outcome`, { attempt: Number(attempt), outcome }) as Promise<Row>, { loading: "Saving the outcome…", success: `Attempt ${attempt}: ${label.toLowerCase()}`, invalidate: [...inv(id), keys.families] });
    setBusy(false);
    if (r.ok) {
      if (r.data && typeof r.data === "object" && r.data.status) queryClient.setQueryData(keys.micro1(id), r.data);
      onOpenChange(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby="so-desc">
        <DialogTitle>Set outcome</DialogTitle>
        <DialogDescription id="so-desc">Record Micro1's decision for an attempt. This only updates the dashboard; nothing runs and nothing is spent.</DialogDescription>
        <div className="grid gap-4 sm:grid-cols-2">
          <AttemptSelect id="so-a" subs={subs} value={attempt} onChange={setAttempt} />
          <Field label="Outcome" htmlFor="so-o">
            <Select id="so-o" value={outcome} onValueChange={setOutcome} label="Outcome" className="w-full" options={OUTCOMES} />
          </Field>
        </div>
        {outcome === "rework_requested" && <p className="text-[13px] text-muted-foreground">To build a new draft from the reviewer's points, use “Send back for rework” afterwards.</p>}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button disabled={busy || !attempt} onClick={save}>
            {busy ? "Saving…" : `Mark ${label.toLowerCase()}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Rework({ id, open, onOpenChange, subs, openPoints, nextAttempt }: { id: string; open: boolean; onOpenChange: (o: boolean) => void; subs: Row[]; openPoints: number; nextAttempt: number }) {
  const [attempt, setAttempt] = useAttempt(subs, open);
  const [notes, setNotes] = useState("");
  const [pos, setPos] = useState("1");
  const position = Math.max(1, Number(pos) || 1);
  const send = async () => {
    const body: Row = { attempt: Number(attempt), position };
    if (notes.trim()) body.notes = notes.trim();
    const r = await act(() => api.post(`/api/families/${enc(id)}/micro1/rework`, body) as Promise<Row>, {
      loading: "Sending back for rework…",
      success: (x: Row) => `Added to Up next at number ${x?.queue_item?.position ?? x?.position ?? position}`,
      error: (e) => (e instanceof ApiError && e.status === 409 ? `Not sent back: ${e.message || "the task can't be reworked right now"}.` : errorText(e)),
      invalidate: [...inv(id), keys.queueAll, keys.families],
    });
    if (r.ok) {
      if (r.data?.micro1 && typeof r.data.micro1 === "object") queryClient.setQueryData(keys.micro1(id), r.data.micro1);
      setNotes("");
      onOpenChange(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby="rw-desc">
        <DialogTitle>Send back for rework</DialogTitle>
        <DialogDescription id="rw-desc">
          The task goes back into Up next and builds a new draft from the {plural(openPoints, "open reviewer point")}, Realm's quality review findings and your notes. Each one is a required fix.
        </DialogDescription>
        <AttemptSelect id="rw-a" subs={subs} value={attempt} onChange={setAttempt} />
        <Field label="Notes for the next draft (optional)" htmlFor="rw-n">
          <Textarea id="rw-n" rows={4} value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
        <Field label="Place in Up next" htmlFor="rw-p" hint="1 is the top: it starts as soon as a slot is free." className="max-w-48">
          <Input id="rw-p" type="number" min={1} inputMode="numeric" value={pos} onChange={(e) => setPos(e.target.value)} className="tabular-nums" />
        </Field>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          {openPoints === 0 && !notes.trim() && <p className="text-[13px] text-warning sm:mr-auto">No open points: unless Realm's review has findings, add notes, or the server will say there's nothing to rework.</p>}
          <ConfirmButton
            variant="default"
            disabled={!attempt}
            title="Send this task back for rework?"
            confirmLabel="Send back"
            body={
              <>
                <p>
                  This <b className="text-foreground">continues the same task</b>; it doesn't start a new one. It goes into Up next at number {position}, and when its turn comes it builds a new draft using the reviewer's points
                  {notes.trim() ? " and your notes" : ""}.
                </p>
                <p>
                  The new draft <b className="text-foreground">needs a new Realm run</b>: upload it again and record it as attempt {nextAttempt}.
                </p>
                <p>Building and testing the new draft spends BetterRate budget and Claude usage, as usual.</p>
              </>
            }
            onConfirm={send}
          >
            Send back…
          </ConfirmButton>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
