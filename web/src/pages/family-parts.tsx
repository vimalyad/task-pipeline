// Pieces of the task page. Each handles its own loading, empty and "not available yet" states.
import { Fragment, lazy, ReactNode, Suspense, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Bot, Check, Copy, FolderOpen, Hand, Package, PenLine, X } from "lucide-react";
import { api, enc, errorText, filesLink, fmtTime, isConflict, parseJson, plural, relTime, Row } from "@/lib/api";
import { categoryLabel, categoryTone, draftName, fmtReward, holdInfo, humanize, modelName, QC_PHASE, REWARD_PASS, SOURCE, tierLabel, trialReward } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { act, keys, queryClient, useAgentRuns, useInstruction } from "@/lib/query";
import { Counts, DIFFICULTY_RULES, evaluate, MODELS, ModelKey, trialKind } from "@/lib/tiers";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input, ScrollArea, Separator, Textarea } from "@/components/ui/basic";
import { Select } from "@/components/ui/overlay";
import { AttemptChips, TrialSheet } from "./family-controls";
import { Downloads } from "@/components/downloads";
import { Markdown } from "@/components/markdown";
import { ConfirmButton, Details, EmptyState, ErrorState, Facts, LoadingRows, NotAvailable, QcBadge } from "@/components/common";

// ---------------------------------------------------------------- "Waiting for you"
export function WaitingPanel({ id, holds, onWrite }: { id: string; holds: Row[]; onWrite: () => void }) {
  const now = useNow(30000);
  if (!holds.length) return null;
  const release = (kind: string) =>
    act(
      () =>
        api.post(`/api/families/${enc(id)}/release`, { hold: kind }).then((r: Row) => {
          if (Array.isArray(r?.holds)) queryClient.setQueryData<Row>(keys.family(id), (d) => (d ? { ...d, holds: r.holds, family: { ...d.family, holds: r.holds } } : d));
          return r;
        }),
      {
        loading: "Releasing…",
        success: `${holdInfo(kind).title}: released`,
        error: (e) => (isConflict(e) ? "This was already released or changed. The page now shows the latest state." : errorText(e)),
        invalidate: [keys.family(id), keys.families, keys.meta],
      },
    );
  return (
    <section aria-labelledby="wait-h" className="rounded-xl bg-warning-soft px-5 py-4">
      <h2 id="wait-h" className="flex items-center gap-2 text-[15px] font-semibold">
        <Hand className="size-4 text-warning" /> Waiting for you
      </h2>
      <ul className="mt-3 grid gap-4">
        {holds.map((h) => {
          const info = holdInfo(h.kind);
          return (
            <li key={h.kind} className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
              <div className="min-w-0 flex-1 basis-80">
                <p className="font-medium">{info.title}</p>
                <p className="text-muted-foreground">{info.explain}</p>
                {(h.note || h.since) && (
                  <p className="mt-1 text-[13px] text-muted-foreground">
                    {h.note && <span className="text-foreground">{h.note}</span>}
                    {h.note && h.since && " · "}
                    {h.since && <span title={fmtTime(h.since)}>since {relTime(h.since, now)}</span>}
                  </p>
                )}
              </div>
              <div className="flex flex-wrap gap-2">
                {h.kind === "instruction" && (
                  <Button onClick={onWrite}>
                    <PenLine /> Write the instruction
                  </Button>
                )}
                <ConfirmButton
                  variant={h.kind === "instruction" ? "ghost" : "default"}
                  title={`${info.action}?`}
                  confirmLabel={info.action}
                  body={
                    <>
                      <p>{info.confirm}</p>
                      <p>Only this hold is released. Other reasons this task is waiting, and the global pause, stay as they are.</p>
                    </>
                  }
                  onConfirm={() => release(h.kind)}
                >
                  {info.action}
                </ConfirmButton>
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------- markdown (safe; see components/markdown.tsx)
export function MarkdownLite({ text, className }: { text: string; className?: string }) {
  return <Markdown text={text} className={className} />;
}

/** Facts to cover: list items from requirements_md, tickable (remembered on this device only). */
function Checklist({ md, storageKey }: { md: string; storageKey: string }) {
  const items = useMemo(() => {
    const out: { kind: "h" | "i"; text: string }[] = [];
    for (const ln of String(md || "").split(/\r?\n/)) {
      const h = ln.match(/^\s*#{1,6}\s+(.*)$/);
      const li = ln.match(/^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.*)$/);
      if (h) out.push({ kind: "h", text: h[1] });
      else if (li && li[1].trim()) out.push({ kind: "i", text: li[1].trim() });
    }
    return out;
  }, [md]);
  const [done, setDone] = useState<Record<number, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem(storageKey) || "{}");
    } catch {
      return {};
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(done));
    } catch {
      /* storage unavailable */
    }
  }, [done, storageKey]);
  const total = items.filter((x) => x.kind === "i").length;
  if (!total) return <MarkdownLite text={md || "No checklist was provided for this draft."} className="text-muted-foreground" />;
  const n = items.filter((x, i) => x.kind === "i" && done[i]).length;
  return (
    <div>
      <p className="mb-3 text-[13px] text-muted-foreground">
        {n} of {total} covered · ticks are only saved on this device
      </p>
      <ul className="grid gap-1.5">
        {items.map((x, i) =>
          x.kind === "h" ? (
            <li key={i} className="mt-2 text-[13px] font-semibold">
              {x.text}
            </li>
          ) : (
            <li key={i}>
              <label className="flex cursor-pointer items-start gap-2.5 text-sm">
                <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--primary)]" checked={!!done[i]} onChange={(e) => setDone({ ...done, [i]: e.target.checked })} />
                <span className={cn(done[i] && "text-muted-foreground line-through")}>{x.text}</span>
              </label>
            </li>
          ),
        )}
      </ul>
    </div>
  );
}

