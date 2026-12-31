// Plain-language labels. Every internal term is translated here, so pages never show jargon (see DESIGN.md).
import { fmtTime, parseJson, plural, Row, usd } from "./api";
import { TERMINAL } from "./tiers";

export type Tone = "neutral" | "primary" | "success" | "warning" | "danger";

// ---------------------------------------------------------------- difficulty
export function tierLabel(t?: string | null) {
  switch (t) {
    case "HARD":
      return "Hard";
    case "MEDIUM":
      return "Medium";
    case "EASY":
      return "Easy";
    case "NONE_TOO_EASY":
      return "Too easy";
    case "NONE_ZERO_PASS":
      return "No model solved it";
    case "NONE_BLOCKED":
      return "Blocked by provider";
    case "INCOMPLETE":
      return "Not every model has run yet";
    case null:
    case undefined:
    case "":
    case "NONE":
    case "-":
      return "Not decided";
    default:
      return humanize(t);
  }
}
export const tierTone = (t?: string | null): Tone => (t === "HARD" ? "success" : t === "MEDIUM" || t === "EASY" ? "primary" : t?.startsWith("NONE_") ? "neutral" : "neutral");
export const tierGroup = (t?: string | null) => (t === "HARD" || t === "MEDIUM" || t === "EASY" ? t : "NONE");

// ---------------------------------------------------------------- quality review
export function qcLabel(r?: string | null) {
  switch (r) {
    case "PASS":
      return "Passed";
    case "CONCERN":
      return "Minor concerns";
    case "HOLD":
      return "Needs changes";
    case "FAIL":
      return "Failed";
    case "UNPARSED":
      return "Result unreadable";
    default:
      return r ? humanize(r) : "Not reviewed";
  }
}
export const qcTone = (r?: string | null): Tone => (r === "PASS" ? "success" : r === "CONCERN" || r === "HOLD" ? "warning" : r === "FAIL" ? "danger" : "neutral");
export const QC_PHASE: Record<string, string> = { pre: "Before model tests", "pre-ladder": "Before model tests", final: "Final check", ladder: "Before model tests", rerun: "Run again by you" };

// ---------------------------------------------------------------- steps
export const STEPS = ["Task design", "Building", "Checking", "Reference solution check", "Quality review", "Model tests", "Done"] as const;

export interface StepInfo {
  index: number;
  state: "queued" | "active" | "done" | "stopped" | "error" | "paused";
}
export function stepInfo(stage?: string, status?: string, paused?: boolean): StepInfo {
  const s = (stage || "").toLowerCase();
  if (status === "final") return { index: STEPS.length, state: "done" };
  if (status === "failed" || status === "dropped") return { index: -1, state: "stopped" };
  let index = -1;
  if (s.startsWith("qc final")) index = 6;
  else if (s.startsWith("ladder")) index = 5;
  else if (s.startsWith("qc") || s.startsWith("instruction")) index = 4;
  else if (s.startsWith("oracle")) index = 3;
  else if (s.startsWith("validate")) index = 2;
  else if (s.startsWith("build") || s.startsWith("repair") || s.startsWith("harden") || s.startsWith("soften") || s.startsWith("revise")) index = 1;
  else if (s.startsWith("design") || s.startsWith("queued")) index = 0;
  const state = status === "error" ? "error" : paused ? "paused" : s.startsWith("queued") ? "queued" : "active";
  return { index, state };
}

const STAGE_WORDS: [RegExp, string][] = [
  [/^qc final/i, "Final quality review"],
  [/^qc/i, "Quality review"],
  [/^ladder/i, "Model tests"],
  [/^oracle clean/i, "Reference solution check on the clean package"],
  [/^oracle/i, "Reference solution check"],
  [/^package/i, "Packaging"],
  [/^awaiting_instruction/i, "Waiting for the instruction"],
  [/^done$/i, "Finished"],
  [/^validate/i, "Checking the build"],
  [/^repair/i, "Fixing problems"],
  [/^harden/i, "Making it harder"],
  [/^soften/i, "Making it easier"],
  [/^revise/i, "Revising"],
  [/^build/i, "Building"],
  [/^design/i, "Designing the task"],
  [/^queued/i, "Waiting to start"],
  [/^instruction/i, "Adding your instruction"],
];
/** "ladder v3 (sol)" → "Model tests · Draft 3". */
export function stageText(stage?: string | null, status?: string) {
  if (status === "final") return "Finished";
  if (status === "failed") return "Stopped: failed";
  if (status === "dropped") return "Stopped: dropped";
  const s = String(stage || "").trim();
  if (!s) return status === "created" ? "Starting" : "";
  const word = STAGE_WORDS.find(([re]) => re.test(s));
  const v = s.match(/\bv(\d+)\b/i);
  if (word) return v ? `${word[1]} · Draft ${v[1]}` : word[1];
  return s.replace(/\bv(\d+)\b/gi, "Draft $1");
}

// ---------------------------------------------------------------- drafts
export const draftName = (v: number | string | null | undefined) => (v == null ? "No draft" : `Draft ${v}`);
export function draftMode(mode?: string | null) {
  switch (mode) {
    case "build":
    case "initial":
      return "First build";
    case "harden":
      return "Made harder";
    case "soften":
      return "Made easier";
    case "repair":
      return "Fixed problems";
    default:
      return mode ? humanize(mode) : "";
  }
}

// ---------------------------------------------------------------- holds ("Waiting for you")
export const HOLD_KINDS = ["user", "error", "budget", "qc", "instruction", "usage_limit", "design_rethink"] as const;
export const HOLD_INFO: Record<string, { title: string; explain: string; action: string; confirm: string }> = {
  user: {
    title: "Paused by you",
    explain: "You paused this task. It does nothing until you continue it.",
    action: "Continue",
    confirm: "The task carries on from where it stopped and starts spending again.",
  },
  error: {
    title: "Stopped after an error",
    explain: "A step failed and the task stopped so nothing is wasted. Check the latest note below, then try again.",
    action: "Try again",
    confirm: "The task retries the step that failed. If the cause isn't fixed it may fail again.",
  },
  budget: {
    title: "Paused because the spending limit was reached",
    explain: "This task reached its share of the BetterRate budget.",
    action: "Continue anyway",
    confirm: "The task continues and can spend beyond its own limit. The overall BetterRate cap still applies.",
  },
  qc: {
    title: "Paused because the quality review asked for changes",
    explain: "The reviewer found problems that a person should look at. Read the Quality review tab before continuing.",
    action: "Continue anyway",
    confirm: "The task continues even though the quality review asked for changes.",
  },
  instruction: {
    title: "Waiting for you to write the instruction",
    explain: "Micro1 requires the task instruction to be written by a person. Write it in the Instruction tab; the task continues once you submit it.",
    action: "Release without writing",
    confirm: "The task continues without a new instruction from you. Only do this if the instruction is already done.",
  },
  design_rethink: {
    title: "Stopped: the design needs a rethink",
    explain:
      "The quality review went back and forth between \"this leaks the answer\" and \"this doesn't say enough\", so more automatic repairs would only trade one for the other. Decide what the solver is told and what it must work out, then repair with that decision as feedback, or continue to the model tests anyway.",
    action: "Continue to the model tests anyway",
    confirm: "The task runs the model tests on this draft as it is, even though the quality review still asks for changes.",
  },
  usage_limit: {
    title: "Paused because the Claude usage limit was reached",
    explain: "The Claude subscription limit was hit. The task can continue when the limit resets.",
    action: "Continue",
    confirm: "The task tries again now. If the limit hasn't reset, it will pause again.",
  },
};
export const holdInfo = (kind: string) =>
  HOLD_INFO[kind] || { title: `Paused (${humanize(kind)})`, explain: "This task is paused and needs you to release it.", action: "Release", confirm: "The task continues." };

