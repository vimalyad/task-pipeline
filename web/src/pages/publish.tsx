// Publish: what the publisher is doing with each task, in three short lists. Data comes from the publisher's
// own pages under /publisher/ (same site, same sign-in).
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Download, PenLine } from "lucide-react";
import { api, familyLink, relTime, Row } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge, Card, Textarea, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/basic";
import { ConfirmButton, EmptyState, ErrorState, LoadingRows, PageHeader, SectionTitle } from "@/components/common";

type Tone = "neutral" | "success" | "warning" | "danger" | "outline";
const REALM = "https://realm.micro1.ai/ironwood-h/task-details/";

function Section({ title, count, hint, children }: { title: string; count: number; hint?: string; children: React.ReactNode }) {
  return (
    <section className="mb-8">
      <SectionTitle count={count}>{title}</SectionTitle>
      {hint && <p className="-mt-2 mb-3 text-sm text-muted-foreground">{hint}</p>}
      <Card>{children}</Card>
    </section>
  );
}

export default function Publish() {
  const qc = useQueryClient();
  const [fix, setFix] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const q = useQuery({ queryKey: ["publisher-overview"], queryFn: () => api.get("/publisher/api/overview") as Promise<Row>, refetchInterval: 30_000 });
  if (q.isLoading) return <LoadingRows rows={8} />;
  if (q.error || !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} what="the publisher status" />;
  const d = q.data;
  const tasks: Row[] = d.tasks || [];
  const reworks: Row[] = d.reworks || [];
  const writing: Row[] = d.instructions || [];
  const send = (id: string) => api.post("/publisher/api/send", { id }).then(() => qc.invalidateQueries({ queryKey: ["publisher-overview"] }));
  const decide = (id: string, decision: string, note = "") =>
    api.post("/publisher/api/approve", { id, decision, note }).then(() => qc.invalidateQueries({ queryKey: ["publisher-overview"] }));

  return (
    <>
      <PageHeader title="Publish" description="Where each task is on its way to Realm, the reworks reviewers sent back, and the instructions waiting for you."
        actions={
          <Button asChild size="sm" variant="outline">
            <a href="/publisher/realm-view" target="_blank" rel="noreferrer">
              Realm view
            </a>
          </Button>
        }
      />

      <Section title="Instructions for you to write" count={writing.length}>
        {writing.length === 0 ? (
          <EmptyState title="Nothing to write right now" className="border-0" />
        ) : (
          <Table>
            <TableBody>
              {writing.map((w) => (
                <TableRow key={String(w.id)}>
                  <TableCell className="font-medium">{String(w.name)}</TableCell>
                  <TableCell className="text-muted-foreground">{String(w.why)}</TableCell>
                  <TableCell className="text-right">
                    <Button asChild size="sm" variant="outline">
                      <a href={`/publisher/#${encodeURIComponent(String(w.id))}`} target="_blank" rel="noreferrer">
                        <PenLine /> Write
                      </a>
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>

      <Section title="Tasks from the pipeline" count={tasks.length}>
        {tasks.length === 0 ? (
          <EmptyState title="No tasks yet" className="border-0" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Task</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Updated</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {tasks.map((t) => (
                <TableRow key={String(t.id)}>
                  <TableCell>
                    <Link to={familyLink(String(t.id))} className="font-medium hover:underline">
                      {String(t.name)}
                    </Link>
                    {t.realm_task_id && (
                      <a href={REALM + t.realm_task_id + "/"} target="_blank" rel="noreferrer" className="ml-2 text-xs text-muted-foreground hover:underline">
                        Realm {String(t.realm_task_id)}
                      </a>
                    )}
                  </TableCell>
                  <TableCell>
                    <Badge tone={t.tone as Tone}>{String(t.status)}</Badge>
                    {t.detail && <span className="ml-2 text-xs text-muted-foreground">{String(t.detail)}</span>}
                  </TableCell>
                  <TableCell className="whitespace-nowrap text-muted-foreground">{relTime(t.updated)}</TableCell>
                  <TableCell className="text-right whitespace-nowrap">
                    {t.rationales && (
                      <Button asChild size="sm" variant={t.rationales.left ? "default" : "outline"}>
                        <a href={`/publisher/?runs=${encodeURIComponent(String(t.rationales.ref))}`} target="_blank" rel="noreferrer">
                          <PenLine /> {t.rationales.left ? `Write rationales (${t.rationales.left} left)` : "Rationales written"}
                        </a>
                      </Button>
                    )}
                    {t.can_send && (
                      <ConfirmButton size="sm" variant="default" title="Send this task to Realm?" body="It will be packaged, then wait for your instruction.md and your approval before anything is uploaded." confirmLabel="Send" onConfirm={() => send(String(t.id))}>
                        Send to Realm
                      </ConfirmButton>
                    )}
                    {t.package && (
                      <span className="inline-flex items-center gap-2">
                        <Button asChild size="sm" variant="outline">
                          <a href={`/publisher/api/package?id=${encodeURIComponent(String(t.id))}`}>
                            <Download /> Download
                          </a>
                        </Button>
                        <ConfirmButton size="sm" variant="default" title="Approve this package?" body="It will be uploaded to Realm, checked and run on the ladder." confirmLabel="Approve" onConfirm={() => decide(String(t.id), "approved")}>
                          Approve
                        </ConfirmButton>
                        <Button size="sm" variant="outline" onClick={() => setFix(fix === String(t.id) ? null : String(t.id))}>
                          Ask for a fix
                        </Button>
                        <ConfirmButton size="sm" variant="outline" title="Reject this package?" body="It will not be uploaded." destructive confirmLabel="Reject" onConfirm={() => decide(String(t.id), "rejected")}>
                          Reject
                        </ConfirmButton>
                      </span>
                    )}
                  </TableCell>
                </TableRow>
              )).flatMap((row, i) => {
                const t = tasks[i];
                return fix === String(t.id)
                  ? [
                      row,
                      <TableRow key={String(t.id) + "-fix"}>
                        <TableCell colSpan={4}>
                          <div className="grid gap-2 py-1">
                            <Textarea autoFocus value={note} onChange={(e) => setNote(e.target.value)} placeholder="What did you find? It will be fixed and the package will come back here for your approval." />
                            <div className="flex gap-2">
                              <Button size="sm" disabled={!note.trim()} onClick={() => decide(String(t.id), "changes", note).then(() => { setFix(null); setNote(""); })}>
                                Send back for a fix
                              </Button>
                              <Button size="sm" variant="outline" onClick={() => setFix(null)}>
                                Cancel
                              </Button>
                            </div>
                          </div>
                        </TableCell>
                      </TableRow>,
                    ]
                  : [row];
              })}
            </TableBody>
          </Table>
        )}
      </Section>

      <Section title="Reworks from reviewers" count={reworks.length} hint={d.scanned ? `Realm last checked ${relTime(d.scanned)}; checked every 2 hours.` : undefined}>
        {reworks.length === 0 ? (
          <EmptyState title="No reworks" className="border-0" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Task</TableHead>
                <TableHead>On Realm</TableHead>
                <TableHead>Done so far</TableHead>
                <TableHead>Still to do</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {reworks.map((r) => (
                <TableRow key={String(r.task_id)} className="align-top">
                  <TableCell className="whitespace-nowrap">
                    <a href={REALM + r.task_id + "/"} target="_blank" rel="noreferrer" className="font-medium hover:underline">
                      {String(r.name)}
                    </a>
                    <div className="text-xs text-muted-foreground">Realm {String(r.task_id)}</div>
                  </TableCell>
                  <TableCell>
                    <Badge tone={r.tone as Tone}>{String(r.status)}</Badge>
                  </TableCell>
                  <TableCell className="text-muted-foreground">{String(r.done || "")}</TableCell>
                  <TableCell>{String(r.left || "")}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>
    </>
  );
}
