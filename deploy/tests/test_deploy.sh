#!/bin/bash
# bin/deploy on a fake host: init (switch-over and its revert), deploy, rollback, status and the lock.
# Nothing here touches the real services, mounts or systemd (see lib.sh). Run: bash deploy/tests/test_deploy.sh
set -u
# shellcheck source=deploy/tests/lib.sh
. "$(dirname "$0")/lib.sh"

# ------------------------------------------------------------------------------------------------------------- init
t "init refuses a commit that is not on main"
new_world
run_deploy init "$C5"
eq "$RC" 1 "exit code"
has "$OUT" "not on origin/main" "reason"
check "no slots left behind" test ! -e "$DEPLOY_ROOT"
check "checkout untouched" test -d "$W/pipeline/.git"
eq "$(tree_listing "$W/pipeline/data")" "$OLD_DATA" "data untouched"
hasnt "$(calls)" "systemctl stop" "no service stopped"
guard_clean

t "init refuses a commit pushed straight to main (no merged pull request)"
run_deploy init "$C3"
eq "$RC" 1 "exit code"
has "$OUT" "no merged pull request" "reason"
check "no slots left behind" test ! -e "$DEPLOY_ROOT"
hasnt "$(calls)" "systemctl stop" "no service stopped"

t "init refuses when GitHub cannot be asked"
touch "$W/gh-down"
run_deploy init main
eq "$RC" 1 "exit code"
has "$OUT" "could not ask GitHub" "reason"
rm -f "$W/gh-down"

t "init stops before touching services when verify fails"
touch "$W/fail-verify"
run_deploy init main
eq "$RC" 1 "exit code"
has "$OUT" "verifying blue failed" "reason"
check "no slots left behind" test ! -e "$DEPLOY_ROOT"
hasnt "$(calls)" "systemctl stop" "no service stopped"
check "checkout still in place" test -d "$W/pipeline/.git"
rm -f "$W/fail-verify"

t "init stops before touching services when it is not quiet, unless --force"
touch "$W/not-quiet"
run_deploy init main
eq "$RC" 1 "exit code"
has "$OUT" "not quiet" "reason"
hasnt "$(calls)" "systemctl stop" "no service stopped"
check "no slots left behind" test ! -e "$DEPLOY_ROOT"
guard_clean

t "init succeeds (with --force while not quiet)"
mark_calls
run_deploy init main --force
eq "$RC" 0 "exit code (output: $(tail -n 5 <<<"$OUT"))"
rm -f "$W/not-quiet"
eq "$(live_is)" blue "LIVE"
eq "$(cat "$W/mounted")" blue "mounted colour"
eq "$(git -C "$DEPLOY_ROOT/blue" rev-parse HEAD)" "$C4" "blue at origin/main"
eq "$(git -C "$DEPLOY_ROOT/green" rev-parse HEAD)" "$C4" "green cloned and checked out"
check "blue has a release marker" grep -q "^commit=$C4$" "$DEPLOY_ROOT/blue/.release"
check "blue slot files stay writable after init" test -w "$DEPLOY_ROOT/blue/app.txt"
check "blue release names the pull request" grep -q "^pr=4$" "$DEPLOY_ROOT/blue/.release"
check "green has no release marker" test ! -e "$DEPLOY_ROOT/green/.release"
check "blue has an empty data mount point" test -d "$DEPLOY_ROOT/blue/data"
check "green has an empty data mount point" test -d "$DEPLOY_ROOT/green/data"
check "live mount point exists" test -d "$W/pipeline"
eq "$(ls -A "$W/pipeline")" "" "live mount point is empty (the fake host mounts nothing)"
eq "$(tree_listing "$W/pipeline-data" | grep -v ' ./deploy/history.jsonl$')" "$OLD_DATA" "data moved intact"
check "deploy history kept with the data" test -s "$W/pipeline-data/deploy/history.jsonl"
check "dev repository moved" test -d "$W/pipeline-dev/.git"
eq "$(git -C "$W/pipeline-dev" status --porcelain)" "$OLD_STATUS" "uncommitted work kept"
check "helper installed" test -x "$W/sbin/pipeline-live"
check "unit installed" test -f "$W/etc/systemd/system/pipeline-live.service"
for u in pipeline-api pipeline-worker pipeline-instruction-drafter pipeline-mcp pipeline-proxy pipeline-tunnel \
  pipeline-kafka pipeline-temporal pipeline-health pipeline-lessons pipeline-watchdog; do
  check "drop-in for $u" test -f "$W/etc/systemd/system/$u.service.d/blue-green.conf"