export const holdsOf = (x: Row | null | undefined): Row[] => (Array.isArray(x?.holds) ? x!.holds : []);
/** Whether a task needs the operator: explicit attention flag, any hold, or an error. */
export const needsYou = (f: Row) => !f.legacy && !TERMINAL.includes(f.status) && (!!f.attention || holdsOf(f).length > 0 || f.status === "error");
export function attentionReason(f: Row) {
  const h = holdsOf(f);
  if (h.length) return h.map((x) => holdInfo(x.kind).title).join(" · ");
  if (f.status === "error") return "Stopped after an error";
  if (f.qc_recommendation === "HOLD" || f.qc_recommendation === "FAIL") return "Quality review asked for changes";
  return "Needs a look";
}

// ---------------------------------------------------------------- board groups
export type GroupKey = "attention" | "running" | "paused" | "done" | "stopped";
export const GROUPS: { key: GroupKey; title: string; empty: string }[] = [
  { key: "attention", title: "Waiting for you", empty: "Nothing needs you right now." },
  { key: "running", title: "In progress", empty: "No task is running." },
  { key: "paused", title: "Paused", empty: "No paused tasks." },
  { key: "done", title: "Done", empty: "No finished tasks yet." },
  { key: "stopped", title: "Stopped", empty: "No stopped tasks." },
];
export function groupOf(f: Row): GroupKey {
  if (f.status === "final") return "done";
  if (f.status === "failed" || f.status === "dropped") return "stopped";
  if (needsYou(f)) return "attention";
  if (f.paused) return "paused";
  return "running";
}
export function statusLabel(f: Row): { text: string; tone: Tone } {
  if (TERMINAL.includes(f.status)) return f.status === "final" ? { text: "Done", tone: "success" } : { text: "Stopped", tone: "neutral" };
  if (needsYou(f)) return { text: "Waiting for you", tone: "warning" };
  if (f.paused) return { text: "Paused", tone: "neutral" };
  return { text: "In progress", tone: "primary" };
}

export const isDryRun = (f: Row) => {
  const id = String(f.id || f.family_id || "");
  const tags = Array.isArray(f.tags) ? f.tags : typeof f.tags === "string" ? f.tags.split(/[\s,]+/) : [];
  return id.startsWith("dryrun-") || tags.includes("dryrun") || f.dryrun === true;
};

// ---------------------------------------------------------------- where a task came from
const tagsOf = (f: Row): string[] => (Array.isArray(f.tags) ? f.tags.map(String) : typeof f.tags === "string" ? f.tags.split(/[\s,]+/) : []);
/** External reference tasks (Pravah) that we only tested; their trial rewards are fractional. */
export const isExternal = (f: Row) => {
  const id = String(f.id || f.family_id || "");
  const src = String(f.source || parseJson(f.approach)?.source || "");
  const tags = tagsOf(f);
  return id.startsWith("ext-") || src.startsWith("external") || tags.includes("external") || tags.includes("pravah") || tags.some((t) => t.startsWith("external:"));
};
/** Built before the pipeline existed (internally "legacy"), excluding external reference tasks. */
export const isBuiltBefore = (f: Row) => !!f.legacy && !isExternal(f);
export const ORIGIN = {
  before: { label: "Built before pipeline", help: "Built by hand before the pipeline existed, then added here. Read-only." },
  external: { label: "External (Pravah) – tested only", help: "A reference task from Pravah. We only ran the model tests; scores are rewards from 0 to 1." },
  dryrun: { label: "Dry run", help: "A self-test of the pipeline with mock models. Hidden by default." },
} as const;
export type Origin = keyof typeof ORIGIN;
export const originOf = (f: Row): Origin | null => (isExternal(f) ? "external" : isDryRun(f) ? "dryrun" : f.legacy ? "before" : null);
/** Shared list filter: dry runs hidden unless asked for; pre-pipeline and external tasks shown unless hidden. */
export const shownByOrigin = (f: Row, o: { hideBefore: boolean; hideExternal: boolean; showDry: boolean }) => {
  const k = originOf(f);
  return k === "dryrun" ? o.showDry : k === "external" ? !o.hideExternal : k === "before" ? !o.hideBefore : true;
};
/** URL params for those filters (shared by the Overview and the Tasks page). */
export const originParams = (p: URLSearchParams) => ({ hideBefore: p.get("hidebefore") === "1", hideExternal: p.get("hideext") === "1", showDry: p.get("dryrun") === "1" });
/** How a task's current step should look: in progress, waiting, paused, after an error, done or stopped. */
export function stripState(f: Row): "active" | "waiting" | "paused" | "error" | "done" | "stopped" {
  if (f.status === "final") return "done";
  if (f.status === "failed" || f.status === "dropped") return "stopped";
  if (f.status === "error") return "error";
  if (needsYou(f)) return "waiting";
  return f.paused ? "paused" : "active";
}
/** A fractional reward counts as a pass at 0.8 or more (external tasks). */
export const REWARD_PASS = 0.8;
export const fmtReward = (r: unknown) => (r == null || isNaN(Number(r)) ? "—" : Number(r).toFixed(2));

// ---------------------------------------------------------------- timeline steps (Tasks page and Timeline tab)
export const TIMELINE_STEPS = ["Idea", "Design", "Build", "Checks", "Reference solution check", "Quality review", "Instruction", "Model tests", "Decision", "Done"] as const;
export type TimelineStep = number; // index into TIMELINE_STEPS
/** Which of the 10 steps a stage string belongs to, or -1 if unknown. */
export function stepOfStage(stage?: string | null): TimelineStep {
  const s = String(stage || "").toLowerCase().trim();
  if (!s) return -1;
  if (s === "done") return 9;
  if (s.startsWith("queued")) return 0;
  if (s.startsWith("design")) return 1;
  if (/^(build|repair|harden|soften|revise)/.test(s)) return 2;
  if (s.startsWith("validate")) return 3;
  if (s.startsWith("oracle clean") || s.startsWith("package") || s.startsWith("qc final")) return 8;
  if (s.startsWith("oracle")) return 4;
  if (s.startsWith("qc")) return 5;
  if (s.startsWith("instruction") || s.startsWith("awaiting_instruction")) return 6;
  if (s.startsWith("ladder")) return 7;
  return -1;
}
/** Best guess of the step an event belongs to, for tasks without stage events (e.g. built before the pipeline). */
export function stepOfEvent(ev: Row): TimelineStep {
  const p = parseJson(ev.payload) || {};
  switch (ev.type) {
    case "family.created":
    case "queue.started":
      return 0;
    case "family.stage":
      return stepOfStage(p.stage);
    case "design.finished":
      return 1;
    case "version.created":
    case "family.revision":
      return 2;
    case "version.validated":
      return 3;
    case "run.finished":
      return p.model === "oracle" ? (p.label === "clean" ? 8 : 4) : 7;
    case "qc.completed":
      return p.phase === "final" ? 8 : 5;
    case "instruction.requested":
    case "instruction.submitted":
    case "instruction.applied":
    case "instruction.drafting":
    case "instruction.drafted":
    case "instruction.draft_failed":
    case "instruction.origin_corrected":
      return 6;
    case "tier.decided":
    case "stage.early_stop":
    case "stage.inconclusive":
      return 7;
    case "package.prepared":
    case "package.created":
      return 8;
    case "family.final":
      return 9;
    default:
      return -1;
  }
}

