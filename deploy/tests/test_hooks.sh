#!/bin/bash
# The branch rules in .githooks: pre-commit refuses main and the deploy slots, pre-push refuses main.
# Uses throwaway repositories only. Run: bash deploy/tests/test_hooks.sh
set -u
# shellcheck source=deploy/tests/lib.sh
. "$(dirname "$0")/lib.sh"

new_world
HOOKS="$REPO/.githooks"
mk_repo() { # mk_repo <path>: a clone of the fake remote with the repository's hooks enabled
  git clone -q "$W/remote.git" "$1"
  git -C "$1" config core.hooksPath "$HOOKS"
}
try_commit() { # try_commit <repo>: sets OUT and RC
  echo "x$RANDOM" >>"$1/app.txt"
  git -C "$1" add app.txt
  OUT=$(git -C "$1" commit -q -m "a change" 2>&1)
  RC=$?
}

t "pre-commit refuses a commit on main"
mk_repo "$W/dev"
try_commit "$W/dev"
eq "$RC" 1 "exit code"
has "$OUT" "refusing to commit on main" "reason"
has "$OUT" "pull request" "explains the flow"
eq "$(git -C "$W/dev" rev-parse HEAD)" "$C4" "no commit made"

t "pre-commit allows a feature branch"
git -C "$W/dev" checkout -q -b fix/something
try_commit "$W/dev"
eq "$RC" 0 "exit code ($OUT)"
check "commit made" test "$(git -C "$W/dev" rev-parse HEAD)" != "$C4"

t "pre-commit allows a linked worktree on a branch and refuses one on main"
git -C "$W/dev" worktree add -q "$W/wt-branch" -b ops/thing origin/main
try_commit "$W/wt-branch"
eq "$RC" 0 "branch worktree"
git -C "$W/dev" checkout -q --detach
git -C "$W/dev" worktree add -q "$W/wt-main" main
try_commit "$W/wt-main"
eq "$RC" 1 "worktree on main"

t "pre-commit refuses inside a deploy slot, even on a branch or detached"
mkdir -p "$DEPLOY_ROOT"
mk_repo "$DEPLOY_ROOT/blue"
git -C "$DEPLOY_ROOT/blue" checkout -q --detach
try_commit "$DEPLOY_ROOT/blue"
eq "$RC" 1 "detached in a slot"
has "$OUT" "deploy slots only hold merged releases" "reason"
git -C "$DEPLOY_ROOT/blue" checkout -q -b fix/in-slot
try_commit "$DEPLOY_ROOT/blue"
eq "$RC" 1 "branch in a slot"

t "pre-commit outside the deploy root is not affected by a similar name"
mk_repo "$W/pipeline-deploy-other"
git -C "$W/pipeline-deploy-other" checkout -q -b fix/x
try_commit "$W/pipeline-deploy-other"
eq "$RC" 0 "sibling folder with a longer name"

t "pre-push refuses main and allows a branch"
OUT=$(git -C "$W/dev" push -q origin fix/something 2>&1)
eq "$?" 0 "push a branch ($OUT)"
OUT=$(git -C "$W/dev" push -q origin fix/something:main 2>&1)
RC=$?
eq "$RC" 1 "push to main"
has "$OUT" "refusing to push" "reason"
eq "$(git -C "$W/remote.git" rev-parse main)" "$C4" "main on the remote unchanged"
OUT=$(git -C "$W/dev" push -q origin --delete main 2>&1)
eq "$?" 1 "deleting main is refused too"

t "pre-push reads every ref line"
OUT=$(printf 'refs/heads/a 1111 refs/heads/a 0000\nrefs/heads/b 2222 refs/heads/main 3333\n' | "$HOOKS/pre-push" origin url 2>&1)
eq "$?" 1 "main among several refs"
OUT=$(printf 'refs/heads/a 1111 refs/heads/a 0000\nrefs/heads/main 2222 refs/heads/mainline 3333\n' | "$HOOKS/pre-push" origin url 2>&1)
eq "$?" 0 "branches only (local main pushed to another name)"

t "hooks are executable"
check "pre-commit executable" test -x "$HOOKS/pre-commit"
check "pre-push executable" test -x "$HOOKS/pre-push"

summary
