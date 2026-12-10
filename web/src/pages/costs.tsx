import { lazy, Suspense, useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { familyLink, fmtDate, fmtNum, Row, usd, usd2 } from "@/lib/api";
import { useCosts, useFamilies, useMeta } from "@/lib/query";
import { Card, CardContent, CardHeader, CardTitle, Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow } from "@/components/ui/basic";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Details, EmptyState, ErrorState, LoadingRows, Meter, PageHeader, Stat } from "@/components/common";

const StageSettings = lazy(() => import("./settings"));

export default function Costs() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "settings" ? "settings" : "spending";
  return (
    <div>
      <PageHeader
        title={tab === "settings" ? "Settings" : "Costs"}
        description={tab === "settings" ? "Which model and account each step uses, and how hard the pipeline tries." : "What the pipeline has spent, and on what."}
      />
      <Tabs
        value={tab}
        onValueChange={(t) => {
          const p = new URLSearchParams(params);
          if (t === "settings") p.set("tab", "settings");
          else p.delete("tab");
          setParams(p, { replace: true });
        }}
      >
        <TabsList aria-label="Costs and settings">
          <TabsTrigger value="spending">Spending</TabsTrigger>
          <TabsTrigger value="settings">Models and stages</TabsTrigger>
        </TabsList>
        <TabsContent value="spending" className="pt-6">
          <Spending />
        </TabsContent>
        <TabsContent value="settings" className="pt-6">
          <Suspense fallback={<LoadingRows rows={6} />}>
            <StageSettings />
          </Suspense>
        </TabsContent>
      </Tabs>
    </div>
  );
}

