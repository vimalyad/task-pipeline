// Timeline pieces shared by the Tasks page and the task page: event icons, the horizontal strip and the mobile progress bar.
import { KeyboardEvent, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  CircleAlert,
  CirclePause,
  CircleCheck,
  Ellipsis,
  FlaskConical,
  Flag,
  GitCommitHorizontal,
  ListChecks,
  LucideIcon,
  Play,
  ShieldCheck,
  Sparkles,
  StickyNote,
  UserRound,
} from "lucide-react";
import { fmtTime, relTime } from "@/lib/api";
import { EventKind, TIMELINE_STEPS, Tone } from "@/lib/glossary";
import { Block, fmtDuration, layoutStrip, Marker, MarkerKind, StripModel } from "@/lib/timeline";
import { cn } from "@/lib/utils";
import { Tip } from "./ui/overlay";

export const KIND_ICON: Record<EventKind, LucideIcon> = {
  start: Sparkles,
  stage: ArrowRight,
  draft: GitCommitHorizontal,
  check: ListChecks,
  review: ShieldCheck,
  tests: FlaskConical,
  wait: CirclePause,
  resume: Play,
  you: UserRound,
  error: CircleAlert,
  done: Flag,
  note: StickyNote,
  background: Ellipsis,
};
const MARKER_ICON: Record<MarkerKind, LucideIcon> = { draft: GitCommitHorizontal, wait: CirclePause, review: ShieldCheck, tests: FlaskConical, error: CircleAlert, done: Flag };
export const MARKER_WORDS: Record<MarkerKind, string> = { draft: "Draft", wait: "Pause or wait", review: "Quality review", tests: "Model tests", error: "Problem", done: "Finished" };
export const TONE_TEXT: Record<Tone, string> = { neutral: "text-muted-foreground", primary: "text-primary", success: "text-success", warning: "text-warning", danger: "text-danger" };

export type StripState = "active" | "waiting" | "paused" | "error" | "done" | "stopped";

/** A legend for the marker shapes, so colour is never the only signal. */
export function StripLegend({ className }: { className?: string }) {
  return (
    <p className={cn("flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground", className)}>
      {(Object.keys(MARKER_ICON) as MarkerKind[]).map((k) => {
        const I = MARKER_ICON[k];
        return (
          <span key={k} className="inline-flex items-center gap-1">
            <I className="size-3.5" aria-hidden="true" /> {MARKER_WORDS[k]}
          </span>
        );
      })}
      <span className="inline-flex items-center gap-1">
        <span aria-hidden="true" className="inline-block h-2.5 w-4 rounded-sm bg-primary ring-2 ring-primary/30" /> Current step
      </span>
    </p>
  );
}

function blockTip(b: Block, mode: "time" | "steps", now: number) {
  const name = TIMELINE_STEPS[b.step];
  const draft = b.version ? ` · Draft ${b.version}` : "";
  if (mode === "steps" && !b.reached) return `${name}: not reached yet`;
  const span = b.end > b.start ? ` · ${fmtDuration(b.end - b.start)}` : "";
  const when = b.start ? ` · from ${fmtTime(b.start)} (${relTime(b.start, now)})` : "";
  return `${name}${draft}${b.current ? " (current)" : ""}${span}${when}`;
}

/**
 * Horizontal strip: steps as segments (proportional to time, or equal), current step raised and outlined,
 * markers below for drafts, waits, quality reviews and model tests. One tab stop; arrow keys move between items,
 * and each item has a tooltip on hover or focus plus a matching accessible name.
 */
