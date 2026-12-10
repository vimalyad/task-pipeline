# Helix SWE Multimodal toolkit

Use the `bin/pipeline` in the `helix-toolkit` worktree on `evals-task`. These commands are standalone; they do not change the live workflow. Use a scratch task directory and keep logs and drafts outside it. The commands expect `rv`, Harbor, the Helix CLI, and Docker on the workspace.

| Command | What it does |
| --- | --- |
| `bin/pipeline helix ideas --offline --top 20` | Rank the cached seeded ideas. Full scores and reasons go to `~/pipeline/data/helix/ranking/`. Remove `--offline` to allow bounded, unauthenticated GitHub lookups. Framework, runtime, and capture estimates are heuristics. |
| `bin/pipeline helix build <public-pr-url> --task <slug> --out ~/helix-work/<slug>/task` | Scaffold a fresh task from the template, vendor the PR merge base without history, split the patch, and compare base and gold test logs in Docker. Inspect `build.json` for unresolved findings. A PR without usable tests needs separate authoring. The scratch authoring engine uses the gateway. |
| `bin/pipeline helix check <dir>` | Run the profile’s deterministic `rv` stages separately and a local Harbor oracle. Find the raw stages and normalized summary under `~/helix-work/<slug>/checks/`. Judges are opt-in with `--llm-backend claude-code`; the probe stage is not run. |
| `bin/pipeline helix capture <dir>` | Run the reviewed script at `~/helix-work/<slug>/capture/capture.sh`. It gets an empty `$OUT` directory, `$TASK_IMAGE`, and a scratch `$WORK`. Record the actual base app in an isolated container, emit `IMAGE <ref>` for each sibling image, and write PNG, MP4, WebM, or PDF to `$OUT`. Verify the output visually: the file checks cannot tell a bug reproduction from a launch-error screen. Provenance goes to `capture.json`, outside the task. |
| `bin/pipeline helix prescreen <dir> --smoke` | Plan or run one frontier, one no-media, and one cheap trial; omit `--smoke` for 4/2/4. Add `--dry-run` to avoid remote runs. The model path is Bedrock on Daytona, not the gateway. Luna is skipped. This integration has not been calibrated live; do not treat its decisions as release gates. Use fresh scratch space: the copy directories are reused by the current implementation. |
| `bin/pipeline helix study <dir>` | Prepare labelled drafts under `~/helix-work/<slug>/study/`. Do not copy them into the task or submit them. |
| `bin/pipeline helix desk <dir>` | Write `desk.md` and `desk.json` with tasks for the operator, pending approval, and evidence. |
| `bin/pipeline helix status` | Read the CLI status with account identifiers masked. |

`claim` and `submit` return desk items because the CLI does not support them. `upload <dir>` returns an approval item unless the person explicitly passes `--approved` for that exact download-linked task and revision. Do not approve an upload of a rehearsal copy. The recorded authoring adapter and Local evaluation adapter are separately approval-gated through the connector contract; they were not exercised against the live account. The `build --engine helix-author` option does not provide a live approval flag.

Before working on a real claim, confirm account authorization and platform rules, approve any download or references retrieval separately, and use recorded authoring for actual task edits. Review the exact media and diff before approving upload. The person must run the task and write their own instruction, Reasoning answers, media-origin note, and rollout analysis; the person clicks Submit.