done
check "an existing drop-in was backed up" compgen -G "$W/etc/systemd/system/pipeline-proxy.service.d/blue-green.conf.bak-*"
c=$(since_mark)
has "$c" "systemctl stop pipeline-health.timer pipeline-lessons.timer pipeline-watchdog.timer" "timers stopped"
has "$c" "systemctl stop pipeline-kafka pipeline-temporal" "Kafka and Temporal stopped"
hasnt "$c" "pipeline-tunnel" "the tunnel is never stopped or restarted"
hasnt "$c" "pipeline-ngrok" "ngrok is left alone"
hasnt "$c" "postgresql" "Postgres is left alone"
has "$c" "systemctl daemon-reload" "daemon-reload"
has "$c" "systemctl enable pipeline-live.service" "boot unit enabled"
has "$c" "livectl switch blue" "blue mounted"
has "$c" "systemctl start pipeline-kafka pipeline-temporal" "Kafka and Temporal started"
has "$c" "systemctl restart pipeline-api pipeline-worker pipeline-instruction-drafter pipeline-mcp" "apps started"
has "$c" "health blue" "health checked"
a=$(line_of "$c" "systemctl stop pipeline-kafka")
b=$(line_of "$c" "livectl switch blue")
d=$(line_of "$c" "systemctl start pipeline-kafka")
check "stop ($a), then mount ($b), then start ($d)" test "${a:-0}" -gt 0 -a "${a:-0}" -lt "${b:-0}" -a "${b:-0}" -lt "${d:-0}"
has "$OUT" "step" "steps are printed"
check "history line" grep -q '"action":"init".*"result":"ok"' "$W/pipeline-data/deploy/history.jsonl"
guard_clean

t "linked worktrees still work after the dev repository moved"
check "git status in the worktree" git -C "$W/pipeline-wt/feat" status --porcelain
eq "$(git -C "$W/pipeline-wt/feat" rev-parse --git-common-dir)" "$W/pipeline-dev/.git" "worktree points at the moved repository"
has "$(git -C "$W/pipeline-dev" worktree list)" "$W/pipeline-wt/feat" "repository knows the worktree"
echo "change" >"$W/pipeline-wt/feat/wt.txt"
git -C "$W/pipeline-wt/feat" add wt.txt
check "commit in the worktree" git -C "$W/pipeline-wt/feat" commit -q -m "work in a worktree"

t "init refuses to run twice"
mark_calls
run_deploy init main
eq "$RC" 1 "exit code"
has "$OUT" "nothing to switch over" "reason"
check "blue still live" test "$(live_is)" = blue
hasnt "$(since_mark)" "systemctl" "no systemctl call"

t "init refuses while the slots exist even if a checkout is back at the live path"
mkdir -p "$W/other"
git clone -q "$W/remote.git" "$W/other/pipeline"
mkdir -p "$W/other/pipeline/data"
DEPLOY_LIVE="$W/other/pipeline" run_deploy init main
eq "$RC" 1 "exit code"
has "$OUT" "already exists" "reason"

