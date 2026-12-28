# Deployment: blue-green releases

The pipeline runs from a read-only release mounted at `/home/coder/pipeline`. Two release slots, **blue** and
**green**, take turns: one is live and the other is idle. `bin/deploy` builds and verifies a merged commit in the idle
slot, then switches the mount. The previous release stays in the other slot, so rolling back is one more switch. How
changes get merged is described in `CONTRIBUTING.md`.

## Layout

```
/home/coder/pipeline-deploy/
    blue/          git clone of github.com/vimalyad/task-pipeline, detached at one release and built in place
                   (worker/.venv, mcp/.venv, api/target, web/dist); .release marks it as a verified release
    green/         the other slot, same shape
    LIVE           "blue" or "green": the colour that is mounted (also at boot)
/home/coder/pipeline              empty folder: mount point of the live slot (bind mount, read-only)
/home/coder/pipeline/data         mount point of /home/coder/pipeline-data (bind mount, read-write)
/home/coder/pipeline-data         runtime data: tasks, jobs, store, Kafka log, Temporal DB, logs, Caddy state,
                                  deploy/history.jsonl
/home/coder/pipeline-dev          the development repository (what /home/coder/pipeline was before the switch-over)
/home/coder/pipeline-wt/<name>    worktrees of the development repository
```

**Why bind mounts and not a symlink.** The sandbox helper `pipeline-sbx`, the worker and the API all resolve paths
(`realpath`, `.resolve()`, `toRealPath()`) and compare them with `/home/coder/pipeline/...` prefixes. A symlink would
resolve to `/home/coder/pipeline-deploy/<colour>/...` and fail those checks. A bind mount keeps every path under
`/home/coder/pipeline`.

**The slots' own paths stay valid.** Each slot is built where it lives. The venvs, the MCP server's editable install
and the scripts' shebangs point into `/home/coder/pipeline-deploy/<colour>`, and those folders never move.

**What stays writable.** The live bind mount enforces read-only access to the release (`ro,nosuid,nodev`).
Its separate `data/` mount stays writable. Deploy keeps the slot's file modes when it goes live and restores owner
write access when preparing an older slot. `bin/deploy status` reports drift in the live tree.

**Release marker.** `.release` in a slot holds `commit`, `pr`, `deployed_at`, `deployed_by` and `via` (`init`,
`deploy` or `rollback`). It is written only after a switch has passed the health check, and removed as soon as a new
attempt starts rebuilding that slot. A slot with a marker whose checkout still matches it is a valid rollback target.

## The pieces

| File in the repository | Installed as | Purpose |
|---|---|---|
| `bin/deploy` | (run from any checkout) | `status`, `deploy`, `rollback`, `init` |
| `deploy/bluegreen/pipeline-live` | `/usr/local/sbin/pipeline-live` (root) | The mount helper. It accepts only `mount`, `switch blue\|green`, `status` and `umount`; every path is fixed inside it. |
| `deploy/bluegreen/systemd/pipeline-live.service` | `/etc/systemd/system/` | Oneshot unit with `RemainAfterExit`. At boot it runs `pipeline-live mount`, before every pipeline unit. |
| `deploy/bluegreen/systemd/<unit>.service.d/blue-green.conf` | `/etc/systemd/system/<unit>.service.d/` | Drop-ins, see below. |
| `.githooks/pre-commit`, `.githooks/pre-push` | (`core.hooksPath=.githooks`) | No commits on `main` or inside a slot, and no pushes to `main`. |

### What the helper does on `switch <colour>`

1. **Check the paths.** The slot, the data folder and the live mount point must be real directories, not symlinks.
   The slot must be a checkout, and its `data/` must be empty.
2. **Unmount the old view.** `umount -l` the data mount, then the live mount. Processes that still have files open in
   the old view (a timer run that is finishing, or the tunnel script) keep working.
