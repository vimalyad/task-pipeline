// Settings → Models and stages. GET/PUT /api/settings/stages. Saving creates a new settings version.
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, fmtTime, notAvailable, Row } from "@/lib/api";
import { accountOf, STAGE_SETTINGS, tierLabel } from "@/lib/glossary";
import { act, keys, queryClient, useMeta, useStageSettings } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input, Switch, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/basic";
import { Select } from "@/components/ui/overlay";
import { ConfirmButton, Details, ErrorState, LoadingRows, NotAvailable } from "@/components/common";

export const ENGINES = [
  { value: "claude", label: "Claude" },
  { value: "codex", label: "Codex" },
  { value: "api", label: "API" },
  { value: "none", label: "Not used" },
];
const ENGINE_LABEL = Object.fromEntries(ENGINES.map((e) => [e.value, e.label]));
// "" = the engine's usual account (subscription, BetterRate); "gateway" = the model gateway (claude and api only).
// The select needs a non-empty value, so "usual" stands for "" here.
export const PROVIDERS = [
  { value: "usual", label: "Usual account" },
  { value: "gateway", label: "Model gateway" },
];
const GATEWAY_ENGINES = ["claude", "api"];
export const MODES = [
  { value: "until_target", label: "Stop when the target difficulty is reached" },
  { value: "always", label: "Always run every round, keep the best" },
];

export const INSTRUCTION_MODES = [
  { value: "ai_draft", label: "AI draft for pre-screen", help: "AI writes a clearly labelled draft so the model tests start without waiting. You still write the real instruction yourself before Micro1." },
  { value: "human", label: "I write it myself", help: "Each task waits at the instruction step until you submit your own text." },
];

export type Stage = { engine: string; model: string; fallback: string[]; timeout_min: number | string; effort?: string; provider?: string };
export type Form = {
  stages: Record<string, Stage>;
  pipeline: { hardening_rounds: number; hardening_mode: string; target_tier: string };
  instruction_mode?: string;
  // limitfb: [claude_limit], [health], [harbor] ladder_effort (global settings only)
  claude_limit?: Row;
  health?: Row;
  ladder_effort?: Row;
};
const EXTRA_KEYS = ["claude_limit", "health", "ladder_effort"] as const;

export const toForm = (d: Row): Form => ({
  stages: Object.fromEntries(
    Object.entries((d.stages || {}) as Record<string, Row>).map(([k, s]) => [
      k,
      { engine: String(s.engine || "none"), model: String(s.model || ""), fallback: Array.isArray(s.fallback) ? s.fallback.map(String) : [], timeout_min: s.timeout_min ?? "", effort: s.effort ?? "", provider: s.provider === "gateway" ? "gateway" : "" },
    ]),
  ),
  // The server keeps hardening_rounds and hardening_mode at the top level (older builds nested them under `pipeline`).
  pipeline: {
    hardening_rounds: Number(d.hardening_rounds ?? d.pipeline?.hardening_rounds ?? 1),
    hardening_mode: String(d.hardening_mode || d.pipeline?.hardening_mode || "until_target"),
    target_tier: String(d.target_tier || d.pipeline?.target_tier || "HARD"),
  },
  ...(d.instruction_mode ? { instruction_mode: String(d.instruction_mode) } : {}),
  ...Object.fromEntries(EXTRA_KEYS.filter((k) => d[k] && typeof d[k] === "object").map((k) => [k, { ...d[k] }])),
});

function payload(f: Form, version: unknown) {
  const stages: Record<string, Row> = {};
  for (const [k, s] of Object.entries(f.stages)) {
    // An empty effort is sent as null so a cleared value really clears (the server merges fields).
    const out: Row = { engine: s.engine, model: s.model.trim(), fallback: s.fallback.map((x) => x.trim()).filter(Boolean), timeout_min: Number(s.timeout_min), effort: String(s.effort || "").trim() || null, provider: GATEWAY_ENGINES.includes(s.engine) ? s.provider || "" : "" };
    stages[k] = out;
  }
  // PUT /api/settings/stages reads hardening_rounds and hardening_mode at the top level; there is no global target difficulty.
  const extra: Row = {};
  if (f.claude_limit) extra.claude_limit = { enabled: !!f.claude_limit.enabled, failover: !!f.claude_limit.failover, probe_every_min: Number(f.claude_limit.probe_every_min) };
  if (f.health)
    extra.health = { enabled: !!f.health.enabled, every_min: Number(f.health.every_min), run_cap_usd: Number(f.health.run_cap_usd), day_cap_usd: Number(f.health.day_cap_usd), model: String(f.health.model || "").trim() };
  if (f.ladder_effort) extra.ladder_effort = Object.fromEntries(Object.entries(f.ladder_effort).map(([k, v]) => [k, String(v || "").trim()]));
  return { stages, hardening_rounds: f.pipeline.hardening_rounds, hardening_mode: f.pipeline.hardening_mode, ...(f.instruction_mode ? { instruction_mode: f.instruction_mode } : {}), ...extra, version };
}

