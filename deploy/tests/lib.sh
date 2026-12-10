# shellcheck shell=bash
# The stub bodies are single-quoted on purpose (they expand when the stub runs), and C1..C5 and OLD_* are read by the
# test scripts that source this file.
# shellcheck disable=SC2016,SC2034
# Shared helpers for the blue-green tests: assertions and a fake host in a temporary folder.
#
# The fake host has a bare git "remote", today's single checkout (with data, an uncommitted change and a linked worktree),
# a systemd folder and an sbin folder, and stubs for systemctl, pipeline-live, gh, build, verify, replay, quiet and health.
# Every DEPLOY_* variable points into it, and the real sudo, systemctl, mount, umount, gh, curl, npm and mvn are shadowed
# on PATH by guards that fail and log, so a forgotten override can never reach the real host.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
DEPLOY="$REPO/bin/deploy"
PASS=0
FAILS=0
CURRENT=""
WORLDS=()

if [ "$(id -u)" = 0 ]; then
  echo "refusing to run the deploy tests as root" >&2
  exit 2
fi

t() {
  CURRENT=$1
  printf -- '--- %s\n' "$1"
}
ok() { PASS=$((PASS + 1)); }
no() {
  FAILS=$((FAILS + 1))
  printf '    FAIL [%s]: %s\n' "$CURRENT" "$*"
}
check() { # check <description> <command...>
  local d=$1
  shift
  if "$@"; then ok; else no "$d"; fi
}
eq() { # eq <actual> <expected> <description>
  if [ "$1" = "$2" ]; then ok; else no "$3: expected [$2], got [$1]"; fi
}
has() { # has <text> <needle> <description>
  if grep -qF -- "$2" <<<"$1"; then ok; else no "$3: [$2] not found in: $(tail -n 20 <<<"$1")"; fi
}
hasnt() { # hasnt <text> <needle> <description>
  if grep -qF -- "$2" <<<"$1"; then no "$3: [$2] should not appear"; else ok; fi
}

summary() {
  local w
  for w in "${WORLDS[@]}"; do
    chmod -R u+w "$w" 2>/dev/null
    rm -rf "$w"
  done
  printf '\n%s: %d passed, %d failed\n' "$(basename "$0")" "$PASS" "$FAILS"
  [ "$FAILS" = 0 ]
}

stub() { # stub <name> <body>: an executable script in the fake host's stub folder
  printf '#!/bin/bash\n%s\n' "$2" >"$W/stubs/$1"
  chmod +x "$W/stubs/$1"
}

calls() { cat "$W/calls.log" 2>/dev/null; }
line_of() { grep -nF -- "$2" <<<"$1" | head -n 1 | cut -d: -f1; } # line_of <text> <needle>
since_mark() { awk '/^-- mark --$/ { buf = ""; next } { buf = buf $0 "\n" } END { printf "%s", buf }' "$W/calls.log"; }
mark_calls() { echo "-- mark --" >>"$W/calls.log"; }

run_deploy() { # run_deploy <args...>: sets OUT and RC
  OUT=$("$DEPLOY" "$@" 2>&1)
  RC=$?
  printf '%s\n' "$OUT" >>"$W/output.log"
}

commit() { # commit <repo> <message>: change app.txt and commit; prints the sha
  echo "$2" >>"$1/app.txt"
  git -C "$1" add -A
  git -C "$1" commit -q -m "$2"
  git -C "$1" rev-parse HEAD
}

