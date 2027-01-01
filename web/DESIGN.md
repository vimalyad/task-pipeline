# Dashboard design brief

The old dashboard read as "too AI": many bordered boxes, coloured badges on everything, and internal
words (ladder, oracle, QC, vN, scout). This redesign aims for a calm operations tool in the style
of Linear, Vercel and Stripe: neutral, dense where it helps, and plain-spoken.

## Research takeaways

- **Linear (2024 and 2026 refreshes):** "Don't compete for attention you haven't earned." Content
  that is central to the task stays prominent, and navigation recedes. Use fewer, softer separators
  ("structure should be felt, not seen"), warm neutral greys, smaller and fewer icons, and keep
  actions in predictable places.
- **Refactoring UI:** build hierarchy by de-emphasising secondary text (lighter grey, smaller) rather
  than making primary text louder. Use fewer borders: spacing or a background tint usually does the
  job. Use a deep grey scale, and make labels a last resort, because the value often speaks for itself.
- **Real-time dashboard UX (Smashing, 2025):** use plain status words such as Live, Paused and Waiting
  for you. Use thresholds and explain why an alert fired. Keep cached values visible while you
  refresh. Prefer skeletons to spinners. Show a reconnecting state and never hide a failure. Don't
  rely on colour alone. Announce updates in polite live regions and respect reduced motion.
- **Progressive disclosure and empty states:** show the essentials first and put technical detail
  behind "Details". Every empty state should say what will appear and how to make it happen.

## Principles

1. **One question per view.** The Overview answers "what needs me?". A task page answers "where is
   this task, and what do I do next?".
2. **One primary action per view.** It is the only filled (accent) button. Everything else is outline,
   ghost or in a "More" menu.
3. **Plain language.** No internal terms (see the glossary). Numbers are explained inline, for example
   "Luna 1/4 · Haiku 2/4 → meets Easy so far". Errors say what happened and what to do next.
4. **Quiet by default.** Use colour only for things that need a decision (amber), outcomes (green or
   red) and the one accent. There are no badges for "nothing to report".
5. **Progressive disclosure.** Limits, raw JSON, job folders and transcripts sit behind "Details".
6. **Consistent states.** Every data view has a skeleton for loading, a dashed empty state with a next
   step, and an inline error with "Try again". A missing endpoint shows "isn't available yet" and is
   checked again every minute.
7. **Safe actions.** Anything that spends money, drops work or changes settings needs a confirmation
   that says what will happen. Toasts confirm the result.
8. **Accessible.** The page has a skip link, visible focus rings, labelled controls and 44 px touch
   targets on coarse pointers. Live regions are polite, reduced motion is respected, and it works
   with the keyboard alone (Ctrl+K opens the quick switcher).

## Layout

- A sticky 56 px header. It is full-bleed (background and bottom border span the window) with its
  content in the same centred 76 rem container as the page. On the left: the product name and
  navigation (Overview, Desk, Tasks, Up next, Research, Notes, Costs, Files; below 1024 px it moves into the
  menu sheet). On the right: Jump to (Ctrl+K), the live status, budget, Pause all, the bell and
  Settings. Below 1280 px Jump to shrinks to an icon and the live status and the "Pause all" label hide,
  so the header never overflows at 1024 px.
- **Notifications** (the bell): the badge counts unread notifications and caps at "9+". Notifications
  about dry-run tasks (`dryrun-*`) are left out of the count and the list; a "Show dry-run tasks (N)"
  switch in the sheet brings them back (remembered on this device).
- Page-wide banners sit below the header, only when they apply: everything is paused, the budget is
  nearly or fully used, or a task is waiting for the Claude usage limit.
- Content is at most 76 rem (1216 px) wide, with 16 px gutters on phones and 24 px on desktop.
- **Overview:** a segmented filter by group, then a search and difficulty filter. Groups are listed in
  attention order (Waiting for you, In progress, Paused, Done, Stopped) as dense rows, not cards.
  Tasks built before the pipeline and external (Pravah) tasks are shown by default, each with a small
  outline tag; only dry runs are hidden. The "View" menu (shared with Tasks) has "Hide tasks built
  before the pipeline", "Hide external (Pravah) tasks" and "Show dry-run tasks".