t "init puts everything back when the health check fails"
new_world
touch "$W/fail-health-blue"
mark_calls
run_deploy init main
eq "$RC" 1 "exit code"
has "$OUT" "previous layout is back" "message"
check "checkout back in place" test -d "$W/pipeline/.git"
eq "$(git -C "$W/pipeline" status --porcelain)" "$OLD_STATUS" "uncommitted work kept"
eq "$(tree_listing "$W/pipeline/data")" "$OLD_DATA" "data back inside the checkout"
check "no dev repository" test ! -e "$W/pipeline-dev"
check "no data folder" test ! -e "$W/pipeline-data"
check "no slots" test ! -e "$DEPLOY_ROOT"
eq "$(tree_listing "$W/etc")" "$OLD_ETC" "systemd folder exactly as before (drop-ins removed, backup restored)"
eq "$(tree_listing "$W/sbin")" "$OLD_SBIN" "helper removed"
check "no leftover drop-in folders" test ! -e "$W/etc/systemd/system/pipeline-api.service.d"
check "worktree works again" git -C "$W/pipeline-wt/feat" status --porcelain
eq "$(git -C "$W/pipeline-wt/feat" rev-parse --git-common-dir)" "$W/pipeline/.git" "worktree points at the original path"
c=$(since_mark)
has "$c" "livectl umount" "unmounted"
has "$c" "systemctl disable pipeline-live.service" "boot unit disabled"
last=$(grep "systemctl" <<<"$c" | tail -n 1)
has "$last" "systemctl start pipeline-kafka pipeline-temporal pipeline-api pipeline-worker" "services started again at the end"
has "$last" "pipeline-proxy" "proxy started again"
has "$last" "pipeline-health.timer" "timers started again"
hasnt "$c" "pipeline-tunnel" "the tunnel is never touched"
guard_clean

t "init reverts when mounting fails, and restarts only what was running"
new_world
touch "$W/fail-switch" "$W/inactive-pipeline-lessons.timer"
mark_calls
run_deploy init main
eq "$RC" 1 "exit code"
check "checkout back in place" test -d "$W/pipeline/.git"
eq "$(tree_listing "$W/pipeline/data")" "$OLD_DATA" "data back"
eq "$(tree_listing "$W/etc")" "$OLD_ETC" "systemd folder as before"
check "no slots" test ! -e "$DEPLOY_ROOT"
last=$(grep "systemctl" <<<"$(since_mark)" | tail -n 1)
has "$last" "systemctl start" "services started again"
hasnt "$last" "pipeline-lessons.timer" "a timer that was off stays off"
guard_clean

t "init can run again after a reverted attempt"
rm -f "$W/fail-switch"
run_deploy init main
eq "$RC" 0 "exit code"
eq "$(live_is)" blue "LIVE"

t "init refuses to run from inside the checkout it moves"
new_world
cp "$DEPLOY" "$W/pipeline/deploy-copy"
OUT=$("$W/pipeline/deploy-copy" init main 2>&1)
RC=$?
eq "$RC" 1 "exit code"
has "$OUT" "outside" "reason"

# ----------------------------------------------------------------------------------------------------------- deploy
t "deploy switches to the idle colour"
init_at C2
chmod -R a-w "$DEPLOY_ROOT/green/worker"
mark_calls
run_deploy deploy
eq "$RC" 0 "exit code ($(tail -n 3 <<<"$OUT"))"
eq "$(live_is)" green "LIVE"
eq "$(git -C "$DEPLOY_ROOT/green" rev-parse HEAD)" "$C4" "green at origin/main"
check "green release marker" grep -q "^commit=$C4$" "$DEPLOY_ROOT/green/.release"
check "blue keeps its release marker" grep -q "^commit=$C2$" "$DEPLOY_ROOT/blue/.release"
c=$(since_mark)
has "$c" "gh api repos/example/task-pipeline/commits/$C4/pulls" "merged pull request checked"
has "$c" "build green" "built green"
has "$c" "verify green" "verified green"
has "$c" "systemctl stop pipeline-api pipeline-worker pipeline-instruction-drafter pipeline-mcp" "apps stopped"
has "$c" "livectl switch green" "switched"
has "$c" "systemctl restart pipeline-proxy" "proxy restarted"
has "$c" "systemctl start pipeline-health.timer pipeline-lessons.timer pipeline-watchdog.timer" "timers started"
hasnt "$c" "pipeline-kafka" "Kafka keeps running"
hasnt "$c" "pipeline-temporal" "Temporal keeps running"
hasnt "$c" "pipeline-tunnel" "tunnel untouched"
check "history line" grep -q "\"action\":\"deploy\",\"from\":\"blue\",\"to\":\"green\",\"commit\":\"$C4\",\"pr\":4,\"actor\":\"tester\",\"result\":\"ok\"" \
  "$W/pipeline-data/deploy/history.jsonl"
