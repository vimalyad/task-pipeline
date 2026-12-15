// Controls on the task page: stage actions (POST /actions), the manual difficulty, per-task model settings and
// the trial detail sheet. Every endpoint here may be missing while the backend is built: they say so and recheck.
import { ReactNode, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { CircleAlert, FileText, PenLine } from "lucide-react";
import { api, ApiError, enc, errorText, filesLink, fmtBytes, fmtTime, isConflict, notAvailable, parseJson, Row, usd2 } from "@/lib/api";
import { accountOf, draftName, fmtReward, LADDER_STAGES, ladderStageName, modelName, plainMessage, STAGE_ACTION_LABEL, STAGE_SETTINGS, tierLabel, trialReward } from "@/lib/glossary";
import { act, keys, queryClient, useMeta, useStageSettings, useTaskStageSettings, useTrial } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Button, ButtonProps } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Textarea } from "@/components/ui/basic";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, Select, Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/overlay";
import { ConfirmButton, Details, ErrorState, Facts, LoadingRows, NotAvailable } from "@/components/common";
import { changes, Form, Stage, StageTable, toForm } from "./settings";

// ---------------------------------------------------------------- stage actions
export type StageAction = "rerun_validate" | "rerun_oracle" | "rerun_qc" | "rerun_ladder_stage" | "retry_stage" | "skip_stage" | "use_version";
export interface ActionRequest {
  action: StageAction;
  version?: number | null;
  stage?: string | null;
}

const NEEDS_VERSION: StageAction[] = ["rerun_validate", "rerun_oracle", "rerun_qc", "rerun_ladder_stage", "skip_stage", "use_version"];

/** What will run and whether it costs money, in plain words. */
function explain(a: StageAction, v: string, stage: string, qcAccount: string, stopped?: string, finished?: boolean): { title: string; body: ReactNode; cta: string } {
  switch (a) {
    case "rerun_validate":
      return {
        title: `Run the checks on ${v} again?`,
        body: <p>The automatic checks (build, reference and wrong solutions against the tests) run again on a test machine. It takes a few minutes of test machine time; no AI model is used, so there is no model spending.</p>,
        cta: "Re-run checks",
      };
    case "rerun_oracle":
      return {
        title: `Run the reference solution check on ${v} again?`,
        body: <p>The reference solution runs against the tests on fresh test machines. It uses test machine time only; no AI model is used, so there is no model spending.</p>,
        cta: "Re-run check",
      };
    case "rerun_qc":
      return {
        title: `Run the quality review on ${v} again?`,
        body: (
          <>
            <p>A reviewer model reads {v} against the Micro1 rules and writes a new report. The old report stays.</p>
            <p className="text-foreground">This costs money: it is paid from {qcAccount}.</p>
          </>
        ),
        cta: "Re-run review",
      };
    case "rerun_ladder_stage":
      return {
        title: `Run ${ladderStageName(stage)}'s model tests on ${v} again?`,
        body: (
          <>
            <p>
              {ladderStageName(stage)}'s attempts on {v} run again from the start, at the next step boundary. The new result replaces the old one (which is kept), and the difficulty is worked out again with the same rules.
            </p>
            <p className="text-foreground">This costs money: every attempt is a paid model run.</p>
          </>
        ),
        cta: "Re-run model tests",
      };
    case "retry_stage":
      return {
        title: "Retry the step that stopped?",
        body: (
          <>
            <p>The step that stopped{stopped ? ` (${stopped})` : ""} runs again from its start. If the cause isn't fixed it may stop again.</p>
            <p className="text-foreground">It can spend money again, the same way it did the first time.</p>
          </>
        ),
        cta: "Retry step",
      };
    case "skip_stage":
      return {
        title: `Skip the quality review for ${v}?`,
        body: (
          <>
            <p>The task moves on to the next step without a quality review of {v}. Nothing is spent. Your reason is saved on the timeline.</p>
            <p>Micro1 reviews the task anyway, so problems the review would have found may come back from Realm.</p>
          </>
        ),
        cta: "Skip review",
      };
    case "use_version":
      return {
        title: `Continue with ${v}?`,
        body: (
          <>
            {finished ? (
              <p>
                This task has finished, so this <b className="text-foreground">continues the same task in a new run</b> with {v}: checks, reference solution check, quality review, your instruction, model tests and a clean package. It stops after that.
              </p>
            ) : (
              <p>At the next step boundary the current step is dropped and the task continues with {v}: checks, reference solution check, quality review, your instruction, then the model tests.</p>
            )}
            <p>Only a draft you edited by hand (saved from the Files tab) can be used here.</p>
            <p className="text-foreground">The next steps (for example the model tests) spend money as usual.</p>
          </>
        ),
        cta: "Continue with this draft",
      };
  }
}

