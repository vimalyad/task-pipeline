import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { StickyNote } from "lucide-react";
import { Row } from "@/lib/api";
import { categoryLabel, SOURCE, humanize } from "@/lib/glossary";
import { useFamilies, useFindings } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Card, Input } from "@/components/ui/basic";
import { Select } from "@/components/ui/overlay";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/common";
import { NoteItem } from "./family-parts";

const PAGE = 100;

export default function Notes() {
  const q = useFindings();
  const { data: fams } = useFamilies();
  const [params, setParams] = useSearchParams();
  const cat = params.get("category") || "all";
  const fam = params.get("family") || "all";
  const src = params.get("source") || "all";
  const text = params.get("q") || "";
  const [limit, setLimit] = useState(PAGE);
  const set = (k: string, v: string) => {
    const p = new URLSearchParams(params);
    if (v && v !== "all") p.set(k, v);
    else p.delete(k);
    setParams(p, { replace: true });
    setLimit(PAGE);
  };
  const rows: Row[] = q.data || [];
  const names = useMemo(() => new Map((fams || []).map((f) => [f.id, f.name || f.id])), [fams]);
  const tally = (key: string) => {
    const m = new Map<string, number>();
    for (const r of rows) m.set(String(r[key] ?? ""), (m.get(String(r[key] ?? "")) || 0) + 1);
    return [...m.entries()].filter(([k]) => k).sort((a, b) => b[1] - a[1]);
  };
  const filtered = useMemo(() => {
    const needle = text.toLowerCase();
    return rows.filter(
      (r) =>
        (cat === "all" || r.category === cat) &&
        (fam === "all" || r.family_id === fam) &&
        (src === "all" || r.source === src) &&
        (!needle || String(r.summary || "").toLowerCase().includes(needle)),
    );
  }, [rows, cat, fam, src, text]);
  const any = cat !== "all" || fam !== "all" || src !== "all" || !!text;

  return (
    <div>
      <PageHeader title="Notes from test runs" description="After each model attempt, a short note says what happened: what worked, what went wrong, and anything suspicious." />
      <div className="mb-4 flex flex-wrap gap-2" role="search">
        <Input type="search" placeholder="Search notes" value={text} onChange={(e) => set("q", e.target.value)} aria-label="Search notes" className="w-full sm:w-64" />
        <Select value={cat} onValueChange={(v) => set("category", v)} label="Kind" className="w-full sm:w-56" options={[{ value: "all", label: "All kinds" }, ...tally("category").map(([k, n]) => ({ value: k, label: `${categoryLabel(k)} (${n})` }))]} />
        <Select value={fam} onValueChange={(v) => set("family", v)} label="Task" className="w-full sm:w-64" options={[{ value: "all", label: "All tasks" }, ...tally("family_id").map(([k, n]) => ({ value: k, label: `${names.get(k) || k} (${n})` }))]} />
        <Select value={src} onValueChange={(v) => set("source", v)} label="Written by" className="w-full sm:w-48" options={[{ value: "all", label: "Anyone" }, ...tally("source").map(([k, n]) => ({ value: k, label: `${SOURCE[k] || humanize(k)} (${n})` }))]} />
        {any && (
          <Button variant="ghost" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
            Clear filters
          </Button>
        )}
      </div>
      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale={!!q.data} what="notes" /> : null}
      {q.isLoading ? (
        <LoadingRows rows={8} />
      ) : !filtered.length ? (
        <EmptyState title={rows.length ? "No notes match these filters" : "No notes yet"} icon={<StickyNote />}>
          {rows.length ? "Try clearing a filter." : "Notes appear once tasks start running model tests."}
        </EmptyState>
      ) : (
        <>
          <p className="mb-2 text-[13px] text-muted-foreground">
            {filtered.length} of {rows.length}
          </p>
          <Card>
            <ul className="divide-y px-5">
              {filtered.slice(0, limit).map((x) => (
                <NoteItem key={x.id} x={x} showTask taskName={names.get(x.family_id)} />
              ))}
            </ul>
          </Card>
          {filtered.length > limit && (
            <div className="mt-4 flex justify-center">
              <Button variant="outline" onClick={() => setLimit(limit + PAGE)}>
                Show {Math.min(PAGE, filtered.length - limit)} more
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