check "green slot files stay writable after deploy" test -w "$DEPLOY_ROOT/green/app.txt"
check "prepare restores write access in an old slot" test -w "$DEPLOY_ROOT/green/worker/main.py"
eq "$(git -C "$DEPLOY_ROOT/green" status --porcelain)" "" "the marker, data and build output are not changes"
guard_clean

t "deploy refuses the commit that is already live"
mark_calls
run_deploy deploy main
eq "$RC" 1 "exit code"
has "$OUT" "already live" "reason"
hasnt "$(since_mark)" "systemctl" "nothing stopped"
check "blue release untouched" grep -q "^commit=$C2$" "$DEPLOY_ROOT/blue/.release"

t "deploy refuses a commit that is not on main"
run_deploy deploy "$C5"
eq "$RC" 1 "exit code"
has "$OUT" "not on origin/main" "reason"

t "deploy refuses a commit without a merged pull request"
run_deploy deploy "$C3"
eq "$RC" 1 "exit code"
has "$OUT" "no merged pull request" "reason"

t "deploy refuses an unknown commit and a non-sha argument"
run_deploy deploy deadbeefdeadbeef
eq "$RC" 1 "exit code (unknown)"
has "$OUT" "unknown commit" "reason (unknown)"
run_deploy deploy origin/feature/unmerged
eq "$RC" 1 "exit code (ref name)"
has "$OUT" "hex sha" "reason (ref name)"
run_deploy deploy main --skip-gate
eq "$RC" 1 "exit code (no bypass flag)"
has "$OUT" "unknown option" "reason (no bypass flag)"
eq "$(live_is)" green "still green"
guard_clean

t "deploy leaves the live colour alone when verify fails"
init_at C2
touch "$W/fail-verify"
mark_calls
run_deploy deploy
eq "$RC" 1 "exit code"
has "$OUT" "Nothing was stopped" "message"
eq "$(live_is)" blue "LIVE"
c=$(since_mark)
hasnt "$c" "systemctl" "no systemctl call at all"
hasnt "$c" "livectl" "no switch"
check "history records the abort" grep -q '"result":"aborted","detail":"verify"' "$W/pipeline-data/deploy/history.jsonl"
rm -f "$W/fail-verify"

t "deploy leaves the live colour alone when the build fails"
touch "$W/fail-build"
mark_calls
run_deploy deploy
eq "$RC" 1 "exit code"
eq "$(live_is)" blue "LIVE"
hasnt "$(since_mark)" "systemctl" "no systemctl call"
rm -f "$W/fail-build"

t "deploy stops when the build leaves no jar"
# shellcheck disable=SC2016 # the stub body expands when the stub runs
stub build-nojar '
mkdir -p "$1/worker/.venv/bin" "$1/mcp/.venv/bin" "$1/web/dist"
touch "$1/worker/.venv/bin/python" "$1/mcp/.venv/bin/python" "$1/web/dist/index.html"'
mark_calls
DEPLOY_BUILD="$W/stubs/build-nojar" run_deploy deploy
eq "$RC" 1 "exit code"
has "$OUT" "pipeline-api.jar is missing" "reason"
hasnt "$(since_mark)" "systemctl" "nothing stopped"
eq "$(live_is)" blue "LIVE"

t "deploy: the quiet check blocks unless --force"
touch "$W/not-quiet"
mark_calls
run_deploy deploy
eq "$RC" 1 "exit code"
has "$OUT" "mid-activity" "reason"
has "$OUT" "harbor run in progress" "the quiet check's reasons are shown"
eq "$(live_is)" blue "LIVE"
hasnt "$(since_mark)" "systemctl" "nothing stopped"
run_deploy deploy --force
eq "$RC" 0 "exit code with --force"
eq "$(live_is)" green "LIVE after --force"
rm -f "$W/not-quiet"
guard_clean