3. **Mount the slot.** `mount --bind <slot> /home/coder/pipeline`, then `mount --make-private` and
   `mount -o remount,bind,ro,nosuid,nodev`. The mount is made private because the root mount on this host is shared.
   Without that, the data mount added next would also appear inside the slot folder itself.
4. **Mount the data.** `mount --bind /home/coder/pipeline-data /home/coder/pipeline/data`, then
   `mount --make-private`.
5. **Confirm and record.** Check by device and inode that the right folders are mounted and that the view is
   read-only. Only then is `LIVE` replaced atomically (temporary file, `fsync`, `rename`).

`mount` does the same for the colour in `LIVE`, or nothing if that colour is already mounted. `umount` removes both
mounts. `status` needs no root.

### The drop-ins

Every pipeline unit gets `Wants=pipeline-live.service` and `After=pipeline-live.service`: the API, worker, drafter,
MCP server, proxy, tunnel, Kafka, Temporal, and the health, lessons and watchdog services. That orders them after the
mounts at boot. It is `Wants=`, not `Requires=`, so stopping or restarting `pipeline-live.service` never stops or
restarts them (above all the tunnel, whose public URL would change). Some get more:

| Unit | Extra change | Why |
|---|---|---|
| `pipeline-worker` | `ExecStart=/home/coder/pipeline/worker/.venv/bin/python -m pipeline_worker.main`, plus `VIRTUAL_ENV` and `PATH` as `uv run` set them | `uv run` takes a lock in the venv and may sync it. The live view is read-only, and the venv is synced at build time. |
| `pipeline-proxy` | `XDG_DATA_HOME` and `XDG_CONFIG_HOME` set to `/home/coder/pipeline-data/caddy` | Caddy writes `instance.uuid` and `last_clean.json` there. They used to go to `mcp/.caddy` in the code tree. |
| `pipeline-kafka` | `--override log.dirs=/home/coder/pipeline-data/kafka`, `LOG_DIR=/home/coder/pipeline-data/logs/kafka` | `config/kafka.properties` has `log.dirs=/home/coder/pipeline/data/kafka`, which is this same folder before the move. Kafka never depends on the live mount for its data. |
| `pipeline-temporal` | `--db-filename /home/coder/pipeline-data/temporal/temporal.db` | Same reason, for Temporal. |

`pipeline-ngrok`, `postgresql` and `pipeline-sbx-net` are not changed. ngrok's `ExecStartPost` writes
`data/tunnel_url.txt` through the live data mount, which works as long as the mount is up.

**Never restart `pipeline-live.service` by hand.** Every unit that requires it would restart too, among them
`pipeline-tunnel`, whose public URL would then change. `bin/deploy` switches by calling the helper directly. Stopping
the unit has the same knock-on effect: it stops the tunnel.

## Commands

All commands print each step as they run it. Everything except `status` holds the lock
`/run/lock/pipeline-deploy.lock`, so only one runs at a time. Each attempt is recorded in
`/home/coder/pipeline-data/deploy/history.jsonl`: one JSON line with `time`, `action`, `from`, `to`, `commit`, `pr`,
`actor` (`$USER`), `result` (`started`, `ok`, `failed` or `aborted`) and `detail`.

### `bin/deploy status`

- **Releases.** The live colour and the idle colour, each with its commit, pull request, deploy time and who deployed
  it. A slot without a marker is reported as such.
- **Rollback.** Whether a rollback is possible, meaning the idle slot holds an intact release.
- **Drift.** Whether the live tree differs from its commit: `git status`, plus HEAD compared with the marker.
- **Mount.** What `pipeline-live status` reports.
- **History.** The last ten entries of the history file.

### `bin/deploy deploy [<commit>|main] [--force]`

`main` (the default) means `origin/main`.

