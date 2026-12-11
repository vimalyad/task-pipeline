# Daytona sandboxes: labels, lifetime and cleanup

The Daytona organisation is shared with other projects. Some of them also run Harbor, with the same `vN__xxxxxxx` trial
naming as ours, so a sandbox's `harbor.session_id` or name never proves it is ours. A sandbox is ours only when it carries
the labels below. Every piece of code that creates Daytona sandboxes for this pipeline must set them, and every cleanup
must find sandboxes by them.

## Label convention

| Key | Value | Notes |
|---|---|---|
| `task-pipeline.managed` | `true` | Present on every sandbox we create. A cleanup never deletes a sandbox without it. |
| `task-pipeline.source` | the component that created it | `harbor-run` for RunStage (`worker/pipeline_worker/harbor_runs.py`). Other code picks its own value, e.g. `helix-prescreen`. |
| `task-pipeline.family` | family id | Set when the sandbox belongs to a family. |
| `task-pipeline.job` | Harbor job name | The `--job-name` of the run. |

Value rules (`harbor_runs.label_value`):
- only `A-Z a-z 0-9 . _ -`, starting and ending with a letter or digit, at most 63 characters;
- a value that does not fit as is (job names reach 74 characters) keeps a readable prefix and ends in `-` plus the first
  8 hex digits of the SHA-256 of the full value, so it stays unique and is the same every time.

Daytona's documented limits are 100 labels per sandbox and 512 bytes per value. The rules above are stricter on purpose:
63 characters is the longest value seen in the organisation and keeps us safe under any Kubernetes-style check. A Harbor
sandbox carries 9 labels: our 4, Harbor's `harbor.managed`, `harbor.environment_name`, `harbor.session_id` and
`harbor.instance_id`, and Daytona's `code-toolbox-language`. Harbor refuses user labels with its own `harbor.*` keys.

## Creating sandboxes through Harbor (0.27)

Harbor's Daytona environment takes everything as `--ek key=value`, with the value parsed as JSON:

```
--ek labels='{"task-pipeline.family":"<fid>","task-pipeline.job":"<job>","task-pipeline.managed":"true","task-pipeline.source":"harbor-run"}'
--ek auto_stop_interval_mins=30 --ek auto_delete_interval_mins=0 --ek ttl_minutes=360
```

In Python, `harbor_runs.daytona_ek(harbor_runs.sandbox_labels(job, family_id, source="..."))` returns exactly these
arguments, with the lifetime values read from `[harbor]` in `config/pipeline.toml`.

Lifetime (Harbor 0.27, `harbor/environments/daytona/environment.py`):
- `auto_stop_interval_mins` (ours: `[harbor] sandbox_auto_stop_min`, 30): Daytona stops an idle sandbox after this many
  minutes, and with `auto_delete_interval_mins=0` a stop deletes it. While Harbor owns a sandbox, its keepalive refreshes
  activity every minute, so a live trial is never stopped.
- `ttl_minutes` (ours: `[harbor] sandbox_ttl_min`, 360): Daytona destroys the sandbox this long after the TTL was last set,
  in any state, including stuck in creation or error. Harbor re-arms it every `min(60, ttl/4)` minutes while it owns the
  sandbox, so it only fires once Harbor is gone.
- When the worker dies, systemd kills Harbor with it, the keepalive stops, and Daytona removes the sandbox within the
  auto-stop interval (or the TTL for one that never started).
- Harbor's own defaults are 15 minutes and 24 hours. We pass the values explicitly so a Harbor upgrade cannot change them.

## Cleaning up

Rules for any cleanup of our sandboxes:
- List with the server-side filter `GET /api/sandbox?labels=<JSON>&includeErroredDeleted=true`, following `nextCursor`.
  Without `includeErroredDeleted` the API hides sandboxes whose delete errored, which is exactly a leak.
- The filter always includes `task-pipeline.managed=true` and a `task-pipeline.source`; never list the whole organisation.
- Re-check the labels of every returned sandbox before deleting it, in case the server ignored the filter.
- Any non-2xx listing response is an error, never an empty result.
- A delete answered with 2xx or 404 is done. A sandbox already in state `destroying` is pending. Anything else is a failure:
  record it and retry later, never drop it.
- Each source cleans up its own sandboxes. The RunStage cleanup and the sweeper touch only `source=harbor-run`.

What the RunStage code does (`harbor_runs.py`):
- End of every job and adoption of an interrupted one: delete the job's sandboxes (`task-pipeline.job`). Failures go to a
  `sandboxes.cleanup_failed` event and the stage carries on.
- `CleanupFamily`: deletes every sandbox with the family's label. `family.cleaned` records `sandboxes_found`,
  `sandboxes_deleted`, `sandboxes_gone`, `sandboxes_pending`, `sandbox_failures`, `snapshot_failures`, `errors` and `ok`.
  When `ok` is false the activity fails after emitting the event, so Temporal retries it; the workflow then carries on.
- Sweeper (`[harbor] sweep_every_min`): one filtered listing of all `harbor-run` sandboxes, then deletes those of finished
  jobs. A job is marked swept in `data/run/swept.json` only when every delete succeeded or returned 404, so failed deletes
  are retried on the next run. Failures and listing errors are reported in `sweeper.cleaned` (`ok: false`).

## Sandboxes created before this convention

Sandboxes created before the labels were deployed have none of them, so no cleanup finds them. Harbor 0.27 gave them its
default 15-minute auto-stop and 24-hour TTL, so they go away on their own. The 2026-12-10 audit
(`pipeline-data/ops/daytona-audit-2026-12-10/`) found none of ours in the organisation.
