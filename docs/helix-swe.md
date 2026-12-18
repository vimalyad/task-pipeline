# swe_multimodal (Helix) pipeline

One implementation in `worker/pipeline_worker/swe/`, with two front ends that run the same code:

| Front end | Who uses it | What it runs |
| --- | --- | --- |
| `POST /api/swe/build {pr}`, `POST /api/swe/resume {task_dir}`, `GET /api/swe/runs` | the dashboard (`web/src/pages/swe.tsx`) | `SweBuildWorkflow` -> the Python `SweBuild` activity -> `swe.run.run()` |
| `bin/pipeline helix <command>` | the operator, by hand | `swe.cli` -> the same `swe.run.run()` for `build`/`resume`, and the other `swe` modules for the rest |

`bin/pipeline helix` is the only command-line entry point; the `python -m pipeline_worker.swe.*` module CLIs are gone.
It runs the code next to the script with the worker's venv, so `bin/pipeline` in a worktree runs that worktree's code.

The platform connector is `worker/pipeline_worker/platforms/helix.py`. Every platform action goes through
`platforms.call()` and the profile's `[human.actions]`: download, checks, feedback and status run on their own; upload,
author and run_eval wait for a person's `--approved`; claim, submit and seeded-idea listing are not CLI capabilities and
always become desk items.

## Before the first build

- **The task template** is the platform's material and is not in this repository. Copy the files of a freshly
  downloaded task (or the template the platform provides) to `~/helix-work/_template/` on the workspace, keeping the
  placeholders (`__ID__` in `task.toml`, the empty `environment/repo/`, `environment/media/.template-placeholder`).
  `PIPELINE_SWE_TEMPLATE` overrides the path. The build refuses to start without it.
- **Data**: ledgers, caches and the connector log go to `~/pipeline/data/helix/` (the live data dir).
  Set `PIPELINE_SWE_DATA=<dir>` to keep a worktree run's data elsewhere.
- **Per-task work**: `~/helix-work/<task>/` holds everything that must stay out of the task: `build.json` (run
  state), `checks/`, `capture/` (the recipe), `capture-runs/`, `capture.json` (provenance), `prescreen/`, `study/`
  and `desk.md`.

## Commands

| Command | What it does |
| --- | --- |
| `pipeline helix build <pr> --out <dir>` | Resolve the merged PR, check the PR ledger, scaffold `<dir>` from the template, vendor the repo at the merge base, split the diff (tests, fix, dropped changelog), fill the Dockerfile deps block and `tests/config.json`, run the grading harness at base and at gold (gold twice: flaky tests drop out), grow the graded set with nearby test files, add F2P docstrings, run the Harbor oracle and the machine QC, and write the study facts. Stops at the media hold. `--engine plain` (default) lets a gateway model fix the deps block and the test command; `--engine none` runs no model. |
| `pipeline helix resume <dir>` | After the media is accepted: QC with media, then the next human hold. |
| `pipeline helix check <dir>` | Grading-ID linter, every deterministic `rv check` stage on its own with the profile's waivers, and the media checks. Checks that only wait for the person's own text are listed separately and do not count as failures. Opt-in: `--llm-backend claude-code` (rv judges through the gateway: pipeline work), `--probe` (rv probe with Claude Code on Bedrock, never the gateway, because a probe measures a model; not yet run live), `--oracle` (Harbor on local Docker). rv's default judge and probe mode is never used. |
| `pipeline helix capture <dir>` | Runs the recipe in `~/helix-work/<task>/capture/` (see below) and stores the run. Nothing enters the task yet. |
| `pipeline helix capture <dir> --accept "<what it shows>"` | After you looked at every file: copies the run's media into `environment/media/`, sets `media_types`, and writes `capture.json`. |
| `pipeline helix prescreen <dir> [--smoke]` | Harbor on Daytona with Bedrock models only (see below). |
| `pipeline helix study <dir>` | The study pack in `~/helix-work/<task>/study/`. |
| `pipeline helix desk <dir>` | What is left for the person, with evidence, in `desk.md`. |
| `pipeline helix feedback --task <label> [--checks <file>] [--feedback <file>]` | Normalize saved results to human-only desk items on stdout, entirely offline. |
| `pipeline helix ideas` | Ranks cached seeded ideas from the data dir. |
| `pipeline helix status` | Read-only `helix status`, account IDs masked. |
| `pipeline helix claim|upload|submit <ref> [--approved]` | Desk items unless a person approves that exact call; claim and submit stay desk items. `claim` first picks the idea (see Picks). |
| `pipeline helix release <ref> [--by NAME] [--note TEXT] [--force]` | Drops a pick. Only its picker can release it unless `--force` is given (the release is logged as forced). |
| `pipeline helix picks [--log N] [--json]` | Who picked which idea or PR and since when, plus the last N lines of the pick log. |