new_world() {
  W=$(mktemp -d "${TMPDIR:-/tmp}/bluegreen-test.XXXXXX")
  W=$(cd "$W" && pwd -P)
  WORLDS+=("$W")
  mkdir -p "$W/stubs" "$W/guard" "$W/etc/systemd/system" "$W/sbin" "$W/pipeline-wt" "$W/home"
  : >"$W/calls.log"

  local g
  for g in sudo systemctl mount umount gh curl npm mvn java uv; do
    printf '#!/bin/bash\necho "guard: the test reached the real %s $*" >>"%s/guard.log"\nexit 99\n' "$g" "$W" >"$W/guard/$g"
    chmod +x "$W/guard/$g"
  done

  export HOME="$W/home"
  export GIT_CONFIG_GLOBAL="$W/gitconfig" GIT_CONFIG_NOSYSTEM=1
  git config --global user.name "Test Runner"
  git config --global user.email "runner@example.invalid"
  git config --global init.defaultBranch main
  git config --global advice.detachedHead false

  export FAKE_WORLD=$W
  export PATH="$W/guard:$PATH"
  export USER=tester
  export DEPLOY_LIVE="$W/pipeline" DEPLOY_ROOT="$W/pipeline-deploy" DEPLOY_DATA="$W/pipeline-data" DEPLOY_DEV="$W/pipeline-dev"
  export DEPLOY_REMOTE="$W/remote.git" DEPLOY_REPO="example/task-pipeline"
  export DEPLOY_SYSTEMCTL="$W/stubs/systemctl" DEPLOY_LIVECTL="$W/stubs/livectl" DEPLOY_GH="$W/stubs/gh"
  export DEPLOY_BUILD="$W/stubs/build" DEPLOY_VERIFY="$W/stubs/verify" DEPLOY_REPLAY="$W/stubs/replay"
  export DEPLOY_QUIET="$W/stubs/quiet" DEPLOY_HEALTH="$W/stubs/health"
  export DEPLOY_LOCK="$W/deploy.lock" DEPLOY_SUDO="" DEPLOY_SYSTEMD_DIR="$W/etc/systemd/system" DEPLOY_SBIN="$W/sbin"
  export DEPLOY_SBX="$W/guard/sudo" DEPLOY_CURL="$W/guard/curl" DEPLOY_TOOLS="$W/guard" DEPLOY_UV="$W/guard/uv"
  unset DEPLOY_HISTORY DEPLOY_ARTIFACTS

  stub systemctl '
echo "systemctl $*" >>"$FAKE_WORLD/calls.log"
if [ "$1" = is-active ]; then
  u=${!#}
  [ -f "$FAKE_WORLD/inactive-$u" ] && exit 3
  exit 0
fi
if [ "$1" = show ]; then printf "ActiveState=active\nMainPID=4242\nNRestarts=0\nSubState=running\n"; fi
exit 0'

  # pipeline-live: records the mounted colour in $W/mounted and LIVE like the real helper (no real mounts)
  stub livectl '
echo "livectl $*" >>"$FAKE_WORLD/calls.log"
case "$1" in
  switch)
    case "$2" in blue|green) ;; *) exit 2 ;; esac
    [ -f "$FAKE_WORLD/fail-switch" ] || [ -f "$FAKE_WORLD/fail-switch-$2" ] && { echo "fake mount failure" >&2; exit 1; }
    [ -d "$DEPLOY_ROOT/$2/.git" ] && [ -d "$DEPLOY_ROOT/$2/data" ] || { echo "no slot $2" >&2; exit 1; }
    [ -z "$(ls -A "$DEPLOY_ROOT/$2/data")" ] || { echo "data of $2 not empty" >&2; exit 1; }
    [ -d "$DEPLOY_LIVE" ] && [ ! -L "$DEPLOY_LIVE" ] && [ -z "$(ls -A "$DEPLOY_LIVE")" ] || { echo "no empty mount point" >&2; exit 1; }
    echo "$2" >"$FAKE_WORLD/mounted"
    echo "$2" >"$DEPLOY_ROOT/LIVE.tmp" && mv -f "$DEPLOY_ROOT/LIVE.tmp" "$DEPLOY_ROOT/LIVE" ;;
  umount) echo none >"$FAKE_WORLD/mounted" ;;
  mount) cp "$DEPLOY_ROOT/LIVE" "$FAKE_WORLD/mounted" ;;
  status) echo "mounted: $(cat "$FAKE_WORLD/mounted" 2>/dev/null || echo none)" ;;
  *) exit 2 ;;
esac'

  # gh: answers "repos/<repo>/commits/<sha>/pulls" from $W/prs (lines: <sha> <number> <base> <merged yes|no>) and
  # applies the --jq filter with the real jq, so the filter in bin/deploy is tested too
  stub gh '
