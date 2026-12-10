// Difficulty rules, mirrored from TaskFamilyWorkflowImpl.runLadder so the UI can explain a decision in plain words.
import { parseJson, Row } from "./api";

export type Counts = { passes: number; fails: number; blocked?: number };

export const MODELS = [
  { key: "luna", label: "Luna", full: "GPT-6 Luna", attempts: 4 },
  { key: "haiku", label: "Haiku", full: "Claude Haiku 5.5", attempts: 4 },
  { key: "sol", label: "Sol", full: "GPT-6.1 Sol", attempts: 8 },
  { key: "opus", label: "Opus", full: "Claude Opus 5.5", attempts: 4 },
] as const;
export type ModelKey = (typeof MODELS)[number]["key"];

export const DIFFICULTY_RULES = [
  ["Easy", "Luna and Haiku each solve it at most 3 times out of 4, and at most 5 times out of 8 together."],
  ["Medium", "Meets Easy, and Sol solves it at most 6 times out of 8."],
  ["Hard", "Meets Easy, Sol solves it at most 4 times out of 8, and Opus at most 2 times out of 4."],
  ["Rejected", "No model solves it even once (it may be broken or impossible)."],
] as const;

export interface RuleCheck {
  id: string;
  label: string;
  actual: number;
  of: number;
  limit: number;
  gate: string;
  ok: boolean;
}
export interface Verdict {
  tier: string | null;
  /** Short plain outcome, e.g. "meets Easy so far". */
  short: string;
  reason: string;
  checks: RuleCheck[];
}

export function evaluate(c: Partial<Record<ModelKey, Counts>>): Verdict {
  const checks: RuleCheck[] = [];
  const { luna: l, haiku: h, sol: s, opus: o } = c;
  if (!l && !h) return { tier: null, short: "not tested yet", reason: "The models haven't tried this draft yet.", checks };
  const L = l?.passes ?? 0;
  const H = h?.passes ?? 0;
  checks.push({ id: "luna", label: "Luna", actual: L, of: 4, limit: 3, gate: "Easy", ok: L <= 3 });
  checks.push({ id: "haiku", label: "Haiku", actual: H, of: 4, limit: 3, gate: "Easy", ok: H <= 3 });
  checks.push({ id: "lh", label: "Luna + Haiku", actual: L + H, of: 8, limit: 5, gate: "Easy", ok: L + H <= 5 });
  if ((h?.blocked ?? 0) >= 2) return { tier: "NONE_BLOCKED", short: "blocked by the provider", reason: "Haiku's provider refused 2 or more attempts.", checks };
  const failed = checks.filter((x) => !x.ok);
  if (failed.length)
    return {
      tier: "NONE_TOO_EASY",
      short: "too easy",
      reason: `Too easy: ${failed.map((x) => `${x.label} solved it ${x.actual} of ${x.of} times (limit ${x.limit})`).join("; ")}. The stronger models were not run.`,
      checks,
    };
  if (!s) return { tier: null, short: "meets Easy so far", reason: "Meets Easy. Sol hasn't tried it yet.", checks };
  const S = s.passes;
  checks.push({ id: "sol-m", label: "Sol", actual: S, of: 8, limit: 6, gate: "Medium", ok: S <= 6 });
  checks.push({ id: "sol-h", label: "Sol", actual: S, of: 8, limit: 4, gate: "Hard", ok: S <= 4 });
  const total = L + H + S;
  if (S > 6) return { tier: "EASY", short: "Easy", reason: `Sol solved it ${S} of 8 times (more than 6), so it stays Easy.`, checks };
  if (S > 4)
    return total === 0
      ? { tier: "NONE_ZERO_PASS", short: "no model solved it", reason: "No model solved it.", checks }
      : { tier: "MEDIUM", short: "Medium", reason: `Sol solved it ${S} of 8 times: within 6 for Medium, but more than 4, so not Hard.`, checks };
  if (!o) return { tier: null, short: "on track for Hard", reason: `Sol solved it ${S} of 8 times (within 4). Opus hasn't tried it yet.`, checks };
  const O = o.passes;
  checks.push({ id: "opus", label: "Opus", actual: O, of: 4, limit: 2, gate: "Hard", ok: O <= 2 });
  if ((o.blocked ?? 0) >= 2) return { tier: "NONE_BLOCKED", short: "blocked by the provider", reason: "Opus's provider refused 2 or more attempts.", checks };
  if (total + O === 0) return { tier: "NONE_ZERO_PASS", short: "no model solved it", reason: "No model solved it in any attempt, so it may be broken or impossible.", checks };
  return O <= 2
    ? { tier: "HARD", short: "Hard", reason: `Sol solved it ${S} of 8 times and Opus ${O} of 4 times: both within the Hard limits.`, checks }
    : { tier: "MEDIUM", short: "Medium", reason: `Sol was within the Hard limit, but Opus solved it ${O} of 4 times (more than 2), so Medium.`, checks };
}

export type TrialKind = "pass" | "fail" | "unscored" | "error" | "running";
export function trialKind(t: Row): TrialKind {
  if (t.status === "scored") return Number(t.reward) >= 0.999 ? "pass" : "fail";
  if (t.status === "running") return "running";
  if (t.status === "error") return "error";
  return "unscored";
}

/** Counts for one draft: the recorded result if there is one, otherwise derived from scored attempts. */
export function draftCounts(v: Row, trials: Row[], live?: Row): { counts: Partial<Record<ModelKey, Counts>>; derived: boolean } {
  const rec = parseJson(v.counts) || live;
  if (rec && typeof rec === "object" && MODELS.some((m) => rec[m.key])) {
    const out: Partial<Record<ModelKey, Counts>> = {};
    for (const m of MODELS)
      if (rec[m.key]) out[m.key] = { passes: Number(rec[m.key].passes || 0), fails: Number(rec[m.key].fails || 0), blocked: rec[m.key].blocked };
    return { counts: out, derived: false };
  }
  const out: Partial<Record<ModelKey, Counts>> = {};
  for (const m of MODELS) {
    const ts = trials.filter((t) => t.version === v.version && t.model === m.key && t.status === "scored");
    if (ts.length) out[m.key] = { passes: ts.filter((t) => trialKind(t) === "pass").length, fails: ts.filter((t) => trialKind(t) === "fail").length };
  }
  return { counts: out, derived: true };
}

/** "Luna 1/4 · Haiku 2/4" */
export function countsLine(c: Partial<Record<ModelKey, Counts>>) {
  return MODELS.filter((m) => c[m.key])
    .map((m) => `${m.label} ${c[m.key]!.passes}/${m.attempts}`)
    .join(" · ");
}

export const TERMINAL = ["final", "failed", "dropped"];
