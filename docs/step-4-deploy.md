# Deploy Step 4: Realm profiles

**Approval required.** This is a maintenance procedure, not a record of a deploy. Do not run the merge, rebuild, or dry-run commands until the owner approves them. Do not restart or run the publisher, call Realm, or release any real hold as part of this procedure.

## Before

1. In the `evals-task` workspace, inspect `git -C ~/pipeline status --short` and `git -C ~/pipeline-wt/realm status --short`. **Stop if either checkout is dirty or if `main` advanced.** At verification, `main` was at `25f35a5` but had unrelated local edits and untracked files. Have their owner preserve and move them first; do not stash, clean or overwrite them yourself. If `main` advanced, integrate and verify again on the branch before approval.
2. Save a private snapshot outside git (`umask 077`) and record the old commit, tracked config hash and deployed jar hash. Save the old jar and `web/dist` separately for rollback. Take an approved Postgres backup and verify it can be read with `pg_restore --list`. Never dump service environments or credentials into the snapshot. Keep the backup restricted; it contains task data.

   ```bash
   cd ~/pipeline
   umask 077
   SNAP=$(mktemp -d "$HOME/step4-before.XXXXXX")
   git rev-parse HEAD > "$SNAP/main-before"
   sha256sum config/pipeline.toml api/target/pipeline-api.jar > "$SNAP/hashes"
   cp api/target/pipeline-api.jar "$SNAP/"
   cp -a web/dist "$SNAP/web-dist"
   sudo -n -u postgres pg_dump -Fc -d pipeline > "$SNAP/pipeline.dump"
   pg_restore --list "$SNAP/pipeline.dump" >/dev/null
   ```

3. Record families, holds, queue, settings, migration versions, and the billed ledger total. Capture settings hashes rather than potentially sensitive values; record the three operational controls separately. Use the local Postgres account and a read-only transaction:

   ```bash
   sudo -n -u postgres psql -X -v ON_ERROR_STOP=1 -d pipeline > "$SNAP/state-before" <<'SQL'
   begin read only;
   select id, status, stage, paused, holds, tier, best_version, legacy, dryrun from families order by id;
   select id, kind, family_id, position, status, licence_confirmed, dryrun from approach_queue order by id;
   select key, md5(value) as value_digest from settings order by key;
   select key, value from settings where key in ('global_paused','queue_intake_paused','max_active_families') order by key;
   select version, success from flyway_schema_history order by installed_rank;
   select count(*), coalesce(sum(usd), 0) from costs where billed;
   rollback;
   SQL
   /opt/pipeline-tools/temporal workflow list --query 'ExecutionStatus="Running"' -o json > "$SNAP/open-before.json"
   systemctl list-units --all 'pipeline-*' postgresql.service 'publisher*' > "$SNAP/services-before"
   systemctl show -p ActiveState,SubState,MainPID,ActiveEnterTimestamp pipeline-api pipeline-worker pipeline-instruction-drafter > "$SNAP/restart-before"
   ```

4. **Go/no-go:** real intake must remain paused, real workflows must remain held at safe boundaries, and no build, Harbor job, authoring process, or in-flight work may be interrupted. Run `~/pipeline/bin/pipeline quiet` and inspect workflow/service activity. Wait if quiet fails; do not use `--force` as a substitute for quiescence. Verify the publisher is not in a step that depends on the API during the restart, without contacting Realm. At verification the global pause flag was **false**, intake was paused, and the three real runs had individual holds (two user, one error). Do not infer today's state from that snapshot. Re-run read-only replay on the worktree jar if histories have moved, including all open runs and up to 20 retained closed runs.

## Approved deployment only

```bash
cd ~/pipeline
set -e
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "$(cat "$SNAP/main-before")"
git merge --ff-only realm-profile
./bin/pipeline rebuild --force
```

`--force` is needed **if the held real families still exist**: the rebuild guard counts unfinished families even if they are paused or held. If none remain and the system is quiet, use `./bin/pipeline rebuild` instead. With held workflows, use force only after the go/no-go checks above pass: Step 4 changes no workflow code, all available open histories replayed, and the two schema migrations are additive. Force also bypasses the quiet guard; it cannot make an active job safe to interrupt. The helper rebuilds the web/API and syncs the worker, then restarts the API, worker and instruction drafter; it does not restart Temporal, Kafka or Postgres. Flyway runs when the API starts. Do not change `config/pipeline.toml` for this deployment.

## After

