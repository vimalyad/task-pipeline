#!/bin/bash
# Runs every blue-green test: bash -n (and shellcheck, when installed) on the scripts, the pipeline-live helper tests and
# the fake-host flows of bin/deploy and the git hooks. Nothing touches the real services, mounts or systemd.
# Run from anywhere: bash deploy/tests/run.sh
set -u
here=$(cd "$(dirname "$0")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
if [ "$(id -u)" = 0 ]; then
  echo "run the tests as a normal user, never as root" >&2
  exit 2
fi
cd "$repo" || exit 2
failed=()

new_scripts=(bin/deploy .githooks/pre-commit .githooks/pre-push deploy/tests/run.sh deploy/tests/lib.sh
  deploy/tests/test_deploy.sh deploy/tests/test_hooks.sh)
echo "== bash -n"
for s in "${new_scripts[@]}" bin/pipeline bin/tunnel.sh bin/watchdog.sh; do
  bash -n "$s" || failed+=("bash -n $s")
done
python3 -c 'import sys; compile(open(sys.argv[1]).read(), sys.argv[1], "exec")' deploy/bluegreen/pipeline-live ||
  failed+=("compile pipeline-live")

echo "== shellcheck"
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck -x "${new_scripts[@]}" || failed+=(shellcheck)
else
  echo "shellcheck is not installed: skipped"
fi

echo "== pipeline-live"
python3 "$here/test_pipeline_live.py" || failed+=(test_pipeline_live.py)
echo "== git hooks"
bash "$here/test_hooks.sh" || failed+=(test_hooks.sh)
echo "== bin/deploy"
bash "$here/test_deploy.sh" || failed+=(test_deploy.sh)

echo
if [ "${#failed[@]}" -gt 0 ]; then
  echo "FAILED: ${failed[*]}"
  exit 1
fi
echo "all blue-green tests passed"