// ---------------------------------------------------------------- instruction step
export function InstructionView({ id }: { id: string }) {
  const q = useInstruction(id);
  if (q.isLoading) return <LoadingRows rows={6} />;
  if (q.error && !q.data) return notAvailableOr(q.error, () => q.refetch(), "writing the instruction here");
  const ins: Row = q.data || {};
  if (ins.status === "submitted") return <SubmittedInstruction ins={ins} id={id} />;
  if (ins.status === "waiting") return <InstructionEditor id={id} ins={ins} />;
  return (
    <EmptyState title="No instruction is needed right now" icon={<PenLine />}>
      When a draft needs one, it appears under “Waiting for you” and you write it here.
    </EmptyState>
  );
}
const notAvailableOr = (e: unknown, retry: () => void, what: string) => (e ? <ErrorState error={e} onRetry={retry} what={what} /> : <NotAvailable what={what} />);

// The transcript viewer lives in the Agents chunk; load it only when someone opens the drafting run.
const TranscriptSheet = lazy(() => import("./family-agents").then((m) => ({ default: m.TranscriptSheet })));

function SubmittedInstruction({ ins, id }: { ins: Row; id: string }) {
  const ai = ins.origin === "ai_draft";
  const [run, setRun] = useState<Row | null>(null);
  // the drafting run's full row (model, time, cost, prompt) from the agent runs list; the id alone is enough for the transcript
  const runs = useAgentRuns(id, ai && !!ins.draft_run_id);
  const draftRun: Row = (runs.data || []).find((r: Row) => r.id === ins.draft_run_id) || {
    id: ins.draft_run_id, role: "instruction", stage: "instruction", version: ins.version, family_id: id, transcript_path: String(ins.draft_run_id || ""),
  };
  return (
    <div className="grid max-w-3xl gap-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        {ai ? (
          <Badge tone="warning">
            <Bot /> Written by AI (pre-screen draft)
          </Badge>
        ) : (
          <Badge tone="success">
            <Check /> Submitted
          </Badge>
        )}
        <span className="text-[13px] text-muted-foreground">
          {draftName(ins.version)} · {fmtTime(ins.submitted_at)}
        </span>
      </div>
      {ai && (
        <div className="grid gap-2 rounded-lg bg-warning-soft px-4 py-3 text-sm">
          <p>
            <b className="font-medium">This instruction was written by AI so the model tests could start.</b> It is only for pre-screening. Micro1 requires you to write the instruction
            yourself, so write a new one in your rv session before you submit. Don't edit or polish this text.
          </p>
          {ins.origin_note && <p className="text-[13px] text-muted-foreground">Label corrected: {ins.origin_note}</p>}
          {ins.draft_run_id && (
            <p>
              <Button variant="outline" size="sm" onClick={() => setRun(draftRun)}>
                <Bot /> See how the AI wrote it
              </Button>
            </p>
          )}
        </div>
      )}
      {run && (
        <Suspense fallback={null}>
          <TranscriptSheet run={run} onClose={() => setRun(null)} familyId={id} />
        </Suspense>
      )}
      <Card>
        <CardContent className="text-[15px] leading-7 whitespace-pre-wrap">{ins.text || <span className="text-muted-foreground">(empty)</span>}</CardContent>
      </Card>
      {ins.sha256 && (
        <p className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
          Fingerprint (SHA-256): <code className="font-mono text-xs break-all text-foreground">{ins.sha256}</code>
          <CopyButton text={ins.sha256} label="Copy fingerprint" />
        </p>
      )}
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      onClick={() =>
        navigator.clipboard?.writeText(text).then(
          () => toast.success("Copied"),
          () => toast.error("Couldn't copy. Select the text and copy it by hand."),
        )
      }
    >
      <Copy />
    </Button>
  );
}

