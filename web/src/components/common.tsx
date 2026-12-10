// Shared building blocks: page header, empty / loading / error states, confirmation button, small status displays.
import { ReactNode, useId, useState } from "react";
import { Check, ChevronRight, CircleAlert, Clock, RefreshCw, SlidersHorizontal } from "lucide-react";
import { errorText, notAvailable, Row } from "@/lib/api";
import { ORIGIN, originOf, originParams, qcLabel, qcTone, StepInfo, STEPS, tierLabel, tierTone, Tone } from "@/lib/glossary";
import { cn } from "@/lib/utils";
import { Badge, Skeleton } from "./ui/basic";
import { Button, ButtonProps } from "./ui/button";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogTitle,
  AlertDialogTrigger,
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "./ui/overlay";

// ---------------------------------------------------------------- page header
export function PageHeader({ title, description, actions, children }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <div className="min-w-0 flex-1 basis-80">
        {children}
        <h1 className="text-xl font-semibold tracking-tight md:text-2xl">{title}</h1>
        {description && <p className="mt-1 max-w-3xl text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function SectionTitle({ children, count, className }: { children: ReactNode; count?: number; className?: string }) {
  return (
    <h2 className={cn("mb-3 flex items-baseline gap-2 text-[15px] font-semibold tracking-tight", className)}>
      {children}
      {count != null && <span className="text-sm font-normal text-muted-foreground tabular-nums">{count}</span>}
    </h2>
  );
}

// ---------------------------------------------------------------- states
export function EmptyState({ title, children, icon, className }: { title: string; children?: ReactNode; icon?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center rounded-xl border border-dashed px-6 py-10 text-center", className)}>
      {icon && <div className="mb-3 text-subtle [&_svg]:size-6">{icon}</div>}
      <p className="font-medium text-foreground">{title}</p>
      {children && <div className="mt-1 max-w-md text-sm text-muted-foreground">{children}</div>}
    </div>
  );
}

/** Error with a retry. `stale` means older data is still shown below. Missing endpoints read as "not available yet". */
export function ErrorState({ error, onRetry, stale, what = "this" }: { error: unknown; onRetry?: () => void; stale?: boolean; what?: string }) {
  if (notAvailable(error)) return <NotAvailable what={what} onRetry={onRetry} />;
  return (
    <div role="alert" className="my-3 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-danger-soft px-4 py-3 text-sm">
      <span className="flex min-w-0 items-start gap-2">
        <CircleAlert className="mt-0.5 size-4 shrink-0 text-danger" />
        <span className="min-w-0">
          {stale ? `Couldn't refresh ${what}; showing what was loaded earlier. ` : `Couldn't load ${what}. `}
          <span className="text-muted-foreground">{errorText(error)}</span>
        </span>
      </span>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RefreshCw /> Try again
        </Button>
      )}
    </div>
  );
}

export function NotAvailable({ what = "This", onRetry }: { what?: string; onRetry?: () => void }) {
  return (
    <div role="status" className="my-3 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-muted px-4 py-3 text-sm">
      <span className="flex min-w-0 items-start gap-2">
        <Clock className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <span>
          <span className="font-medium">{what[0].toUpperCase() + what.slice(1)} isn't available yet.</span>{" "}
          <span className="text-muted-foreground">The server is being updated. This checks again every minute.</span>
        </span>
      </span>
      {onRetry && (
        <Button variant="ghost" size="sm" onClick={onRetry}>
          Check now
        </Button>
      )}
    </div>
  );
}