export function TimelineStrip({ model, mode, state, label, now }: { model: StripModel; mode: "time" | "steps"; state: StripState; label: string; now: number }) {
  const { blocks, x } = useMemo(() => layoutStrip(model, mode), [model, mode]);
  type Entry = { key: string; pos: number; tip: string; block?: Block; marker?: Marker };
  const entries: Entry[] = useMemo(() => {
    const es: Entry[] = [
      ...blocks.map((b) => ({ key: b.key, pos: (b.from + b.to) / 2, tip: blockTip(b, mode, now), block: b })),
      ...model.markers.map((m) => ({ key: `m-${m.id}`, pos: x(m), tip: `${m.text} · ${fmtTime(m.ts)} (${relTime(m.ts, now)})`, marker: m })),
    ];
    return es.sort((a, b) => a.pos - b.pos);
  }, [blocks, model.markers, x, mode, now]);
  const [active, setActive] = useState(() => Math.max(0, entries.findIndex((e) => e.block?.current)));
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const idx = Math.min(active, entries.length - 1);
  const move = (to: number) => {
    const n = Math.max(0, Math.min(entries.length - 1, to));
    setActive(n);
    refs.current[n]?.focus();
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowRight" || e.key === "ArrowDown") move(idx + 1);
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") move(idx - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(entries.length - 1);
    else return;
    e.preventDefault();
  };
  const currentTone = state === "error" ? "bg-danger ring-danger/30" : state === "waiting" || state === "paused" ? "bg-warning ring-warning/30" : state === "done" ? "bg-success ring-success/30" : state === "stopped" ? "bg-subtle ring-subtle/30" : "bg-primary ring-primary/30";

  return (
    <div role="group" aria-label={`${label}. ${model.now}. Use the arrow keys to move between steps and events.`} onKeyDown={onKey} className="relative pt-1 pb-0.5">
      <div className="relative h-3">
        {entries.map((e, i) =>
          e.block ? (
            <Tip key={e.key} content={e.tip}>
              <button
                ref={(el) => {
                  refs.current[i] = el;
                }}
                type="button"
                tabIndex={i === idx ? 0 : -1}
                onFocus={() => setActive(i)}
                aria-label={e.tip}
                aria-current={e.block.current ? "step" : undefined}
                className={cn(
                  "absolute rounded-[3px] focus-visible:outline-offset-1",
                  e.block.current ? cn("top-0 h-3 ring-2", currentTone) : "top-0.5 h-2",
                  !e.block.current && (e.block.reached ? "bg-foreground/35 hover:bg-foreground/50" : "border border-dashed border-border-strong bg-transparent"),
                )}
                style={{ left: `calc(${e.block.from * 100}% + 1px)`, width: `calc(${(e.block.to - e.block.from) * 100}% - 2px)` }}
              />
            </Tip>
          ) : null,
        )}
      </div>
      <div className="relative mt-1 h-4">
        {entries.map((e, i) => {
          if (!e.marker) return null;
          const I = MARKER_ICON[e.marker.kind];
          return (
            <Tip key={e.key} content={e.tip}>
              <button
                ref={(el) => {
                  refs.current[i] = el;
                }}
                type="button"
                tabIndex={i === idx ? 0 : -1}
                onFocus={() => setActive(i)}
                aria-label={`${MARKER_WORDS[e.marker.kind]}: ${e.tip}`}
                className={cn("absolute top-0 flex size-4 -translate-x-1/2 items-center justify-center rounded-sm bg-card hover:bg-accent", TONE_TEXT[e.marker.tone])}
                style={{ left: `${e.pos * 100}%` }}
              >
                <I className="size-3" aria-hidden="true" />
              </button>
            </Tip>
          );
        })}
      </div>
      {mode === "steps" && (
        <div className="mt-0.5 hidden grid-cols-10 gap-0.5 lg:grid" aria-hidden="true">
          {TIMELINE_STEPS.map((s, i) => (
            <span key={s} className={cn("truncate text-[11px]", i === model.current ? "font-medium text-foreground" : model.reached.has(i) ? "text-muted-foreground" : "text-subtle")}>
              {s}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/** Phones: a simple 10-step progress bar plus "Now: …". */
export function MiniProgress({ model, state, className }: { model: StripModel; state: StripState; className?: string }) {
  const n = TIMELINE_STEPS.length;
  const label = `Step ${model.current + 1} of ${n}: ${TIMELINE_STEPS[model.current]}. ${model.now}`;
  return (
    <div className={cn("grid gap-1", className)}>
      <span className="flex gap-0.5" role="img" aria-label={label}>
        {TIMELINE_STEPS.map((s, i) => (
          <span
            key={s}
            className={cn(
              "h-1.5 flex-1 rounded-full",
              i < model.current || (state === "done" && i <= model.current)
                ? "bg-foreground/45"
                : i === model.current
                  ? state === "error"
                    ? "bg-danger"
                    : state === "waiting" || state === "paused"
                      ? "bg-warning"
                      : state === "stopped"
                        ? "bg-subtle"
                        : "bg-primary"
                  : "bg-border-strong",
            )}
          />
        ))}
      </span>
      <span className="flex items-center gap-1.5 text-[13px] text-muted-foreground">
        {state === "done" && <CircleCheck className="size-3.5 text-success" aria-hidden="true" />}
        {model.now}
      </span>
    </div>
  );
}