- **Tasks** (`/families`): answers "how did each task get where it is?". One row per task: name and tag,
  status in plain words, difficulty, drafts, spend, started and last activity. Under each row is a
  **timeline strip** of the 10 steps (Idea → Design → Build → Checks → Reference solution check →
  Quality review → Instruction → Model tests → Decision → Done). It is either "By time" (segment width
  proportional to time, with a floor so short steps stay visible) or "Equal steps". The current step is
  raised and outlined, not just coloured. Markers below the bar use distinct icons for drafts, pauses
  or waits, quality reviews, model tests, problems and the finish, and a legend explains them. The
  strip is one tab stop: the arrow keys and Home/End move between steps and markers, and each item has
  a tooltip on hover or focus that matches its accessible name. On phones the strip becomes a 10-step
  progress bar plus "Now: …". Filters are search, status, difficulty and View; sort by last activity
  or start time. A row's history loads when it scrolls into view. Clicking a task opens its Timeline tab.
- **Task page:** a back link (to Tasks when you came from there), the title and a status line, one
  primary action and a "More" menu. Below that are the progress steps, the "Waiting for you" panel,
  and tabs (Overview, Timeline, Instruction, Drafts, Quality review, Micro1, Agents, Notes, Files). The
  Micro1, Agents and draft-file views are separate chunks that load when their tab opens.
- **Timeline tab:** the strip at the top, then everything that happened, grouped by draft ("Draft 2 ·
  made harder"), with day separators. Each entry has an icon, a one-line description from the event
  glossary (`EVENT_TYPES` and `describeEvent` in `src/lib/glossary.ts`, shared with the Overview and
  toasts), the relative and absolute time, and the time since the previous step. "Details" shows the
  raw event as formatted JSON. Background bookkeeping (spending, budget entries, saved test runs,
  snapshots, notifications, AI step logs) collapses into one summary line, such as "3 cost entries,
  $0.42", and runs of three or more notes collapse the same way. A switch shows them one by one, and
  a "Show" filter narrows the list to drafts, waits, reviews, model tests, problems or notes. It
  loads 300 events, then 1,000, then 5,000 with "Show earlier events", and polls every 15 s while open
  (live SSE also refreshes it, but SSE doesn't reach the browser through the quick tunnel). Paired
  events, such as a hold followed by a pause, are shown once.
- **Imported tasks** (built before the pipeline, or external): their events were all written at import
  time, so the timeline uses the real start and finish times from the run records where it has them.
  It says "Times reconstructed from run records", and Details keeps the original `recorded_ts`.
- **External (Pravah) tasks** are tested only, with continuous rewards. Model tests show each
  attempt's reward (for example "0.50"), the average, and a pass count at 0.8 or more, instead of
  pass/fail chips and the difficulty rules.

- **Desk** (`/desk`): answers "what must I do?" across every task, SWE build and platform. Tabs by status (Waiting
  for you, Approved, Done, Dismissed; `?status=`), a search, a kind filter and "Show dry-run tasks" (`?dry=1`). Items are
  grouped by kind in a fixed order (approvals, instructions, human-only texts, person-only platform steps, steps the
  connector can't do yet, review points, paused tasks, SWE builds), each a dense row: what to do, where (a link to the task,
  the right tab or SWE builds), the target, when, the evidence, and Details (history and raw details). Stored items have
  Approve (approval requests only, with a confirmation that says nothing runs now), Mark done and Dismiss; done or dismissed
  ones have Reopen. Live items (holds, instruction gates, review points, SWE holds) only link to where the work is done and
  say they clear by themselves.
- **Research request page:** ideas are one column of full-width cards (no two-column grid, which left
  holes when cards differ in height). Order: to decide, being revised, added to Up next, then
  rejected. Rejected ideas are one compact row (title, verdict, reason) that expands to the full card;
  earlier revisions are compact rows inside "Earlier versions", each brief behind a disclosure.

## Text wrapping and overflow

Nothing may push past its card or make the page scroll sideways, at 390, 1024 or 1440 px.

- `body` sets `overflow-wrap: break-word`. Prose that may hold long unbroken strings (licence text,
  reasons, comments, notifications, briefs) also gets `wrap-anywhere`.
- Grid and flex children that hold text get `min-w-0`; grids of cards use `minmax(0,1fr)` tracks. A
  plain `.grid` with no `grid-cols-*` defaults to one `minmax(0,1fr)` column (base style), so a wide
  child such as the tab strip can never widen the page.
- URLs in lists (datasets, sources, Up next links) are one line, truncated, with the full URL as the
  `title` tooltip. URLs inside prose wrap.
- Every `pre` block scrolls (`overflow-auto`) and has a max height; logs may also wrap.
- Key/value facts (`Facts`) stack label over value on phones.

## Markdown

Briefs, request notes, Up next notes and task specs are untrusted text written in markdown. Render
them with `<Markdown text=… />` (`src/components/markdown.tsx`, `react-markdown` + `remark-gfm`): headings,
lists, bold, links, code, tables. Raw HTML is dropped, link URLs go through react-markdown's safe
transform, links open in a new tab with `noopener noreferrer nofollow`, and images render as links.
Never use `dangerouslySetInnerHTML` for these. Long briefs sit in a tinted, scrollable box. Text the
operator writes for Micro1 (instructions, rationales) stays plain text.

## Controls phase (task page)

- **Micro1 tab** (`?tab=micro1`): where the task stands with Micro1 (Realm), as a plain step strip (Not
  submitted → Ready to submit → Submitted → Under review → Changes requested → Accepted / Rejected).
  Then "Pre-screen vs Micro1" (our passes per model against Realm's, differences highlighted in amber,
  plus both difficulties) and one card per attempt, newest first and open: Realm task ID (copy), link
  (new tab), the draft and package fingerprint, Realm's reference solution check and runs per model, its
  quality review as three panels (Prompt quality, Realism with tier 1/2/3 and an override reason, Scope)
  with findings, your run verdicts, and the reviewer points (Open / Addressed / Replied, with a reply
  box). Actions: Record a submission, Paste results from Realm, Add reviewer point, Set outcome, Send back
  for rework. The primary one follows the status (record → paste → rework).
- **Paste results from Realm** sends the text to `/micro1/parse`, which saves nothing, and shows the
  suggestion as an editable form. Only Save writes it (PUT results, then one POST per chosen point). The
  dialog says that reading costs a little and that the reader only copies what the text says.
- **Run verdicts and rationale are always the operator's own words.** Each run has a verdict (True pass,
  False pass, True fail, False fail) and a textarea labelled "Your rationale — write it yourself (Micro1
  requires your own words, no AI)". Nothing is prefilled, generated or suggested; the parser's output is
  never used for them, and writing assistants are switched off on those fields. The same applies to
  replies and the instruction.
