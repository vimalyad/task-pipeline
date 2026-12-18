// Data fetching and frontend caching. One QueryClient; every resource has a stable key and a staleTime that
// matches how fast it changes. Live SSE events (live.ts) invalidate only the keys they affect.
import { keepPreviousData, QueryClient, QueryKey, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError, enc, errorText, notAvailable, Row } from "./api";

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      gcTime: 10 * 60_000,
      refetchOnWindowFocus: true,
      // Don't hammer endpoints that are missing or forbidden; retry real failures twice.
      retry: (n, e) => !(e instanceof ApiError && [400, 401, 403, 404, 405, 501].includes(e.status)) && n < 2,
    },
    mutations: { retry: 0 },
  },
});

export const keys = {
  meta: ["meta"] as const,
  families: ["families"] as const,
  family: (id: string) => ["family", id] as const,
  qc: (id: string) => ["family", id, "qc"] as const,
  activity: (id: string) => ["family", id, "activity"] as const,
  /** Full event history for the timeline; the limit grows with "Show earlier". Without a limit it matches every page. */
  events: (id: string, limit?: number) => (limit == null ? (["family", id, "events"] as const) : (["family", id, "events", limit] as const)),
  instruction: (id: string) => ["family", id, "instruction"] as const,
  queue: (all: boolean) => ["queue", all ? "all" : "waiting"] as const,
  queueAll: ["queue"] as const,
  research: ["research"] as const,
  researchOne: (id: string) => ["research", id] as const,
  swe: ["swe"] as const,
  findings: ["findings"] as const,
  costs: ["costs"] as const,
  files: (path: string) => ["files", path] as const,
  notifications: ["notifications"] as const,
  stages: ["settings", "stages"] as const,
  // Controls phase (Micro1 review, agent runs, draft files, per-task settings).
  micro1: (id: string) => ["family", id, "micro1"] as const,
  agentRuns: (id: string) => ["family", id, "agent-runs"] as const,
  transcript: (runId: string) => ["agent-run", runId, "transcript"] as const,
  trial: (job: string, trial: string) => ["trial", job, trial] as const,
  tree: (id: string, v: number) => ["family", id, "tree", v] as const,
  draftFile: (id: string, v: number, path: string) => ["family", id, "file", v, path] as const,
  fileHistory: (id: string, v: number, path: string) => ["family", id, "file-history", v, path] as const,
  taskStages: (id: string) => ["family", id, "stage-settings"] as const,
  // lessons build
  lessons: ["lessons"] as const,
  lessonRepeats: ["lessons", "repeats"] as const,
  lessonCalibration: ["lessons", "calibration"] as const,
  // the desk: everything a person must do
  desk: ["desk"] as const,
  deskList: (dry: boolean) => ["desk", dry ? "with-dry-runs" : "real"] as const,
};

/** Endpoints the backend is still adding: when missing, check again every minute instead of erroring loudly. */
const laterIfMissing = (fallback: number | false) => (q: { state: { error: unknown } }) => (notAvailable(q.state.error) ? 60_000 : fallback);

export const useMeta = () => useQuery({ queryKey: keys.meta, queryFn: () => api.get("/api/meta") as Promise<Row>, staleTime: 15_000, refetchInterval: 60_000 });
export const useFamilies = (poll = 60_000) =>
  useQuery({ queryKey: keys.families, queryFn: () => api.get("/api/families") as Promise<Row[]>, staleTime: 10_000, refetchInterval: poll });
export const useFamily = (id: string) =>
  useQuery({ queryKey: keys.family(id), queryFn: () => api.get(`/api/families/${enc(id)}`) as Promise<Row>, staleTime: 5_000, refetchInterval: 60_000 });
export const useQc = (id: string) => useQuery({ queryKey: keys.qc(id), queryFn: () => api.get(`/api/families/${enc(id)}/qc`) as Promise<Row[]>, staleTime: 60_000 });
export const useActivity = (id: string, enabled = true) =>
  useQuery({ queryKey: keys.activity(id), queryFn: () => api.get(`/api/events?family=${enc(id)}&limit=40`) as Promise<Row[]>, staleTime: 30_000, enabled });
/**
 * A task's event history, oldest first. Live SSE invalidates it; `poll` keeps it fresh where SSE can't reach
 * (the Cloudflare quick tunnel). The previous page stays on screen while a larger limit loads.
 */
export const useEvents = (id: string, limit: number, opts: { poll?: number | false; enabled?: boolean; staleTime?: number } = {}) =>
  useQuery({
    queryKey: keys.events(id, limit),
    queryFn: () => (api.get(`/api/events?family=${enc(id)}&limit=${limit}`) as Promise<Row[]>).then((xs) => (Array.isArray(xs) ? [...xs].reverse() : [])),
    staleTime: opts.staleTime ?? 10_000,
    refetchInterval: opts.poll ?? false,
    refetchIntervalInBackground: false,
    enabled: opts.enabled ?? true,
    placeholderData: keepPreviousData,
  });