t "deploy switches back automatically when the health check fails"
init_at C2
touch "$W/fail-health-green"
mark_calls
run_deploy deploy
eq "$RC" 1 "exit code"
has "$OUT" "switched back to blue, which is healthy" "message"
eq "$(live_is)" blue "LIVE back to blue"
eq "$(cat "$W/mounted")" blue "blue mounted"
c=$(since_mark)
has "$c" "livectl switch green" "went to green"
has "$(sed -n '/livectl switch green/,$p' <<<"$c")" "livectl switch blue" "then back to blue"
has "$(sed -n '/livectl switch blue/,$p' <<<"$c")" "systemctl restart pipeline-api" "apps restarted on blue"
check "history records the failure" grep -q '"to":"green".*"result":"failed","detail":"health; switched back to blue' \
  "$W/pipeline-data/deploy/history.jsonl"
check "green holds no release" test ! -e "$DEPLOY_ROOT/green/.release"
check "blue keeps its release" grep -q "^commit=$C2$" "$DEPLOY_ROOT/blue/.release"
guard_clean

t "deploy switches back when mounting the new colour fails"
rm -f "$W/fail-health-green"
touch "$W/fail-switch-green"
run_deploy deploy
eq "$RC" 1 "exit code"
has "$OUT" "failed at 'switch'; switched back to blue, which is healthy" "stage and outcome"
eq "$(live_is)" blue "LIVE unchanged"
eq "$(cat "$W/mounted")" blue "blue mounted"
rm -f "$W/fail-switch-green"

t "deploy refuses to build over the last verified release after an unfinished switch (reboot mid-deploy)"
init_at C1
run_deploy deploy "$C2"
eq "$RC" 0 "deploy C2"
rm -f "$DEPLOY_ROOT/green/.release" # as if the host rebooted after the switch, before the health check finished
run_deploy deploy "$C4"
eq "$RC" 1 "exit code"
has "$OUT" "bin/deploy rollback" "advice"
check "blue release untouched" grep -q "^commit=$C1$" "$DEPLOY_ROOT/blue/.release"
run_deploy rollback
eq "$RC" 0 "rollback works"
eq "$(live_is)" blue "back on blue"
run_deploy deploy "$C4"
eq "$RC" 0 "then deploy works"
eq "$(live_is)" green "green live"

# --------------------------------------------------------------------------------------------------------- rollback
t "rollback goes to the previous intact release"
init_at C2
run_deploy deploy
eq "$RC" 0 "deploy"
mark_calls
run_deploy rollback
eq "$RC" 0 "exit code ($(tail -n 3 <<<"$OUT"))"
eq "$(live_is)" blue "LIVE"
eq "$(git -C "$DEPLOY_ROOT/blue" rev-parse HEAD)" "$C2" "blue still at its release"
check "blue marker says rollback" grep -q "^via=rollback$" "$DEPLOY_ROOT/blue/.release"
c=$(since_mark)
has "$c" "replay blue" "replay check against the older jar"
hasnt "$c" "build" "nothing rebuilt"
has "$c" "livectl switch blue" "switched"
check "history line" grep -q '"action":"rollback","from":"green","to":"blue".*"result":"ok"' "$W/pipeline-data/deploy/history.jsonl"
run_deploy rollback
eq "$RC" 0 "rolling forward again works too"
eq "$(live_is)" green "LIVE"
guard_clean

t "rollback refuses when the idle slot was rebuilt by a failed attempt"
init_at C1
run_deploy deploy "$C2"
eq "$RC" 0 "deploy C2"
touch "$W/fail-health-blue"
run_deploy deploy "$C4"
eq "$RC" 1 "failed attempt"
eq "$(live_is)" green "still green"
rm -f "$W/fail-health-blue"
mark_calls
run_deploy rollback
eq "$RC" 1 "exit code"
has "$OUT" "no release marker" "reason"
hasnt "$(since_mark)" "systemctl" "nothing stopped"
eq "$(live_is)" green "still green"