### Picks

A task is one seeded idea, which means one upstream PR. Picking marks it as yours so that two people don't claim or
build the same one. Every pick path calls the same function, `swe.picks.pick()`:

| Path | Source in the log | Picker |
| --- | --- | --- |
| `pipeline helix claim <idea>` | `cli:claim` | `--by NAME`, else `$PIPELINE_PICKER`, else `user@host` |
| `pipeline helix build <pr>` (through `swe.run.run`) | `cli:build` | the same as `claim` |
| `POST /api/swe/build {pr, picked_by?, force?}` (the dashboard's SWE page) | `dashboard:swe-build`, then `worker:swe-build` when the activity starts | the "Your name" field, else the actor (`human (dashboard)`, or `mcp:<client>`) |

- **Key.** The PR identity `owner/repo#num`. An idea's file name, its slug, its PR URL and `owner/repo#num` all resolve to
  the same key through the cached ideas in `<data>/ideas/`. A ref that matches no PR and no cached idea becomes
  `idea:<ref>`.
- **Conflicts.** If someone else already holds the pick, the new pick is refused and the refusal is logged. The CLI
  exits 3, the API answers 409 with `{error, mark}`, and a build stops before `resolve`. `--force-pick` (CLI) or
  `{force: true}` (API) takes the pick over, and the log records it as a `takeover` together with the previous holder.
  If the same person picks again, the log records a `repick` and the original time is kept. Resuming a build is not a
  pick.
- **Release.** Use `pipeline helix release`, `POST /api/swe/picks/release {ref, picked_by?, force?, note?}`, or the
  Release button on the dashboard (which asks for confirmation and forces the release when you are not the picker).
- **Where it shows.** The SWE page's "Picked" card, `GET /api/swe/picks?limit=` (`{marks, log}`), `pipeline helix picks`,
  and the Picked column in `pipeline helix ideas`, `ranked.md` and `ranked.json` (`picked`).
- **Storage.** Picks live in the swe data dir, next to the other ledgers: `<data>/picks/marks.json` holds the current
  marks and is rewritten atomically under an `flock`. `<data>/picks/picks.jsonl` is append-only, with one line for each
  `pick`, `repick`, `refused`, `takeover`, `release` and `release_refused`. Each line has `ts` (UTC ISO), `action`,
  `key`, `picker`, `source`, `identity` (names and ids only: user, host, pid, ssh client address, actor, client IP,
  request id), `task` (ref, idea slug, file and title), `context`, plus `held_by` or `previous` and `note` where they
  apply. Token-shaped strings are masked, and the code never reads a secret. The API never writes these files. It
  runs `python -m pipeline_worker.swe.picks` (JSON in, JSON out) with `PIPELINE_SWE_DATA=<data-dir>/helix`, so the
  module writes where `GET /api/swe/picks` reads.

### Offline feedback intake

Pass at least one file. `--checks` accepts schema-1 `stage: "all"` check data, either as a bare object or in a
successful JSON envelope. It reads only the last run, which must be finished and non-empty. Failed, blocked and
errored checks become review items; passed and skipped checks do not. `--feedback` accepts a JSON array of
`{"source": "reviewer", "text": "Explain the empty state", "who_can_act": "human"}` objects. A known input route is
required, but all output is human-only regardless of that input route. Select files for the same task and reuse the
same unique local label for that task; intake does not contact the platform to confirm their association.

The JSON report includes `desk_source` and normalized `DeskItem` objects. Like the Desk interface, the stable key is
`(desk_source, kind, file_or_field)`. Check identity is based on stage, group and check name, not run IDs, diagnostics
or status. Repeated checks with the same status combine distinct diagnostics; conflicting statuses are an input
error. Feedback identity is based on source and text, with outer whitespace and line endings normalized. Edited
feedback has a new identity. Check and feedback keys are separate: don't supply the same checks a second time as
review points. Each report is a snapshot, not a queue; missing items are not automatically resolved.

Exit 0 means a report was generated, not that checks passed. Invalid or unsupported input returns exit 2 with a
file or field error on stderr and no report, even if the other input was valid. No Desk storage, task changes,
platform calls or rework are performed. Reports can include the input's diagnostic and review text verbatim; keep
saved inputs and reports private and outside the public checkout.

## Capture recipes

A recipe is a folder outside the task:

- `inside.sh` (required) runs inside the container as `bash /capture/inside.sh` and writes the media into `/output`.
- `Dockerfile` (optional) adds capture tools to the task image. It must start with `ARG TASK_IMAGE` and
  `FROM ${TASK_IMAGE}`, have no other `FROM`, and never `COPY` or `ADD`, so `/app` stays the repository at the base
  commit exactly as the task image holds it.

The toolkit starts the container itself: `--network none`, read-only root with tmpfs scratch space (`HOME=/tmp`),
the host's unprivileged user, all capabilities dropped, no new privileges, a process limit and the profile's
`[capture]` CPU and memory caps. Only `/output` is writable. Run as root without capabilities, xterm exits before
starting its command, which is why the container runs as the host user. Each run records the base commit, image IDs, recipe hashes, the container command, the log (with error
markers such as tracebacks flagged) and the output hashes. The media checks (limits, names, real file type) run on the
outputs; a run that fails them cannot be accepted. A file check cannot tell a bug from a launcher-error screen, so a
person must look at the files and say what they show before `--accept` files them; a PNG that is almost one colour
is flagged as a likely empty screen.

## Prescreen

- Stages come from the profile: frontier opus x4, no_media opus x2 (media stripped, instruction unchanged), cheap
  haiku x4; `--smoke` runs one of each. luna has no usable provider and is recorded as skipped.
- The Harbor process gets only PATH/HOME, the Daytona key, the Bedrock key and the region; any variable that would route
  model traffic elsewhere (the gateway included) makes it refuse to start.
- Every trial's tokens are priced with the profile's `[prescreen.prices]` (conservative list prices) into
  `bedrock-ledger.jsonl`; a run refuses to start when spent + projected passes `budget_usd`.
- Each Daytona sandbox carries `pipeline.owner=helix-prescreen`, `pipeline.run=<run id>` and `pipeline.job=<job>`; a job
  deletes its own sandboxes when it ends, and the run sweeps every sandbox it labelled at the end.
- The instruction screened is `instruction.md` when the person has written it, else the study draft with its label
  removed (for rehearsals only).

## Study pack

`task_explainer.md`, `instruction.draft.md`, `reasoning.draft.md` and `rollouts.draft.md`, written through the gateway
from a read-only facts folder, plus the deterministic `instruction.facts.md` and `reasoning.facts.md` that every build
writes. Every file starts with "Study draft, not for submission". Writing one inside any task folder is refused, and
`upload` refuses a task folder that contains the label or a draft's file name.

## What still needs the platform account

Claiming an idea, downloading the claimed task (`helix task download` writes the task folder the person edits), the
recorded `helix task author` sessions, `helix task upload`, the platform's own checks and Evaluation rollouts, the
person's instruction, Reasoning answers, media-origin note and rollout analysis, and Submit. The pipeline prepares
evidence for each of these on the desk and acts only on an approved call.
