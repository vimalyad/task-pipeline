import { lazy, ReactNode, Suspense, useEffect, useState } from "react";
import { Link, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { Command } from "cmdk";
import { Boxes, ClipboardList, FileText, FolderOpen, GanttChart, GraduationCap, LayoutList, ListOrdered, Menu, Pause, Play, Receipt, Search, Settings, StickyNote, Telescope } from "lucide-react";
import { api, familyLink, fmtTime, relTime, Row, toMs, usd } from "@/lib/api";
import { holdsOf, isDryRun, statusLabel } from "@/lib/glossary";
import { useNow, useStreamState } from "@/lib/live";
import { act, keys, useFamilies, useMeta } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, Sheet, SheetContent, SheetTitle, Tip } from "@/components/ui/overlay";
import { ConfirmButton, Dot, LoadingRows } from "@/components/common";
import { NotificationsBell } from "./notifications";
import { LiveToasts } from "./toasts";

const Board = lazy(() => import("@/pages/board"));
const Family = lazy(() => import("@/pages/family"));
const Tasks = lazy(() => import("@/pages/tasks"));
const Queue = lazy(() => import("@/pages/queue"));
const Research = lazy(() => import("@/pages/research"));
const Swe = lazy(() => import("@/pages/swe"));
const Notes = lazy(() => import("@/pages/notes"));
const Costs = lazy(() => import("@/pages/costs"));
const Files = lazy(() => import("@/pages/files"));
const Lessons = lazy(() => import("@/pages/lessons"));
const Publish = lazy(() => import("@/pages/publish"));
const Desk = lazy(() => import("@/pages/desk"));

const NAV: { to: string; label: string; icon: typeof LayoutList }[] = [
  { to: "/", label: "Overview", icon: LayoutList },
  { to: "/desk", label: "Desk", icon: ClipboardList },
  { to: "/families", label: "Tasks", icon: GanttChart },
  { to: "/publish", label: "Publish", icon: FileText },
  { to: "/queue", label: "Up next", icon: ListOrdered },
  { to: "/research", label: "Research", icon: Telescope },
  { to: "/swe", label: "SWE builds", icon: Boxes },
  { to: "/findings", label: "Notes", icon: StickyNote },
  { to: "/lessons", label: "Lessons", icon: GraduationCap },
  { to: "/costs", label: "Costs", icon: Receipt },
  { to: "/files", label: "Files", icon: FolderOpen },
];

// ---------------------------------------------------------------- header pieces
function LiveStatus() {
  const s = useStreamState();
  const text = s === "live" ? "Live" : s === "connecting" ? "Connecting…" : "Reconnecting…";
  return (
    <Tip content={s === "live" ? "Updates appear as they happen." : "Live updates are disconnected. Pages still refresh every minute and when you return to this tab."}>
      <span className="hidden items-center gap-1.5 text-xs whitespace-nowrap text-muted-foreground xl:inline-flex" role="status">
        <Dot tone={s === "live" ? "success" : s === "offline" ? "warning" : "neutral"} />
        {text}
      </span>
    </Tip>
  );
}

function Budget({ m }: { m: Row }) {
  const cap = Number(m.cap_usd || 0);
  const spent = Number(m.spent_usd || 0);
  const pauseAt = cap * Number(m.pause_fraction || 0.95);
  return (
    <Tip content={`BetterRate spend: ${usd(spent)} of the ${usd(cap)} cap. Work pauses automatically at ${usd(pauseAt)}.`}>
      <Link to="/costs" className="hidden rounded-md px-2 py-1 text-[13px] whitespace-nowrap text-muted-foreground tabular-nums hover:bg-accent hover:text-foreground sm:inline-block">
        <span className="font-medium text-foreground">{usd(spent)}</span> of {usd(cap)}
      </Link>
    </Tip>
  );
}