| Step | What it checks | On failure |
|---|---|---|
| 1. fetch | `git fetch --prune origin` in the idle slot | stop |
| 2. gate | The commit is an ancestor of `origin/main`. It belongs to a pull request with `merged_at` set and base `main` (`gh api repos/vimalyad/task-pipeline/commits/<sha>/pulls`). It is not already live. | stop; nothing changed |
| 3. prepare | Removes the idle slot's marker, makes the slot writable, `git checkout --force --detach <sha>`, `git clean -ffdx` (keeping `data/`, which must be empty and not a mount point), recreates `data/` | stop; the live slot is untouched |
| 4. build | `npm ci` and `npm run build` in `web/`, `mvn -q -B -DskipTests package` in `api/`, `uv sync --locked --python 3.12` in `worker/` and `mcp/` (with `/opt/pipeline-tools` on `PATH`). Then checks that the jar, both venvs and `web/dist/index.html` exist. | stop |
| 5. verify | The worker tests, and the Temporal replay check (`ReplayCheck --running`) against the new jar | stop |
| 6. quiet | `pipeline_worker.health --quiet` on the live release: no family mid-activity. `--force` skips this check only. | stop |
| 7. switch | Stops the three timers and any run they started, then the API, worker, drafter and MCP. Runs `pipeline-live switch <idle>`, restarts the proxy, (re)starts the four app services and starts the timers. Kafka, Temporal, Postgres, the tunnel and ngrok keep running. | switch back |
| 8. health | Ports 8080, 8090 and 8081 answer HTTP (any status) within 180 s. Worker and drafter are active, with the same PID and restart count over a 30 s window. `sudo pipeline-sbx selftest` exits 0. | switch back |
| 9. switch back | Same switch to the previous colour, then the health check again. The failure is recorded and the exit code is non-zero. | report |
| 10. done | Writes the new slot's `.release` and appends `ok` to the history | |

Steps 1 to 6 never stop a service. From step 7 on, hang-ups, Ctrl-C and `TERM` are ignored, so a dropped SSH session
can't leave the host half-switched. Even so, run long deploys inside `tmux`.

There is no option that skips the gate. One extra guard: if the live slot has no marker because a switch didn't
finish, and the idle slot holds the last verified release, `deploy` refuses. Rebuilding the idle slot would destroy
that release, so roll back first.

### `bin/deploy rollback [--force]`

This switches to the idle colour only if it holds an intact earlier release:

- its `.release` marker exists;
- `HEAD` equals the marker's commit;
- `git status` is clean;
- the build output exists (`api/target/pipeline-api.jar`, both venvs, `web/dist/index.html`).

A slot that a later failed attempt began to rebuild has lost its marker, so it is refused. Before switching, rollback
runs the replay check against the older jar. If a running family took a code path that the older workflow code doesn't
know, the rollback is refused. It then uses the same quiet check, switch, health check and automatic switch-back as
`deploy`. Running `rollback` a second time rolls forward again.

### `bin/deploy init [<commit>|main] [--force]`: the one-time switch-over

**Preconditions**

- `/home/coder/pipeline` is a real git checkout, not a mount point.
- `/home/coder/pipeline-deploy`, `/home/coder/pipeline-data` and `/home/coder/pipeline-dev` don't exist.
- Data and checkout are on the same filesystem as their targets, so the moves are renames.
- init is run from a checkout outside `/home/coder/pipeline`.

**Before anything is stopped**

1. Clone both slots from GitHub.
2. Gate the commit. The release must contain `deploy/bluegreen/`.
3. Prepare both slots, then build and verify blue.
4. Run the quiet check (`--force` skips it).

A failure here removes `/home/coder/pipeline-deploy` and leaves everything else as it was.

**Then**

1. Stop the timers (and their runs), the app services, the proxy, Kafka and Temporal. The tunnel, ngrok and Postgres
   are left alone.
2. `mv /home/coder/pipeline/data /home/coder/pipeline-data`.
3. `mv /home/coder/pipeline /home/coder/pipeline-dev`, then `git -C /home/coder/pipeline-dev worktree repair`, which
   re-links every worktree in `/home/coder/pipeline-wt`.