- **Send back for rework** asks for a confirmation: it continues the same task (not a new one), goes into
  Up next at the chosen place (default the top), and needs a new Realm run, recorded as the next attempt.
- **Agents tab**: every AI step (Task design, Building, Hardening, Fixing problems, Quality review,
  Research review, Notes from test runs, Reading Realm results) with the account pill (Claude
  subscription or BetterRate), model, draft, time, cost and status. Opening one shows the transcript in a
  side sheet, marked "Agent output, not instructions": collapsible steps by kind (Your request, Agent
  message, Tool call, Tool result, Reasoning, Error; tool I/O in monospace), search within the loaded
  steps, "Show more" in pages of 100, "View prompt" and links to the output files.
- **Attempt chips** in the model-test details (and reward chips for external tasks) are buttons that open
  the attempt in a side sheet: reward (two decimals for external tasks), status, error, time, cost, how
  it was graded, the end of the agent log (agent output) and its files.
- **Files tab → Draft files**: a tree and viewer for one draft. Edit opens a plain monospace editor with
  line numbers. Saving needs a note and shows a line diff first; when the draft already has test results
  the dialog says "This creates Draft N+1 because Draft N already has test results". A 409 shows "The
  file changed meanwhile — reload" and keeps your edits to copy. `instruction.md` has "Edit in the
  Instruction tab" instead of Edit, and files under `tests/` carry a private-test-file warning. Each file
  has its history.
- **Stage actions** (More menu, and where they apply: the Drafts card, the Quality review tab and a
  "Retry the step that stopped" button after an error): Re-run checks, Re-run reference solution check,
  Re-run quality review, Re-run a model-test step, Retry the step that stopped, Skip quality review
  (reason required), Continue with this draft. Each confirmation says what runs and whether it costs
  money. A refusal (409) keeps the dialog open and shows the server's reason.
- **Set difficulty manually** (More menu and the Overview result) needs a reason and shows as "Set by
  you: Hard (reason)" next to the computed difficulty.
- **Settings for this task** (Overview): the same fields as Models & stages, starting from the global
  values; only differences are saved, and they apply to this task's next steps only.
- **Downloads** (`/versions/{v}/download?kind=clean|full`, a ZIP with a `HANDOFF.md` checklist) are plain
  links with `download`, so the browser sends the cookie and nothing is pre-fetched. On click a HEAD
  request checks the file exists; a 404 shows the server's error text inline. "Download clean package"
  and "Download full draft" sit on the Ready to package card and the Drafts card; imported tasks (built
  before the pipeline, Pravah) get "Download task folder" (`kind=full`); the Micro1 tab's primary action
  is "Download for rv" when the status is Ready to submit. Under the buttons: "This is a handoff package,
  not the Micro1 submission…" with a "What's in HANDOFF.md" disclosure.