function Spending() {
  const { data: meta } = useMeta();
  const q = useCosts();
  const { data: fams } = useFamilies();
  const names = useMemo(() => new Map((fams || []).map((f) => [f.id, f.name || f.id])), [fams]);
  const data = q.data;
  const byModel: Row[] = (data?.by_model || []).map((r: Row) => ({ ...r, usd: Number(r.usd || 0) })).sort((a: Row, b: Row) => b.usd - a.usd);
  const byFamily: Row[] = (data?.by_family || [])
    .map((r: Row) => ({ ...r, billed_usd: Number(r.billed_usd || 0), subscription_usd: Number(r.subscription_usd || 0) }))
    .sort((a: Row, b: Row) => b.billed_usd - a.billed_usd);
  const byDay: Row[] = (data?.by_day || []).slice(-30);
  const cap = Number(meta?.cap_usd || 0);
  const famCap = Number(meta?.family_cap_usd || 60);
  const spent = Number(meta?.spent_usd || 0);
  const warnAt = cap * Number(meta?.warn_fraction || 0.8);
  const pauseAt = cap * Number(meta?.pause_fraction || 0.95);
  const maxDay = Math.max(0.0001, ...byDay.map((d) => Number(d.billed_usd || 0)));
  const sum = (xs: Row[], k: string) => xs.reduce((s, r) => s + Number(r[k] || 0), 0);

  return (
    <div className="grid gap-8">
      <div className="grid gap-4 sm:grid-cols-3">
        <Stat label="BetterRate spent" value={meta ? usd2(spent) : "—"} hint={meta ? `of the ${usd(cap)} cap` : undefined}>
          {meta && (
            <Meter
              className="my-1"
              value={spent}
              max={cap}
              tone={spent >= pauseAt ? "danger" : spent >= warnAt ? "warning" : "primary"}
              label={`${usd(spent)} of ${usd(cap)}`}
              markers={[warnAt, pauseAt]}
            />
          )}
        </Stat>
        <Stat label="Left before work pauses" value={meta ? usd2(Math.max(0, pauseAt - spent)) : "—"} hint={meta ? `Paid work pauses automatically at ${usd(pauseAt)}` : undefined} />
        <Stat label="Claude subscription use" value={meta ? usd2(meta.subscription_usd_equivalent) : "—"} hint="What it would cost at list price. Not billed." />
      </div>

      {q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} stale={!!data} what="costs" /> : null}
      {q.isLoading ? (
        <LoadingRows rows={6} />
      ) : !byModel.length ? (
        <EmptyState title="Nothing spent yet">Costs appear once a task runs.</EmptyState>
      ) : (
        <>
          <Card>
            <CardHeader>
              <CardTitle>By task</CardTitle>
              <p className="basis-full text-[13px] text-muted-foreground">Each task may spend up to {usd(famCap)} of BetterRate budget.</p>
            </CardHeader>
            <CardContent className="px-2 pt-2">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Task</TableHead>
                    <TableHead className="text-right">BetterRate</TableHead>
                    <TableHead className="hidden w-48 sm:table-cell">
                      <span className="sr-only">Share of the per-task limit</span>
                    </TableHead>
                    <TableHead className="text-right">Subscription</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {byFamily.map((r, i) => (
                    <TableRow key={i}>
                      <TableCell className="max-w-80 truncate">
                        {r.family_id ? (
                          <Link to={familyLink(r.family_id)} className="hover:underline">
                            {names.get(r.family_id) || r.family_id}
                          </Link>
                        ) : (
                          <span className="text-muted-foreground">Not linked to a task (e.g. research)</span>
                        )}
                      </TableCell>
                      <TableCell className="text-right tabular-nums">{usd2(r.billed_usd)}</TableCell>
                      <TableCell className="hidden sm:table-cell">
                        {r.family_id && <Meter value={r.billed_usd} max={famCap} tone={r.billed_usd >= famCap ? "danger" : r.billed_usd >= famCap * 0.8 ? "warning" : "primary"} label={`${usd(r.billed_usd)} of ${usd(famCap)}`} />}
                      </TableCell>
                      <TableCell className="text-right text-muted-foreground tabular-nums">{usd2(r.subscription_usd)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
                <TableFooter>
                  <TableRow className="hover:bg-transparent">
                    <TableCell>Total</TableCell>
                    <TableCell className="text-right tabular-nums">{usd2(sum(byFamily, "billed_usd"))}</TableCell>
                    <TableCell className="hidden sm:table-cell" />
                    <TableCell className="text-right tabular-nums">{usd2(sum(byFamily, "subscription_usd"))}</TableCell>
                  </TableRow>
                </TableFooter>
              </Table>
            </CardContent>
          </Card>

          {byDay.length > 0 && (
            <Card>
              <CardHeader>
                <CardTitle>BetterRate per day</CardTitle>
                <p className="basis-full text-[13px] text-muted-foreground">Last {byDay.length} days with spending.</p>
              </CardHeader>
              <CardContent>
                <ul className="grid gap-2" aria-label="BetterRate spending per day">
                  {byDay.map((d, i) => (
                    <li key={i} className="grid grid-cols-[4.5rem_1fr_4.5rem] items-center gap-3 text-[13px]">
                      <span className="text-muted-foreground tabular-nums">{fmtDate(d.day)}</span>
                      <span className="h-2 overflow-hidden rounded-full bg-muted">
                        <span className="block h-full rounded-full bg-primary" style={{ width: `${(Number(d.billed_usd || 0) / maxDay) * 100}%` }} />
                      </span>
                      <span className="text-right tabular-nums">{usd2(d.billed_usd)}</span>
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardContent>
              <Details label="By model (calls and tokens)">
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>Model</TableHead>
                      <TableHead>Account</TableHead>
                      <TableHead className="text-right">Cost</TableHead>
                      <TableHead className="text-right">Calls</TableHead>
                      <TableHead className="text-right">Tokens in</TableHead>
                      <TableHead className="text-right">Tokens out</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {byModel.map((r, i) => (
                      <TableRow key={i}>
                        <TableCell>
                          <span className="font-mono text-xs">{r.model}</span> <span className="text-muted-foreground">· {r.provider}</span>
                        </TableCell>
                        <TableCell className="text-muted-foreground">{r.billed ? "BetterRate" : "Subscription"}</TableCell>
                        <TableCell className="text-right tabular-nums">{usd2(r.usd)}</TableCell>
                        <TableCell className="text-right tabular-nums">{fmtNum(r.calls)}</TableCell>
                        <TableCell className="text-right tabular-nums">{fmtNum(r.tokens_in)}</TableCell>
                        <TableCell className="text-right tabular-nums">{fmtNum(r.tokens_out)}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </Details>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