4. `mkdir /home/coder/pipeline`, the empty mount point.
5. Install the helper, `pipeline-live.service` and the drop-ins. Any file already present is first copied to
   `<file>.bak-<UTC stamp>`. Then `daemon-reload` and `enable pipeline-live.service`.
6. `pipeline-live switch blue`.
7. Start `pipeline-live.service`, Kafka and Temporal, then the app services, the proxy and the timers.
8. Run the health check and write blue's `.release`.

**Automatic revert**

Any failure after the services were stopped puts the previous layout back exactly:

1. Stop the services.
2. `pipeline-live umount`. The revert stops at this point if anything is still mounted.
3. Disable the unit. Remove the drop-ins, the unit and the helper, or restore their backups, and remove the drop-in
   folders init created. Run `daemon-reload`.
4. Remove the empty mount point.
5. Move the dev checkout back and repair the worktrees.
6. Move the data back, removing the Caddy state that init's proxy start created.
7. Remove the slots.
8. Start the units that were running before.

init then exits non-zero.

## The switch-over, step by step

Do this after the pull request that adds this file has been merged.

1. **Make sure `main` holds everything that should keep running.** After the switch-over the live code is exactly the
   merged commit. Work that exists only in a worktree or a branch is not deployed.

2. **Check that GitHub links the merge commit to its pull request.** The gate depends on this:

   ```sh
   sha=$(git ls-remote https://github.com/vimalyad/task-pipeline.git refs/heads/main | cut -f1)
   gh api repos/vimalyad/task-pipeline/commits/$sha/pulls --jq '.[] | [.number, .merged_at, .base.ref]'
   ```

   The output must list the pull request, with `merged_at` set and `main` as the base.

3. **Make a checkout of the merged `main` outside `/home/coder/pipeline`, and run the tests on this host:**

   ```sh
   git -C /home/coder/pipeline fetch origin
   git -C /home/coder/pipeline worktree add --detach /home/coder/pipeline-wt/switch-over origin/main
   cd /home/coder/pipeline-wt/switch-over
   bash deploy/tests/run.sh
   ```

4. **Wait for a quiet moment, then run init inside tmux.** The build takes several minutes. Services are down only from
   the "stop" step until the health check passes.

   ```sh
   bin/pipeline quiet                      # exit 0 = quiet
   tmux new -s switch-over
   bin/deploy init 2>&1 | tee /tmp/switch-over.log
   ```

5. **Check the result:**

   ```sh
   bin/deploy status
   /usr/local/sbin/pipeline-live status
   findmnt /home/coder/pipeline /home/coder/pipeline/data
   touch /home/coder/pipeline/x            # must fail: read-only file system
   bin/pipeline status                     # every service active; same tunnel URL as before
   sudo /usr/local/sbin/pipeline-sbx selftest >/dev/null && echo sandbox ok
   git -C /home/coder/pipeline-dev worktree list
   ```

6. **Remove the switch-over worktree:**

   ```sh
   git -C /home/coder/pipeline-dev worktree remove /home/coder/pipeline-wt/switch-over
   ```

## Recovery

### The host rebooted in the middle of a deploy

`pipeline-live.service` mounts whatever colour `LIVE` names, before any pipeline unit starts. `LIVE` changes only after
a new mount has been checked, so it always names a complete slot. `/run/lock` is cleared at boot, so no stale lock
remains. Run `bin/deploy status`, then match what you see:

- **Before the switch** (fetch, build, verify or quiet). The old release comes back up. The idle slot is half-built and
  has no marker. Just deploy again.
- **After the switch, before the health check finished.** The new colour comes back up, but without a marker. Status
  reports "NO RELEASE MARKER", and the last history line for that attempt is `started`. Run `bin/deploy rollback` to
  return to the verified release (the idle slot is still intact), then deploy again. `deploy` refuses until you do.
- **During the automatic switch-back.** The same applies: either colour may be up. Status shows which one, and whether
  it has a marker.