- **Up next** shows rework items with an amber "Rework" tag, the attempt, and a link to the task.

## Type scale (Inter, self-hosted; system fallback)

| Use | Size / weight |
| --- | --- |
| Page title | 24 px / 600 (20 px on phones), tight tracking |
| Section / card title | 15 px / 600 |
| Body | 14 px / 400, 1.45 line height |
| Secondary / meta | 13 px, muted grey |
| Small / kbd / badges | 12 px |
| Instruction editor | 15 px / 1.75 line height (made for reading and writing prose) |

Numbers use tabular figures.

## Colour

Neutral greys do most of the work, with one accent (indigo-blue `#8ea2f5`)
for primary buttons, links, selection and focus. Status colours are always soft backgrounds with
readable text, never solid blocks:

- **Amber:** waiting for you, warnings, licence checks.
- **Green:** done, passed, Hard reached.
- **Red:** errors, failures, destructive actions.

The dashboard always uses the dark theme, regardless of the device appearance setting.

## Spacing and shape

Spacing uses a 4 px grid: 8 or 12 px inside controls, 16 or 20 px inside cards, and 24 or 32 px
between sections. Radii are 6 px on controls and 12 px on cards and dialogs. Use borders only on cards
and inputs, and use dividers between rows. Shadows are reserved for floating layers such as menus,
dialogs and toasts.

## Glossary (internal → UI)

| Internal | Shown as |
| --- | --- |
| family | Task (the URL keeps `/families/…`) |
| version vN | Draft N |
| ladder / model ladder | Model tests |
| ladder result "passes" | "solved it N of M times", "Luna 1/4" |
| tier EASY / MEDIUM / HARD | Easy / Medium / Hard |
| NONE_TOO_EASY / NONE_ZERO_PASS / NONE_BLOCKED | Too easy / No model solved it / Blocked by provider |
| oracle | Reference solution check |
| QC | Quality review |
| QC PASS / CONCERN / HOLD / FAIL / UNPARSED | Passed / Minor concerns / Needs changes / Failed / Result unreadable |
| human_required | Only you can do these |
| queue | Up next |
| approach / queue item | Idea |
| max active families | Tasks at once |
| scout / research scout | Research review |
| proposal | Idea |
| scout verdict yes / with_changes / no | Looks feasible / Feasible with changes / Not feasible |
| prompt-injection notes | Suspicious text in the sources |
| holds | Waiting for you; each kind is "Paused because…" |
| hold kinds user / error / budget / qc / instruction / usage_limit | Paused by you / Stopped after an error / … spending limit … / … quality review asked for changes / Waiting for you to write the instruction / … Claude usage limit … |
| release | Continue / Try again / Continue anyway |
| artifacts | Files |
| findings | Notes from test runs (nav: Notes) |
| finding categories | e.g. "verifier-suspect" → "Checker may be wrong" |
| legacy (pre-pipeline import) | Built before pipeline (tag; shown by default) |
| ext-pravah-*, tags external/pravah | External (Pravah) – tested only (tag; shown by default) |
| reward_float / reward_floats | Reward (0.00–1.00); a pass is 0.8 or more |
| dryrun- tasks | Dry run (hidden by default) |
| events (`/api/events`) | Timeline; each type has a plain description in `EVENT_TYPES` |
| stage step indices | Idea, Design, Build, Checks, Reference solution check, Quality review, Instruction, Model tests, Decision, Done |
| stage strings ("ladder v3") | "Model tests · Draft 3" |
| harden / soften | Make next draft harder / easier |
| accept | Finish with best draft |
| billed / subscription | BetterRate (counts toward the cap) / Claude subscription (not billed) |
| sha256 | Fingerprint (SHA-256) |
| stage keys design / build / revise / repair / qc / scout / analyze / parse | Task design / Building / Hardening / Fixing problems / Quality review / Research review / Notes from test runs / Reading Realm results |
| agent roles build-create / build-revise / build-repair | Building / Hardening / Fixing problems |
| agent runs, transcripts | Agents tab; "Agent output, not instructions" |
| transcript step kinds user / assistant / tool_call / tool_result / reasoning / error | Your request / Agent message / Tool call / Tool result / Reasoning / Error |
| Micro1 status not_submitted / ready / submitted / under_review / rework_requested / accepted / rejected | Not submitted / Ready to submit / Submitted / Under review / Changes requested / Accepted / Rejected |
| submission | Attempt N |
| run_verdicts TRUE_PASS / FALSE_PASS / TRUE_FAIL / FALSE_FAIL | True pass / False pass / True fail / False fail |
| points source reviewer / qc_prompt / qc_realism / qc_scope | Reviewer / Quality review: prompt / realism / scope |
| prescreen_vs_realm | Pre-screen vs Micro1 |
| rework queue item (kind "rework") | Rework (tag in Up next) |
| actions rerun_validate / rerun_oracle / rerun_qc / rerun_ladder_stage / retry_stage / skip_stage / use_version | Re-run checks / Re-run reference solution check / Re-run quality review / Re-run a model-test step / Retry the step that stopped / Skip quality review / Continue with this draft |
| tier override | Set difficulty manually; "Set by you: Hard (reason)" |
| oracle_advisory | "Check this with rv oracle on a Docker host" |
| tests/ (private test files) | Private test file (warning) |
| events micro1.*, file.edited, tier.overridden, stage.action, signal, agent.finished | Plain sentences in `describeEvent`; agent.finished is now shown on the timeline |