- Check the three restarted services and local API readiness, and check the other services stayed up. Review API startup for Flyway V10/V11 success, schema or consumer errors, and unexpected notification errors, without copying secrets from logs. Confirm the config hash equals the before hash and the deployed jar is the new build.
- Repeat the state and open-workflow snapshots above. Compare run IDs, statuses, holds, tier, queue, settings and billed spend. Do not release holds, start real families or open Realm for a smoke check. Confirm existing families remain unpinned, and that preexisting submissions have `platform='realm'` and `external_id` equal to `realm_task_id`. Check authenticated `GET /api/families`, `GET /api/families/{id}/micro1` and `GET /api/lessons/calibration` with normal operator access; do not print credentials.
- Run `./bin/pipeline replay --running --closed 20`. Once an authorized mock family is run, check its `profile_id`, 64-character hash, archived profile, and that each `tier.decided` has a `tier.shadow` with `match=true`. Watch for `profile.pin_failed`, `tier.shadow_error` and `tier.shadow_mismatch`. The Java tier is still authoritative. A missing or incorrect shadow is a reason to investigate, not to release a hold.

## Dry-run allowlist

Dry run was disabled during Step 4. Leave it disabled for this deploy unless the owner separately approves a supervised test window (or run the scenarios on an isolated copy). For an approved live-host test window, confirm a real global pause is already in place and preserve the intake pause; do not toggle either as part of the scenarios. If `[dryrun] enabled` is off, get separate approval to temporarily enable just that setting and restore it afterward. Run only named scenarios, one command at a time, and compare against `data/baseline/2026-12-10/dryrun-not-run.json` and the state snapshot. Start with `./bin/pipeline dryrun happy`. Inspect the printed checks and the exact results JSON path it reports before running another scenario. The driver can exit zero even if checks failed. The full allowlist is:

```text
happy too_easy infra timeout_fail inconclusive drop budget always3
snapshot_fallback snapshot_switch controls_edit controls_retry controls_skip controls_rerun
qc_datasource qc_pregate repair_from_hold qc_stop zero_pass accept_finalize finalize_package
```

These target mock families (or pure checks) and do not restart services, press global controls, spend model/Daytona money, or change real families. `timeout_fail` had a pre-existing failing oracle replacement assertion; record it separately and do not treat it as a pass. `licence`, `resume` and `micro1_loop` use mock data and dry-run queue items; only run them separately if approved to exercise the shared queue, with a real pause already in place. A real rework queue item can cause false failures in the `licence` and `micro1_loop` assertions. Use the dedicated replay command for read-only history checks.

**Do not run the default suite or aliases.** Exclude `kill_worker`, `kafka`, `real_oracle`, `health_restart`, `health_refuse` and `qc_hold`. The last calls the dry-run-scoped global pause/resume endpoints, not the real setting, but is still excluded here. `controls_views` audits a download against a real legacy family. Exclude `sandbox` and `sudo_secrets` for this deployment window (these test secret isolation), `agent_stdin` (reads existing transcripts for checks), `library` and `lessons_loop` (use shared library/lessons data), and the drafter and provider-limit scenarios (extra dependencies or controls not needed for this smoke test). Never run publisher scenarios against real services.

## Rollback

Keep intake and real families held. If the merge has not happened, stop there. If the deployed services start but checks fail, restore the pre-deploy software, not the database. The additive schema can stay: the old jar validated the migrated scratch DB, treated V10/V11 as future migrations, and could still record a Realm submission. The old writer leaves `external_id` NULL on new rows; the Step 4 API falls back to `realm_task_id` when it returns.

For an approved rollback, first confirm no unrelated commits or worktree edits have appeared. Revert the Step 4 commits in reverse order without rewriting history, **retaining the two migration files** so future builds keep the applied Flyway history. Check that the resulting diff from the saved commit contains just those migrations. Restore the backed-up jar and dashboard if rebuilding is not safe; otherwise build and restart only the same three services in the approved quiet window.

```bash
cd ~/pipeline
BEFORE=$(cat "$SNAP/main-before")
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "$(git rev-parse realm-profile)"
git revert --no-commit $(git rev-list "$BEFORE"..HEAD)
git restore --source=HEAD --staged --worktree -- \
  api/src/main/resources/db/migration/V10__family_profile.sql \
  api/src/main/resources/db/migration/V11__submission_platform.sql
git commit -m 'Roll back Realm profile integration and retain applied migrations'
# After rechecking the quiet window and holds, if unfinished real families remain:
./bin/pipeline rebuild --force
```

If restoring the old artifacts instead, stop only the API, worker and drafter in the approved window, restore the backed-up jar and `web/dist` with the old source, and start those same services. Recheck the before snapshot and replay. Do not drop columns, delete Flyway history, or restore an old dump over live data on routine rollback. If a migration partially fails or data needs restoration, stop and agree a separate database recovery plan that accounts for events and writes since the backup.