/** While the gate is open in "AI draft for pre-screen" mode: what the drafter is doing for this draft. */
function DrafterNote({ d }: { d?: Row | null }) {
  if (!d || !d.state) return null;
  if (d.state === "drafting" || d.state === "drafted")
    return (
      <p role="status" className="flex items-start gap-2 rounded-lg bg-muted px-4 py-3 text-sm">
        <Bot className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <span>
          AI is writing a pre-screen draft of this instruction (started {fmtTime(d.ts)}). It will be submitted and clearly labelled as AI-written, so the model tests can start. You can
          still submit your own text first.
        </span>
      </p>
    );
  if (d.state === "failed" && !d.superseded)
    return (
      <p role="alert" className="rounded-lg bg-warning-soft px-4 py-3 text-sm">
        <b className="font-medium">The AI draft didn't work out</b>, so this task waits for you. {d.reason ? <span className="text-muted-foreground">({String(d.reason).slice(0, 200)})</span> : null}
      </p>
    );
  return null;
}

function InstructionEditor({ id, ins }: { id: string; ins: Row }) {
  const storageKey = `instruction:${id}:v${ins.version}`;
  const initial = (() => {
    try {
      const saved = localStorage.getItem(storageKey);
      if (saved != null) return { text: saved, from: "saved" as const };
    } catch {
      /* storage unavailable */
    }
    if (ins.text) return { text: String(ins.text), from: "server" as const };
    if (ins.prefill) return { text: String(ins.prefill), from: "prefill" as const };
    return { text: "", from: "empty" as const };
  })();
  const [text, setText] = useState(initial.text);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const t = window.setTimeout(() => {
      try {
        localStorage.setItem(storageKey, text);
      } catch {
        /* storage unavailable */
      }
    }, 400);
    return () => window.clearTimeout(t);
  }, [text, storageKey]);
  const words = text.trim() ? text.trim().split(/\s+/).length : 0;
  const submit = async () => {
    setBusy(true);
    const r = await act(() => api.put(`/api/families/${enc(id)}/instruction`, { text }), {
      loading: "Submitting the instruction…",
      success: "Instruction submitted. The task continues.",
      // 409 says why: already submitted (write-once), no instruction waiting, or the workflow moved past this draft's gate.
      error: (e) => (isConflict(e) ? `Not submitted: ${(e as { message?: string }).message || "this instruction was already submitted or is no longer needed"}. Your text is kept on this device.` : errorText(e)),
      invalidate: [keys.instruction(id), keys.family(id), keys.families],
    });
    setBusy(false);
    if (r.ok) {
      const d: Row = r.data || {};
      queryClient.setQueryData<Row>(keys.instruction(id), { ...ins, ...d, text, status: "submitted" });
      try {
        localStorage.removeItem(storageKey);
      } catch {
        /* storage unavailable */
      }
    }
  };
  return (
    <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
      <div className="grid gap-3">
        <DrafterNote d={ins.drafter} />
        <p className="rounded-lg bg-primary-soft px-4 py-3 text-sm">
          <b className="font-medium">Write this yourself.</b> Micro1 requires the instruction to be written by a person, so this box has no suggestions or auto-complete.
        </p>
        {initial.from === "prefill" && (
          <p className="text-[13px] text-muted-foreground">Started from the previous draft's instruction. Change it to fit {draftName(ins.version)}.</p>
        )}
        <label htmlFor="ins-text" className="text-[13px] font-medium">
          Instruction for {draftName(ins.version)}
        </label>
        <Textarea
          id="ins-text"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={22}
          autoComplete="off"
          data-gramm="false"
          className="min-h-[50vh] px-4 py-3 text-[15px] leading-7"
          placeholder="Describe the task the way a person would explain it to a colleague…"
        />
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-[13px] text-muted-foreground tabular-nums">
            {plural(words, "word")} · draft saved on this device
          </span>
          <ConfirmButton
            variant="default"
            disabled={busy || words < 5}
            title={`Submit the instruction for ${draftName(ins.version)}?`}
            confirmLabel="Submit instruction"
            body={
              <>
                <p>Once submitted it is locked for this draft and the task continues to the next step.</p>
                <p>
                  It is {plural(words, "word")} long. Make sure it covers the facts in the checklist.
                </p>
              </>
            }
            onConfirm={submit}
          >
            Submit…
          </ConfirmButton>
        </div>
      </div>
      <aside className="grid gap-4 lg:sticky lg:top-20">
        <Card>
          <CardHeader>
            <CardTitle>Facts to cover</CardTitle>
          </CardHeader>
          <CardContent>
            <ScrollArea className="max-h-[32vh] pr-2">
              <Checklist md={ins.requirements_md || ""} storageKey={`instruction-check:${id}:v${ins.version}`} />
            </ScrollArea>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Task spec</CardTitle>
          </CardHeader>
          <CardContent>
            <ScrollArea className="max-h-[36vh] pr-2">
              <MarkdownLite text={ins.spec_md || "No spec was provided."} className="text-muted-foreground" />
            </ScrollArea>
          </CardContent>
        </Card>
      </aside>
    </div>
  );
}