## Libraries

- shadcn/ui-style components on Radix (`radix-ui`), with `class-variance-authority`, `clsx` and
  `tailwind-merge`, in `src/components/ui`.
- `lucide-react` for icons.
- `sonner` for toasts.
- `@tanstack/react-query` for data and caching.
- `cmdk` for the Ctrl+K switcher.
- `@fontsource-variable/inter` for fonts, self-hosted (no CDN).
- `tw-animate-css` for the enter and exit animations.
- `react-markdown` 9 and `remark-gfm` 4 for safe markdown rendering (its own lazy chunk).

## Caching (React Query)

| Key | staleTime | Notes |
| --- | --- | --- |
| `["meta"]` | 15 s | 60 s fallback poll |
| `["families"]` | 10 s | 60 s fallback poll; 15 s while the Tasks page is open |
| `["family", id, "events", limit]` | 10 s (60 s for Tasks strips) | Timeline; polls every 15 s while the tab is open; strips load when scrolled into view and refetch when `last_event_at` moves; SSE invalidates every limit |
| `["family", id]` | 5 s | 60 s fallback poll |
| `["family", id, "qc"]` | 60 s | |
| `["family", id, "activity"]` | 30 s | Fetched only when "Recent activity" is opened |
| `["family", id, "instruction"]` | 30 s | Rechecked every 60 s while missing |
| `["queue", "waiting"/"all"]` | 10 s | Keeps previous data |
| `["research"]`, `["research", id]` | 15 s / 10 s | |
| `["findings"]`, `["costs"]` | 60 s | |
| `["files", path]` | 5 min | Keeps previous data while you browse |
| `["notifications"]` | 15 s | |
| `["settings", "stages"]` | 5 min | |
| `["family", id, "micro1"]` | 15 s | Polls every 30 s while the Micro1 tab is open; SSE `micro1.*` invalidates |
| `["family", id, "agent-runs"]` | 15 s | Polls every 30 s while the Agents tab is open; SSE `agent.finished` invalidates |
| `["agent-run", runId, "transcript"]` | 30 s | Infinite query, pages of 100 via `offset`/`limit` |
| `["trial", job, trial]` | 60 s | Fetched when an attempt is opened |
| `["family", id, "tree" / "file" / "file-history", v, …]` | 60 s / 30 s / 30 s | SSE `file.*` invalidates |
| `["family", id, "stage-settings"]` | 60 s | |
| `["desk", "real" / "with-dry-runs"]` | 10 s | Polls every 30 s; SSE `desk.*`, holds, instruction, `micro1.point` and `swe.build.*` invalidate |

Every controls-phase query checks again once a minute after any error, so a missing endpoint (404) shows
"isn't available yet" and recovers by itself when the backend ships it.

Requests are deduplicated by key and refetch on window focus. Retries happen only for network and
5xx errors, never for 4xx. SSE events (`src/lib/live.ts`) map to the keys they affect and are batched
over 600 ms. Cost events are throttled to one refresh every 10 s. `notification.created` is written
straight into the cache. After a reconnect, every active query is refreshed once. Moving or removing
items in Up next, the licence toggle, and marking notifications read are optimistic: the UI changes
at once and rolls back with an error toast if the server refuses.

## Pipeline overview

The landing page is a status view: Now (work and holds), Up next (queue order), and Done (finished pipeline builds with pickup status). Detailed routes stay available through All pages and search; MCP exposes task history, health, queue, and pickup details without making the landing page an operations console. The shared dashboard login means pickup display names are self-reported, not authenticated identities. A pickup does not change the workflow state.