// ---------------------------------------------------------------- event types: plain descriptions (shared by Overview, toasts and the timeline)
export type EventKind = "start" | "stage" | "draft" | "check" | "review" | "tests" | "wait" | "resume" | "you" | "error" | "done" | "note" | "background";
export interface EventTypeInfo {
  /** Plain description of what this kind of event means. */
  label: string;
  kind: EventKind;
  /** Background bookkeeping: collapsed into a summary on the timeline unless "Show everything" is on. */
  noisy?: boolean;
}
export const EVENT_TYPES: Record<string, EventTypeInfo> = {
  "family.created": { label: "The task was created", kind: "start" },
  "family.profile": { label: "The task was linked to the profile (platform and task kind) it started with", kind: "background", noisy: true },
  "family.stage": { label: "The task moved to a new step", kind: "stage" },
  "family.hold": { label: "The task is waiting (for you or for a limit)", kind: "wait" },
  "family.paused": { label: "The task paused", kind: "wait" },
  "family.released": { label: "A reason for waiting was cleared", kind: "resume" },
  "family.resumed": { label: "The task continued", kind: "resume" },
  "family.error": { label: "A step failed and the task stopped", kind: "error" },
  "family.revision": { label: "The next draft will be made harder or easier", kind: "draft" },
  "family.final": { label: "The task finished or was stopped", kind: "done" },
  "family.author": { label: "The Micro1 details (author, task ID) were updated", kind: "you" },
  "lesson.proposed": { label: "A lesson was proposed from review findings", kind: "note" },
  "lesson.repeated": { label: "A draft repeated a mistake an approved lesson warns about", kind: "note" },
  "lessons.extracted": { label: "Review findings were turned into lessons", kind: "background", noisy: true },
  "version.hard_candidate": { label: "No model passed this draft: kept as a Hard candidate", kind: "tests" },
  "version.zero_pass_analysis": { label: "Why every model failed this draft (automatic analysis)", kind: "tests" },
  "qc.oscillation": { label: "The quality review went back and forth: repairs stopped for a design rethink", kind: "review" },
  "revise.overshoot": { label: "The last softening went too far: the next round hardens a little", kind: "draft" },
  "finalize.requested": { label: "You asked to finish the package (final review + clean package)", kind: "you" },
  "finalize.started": { label: "Finishing the package started", kind: "stage" },
  "finalize.finished": { label: "The package was finished (final review, clean package, its check)", kind: "done" },
  "finalize.failed": { label: "Finishing the package failed", kind: "error" },
  "family.cleaned": { label: "Test machines and leftovers were cleaned up", kind: "background", noisy: true },
  "sandboxes.cleanup_failed": { label: "Some test machines could not be deleted yet (retried automatically)", kind: "background" },
  "family.tagged": { label: "Labels were added to the task", kind: "background", noisy: true },
  "legacy.archived": { label: "Files from before the pipeline were archived", kind: "background", noisy: true },
  "design.finished": { label: "The task design was written", kind: "stage" },
  "agent.finished": { label: "An AI work step finished (see the Agents tab)", kind: "stage" },
  "micro1.submitted": { label: "You recorded a submission to Micro1 (Realm)", kind: "you" },
  "micro1.submission": { label: "You recorded a submission to Micro1 (Realm)", kind: "you" },
  "micro1.results": { label: "Realm's results were saved", kind: "review" },
  "micro1.results_saved": { label: "Realm's results were saved", kind: "review" },
  "micro1.parsed": { label: "Pasted Realm results were read into a form", kind: "background", noisy: true },
  "micro1.point": { label: "A reviewer point was added", kind: "review" },
  "micro1.point_added": { label: "A reviewer point was added", kind: "review" },
  "micro1.point_updated": { label: "A reviewer point was updated", kind: "you" },
  "micro1.outcome": { label: "The Micro1 outcome was set", kind: "review" },
  "micro1.rework": { label: "The task was sent back for rework", kind: "draft" },
  "micro1.rework_queued": { label: "The task was sent back for rework (added to Up next)", kind: "draft" },
  "micro1.status": { label: "The Micro1 status changed", kind: "review" },
  "file.edited": { label: "You edited a file in a draft", kind: "you" },
  "tier.overridden": { label: "You set the difficulty by hand", kind: "you" },
  "stage.action": { label: "You asked a step to run again or be skipped", kind: "you" },
  "action.requested": { label: "You asked a step to run again, be skipped or continue with a draft", kind: "you" },
  "action.started": { label: "The step you asked for started", kind: "stage" },
  "action.completed": { label: "The step you asked for was done", kind: "resume" },
  "action.failed": { label: "The step you asked for failed", kind: "error" },
  "action.rejected": { label: "The task couldn't do the step you asked for", kind: "error" },
  "stage.skipped": { label: "A quality review was skipped at your request", kind: "you" },
  "family.continued": { label: "The finished task was continued in a new run", kind: "start" },
  "version.used": { label: "The task continued with a draft you chose", kind: "draft" },
  "family.stage_settings": { label: "You changed this task's model settings", kind: "you" },
  "package.downloaded": { label: "A package was downloaded", kind: "background", noisy: true },
  signal: { label: "The task received a control signal", kind: "you" },
  "version.created": { label: "A new draft was built", kind: "draft" },
  "version.validated": { label: "A draft's automatic checks finished", kind: "check" },
  "run.finished": { label: "A model or the reference solution finished its attempts", kind: "tests" },
  "stage.early_stop": { label: "A model was stopped early because the result was already clear", kind: "tests" },
  "stage.inconclusive": { label: "A model's attempts didn't give a clear result", kind: "tests" },
  "tier.decided": { label: "The model tests decided the difficulty", kind: "tests" },
  "tier.shadow": { label: "The difficulty was checked again against the task's profile rules", kind: "background", noisy: true },
  "qc.completed": { label: "A quality review finished", kind: "review" },
  "instruction.requested": { label: "The instruction was requested from you", kind: "you" },
  "instruction.submitted": { label: "The instruction was submitted (by you, or as an AI draft for pre-screening)", kind: "you" },
  "instruction.drafting": { label: "AI started a pre-screen draft of the instruction", kind: "background" },
  "instruction.drafted": { label: "AI finished a pre-screen draft of the instruction", kind: "background" },
  "instruction.draft_failed": { label: "The AI draft of the instruction didn't work out", kind: "you" },
  "instruction.origin_corrected": { label: "The instruction's author label was corrected", kind: "you" },
  "instruction.applied": { label: "Your instruction was added to the draft", kind: "background", noisy: true },
  "package.prepared": { label: "The clean package for Micro1 was prepared", kind: "check" },
  "package.created": { label: "The clean package for Micro1 is ready", kind: "check" },
  "finding.created": { label: "A note from a test run was added", kind: "note" },
  "feedback.received": { label: "Your feedback was recorded", kind: "you" },
  "command.received": { label: "You sent the task a command", kind: "you" },
  "cost.recorded": { label: "Spending was recorded", kind: "background", noisy: true },
  "budget.reserved": { label: "Budget was set aside for a step", kind: "background", noisy: true },
  "budget.settled": { label: "A step's actual spending was settled", kind: "background", noisy: true },
  "budget.paused": { label: "Paused because the BetterRate budget limit was reached", kind: "wait" },
  "limit.wait": { label: "Waiting for the Claude usage limit to reset", kind: "wait" },
  "stage.limit_wait": { label: "Haiku/Opus tests wait for the Claude limit to reset", kind: "wait" },
  "claude.limited": { label: "Claude limit reached", kind: "wait" },
  "claude.restored": { label: "Claude is available again", kind: "background" },
  "claude.probe": { label: "Checked whether Claude is available again", kind: "background", noisy: true },
  "repair.from_hold": { label: "Repair from the quality-review hold finished", kind: "stage" },
  "health.check": { label: "Health check ran", kind: "background", noisy: true },
  "health.action": { label: "The health check took an action", kind: "background" },
  "health.notify": { label: "The health check needs you", kind: "error" },
  "quota.wait": { label: "Waiting for storage space for snapshots", kind: "wait" },
  "job.archived": { label: "A test run's files were saved", kind: "background", noisy: true },
  "snapshots.deleted": { label: "Old test machine snapshots were deleted", kind: "background", noisy: true },
  "notification.created": { label: "A notification was sent", kind: "background", noisy: true },
  "notification.read": { label: "A notification was marked read", kind: "background", noisy: true },
  "settings.changed": { label: "A setting was changed", kind: "background" },
  "queue.added": { label: "An idea was added to Up next", kind: "start" },
  "queue.started": { label: "An idea from Up next was started", kind: "start" },
  "queue.removed": { label: "An idea was removed from Up next", kind: "background" },
  "queue.moved": { label: "Up next was reordered", kind: "background" },
  "research.submitted": { label: "Research request submitted", kind: "start" },
  "research.started": { label: "Research review started", kind: "start" },
  "research.scouted": { label: "The research review finished", kind: "done" },
  "research.failed": { label: "The research review failed", kind: "error" },
  "proposal.approved": { label: "An idea was approved", kind: "you" },
  "proposal.commented": { label: "An idea was sent back for changes", kind: "you" },
  "proposal.rejected": { label: "An idea was rejected", kind: "you" },
  "desk.item.created": { label: "Something was put on your desk", kind: "you" },
  "desk.item.resolved": { label: "A desk item was approved, done, dismissed or reopened", kind: "you" },
};
export const eventTypeInfo = (type: string): EventTypeInfo => {
  if (EVENT_TYPES[type]) return EVENT_TYPES[type];
  if (type.startsWith("notification.")) return { label: "Notification bookkeeping", kind: "background", noisy: true };
  if (type.startsWith("hold.")) return { label: "The task's waiting reasons changed", kind: "wait" };
  if (type.startsWith("instruction.")) return { label: "The instruction changed", kind: "you" };
  if (type.startsWith("micro1.")) return { label: "The Micro1 review was updated", kind: "review" };
  if (type.startsWith("file.")) return { label: "A draft's files changed", kind: "you" };
  if (type.startsWith("stage.") || type.startsWith("signal.")) return { label: "A step was controlled by hand", kind: "you" };
  return { label: humanize(type.replace(/\./g, " ")), kind: "background" };
};