function PauseControl({ m }: { m: Row }) {
  if (m.global_paused)
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-warning-soft px-2.5 py-0.5 text-xs font-medium text-warning" role="status">
        <Pause className="size-3" /> Paused
      </span>
    );
  return (
    <ConfirmButton
      variant="ghost"
      size="sm"
      title="Pause everything?"
      confirmLabel="Pause everything"
      body={<p>Every running task stops after its current step, and nothing new starts. Nothing spends until you resume.</p>}
      onConfirm={() => act(() => api.post("/api/global/pause"), { loading: "Pausing everything…", success: "Everything is paused", invalidate: [keys.meta, keys.families] })}
    >
      <Pause /> <span className="hidden xl:inline">Pause all</span>
    </ConfirmButton>
  );
}

function Header({ onSearch }: { onSearch: () => void }) {
  const { data: m } = useMeta();
  const [menu, setMenu] = useState(false);
  const loc = useLocation();
  useEffect(() => setMenu(false), [loc.pathname]);
  const link = (to: string, label: string, mobile = false) => (
    <NavLink
      key={to}
      to={to}
      end={to === "/"}
      className={({ isActive }) =>
        cn(
          "rounded-md px-2.5 py-1.5 text-sm font-medium transition-colors",
          mobile && "flex items-center gap-3 px-3 py-2.5",
          isActive ? "bg-accent text-foreground" : "text-muted-foreground hover:text-foreground",
        )
      }
    >
      {label}
    </NavLink>
  );
  return (
    <header className="sticky top-0 z-40 w-full border-b bg-background/90 backdrop-blur supports-[backdrop-filter]:bg-background/75">
      <div className="mx-auto flex h-14 w-full max-w-page min-w-0 items-center gap-2 px-4 md:px-6">
        <Button variant="ghost" size="icon" className="shrink-0 lg:hidden" aria-label="Open menu" onClick={() => setMenu(true)}>
          <Menu />
        </Button>
        <Link to="/" className="mr-3 flex min-w-0 shrink-0 items-center gap-2 text-sm font-semibold whitespace-nowrap">
          <span aria-hidden="true" className="inline-block size-5 rounded-md bg-foreground" />
          Task pipeline
        </Link>
        <nav aria-label="Main" className="hidden items-center gap-0.5 whitespace-nowrap lg:flex">
          {NAV.map((n) => link(n.to, n.label))}
        </nav>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          <Button variant="outline" size="sm" className="hidden w-44 justify-between text-muted-foreground xl:inline-flex" onClick={onSearch}>
            <span className="inline-flex items-center gap-2">
              <Search /> Jump to…
            </span>
            <kbd className="rounded border bg-muted px-1 font-sans text-[11px]">Ctrl K</kbd>
          </Button>
          <Button variant="ghost" size="icon" className="xl:hidden" aria-label="Jump to a task or page" onClick={onSearch}>
            <Search />
          </Button>
          <LiveStatus />
          {m && <Budget m={m} />}
          {m && <PauseControl m={m} />}
          <NotificationsBell />
          <Tip content="Settings: models and stages">
            <Button variant="ghost" size="icon" asChild>
              <Link to="/costs?tab=settings" aria-label="Settings">
                <Settings />
              </Link>
            </Button>
          </Tip>
        </div>
      </div>
      <Sheet open={menu} onOpenChange={setMenu}>
        <SheetContent side="left" className="max-w-72" aria-describedby={undefined}>
          <SheetTitle>Menu</SheetTitle>
          <nav aria-label="Main" className="grid gap-1">
            {NAV.map((n) => link(n.to, n.label, true))}
            {link("/costs?tab=settings", "Settings", true)}
          </nav>
        </SheetContent>
      </Sheet>
    </header>
  );
}

// ---------------------------------------------------------------- banners
function Banner({ tone, children, action }: { tone: "warning" | "danger"; children: ReactNode; action?: ReactNode }) {
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={cn("mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl px-4 py-3 text-sm", tone === "danger" ? "bg-danger-soft" : "bg-warning-soft")}
    >
      <div className="min-w-0 flex-1 basis-80 wrap-break-word">{children}</div>
      {action}
    </div>
  );
}