// ---------------------------------------------------------------- Micro1 details (author)
export function AuthorCard({ id, author }: { id: string; author: Row | null | undefined }) {
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({ name: "", email: "", task_id: "" });
  const [busy, setBusy] = useState(false);
  const start = () => {
    setForm({ name: author?.name || "", email: author?.email || "", task_id: author?.task_id || "" });
    setEditing(true);
  };
  const save = async () => {
    setBusy(true);
    const r = await act(() => api.put(`/api/families/${enc(id)}/author`, form), {
      loading: "Saving Micro1 details…",
      success: "Micro1 details saved",
      invalidate: [keys.family(id)],
    });
    setBusy(false);
    if (r.ok) {
      queryClient.setQueryData<Row>(keys.family(id), (d) => (d ? { ...d, author: { ...form }, family: { ...d.family, author: { ...form } } } : d));
      setEditing(false);
    }
  };
  return (
    <Card>
      <CardHeader>
        <CardTitle>Micro1 details</CardTitle>
        {author !== undefined && !editing && (
          <Button variant="ghost" size="sm" onClick={start}>
            Edit
          </Button>
        )}
      </CardHeader>
      <CardContent>
        {author === undefined ? (
          <p className="text-sm text-muted-foreground">Not available yet. The server is being updated.</p>
        ) : editing ? (
          <form
            className="grid gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
          >
            <Field label="Author name" htmlFor="au-name">
              <Input id="au-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} autoComplete="name" />
            </Field>
            <Field label="Author email" htmlFor="au-email">
              <Input id="au-email" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} autoComplete="email" />
            </Field>
            <Field label="Micro1 task ID" htmlFor="au-task">
              <Input id="au-task" value={form.task_id} onChange={(e) => setForm({ ...form, task_id: e.target.value })} spellCheck={false} />
            </Field>
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={busy}>
                {busy ? "Saving…" : "Save"}
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setEditing(false)}>
                Cancel
              </Button>
            </div>
          </form>
        ) : (
          <Facts
            items={[
              ["Author", author?.name || <span className="text-subtle">Not set</span>],
              ["Email", author?.email || <span className="text-subtle">Not set</span>],
              ["Task ID", author?.task_id ? <span className="font-mono text-[13px]">{author.task_id}</span> : <span className="text-subtle">Not set</span>],
            ]}
          />
        )}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- clean packages