const stageName = (k: string) => STAGE_SETTINGS.find((s) => s.key === k)?.label || k;

export function changes(a: Form, b: Form): string[] {
  const out: string[] = [];
  for (const k of Object.keys(b.stages)) {
    const x = a.stages[k];
    const y = b.stages[k];
    if (!x) continue;
    if (x.engine !== y.engine) out.push(`${stageName(k)}: ${ENGINE_LABEL[x.engine] || x.engine} → ${ENGINE_LABEL[y.engine] || y.engine}`);
    if ((x.provider || "") !== (y.provider || "")) out.push(`${stageName(k)}: account ${x.provider === "gateway" ? "model gateway" : "usual"} → ${y.provider === "gateway" ? "model gateway" : "usual"}`);
    if (x.model !== y.model) out.push(`${stageName(k)}: model ${x.model || "(none)"} → ${y.model || "(none)"}`);
    if (x.fallback.join(",") !== y.fallback.join(",")) out.push(`${stageName(k)}: fallback ${x.fallback.join(", ") || "(none)"} → ${y.fallback.join(", ") || "(none)"}`);
    if (String(x.timeout_min) !== String(y.timeout_min)) out.push(`${stageName(k)}: time limit ${x.timeout_min} → ${y.timeout_min} min`);
    if (String(x.effort || "") !== String(y.effort || "")) out.push(`${stageName(k)}: effort ${x.effort || "default"} → ${y.effort || "default"}`);
  }
  if (a.pipeline.hardening_rounds !== b.pipeline.hardening_rounds) out.push(`Hardening rounds: ${a.pipeline.hardening_rounds} → ${b.pipeline.hardening_rounds}`);
  if (a.pipeline.hardening_mode !== b.pipeline.hardening_mode)
    out.push(`Hardening: “${MODES.find((m) => m.value === a.pipeline.hardening_mode)?.label}” → “${MODES.find((m) => m.value === b.pipeline.hardening_mode)?.label}”`);
  if (a.instruction_mode && b.instruction_mode && a.instruction_mode !== b.instruction_mode)
    out.push(`Instruction: “${INSTRUCTION_MODES.find((m) => m.value === a.instruction_mode)?.label}” → “${INSTRUCTION_MODES.find((m) => m.value === b.instruction_mode)?.label}”`);
  if (a.pipeline.target_tier !== b.pipeline.target_tier && b.pipeline.target_tier) out.push(`Target difficulty: ${tierLabel(a.pipeline.target_tier)} → ${tierLabel(b.pipeline.target_tier)}`);
  const label: Record<string, string> = { claude_limit: "Claude limit", health: "Health checks", ladder_effort: "Model test effort" };
  for (const k of EXTRA_KEYS) {
    const x = a[k] || {};
    const y = b[k] || {};
    for (const f of Object.keys(y)) if (String(x[f] ?? "") !== String(y[f] ?? "")) out.push(`${label[k]}: ${f} ${String(x[f] ?? "") || "default"} → ${String(y[f] ?? "") || "default"}`);
  }
  return out;
}

