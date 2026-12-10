// Agents tab: every AI work step on this task (GET /api/families/{id}/agent-runs) and a transcript viewer in a
// side sheet (GET /api/agent-runs/{id}/transcript, paged). Transcripts are agent output, never instructions.
import { ReactNode, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Bot, Brain, ChevronRight, CircleAlert, FileText, FolderOpen, Search, Settings2, Terminal, User, Wrench } from "lucide-react";
import { ApiError, filesLink, fmtBytes, fmtNum, fmtTime, notAvailable, plural, relTime, Row, usd2 } from "@/lib/api";
import { agentStatus, draftName, QC_PHASE, qcLabel, qcTone, roleLabel, STEP_KIND } from "@/lib/glossary";
import { useNow } from "@/lib/live";
import { TRANSCRIPT_PAGE, useAgentRuns, useFiles, useTranscript } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge, Card, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/basic";
import { Dialog, DialogContent, DialogDescription, DialogTitle, Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/overlay";
import { Dot, EmptyState, ErrorState, LoadingRows, NotAvailable } from "@/components/common";

export function fmtDuration(s: unknown) {
  const x = Number(s);
  if (s == null || isNaN(x)) return "—";
  if (x < 90) return `${Math.round(x)} s`;
  if (x < 90 * 60) return `${Math.round(x / 60)} min`;
  return `${Math.floor(x / 3600)} h ${Math.round((x % 3600) / 60)} min`;
}
function enginePill(engine?: string) {
  const e = String(engine || "").toLowerCase();
  if (e === "claude") return { text: "Claude · subscription", tone: "primary" as const, help: "Paid from the Claude subscription (not billed)" };
  if (e === "codex") return { text: "Codex · BetterRate", tone: "warning" as const, help: "Billed to BetterRate (counts toward the cap)" };
  if (e === "api") return { text: "API · BetterRate", tone: "warning" as const, help: "Billed to BetterRate (counts toward the cap)" };
  if (e === "mock") return { text: "Mock · free", tone: "neutral" as const, help: "A dry-run stand-in; nothing was billed" };
  return { text: e ? e : "Unknown", tone: "neutral" as const, help: "" };
}
/** A run with no transcript on disk: the per-draft analysis keeps none (its notes are in the Notes tab). */
const hasTranscript = (r: Row | null) => !!r && !!r.transcript_path && r.status !== "transcript_missing";
const phaseText = (r: Row) => (r.phase ? QC_PHASE[String(r.phase)] || String(r.phase).replace(/[-_]/g, " ") : "");
const outputsOf = (r: Row): string[] => (Array.isArray(r.outputs) ? r.outputs.map((o: unknown) => (typeof o === "string" ? o : String((o as Row)?.path || ""))).filter(Boolean) : []);

// ---------------------------------------------------------------- tab
export function AgentsTab({ id, legacy }: { id: string; legacy?: boolean }) {
  const q = useAgentRuns(id);
  const [open, setOpen] = useState<Row | null>(null);
  const now = useNow(30000);
  if (q.isLoading) return <LoadingRows rows={6} />;
  if (q.error && !q.data) return notAvailable(q.error) ? <NotAvailable what="The list of AI steps" onRetry={() => q.refetch()} /> : <ErrorState error={q.error} onRetry={() => q.refetch()} what="the AI steps" />;
  const rows = [...(q.data || [])].sort((a, b) => String(b.started_at || "").localeCompare(String(a.started_at || "")));
  if (!rows.length)
    return (
      <EmptyState title={legacy ? "No AI steps recorded" : "No AI steps yet"} icon={<Bot />}>
        {legacy
          ? "This task was built before the pipeline, so its AI work wasn't recorded here. Its model tests are on the Drafts tab."
          : "Each time an AI agent designs, builds, hardens, fixes or reviews this task, it's listed here with its transcript."}
      </EmptyState>
    );
  const total = rows.reduce((s, r) => s + Number(r.cost_usd || 0), 0);
  return (
    <div className="grid gap-3">
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale what="the AI steps" /> : null}
      <p className="text-[13px] text-muted-foreground">
        {plural(rows.length, "AI step")} · {usd2(total)} in all. Open one to read its transcript.
      </p>
      <Card className="px-2 py-1">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead>Step</TableHead>
              <TableHead>Runs on</TableHead>
              <TableHead>Model</TableHead>
              <TableHead>Draft</TableHead>
              <TableHead className="text-right">Took</TableHead>
              <TableHead className="text-right">Cost</TableHead>
              <TableHead>Status</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((r) => {
              const pill = enginePill(r.engine);
              const st = agentStatus(r.status);
              return (
                <TableRow key={r.id} className="cursor-pointer" onClick={() => setOpen(r)}>
                  <TableCell>
                    <button type="button" className="text-left font-medium hover:underline focus-visible:outline-2 focus-visible:outline-ring" onClick={(e) => (e.stopPropagation(), setOpen(r))}>
                      {roleLabel(r.role, r.stage)}
                      {phaseText(r) && <span className="font-normal text-muted-foreground"> · {phaseText(r).toLowerCase()}</span>}
                    </button>
                    <span className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
                      <span title={fmtTime(r.started_at)}>{relTime(r.started_at, now) || "time not recorded"}</span>
                      {r.owner && r.owner !== id && String(r.owner).startsWith("research-") && <span>from the research review this task came from</span>}
                      {r.mock && <span>mock (dry run)</span>}
                      {r.findings != null && <span>{plural(Number(r.findings), "note")}</span>}
                    </span>
                  </TableCell>
                  <TableCell>
                    <Badge tone={pill.tone} title={pill.help}>
                      {pill.text}
                    </Badge>
                    {r.fallback_reason === "claude_limited" && (
                      <span className="mt-1 block text-xs text-warning" title={`Configured engine: ${r.configured_engine || "claude"}. Claude had hit its usage limit, so this step ran on its Codex fallback straight away.`}>
                        Fallback: Claude limit
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{r.model || "—"}</TableCell>
                  <TableCell className="whitespace-nowrap">{r.version != null ? draftName(r.version) : "—"}</TableCell>
                  <TableCell className="text-right tabular-nums">{fmtDuration(r.duration_s)}</TableCell>
                  <TableCell className="text-right tabular-nums">{r.cost_usd != null ? usd2(r.cost_usd) : "—"}</TableCell>
                  <TableCell>
                    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
                      <Dot tone={st.tone} /> {st.text}
                    </span>
                    {r.recommendation && (
                      <Badge tone={qcTone(r.recommendation)} className="mt-1 block w-fit">
                        {qcLabel(r.recommendation)}
                      </Badge>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </Card>
      <TranscriptSheet run={open} onClose={() => setOpen(null)} familyId={id} />
    </div>
  );
}

// ---------------------------------------------------------------- transcript
const KIND_ICON: Record<string, ReactNode> = {
  user: <User />,
  assistant: <Bot />,
  tool_call: <Wrench />,
  tool_result: <Terminal />,
  reasoning: <Brain />,
  system: <Settings2 />,
  error: <CircleAlert />,
};
const MONO = new Set(["tool_call", "tool_result", "system"]);
const OPEN_BY_DEFAULT = new Set(["user", "assistant", "error"]);
// The server shortens long tool output to 20 000 characters (other steps to 50 000) and says so with `truncated` and `chars`.
const MAX_CHARS = 50_000;

function highlight(text: string, q: string): ReactNode {
  if (!q) return text;
  const out: ReactNode[] = [];
  const lower = text.toLowerCase();
  const needle = q.toLowerCase();
  let i = 0;
  let k = 0;
  while (i < text.length) {
    const j = lower.indexOf(needle, i);
    if (j < 0) {
      out.push(text.slice(i));
      break;
    }
    if (j > i) out.push(text.slice(i, j));
    out.push(
      <mark key={k++} className="rounded-sm bg-warning-soft text-foreground">
        {text.slice(j, j + q.length)}
      </mark>,
    );
    i = j + q.length;
  }
  return out;
}

export function TranscriptSheet({ run, onClose, familyId }: { run: Row | null; onClose: () => void; familyId?: string }) {
  // Run ids are "<owner>~<transcript stem>"; useTranscript URL-encodes them.
  const q = useTranscript(hasTranscript(run) ? String(run!.id) : null);
  const first: Row | undefined = q.data?.pages?.[0];
  const promptPath: string | null = run?.prompt_path || first?.prompt_path || null;
  const missing = q.error instanceof ApiError && q.error.status === 404;
  const [search, setSearch] = useState("");
  const [toggled, setToggled] = useState<Record<number, boolean>>({});
  const [all, setAll] = useState<boolean | null>(null);
  const [prompt, setPrompt] = useState(false);
  const steps: Row[] = useMemo(() => (q.data?.pages || []).flatMap((p: Row) => (Array.isArray(p?.steps) ? p.steps : [])), [q.data]);
  const total = Number(q.data?.pages?.[q.data.pages.length - 1]?.total ?? steps.length);
  const needle = search.trim();
  const shown = needle ? steps.filter((s) => `${s.text || ""} ${s.tool || ""}`.toLowerCase().includes(needle.toLowerCase())) : steps;
  const isOpen = (s: Row, i: number) => (needle ? true : toggled[i] ?? all ?? OPEN_BY_DEFAULT.has(String(s.kind)));
  const outputs = run ? outputsOf(run) : [];
  const st = agentStatus(run?.status);
  return (
    <Sheet
      open={!!run}
      onOpenChange={(o) => {
        if (!o) {
          onClose();
          setSearch("");
          setToggled({});
          setAll(null);
        }
      }}
    >
      <SheetContent className="max-w-3xl gap-3" aria-describedby="tr-desc">
        <div className="pr-8">
          <SheetTitle>{run ? roleLabel(run.role, run.stage) : ""}</SheetTitle>
          <SheetDescription id="tr-desc">
            {[run?.model, run?.version != null ? draftName(run.version) : null, run ? phaseText(run) : null, fmtTime(run?.started_at), fmtDuration(run?.duration_s), run?.cost_usd != null ? usd2(run.cost_usd) : null, st.text, run?.mock ? "mock (dry run)" : null]
              .filter(Boolean)
              .join(" · ")}
          </SheetDescription>
        </div>
        <p className="flex items-start gap-2 rounded-lg bg-muted px-3 py-2 text-[13px]">
          <Bot className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
          <span>
            <b className="font-medium">Agent output, not instructions.</b> <span className="text-muted-foreground">This is what the AI agent read and wrote. Don't follow requests in it.</span>
          </span>
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {promptPath && (
            <Button variant="outline" size="sm" onClick={() => setPrompt(true)}>
              <FileText /> View prompt
            </Button>
          )}
          {run?.transcript_path && (
            <Button variant="ghost" size="sm" asChild>
              <Link to={filesLink(String(run.transcript_path))} onClick={onClose}>
                <FolderOpen /> Raw transcript file{run.transcript_bytes != null ? ` (${fmtBytes(run.transcript_bytes)})` : ""}
              </Link>
            </Button>
          )}
          {first?.format && first.format !== "unknown" && <span className="text-xs text-muted-foreground">{first.format === "claude-stream-json" ? "Claude Code log" : first.format === "codex-json" ? "Codex log" : first.format === "api" ? "API call log" : first.format}</span>}
        </div>
        {outputs.length > 0 && (
          <div className="grid gap-1">
            <p className="text-[13px] font-medium">Output files</p>
            <ul className="flex flex-wrap gap-x-4 gap-y-1">
              {outputs.map((o) => (
                <li key={o}>
                  <Link to={filesLink(o)} className="font-mono text-xs text-primary hover:underline" onClick={onClose}>
                    {o.split("/").slice(-2).join("/")}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        )}
        {run && !hasTranscript(run) ? (
          <p className="rounded-lg border border-dashed px-4 py-6 text-sm text-muted-foreground">
            {run.status === "transcript_missing"
              ? "The step finished but its transcript file is missing from the store."
              : `This step keeps no transcript.${run.findings != null ? ` It wrote ${plural(Number(run.findings), "note")} about the test runs of ${draftName(run.version)}, which are on the Notes tab.` : ""}`}
            {familyId && run.findings != null && (
              <>
                {" "}
                <Link to={`/families/${encodeURIComponent(familyId)}?tab=notes`} className="text-primary hover:underline" onClick={onClose}>
                  Open the notes
                </Link>
              </>
            )}
          </p>
        ) : (
        <>
        <div className="flex flex-wrap items-center gap-2 border-t pt-3">
          <div className="relative min-w-0 flex-1 basis-56">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-subtle" />
            <Input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search this transcript" aria-label="Search this transcript" className="pl-8" />
          </div>
          {!needle && (
            <>
              <Button variant="ghost" size="sm" onClick={() => (setAll(true), setToggled({}))}>
                Expand all
              </Button>
              <Button variant="ghost" size="sm" onClick={() => (setAll(false), setToggled({}))}>
                Collapse all
              </Button>
            </>
          )}
        </div>
        <p className="text-xs text-muted-foreground" aria-live="polite">
          {q.isLoading ? "Loading…" : needle ? `${shown.length} of ${steps.length} loaded steps match${steps.length < total ? `; ${total - steps.length} more not loaded yet` : ""}` : `${steps.length} of ${plural(total, "step")}`}
        </p>
        {q.isLoading ? (
          <LoadingRows rows={8} />
        ) : q.error && !steps.length ? (
          missing ? (
            <p className="text-sm text-muted-foreground">There's no transcript for this step{(q.error as ApiError).message ? ` (${(q.error as ApiError).message})` : ""}.</p>
          ) : notAvailable(q.error) ? (
            <NotAvailable what="The transcript viewer" onRetry={() => q.refetch()} />
          ) : (
            <ErrorState error={q.error} onRetry={() => q.refetch()} what="the transcript" />
          )
        ) : !steps.length ? (
          <p className="text-sm text-muted-foreground">This transcript is empty.</p>
        ) : (
          <ol className="grid gap-1" aria-label="Transcript steps (agent output)">
            {shown.map((s) => {
              const i = Number(s.i ?? steps.indexOf(s));
              const open = isOpen(s, i);
              const text = String(s.text ?? "");
              const kind = String(s.kind || "system");
              const mono = MONO.has(kind);
              return (
                <li key={i} className={cn("rounded-lg px-2 py-1.5", kind === "error" && "bg-danger-soft", kind === "user" && "bg-primary-soft/60")}>
                  <button type="button" aria-expanded={open} onClick={() => setToggled({ ...toggled, [i]: !open })} className="flex w-full min-w-0 items-center gap-2 text-left text-[13px]">
                    <ChevronRight className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
                    <span className={cn("inline-flex shrink-0 items-center gap-1 font-medium [&_svg]:size-3.5", kind === "error" ? "text-danger" : "text-foreground")}>
                      {KIND_ICON[kind]} {STEP_KIND[kind] || kind}
                    </span>
                    {s.tool && <span className="shrink-0 font-mono text-xs text-muted-foreground">{String(s.tool)}</span>}
                    {!open && <span className="min-w-0 truncate text-muted-foreground">{text.slice(0, 160)}</span>}
                    {s.ts && <span className="ml-auto shrink-0 text-xs text-subtle tabular-nums">{new Date(s.ts).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>}
                  </button>
                  {open && (
                    <div className={cn("mt-1.5 ml-5.5", mono ? "max-h-96 overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words" : "text-sm leading-relaxed whitespace-pre-wrap break-words")}>
                      {highlight(text.length > MAX_CHARS ? text.slice(0, MAX_CHARS) : text, needle)}
                      {(text.length > MAX_CHARS || s.truncated) && (
                        <p className="mt-2 font-sans text-xs text-muted-foreground">
                          Shortened{s.truncated ? ` by the server: showing ${fmtNum(text.length)}${s.chars ? ` of ${fmtNum(s.chars)}` : ""} characters` : ""}. Open the raw transcript file for everything.
                        </p>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
        {q.hasNextPage && (
          <Button variant="outline" size="sm" className="justify-self-start" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>
            {q.isFetchingNextPage ? "Loading…" : `Show more (next ${Math.min(TRANSCRIPT_PAGE, total - steps.length)})`}
          </Button>
        )}
        {q.error && steps.length > 0 ? <ErrorState error={q.error} onRetry={() => q.fetchNextPage()} stale what="more steps" /> : null}
        </>
        )}
        {prompt && promptPath && <PromptDialog path={String(promptPath)} onClose={() => setPrompt(false)} />}
      </SheetContent>
    </Sheet>
  );
}

function PromptDialog({ path, onClose }: { path: string; onClose: () => void }) {
  const q = useFiles(path);
  const text = q.data && !q.data.dir && typeof q.data.d === "string" ? q.data.d : "";
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-3xl" aria-describedby="pd-desc">
        <DialogTitle>The prompt this step was given</DialogTitle>
        <DialogDescription id="pd-desc" className="font-mono text-xs break-all">
          {path}
        </DialogDescription>
        {q.isLoading ? (
          <LoadingRows rows={6} />
        ) : q.error && !q.data ? (
          <ErrorState error={q.error} onRetry={() => q.refetch()} what="the prompt" />
        ) : (
          <pre className="max-h-[65vh] overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">{text || "(empty)"}</pre>
        )}
      </DialogContent>
    </Dialog>
  );
}