If the services did not come up after the reboot:

```sh
systemctl status pipeline-live.service           # did the mount work?
/usr/local/sbin/pipeline-live status
cat /home/coder/pipeline-deploy/LIVE
sudo /usr/local/sbin/pipeline-live mount         # mount the recorded colour
sudo systemctl start pipeline-kafka pipeline-temporal pipeline-api pipeline-worker pipeline-instruction-drafter \
  pipeline-mcp pipeline-proxy pipeline-health.timer pipeline-lessons.timer pipeline-watchdog.timer
```

### The automatic switch-back was not healthy either

The deploy prints "switched back to <colour>, but it is NOT healthy". Look at
`journalctl -u pipeline-api -u pipeline-worker -n 200`. The mounts can be switched by hand with
`sudo /usr/local/sbin/pipeline-live switch <colour>`, followed by `sudo systemctl restart pipeline-proxy` and
`sudo systemctl restart pipeline-api pipeline-worker pipeline-instruction-drafter pipeline-mcp`.

### The host rebooted during init

`bin/deploy init` reverts by itself on failure, but a reboot interrupts it. Check where it got to (the order is listed
above), then either finish the switch-over or undo it by hand:

- **Finish it**, once the helper, the unit and the drop-ins are installed and `/home/coder/pipeline-deploy/blue` is
  built:

  ```sh
  sudo /usr/local/sbin/pipeline-live switch blue
  sudo systemctl start pipeline-live.service
  ```

  Then start the services as above. Once the health check passes, write the marker so that `status` and rollback know
  blue is a release:

  ```sh
  printf 'commit=%s\npr=<n>\ndeployed_at=%s\ndeployed_by=%s\nvia=init\n' \
    "$(git -C /home/coder/pipeline-deploy/blue rev-parse HEAD)" "$(date -u +%FT%TZ)" "$USER" \
    > /home/coder/pipeline-deploy/blue/.release
  ```

- **Or undo it**, with the manual revert below.

### Manual revert of the switch-over

This undoes the switch-over by hand. Stop at any step that fails.

```sh
sudo systemctl stop pipeline-health.timer pipeline-lessons.timer pipeline-watchdog.timer \
  pipeline-health.service pipeline-lessons.service pipeline-watchdog.service
sudo systemctl stop pipeline-api pipeline-worker pipeline-instruction-drafter pipeline-mcp pipeline-proxy
sudo systemctl stop pipeline-kafka pipeline-temporal
sudo /usr/local/sbin/pipeline-live umount
findmnt /home/coder/pipeline /home/coder/pipeline/data   # must print nothing
sudo systemctl disable pipeline-live.service
for u in api worker instruction-drafter mcp proxy tunnel kafka temporal health lessons watchdog; do
  sudo rm -f /etc/systemd/system/pipeline-$u.service.d/blue-green.conf
  sudo rmdir /etc/systemd/system/pipeline-$u.service.d 2>/dev/null
done
sudo rm -f /etc/systemd/system/pipeline-live.service /usr/local/sbin/pipeline-live
# put back any <file>.bak-<stamp> that init made, under its original name
sudo systemctl daemon-reload
sudo systemctl stop pipeline-live.service                # only clears its state now
rmdir /home/coder/pipeline                               # the empty mount point
mv /home/coder/pipeline-dev /home/coder/pipeline
git -C /home/coder/pipeline worktree repair
mv /home/coder/pipeline-data /home/coder/pipeline/data
chmod -R u+w /home/coder/pipeline-deploy && rm -rf /home/coder/pipeline-deploy
sudo systemctl start pipeline-kafka pipeline-temporal pipeline-api pipeline-worker pipeline-instruction-drafter \
  pipeline-mcp pipeline-proxy pipeline-health.timer pipeline-lessons.timer pipeline-watchdog.timer
```

The order matters. Remove the drop-ins and run `daemon-reload` before stopping `pipeline-live.service`. Otherwise
stopping it also stops `pipeline-tunnel`, which requires it.

