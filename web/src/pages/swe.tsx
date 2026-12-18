import { FormEvent, useState } from "react";
import { Boxes, Hand, LoaderCircle, Plus } from "lucide-react";
import { api, parseJson, plural, relTime, Row } from "@/lib/api";
import { useNow } from "@/lib/live";
import { act, keys, useSwePicks, useSweRuns } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input } from "@/components/ui/basic";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/common";

type Tone = "success" | "outline" | "neutral" | "primary" | "warning" | "danger";

// The dashboard login is shared, so a pick is recorded under the name typed here (kept in this browser only).
const PICKER_KEY = "swe.picker";
function loadPicker(): string {
  try {
    return localStorage.getItem(PICKER_KEY) || "";
  } catch {
    return "";
  }
}
function savePicker(v: string) {
  try {
    localStorage.setItem(PICKER_KEY, v);
  } catch {
    /* private window: the name just isn't remembered */
  }
}

// The last event type a build reached -> a short label + tone.
const STAGE_TONE: Record<string, { label: string; tone: Tone }> = {
  "swe.requested": { label: "Requested", tone: "neutral" },
  "swe.build.started": { label: "Building", tone: "primary" },
  "swe.build.stage": { label: "Building", tone: "primary" },
  "swe.build.held": { label: "Media hold", tone: "warning" },
  "swe.build.failed": { label: "Failed", tone: "danger" },
};

type Build = {
  family: string;
  pr: string;
  latest: string;
  ts: any;
  stage: string;
  hold?: string;
  error?: string;
  done: string[];
  manifest?: Row;
};

// Group the flat event feed by family_id into one row per build (most recent first).
function groupBuilds(rows: Row[]): Build[] {
  const byFam = new Map<string, Build>();
  for (const r of rows) {
    const fam = String(r.family_id || "—");
    const p = parseJson(r.payload) || {};
    const prev = byFam.get(fam);
    // rows arrive newest-first; the first one we see for a family is its latest state
    if (!prev) {
      byFam.set(fam, {
        family: fam,
        pr: String(p.pr || ""),
        latest: String(r.type || ""),
        ts: r.ts,
        stage: String(p.stage || ""),
        hold: p.hold,
        error: p.error,
        done: Array.isArray(p.done) ? p.done : [],
        manifest: p.manifest,
      });
    } else if (!prev.pr && p.pr) {
      prev.pr = String(p.pr);
    }
  }
  return [...byFam.values()];
}

export default function Swe() {
  const q = useSweRuns();
  const now = useNow(20000);
  const rows: Row[] = q.data || [];
  const builds = groupBuilds(rows);

  return (
    <div>
      <PageHeader
        title="SWE builds"
        description="Start a swe_multimodal build from a merged pull request. The pipeline vendors the repo, splits the fix, computes the fail-to-pass / pass-to-pass tests, runs the checks, and drafts the facts — then holds for you to capture the media and rewrite the instruction."
        actions={<NewBuild />}
      />
      <Picks now={now} />
      {q.isLoading ? (
        <LoadingRows />
      ) : q.isError ? (
        <ErrorState error={q.error} />
      ) : builds.length === 0 ? (
        <EmptyState icon={<Boxes />} title="No swe builds yet">
          Start one from a pull request above.
        </EmptyState>
      ) : (
        <div className="grid gap-3">
          {builds.map((b) => (
            <BuildCard key={b.family} b={b} now={now} />
          ))}
        </div>
      )}
    </div>
  );
}

function BuildCard({ b, now }: { b: Build; now: number }) {
  const d = STAGE_TONE[b.latest] || { label: b.latest, tone: "neutral" as Tone };
  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between gap-2">
        <CardTitle className="truncate text-sm">
          {b.pr || b.family}
        </CardTitle>
        <Badge tone={d.tone}>{d.label}</Badge>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <span>{relTime(b.ts, now)}</span>
          {b.done.length > 0 && <span>{plural(b.done.length, "stage")} done: {b.done.join(" → ")}</span>}
          {b.manifest && (
            <span>
              {Number(b.manifest.f2p ?? 0)} fail→pass · {Number(b.manifest.p2p ?? 0)} pass→pass
            </span>
          )}
        </div>
        {b.latest === "swe.build.held" && (
          <p className="mt-2 text-amber-600 dark:text-amber-400">
            Waiting on media capture, then the instruction rewrite. Resume once the screenshot is in place.
          </p>
        )}
        {b.error && <p className="mt-2 text-destructive">{b.error}</p>}
      </CardContent>
    </Card>
  );
}

// Picked PRs / Helix ideas: who has each one and since when, so two people don't build the same one.
function Picks({ now }: { now: number }) {
  const q = useSwePicks();
  const marks: Row[] = (q.data?.marks as Row[]) || [];
  if (q.isError || marks.length === 0) return null;
  async function release(m: Row) {
    const mine = loadPicker().trim();
    const other = !mine || mine !== String(m.picked_by);
    if (other && !window.confirm(`Release ${m.key}? It is picked by ${m.picked_by}. This is logged.`)) return;
    await act(() => api.post("/api/swe/picks/release", { ref: m.key, picked_by: mine || undefined, force: other }), {
      loading: "Releasing…",
      success: "Released",
      invalidate: [keys.swe],
    });
  }
  return (
    <Card className="mb-3">
      <CardHeader className="flex-row items-center gap-2">
        <Hand className="size-4" />
        <CardTitle className="text-sm">Picked ({marks.length})</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-2 text-sm">
        {marks.map((m) => (
          <div key={String(m.key)} className="flex flex-wrap items-center justify-between gap-2">
            <span className="min-w-0 truncate">
              <span className="font-medium">{String(m.key)}</span>{" "}
              <span className="text-muted-foreground">
                picked by {String(m.picked_by)} {relTime(m.picked_at, now)} via {String(m.source)}
                {m.task?.title ? ` · ${String(m.task.title).slice(0, 80)}` : ""}
              </span>
            </span>
            <Button variant="outline" size="sm" onClick={() => release(m)}>
              Release
            </Button>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

function NewBuild() {
  const [pr, setPr] = useState("");
  const [picker, setPicker] = useState(loadPicker);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!pr.trim() || busy) return;
    setBusy(true);
    savePicker(picker.trim());
    const r = await act(() => api.post("/api/swe/build", { pr: pr.trim(), picked_by: picker.trim() || undefined }), {
      loading: "Starting the build…",
      success: "Build started",
      invalidate: [keys.swe],
    });
    setBusy(false);
    if (r.ok) setPr("");
  }

  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
      <Field label="Your name" className="w-[10rem]">
        <Input value={picker} onChange={(e) => setPicker(e.target.value)} placeholder="who picks it" disabled={busy} maxLength={80} />
      </Field>
      <Field label="Pull request" className="min-w-[18rem]">
        <Input value={pr} onChange={(e) => setPr(e.target.value)} placeholder="owner/repo#123 or a PR URL" disabled={busy} />
      </Field>
      <Button type="submit" disabled={busy || !pr.trim()}>
        {busy ? <LoaderCircle className="size-4 animate-spin" /> : <Plus className="size-4" />}
        Build
      </Button>
    </form>
  );
}
