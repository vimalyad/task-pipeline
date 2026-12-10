# Contributing

The pipeline runs from a read-only release mounted at `/home/coder/pipeline`. Code, config and docs reach it in one way
only:

**branch → pull request → merge on GitHub → `bin/deploy`**

`docs/DEPLOYMENT.md` explains the release layout and what `bin/deploy` checks.

## The workflow

1. **Never work on `main`, and never in `/home/coder/pipeline`.** That folder is the live release, mounted read-only.
   The release slots in `/home/coder/pipeline-deploy` are off limits too. The git hooks in `.githooks/` refuse a commit
   on `main` or inside a slot, and any push to `main`.

2. **Start each change in its own worktree, branched from the latest `main`.** The development repository is
   `/home/coder/pipeline-dev`, and worktrees go in `/home/coder/pipeline-wt/`:

   ```sh
   git -C /home/coder/pipeline-dev fetch origin
   git -C /home/coder/pipeline-dev worktree add /home/coder/pipeline-wt/<name> -b <type>/<name> origin/main
   ```

   `<type>` says what kind of change it is: `feat`, `fix`, `ops`, `docs`, `test` or `refactor` (for example
   `fix/qc-timeout`).

3. **Commit, push the branch and open a pull request.** Make small commits with imperative messages ("Add …",
   "Fix …"). Run the tests that cover your change. For the worker:

   ```sh
   cd /home/coder/pipeline-wt/<name>/worker
   UV_PROJECT_ENVIRONMENT=/home/coder/pipeline/worker/.venv ~/.local/bin/uv run --no-sync --with pytest python -m pytest tests -q
   bash ../deploy/tests/run.sh          # if you touched bin/deploy, the hooks or deploy/bluegreen/
   git push -u origin <type>/<name>
   gh pr create --base main --fill
   ```

4. **Merge on GitHub** once the pull request is reviewed. `main` is protected: pull requests are required (admins
   included) and force pushes are blocked. Use **Create a merge commit** or **Squash and merge**, so that the commit on
   `main` is linked to the pull request.

5. **Deploy.** `bin/deploy` works from any checkout and only deploys commits that are on `origin/main` and came through
   a merged pull request:

   ```sh
   bin/deploy status          # what is live, what the idle slot holds, recent deploys
   bin/deploy deploy          # build, verify and switch to origin/main
   bin/deploy deploy <sha>    # or any merged commit on main
   ```

   The deploy waits for a quiet moment (no family mid-activity). `--force` skips that wait, and only that.

6. **Roll back** with `bin/deploy rollback`. It switches back to the previous release, as long as the idle slot still
   holds it intact.

7. **Clean up** when the branch is merged:

   ```sh
   git -C /home/coder/pipeline-dev worktree remove /home/coder/pipeline-wt/<name>
   git -C /home/coder/pipeline-dev branch -d <type>/<name>
   ```

## Database migrations

A rollback switches the code back but keeps the database as it is. Every schema change must therefore keep working with
the release before it:

- **Only add.** Add tables, add columns that are nullable or have a default, and add indexes.
- **Don't remove in the same release.** Never rename or drop a column or table in the release that stops using it.
  Stop using it first. Drop it in a later pull request, once neither the live release nor the idle one reads it.
- **Keep the old code working.** The previous release must run correctly against the new schema. A migration that the
  old code cannot handle makes `bin/deploy rollback` unsafe.
- **Data backfills are extra work, not a replacement.** The old code must still cope when a backfill is only half done.

## Temporal workflow changes

Running families replay their workflow history against whatever workflow code is live. A change to workflow code
(`TaskFamilyWorkflowImpl` and what it calls) must replay cleanly for every running history:

- Put the changed logic behind `Workflow.getVersion(...)`, so that histories recorded before the change take the old
  path.
- Don't remove an old `getVersion` branch while any family that recorded it can still be running.
- `bin/deploy` runs the replay check (`ReplayCheck --running`) against the new jar before it switches. If any running
  family fails to replay, the deploy stops and nothing is switched.
- `bin/deploy rollback` runs the same check against the older jar. A rollback across a workflow change is refused while
  families that took the new path are still running.

You can run the check by hand: `bin/pipeline replay` uses the live jar. For a jar you have just built, run
`java -cp <jar> -Dloader.main=pipeline.workflow.ReplayCheck org.springframework.boot.loader.launch.PropertiesLauncher --running`.

## Configuration changes

`config/pipeline.toml` and the rest of `config/` are part of the release, so the live copy is read-only. Change them
like code: open a pull request, merge it and deploy. The settings saved from the dashboard are stored in the database
and are not affected.

The same applies to `deploy/bluegreen/` (the mount helper, its unit and the systemd drop-ins). `bin/deploy deploy` does
not reinstall those files. `docs/DEPLOYMENT.md` lists the commands that install them by hand after the merge.