export const useInstruction = (id: string) =>
  useQuery({
    queryKey: keys.instruction(id),
    queryFn: () => api.get(`/api/families/${enc(id)}/instruction`) as Promise<Row>,
    staleTime: 30_000,
    refetchInterval: laterIfMissing(false),
  });
export const useQueue = (all: boolean) =>
  useQuery({
    queryKey: keys.queue(all),
    queryFn: () => api.get(all ? "/api/queue?all=1" : "/api/queue") as Promise<Row>,
    staleTime: 10_000,
    placeholderData: keepPreviousData,
    refetchInterval: laterIfMissing(60_000),
  });
export const useResearch = () => useQuery({ queryKey: keys.research, queryFn: () => api.get("/api/research") as Promise<Row>, staleTime: 15_000 });
export const useSweRuns = (poll: number | false = 20_000) =>
  useQuery({ queryKey: keys.swe, queryFn: () => api.get("/api/swe/runs") as Promise<Row[]>, staleTime: 10_000, refetchInterval: laterIfMissing(poll) });
/** Who picked which swe PR / Helix idea, and the end of the pick log (under keys.swe, so a build refreshes it). */
export const useSwePicks = (poll: number | false = 20_000) =>
  useQuery({ queryKey: [...keys.swe, "picks"], queryFn: () => api.get("/api/swe/picks?limit=20") as Promise<Row>, staleTime: 10_000, refetchInterval: laterIfMissing(poll) });
export const useResearchOne = (id: string) =>
  useQuery({ queryKey: keys.researchOne(id), queryFn: () => api.get(`/api/research/${enc(id)}`) as Promise<Row>, staleTime: 10_000, refetchInterval: 60_000 });
export const useFindings = () => useQuery({ queryKey: keys.findings, queryFn: () => api.get("/api/findings?limit=2000") as Promise<Row[]>, staleTime: 60_000 });
export const useCosts = () => useQuery({ queryKey: keys.costs, queryFn: () => api.get("/api/costs") as Promise<Row>, staleTime: 60_000 });
export const useFiles = (path: string) =>
  useQuery({
    queryKey: keys.files(path),
    queryFn: () =>
      api
        .get(`/api/dir?path=${enc(path)}`)
        .then((d) => ({ dir: true as const, d }))
        .catch(() => api.get(`/api/file?path=${enc(path)}`).then((d) => ({ dir: false as const, d }))),
    staleTime: 5 * 60_000,
    placeholderData: keepPreviousData,
  });
export const useNotifications = () =>
  useQuery({
    queryKey: keys.notifications,
    queryFn: () => api.get("/api/notifications?unread=1&limit=500") as Promise<Row[]>,
    staleTime: 15_000,
    refetchInterval: laterIfMissing(120_000),
  });
export const useLessons = () =>
  useQuery({ queryKey: keys.lessons, queryFn: () => api.get("/api/lessons?status=all") as Promise<Row>, staleTime: 15_000, refetchInterval: laterIfMissing(60_000) });
export const useLessonRepeats = () =>
  useQuery({ queryKey: keys.lessonRepeats, queryFn: () => api.get("/api/lessons/repeats?limit=200") as Promise<Row>, staleTime: 30_000, refetchInterval: laterIfMissing(120_000) });
export const useLessonCalibration = () =>
  useQuery({ queryKey: keys.lessonCalibration, queryFn: () => api.get("/api/lessons/calibration") as Promise<Row>, staleTime: 60_000 });
/** Every desk item (stored and derived, every status) in one list; the page filters it. */
export const useDesk = (dry: boolean) =>
  useQuery({
    queryKey: keys.deskList(dry),
    queryFn: () => api.get(`/api/desk?status=all&limit=2000&dryrun=${dry ? "include" : "exclude"}`) as Promise<Row>,
    staleTime: 10_000,
    placeholderData: keepPreviousData,
    refetchInterval: laterIfMissing(30_000),
  });
export const useStageSettings = () =>
  useQuery({ queryKey: keys.stages, queryFn: () => api.get("/api/settings/stages") as Promise<Row>, staleTime: 5 * 60_000, refetchInterval: laterIfMissing(false) });

// ---------------------------------------------------------------- controls phase
/** Poll every `ms` while it works; after any error (missing endpoint or failure) check again once a minute. */
const pollOrMinute = (ms: number | false) => (q: { state: { error: unknown } }) => (q.state.error ? 60_000 : ms);
const v = (n: number) => `/versions/${enc(String(n))}`;

export const useMicro1 = (id: string, enabled = true) =>
  useQuery({ queryKey: keys.micro1(id), queryFn: () => api.get(`/api/families/${enc(id)}/micro1`) as Promise<Row>, staleTime: 15_000, refetchInterval: pollOrMinute(30_000), enabled });
