import { FormEvent, useState } from "react";
import { Boxes, LoaderCircle, Plus } from "lucide-react";
import { api, parseJson, plural, relTime, Row } from "@/lib/api";
import { useNow } from "@/lib/live";
import { act, keys, useSweRuns } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, CardHeader, CardTitle, Field, Input } from "@/components/ui/basic";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/common";

type Tone = "success" | "outline" | "neutral" | "primary" | "warning" | "danger";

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

function NewBuild() {
  const [pr, setPr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!pr.trim() || busy) return;
    setBusy(true);
    const r = await act(() => api.post("/api/swe/build", { pr: pr.trim() }), {
      loading: "Starting the build…",
      success: "Build started",
      invalidate: [keys.swe],
    });
    setBusy(false);
    if (r.ok) setPr("");
  }

  return (
    <form onSubmit={submit} className="flex items-end gap-2">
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