export function PackagesCard({ id, packages }: { id: string; packages: Row[] | undefined }) {
  if (!packages?.length) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Package className="size-4 text-success" /> Ready to package
        </CardTitle>
        <CardDescription>Clean copies with the reference solution check done.</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3">
        {packages.map((p) => {
          const runs = Number(p.oracle?.runs ?? 0);
          const passes = Number(p.oracle?.passes ?? 0);
          return (
            <div key={`${p.version}-${p.path}`} className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="font-medium">{draftName(p.version)}</p>
                <p className="text-[13px] text-muted-foreground">
                  {runs ? `Reference solution passed ${passes} of ${runs} runs` : "Reference solution not checked yet"}
                  {p.sha256 && (
                    <span title={`SHA-256 ${p.sha256}`}>
                      {" "}
                      · Fingerprint <span className="font-mono">{String(p.sha256).slice(0, 12)}</span>
                    </span>
                  )}
                </p>
                {p.oracle_advisory && (
                  <p className="mt-1 text-[13px] text-warning" title={p.oracle_note ? String(p.oracle_note) : undefined}>
                    This check is only a guide here. Check this with <code className="font-mono text-xs">rv oracle</code> on a Docker host before submitting.
                  </p>
                )}
              </div>
              {p.path && (
                <Button variant="ghost" size="sm" asChild>
                  <Link to={filesLink(p.path)}>
                    <FolderOpen /> Open files
                  </Link>
                </Button>
              )}
              <Downloads
                id={id}
                version={p.version}
                className="basis-full"
                items={[
                  { kind: "clean", label: "Download clean package" },
                  { kind: "full", label: "Download full draft" },
                ]}
              />
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
function CardDescription({ children }: { children: ReactNode }) {
  return <p className="basis-full text-[13px] text-muted-foreground">{children}</p>;
}

// ---------------------------------------------------------------- model tests
const LIMITS: Record<string, { Easy?: number; Medium?: number; Hard?: number }> = {
  luna: { Easy: 3 },
  haiku: { Easy: 3 },
  lh: { Easy: 5 },
  sol: { Medium: 6, Hard: 4 },
  opus: { Hard: 2 },
};

/** Scored rewards per model for one draft (external tasks report fractional rewards). */
function rewardsByModel(trials: Row[], version: number) {
  const by = new Map<string, number[]>();
  for (const t of trials) {
    if (Number(t.version) !== Number(version) || t.model === "oracle") continue;
    // External tasks keep the continuous reward in gates.reward_float; `reward` is only the 0/1 pass under the ≥ 0.8 rule.
    const r = trialReward(t) ?? (t.reward == null || isNaN(Number(t.reward)) ? null : Number(t.reward));
    if (r == null) continue;
    by.set(String(t.model), [...(by.get(String(t.model)) || []), r]);
  }
  const order = (m: string) => {
    const i = MODELS.findIndex((x) => x.key === m);
    return i < 0 ? 99 : i;
  };
  return [...by.entries()].sort((a, b) => order(a[0]) - order(b[0]) || a[0].localeCompare(b[0]));
}
/** "Opus 2/4 at ≥ 0.8 · Sol 1/8 at ≥ 0.8" for the drafts list. */
export function rewardLine(trials: Row[], version: number) {
  return rewardsByModel(trials, version)
    .map(([m, xs]) => `${modelName(m)} ${xs.filter((x) => x >= REWARD_PASS).length}/${xs.length} at ≥ ${REWARD_PASS}`)
    .join(" · ");
}

/** External (Pravah) tasks: show the reward of every attempt instead of pass/fail chips, plus a pass count at ≥ 0.8. */
function RewardTests({ trials, version, counts }: { trials: Row[]; version: number; counts: Partial<Record<ModelKey, Counts>> }) {
  const [openTrial, setOpenTrial] = useState<Row | null>(null);
  const rows = rewardsByModel(trials, version);
  // The trial behind each reward chip, in the same order as rewardsByModel, so a chip can open its attempt.
  const rowsBy = new Map<string, Row[]>();
  for (const t of trials) {
    if (Number(t.version) !== Number(version) || t.model === "oracle") continue;
    if ((trialReward(t) ?? (t.reward == null || isNaN(Number(t.reward)) ? null : Number(t.reward))) == null) continue;
    rowsBy.set(String(t.model), [...(rowsBy.get(String(t.model)) || []), t]);
  }
  const oracle = trials.filter((t) => Number(t.version) === Number(version) && t.model === "oracle");
  const oracleRewards = oracle.map(trialReward).filter((x): x is number => x != null);
  const oracleLine = oracle.length ? (
    <p className="text-[13px] text-muted-foreground">
      Reference solution: {oracleRewards.length ? `reward ${oracleRewards.map(fmtReward).join(", ")}` : "no reward recorded"}
      {oracle.length > oracleRewards.length ? ` (${oracle.length - oracleRewards.length} of ${oracle.length} runs not scored)` : ""}.
    </p>
  ) : null;
  if (!rows.length) {
    const line = MODELS.filter((m) => counts[m.key]).map((m) => `${m.label} ${counts[m.key]!.passes} of ${counts[m.key]!.passes + counts[m.key]!.fails}`);
    return (
      <p className="text-sm text-muted-foreground">
        {line.length ? `Tested only: ${line.join(" · ")} passed. The individual rewards weren't recorded.` : `The models haven't tried ${draftName(version)} yet.`}
      </p>
    );
  }
  return (
    <div className="grid gap-3">
      <p className="text-[13px] text-muted-foreground">
        An external reference task, tested only: no difficulty is decided. Each attempt scores a reward from 0 to 1; it counts as a pass at {REWARD_PASS} or more.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-left text-xs text-muted-foreground">
              <th className="py-2 pr-4 font-medium">Model</th>
              <th className="py-2 pr-4 font-medium">Reward of each attempt</th>
              <th className="py-2 pr-4 text-right font-medium">Average</th>
              <th className="py-2 text-right font-medium">Passed (≥ {REWARD_PASS})</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([m, xs]) => (
              <tr key={m} className="border-b last:border-0">
                <td className="py-2 pr-4">{modelName(m)}</td>
                <td className="py-2 pr-4">
                  <span className="flex flex-wrap gap-1.5 font-mono text-xs tabular-nums">
                    {xs.map((x, i) => (
                      <button
                        type="button"
                        key={i}
                        onClick={() => {
                          const t = rowsBy?.get(m)?.[i];
                          if (t) setOpenTrial({ ...t, _i: i + 1 });
                        }}
                        className={cn("rounded px-1.5 py-px hover:ring-1 hover:ring-border-strong focus-visible:outline-2 focus-visible:outline-ring", x >= REWARD_PASS ? "bg-success-soft text-success" : "bg-muted text-muted-foreground")}
                        title={`${x >= REWARD_PASS ? "Counts as a pass" : "Below the pass mark"}. Open this attempt`}
                      >
                        {fmtReward(x)}
                        <span className="sr-only">{x >= REWARD_PASS ? " (pass)" : " (below the pass mark)"}, open attempt {i + 1}</span>
                      </button>
                    ))}
                  </span>
                </td>
                <td className="py-2 pr-4 text-right tabular-nums">{fmtReward(xs.reduce((s, x) => s + x, 0) / xs.length)}</td>
                <td className="py-2 text-right tabular-nums">
                  {xs.filter((x) => x >= REWARD_PASS).length} of {xs.length}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {oracleLine}
      <TrialSheet t={openTrial} external onClose={() => setOpenTrial(null)} />
    </div>
  );
}

export function ModelTests({
  counts,
  trials,
  version,
  recorded,
  derived,
  external,
  effort,
}: {
  counts: Partial<Record<ModelKey, Counts>>;
  trials: Row[];
  version: number;
  recorded?: string | null;
  derived: boolean;
  external?: boolean;
  /** reasoning effort per ladder model for this draft ({sol: "max"}); absent for runs before the ladder_effort setting */
  effort?: Record<string, string>;
}) {
  if (external) return <RewardTests trials={trials} version={version} counts={counts} />;
  const v = evaluate(counts);
  const line = MODELS.filter((m) => counts[m.key]).map((m) => ({ m, c: counts[m.key]! }));
  const oracle = trials.filter((t) => t.version === version && t.model === "oracle");
  const oPass = oracle.filter((t) => trialKind(t) === "pass").length;
  const astra = trials.filter((t) => t.version === version && t.model === "astra");
  return (
    <div className="grid gap-4">
      {astra.length > 0 && (
        <p className="text-sm text-muted-foreground">
          GPT-6.3 Astra after Opus refusal · {astra.filter((t) => trialKind(t) === "pass").length} passed
          {" · "}{astra.filter((t) => trialKind(t) === "fail").length} failed
          {" · "}{astra.filter((t) => t.status !== "scored").length} unscored. Excluded from tier grading.
        </p>
      )}
      <div>
        {line.length ? (
          <p className="text-[15px]">
            {line.map(({ m, c }, i) => (
              <Fragment key={m.key}>
                {i > 0 && <span className="mx-2 text-subtle">·</span>}
                <span title={m.full}>
                  {m.label} <span className="font-medium tabular-nums">{c.passes}/{m.attempts}</span>
                  {effort?.[m.key] && (
                    <span className="text-[13px] text-muted-foreground" title="Reasoning effort this stage ran at (default = the harness default)">
                      {" "}· {effort[m.key]}
                    </span>
                  )}
                </span>
              </Fragment>
            ))}
            <span className="mx-2 text-subtle">→</span>
            <span className="font-semibold">{v.tier ? tierLabel(v.tier) : v.short}</span>
          </p>
        ) : (
          <p className="text-muted-foreground">The models haven't tried {draftName(version)} yet.</p>
        )}
        {line.length > 0 && <p className="mt-1 text-[13px] text-muted-foreground">{v.reason}</p>}
        {recorded && v.tier && recorded !== v.tier && (
          <p className="mt-1 text-[13px] text-muted-foreground">The pipeline recorded {tierLabel(recorded)} for this draft.</p>
        )}
        {oracle.length > 0 && (
          <p className="mt-1 text-[13px] text-muted-foreground">
            Reference solution check: passed {oPass} of {oracle.length} {oracle.length === 1 ? "run" : "runs"}.
          </p>
        )}
      </div>
      {line.length > 0 && (
        <Details label="Details: limits for each difficulty">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b text-left text-xs text-muted-foreground">
                  <th className="py-2 pr-4 font-medium">Model</th>
                  <th className="py-2 pr-4 font-medium">Solved</th>
                  <th className="py-2 pr-4 font-medium">Easy allows</th>
                  <th className="py-2 pr-4 font-medium">Medium allows</th>
                  <th className="py-2 pr-4 font-medium">Hard allows</th>
                  <th className="py-2 font-medium">Attempts</th>
                </tr>
              </thead>
              <tbody>
                {[...MODELS.map((m) => ({ key: m.key as string, label: m.label, of: m.attempts, actual: counts[m.key]?.passes })), { key: "lh", label: "Luna + Haiku", of: 8, actual: counts.luna || counts.haiku ? (counts.luna?.passes ?? 0) + (counts.haiku?.passes ?? 0) : undefined }].map((r) => (
                  <tr key={r.key} className={cn("border-b last:border-0", r.actual == null && "text-subtle")}>
                    <td className="py-2 pr-4">{r.label}</td>
                    <td className="py-2 pr-4 tabular-nums">{r.actual == null ? "Not run" : `${r.actual} of ${r.of}`}</td>
                    {(["Easy", "Medium", "Hard"] as const).map((g) => {
                      const lim = LIMITS[r.key]?.[g];
                      if (lim == null) return <td key={g} className="py-2 pr-4 text-subtle">—</td>;
                      const ok = r.actual == null ? null : r.actual <= lim;
                      return (
                        <td key={g} className="py-2 pr-4 tabular-nums">
                          <span className="inline-flex items-center gap-1">
                            up to {lim}
                            {ok === true && <Check className="size-3.5 text-success" aria-label="within the limit" />}
                            {ok === false && <X className="size-3.5 text-danger" aria-label="over the limit" />}
                          </span>
                        </td>
                      );
                    })}
                    <td className="py-2">{r.key !== "lh" && <AttemptChips trials={trials.filter((t) => t.version === version && t.model === r.key)} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <dl className="mt-4 grid gap-1.5 text-[13px] sm:grid-cols-[6rem_1fr]">
            {DIFFICULTY_RULES.map(([k, d]) => (
              <Fragment key={k}>
                <dt className="font-medium">{k}</dt>
                <dd className="text-muted-foreground">{d}</dd>
              </Fragment>
            ))}
          </dl>
          {derived && <p className="mt-3 text-[13px] text-muted-foreground">No result was recorded for this draft, so these counts come from the scored attempts only.</p>}
        </Details>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- quality review
export function QcReviews({ rows, loading, error, onRetry, actions }: { rows: Row[]; loading: boolean; error: unknown; onRetry: () => void; actions?: ReactNode }) {
  const bar = actions ? <div className="flex flex-wrap justify-end gap-2">{actions}</div> : null;
  if (loading) return <LoadingRows rows={4} />;
  if (error && !rows.length) return <ErrorState error={error} onRetry={onRetry} what="the quality reviews" />;
  if (!rows.length)
    return (
      <div className="grid gap-4">
        {bar}
        <EmptyState title="No quality review yet">A reviewer checks each draft against the Micro1 rules before the model tests, and again at the end.</EmptyState>
      </div>
    );
  return (
    <div className="grid gap-4">
      {bar}
      {rows.map((r, i) => (
        <QcReview key={r.id} r={r} first={i === 0} />
      ))}
    </div>
  );
}

function QcReview({ r, first }: { r: Row; first: boolean }) {
  const rep: Row = parseJson(r.report) || {};
  const areas: [string, Row][] = Object.entries(rep.areas || {});
  const fixes: Row[] = rep.required_fixes || [];
  const human: any[] = rep.human_required || [];
  const optional: any[] = rep.optional || [];
  const body = (
    <div className="grid gap-5">
      {fixes.length > 0 && (
        <div>
          <h4 className="mb-2 text-[13px] font-semibold">What needs fixing</h4>
          <ul className="grid gap-2">
            {fixes.map((x, i) => (
              <li key={i} className="text-sm">
                <span className="text-muted-foreground">{humanize(x.area || "")}: </span>
                {x.fix}
                {x.evidence && <p className="mt-0.5 text-[13px] text-muted-foreground">{x.evidence}</p>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {human.length > 0 && (
        <div className="rounded-lg bg-warning-soft px-4 py-3">
          <h4 className="mb-1 text-[13px] font-semibold">Only you can do these</h4>
          <p className="mb-2 text-[13px] text-muted-foreground">Micro1 requires a person for these; the pipeline won't attempt them.</p>
          <ul className="ml-5 list-disc space-y-1 text-sm">
            {human.map((h, i) => (
              <li key={i}>{typeof h === "string" ? h : h.fix || h.note || JSON.stringify(h)}</li>
            ))}
          </ul>
        </div>
      )}
      {!fixes.length && !human.length && <p className="text-sm text-muted-foreground">Nothing needs fixing.</p>}
      {(areas.length > 0 || optional.length > 0 || r.report_path) && (
        <Details label={`Details${areas.length ? `: ${plural(areas.length, "area")} checked` : ""}`}>
          <ul className="grid gap-3">
            {areas.map(([k, a]) => (
              <li key={k} className="grid gap-0.5">
                <span className="flex items-center gap-2 text-sm">
                  <QcBadge rec={a.verdict === "CONCERN" ? "CONCERN" : a.verdict} /> {humanize(k)}
                </span>
                {a.evidence && <span className="text-[13px] text-muted-foreground">{a.evidence}</span>}
              </li>
            ))}
          </ul>
          {optional.length > 0 && (
            <>
              <h4 className="mt-4 mb-1 text-[13px] font-semibold">Optional suggestions</h4>
              <ul className="ml-5 list-disc space-y-1 text-sm text-muted-foreground">
                {optional.map((h, i) => (
                  <li key={i}>{typeof h === "string" ? h : h.fix || h.note || JSON.stringify(h)}</li>
                ))}
              </ul>
            </>
          )}
          <p className="mt-4 flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-muted-foreground">
            {r.report_path && (
              <Link to={filesLink(r.report_path)} className="text-primary hover:underline">
                Full report
              </Link>
            )}
            {rep.transcript && (
              <Link to={filesLink(rep.transcript)} className="text-primary hover:underline">
                Reviewer's transcript
              </Link>
            )}
            {rep.duration_s != null && <span>Took {Math.max(1, Math.round(rep.duration_s / 60))} min</span>}
            {rep.timed_out && <span className="text-warning">The review ran out of time</span>}
          </p>
          {r.recommendation === "UNPARSED" && rep.raw_text && <pre className="mt-3 max-h-80 overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap">{String(rep.raw_text).slice(-3000)}</pre>}
        </Details>
      )}
    </div>
  );
  return (
    <Card>
      <CardHeader className="pb-1">
        <CardTitle className="flex flex-wrap items-center gap-2">
          {draftName(r.version)} · {QC_PHASE[r.phase] || humanize(r.phase || "review")}
          <QcBadge rec={r.recommendation} />
        </CardTitle>
        <span className="text-[13px] text-muted-foreground">{fmtTime(r.ts)}</span>
      </CardHeader>
      <CardContent>{first ? body : <Details label="Show this review">{body}</Details>}</CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------- notes (findings) for one task
export function NoteItem({ x, showTask, taskName }: { x: Row; showTask?: boolean; taskName?: string }) {
  const [open, setOpen] = useState(false);
  const ev = open ? parseJson(x.evidence) || {} : null;
  return (
    <li className="py-3">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="grid w-full gap-1 text-left">
        <span className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
          <Badge tone={categoryTone(x.category)}>{categoryLabel(x.category)}</Badge>
          {x.version != null && <span>{draftName(x.version)}</span>}
          <span>{fmtTime(x.ts)}</span>
          {showTask && x.family_id && <span className="truncate">· {taskName || x.family_id}</span>}
        </span>
        <span className={cn("text-sm", !open && "line-clamp-2")}>{x.summary}</span>
      </button>
      {open && ev && (
        <div className="mt-2 grid gap-2 rounded-lg bg-muted/60 px-4 py-3 text-sm">
          {ev.what_went_wrong && (
            <p>
              <span className="text-muted-foreground">What went wrong: </span>
              {ev.what_went_wrong}
            </p>
          )}
          {ev.route && (
            <p>
              <span className="text-muted-foreground">How the model approached it: </span>
              {ev.route}
            </p>
          )}
          <p className="flex flex-wrap gap-x-4 text-[13px]">
            {x.source && <span className="text-muted-foreground">Written by: {SOURCE[x.source] || humanize(x.source)}</span>}
            {ev.log_path && (
              <Link to={filesLink(ev.log_path)} className="text-primary hover:underline">
                Open the attempt's files
              </Link>
            )}
            {showTask && x.family_id && (
              <Link to={`/families/${enc(x.family_id)}?tab=notes`} className="text-primary hover:underline">
                Open task
              </Link>
            )}
          </p>
          <Details label="Raw data">
            <pre className="max-h-80 overflow-auto rounded-md bg-card p-3 font-mono text-xs whitespace-pre-wrap">{JSON.stringify(ev, null, 2)}</pre>
          </Details>
        </div>
      )}
    </li>
  );
}

export function TaskNotes({ rows, versions }: { rows: Row[]; versions: number[] }) {
  const [ver, setVer] = useState("all");
  const [cat, setCat] = useState("all");
  const [q, setQ] = useState("");
  const cats = useMemo(() => [...new Set(rows.map((r) => String(r.category)))], [rows]);
  const filtered = rows.filter(
    (x) => (ver === "all" || String(x.version) === ver) && (cat === "all" || x.category === cat) && (!q || String(x.summary || "").toLowerCase().includes(q.toLowerCase())),
  );
  if (!rows.length) return <EmptyState title="No notes yet">After each model attempt, a short note explains what happened. They'll appear here.</EmptyState>;
  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-2">
        <Input type="search" placeholder="Search notes" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search notes" className="w-full sm:w-64" />
        <Select value={cat} onValueChange={setCat} label="Kind" className="w-full sm:w-52" options={[{ value: "all", label: "All kinds" }, ...cats.map((c) => ({ value: c, label: categoryLabel(c) }))]} />
        <Select value={ver} onValueChange={setVer} label="Draft" className="w-full sm:w-40" options={[{ value: "all", label: "All drafts" }, ...versions.map((v) => ({ value: String(v), label: draftName(v) }))]} />
      </div>
      <p className="mb-1 text-[13px] text-muted-foreground">
        {filtered.length} of {plural(rows.length, "note")}
      </p>
      <Separator />
      {filtered.length ? (
        <ul className="divide-y">
          {filtered.slice(0, 200).map((x) => (
            <NoteItem key={x.id} x={x} />
          ))}
        </ul>
      ) : (
        <p className="py-6 text-sm text-muted-foreground">No notes match.</p>
      )}
      {filtered.length > 200 && <p className="text-[13px] text-muted-foreground">Showing the newest 200. Use the Notes page for the rest.</p>}
    </div>
  );
}