export default function StageSettings() {
  const q = useStageSettings();
  const { data: meta } = useMeta();
  const base = useMemo(() => (q.data ? toForm(q.data) : null), [q.data]);
  const [form, setForm] = useState<Form | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (base) setForm(base);
  }, [base]);

  if (q.isLoading) return <LoadingRows rows={8} />;
  if (notAvailable(q.error) && !q.data) return <NotAvailable what="Model and stage settings" onRetry={() => q.refetch()} />;
  if (q.error && !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} what="the settings" />;
  if (!form || !base) return null;

  const diff = changes(base, form);
  const cap = Number(meta?.cap_usd || 500);
  const setStage = (k: string, patch: Partial<Stage>) => setForm({ ...form, stages: { ...form.stages, [k]: { ...form.stages[k], ...patch } } });
  const history: Row[] = Array.isArray(q.data?.history) ? q.data!.history : [];
  const savedAt = q.data?.saved_at || q.data?.updated_at || q.data?.created_at;

  const save = async () => {
    setErr("");
    const r = await act(() => api.put("/api/settings/stages", payload(form, q.data?.version)), {
      loading: "Saving settings…",
      success: "Settings saved. New tasks will use them.",
      invalidate: [keys.stages],
    });
    if (r.ok) {
      if (r.data && typeof r.data === "object" && (r.data as Row).stages) queryClient.setQueryData(keys.stages, r.data);
    } else if (r.error instanceof ApiError && r.error.status === 400) setErr(r.error.message || "The server didn't accept these settings. Check the values.");
  };

  return (
    <div className="grid gap-6">
      <p className="text-sm text-muted-foreground">Changes apply to tasks started after saving; running tasks keep their settings.</p>
      <Card>
        <CardHeader>
          <CardTitle>Stages</CardTitle>
          <p className="basis-full text-[13px] text-muted-foreground">Each step of the pipeline, the model that does it, and the account it's paid from.</p>
        </CardHeader>
        <CardContent className="px-2">
          <StageTable form={form} base={base} setStage={setStage} cap={cap} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Hardening</CardTitle>
          <p className="basis-full text-[13px] text-muted-foreground">After the model tests, a draft can be made harder and tested again.</p>
        </CardHeader>
        <CardContent>
          <PipelineFields form={form} setForm={setForm} idPrefix="g" />
        </CardContent>
      </Card>

      {form.instruction_mode && (
        <Card>
          <CardHeader>
            <CardTitle>Instruction mode</CardTitle>
            <p className="basis-full text-[13px] text-muted-foreground">
              Who writes the instruction when a draft reaches the instruction step. Applies at once, also to running tasks. An AI draft is always labelled and never counts as your instruction for Micro1.
            </p>
          </CardHeader>
          <CardContent>
            <fieldset className="grid gap-3">
              <legend className="sr-only">Instruction mode</legend>
              {INSTRUCTION_MODES.map((m) => (
                <label key={m.value} className="flex cursor-pointer items-start gap-2.5 text-sm">
                  <input
                    type="radio"
                    name="instruction_mode"
                    className="mt-1 size-4 accent-[var(--primary)]"
                    checked={form.instruction_mode === m.value}
                    onChange={() => setForm({ ...form, instruction_mode: m.value })}
                  />
                  <span>
                    <span className="font-medium">{m.label}</span>
                    <span className="block text-[13px] text-muted-foreground">{m.help}</span>
                  </span>
                </label>
              ))}
            </fieldset>
          </CardContent>
        </Card>
      )}

      <ClaudeLimitCard form={form} setForm={setForm} state={meta?.claude_limit} />
      {form.health && <HealthCard form={form} setForm={setForm} />}
      {form.ladder_effort && <LadderEffortCard form={form} setForm={setForm} />}

      {err && (
        <p role="alert" className="rounded-lg bg-danger-soft px-4 py-3 text-sm">
          {err}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-4">
        <p className="text-[13px] text-muted-foreground">
          {q.data?.version != null ? `Version ${q.data.version}` : "Current settings"}
          {savedAt ? ` · saved ${fmtTime(savedAt)}` : ""}
          {diff.length ? ` · ${diff.length} unsaved ${diff.length === 1 ? "change" : "changes"}` : ""}
        </p>
        <div className="flex gap-2">
          {diff.length > 0 && (
            <ConfirmButton variant="ghost" title="Discard your changes?" confirmLabel="Discard" body={<p>The form goes back to the saved settings.</p>} onConfirm={() => setForm(base)}>
              Discard
            </ConfirmButton>
          )}
          <ConfirmButton
            variant="default"
            disabled={!diff.length}
            title="Save these settings?"
            confirmLabel="Save"
            body={
              <>
                <ul className="ml-5 list-disc space-y-1 text-foreground">
                  {diff.map((d) => (
                    <li key={d}>{d}</li>
                  ))}
                </ul>
                <p>Changes apply to tasks started after saving; running tasks keep their settings.</p>
              </>
            }
            onConfirm={save}
          >
            Save…
          </ConfirmButton>
        </div>
      </div>

      {history.length > 0 && (
        <Details label={`Earlier versions (${history.length})`}>
          <ul className="grid gap-1 text-[13px]">
            {history.map((h, i) => (
              <li key={i} className="flex gap-4">
                <span className="w-20 text-muted-foreground tabular-nums">Version {h.version}</span>
                <span>{fmtTime(h.saved_at || h.created_at || h.ts)}</span>
              </li>
            ))}
          </ul>
        </Details>
      )}
    </div>
  );
}

/** The stage table, shared by the global Models & stages page and a task's "Settings for this task" card. */
export function StageTable({ form, base, setStage, cap, overridden }: { form: Form; base: Form; setStage: (k: string, patch: Partial<Stage>) => void; cap: number; overridden?: (k: string) => boolean }) {
  const keysInOrder = [...STAGE_SETTINGS.map((s) => s.key).filter((k) => k in form.stages), ...Object.keys(form.stages).filter((k) => !STAGE_SETTINGS.some((s) => s.key === k))];
  return (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="min-w-44">Step</TableHead>
                <TableHead className="min-w-32">Runs on</TableHead>
                <TableHead className="min-w-44">Model</TableHead>
                <TableHead className="min-w-44">Fallback models</TableHead>
                <TableHead className="w-28">Time limit (min)</TableHead>
                <TableHead className="w-28">Effort</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {keysInOrder.map((k) => {
                const s = form.stages[k];
                const info = STAGE_SETTINGS.find((x) => x.key === k);
                const acct = accountOf(s.engine, cap, s.provider);
                const changed = JSON.stringify(s) !== JSON.stringify(base.stages[k]);
                return (
                  <TableRow key={k} className={cn("align-top hover:bg-transparent", changed && "bg-primary-soft/50")}>
                    <TableCell className="align-top">
                      <p className="font-medium">{info?.label || k}</p>
                      {info?.help && <p className="text-[13px] text-muted-foreground">{info.help}</p>}
                      {overridden?.(k) && <p className="text-xs font-medium text-primary">Set for this task</p>}
                      <Badge tone={acct.tone} className="mt-1.5 whitespace-normal">
                        {acct.label}
                      </Badge>
                    </TableCell>
                    <TableCell className="align-top">
                      <Select value={s.engine} onValueChange={(v) => setStage(k, { engine: v, provider: GATEWAY_ENGINES.includes(v) ? s.provider : "" })} options={ENGINES} label={`${info?.label || k}: runs on`} className="w-full" />
                      {GATEWAY_ENGINES.includes(s.engine) && (
                        <Select value={s.provider === "gateway" ? "gateway" : "usual"} onValueChange={(v) => setStage(k, { provider: v === "gateway" ? "gateway" : "" })} options={PROVIDERS} label={`${info?.label || k}: account`} className="mt-1.5 w-full" />
                      )}
                    </TableCell>
                    <TableCell className="align-top">
                      <Input value={s.model} onChange={(e) => setStage(k, { model: e.target.value })} aria-label={`${info?.label || k}: model`} spellCheck={false} className="font-mono text-xs" disabled={s.engine === "none"} />
                    </TableCell>
                    <TableCell className="align-top">
                      <Input
                        value={s.fallback.join(", ")}
                        onChange={(e) => setStage(k, { fallback: e.target.value.split(",").map((x) => x.trimStart()) })}
                        aria-label={`${info?.label || k}: fallback models, separated by commas`}
                        placeholder="none"
                        spellCheck={false}
                        className="font-mono text-xs"
                        disabled={s.engine === "none"}
                      />
                    </TableCell>
                    <TableCell className="align-top">
                      <Input type="number" min={1} inputMode="numeric" value={s.timeout_min} onChange={(e) => setStage(k, { timeout_min: e.target.value })} aria-label={`${info?.label || k}: time limit in minutes`} className="tabular-nums" />
                    </TableCell>
                    <TableCell className="align-top">
                      <Input value={s.effort || ""} onChange={(e) => setStage(k, { effort: e.target.value })} aria-label={`${info?.label || k}: effort`} placeholder="default" spellCheck={false} />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
  );
}

// ---------------------------------------------------------------- limitfb cards
function Toggle({ label, help, checked, onChange }: { label: string; help: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 text-sm">
      <Switch checked={checked} onCheckedChange={onChange} className="mt-0.5" />
      <span>
        <span className="font-medium">{label}</span>
        <span className="block text-[13px] text-muted-foreground">{help}</span>
      </span>
    </label>
  );
}

/** Claude-limit mode: the live flag with a manual on/off toggle (applies at once), and its settings (saved with the form). */
function ClaudeLimitCard({ form, setForm, state }: { form: Form; setForm: (f: Form) => void; state?: Row }) {
  const c = form.claude_limit;
  const limited = !!state?.limited;
  const [until, setUntil] = useState("");
  const set = (patch: Row) => setForm({ ...form, claude_limit: { ...(c || {}), ...patch } });
  return (
    <Card id="claude-limit">
      <CardHeader>
        <CardTitle>Claude usage limit</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          When the shared Claude subscription hits its limit, new tasks don't start, Claude steps run on their Codex (BetterRate) fallback, and Haiku/Opus model tests wait for the reset. A check with Haiku clears it at the reset time.
        </p>
      </CardHeader>
      <CardContent className="grid gap-5">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-3">
          <div className="text-sm">
            <p className="font-medium">{limited ? "Claude limited" : "Claude available"}</p>
            <p className="text-[13px] text-muted-foreground">
              {limited
                ? `${state?.until ? `Resets at ${fmtTime(state.until)}` : "No reset time"}${state?.manual ? " · set by hand" : state?.source ? ` · detected by ${state.source}` : ""}`
                : state?.restored_at
                  ? `Last cleared ${fmtTime(state.restored_at)}`
                  : "No limit recorded"}
              {state?.last_probe_at ? ` · last check ${fmtTime(state.last_probe_at)}` : ""}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {!limited && (
              <Input value={until} onChange={(e) => setUntil(e.target.value)} placeholder="reset (optional, 2026-12-01T09:00:00Z)" aria-label="Reset time in UTC (optional)" className="w-72 font-mono text-xs" spellCheck={false} />
            )}
            <ConfirmButton
              variant={limited ? "default" : "outline"}
              title={limited ? "Mark Claude as available?" : "Mark Claude as limited?"}
              confirmLabel={limited ? "Claude is available" : "Claude is limited"}
              body={
                limited ? (
                  <p>New tasks may start again, Claude steps use Claude again, and waiting Haiku/Opus tests run at their next check.</p>
                ) : (
                  <p>New tasks stop starting, Claude steps run on Codex (BetterRate, billed) at once, and Haiku/Opus tests wait. {until ? "The check with Haiku clears it after the reset time." : "Without a reset time only you can clear it."}</p>
                )
              }
              onConfirm={() =>
                act(() => api.post("/api/claude-limit", limited ? { limited: false } : { limited: true, ...(until.trim() ? { until: until.trim() } : {}), reason: "set on the dashboard" }), {
                  loading: "Saving…",
                  success: limited ? "Claude marked available" : "Claude marked limited",
                  invalidate: [keys.meta],
                })
              }
            >
              {limited ? "Mark available…" : "Mark limited…"}
            </ConfirmButton>
          </div>
        </div>
        {c && (
          <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_12rem]">
            <div className="grid gap-3">
              <Toggle label="Claude-limit mode" help="Detect the limit and react to it. Off: the old behaviour (each step waits on its own)." checked={!!c.enabled} onChange={(v) => set({ enabled: v })} />
              <Toggle label="Fail over to Codex" help="While limited, Claude steps run on their Codex fallback at once (gpt-6.2-sol for build/revise/repair if none is set)." checked={!!c.failover} onChange={(v) => set({ failover: v })} />
            </div>
            <Field label="Check every (min)" htmlFor="cl-probe">
              <Input id="cl-probe" type="number" min={5} max={240} value={String(c.probe_every_min ?? 15)} onChange={(e) => set({ probe_every_min: e.target.value })} className="tabular-nums" />
            </Field>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function HealthCard({ form, setForm }: { form: Form; setForm: (f: Form) => void }) {
  const h = form.health || {};
  const set = (patch: Row) => setForm({ ...form, health: { ...h, ...patch } });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Health checks</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          Checks services, the dashboard URL, stuck tasks, old holds, journal errors, spend and the Claude limit. Only when something is wrong, Codex diagnoses it; it may restart a failed service or retry a stopped step (at most twice a day per task). Everything else becomes a notification.
        </p>
      </CardHeader>
      <CardContent className="grid gap-4">
        <Toggle label="Run health checks" help="Off: the timer still fires but does nothing." checked={!!h.enabled} onChange={(v) => set({ enabled: v })} />
        <div className="grid gap-4 sm:grid-cols-4">
          <Field label="Every (min)" htmlFor="h-every">
            <Input id="h-every" type="number" min={10} value={String(h.every_min ?? 30)} onChange={(e) => set({ every_min: e.target.value })} className="tabular-nums" />
          </Field>
          <Field label="Cap per run ($)" htmlFor="h-run">
            <Input id="h-run" type="number" step="0.05" min={0} value={String(h.run_cap_usd ?? 0.5)} onChange={(e) => set({ run_cap_usd: e.target.value })} className="tabular-nums" />
          </Field>
          <Field label="Cap per day ($)" htmlFor="h-day">
            <Input id="h-day" type="number" step="0.5" min={0} value={String(h.day_cap_usd ?? 8)} onChange={(e) => set({ day_cap_usd: e.target.value })} className="tabular-nums" />
          </Field>
          <Field label="Model" htmlFor="h-model">
            <Input id="h-model" value={String(h.model ?? "")} onChange={(e) => set({ model: e.target.value })} className="font-mono text-xs" spellCheck={false} />
          </Field>
        </div>
      </CardContent>
    </Card>
  );
}

const LADDER_MODELS = [
  { key: "luna", label: "Luna", values: ["", "none", "minimal", "low", "medium", "high", "xhigh", "max"] },
  { key: "haiku", label: "Haiku", values: ["", "low", "medium", "high", "xhigh", "max"] },
  { key: "sol", label: "Sol", values: ["", "none", "minimal", "low", "medium", "high", "xhigh", "max"] },
  { key: "opus", label: "Opus", values: ["", "low", "medium", "high", "xhigh", "max"] },
];

function LadderEffortCard({ form, setForm }: { form: Form; setForm: (f: Form) => void }) {
  const e = form.ladder_effort || {};
  return (
    <Card>
      <CardHeader>
        <CardTitle>Model test effort</CardTitle>
        <p className="basis-full text-[13px] text-muted-foreground">
          The reasoning effort each test model runs at. Applies to model test stages that start after saving. Default = the test harness's own default (tiers from before this setting ran at default).
        </p>
      </CardHeader>
      <CardContent>
        <div className="grid gap-4 sm:grid-cols-4">
          {LADDER_MODELS.map((m) => (
            <Field key={m.key} label={m.label} htmlFor={`le-${m.key}`}>
              <Select
                id={`le-${m.key}`}
                value={String(e[m.key] || "") || "default"}
                onValueChange={(v) => setForm({ ...form, ladder_effort: { ...e, [m.key]: v === "default" ? "" : v } })}
                options={m.values.map((v) => ({ value: v || "default", label: v || "default" }))}
                label={`${m.label} effort`}
                className="w-full"
              />
            </Field>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

/** Hardening rounds, target difficulty and when to stop. */
export function PipelineFields({ form, setForm, idPrefix, showTarget = false }: { form: Form; setForm: (f: Form) => void; idPrefix: string; showTarget?: boolean }) {
  return (
    <div className={cn("grid gap-5", showTarget ? "sm:grid-cols-[12rem_12rem_minmax(0,1fr)]" : "sm:grid-cols-[12rem_minmax(0,1fr)]")}>
          <Field label="Rounds" htmlFor={`${idPrefix}-hr`}>
            <Select
              id={`${idPrefix}-hr`}
              value={String(form.pipeline.hardening_rounds)}
              onValueChange={(v) => setForm({ ...form, pipeline: { ...form.pipeline, hardening_rounds: Number(v) } })}
              options={[1, 2, 3, 4, 5].map((n) => ({ value: String(n), label: `${n} ${n === 1 ? "round" : "rounds"}` }))}
              label="Hardening rounds"
              className="w-full"
            />
          </Field>
          {showTarget && <Field label="Target difficulty" htmlFor={`${idPrefix}-tt`}>
            <Select
              id={`${idPrefix}-tt`}
              value={form.pipeline.target_tier}
              onValueChange={(v) => setForm({ ...form, pipeline: { ...form.pipeline, target_tier: v } })}
              options={["HARD", "MEDIUM", "EASY"].map((t) => ({ value: t, label: tierLabel(t) }))}
              label="Target difficulty"
              className="w-full"
            />
          </Field>}
          <fieldset className="grid gap-2">
            <legend className="mb-1.5 text-[13px] font-medium">When to stop</legend>
            {MODES.map((m) => (
              <label key={m.value} className="flex cursor-pointer items-center gap-2.5 text-sm">
                <input
                  type="radio"
                  name={`${idPrefix}-hardening_mode`}
                  value={m.value}
                  checked={form.pipeline.hardening_mode === m.value}
                  onChange={() => setForm({ ...form, pipeline: { ...form.pipeline, hardening_mode: m.value } })}
                  className="size-4 accent-[var(--primary)]"
                />
                {m.label}
              </label>
            ))}
          </fieldset>
    </div>
  );
}