export const useAgentRuns = (id: string, enabled = true) =>
  useQuery({
    queryKey: keys.agentRuns(id),
    queryFn: () => (api.get(`/api/families/${enc(id)}/agent-runs`) as Promise<Row[]>).then((xs) => (Array.isArray(xs) ? xs : [])),
    staleTime: 15_000,
    refetchInterval: pollOrMinute(30_000),
    enabled,
  });
export const TRANSCRIPT_PAGE = 100;
export const useTranscript = (runId: string | null) =>
  useInfiniteQuery({
    queryKey: keys.transcript(runId || ""),
    queryFn: ({ pageParam }) => api.get(`/api/agent-runs/${enc(runId || "")}/transcript?offset=${pageParam}&limit=${TRANSCRIPT_PAGE}`) as Promise<Row>,
    initialPageParam: 0,
    // The server says where the next page starts (`next_offset`, null on the last page).
    getNextPageParam: (last: Row, all: Row[]) => {
      if (last && "next_offset" in last) return last.next_offset == null ? undefined : Number(last.next_offset);
      const loaded = all.reduce((s, p) => s + (Array.isArray(p?.steps) ? p.steps.length : 0), 0);
      return Array.isArray(last?.steps) && last.steps.length > 0 && loaded < Number(last?.total ?? 0) ? loaded : undefined;
    },
    staleTime: 30_000,
    enabled: !!runId,
    // A 404 here means this run keeps no transcript (e.g. the per-draft analysis): don't keep asking.
    refetchInterval: (q) => (q.state.error && !(q.state.error instanceof ApiError && q.state.error.status === 404) ? 60_000 : false),
  });
export const useTrial = (job: string, trial: string, enabled = true) =>
  useQuery({ queryKey: keys.trial(job, trial), queryFn: () => api.get(`/api/trials/${enc(job)}/${enc(trial)}`) as Promise<Row>, staleTime: 60_000, enabled, refetchInterval: pollOrMinute(false) });
export const useTree = (id: string, version: number | null) =>
  useQuery({
    queryKey: keys.tree(id, version ?? 0),
    queryFn: () => api.get(`/api/families/${enc(id)}${v(version ?? 0)}/tree`),
    staleTime: 60_000,
    enabled: version != null,
    refetchInterval: pollOrMinute(false),
  });
export const useDraftFile = (id: string, version: number | null, path: string | null) =>
  useQuery({
    queryKey: keys.draftFile(id, version ?? 0, path || ""),
    queryFn: () => api.get(`/api/families/${enc(id)}${v(version ?? 0)}/file?path=${enc(path || "")}`) as Promise<Row>,
    staleTime: 30_000,
    enabled: version != null && !!path,
    refetchInterval: pollOrMinute(false),
  });
export const useFileHistory = (id: string, version: number | null, path: string | null, enabled = true) =>
  useQuery({
    queryKey: keys.fileHistory(id, version ?? 0, path || ""),
    queryFn: () => (api.get(`/api/families/${enc(id)}${v(version ?? 0)}/file-history?path=${enc(path || "")}`) as Promise<Row[]>).then((xs) => (Array.isArray(xs) ? xs : [])),
    staleTime: 30_000,
    enabled: enabled && version != null && !!path,
    refetchInterval: pollOrMinute(false),
  });
export const useTaskStageSettings = (id: string, enabled = true) =>
  useQuery({ queryKey: keys.taskStages(id), queryFn: () => api.get(`/api/families/${enc(id)}/stage-settings`) as Promise<Row>, staleTime: 60_000, enabled, refetchInterval: pollOrMinute(false) });

// ---------------------------------------------------------------- actions with promise toasts
export type Outcome<T> = { ok: true; data: T } | { ok: false; error: unknown };

/** Runs an action with a loading → success/error toast, then invalidates the given keys. Never throws. */
export function act<T>(
  run: () => Promise<T>,
  m: { loading: string; success: string | ((r: T) => string); invalidate?: QueryKey[]; error?: (e: unknown) => string },
): Promise<Outcome<T>> {
  const p = run();
  toast.promise(p, { loading: m.loading, success: m.success, error: (e: unknown) => (m.error ? m.error(e) : errorText(e)) });
  return p
    .then((data) => ({ ok: true as const, data }), (error) => ({ ok: false as const, error }))
    .finally(() => m.invalidate?.forEach((k) => queryClient.invalidateQueries({ queryKey: k })));
}

/** The family command endpoint answers 200 {ok:false,error} when the task isn't running; treat that as a failure. */
export const okOrThrow = (r: Row) => {
  if (r && r.ok === false) throw new Error(r.error ? `The task didn't accept this: ${String(r.error).replace(/^workflow not running:.*/i, "it isn't running right now")}.` : "The task didn't accept this.");
  return r;
};
