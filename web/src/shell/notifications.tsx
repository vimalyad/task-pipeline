import { useState } from "react";
import { Link } from "react-router-dom";
import { Bell, CheckCheck, CircleAlert, Info, TriangleAlert } from "lucide-react";
import { api, errorText, familyLink, fmtTime, notAvailable, relTime, Row } from "@/lib/api";
import { useNow } from "@/lib/live";
import { keys, queryClient, useNotifications } from "@/lib/query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle, SheetTrigger, Tip } from "@/components/ui/overlay";
import { EmptyState, ErrorState, LoadingRows } from "@/components/common";
import { Switch } from "@/components/ui/basic";
import { cn } from "@/lib/utils";

/** Optimistically marks notifications read; rolls back and explains if the server refuses. */
async function markRead(ids: number[] | "all") {
  await queryClient.cancelQueries({ queryKey: keys.notifications });
  const before = queryClient.getQueryData<Row[]>(keys.notifications);
  // The list holds unread items only, so reading one removes it.
  queryClient.setQueryData<Row[]>(keys.notifications, (xs) => (ids === "all" ? [] : (xs || []).filter((x) => !ids.includes(x.id))));
  try {
    if (ids === "all") await api.post("/api/notifications/read-all");
    else await Promise.all(ids.map((id) => api.post(`/api/notifications/${id}/read`)));
  } catch (e) {
    queryClient.setQueryData(keys.notifications, before);
    toast.error(`Couldn't mark as read. ${errorText(e)}`);
  } finally {
    queryClient.invalidateQueries({ queryKey: keys.notifications });
  }
}

const LEVEL = {
  error: { icon: CircleAlert, cls: "text-danger" },
  warn: { icon: TriangleAlert, cls: "text-warning" },
  warning: { icon: TriangleAlert, cls: "text-warning" },
  info: { icon: Info, cls: "text-muted-foreground" },
} as Record<string, { icon: typeof Info; cls: string }>;

/** Notifications about dry-run tasks (family id "dryrun-…") are test noise; hidden unless asked for. */
const isDryRunNote = (x: Row) => String(x.family_id || "").startsWith("dryrun-");
const SHOW_DRY_KEY = "notifications.showDryRun";

export function NotificationsBell() {
  const q = useNotifications();
  const now = useNow(30000);
  const [showDry, setShowDryState] = useState(() => {
    try {
      return localStorage.getItem(SHOW_DRY_KEY) === "1";
    } catch {
      return false;
    }
  });
  const setShowDry = (v: boolean) => {
    setShowDryState(v);
    try {
      localStorage.setItem(SHOW_DRY_KEY, v ? "1" : "0");
    } catch {
      /* storage unavailable */
    }
  };
  const unread: Row[] = Array.isArray(q.data) ? q.data.filter((x) => !x.read) : [];
  const dry = unread.filter(isDryRunNote).length;
  const items = showDry ? unread : unread.filter((x) => !isDryRunNote(x));
  const n = items.length;
  const missing = notAvailable(q.error);
  return (
    <Sheet>
      <Tip content={missing ? "Notifications aren't available yet" : n ? `${n} unread` : "Notifications"}>
        <SheetTrigger asChild>
          <Button variant="ghost" size="icon" className="relative" aria-label={n ? `Notifications, ${n} unread` : "Notifications"}>
            <Bell />
            {n > 0 && (
              <span className="absolute top-1 right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-danger px-1 text-[10px] leading-none font-semibold text-white tabular-nums">
                {n > 9 ? "9+" : n}
              </span>
            )}
          </Button>
        </SheetTrigger>
      </Tip>
      <SheetContent aria-describedby="notif-desc">
        <div className="pr-8">
          <SheetTitle>Notifications</SheetTitle>
          <SheetDescription id="notif-desc">Things that happened while you were away. Problems also show as a pop-up.</SheetDescription>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          {n > 0 ? (
            <Button variant="outline" size="sm" onClick={() => markRead(showDry || !dry ? "all" : items.map((x) => Number(x.id)))}>
              <CheckCheck /> Mark all as read
            </Button>
          ) : (
            <span />
          )}
          {dry > 0 && (
            <label className="flex items-center gap-2 text-[13px] text-muted-foreground">
              <Switch checked={showDry} onCheckedChange={setShowDry} />
              Show dry-run tasks ({dry})
            </label>
          )}
        </div>
        {q.isLoading ? (
          <LoadingRows rows={4} />
        ) : q.error && !q.data ? (
          <ErrorState error={q.error} onRetry={() => q.refetch()} what="notifications" />
        ) : !n ? (
          <EmptyState title="You're all caught up" icon={<Bell />}>
            New problems and finished tasks will appear here.
          </EmptyState>
        ) : (
          <ul className="-mx-2 grid">
            {items.map((x) => {
              const L = LEVEL[x.level] || LEVEL.info;
              return (
                <li key={x.id} className="flex gap-3 rounded-lg px-2 py-3 hover:bg-muted/60">
                  <L.icon className={cn("mt-0.5 size-4 shrink-0", L.cls)} />
                  <div className="grid min-w-0 flex-1 gap-0.5">
                    <p className="text-sm wrap-anywhere">{x.text}</p>
                    <p className="text-xs text-muted-foreground">
                      <span title={fmtTime(x.ts)}>{relTime(x.ts, now)}</span>
                      {x.family_id && (
                        <>
                          {" · "}
                          <Link to={familyLink(x.family_id)} className="underline-offset-2 hover:underline">
                            Open task
                          </Link>
                        </>
                      )}
                    </p>
                  </div>
                  <Button variant="ghost" size="sm" className="shrink-0" onClick={() => markRead([x.id])} aria-label="Mark as read">
                    Mark read
                  </Button>
                </li>
              );
            })}
          </ul>
        )}
      </SheetContent>
    </Sheet>
  );
}