echo "gh $*" >>"$FAKE_WORLD/calls.log"
[ "$1" = api ] || exit 1
path=$2
shift 2
repo=${path#repos/}; repo=${repo%%/commits/*}
sha=${path#repos/*/commits/}; sha=${sha%/pulls}
[ "$repo" = "$DEPLOY_REPO" ] || { echo "unexpected repo $repo" >&2; exit 1; }
[ -f "$FAKE_WORLD/gh-down" ] && { echo "HTTP 502" >&2; exit 1; }
json="[]"
while read -r s n base merged; do
  [ "$s" = "$sha" ] || continue
  m=null; [ "$merged" = yes ] && m="\"2026-12-01T00:00:00Z\""
  json="[{\"number\": $n, \"merged_at\": $m, \"base\": {\"ref\": \"$base\"}}]"
done <"$FAKE_WORLD/prs"
if [ "${1:-}" = --jq ]; then printf "%s" "$json" | jq -r "$2"; else printf "%s\n" "$json"; fi'

  stub build '
slot=$1
echo "build $(basename "$slot") $(git -C "$slot" rev-parse --short HEAD)" >>"$FAKE_WORLD/calls.log"
[ -f "$FAKE_WORLD/fail-build" ] && exit 1
mkdir -p "$slot/api/target" "$slot/worker/.venv/bin" "$slot/mcp/.venv/bin" "$slot/web/dist"
echo jar >"$slot/api/target/pipeline-api.jar"
echo py >"$slot/worker/.venv/bin/python"
echo py >"$slot/mcp/.venv/bin/python"
echo html >"$slot/web/dist/index.html"'
  stub verify '
echo "verify $(basename "$1")" >>"$FAKE_WORLD/calls.log"
[ ! -f "$FAKE_WORLD/fail-verify" ]'
  stub replay '
echo "replay $(basename "$1")" >>"$FAKE_WORLD/calls.log"
[ ! -f "$FAKE_WORLD/fail-replay" ]'
  stub quiet '
echo "quiet" >>"$FAKE_WORLD/calls.log"
if [ -f "$FAKE_WORLD/not-quiet" ]; then echo "{\"quiet\": false, \"reasons\": [\"harbor run in progress\"]}"; exit 1; fi
echo "{\"quiet\": true}"'
  # health fails while the colour named by $W/fail-health-<colour> is mounted
  stub health '
c=$(cat "$FAKE_WORLD/mounted" 2>/dev/null || echo none)
echo "health $c" >>"$FAKE_WORLD/calls.log"
[ ! -f "$FAKE_WORLD/fail-health-$c" ]'

  make_remote
  make_old_layout
}

make_remote() {
  local src="$W/src"
  git init -q "$src"
  cp "$REPO/.gitignore" "$src/.gitignore"
  mkdir -p "$src/deploy" "$src/worker"
  cp -R "$REPO/deploy/bluegreen" "$src/deploy/"
  echo "worker" >"$src/worker/main.py"
  C1=$(commit "$src" "first release")
  C2=$(commit "$src" "second release")
  C3=$(commit "$src" "pushed straight to main")
  C4=$(commit "$src" "fourth release")
  git -C "$src" checkout -q -b feature/unmerged
  C5=$(commit "$src" "unmerged work")
  git -C "$src" checkout -q main
  git clone -q --bare "$src" "$W/remote.git"
  # C3 has no pull request; C5 has an open (unmerged) one
  printf '%s 1 main yes\n%s 2 main yes\n%s 4 main yes\n%s 5 main no\n' "$C1" "$C2" "$C4" "$C5" >"$W/prs"
}

# Today's layout: the single checkout with runtime data inside, a local change and a linked worktree
make_old_layout() {
  git clone -q "$W/remote.git" "$W/pipeline"
  mkdir -p "$W/pipeline/data/tasks/fam-1/v1" "$W/pipeline/data/kafka" "$W/pipeline/data/temporal"
  echo "task" >"$W/pipeline/data/tasks/fam-1/v1/instruction.md"
  echo "cluster.id=abc" >"$W/pipeline/data/kafka/meta.properties"
  echo "sqlite" >"$W/pipeline/data/temporal/temporal.db"
  echo "uncommitted work" >>"$W/pipeline/app.txt"
  git -C "$W/pipeline" worktree add -q "$W/pipeline-wt/feat" -b feat/wt origin/main
  printf '[Service]\nExecStart=/home/coder/pipeline/old\n' >"$W/etc/systemd/system/pipeline-api.service"
  mkdir -p "$W/etc/systemd/system/pipeline-proxy.service.d"
  echo "# an older blue-green.conf" >"$W/etc/systemd/system/pipeline-proxy.service.d/blue-green.conf"
  snapshot_old_layout
}

snapshot_old_layout() {
  OLD_DATA=$(tree_listing "$W/pipeline/data")
  OLD_ETC=$(tree_listing "$W/etc")
  OLD_SBIN=$(tree_listing "$W/sbin")
  OLD_STATUS=$(git -C "$W/pipeline" status --porcelain)
}

tree_listing() { # every file under a folder with a checksum of its content (relative paths)
  (cd "$1" && find . -type f -print0 | sort -z | xargs -0 -r md5sum)
}

live_is() { cat "$DEPLOY_ROOT/LIVE" 2>/dev/null; }

guard_clean() { check "nothing reached the real host" test ! -s "$W/guard.log"; }

# init_at <C1..C5>: a new fake host that has gone through a successful switch-over to that commit. Takes the variable
# name, because new_world makes new commits (and new shas).
init_at() {
  new_world
  run_deploy init "${!1}"
  if [ "$RC" != 0 ]; then
    no "setup: init $1 failed: $(tail -n 15 <<<"$OUT")"
  fi
}