const HOLD_SHORT: Record<string, string> = {
  user: "Paused by you",
  error: "Stopped after an error",
  budget: "Paused: the spending limit was reached",
  qc: "Paused: the quality review asked for changes",
  instruction: "Waiting for you: write the instruction",
  usage_limit: "Paused: the Claude usage limit was reached",
  design_rethink: "Stopped: the design needs a rethink",
};
export const holdShort = (kind?: string) => HOLD_SHORT[String(kind)] || `Paused (${humanize(String(kind || "waiting"))})`;

const ACTIVITY: Record<string, string> = {
  QcReview: "the quality review",
  Build: "building",
  Design: "the task design",
  Validate: "the checks",
  Oracle: "the reference solution check",
  Ladder: "the model tests",
  Package: "packaging",
};
const activityText = (a?: string) => (a ? ACTIVITY[a] || humanize(a.replace(/([a-z])([A-Z])/g, "$1 $2")).toLowerCase() : "a step");

const MODEL_NAME: Record<string, string> = { luna: "Luna", haiku: "Haiku", sol: "Sol", opus: "Opus", oracle: "Reference solution" };
export const modelName = (m?: string) => MODEL_NAME[String(m || "").toLowerCase()] || humanize(String(m || "Model"));
const COMMAND: Record<string, string> = {
  pause: "You paused the task",
  resume: "You continued the task",
  drop: "You dropped the task",
  harden: "You asked for a harder next draft",
  soften: "You asked for an easier next draft",
  accept: "You asked to finish with the best draft",
  feedback: "You sent feedback",
  release: "You released a hold",
};
/** "too easy", "meets Easy", ... for a tier code. */
export function tierOutcome(t?: string | null) {
  if (t === "EASY" || t === "MEDIUM" || t === "HARD") return `meets ${tierLabel(t)}`;
  return tierLabel(t).toLowerCase();
}
/** "Luna 1 of 4 passed, Haiku 2 of 4 passed" from a payload with per-model counts. */
function countsText(p: Row) {
  return ["luna", "haiku", "sol", "opus"]
    .filter((m) => p[m] && typeof p[m] === "object")
    .map((m) => {
      const c = p[m];
      const pass = Number(c.passes || 0);
      const of = Number(c.attempts ?? pass + Number(c.fails || 0));
      return `${modelName(m)} ${pass} of ${of} passed`;
    })
    .join(", ");
}
/** The continuous reward of one trial (external tasks keep it beside the 0/1 pass in `reward`). */
export function trialReward(t: Row): number | null {
  const g = parseJson(t?.gates) || {};
  const v = t?.reward_float ?? g.reward_float;
  return v == null || isNaN(Number(v)) ? null : Number(v);
}
/** Continuous rewards from a run payload (external tasks): `reward_floats`, else each trial's float. */
export function rewardsOf(p: Row): number[] | null {
  const raw: unknown[] = Array.isArray(p.reward_floats) ? p.reward_floats : Array.isArray(p.trials) ? p.trials.map(trialReward) : [];
  const xs = raw.filter((x) => x != null && !isNaN(Number(x))).map(Number);
  return xs.length && (p.reward_kind === "continuous" || xs.some((x) => x > 0 && x < 1)) ? xs : null;
}

/** Extra context the timeline knows about (e.g. why a draft was revised). */
export interface EventContext {
  revisionTier?: string | null;
}

// ---------------------------------------------------------------- notes (findings)
const CATEGORY: Record<string, string> = {
  solved: "Solved",
  "provider-block": "Blocked by provider",
  "verifier-suspect": "Checker may be wrong",
  "leak-suspect": "Answer may be leaked",
  crash: "Crashed",
  "usage-limit": "Usage limit",
  "infrastructure-error": "Infrastructure problem",
  timeout: "Ran out of time",
  "wrong-approach": "Wrong approach",
  "edge-case-slip": "Missed an edge case",
  "never-ran-own-code": "Didn't test its own code",
  feedback: "Your feedback",
};
export const categoryLabel = (c?: string | null) => (c ? CATEGORY[c] || humanize(c) : "Other");
export function categoryTone(c?: string | null): Tone {
  if (c === "solved") return "success";
  if (["provider-block", "verifier-suspect", "leak-suspect", "crash"].includes(String(c))) return "danger";
  if (["usage-limit", "infrastructure-error", "timeout"].includes(String(c))) return "warning";
  return "neutral";
}
export const SOURCE: Record<string, string> = { analyzer: "Automatic analysis", operator: "You", feedback: "You", qc: "Quality review" };

// ---------------------------------------------------------------- research review
export const VERDICT: Record<string, { label: string; tone: Tone }> = {
  yes: { label: "Looks feasible", tone: "success" },
  with_changes: { label: "Feasible with changes", tone: "warning" },
  no: { label: "Not feasible", tone: "danger" },
};