export function LoadingRows({ rows = 5, className }: { rows?: number; className?: string }) {
  return (
    <div className={cn("grid gap-3", className)} aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-4" style={{ width: `${92 - ((i * 17) % 38)}%` }} />
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- confirmation
export function ConfirmButton({
  children,
  title,
  body,
  confirmLabel,
  destructive,
  onConfirm,
  disabled,
  variant = "outline",
  size,
  className,
  ariaLabel,
}: {
  children: ReactNode;
  title: string;
  body: ReactNode;
  confirmLabel: string;
  destructive?: boolean;
  onConfirm: () => unknown;
  disabled?: boolean;
  variant?: ButtonProps["variant"];
  size?: ButtonProps["size"];
  className?: string;
  ariaLabel?: string;
}) {
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button variant={variant} size={size} disabled={disabled} className={className} aria-label={ariaLabel}>
          {children}
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogTitle>{title}</AlertDialogTitle>
        <AlertDialogDescription asChild>
          <div>{body}</div>
        </AlertDialogDescription>
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction destructive={destructive} onClick={() => void onConfirm()}>
            {confirmLabel}
          </AlertDialogAction>
        </div>
      </AlertDialogContent>
    </AlertDialog>
  );
}

// ---------------------------------------------------------------- disclosure ("Details")
export function Details({ label = "Details", children, defaultOpen = false, className }: { label?: ReactNode; children: ReactNode; defaultOpen?: boolean; className?: string }) {
  const [open, setOpen] = useState(defaultOpen);
  const id = useId();
  return (
    <div className={className}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
        className="inline-flex items-center gap-1 rounded-sm text-[13px] font-medium text-muted-foreground hover:text-foreground"
      >
        <ChevronRight className={cn("size-3.5 transition-transform", open && "rotate-90")} />
        {label}
      </button>
      {open && (
        <div id={id} className="mt-3">
          {children}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- small status displays
export function Dot({ tone = "neutral", className }: { tone?: Tone; className?: string }) {
  const c: Record<Tone, string> = { neutral: "bg-subtle", primary: "bg-primary", success: "bg-success", warning: "bg-warning", danger: "bg-danger" };
  return <span aria-hidden="true" className={cn("inline-block size-2 shrink-0 rounded-full", c[tone], className)} />;
}

export function TierBadge({ tier, predicted }: { tier?: string | null; predicted?: boolean }) {
  if (!tier || tier === "NONE" || tier === "-") return <span className="text-sm text-subtle">{predicted ? "Not decided yet" : "—"}</span>;
  return (
    <Badge tone={tierTone(tier)} title={predicted ? "Best result so far; the task is still running" : "Difficulty"}>
      {tierLabel(tier)}
      {predicted && <span className="font-normal opacity-70">so far</span>}
    </Badge>
  );
}

/** Small tag for where a task came from: built before the pipeline, external (Pravah), or a dry run. Nothing for normal tasks. */
export function OriginTag({ f, className }: { f: Row; className?: string }) {
  const o = originOf(f);
  if (!o) return null;
  return (
    <Badge tone="outline" title={ORIGIN[o].help} className={cn("font-normal", className)}>
      {ORIGIN[o].label}
    </Badge>
  );
}

/** Small tag: a version's instruction.md is an AI pre-screen draft (instruction_ai_drafted). Micro1 needs a human-written one. */
export function AiDraftTag({ show, className }: { show?: boolean; className?: string }) {
  if (!show) return null;
  return (
    <Badge tone="warning" title="The instruction used for the model tests was written by AI to pre-screen the task. Micro1 requires you to write your own before submitting." className={cn("font-normal", className)}>
      AI-drafted instruction
    </Badge>
  );
}

/** "View" menu shared by the Overview and the Tasks page: which kinds of task to include. */
export function OriginMenu({ params, set, count }: { params: URLSearchParams; set: (k: string, v: string | null) => void; count: { before: number; external: number; dry: number } }) {
  const o = originParams(params);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline">
          <SlidersHorizontal /> View
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuLabel>Which tasks</DropdownMenuLabel>
        <DropdownMenuCheckboxItem checked={o.hideBefore} onCheckedChange={(v) => set("hidebefore", v ? "1" : null)}>
          Hide tasks built before the pipeline ({count.before})
        </DropdownMenuCheckboxItem>
        <DropdownMenuCheckboxItem checked={o.hideExternal} onCheckedChange={(v) => set("hideext", v ? "1" : null)}>
          Hide external (Pravah) tasks ({count.external})
        </DropdownMenuCheckboxItem>
        <DropdownMenuCheckboxItem checked={o.showDry} onCheckedChange={(v) => set("dryrun", v ? "1" : null)}>
          Show dry-run tasks ({count.dry})
        </DropdownMenuCheckboxItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function QcBadge({ rec }: { rec?: string | null }) {
  if (!rec) return <span className="text-sm text-subtle">Not reviewed</span>;
  return <Badge tone={qcTone(rec)}>{qcLabel(rec)}</Badge>;
}

/** Horizontal progress steps with labels (or a compact bar on the board). */
export function StepProgress({ info, compact }: { info: StepInfo; compact?: boolean }) {
  const desc =
    info.state === "done"
      ? "All steps complete"
      : info.state === "stopped"
        ? "Stopped"
        : `Step ${info.index + 1} of ${STEPS.length}: ${STEPS[info.index] ?? "unknown"}${info.state === "paused" ? " (paused)" : info.state === "error" ? " (stopped after an error)" : ""}`;
  if (compact)
    return (
      <span className="flex w-24 gap-0.5" role="img" aria-label={desc} title={desc}>
        {STEPS.map((s, i) => (
          <span
            key={s}
            className={cn(
              "h-1 flex-1 rounded-full",
              i < info.index || info.state === "done" ? "bg-foreground/60" : i === info.index ? (info.state === "error" ? "bg-danger" : info.state === "paused" ? "bg-warning" : "bg-primary") : "bg-border-strong",
            )}
          />
        ))}
      </span>
    );
  return (
    <ol className="grid grid-cols-7 gap-1.5" aria-label={desc}>
      {STEPS.map((s, i) => {
        const done = i < info.index || info.state === "done";
        const current = i === info.index && info.state !== "done";
        return (
          <li key={s} className="grid min-w-0 gap-1.5" aria-current={current ? "step" : undefined}>
            <span
              className={cn(
                "h-1 rounded-full",
                done ? "bg-foreground/70" : current ? (info.state === "error" ? "bg-danger" : info.state === "paused" ? "bg-warning" : "bg-primary") : "bg-border-strong",
              )}
            />
            <span className={cn("hidden items-center gap-1 text-xs sm:flex", current ? "font-medium text-foreground" : done ? "text-muted-foreground" : "text-subtle")}>
              {done && <Check className="size-3 shrink-0" />}
              <span className="truncate">{s}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/** Thin bar with optional threshold markers. */
export function Meter({ value, max, tone = "primary", label, markers = [], className }: { value: number; max: number; tone?: Tone; label: string; markers?: number[]; className?: string }) {
  const pct = (x: number) => `${Math.max(0, Math.min(100, max ? (x / max) * 100 : 0))}%`;
  const c: Record<Tone, string> = { neutral: "bg-subtle", primary: "bg-primary", success: "bg-success", warning: "bg-warning", danger: "bg-danger" };
  return (
    <span
      role="meter"
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value}
      aria-label={label}
      title={label}
      className={cn("relative block h-1.5 w-full overflow-visible rounded-full bg-muted", className)}
    >
      <span className={cn("absolute inset-y-0 left-0 rounded-full", c[tone])} style={{ width: pct(value) }} />
      {markers.map((m) => (
        <span key={m} className="absolute -inset-y-0.5 w-px bg-foreground/40" style={{ left: pct(m) }} />
      ))}
    </span>
  );
}

export function Stat({ label, value, hint, children }: { label: string; value: ReactNode; hint?: ReactNode; children?: ReactNode }) {
  return (
    <div className="grid content-start gap-1 rounded-xl border bg-card px-5 py-4">
      <span className="text-[13px] text-muted-foreground">{label}</span>
      <span className="text-2xl font-semibold tracking-tight tabular-nums">{value}</span>
      {children}
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </div>
  );
}

/** Key → value list for compact facts. */
export function Facts({ items, className }: { items: [ReactNode, ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[minmax(0,1fr)] gap-x-4 text-sm sm:grid-cols-[minmax(7rem,auto)_minmax(0,1fr)] sm:gap-y-2", className)}>
      {items.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-[13px] text-muted-foreground sm:text-sm">{k}</dt>
          <dd className="mb-2 min-w-0 wrap-anywhere sm:mb-0">{v}</dd>
        </div>
      ))}
    </dl>
  );
}