### Other situations

- **A stale lock.** `flock` releases the lock when the process holding it exits. If `bin/deploy` says another run is
  active, one really is: `fuser /run/lock/pipeline-deploy.lock`.
- **Drift in the live tree.** Someone changed files in `/home/coder/pipeline-deploy/<live>`. Status lists the changes.
  Deploy a fresh build of a merged commit, or roll back.

## Changing the blue-green files themselves

`bin/deploy deploy` changes code, not the host. When a merged pull request changes `deploy/bluegreen/` (the helper, its
unit or a drop-in), install the new files from the live release after deploying it:

```sh
src=/home/coder/pipeline/deploy/bluegreen
sudo install -m 0755 -o root -g root $src/pipeline-live /usr/local/sbin/pipeline-live
sudo install -m 0644 -o root -g root $src/systemd/pipeline-live.service /etc/systemd/system/pipeline-live.service
for d in $src/systemd/*.service.d; do
  sudo install -D -m 0644 -o root -g root $d/blue-green.conf /etc/systemd/system/$(basename $d)/blue-green.conf
done
sudo systemctl daemon-reload
```

Restart only the units whose drop-in changed. Never restart `pipeline-tunnel` or `pipeline-live`.

## Runtime writes into the code tree

The live tree is read-only, so every runtime write must go to the data folder. These are all the writes that were
found, and how each is handled:

| Writer | Where it wrote | Now |
|---|---|---|
| Caddy (`pipeline-proxy`) | `mcp/.caddy/` (`instance.uuid`, `last_clean.json`) | `XDG_*` moved to `/home/coder/pipeline-data/caddy` (drop-in) |
| `uv run` in `pipeline-worker` | `worker/.venv` (its lock file; a sync when the lock file changes) | The worker starts `.venv/bin/python` directly (drop-in). The venv is synced at build time. |
| `bin/pipeline qc`, `dryrun`, `health` | `worker/.venv` via `uv run` | Now `.venv/bin/python` |
| `bin/pipeline rebuild` | `web/dist`, `api/target`, `worker/.venv` in place | Refuses when `/home/coder/pipeline` is a mount point and points to `bin/deploy` |
| Kafka | `data/kafka`, `data/logs/kafka` | `/home/coder/pipeline-data/kafka` and `.../logs/kafka` directly (drop-in) |
| Temporal | `data/temporal/temporal.db` | `/home/coder/pipeline-data/temporal/temporal.db` directly (drop-in) |
| Python bytecode | `__pycache__/` beside the sources | Python skips the write on a read-only tree. The verify step's tests leave bytecode in the slot for what they import. |

These already write under `data/` and keep working through the read-write data mount: the MCP audit log
(`data/logs/mcp-audit.jsonl`), `bin/tunnel.sh` and ngrok (`data/tunnel_url.txt`), `bin/watchdog.sh`
(`data/watchdog/`), and the worker, drafter, lessons and health code (`config.DATA`). The API writes under
`pipeline.data-dir`, and the API and worker also spawn helpers that write to `data/logs`. Configuration (`config/`) is
only read at runtime. The settings edited in the dashboard live in the database.

## Database migrations

Flyway runs when the API starts, so a deploy applies a release's new migrations in step 7, when the new API comes
up. Nothing undoes them afterwards: not the automatic switch-back, and not `bin/deploy rollback`. The older API then
finds a schema newer than its own migrations, logs `Schema "public" has a version (N) that is newer than the latest
available migration (M)`, and runs normally, because Flyway ignores applied migrations it doesn't know. This only
works because every migration is additive (`CONTRIBUTING.md`, "Database migrations").

