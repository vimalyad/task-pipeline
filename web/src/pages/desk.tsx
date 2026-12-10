// The desk: one list of everything only a person can do. Approval requests, platform actions the profile keeps for a
// person, steps a connector can't do yet and human-only texts are stored desk items; instruction gates, paused tasks,
// open review points and held SWE builds are read live from where they live and clear themselves once done there.
// Approving here only records the decision: the pipeline runs the action the next time it reaches that step.
import { ReactNode, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Check, ClipboardList, RotateCcw, X } from "lucide-react";
import { api, enc, familyLink, fmtTime, relTime, Row } from "@/lib/api";
import { useNow } from "@/lib/live";
import { act, keys, useDesk } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardContent, Input, Switch } from "@/components/ui/basic";
import { Select, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { ConfirmButton, Details, EmptyState, ErrorState, LoadingRows, PageHeader, SectionTitle } from "@/components/common";

const GROUPS: { key: string; title: string; hint: string }[] = [
  { key: "approve", title: "Approve before the pipeline acts", hint: "The pipeline does these itself once you approve that exact step. Approving only records your decision; nothing runs from this page." },
  { key: "instruction", title: "Write the instruction", hint: "These tasks wait for your instruction before their model tests." },
  { key: "human_only", title: "Only you can write these", hint: "Human-only files and fields. The pipeline never writes them into the task." },
  { key: "action", title: "Only you can do these", hint: "Platform steps the task's profile keeps for a person." },
  { key: "capability", title: "Do these by hand for now", hint: "The platform connector can't do these yet." },
  { key: "review_point", title: "Review points to answer", hint: "Open points from Micro1 reviews. Answer them on the task's Micro1 tab." },
  { key: "hold", title: "Paused tasks", hint: "These tasks stopped until you look at them. Continue or retry them on the task page." },
  { key: "swe_hold", title: "SWE builds waiting for you", hint: "Builds stopped at a step only a person does. Resume them from SWE builds once it's done." },
];
const groupInfo = (key: string) => GROUPS.find((g) => g.key === key) || { key, title: key.replace(/_/g, " "), hint: "" };

const STATUS_TABS = [
  { value: "open", label: "Waiting for you" },
  { value: "approved", label: "Approved" },
  { value: "done", label: "Done" },
  { value: "dismissed", label: "Dismissed" },
];
const STATUS_WORD: Record<string, string> = { open: "Waiting", approved: "Approved", done: "Done", dismissed: "Dismissed" };
const INVALIDATE = [keys.desk];

function Source({ it }: { it: Row }) {
  const l: Row = it.link || {};
  if (l.page === "family" && l.id)
    return (
      <Link to={familyLink(String(l.id), l.tab)} className="text-primary hover:underline">
        {it.family_name || l.id}
      </Link>
    );
  if (l.page === "swe")
    return (
      <Link to="/swe" className="text-primary hover:underline">
        SWE build {String(l.id || "")}
      </Link>
    );
  if (l.page === "platform") return <span>Platform: {String(l.id || "")}</span>;
  return <span>{String(it.source || "")}</span>;
}

/** Where a live (derived) item is done; the desk only points there. */
function GoThere({ it }: { it: Row }) {
  const fid = String(it.family_id || "");
  const to =
    it.resolve_with === "instruction" ? familyLink(fid, "instruction") : it.resolve_with === "micro1" ? familyLink(fid, "micro1") : it.resolve_with === "swe" ? "/swe" : familyLink(fid);
  const label =
    it.resolve_with === "instruction" ? "Write the instruction" : it.resolve_with === "micro1" ? "Open the Micro1 tab" : it.resolve_with === "swe" ? "Open SWE builds" : "Open the task";
  return (
    <Button size="sm" variant="outline" asChild>
      <Link to={to}>{label}</Link>
    </Button>
  );
}

function resolve(it: Row, status: string, note: string, done: string) {
  return act(() => api.post(`/api/desk/${enc(String(it.id))}/resolve`, note.trim() ? { status, note: note.trim() } : { status }), {
    loading: "Saving…",
    success: done,
    invalidate: INVALIDATE,
  });
}

function Actions({ it }: { it: Row }) {
  const [note, setNote] = useState("");
  if (it.derived) return <GoThere it={it} />;
  const approval = String(it.kind || "").startsWith("approve:");
  const what = String(it.kind || "").split(":").slice(1).join(":").replace(/_/g, " ");
  const noteField = (placeholder: string) => (
    <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={placeholder} aria-label="Note" maxLength={2000} />
  );
  if (it.status === "done" || it.status === "dismissed")
    return (
      <Button size="sm" variant="ghost" onClick={() => resolve(it, "open", "", "Reopened: it's waiting for you again")}>
        <RotateCcw /> Reopen
      </Button>
    );
  return (
    <div className="flex flex-wrap gap-2">
      {approval && it.status === "open" && (
        <ConfirmButton
          size="sm"
          variant="default"
          title={`Approve ${what}?`}
          confirmLabel="Approve"
          body={
            <div className="grid gap-2">
              <p>
                This records your approval for <span className="font-mono text-xs break-all">{String(it.target)}</span>. Nothing runs now: the pipeline does the {what} itself the next
                time it reaches that step, then marks this done.
              </p>
              {noteField("Note (optional)")}
            </div>
          }
          onConfirm={() => resolve(it, "approved", note, "Approved. The pipeline acts the next time it gets there.")}
        >
          <Check /> Approve
        </ConfirmButton>
      )}
      <Button size="sm" variant="outline" onClick={() => resolve(it, "done", "", "Marked done")}>
        Mark done
      </Button>
      <ConfirmButton
        size="sm"
        variant="ghost"
        title={it.status === "approved" ? "Withdraw this approval?" : "Dismiss this item?"}
        confirmLabel={it.status === "approved" ? "Withdraw" : "Dismiss"}
        body={
          <div className="grid gap-2">
            <p>
              {it.status === "approved"
                ? "The pipeline won't do this step. If it asks again later, the request stays dismissed until you reopen it."
                : approval
                  ? "The pipeline won't do this step. You can reopen it from the Dismissed tab."
                  : "It leaves your desk. You can reopen it from the Dismissed tab."}
            </p>
            {noteField("Reason (optional)")}
          </div>
        }
        onConfirm={() => resolve(it, "dismissed", note, it.status === "approved" ? "Approval withdrawn" : "Dismissed")}
      >
        <X /> {it.status === "approved" ? "Withdraw approval" : "Dismiss"}
      </ConfirmButton>
    </div>
  );
}

function DeskRow({ it, now }: { it: Row; now: number }) {
  const details: Row = it.details && typeof it.details === "object" ? it.details : {};
  const history: Row[] = Array.isArray(it.history) ? it.history : [];
  return (
    <li className="grid gap-2 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 font-medium wrap-anywhere">{String(it.title || it.kind)}</span>
        {it.status !== "open" && <Badge tone={it.status === "approved" ? "primary" : it.status === "done" ? "success" : "neutral"}>{STATUS_WORD[it.status] || it.status}</Badge>}
        {it.dryrun && <Badge tone="outline">Dry run</Badge>}
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted-foreground">
        <Source it={it} />
        {it.target && it.target !== it.family_id && (
          <>
            <span aria-hidden="true">·</span>
            <span className="max-w-full truncate font-mono text-xs sm:max-w-md" title={String(it.target)}>
              {String(it.target)}
            </span>
          </>
        )}
        {it.created_at && (
          <>
            <span aria-hidden="true">·</span>
            <time dateTime={String(it.created_at)} title={fmtTime(it.created_at)}>
              {relTime(it.created_at, now)}
            </time>
          </>
        )}
        {it.actor && it.status !== "open" && <span>· by {String(it.actor)}</span>}
      </div>
      {it.evidence && <p className="text-[13px] text-foreground/90 wrap-anywhere">{String(it.evidence)}</p>}
      {it.note && it.status !== "open" && <p className="text-[13px] text-muted-foreground wrap-anywhere">Note: {String(it.note)}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <Actions it={it} />
        {it.derived && <span className="text-[13px] text-muted-foreground">Clears by itself once it's done there.</span>}
      </div>
      {(Object.keys(details).length > 0 || history.length > 0) && (
        <Details>
          <div className="grid gap-3 text-[13px]">
            {history.length > 0 && (
              <ul className="grid gap-1">
                {history.map((h, i) => (
                  <li key={i} className="text-muted-foreground">
                    {fmtTime(h.at)} · {STATUS_WORD[String(h.status)] || String(h.status)}
                    {h.actor ? ` · ${h.actor}` : ""}
                    {h.note ? ` · ${h.note}` : ""}
                  </li>
                ))}
              </ul>
            )}
            {Object.keys(details).length > 0 && <pre className="max-h-64 overflow-auto rounded-md bg-muted p-3 text-xs">{JSON.stringify(details, null, 2)}</pre>}
          </div>
        </Details>
      )}
    </li>
  );
}

function Groups({ items, now, empty }: { items: Row[]; now: number; empty: ReactNode }) {
  if (!items.length) return <>{empty}</>;
  const order = [...GROUPS.map((g) => g.key), ...new Set(items.map((i) => String(i.group)).filter((g) => !GROUPS.some((x) => x.key === g)))];
  return (
    <div className="grid gap-8">
      {order.map((g) => {
        const rows = items.filter((i) => String(i.group) === g);
        if (!rows.length) return null;
        const info = groupInfo(g);
        return (
          <section key={g} aria-label={info.title}>
            <SectionTitle count={rows.length}>{info.title}</SectionTitle>
            {info.hint && <p className="-mt-2 mb-3 text-[13px] text-muted-foreground">{info.hint}</p>}
            <Card>
              <CardContent className="py-0">
                <ul className="divide-y">
                  {rows.map((it) => (
                    <DeskRow key={String(it.id)} it={it} now={now} />
                  ))}
                </ul>
              </CardContent>
            </Card>
          </section>
        );
      })}
    </div>
  );
}

export default function Desk() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("status") || "open";
  const dry = params.get("dry") === "1";
  const [text, setText] = useState("");
  const [group, setGroup] = useState("all");
  const q = useDesk(dry);
  const now = useNow(30_000);
  const all: Row[] = Array.isArray(q.data?.items) ? q.data!.items : [];
  const count = (s: string) => all.filter((i) => i.status === s).length;
  const set = (k: string, v: string | null) => {
    const p = new URLSearchParams(params);
    if (v == null) p.delete(k);
    else p.set(k, v);
    setParams(p, { replace: true });
  };
  const inTab = useMemo(() => all.filter((i) => i.status === tab), [all, tab]);
  const shown = useMemo(() => {
    const n = text.trim().toLowerCase();
    return inTab.filter(
      (i) => (group === "all" || i.group === group) && (!n || `${i.title} ${i.evidence} ${i.target} ${i.family_name || ""} ${i.family_id || ""} ${i.kind}`.toLowerCase().includes(n)),
    );
  }, [inTab, text, group]);
  const groupsHere = [...new Set(inTab.map((i) => String(i.group)))];

  return (
    <div>
      <PageHeader
        title="Desk"
        description="Everything only you can do, in one place: approvals the pipeline is waiting for, platform steps kept for a person, human-only texts, instructions to write, paused tasks and open review points. Approving only records your decision; the pipeline acts the next time it reaches that step."
      />
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale={!!q.data} what="the desk" /> : null}
      <Tabs value={tab} onValueChange={(v) => set("status", v === "open" ? null : v)}>
        <TabsList aria-label="Desk lists">
          {STATUS_TABS.map((t) => (
            <TabsTrigger key={t.value} value={t.value}>
              {t.label} {count(t.value) ? <span className="tabular-nums text-subtle">{count(t.value)}</span> : null}
            </TabsTrigger>
          ))}
        </TabsList>
        <div className="mt-4 mb-6 flex flex-wrap items-center gap-2" role="search">
          <Input type="search" placeholder="Search the desk" value={text} onChange={(e) => setText(e.target.value)} aria-label="Search the desk" className="w-full sm:w-64" />
          <Select
            value={groupsHere.includes(group) ? group : "all"}
            onValueChange={setGroup}
            label="Kind of work"
            className="w-full sm:w-64"
            options={[{ value: "all", label: "All kinds of work" }, ...groupsHere.map((g) => ({ value: g, label: `${groupInfo(g).title} (${inTab.filter((i) => i.group === g).length})` }))]}
          />
          <label className="flex items-center gap-2 text-[13px] text-muted-foreground sm:ml-auto">
            <Switch checked={dry} onCheckedChange={(v) => set("dry", v ? "1" : null)} />
            Show dry-run tasks
          </label>
        </div>
        {STATUS_TABS.map((t) => (
          <TabsContent key={t.value} value={t.value}>
            {q.isLoading ? (
              <LoadingRows rows={6} />
            ) : (
              <Groups
                items={tab === t.value ? shown : []}
                now={now}
                empty={
                  <EmptyState title={inTab.length ? "Nothing matches" : t.value === "open" ? "Nothing is waiting for you" : `Nothing ${STATUS_WORD[t.value].toLowerCase()} yet`} icon={<ClipboardList />}>
                    {!inTab.length && t.value === "open"
                      ? "Approval requests, human-only work, instructions to write, paused tasks and open review points appear here as the pipeline reaches them."
                      : null}
                  </EmptyState>
                }
              />
            )}
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}