// ---------------------------------------------------------------- settings
export const STAGE_SETTINGS: { key: string; label: string; help: string }[] = [
  { key: "design", label: "Task design", help: "Turns an idea into a task plan." },
  { key: "build", label: "Building", help: "Writes the first draft of the task." },
  { key: "revise", label: "Hardening", help: "Makes a draft harder (or easier) after model tests." },
  { key: "repair", label: "Fixing problems", help: "Fixes drafts that fail checks." },
  { key: "qc", label: "Quality review", help: "Reviews a draft against the Micro1 rules." },
  { key: "scout", label: "Research review", help: "Reads papers and datasets and proposes tasks." },
  { key: "analyze", label: "Notes from test runs", help: "Explains why model attempts failed or passed." },
  { key: "instruction", label: "Instruction (AI pre-screen draft)", help: "Writes a labelled AI draft of the instruction so model tests can start. Only used when the instruction mode is “AI draft for pre-screen”; you still write the real one for Micro1." },
  { key: "parse", label: "Reading Realm results", help: "Copies the results you paste from Realm into a form you check. It adds nothing of its own." },
];

// ---------------------------------------------------------------- agent runs (AI work steps)
const ROLE: Record<string, string> = {
  design: "Task design",
  build: "Building",
  "build-create": "Building",
  instruction: "Instruction draft (AI, pre-screen)",
  create: "Building",
  revise: "Hardening",
  "build-revise": "Hardening",
  harden: "Hardening",
  soften: "Hardening",
  repair: "Fixing problems",
  "build-repair": "Fixing problems",
  "build-rework": "Rework after Micro1",
  rework: "Rework after Micro1",
  qc: "Quality review",
  scout: "Research review",
  analyze: "Notes from test runs",
  parse: "Reading Realm results",
};
/** Plain name for an agent role or stage key ("build-repair" → "Fixing problems"). */
export const roleLabel = (role?: string | null, stage?: string | null) => ROLE[String(role || "")] || ROLE[String(stage || "")] || humanize(String(role || stage || "AI step"));
export function agentStatus(s?: string | null, ok?: boolean | null): { text: string; tone: Tone } {
  const x = String(s || (ok === false ? "failed" : ok === true ? "ok" : "")).toLowerCase();
  if (["ok", "done", "finished", "success", "succeeded", "completed"].includes(x)) return { text: "Finished", tone: "success" };
  if (["running", "started", "in_progress"].includes(x)) return { text: "Running", tone: "primary" };
  if (["timeout", "timed_out"].includes(x)) return { text: "Ran out of time", tone: "warning" };
  if (["limit", "limit_hit", "usage_limit"].includes(x)) return { text: "Hit the usage limit", tone: "warning" };
  if (["failed", "error", "errored"].includes(x)) return { text: "Failed", tone: "danger" };
  if (x === "transcript_missing") return { text: "Finished (transcript missing)", tone: "warning" };
  if (x === "unknown") return { text: "Not recorded", tone: "neutral" };
  return { text: x ? humanize(x) : "Unknown", tone: "neutral" };
}
export const STEP_KIND: Record<string, string> = {
  user: "Your request",
  assistant: "Agent message",
  tool_call: "Tool call",
  tool_result: "Tool result",
  reasoning: "Reasoning",
  system: "System",
  error: "Error",
};

// ---------------------------------------------------------------- Micro1 review (Realm)
export const MICRO1_STEPS = [
  { key: "not_submitted", label: "Not submitted" },
  { key: "ready", label: "Ready to submit" },
  { key: "submitted", label: "Submitted" },
  { key: "under_review", label: "Under review" },
  { key: "rework_requested", label: "Changes requested" },
  { key: "done", label: "Accepted / Rejected" },
] as const;
export const MICRO1_STATUS: Record<string, { label: string; tone: Tone }> = {
  not_submitted: { label: "Not submitted", tone: "neutral" },
  ready: { label: "Ready to submit", tone: "primary" },
  submitted: { label: "Submitted", tone: "primary" },
  under_review: { label: "Under review", tone: "primary" },
  rework_requested: { label: "Changes requested", tone: "warning" },
  accepted: { label: "Accepted", tone: "success" },
  rejected: { label: "Rejected", tone: "danger" },
};
export const micro1Status = (s?: string | null) => MICRO1_STATUS[String(s || "")] || { label: s ? humanize(s) : "Not submitted", tone: "neutral" as Tone };
export const OUTCOMES = [
  { value: "under_review", label: "Under review" },
  { value: "rework_requested", label: "Changes requested" },
  { value: "accepted", label: "Accepted" },
  { value: "rejected", label: "Rejected" },
];
export const RUN_VERDICTS = [
  { value: "TRUE_PASS", label: "True pass" },
  { value: "FALSE_PASS", label: "False pass" },
  { value: "TRUE_FAIL", label: "True fail" },
  { value: "FALSE_FAIL", label: "False fail" },
];
export const runVerdictLabel = (v?: string | null) => RUN_VERDICTS.find((x) => x.value === v)?.label || (v ? humanize(v) : "Not set");
export const POINT_SOURCE: Record<string, string> = {
  reviewer: "Reviewer",
  qc_prompt: "Quality review: prompt",
  qc_realism: "Quality review: realism",
  qc_scope: "Quality review: scope",
};
export const POINT_STATUS: Record<string, { label: string; tone: Tone }> = {
  open: { label: "Open", tone: "warning" },
  addressed: { label: "Addressed", tone: "success" },
  replied: { label: "Replied", tone: "primary" },
};
/** Realm's realism tiers: 1 is the most realistic. */
export const REALISM_TIER: Record<string, string> = { "1": "Tier 1 · realistic", "2": "Tier 2 · somewhat realistic", "3": "Tier 3 · not realistic" };

// ---------------------------------------------------------------- stage actions (POST /actions)
export const STAGE_ACTION_LABEL: Record<string, string> = {
  rerun_validate: "Re-run checks",
  rerun_oracle: "Re-run reference solution check",
  rerun_qc: "Re-run quality review",
  rerun_ladder_stage: "Re-run a model-test step",
  retry_stage: "Retry the step that stopped",
  skip_stage: "Skip quality review",
  use_version: "Continue with this draft",
};
/** The model-test steps `rerun_ladder_stage` can run again (Luna and Haiku always run together). */
export const LADDER_STAGES = [
  { value: "luna_haiku", label: "Luna and Haiku" },
  { value: "sol", label: "Sol" },
  { value: "opus", label: "Opus" },
];
export const ladderStageName = (s?: string | null) => LADDER_STAGES.find((x) => x.value === s)?.label || modelName(s || undefined);
/** Who did it: the dashboard human is "You"; MCP clients are named. */
export const actorName = (a?: unknown) => (!a || String(a).startsWith("human") ? "You" : String(a).startsWith("mcp:") ? `An assistant (${String(a).slice(4)})` : String(a));
/** "re-run checks on Draft 2", "skip quality review (final check)" for an action payload. */
/** The workflow's short status messages use internal words; say them plainly ("QC rerun on v1: PASS" -> "quality review run again on Draft 1: passed"). */
export function plainMessage(m: unknown) {
  return String(m || "")
    .slice(0, 160)
    .replace(/\bmanual v(\d+)\b/gi, "your Draft $1")
    .replace(/\bv(\d+)\b/g, "Draft $1")
    .replace(/\bfinal QC\b/gi, "final quality review")
    .replace(/\bQC\b/g, "quality review")
    .replace(/\brerun\b/gi, "run again")
    .replace(/\boracle\b/gi, "reference solution check")
    .replace(/\binstruction gate\b/gi, "your instruction")
    .replace(/\bladder\b/gi, "model tests")
    .replace(/\bvalidate\b/gi, "checks")
    .replace(/\bvalidation\b/gi, "the checks")
    .replace(/\busage-limit\b/gi, "usage limit")
    .replace(/: PASS\b/g, ": passed")
    .replace(/: FAIL\b/g, ": failed")
    .replace(/: HOLD\b/g, ": needs changes")
    .replace(/: CONCERN\b/g, ": minor concerns");
}
function actionWhat(p: Row, v: unknown) {
  const label = String(STAGE_ACTION_LABEL[String(p.requested_as || p.action)] || humanize(String(p.action || "a step")));
  const stage = p.action === "rerun_ladder_stage" && p.stage ? ` for ${ladderStageName(p.stage)}` : p.action === "skip_stage" && p.stage === "final_qc" ? " (final check)" : "";
  return `${label.toLowerCase()}${stage}${v ? ` on Draft ${v}` : ""}`;
}