| Migration | What it changes | After a rollback |
|---|---|---|
| `V10__family_profile` | Adds `families.profile_id` and `families.profile_sha256`, both nullable. Existing families stay NULL, meaning not pinned. | The older release never reads them. |
| `V11__submission_platform` | Adds `micro1_submissions.platform` (`not null default 'realm'`) and `external_id`, and copies `realm_task_id` into `external_id`. | The older release's insert gets `platform = 'realm'` from the default and leaves `external_id` NULL. The newer API reads `coalesce(external_id, realm_task_id)`, so it shows the same id after rolling forward again. |

Never drop these columns or delete their rows from `flyway_schema_history` as part of a rollback. Keep the migration
files in every later release: Flyway refuses to start when an applied migration's file is missing.

### Checks after deploying V10 and V11 (Realm profiles)

- The API log (`journalctl -u pipeline-api`) shows `Successfully applied 2 migrations to schema "public", now at
  version v11`.
- Existing families stay unpinned: `select count(*) from families where profile_id is not null` is 0 until a new
  family starts. Existing submissions have `platform = 'realm'` and `external_id = realm_task_id`.
- A new family gets a `family.profile` event with its `profile_id` and a 64-character `profile_sha256`, and a copy of
  that profile appears in `/home/coder/pipeline-data/store/profiles/<sha256>/`.
- Each `tier.decided` gets a `tier.shadow` event:
  `select payload->>'match', count(*) from events where type = 'tier.shadow' group by 1`. Watch for the
  `profile.pin_failed`, `tier.shadow_error` and `tier.shadow_mismatch` notifications. The workflow's tier still
  decides; a mismatch is a reason to look into the profile, not to release a hold.

### Checks after deploying the profile-driven ladder

This release needs the V10 and V11 release above. It changes no schema.

- The verify step's replay check (`ReplayCheck --running`) passes: every running family replays on the new jar. Those families
  have no `profile` in their input, so they keep the built-in ladder (`runLadder`, `computeTier`) until they finish.
- The first family created after the switch has a pinned ladder in its input:
  `select approach->'profile'->>'id', approach->'profile'->>'sha256', jsonb_array_length(approach->'profile'->'ladder'->'stages') from families where id = '<id>'`
  gives `realm-terminalcraft`, the family's `profile_sha256`, and 4.
- Its ladder runs as before: the stage events say `ladder vN: luna + haiku`, then `sol` and `opus` when they are needed.
- Its first `tier.decided` gets a `tier.shadow` with `match=true`, `pinned=true` and the family's `profile_sha256`:
  `select payload->>'match', payload->>'pinned', payload->>'profile_sha256' from events where type = 'tier.shadow' and family_id = '<id>'`.
  `match=false` or a `tier_undecided` key in the `tier.decided` payload means the profile and the built-in rules disagree:
  look into the profile before more families start.
- A rollback is safe for the Realm profile: the older jar skips the `profile-ladder` version marker and continues a pinned family
  on `runLadder`, which makes the same calls.

## Tests

```sh
bash deploy/tests/run.sh
```

The script runs four sets of checks:

- `bash -n` on every script, and shellcheck on the new ones when it is installed;
- the helper's argument and path validation, without root and without mounting anything;
- the git hooks;
- every `bin/deploy` flow on a fake host in a temporary folder.

The fake host has a bare remote, a stub `gh`, `systemctl` and `pipeline-live`, and build, verify, quiet and health
checks that can be made to pass or fail. Every `DEPLOY_*` variable points into the fake host. Guards on `PATH` make
any accidental call of the real `sudo`, `systemctl`, `mount` or `umount` fail and get reported.

## Hosts with a newer bubblewrap or Ubuntu 23.10+

`deploy/sandbox/install.sh` handles both, so rerun it on a new host:

- bubblewrap 0.5 and later creates the missing parent folders of a bind root-only when root starts it. `pipeline-sbx` creates them first, readable, so taskbot reaches the engines.
- Ubuntu 23.10 and later forbids unprivileged user namespaces, which Codex needs for its own sandbox. The installer adds the AppArmor profile `pipeline-sbx-nested`, and only steps that run Codex get it. The host-wide restriction stays on.
