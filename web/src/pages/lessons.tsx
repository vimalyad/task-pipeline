// Lessons (lessons build, 2026-12-01): rules the pipeline proposes from review findings. Nothing reaches the agents until a
// person approves it here. Approved lessons go into the design / build / repair / revise / instruction prompts and the QC checklist.
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Check, GraduationCap, Pencil, Repeat, Scale, X } from "lucide-react";
import { api, enc, familyLink, fmtTime, Row } from "@/lib/api";
import { humanize } from "@/lib/glossary";
import { act, keys, useLessonCalibration, useLessonRepeats, useLessons } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Textarea } from "@/components/ui/basic";
import { Select, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { ConfirmButton, Details, EmptyState, ErrorState, LoadingRows, PageHeader, Stat, TierBadge } from "@/components/common";

const TAX_LABEL: Record<string, string> = {
  realism: "Realism",
  data_licence: "Data and licence",
  instruction_clarity: "Instruction clarity",
  leakage: "Leakage",
  verifier: "Verifier",
  scope_fairness: "Scope and fairness",
  difficulty_calibration: "Difficulty calibration",
  packaging: "Packaging",
  other: "Other",
};
const taxLabel = (t: string) => TAX_LABEL[t] || humanize(t);
const INVALIDATE = [keys.lessons, keys.lessonRepeats];

function Sources({ items }: { items: Row[] }) {
  if (!items?.length) return null;
  return (
    <Details label={`Where it came from (${items.length})`}>
      <ul className="grid gap-2 text-[13px]">
        {items.slice(0, 40).map((s, i) => (
          <li key={i} className="grid gap-0.5">
            <span className="flex flex-wrap items-center gap-2 text-muted-foreground">
              <Badge tone="outline">{humanize(String(s.kind || "source").replace(/[:_]/g, " "))}</Badge>
              {s.family_id && (
                <Link to={familyLink(String(s.family_id))} className="text-primary hover:underline">
                  {String(s.family_id)}
                  {s.version ? ` · Draft ${s.version}` : ""}
                </Link>
              )}
              {s.link && String(s.link).startsWith("/families/") ? null : s.link ? <span className="font-mono text-xs break-all">{String(s.link)}</span> : null}
            </span>
            <span className="text-foreground/90">{String(s.text || "")}</span>
          </li>
        ))}
      </ul>
    </Details>
  );
}

function LessonCard({ l, taxonomy }: { l: Row; taxonomy: string[] }) {
  const [editing, setEditing] = useState(false);
  const [rule, setRule] = useState(String(l.rule || ""));
  const [example, setExample] = useState(String(l.example || ""));
  const [tax, setTax] = useState(String(l.taxonomy || "other"));
  const [reason, setReason] = useState("");
  const proposed = l.status === "proposed";
  const changed = rule.trim() !== String(l.rule || "") || example.trim() !== String(l.example || "") || tax !== String(l.taxonomy || "");
  const body = () => ({ ...(changed ? { rule: rule.trim(), example: example.trim(), taxonomy: tax } : {}) });
  const approve = () =>
    act(() => api.post(`/api/lessons/${enc(l.id)}/approve`, body()), {
      loading: "Approving…",
      success: "Approved: agents and the quality review use it from their next run",
      invalidate: INVALIDATE,
    }).then((r) => r.ok && setEditing(false));
  const save = () =>
    act(() => api.put(`/api/lessons/${enc(l.id)}`, { rule: rule.trim(), example: example.trim(), taxonomy: tax }), {
      loading: "Saving…",
      success: "Saved",
      invalidate: INVALIDATE,
    }).then((r) => r.ok && setEditing(false));
  return (
    <li className="grid gap-2 py-4">
      <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
        <Badge tone={l.status === "approved" ? "success" : l.status === "rejected" ? "neutral" : "primary"}>{humanize(String(l.status))}</Badge>
        <Badge tone="outline">{taxLabel(String(l.taxonomy))}</Badge>
        <span className="font-mono text-xs">{l.id}</span>
        {Number(l.repeat_count) > 0 && (
          <Badge tone="danger">
            <Repeat /> repeated {l.repeat_count}×
          </Badge>
        )}
        {Number(l.merged_count) > 0 && <span>merged from {Number(l.merged_count) + 1} reviews</span>}
        {l.origin && <span>· {l.origin === "seed" ? "from earlier material" : l.origin === "auto" ? "from a recent review" : String(l.origin)}</span>}
        <span className="ml-auto">{fmtTime(l.created_at)}</span>
      </div>
      {editing ? (
        <div className="grid gap-2">
          <Textarea value={rule} onChange={(e) => setRule(e.target.value)} rows={2} aria-label="Rule" />
          <Textarea value={example} onChange={(e) => setExample(e.target.value)} rows={2} aria-label="Example" placeholder="Example (optional)" />
          <Select value={tax} onValueChange={setTax} label="Kind" className="w-full sm:w-64" options={taxonomy.map((t) => ({ value: t, label: taxLabel(t) }))} />
        </div>
      ) : (
        <>
          <p className="text-[15px] font-medium">{String(l.rule)}</p>
          {l.example && <p className="text-[13px] text-muted-foreground">Example: {String(l.example)}</p>}
          {l.status === "rejected" && l.reason && <p className="text-[13px] text-muted-foreground">Rejected: {String(l.reason)}</p>}
        </>
      )}
      <Sources items={Array.isArray(l.sources) ? l.sources : []} />
      {l.status !== "rejected" && (
        <div className="flex flex-wrap gap-2">
          {proposed && (
            <Button size="sm" onClick={approve} disabled={editing && !rule.trim()}>
              <Check /> {editing && changed ? "Save and approve" : "Approve"}
            </Button>
          )}
          {editing ? (
            <>
              {!proposed && (
                <Button size="sm" onClick={save} disabled={!rule.trim() || !changed}>
                  Save
                </Button>
              )}
              {proposed && changed && (
                <Button size="sm" variant="outline" onClick={save} disabled={!rule.trim()}>
                  Save without approving
                </Button>
              )}
              <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                Cancel
              </Button>
            </>
          ) : (
            <Button size="sm" variant="outline" onClick={() => setEditing(true)}>
              <Pencil /> Edit
            </Button>
          )}
          <ConfirmButton
            size="sm"
            variant="ghost"
            destructive
            title={proposed ? "Reject this lesson?" : "Retire this lesson?"}
            confirmLabel={proposed ? "Reject" : "Retire"}
            body={
              <div className="grid gap-2">
                <p>{proposed ? "It will not be used. It stays on the Rejected tab." : "Agents and the quality review stop using it from their next run."}</p>
                <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (optional)" aria-label="Reason" />
              </div>
            }
            onConfirm={() =>
              act(() => api.post(`/api/lessons/${enc(l.id)}/reject`, reason.trim() ? { reason: reason.trim() } : {}), {
                loading: "Rejecting…",
                success: proposed ? "Rejected" : "Retired",
                invalidate: INVALIDATE,
              })
            }
          >
            <X /> {proposed ? "Reject" : "Retire"}
          </ConfirmButton>
        </div>
      )}
    </li>
  );
}

function LessonList({ rows, taxonomy, status }: { rows: Row[]; taxonomy: string[]; status: string }) {
  const [text, setText] = useState("");
  const [tax, setTax] = useState("all");
  const shown = useMemo(() => {
    const n = text.toLowerCase();
    return rows.filter((l) => l.status === status && (tax === "all" || l.taxonomy === tax) && (!n || `${l.rule} ${l.example} ${l.id}`.toLowerCase().includes(n)));
  }, [rows, text, tax, status]);
  const all = rows.filter((l) => l.status === status);
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap gap-2" role="search">
        <Input type="search" placeholder="Search lessons" value={text} onChange={(e) => setText(e.target.value)} aria-label="Search lessons" className="w-full sm:w-64" />
        <Select
          value={tax}
          onValueChange={setTax}
          label="Kind"
          className="w-full sm:w-56"
          options={[{ value: "all", label: "All kinds" }, ...taxonomy.map((t) => ({ value: t, label: `${taxLabel(t)} (${all.filter((l) => l.taxonomy === t).length})` }))]}
        />
      </div>
      {!shown.length ? (
        <EmptyState title={all.length ? "No lessons match" : status === "proposed" ? "Nothing waiting for you" : `No ${status} lessons`} icon={<GraduationCap />}>
          {status === "proposed" && !all.length ? "New lessons appear here after a quality review holds a draft, Micro1 review points arrive, or a task finishes." : null}
        </EmptyState>
      ) : (
        <Card>
          <CardContent className="py-0">
            <ul className="divide-y">
              {shown.map((l) => (
                <LessonCard key={l.id} l={l} taxonomy={taxonomy} />
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function Repeats() {
  const q = useLessonRepeats();
  const rows: Row[] = q.data?.repeats || [];
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} what="repeated mistakes" />;
  if (q.isLoading) return <LoadingRows rows={4} />;
  if (!rows.length)
    return (
      <EmptyState title="No repeated mistakes" icon={<Repeat />}>
        A repeat is recorded when the quality review says a draft breaks an approved lesson, or a new review finding matches one.
      </EmptyState>
    );
  return (
    <Card>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>When</TableHead>
            <TableHead>Lesson</TableHead>
            <TableHead>Task</TableHead>
            <TableHead>Found by</TableHead>
            <TableHead>Evidence</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((r) => (
            <TableRow key={r.event_id}>
              <TableCell className="whitespace-nowrap text-muted-foreground">{fmtTime(r.ts)}</TableCell>
              <TableCell className="max-w-md">
                <span className="font-mono text-xs text-muted-foreground">{r.lesson_id}</span> {String(r.rule || "")}
              </TableCell>
              <TableCell>
                {r.family_id ? (
                  <Link to={familyLink(String(r.family_id))} className="text-primary hover:underline">
                    {r.family_name || r.family_id}
                    {r.version ? ` · Draft ${r.version}` : ""}
                  </Link>
                ) : (
                  "—"
                )}
              </TableCell>
              <TableCell>{r.source === "qc" ? `Quality review${r.phase ? ` (${r.phase})` : ""}` : "New review finding"}</TableCell>
              <TableCell className="max-w-md text-[13px] text-muted-foreground">{String(r.evidence || "")}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Card>
  );
}

function Calibration() {
  const q = useLessonCalibration();
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} what="tier calibration" />;
  if (q.isLoading) return <LoadingRows rows={4} />;
  const s: Row = q.data?.summary || {};
  const rows: Row[] = q.data?.rows || [];
  const pct = (x: any) => (x == null ? "—" : `${Math.round(Number(x) * 100)}%`);
  return (
    <div className="grid gap-4">
      <p className="text-[13px] text-muted-foreground">
        Our pre-screen tier against the tier Micro1's runs give under the same rules, per submitted task. Over-rated means we thought a task was harder than Micro1 found it.
      </p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Compared" value={`${s.compared ?? 0} of ${s.submissions ?? 0}`} />
        <Stat label="Over-rated" value={pct(s.over_rate)} hint={`${s.over ?? 0} tasks`} />
        <Stat label="Under-rated" value={pct(s.under_rate)} hint={`${s.under ?? 0} tasks`} />
        <Stat label="Matched" value={String(s.match ?? 0)} />
      </div>
      {!rows.length ? (
        <EmptyState title="No Micro1 submissions yet" icon={<Scale />}>
          Record a submission and its run results on a task's Micro1 tab to compare tiers here.
        </EmptyState>
      ) : (
        <Card>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Task</TableHead>
                <TableHead>Attempt</TableHead>
                <TableHead>Our tier</TableHead>
                <TableHead>Micro1 tier</TableHead>
                <TableHead>Result</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((r, i) => (
                <TableRow key={i}>
                  <TableCell>
                    <Link to={familyLink(String(r.family_id), "micro1")} className="text-primary hover:underline">
                      {r.name || r.family_id}
                    </Link>
                    {r.version ? <span className="text-muted-foreground"> · Draft {r.version}</span> : null}
                  </TableCell>
                  <TableCell className="tabular-nums">
                    {r.attempt}
                    {r.realm_task_id ? <span className="text-muted-foreground"> · Realm {r.realm_task_id}</span> : null}
                  </TableCell>
                  <TableCell>{r.our_tier ? <TierBadge tier={r.our_tier} /> : "—"}</TableCell>
                  <TableCell>{r.realm_tier ? <TierBadge tier={r.realm_tier} /> : <span className="text-muted-foreground">not enough runs</span>}</TableCell>
                  <TableCell>
                    <Badge tone={r.comparison === "match" ? "success" : r.comparison === "over" ? "danger" : r.comparison === "under" ? "warning" : "neutral"}>
                      {r.comparison === "over" ? "Over-rated" : r.comparison === "under" ? "Under-rated" : r.comparison === "match" ? "Match" : "Incomplete"}
                    </Badge>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Card>
      )}
    </div>
  );
}

export default function Lessons() {
  const q = useLessons();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") || "proposed";
  const rows: Row[] = q.data?.lessons || [];
  const c: Row = q.data?.counts || {};
  const taxonomy: string[] = q.data?.taxonomy || Object.keys(TAX_LABEL);
  const setTab = (t: string) => {
    const p = new URLSearchParams(params);
    p.set("tab", t);
    setParams(p, { replace: true });
  };
  return (
    <div>
      <PageHeader
        title="Lessons"
        description="Rules learned from quality reviews, Micro1 reviews and finished tasks. The pipeline proposes them; nothing reaches the agents until you approve it. Approved lessons go into the design, build, repair, revise and instruction prompts and into the quality review's checklist."
      />
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale={!!q.data} what="lessons" /> : null}
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList aria-label="Lesson lists">
          <TabsTrigger value="proposed">Waiting for you {c.proposed ? <span className="tabular-nums text-subtle">{c.proposed}</span> : null}</TabsTrigger>
          <TabsTrigger value="approved">Approved {c.approved ? <span className="tabular-nums text-subtle">{c.approved}</span> : null}</TabsTrigger>
          <TabsTrigger value="rejected">Rejected</TabsTrigger>
          <TabsTrigger value="repeats">Repeated mistakes {c.repeats ? <span className="tabular-nums text-subtle">{c.repeats}</span> : null}</TabsTrigger>
          <TabsTrigger value="calibration">Tier calibration</TabsTrigger>
        </TabsList>
        {["proposed", "approved", "rejected"].map((s) => (
          <TabsContent key={s} value={s}>
            {q.isLoading ? <LoadingRows rows={6} /> : <LessonList rows={rows} taxonomy={taxonomy} status={s} />}
          </TabsContent>
        ))}
        <TabsContent value="repeats">
          <Repeats />
        </TabsContent>
        <TabsContent value="calibration">
          <Calibration />
        </TabsContent>
      </Tabs>
    </div>
  );
}