export function accountOf(engine?: string, capUsd = 500, provider?: string): { label: string; tone: Tone } {
  if (provider === "gateway" && (engine === "claude" || engine === "api")) return { label: "Model gateway", tone: "primary" };
  if (engine === "claude") return { label: "Claude subscription", tone: "primary" };
  if (engine === "codex" || engine === "api") return { label: `BetterRate (counts toward the $${Math.round(capUsd)} cap)`, tone: "warning" };
  return { label: "Not used", tone: "neutral" };
}

// ---------------------------------------------------------------- live events → sentences
export function describeEvent(ev: Row, ctx: EventContext = {}): { text: string; tone: Tone } {
  const p: Row = parseJson(ev.payload) || {};
  const v = ev.version ?? p.version;
  const d = v ? ` (Draft ${v})` : "";
  switch (ev.type) {
    case "family.created":
      if (/external/i.test(String(p.brief || ""))) return { text: `Added as an external reference task${p.name ? `: ${p.name}` : ""}`, tone: "primary" };
      if (p.legacy) return { text: `Added from work done before the pipeline${p.name ? `: ${p.name}` : ""}`, tone: "primary" };
      return { text: `New task started${p.name ? `: ${p.name}` : ""}`, tone: "primary" };
    case "family.stage": {
      const models = String(p.stage || "").match(/^ladder\s+v\d+:\s*(.+)$/i)?.[1];
      const who = models ? ` (${models.split(/\s*\+\s*/).map(modelName).join(" and ")})` : "";
      const base = stageText(p.stage);
      return { text: `Now: ${models ? base.replace(/^Model tests/, `Model tests${who}`) : base || "Starting"}`, tone: "neutral" };
    }
    case "family.hold":
      return { text: holdShort(p.kind), tone: "warning" };
    case "family.paused": {
      const hs: Row[] = Array.isArray(p.holds) ? p.holds : [];
      if (hs.length) return { text: hs.map((h) => holdShort(h.kind)).join(" · "), tone: "warning" };
      if (p.global_paused) return { text: "Paused because everything is paused", tone: "warning" };
      return { text: `Paused${p.reason ? `: ${p.reason}` : ""}`, tone: "warning" };
    }
    case "family.released":
      return { text: `Released: ${holdInfo(p.kind).title.replace(/^Paused because /, "").replace(/^\w/, (c) => c.toUpperCase())}`, tone: "primary" };
    case "family.resumed":
      return { text: "Continued", tone: "primary" };
    case "family.error":
      return { text: `Stopped after a problem in ${activityText(p.activity)}${p.hold ? ` · ${holdShort(p.hold)}` : ""}`, tone: "danger" };
    case "family.revision": {
      const what = p.action === "soften" ? "make the next draft easier" : p.action === "harden" ? "make the next draft harder" : "revise the draft";
      const why = p.tier ? ` because it tested ${tierLabel(p.tier).toLowerCase()}` : "";
      const round = p.round && p.rounds ? ` (round ${p.round} of ${p.rounds})` : "";
      return { text: `Decided to ${what}${why}${round}`, tone: "neutral" };
    }
    case "family.final": {
      if (p.status === "final") {
        const t = p.best_tier ? `: ${tierLabel(p.best_tier)}` : "";
        const bv = p.best_version ? ` with Draft ${p.best_version}` : "";
        const why = String(p.reason || "");
        if (why.includes("external")) return { text: `Tested only (external Pravah task)${t}`, tone: "success" };
        return { text: why.startsWith("imported") ? `Finished before the pipeline${t}${bv}` : `Finished${t}${bv}`, tone: "success" };
      }
      return { text: `Stopped: ${p.status === "dropped" ? "dropped" : p.status === "failed" ? "failed" : p.status || "unknown"}`, tone: "danger" };
    }
    case "family.cleaned": {
      if (p.ok === false) {
        const failed = (Array.isArray(p.sandbox_failures) ? p.sandbox_failures.length : 0) + (Array.isArray(p.snapshot_failures) ? p.snapshot_failures.length : 0);
        return { text: `Clean-up incomplete: ${failed ? plural(failed, "delete") + " failed" : "the Daytona API returned an error"} (retried automatically)`, tone: "warning" };
      }
      return { text: `Cleaned up ${plural(Number(p.jobs || 0), "test run")}`, tone: "neutral" };
    }
    case "design.finished":
      return { text: p.ok === false ? "Task design failed" : "Task design written", tone: p.ok === false ? "danger" : "neutral" };
    case "agent.finished": {
      const secs = Number(p.duration_s || 0);
      const took = secs ? ` in ${secs < 90 ? `${secs} s` : `${Math.round(secs / 60)} min`}` : "";
      const why = p.limit_hit ? ": it hit the usage limit" : p.ok === false ? ": it failed" : "";
      const fb = p.fallback_reason === "claude_limited" ? ` on ${p.engine_used || p.engine} (fallback: Claude limit)` : "";
      return { text: `AI step finished: ${roleLabel(p.role, p.stage)}${p.model ? ` (${p.model})` : ""}${fb}${took}${why}`, tone: p.ok === false || p.limit_hit ? "danger" : "neutral" };
    }
    case "micro1.submitted":
    case "micro1.submission":
      return { text: `Submitted to Micro1${p.attempt ? ` (attempt ${p.attempt})` : ""}${p.realm_task_id ? `: Realm task ${p.realm_task_id}` : ""}${d}`, tone: "primary" };
    case "micro1.results":
    case "micro1.results_saved":
      return { text: `Realm's results saved${p.attempt ? ` for attempt ${p.attempt}` : ""}`, tone: "neutral" };
    case "micro1.parsed":
      return { text: "Pasted Realm results were read into a form to check", tone: "neutral" };
    case "micro1.point":
      if (p.op === "update")
        return { text: `Reviewer point marked ${POINT_STATUS[String(p.status)]?.label.toLowerCase() || "updated"}${p.reply ? " (with your reply)" : ""}`, tone: "neutral" };
      return { text: `${POINT_SOURCE[String(p.source)] || "Reviewer"} point added${p.attempt ? ` to attempt ${p.attempt}` : ""}${p.text ? `: ${String(p.text).slice(0, 90)}` : ""}`, tone: "warning" };
    case "micro1.point_added":
      return { text: `${POINT_SOURCE[String(p.source)] || "Reviewer"} point added${p.text ? `: ${String(p.text).slice(0, 90)}` : ""}`, tone: "warning" };
    case "micro1.point_updated":
      return { text: `Reviewer point marked ${POINT_STATUS[String(p.status)]?.label.toLowerCase() || "updated"}`, tone: "neutral" };
    case "micro1.outcome": {
      const s = micro1Status(p.outcome || p.status);
      return { text: `Micro1 outcome${p.attempt ? ` for attempt ${p.attempt}` : ""}: ${s.label.toLowerCase()}`, tone: s.tone };
    }
    case "micro1.rework_queued":
      return {
        text: `Sent back for rework${p.attempt ? ` after attempt ${p.attempt}` : ""}${p.position ? `: number ${p.position} in Up next` : ""}${p.points != null ? ` · ${plural(Number(p.points), "open point")}${p.qc_findings ? `, ${plural(Number(p.qc_findings), "Realm finding")}` : ""}` : ""}`,
        tone: "warning",
      };
    case "micro1.rework":
      return { text: `Sent back for rework${p.attempt ? ` after attempt ${p.attempt}` : ""}${p.position ? `: number ${p.position} in Up next` : ""}`, tone: "warning" };
    case "micro1.status":
      return { text: `Micro1 status: ${micro1Status(p.status).label.toLowerCase()}`, tone: micro1Status(p.status).tone };
    case "file.edited": {
      const made = p.created_version === true || (p.from_version != null && v != null && Number(p.from_version) !== Number(v));
      return {
        text: `${actorName(p.actor)} edited ${p.path || "a file"}${made ? ` (saved as a new Draft ${v ?? ""}, made from Draft ${p.from_version})` : d}${p.note ? `: ${String(p.note).slice(0, 80)}` : ""}`,
        tone: "neutral",
      };
    }
    case "tier.overridden":
      if (!p.tier) return { text: `${actorName(p.actor)} cleared the hand-set difficulty; the computed one applies again`, tone: "neutral" };
      return { text: `${actorName(p.actor)} set the difficulty to ${tierLabel(p.tier)}${p.reason ? ` (${String(p.reason).slice(0, 80)})` : ""}`, tone: "primary" };
    case "action.requested":
      return { text: `${actorName(p.actor)} asked to ${actionWhat(p, v)}${p.reason ? `: ${String(p.reason).slice(0, 80)}` : ""}`, tone: "neutral" };
    case "action.started":
      return { text: `Started: ${actionWhat(p, v)}`, tone: "primary" };
    case "action.completed":
      return { text: `Done: ${actionWhat(p, v)}${p.message ? ` · ${plainMessage(p.message)}` : ""}`, tone: "success" };
    case "action.failed":
      return { text: `Failed: ${actionWhat(p, v)}${p.message ? ` · ${plainMessage(p.message)}` : ""}`, tone: "danger" };
    case "action.rejected":
      return { text: `Not done: ${actionWhat(p, v)}${p.message ? ` · ${plainMessage(p.message)}` : ""}`, tone: "warning" };
    case "stage.skipped":
      return {
        text: `${p.stage === "final_qc" ? "Final quality review" : "Quality review"} skipped${v ? ` for Draft ${v}` : ""}${p.released_qc_hold ? "; the task no longer waits for it" : ""}${p.reason ? `: ${String(p.reason).slice(0, 80)}` : ""}`,
        tone: "neutral",
      };
    case "family.continued":
      return {
        text: `${p.kind === "rework" ? `Rework started${p.attempt ? ` after Micro1 attempt ${p.attempt}` : ""}` : "Continued with a draft you chose"}: a new run of the same task${p.from_version ? `, from Draft ${p.from_version}` : ""}`,
        tone: "primary",
      };
    case "version.used":
      return { text: `Continuing with Draft ${v ?? ""}${p.parent ? ` (your edit of Draft ${p.parent})` : ""}: checks, reference solution check and quality review run next`, tone: "primary" };
    case "family.stage_settings": {
      const ch: Row = p.changed && typeof p.changed === "object" ? p.changed : {};
      const names = Object.keys(ch).map((k) => STAGE_SETTINGS.find((s) => s.key === k)?.label || humanize(k));
      return { text: `${actorName(p.actor)} changed this task's model settings${names.length ? `: ${names.join(", ")}` : ""}. They apply to its next steps`, tone: "neutral" };
    }
    case "package.downloaded":
      return { text: `${actorName(p.actor)} downloaded the ${p.kind === "full" ? "full draft" : "clean package"}${d}${p.files ? ` (${plural(Number(p.files), "file")})` : ""}`, tone: "neutral" };
    case "family.author":
      return { text: `Micro1 details updated${p.task_id ? `: task ID ${p.task_id}` : ""}`, tone: "neutral" };
    case "stage.action":
      return { text: `You asked to ${String(STAGE_ACTION_LABEL[String(p.action)] || humanize(String(p.action || "run a step"))).toLowerCase()}${p.stage ? ` (${modelName(p.stage)})` : ""}${d}${p.reason ? `: ${String(p.reason).slice(0, 80)}` : ""}`, tone: "neutral" };
    case "signal":
      return { text: `Control signal: ${humanize(String(p.name || p.kind || p.action || "sent"))}`, tone: "neutral" };
    case "version.created": {
      let why: string;
      if (p.mode === "create" || p.mode === "build" || p.mode === "initial") why = "first build";
      else if (p.mode === "legacy") why = "built before the pipeline";
      else if (p.mode === "external") why = "external task, as packaged";
      else if (p.mode === "repair") why = "fixing problems";
      else if (p.action === "harden" || p.mode === "harden") why = `hardening${ctx.revisionTier ? `: ${tierLabel(ctx.revisionTier).toLowerCase()}` : ""}`;
      else if (p.action === "soften" || p.mode === "soften") why = `making it easier${ctx.revisionTier ? `: ${tierLabel(ctx.revisionTier).toLowerCase()}` : ""}`;
      else why = p.mode ? humanize(p.mode).toLowerCase() : "";
      return { text: `Draft ${v ?? ""} created${why ? ` (${why})` : ""}`, tone: "neutral" };
    }
    case "version.validated": {
      const probs = Array.isArray(p.problems) ? p.problems.length : 0;
      const bad = p.ok === false || p.validated === false;
      return { text: `Draft ${v ?? ""} ${bad ? `failed its checks${probs ? ` (${plural(probs, "problem")})` : ""}` : "passed its checks"}`, tone: bad ? "danger" : "success" };
    }
    case "run.finished": {
      const pass = Number(p.passes || 0);
      // `counted` is a flag on imported runs, not a number; `decided` is the scored count when present.
      const of = typeof p.decided === "number" ? p.decided : pass + Number(p.fails || 0);
      const rw = rewardsOf(p);
      const notScored = Number(p.unscored || 0);
      if (of === 0) {
        const who = p.model === "oracle" ? `Reference solution check${p.label === "clean" ? " on the clean package" : ""}` : modelName(p.model);
        return { text: `${who} gave no score${notScored ? ` (${plural(notScored, "attempt")} not scored)` : ""}${d}`, tone: "warning" };
      }
      if (p.model === "oracle") {
        const where = p.label === "clean" ? " on the clean package" : "";
        const ok = pass === of;
        const reward = rw ? `, reward ${rw.map(fmtReward).join(", ")}` : "";
        return { text: `Reference solution check${where} ${ok ? "passed" : "failed"} (${pass} of ${of}${reward})`, tone: ok ? "success" : "danger" };
      }
      if (rw) {
        const n = rw.filter((x) => x >= REWARD_PASS).length;
        const mean = p.mean_reward != null ? ` (average ${fmtReward(p.mean_reward)})` : "";
        return { text: `${modelName(p.model)} rewards ${rw.map(fmtReward).join(", ")}${mean}: ${n} of ${rw.length} at 0.8 or more${d}`, tone: "neutral" };
      }
      const extra = [Number(p.blocked) ? `${p.blocked} blocked` : "", Number(p.unscored) ? `${p.unscored} not scored` : "", p.early_stopped ? "stopped early" : ""].filter(Boolean).join(", ");
      return { text: `${modelName(p.model)} solved it ${pass} of ${of} times${d}${extra ? ` · ${extra}` : ""}`, tone: "neutral" };
    }
    case "stage.early_stop": {
      const m = String(p.job || "").match(/-v\d+-([a-z]+)-/i)?.[1];
      return { text: `Stopped ${m ? modelName(m) : "a model"} early: it already solved it ${p.passes ?? "?"} times (limit ${p.limit ?? "?"})`, tone: "neutral" };
    }
    case "stage.inconclusive":
      return { text: `${modelName(p.model)} gave no clear result after ${plural(Number(p.attempts || 0), "attempt")} (${p.decided ?? 0} scored)`, tone: "warning" };
    case "tier.decided": {
      const c = countsText(p);
      const rule = String(p.rule || "").includes("continuous") ? " (a pass is a reward of 0.8 or more)" : "";
      return { text: `Model tests${d}: ${c ? `${c} → ` : ""}${tierOutcome(p.tier)}${rule}`, tone: p.tier === "HARD" ? "success" : "neutral" };
    }
    case "qc.completed": {
      const c: Row = p.counts || {};
      const fixes = Number(c.required_fixes || 0);
      const human = Number(c.human_required || 0);
      const extra = [fixes ? plural(fixes, "fix", "fixes") : "", human ? `${human} only you can do` : ""].filter(Boolean).join(", ");
      const word = p.phase === "final" ? "Final quality review" : "Quality review";
      return { text: `${word}${d}: ${qcLabel(p.recommendation).toLowerCase()}${extra ? ` (${extra})` : ""}${p.timed_out ? " · timed out" : ""}`, tone: qcTone(p.recommendation) };
    }
    case "instruction.requested":
      return { text: `Asked you for the instruction${d}`, tone: "warning" };
    case "instruction.submitted":
      return p.origin === "ai_draft"
        ? { text: `AI-written instruction submitted for pre-screening${d}. Write your own before Micro1`, tone: "warning" }
        : { text: `Instruction submitted${d}`, tone: "success" };
    case "instruction.drafting":
      return { text: `AI is drafting the instruction for pre-screening${d}${p.revision ? ", starting from the previous one" : ""}`, tone: "neutral" };
    case "instruction.drafted":
      return { text: `AI drafted the instruction${d}${p.words ? ` (${p.words} words)` : ""}${Array.isArray(p.gaps) && p.gaps.length ? `; ${plural(p.gaps.length, "gap")} left` : ""}`, tone: "neutral" };
    case "instruction.draft_failed":
      return p.superseded
        ? { text: `AI draft of the instruction not used${d}: ${String(p.reason || "the gate had already moved on").slice(0, 120)}`, tone: "neutral" }
        : { text: `AI couldn't draft the instruction${d}. Write it yourself: ${String(p.reason || "").slice(0, 120)}`, tone: "warning" };
    case "instruction.origin_corrected":
      return { text: `Instruction${d} relabelled as ${p.origin === "ai_draft" ? "written by AI" : "written by a person"}${p.reason ? `: ${String(p.reason).slice(0, 100)}` : ""}`, tone: "warning" };
    case "instruction.applied":
      return { text: `Instruction added to the task${d}`, tone: "neutral" };
    case "package.prepared":
      return { text: `Clean package prepared${d}`, tone: "neutral" };
    case "package.created": {
      const o: Row = p.oracle || {};
      return { text: `Clean package ready${d}${o.runs ? `: reference solution passed ${o.passes ?? 0} of ${o.runs}` : ""}`, tone: "success" };
    }
    case "limit.wait":
      return { text: `Waiting for the Claude usage limit to reset${p.until ? ` (until ${fmtTime(p.until)})` : ""}`, tone: "warning" };
    case "stage.limit_wait":
      return { text: `${String(p.model || "Claude").replace(/^./, (c: string) => c.toUpperCase())} tests wait: the Claude limit is reached${p.until ? ` (retry ${fmtTime(p.until)})` : ""}`, tone: "warning" };
    case "repair.from_hold":
      return { text: `Repair from the quality-review hold #${p.n ?? ""}: ${p.ready ? "the draft passed the checks again" : `still failing (${p.why || "see the review"})`}`, tone: p.ready ? "success" : "danger" };
    case "budget.paused":
      return { text: "Paused: the BetterRate budget limit was reached", tone: "danger" };
    case "budget.reserved":
      return { text: `Set aside ${usd(p.usd)} for ${humanize(String(p.kind || "a step").replace(/^agent:/, "")).toLowerCase()}`, tone: "neutral" };
    case "budget.settled":
      return { text: `Spent ${usd(p.actual_usd)} on ${humanize(String(p.kind || "a step").replace(/^agent:/, "")).toLowerCase()}`, tone: "neutral" };
    case "quota.wait":
      return { text: "Waiting for storage space for snapshots", tone: "warning" };
    case "cost.recorded":
      return { text: `Spent ${usd(p.usd)}`, tone: "neutral" };
    case "job.archived":
      return { text: "Test run files saved", tone: "neutral" };
    case "snapshots.deleted":
      return { text: `Deleted ${plural(Array.isArray(p.deleted) ? p.deleted.length : 0, "old snapshot")}`, tone: "neutral" };
    case "notification.created":
      return { text: `Notification: ${String(p.text || "").slice(0, 100)}`, tone: "neutral" };
    case "settings.changed":
      return {
        text: p.key === "global_paused" ? (p.value === "true" ? "Everything is paused" : "Everything is running again") : "A setting was changed",
        tone: "neutral",
      };
    case "finding.created":
      return { text: `New note: ${String(p.summary || "").slice(0, 100)}`, tone: "neutral" };
    case "command.received":
      return { text: COMMAND[p.kind] || `You sent: ${humanize(p.kind)}`, tone: "neutral" };
    case "feedback.received":
      return { text: "Your feedback was recorded", tone: "neutral" };
    case "queue.added":
      return { text: `Added to Up next: ${p.title || "a task idea"}`, tone: "primary" };
    case "queue.started":
      return { text: `Started from Up next: ${p.title || "a task idea"}`, tone: "primary" };
    case "queue.removed":
      return { text: "Removed from Up next", tone: "neutral" };
    case "queue.moved":
      return { text: "Up next was reordered", tone: "neutral" };
    case "research.submitted":
      return { text: `Research submitted: ${p.title || ""}`, tone: "primary" };
    case "research.scouted": {
      const n = Array.isArray(p.proposals) ? p.proposals.length : 0;
      return { text: `Research review finished: ${n} ${n === 1 ? "idea" : "ideas"}`, tone: "success" };
    }
    case "research.failed":
      return { text: "Research review failed", tone: "danger" };
    case "proposal.approved":
      return { text: `Idea added to Up next${p.title ? `: ${p.title}` : ""}`, tone: "success" };
    case "proposal.commented":
      return { text: "Idea sent back for changes", tone: "neutral" };
    case "proposal.rejected":
      return { text: "Idea rejected", tone: "neutral" };
    default:
      return { text: eventTypeInfo(String(ev.type || "update")).label, tone: "neutral" };
  }
}

export function humanize(s: string) {
  const t = String(s || "").replace(/[_-]+/g, " ").trim();
  return t ? t[0].toUpperCase() + t.slice(1).toLowerCase() : t;
}