t "rollback refuses when the idle slot was changed by hand"
init_at C2
run_deploy deploy
echo "edited" >>"$DEPLOY_ROOT/blue/app.txt"
run_deploy rollback
eq "$RC" 1 "exit code (edited)"
has "$OUT" "differs from its commit" "reason (edited)"
git -C "$DEPLOY_ROOT/blue" checkout -q -- app.txt
rm -f "$DEPLOY_ROOT/blue/api/target/pipeline-api.jar"
run_deploy rollback
eq "$RC" 1 "exit code (missing build)"
has "$OUT" "api/target/pipeline-api.jar is missing" "reason (missing build)"
eq "$(live_is)" green "still green"

t "rollback refuses when running families would not replay on the older code"
init_at C2
run_deploy deploy
touch "$W/fail-replay"
mark_calls
run_deploy rollback
eq "$RC" 1 "exit code"
has "$OUT" "would not replay" "reason"
hasnt "$(since_mark)" "systemctl" "nothing stopped"
rm -f "$W/fail-replay"

t "rollback switches back when the health check fails"
touch "$W/fail-health-blue"
run_deploy rollback
eq "$RC" 1 "exit code"
eq "$(live_is)" green "LIVE back to green"
check "blue is still a release" grep -q "^commit=$C2$" "$DEPLOY_ROOT/blue/.release"
rm -f "$W/fail-health-blue"
guard_clean

# ----------------------------------------------------------------------------------------------------------- status
t "status before the switch-over"
new_world
run_deploy status
eq "$RC" 0 "exit code"
has "$OUT" "not switched over" "message"

t "status shows both releases, rollback readiness, drift and history"
init_at C2
run_deploy deploy
run_deploy status
eq "$RC" 0 "exit code"
has "$OUT" "live  green ${C4:0:12}  PR #4" "live release"
has "$OUT" "idle  blue  ${C2:0:12}  PR #2" "idle release"
has "$OUT" "rollback: ready" "rollback readiness"
has "$OUT" "drift: none" "no drift"
has "$OUT" "mounted: green" "mount state from pipeline-live"
has "$OUT" "deploy   blue  -> green ${C4:0:12}  PR #4" "history"
has "$OUT" "init" "init in the history"
touch "$DEPLOY_ROOT/green/stray.txt"
run_deploy status
has "$OUT" "drift: the live tree differs" "drift shown"
has "$OUT" "stray.txt" "the drifted file is named"
touch "$W/fail-build"
run_deploy deploy "$C2" --force
run_deploy status
has "$OUT" "idle  blue  no release" "a failed attempt shows on the idle slot"
has "$OUT" "rollback: not possible" "rollback not possible"
has "$OUT" "aborted" "aborted attempt in the history"

# ------------------------------------------------------------------------------------------------------ concurrency
t "only one bin/deploy runs at a time"
init_at C2
exec 8>>"$DEPLOY_LOCK"
flock -n 8
mark_calls
run_deploy deploy
eq "$RC" 1 "exit code while the lock is held"
has "$OUT" "another bin/deploy is running" "reason"
hasnt "$(since_mark)" "gh api" "did nothing"
run_deploy rollback
eq "$RC" 1 "rollback also waits for the lock"
run_deploy status
eq "$RC" 0 "status does not need the lock"
exec 8>&-
run_deploy deploy
eq "$RC" 0 "works once the lock is free"

t "bin/pipeline rebuild refuses on the live mount"
# shellcheck disable=SC2016 # the literal text in bin/pipeline
check "rebuild checks mountpoint" grep -q 'mountpoint -q "$P"' "$REPO/bin/pipeline"
OUT=$(sed -n '/^  rebuild)/,/^    fi/p' "$REPO/bin/pipeline")
has "$OUT" "use bin/deploy" "message"

summary