/** Confirmation for one stage action. Stays open on a refusal so the server's reason (409) can be read. */
export interface StageActionContext {
  /** The task has finished: the server accepts only use_version (it continues the task in a new run). */
  finished?: boolean;
  /** Drafts made by hand (mode "manual"): the only ones use_version accepts. */
  manual?: number[];
}

export function StageActionDialog({ id, req, versions, stopped, onClose, finished, manual }: { id: string; req: ActionRequest | null; versions: number[]; stopped?: string; onClose: () => void } & StageActionContext) {
  const [version, setVersion] = useState("");
  const [stage, setStage] = useState("luna_haiku");
  const [reason, setReason] = useState("");
  const [refused, setRefused] = useState("");
  const [busy, setBusy] = useState(false);
  const settings = useStageSettings();
  const { data: meta } = useMeta();
  // Reset only when a different request opens (parents rebuild `req` and `versions` on every refresh).
  const sig = req ? JSON.stringify(req) : "";
  const choices = req?.action === "use_version" && manual ? versions.filter((x) => manual.includes(x)) : versions;
  const lastVersion = choices[choices.length - 1];
  useEffect(() => {
    if (!req) return;
    const want = req.version != null && choices.includes(Number(req.version)) ? req.version : lastVersion;
    setVersion(String(want ?? ""));
    setStage(req.stage && LADDER_STAGES.some((x) => x.value === req.stage) ? req.stage : "luna_haiku");
    setReason("");
    setRefused("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sig]);
  if (!req) return null;
  const a = req.action;
  const qcEngine = settings.data?.stages?.qc?.engine;
  const qcAccount = qcEngine ? accountOf(qcEngine, Number(meta?.cap_usd || 500), settings.data?.stages?.qc?.provider).label : "the Quality review account (see Settings for this task)";
  const e = explain(a, version ? draftName(version) : "this draft", stage, qcAccount, stopped, finished);
  const needsReason = a === "skip_stage";
  // Known refusals, said before sending: the server would answer 409 with the same reason.
  const blocked =
    finished && a !== "use_version"
      ? "This task has finished. On a finished task only “Continue with this draft” works (with a draft you edited by hand); to rebuild it after Micro1's review, use “Send back for rework” on the Micro1 tab."
      : a === "use_version" && manual && !choices.length
        ? "No draft here was made by hand. Edit a file in the Files tab first: saving creates a new draft, which you can then continue with."
        : "";
  const run = async () => {
    setBusy(true);
    setRefused("");
    const body: Row = { action: a };
    if (NEEDS_VERSION.includes(a) && version) body.version = Number(version);
    if (a === "rerun_ladder_stage") body.stage = stage;
    if (a === "skip_stage") body.stage = req.stage || "qc";
    if (a === "retry_stage" && req.stage) body.stage = req.stage;
    if (reason.trim()) body.reason = reason.trim();
    const r = await act(
      () =>
        api.post(`/api/families/${enc(id)}/actions`, body).then((x: Row) => {
          if (x && x.accepted === false) throw new ApiError(409, String(x.error || "the task didn't accept this"));
          return x;
        }),
      {
        loading: "Sending…",
        // 202 {accepted, id, action, applies}: `applies` says when it takes effect.
        success: (x: Row) =>
          `${STAGE_ACTION_LABEL[a]}: accepted${x?.applies ? `. ${plainMessage(String(x.applies).replace(/^now: /, "Now: ").replace(/^at the next step boundary/, "It runs at the next step boundary").replace(/^a new run of the same family/, "A new run of the same task").replace(/\bqc hold\b/g, "wait for the review").replace(/\bfamily\b/g, "task"))}` : ". It runs when the task gets to it"}.`,
        error: (err) => (isConflict(err) ? `Not started: ${(err as ApiError).message || "the task can't do this right now"}.` : errorText(err)),
        invalidate: [keys.family(id), keys.families, keys.events(id), keys.qc(id), keys.micro1(id)],
      },
    );
    setBusy(false);
    if (r.ok) onClose();
    else if (isConflict(r.error)) {
      const err = r.error as ApiError;
      const holds = Array.isArray(err.body?.holds) && err.body.holds.length ? ` (it is waiting for: ${err.body.holds.join(", ")})` : "";
      setRefused(`${err.message || "The task can't do this right now"}${holds}.`);
    }
    else if (notAvailable(r.error)) setRefused("The server doesn't offer this action yet. It's being built; try again later.");
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent aria-describedby="sa-desc">
        <DialogTitle>{e.title}</DialogTitle>
        <DialogDescription asChild>
          <div id="sa-desc" className="grid gap-2">
            {e.body}
          </div>
        </DialogDescription>
        {blocked && (
          <p role="note" className="flex items-start gap-2 rounded-lg bg-warning-soft px-3 py-2 text-sm">
            <CircleAlert className="mt-0.5 size-4 shrink-0 text-warning" />
            <span>{blocked}</span>
          </p>
        )}
        {!blocked && (NEEDS_VERSION.includes(a) || a === "rerun_ladder_stage") && (
          <div className="grid gap-3 sm:grid-cols-2">
            {NEEDS_VERSION.includes(a) && choices.length > 0 && (
              <Field label="Draft" htmlFor="sa-v">
                <Select id="sa-v" value={version} onValueChange={setVersion} label="Draft" className="w-full" options={[...choices].reverse().map((x) => ({ value: String(x), label: `${draftName(x)}${manual?.includes(x) ? " · edited by you" : ""}` }))} />
              </Field>
            )}
            {a === "rerun_ladder_stage" && (
              <Field label="Model-test step" htmlFor="sa-m">
                <Select id="sa-m" value={stage} onValueChange={setStage} label="Model-test step" className="w-full" options={LADDER_STAGES} />
              </Field>
            )}
          </div>
        )}
        <Field label={needsReason ? "Why skip it? (required)" : "Note (optional)"} htmlFor="sa-r">
          <Textarea id="sa-r" rows={2} value={reason} onChange={(x) => setReason(x.target.value)} placeholder={needsReason ? "For example: reviewed by hand, the reviewer timed out twice" : ""} />
        </Field>
        {refused && (
          <p role="alert" className="flex items-start gap-2 rounded-lg bg-danger-soft px-3 py-2 text-sm">
            <CircleAlert className="mt-0.5 size-4 shrink-0 text-danger" />
            <span>
              <b className="font-medium">Not started.</b> {refused}
            </span>
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button disabled={busy || !!blocked || (needsReason && !reason.trim()) || (NEEDS_VERSION.includes(a) && !version && choices.length > 0)} onClick={run}>
            {busy ? "Sending…" : e.cta}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** A button that opens the confirmation for one stage action, for use where the action applies. */
export function StageActionButton({
  id,
  req,
  versions,
  stopped,
  children,
  variant = "outline",
  size = "sm",
  className,
  finished,
  manual,
}: {
  id: string;
  req: ActionRequest;
  versions: number[];
  stopped?: string;
  children: ReactNode;
  variant?: ButtonProps["variant"];
  size?: ButtonProps["size"];
  className?: string;
} & StageActionContext) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant={variant} size={size} className={className} onClick={() => setOpen(true)}>
        {children}
      </Button>
      <StageActionDialog id={id} req={open ? req : null} versions={versions} stopped={stopped} finished={finished} manual={manual} onClose={() => setOpen(false)} />
    </>
  );
}

// ---------------------------------------------------------------- manual difficulty
/** The override the family detail reports, in whichever shape the server uses. */
/**
 * The hand-set difficulty. The server stores the `tier.overridden` payload in `families.tier_override` and returns it
 * as `tier_override` on GET /api/families (each row) and GET /api/families/{id} (top level and in `family`):
 * `{tier, reason, version, computed_tier, actor, at}`, or null when cleared.
 */
export function tierOverrideOf(data: Row, f: Row): { tier: string; reason: string; ts?: string; version?: number | null; actor?: string } | null {
  const o = parseJson(data.tier_override ?? f.tier_override ?? data.family?.tier_override);
  if (o && typeof o === "object" && o.tier) return { tier: String(o.tier), reason: String(o.reason || ""), ts: o.at || o.ts || o.created_at, version: o.version ?? null, actor: o.actor };
  if (typeof o === "string" && o) return { tier: o, reason: String(data.tier_override_reason ?? f.tier_override_reason ?? "") };
  return null;
}

export function TierOverrideNote({ o }: { o: { tier: string; reason: string; ts?: string } | null }) {
  if (!o) return null;
  return (
    <span className="inline-flex items-center gap-1 text-[13px] text-muted-foreground" title={`You set this difficulty by hand${o.ts ? ` on ${fmtTime(o.ts)}` : ""}`}>
      <PenLine className="size-3.5" /> Set by you: <span className="font-medium text-foreground">{tierLabel(o.tier)}</span>
      {o.reason && <span>({o.reason})</span>}
    </span>
  );
}

export function TierOverrideDialog({ id, open, onOpenChange, computed, current }: { id: string; open: boolean; onOpenChange: (o: boolean) => void; computed?: string | null; current?: { tier: string; reason: string } | null }) {
  const [tier, setTier] = useState("HARD");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (open) {
      setTier(current?.tier || (computed && ["EASY", "MEDIUM", "HARD"].includes(computed) ? computed : "HARD"));
      setReason("");
    }
    // Only when the dialog opens: `current` is rebuilt on every refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const save = async (clear = false) => {
    setBusy(true);
    const r = await act(() => api.post(`/api/families/${enc(id)}/tier-override`, clear ? { tier: null, reason: reason.trim() } : { tier, reason: reason.trim() }), {
      loading: clear ? "Clearing the difficulty…" : "Saving the difficulty…",
      success: clear ? "Cleared. The computed difficulty applies again." : `Difficulty set to ${tierLabel(tier)}`,
      invalidate: [keys.family(id), keys.families, keys.events(id), keys.micro1(id)],
    });
    setBusy(false);
    if (r.ok) onOpenChange(false);
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby="to-desc">
        <DialogTitle>Set difficulty manually</DialogTitle>
        <DialogDescription id="to-desc">
          The model tests worked out {computed ? <b className="font-medium text-foreground">{tierLabel(computed)}</b> : "no difficulty yet"}. Your choice is shown next to it as “Set by you” and is used from now on. Nothing runs and nothing is spent.
        </DialogDescription>
        <Field label="Difficulty" htmlFor="to-t">
          <Select id="to-t" value={tier} onValueChange={setTier} label="Difficulty" className="w-full" options={[...["EASY", "MEDIUM", "HARD"].map((t) => ({ value: t, label: tierLabel(t) })), { value: "NONE", label: "None (meets no difficulty)" }]} />
        </Field>
        <Field label="Reason (required)" htmlFor="to-r" hint="Shown next to the difficulty, for example “Realm's runs show Hard”.">
          <Textarea id="to-r" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />
        </Field>
        <DialogFooter>
          {current && (
            <Button variant="ghost" className="sm:mr-auto" disabled={busy} onClick={() => save(true)}>
              Clear the hand-set difficulty
            </Button>
          )}
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button disabled={busy || !reason.trim()} onClick={() => save()}>
            {busy ? "Saving…" : "Set difficulty"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------- per-task model settings
// GET /api/families/{id}/stage-settings -> {effective, snapshot, overrides, running, note}: `overrides` is keyed by
// stage name ({qc: {model: "…"}}); a stage missing from the snapshot follows the global settings. PUT takes
// {stages: {name: {field: value}}} (fields merge; `null` for a stage clears its override). Hardening is not per task.
type StageOverrides = Record<string, Row>;
const STAGE_FIELDS = ["engine", "model", "fallback", "timeout_min", "effort", "provider"] as const;

export function overridesOf(d: Row | undefined): StageOverrides {
  const o: Row = parseJson(d?.overrides) || {};
  const out: StageOverrides = {};
  for (const [k, v] of Object.entries(o)) if (v && typeof v === "object" && Object.keys(v).length) out[k] = v as Row;
  return out;
}
/** What a task inherits for each stage: its snapshot (taken when it started), else the global settings. */
export function inheritedOf(globalData: Row, d: Row | undefined): Row {
  const snap: Row = parseJson(d?.snapshot) || {};
  const g: Row = globalData?.stages || {};
  return Object.fromEntries(Object.keys(g).map((k) => [k, snap[k] && typeof snap[k] === "object" ? { ...g[k], ...snap[k] } : g[k]]));
}
const norm = (f: (typeof STAGE_FIELDS)[number], s: Stage): unknown =>
  f === "fallback" ? s.fallback.map((x) => x.trim()).filter(Boolean) : f === "timeout_min" ? Number(s.timeout_min) : f === "model" ? s.model.trim() : f === "effort" ? String(s.effort || "").trim() || null : f === "provider" ? (s.provider === "gateway" ? "gateway" : "") : s.engine;
/** The override each stage should have after saving: every field that differs from what it inherits. */
export function desiredOverrides(inherited: Form, form: Form): StageOverrides {
  const out: StageOverrides = {};
  for (const [k, s] of Object.entries(form.stages)) {
    const g = inherited.stages[k];
    if (!g) continue;
    const o: Row = {};
    for (const f of STAGE_FIELDS) if (JSON.stringify(norm(f, s)) !== JSON.stringify(norm(f, g))) o[f] = norm(f, s);
    if (Object.keys(o).length) out[k] = o;
  }
  return out;
}

export function TaskSettingsCard({ id, finished }: { id: string; finished?: boolean }) {
  const [open, setOpen] = useState(false);
  const globalQ = useStageSettings();
  const taskQ = useTaskStageSettings(id);
  const { data: meta } = useMeta();
  const inherited = useMemo(() => (globalQ.data ? toForm({ ...globalQ.data, stages: inheritedOf(globalQ.data, taskQ.data) }) : null), [globalQ.data, taskQ.data]);
  const before = useMemo(() => overridesOf(taskQ.data), [taskQ.data]);
  // What the task uses now: the server's effective settings (inherited + overrides).
  const base = useMemo(() => {
    if (!inherited) return null;
    const eff: Row = parseJson(taskQ.data?.effective) || null;
    return eff ? { ...inherited, stages: { ...inherited.stages, ...toForm({ stages: eff }).stages } } : inherited;
  }, [inherited, taskQ.data]);
  const [form, setForm] = useState<Form | null>(null);
  useEffect(() => {
    if (base) setForm(base);
  }, [base]);
  const overriddenKeys = Object.keys(before);

  const body = () => {
    if (globalQ.isLoading || taskQ.isLoading) return <LoadingRows rows={4} />;
    if (taskQ.error && !taskQ.data) return notAvailable(taskQ.error) ? <NotAvailable what="Settings for one task" onRetry={() => taskQ.refetch()} /> : <ErrorState error={taskQ.error} onRetry={() => taskQ.refetch()} what="this task's settings" />;
    if (globalQ.error && !globalQ.data) return <ErrorState error={globalQ.error} onRetry={() => globalQ.refetch()} what="the model settings" />;
    if (!form || !base || !inherited) return null;
    const diff = changes(base, form);
    const setStage = (k: string, patch: Partial<Stage>) => setForm({ ...form, stages: { ...form.stages, [k]: { ...form.stages[k], ...patch } } });
    const save = async () => {
      const want = desiredOverrides(inherited, form);
      // Fields merge on the server, so a stage that loses an overridden field is cleared first, then set again.
      const clear: Row = {};
      for (const k of Object.keys(before)) if (!want[k] || Object.keys(before[k]).some((f) => !(f in want[k]))) clear[k] = null;
      const set: Row = {};
      for (const [k, o] of Object.entries(want)) if (JSON.stringify(o) !== JSON.stringify(before[k]) || k in clear) set[k] = o;
      const r = await act(
        async () => {
          let out: Row | null = null;
          if (Object.keys(clear).length) out = (await api.put(`/api/families/${enc(id)}/stage-settings`, { stages: clear })) as Row;
          if (Object.keys(set).length) out = (await api.put(`/api/families/${enc(id)}/stage-settings`, { stages: set })) as Row;
          return out;
        },
        {
          loading: "Saving this task's settings…",
          success: (d: Row | null) => (d?.signalled === false && !finished ? "Saved. The task picks them up at its next step." : "Saved. This task's next steps use them."),
          invalidate: [keys.taskStages(id), keys.events(id)],
        },
      );
      if (r.ok && r.data && typeof r.data === "object") queryClient.setQueryData(keys.taskStages(id), r.data);
    };
    return (
      <div className="grid gap-5">
        {finished && <p className="mx-3 text-[13px] text-muted-foreground">This task has finished. Settings saved here apply only if it runs again (a rework or a draft you continue with).</p>}
        <StageTable form={form} base={base} setStage={setStage} cap={Number(meta?.cap_usd || 500)} overridden={(k) => overriddenKeys.includes(k)} />
        <p className="mx-3 text-[13px] text-muted-foreground">Hardening rounds and when to stop follow the global Models &amp; stages settings.</p>
        <div className="flex flex-wrap items-center justify-between gap-3 px-3">
          <p className="text-[13px] text-muted-foreground">{diff.length ? `${diff.length} unsaved ${diff.length === 1 ? "change" : "changes"}` : "No unsaved changes"}</p>
          <div className="flex gap-2">
            {diff.length > 0 && (
              <Button variant="ghost" size="sm" onClick={() => setForm(base)}>
                Discard
              </Button>
            )}
            <ConfirmButton
              variant="outline"
              size="sm"
              disabled={!diff.length}
              title="Save the settings for this task?"
              confirmLabel="Save"
              body={
                <>
                  <ul className="ml-5 list-disc space-y-1 text-foreground">
                    {diff.map((d) => (
                      <li key={d}>{d}</li>
                    ))}
                  </ul>
                  <p>These apply to this task's next steps only. A step that's already running keeps its settings, and other tasks keep the global settings. A value set back to what the task started with stops being an override.</p>
                </>
              }
              onConfirm={save}
            >
              Save…
            </ConfirmButton>
          </div>
        </div>
      </div>
    );
  };

  const names = overriddenKeys.map((k) => STAGE_SETTINGS.find((s) => s.key === k)?.label || k);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Settings for this task</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          {names.length
            ? `${names.join(", ")} ${names.length === 1 ? "uses" : "use"} this task's own model settings. Everything else follows the settings the task started with.`
            : "Uses the settings it started with (the global Models & stages settings at the time). Changes here apply to this task's next steps only."}
        </p>
      </CardHeader>
      <CardContent className={cn(open && "px-2")}>
        <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen(!open)} className={cn(open && "mx-3 mb-3")}>
          {open ? "Hide settings" : "Change settings for this task…"}
        </Button>
        {open && body()}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- one model-test attempt
// GET /api/trials/{job}/{trial} -> {family_id, version, model, reward, reward_float, status, error, duration_s, cost_usd,
// blocked, grade {assessment?, reward_json?, reward_txt?, gates?}, files [{path (relative to folder), size}], folder
// (null when the job folder wasn't kept), agent_log_tail, agent_log_path, note}.
export function TrialSheet({ t, external, onClose }: { t: Row | null; external?: boolean; onClose: () => void }) {
  const job = String(t?.job || "");
  const trial = String(t?.trial || "");
  const q = useTrial(job, trial, !!t && !!job && !!trial);
  const d: Row = q.data || {};
  const rf = d.reward_float ?? trialReward(t || {});
  const reward = d.reward ?? t?.reward;
  const status = d.status ?? t?.status;
  const err = d.error ?? t?.error;
  const dur = d.duration_s ?? t?.duration_s;
  const cost = d.cost_usd ?? t?.cost_usd;
  const grade = d.grade;
  const files: Row[] = Array.isArray(d.files) ? d.files : [];
  const folder: string | null = d.folder ? String(d.folder) : null;
  const continuous = external || (rf != null && rf > 0 && rf < 1);
  const hasGrade = grade != null && !(typeof grade === "object" && !Array.isArray(grade) && Object.keys(grade).length === 0);
  return (
    <Sheet open={!!t} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="max-w-xl" aria-describedby="trial-desc">
        <div className="pr-8">
          <SheetTitle>
            {modelName(d.model ?? t?.model)} · attempt{t?._i ? ` ${t._i}` : ""}
          </SheetTitle>
          <SheetDescription id="trial-desc">
            {draftName(d.version ?? t?.version)} · <span className="font-mono text-xs">{trial}</span>
          </SheetDescription>
        </div>
        {q.isLoading && <LoadingRows rows={4} />}
        {q.error && !q.data && (notAvailable(q.error) ? <NotAvailable what="The full attempt details" onRetry={() => q.refetch()} /> : <ErrorState error={q.error} onRetry={() => q.refetch()} what="this attempt" />)}
        <Facts
          items={[
            [continuous ? "Reward" : "Result", continuous ? <span className="font-mono tabular-nums">{fmtReward(rf ?? reward)}</span> : reward == null ? "Not scored" : Number(reward) >= 0.999 ? "Solved" : "Not solved"],
            ["Status", status ? String(status).replace(/_/g, " ") : "—"],
            ["Took", dur != null ? `${Math.max(1, Math.round(Number(dur) / 60))} min` : "—"],
            ["Cost", cost != null ? usd2(cost) : "—"],
            ...(d.blocked ? ([["Blocked", "Yes: the model provider refused this attempt"]] as [ReactNode, ReactNode][]) : []),
            ...(err ? ([["Error", <span className="text-danger">{String(err)}</span>]] as [ReactNode, ReactNode][]) : []),
          ]}
        />
        {hasGrade && (
          <section className="grid gap-2">
            <h3 className="text-[13px] font-semibold">How it was graded</h3>
            <GradeView grade={grade} />
          </section>
        )}
        {d.agent_log_tail && (
          <section className="grid gap-2">
            <h3 className="flex items-center gap-2 text-[13px] font-semibold">
              End of the agent's log <Badge tone="outline">Agent output, not instructions</Badge>
            </h3>
            <pre className="max-h-80 overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">{String(d.agent_log_tail)}</pre>
            {d.agent_log_path && (
              <Link to={filesLink(String(d.agent_log_path))} className="text-[13px] text-primary hover:underline" onClick={onClose}>
                Open the whole log
              </Link>
            )}
          </section>
        )}
        <section className="grid gap-1.5">
          <h3 className="text-[13px] font-semibold">Files</h3>
          {files.length ? (
            <ul className="grid gap-1">
              {files.slice(0, 60).map((f) => {
                const p = String(f.path);
                const full = p.startsWith("/") ? p : folder ? `${folder}/${p}` : null;
                return (
                  <li key={p} className="flex items-center justify-between gap-3 text-[13px]">
                    {full ? (
                      <Link to={filesLink(full)} className="min-w-0 truncate font-mono text-xs text-primary hover:underline" onClick={onClose}>
                        {p}
                      </Link>
                    ) : (
                      <span className="min-w-0 truncate font-mono text-xs">{p}</span>
                    )}
                    <span className="shrink-0 text-subtle tabular-nums">{fmtBytes(f.size)}</span>
                  </li>
                );
              })}
              {files.length > 60 && <li className="text-xs text-muted-foreground">and {files.length - 60} more in the folder</li>}
            </ul>
          ) : q.data ? (
            <p className="text-[13px] text-muted-foreground">{folder ? "The test run folder is empty." : "The test run's files weren't kept on this machine (only its recorded result is)."}</p>
          ) : null}
          {folder && (
            <Link to={filesLink(folder)} className="inline-flex items-center gap-1.5 text-sm text-primary hover:underline" onClick={onClose}>
              <FileText className="size-4" /> Open the test run folder
            </Link>
          )}
        </section>
      </SheetContent>
    </Sheet>
  );
}

/** The verifier's per-check results (`gates`: {name: true|false}) as a pass/fail list. */
function GatesView({ gates }: { gates: Row }) {
  const xs = Object.entries(gates);
  const passed = xs.filter(([, v]) => v === true).length;
  return (
    <div className="grid gap-1.5">
      <p className="text-[13px] text-muted-foreground">
        {passed} of {xs.length} checks passed
      </p>
      <ul className="grid gap-1 text-sm sm:grid-cols-2">
        {xs.map(([k, v]) => (
          <li key={k} className="flex items-center gap-2">
            <span className={cn("size-2 shrink-0 rounded-full", v === true ? "bg-success" : v === false ? "bg-danger" : "bg-subtle")} aria-hidden="true" />
            <span className="font-mono text-xs">{k}</span>
            <span className="text-[13px] text-muted-foreground">{v === true ? "passed" : v === false ? "failed" : String(v)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function GradeView({ grade }: { grade: unknown }) {
  const g = typeof grade === "string" ? (() => { try { return JSON.parse(grade); } catch { return grade; } })() : grade;
  if (g == null || typeof g !== "object") return <p className="text-sm">{String(g)}</p>;
  const gates = !Array.isArray(g) && (g as Row).gates && typeof (g as Row).gates === "object" && !Array.isArray((g as Row).gates) ? ((g as Row).gates as Row) : null;
  const tests: Row[] | null = Array.isArray((g as Row).tests) ? (g as Row).tests : Array.isArray(g) ? (g as Row[]) : null;
  if (tests)
    return (
      <ul className="grid gap-1 text-sm">
        {tests.map((x, i) => {
          const ok = x.passed ?? x.ok ?? (x.status ? /pass|ok/i.test(String(x.status)) : null);
          return (
            <li key={i} className="flex items-start gap-2">
              <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", ok === true ? "bg-success" : ok === false ? "bg-danger" : "bg-subtle")} aria-hidden="true" />
              <span className="min-w-0">
                <span className="font-mono text-xs">{x.name || x.id || `Test ${i + 1}`}</span>
                <span className="sr-only">{ok === true ? " passed" : ok === false ? " failed" : ""}</span>
                {x.message && <span className="block text-[13px] text-muted-foreground">{String(x.message).slice(0, 300)}</span>}
              </span>
            </li>
          );
        })}
      </ul>
    );
  const entries = Object.entries(g as Row).filter(([k]) => k !== "tests" && k !== "gates");
  return (
    <>
      {gates && <GatesView gates={gates} />}
      {entries.length > 0 && <Facts items={entries.slice(0, 20).map(([k, v]) => [k === "reward_txt" ? "Reward file" : k === "reward_json" ? "Reward details" : k === "assessment" ? "Assessment" : k.replace(/_/g, " "), typeof v === "object" ? <span className="font-mono text-xs">{JSON.stringify(v)}</span> : String(v)])} />}
      <Details label="Raw grade">
        <pre className="max-h-60 overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap">{JSON.stringify(g, null, 2)}</pre>
      </Details>
    </>
  );
}

/** Attempt chips (one per trial) that open the detail sheet. */
export function AttemptChips({ trials, external }: { trials: Row[]; external?: boolean }) {
  const [open, setOpen] = useState<Row | null>(null);
  if (!trials.length) return null;
  const kind = (t: Row) => (t.status === "scored" ? (Number(t.reward) >= 0.999 ? "pass" : "fail") : t.status === "running" ? "running" : t.status === "error" ? "error" : "unscored");
  const cls: Record<string, string> = { pass: "bg-success", fail: "bg-border-strong", error: "bg-warning", unscored: "bg-muted ring-1 ring-border-strong", running: "bg-primary/40" };
  const words: Record<string, string> = { pass: "solved", fail: "not solved", error: "error", unscored: "not scored", running: "running" };
  return (
    <>
      <span className="flex flex-wrap gap-0.5">
        {trials.slice(0, 16).map((t, i) => (
          <button
            key={t.id ?? i}
            type="button"
            onClick={() => setOpen({ ...t, _i: i + 1 })}
            className="grid size-5 place-items-center rounded-full hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring pointer-coarse:size-8"
            aria-label={`Attempt ${i + 1}: ${words[kind(t)]}. Open details`}
            title={`Attempt ${i + 1}: ${words[kind(t)]}${t.error ? `: ${t.error}` : ""}`}
          >
            <span className={cn("size-2.5 rounded-full", cls[kind(t)])} />
          </button>
        ))}
      </span>
      <TrialSheet t={open} external={external} onClose={() => setOpen(null)} />
    </>
  );
}