function Banners() {
  const { data: m } = useMeta();
  const { data: fams } = useFamilies();
  const now = useNow(30000);
  if (!m) return null;
  const cap = Number(m.cap_usd || 0);
  const spent = Number(m.spent_usd || 0);
  const pauseAt = cap * Number(m.pause_fraction || 0.95);
  const warnAt = cap * Number(m.warn_fraction || 0.8);
  const waits: Row[] = (m.limit_waits || []).filter((w: Row) => {
    const t = toMs(w.until);
    return t == null || t > now;
  });
  const held = (fams || []).filter((f) => !f.legacy && !isDryRun(f) && (holdsOf(f).length > 0 || statusLabel(f).text === "Waiting for you"));
  return (
    <div className="mx-auto max-w-page px-4 md:px-6">
      {m.global_paused && (
        <Banner
          tone="warning"
          action={
            <ConfirmButton
              variant="default"
              title="Resume everything?"
              confirmLabel="Resume"
              body={
                <>
                  <p>This lifts the global pause only. Tasks start spending BetterRate budget and Claude usage again.</p>
                  <p>
                    {held.length
                      ? `${held.length} ${held.length === 1 ? "task is" : "tasks are"} individually waiting for you. ${held.length === 1 ? "It stays" : "They stay"} paused until you release ${held.length === 1 ? "it" : "them"} on ${held.length === 1 ? "its" : "their"} own page.`
                      : "Tasks that are individually waiting for you stay paused until you release them on their own page."}
                  </p>
                  <p>
                    Spent so far: <b className="text-foreground">{usd(spent)}</b> of {usd(cap)}. Work pauses automatically at {usd(pauseAt)}.
                  </p>
                </>
              }
              onConfirm={() => act(() => api.post("/api/global/resume"), { loading: "Resuming…", success: "Everything is running again", invalidate: [keys.meta, keys.families] })}
            >
              <Play /> Resume…
            </ConfirmButton>
          }
        >
          <b className="font-medium">Everything is paused.</b> <span className="text-muted-foreground">No task spends money or Claude usage until you resume.</span>
        </Banner>
      )}
      {m.claude_limit?.active && (
        <Banner
          tone="warning"
          action={
            <Button variant="outline" size="sm" asChild>
              <Link to="/costs?tab=settings#claude-limit">Claude limit settings</Link>
            </Button>
          }
        >
          <b className="font-medium">
            Claude limit reached{m.claude_limit.until ? `, resets at ${fmtTime(m.claude_limit.until)}` : " (no reset time known)"}.
          </b>{" "}
          <span className="text-muted-foreground">New tasks paused; running tasks continue on OpenAI; Haiku/Opus tests wait.</span>
        </Banner>
      )}
      {m.intake_paused && !m.global_paused && (
        <Banner
          tone="warning"
          action={
            <Button variant="outline" size="sm" asChild>
              <Link to="/queue">Up next</Link>
            </Button>
          }
        >
          <b className="font-medium">New tasks paused.</b>{" "}
          <span className="text-muted-foreground">Nothing new starts from Up next until you turn it back on. Running tasks keep going.</span>
        </Banner>
      )}
      {spent >= pauseAt ? (
        <Banner tone="danger">
          <b className="font-medium">The BetterRate budget is used up.</b>{" "}
          <span className="text-muted-foreground">
            {usd(spent)} of {usd(cap)} spent, so paid work is paused. Raise the cap or wait for tasks to finish on the subscription.
          </span>
        </Banner>
      ) : spent >= warnAt ? (
        <Banner tone="warning">
          <b className="font-medium">Most of the BetterRate budget is used.</b>{" "}
          <span className="text-muted-foreground">
            {usd(spent)} of {usd(cap)} spent. Paid work pauses automatically at {usd(pauseAt)}.
          </span>
        </Banner>
      ) : null}
      {waits.length > 0 && (
        <Banner tone="warning">
          <b className="font-medium">
            {waits.length === 1 ? "A task is" : `${waits.length} tasks are`} waiting for the Claude usage limit to reset.
          </b>{" "}
          <span className="text-muted-foreground">
            {waits.map((w, i) => (
              <span key={w.family_id}>
                {i > 0 && ", "}
                <Link to={familyLink(w.family_id)} className="underline underline-offset-2">
                  {(fams || []).find((f) => f.id === w.family_id)?.name || w.family_id}
                </Link>
                {w.until ? ` (${relTime(w.until, now)}, ${fmtTime(w.until)})` : ""}
              </span>
            ))}
            . They continue by themselves.
          </span>
        </Banner>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Ctrl+K quick switcher
function QuickSwitcher({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const nav = useNavigate();
  const { data: fams } = useFamilies();
  const go = (to: string) => {
    onOpenChange(false);
    nav(to);
  };
  const item = "flex cursor-default items-center gap-3 rounded-md px-3 py-2 text-sm aria-selected:bg-accent [&_svg]:size-4 [&_svg]:text-muted-foreground";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl gap-0 overflow-hidden p-0" aria-describedby="qs-desc">
        <DialogTitle className="sr-only">Jump to</DialogTitle>
        <DialogDescription id="qs-desc" className="sr-only">
          Search tasks and pages. Use the arrow keys and Enter.
        </DialogDescription>
        <Command label="Jump to" className="flex flex-col">
          <div className="flex items-center gap-2 border-b px-4">
            <Search className="size-4 text-muted-foreground" />
            <Command.Input autoFocus placeholder="Search tasks and pages…" className="h-12 flex-1 bg-transparent text-sm outline-none placeholder:text-subtle" />
          </div>
          <Command.List className="max-h-96 overflow-auto p-2">
            <Command.Empty className="px-3 py-6 text-center text-sm text-muted-foreground">Nothing matches.</Command.Empty>
            <Command.Group heading="Pages" className="[&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:text-muted-foreground">
              {NAV.map((n) => (
                <Command.Item key={n.to} value={`page ${n.label}`} onSelect={() => go(n.to)} className={item}>
                  <n.icon /> {n.label}
                </Command.Item>
              ))}
              <Command.Item value="page settings models stages" onSelect={() => go("/costs?tab=settings")} className={item}>
                <Settings /> Settings: models and stages
              </Command.Item>
            </Command.Group>
            {!!fams?.length && (
              <Command.Group heading="Tasks" className="[&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:text-muted-foreground">
                {fams.map((f) => (
                  <Command.Item key={f.id} value={`${f.name || ""} ${f.id} ${f.domain || ""}`} onSelect={() => go(familyLink(f.id))} className={item}>
                    <FileText />
                    <span className="min-w-0 flex-1 truncate">{f.name || f.id}</span>
                    <span className="shrink-0 text-xs text-muted-foreground">{statusLabel(f).text}</span>
                  </Command.Item>
                ))}
              </Command.Group>
            )}
          </Command.List>
        </Command>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------- shell
function NotFound() {
  return (
    <div className="py-16 text-center">
      <h1 className="text-xl font-semibold">Page not found</h1>
      <p className="mt-2 text-muted-foreground">
        <Link to="/" className="text-primary hover:underline">
          Go to the overview
        </Link>
      </p>
    </div>
  );
}

export function Shell() {
  const [search, setSearch] = useState(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearch((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  return (
    <>
      <a
        href="#content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-card focus:px-3 focus:py-2 focus:shadow-lg"
      >
        Skip to content
      </a>
      <Header onSearch={() => setSearch(true)} />
      <Banners />
      <main id="content" tabIndex={-1} className="mx-auto w-full max-w-page min-w-0 px-4 pt-6 pb-24 focus:outline-none md:px-6 md:pt-8">
        <Suspense fallback={<LoadingRows rows={6} className="max-w-2xl" />}>
          <Routes>
            <Route path="/" element={<Board />} />
            <Route path="/families" element={<Tasks />} />
            <Route path="/families/:id" element={<Family />} />
            <Route path="/queue" element={<Queue />} />
            <Route path="/research" element={<Research />} />
            <Route path="/research/:id" element={<Research />} />
            <Route path="/swe" element={<Swe />} />
            <Route path="/findings" element={<Notes />} />
            <Route path="/lessons" element={<Lessons />} />
            <Route path="/costs" element={<Costs />} />
            <Route path="/files" element={<Files />} />
            <Route path="/publish" element={<Publish />} />
            <Route path="/desk" element={<Desk />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
        </Suspense>
      </main>
      <QuickSwitcher open={search} onOpenChange={setSearch} />
      <LiveToasts />
    </>
  );
}
