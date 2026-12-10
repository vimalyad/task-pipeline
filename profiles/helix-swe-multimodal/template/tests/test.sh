#!/bin/bash
# Grading harness for the swe realm. The orchestrator only -- steps live in helpers/.
#
#   1  find the repo
#   2  apply the collected agent patch to a clean repo
#   2a save the reconstructed agent diff and apply hidden tests
#   4  run the task's test command  helpers/run_tests.sh
#   5  parse the output             log_parsers.py
#   6  score                        helpers/score.py
#
# The separate verifier starts with a clean repository. The agent patch is
# applied only outside protected_paths; hidden tests come from test_patch.diff.
#
# See helpers/lib.sh for the reward contract. In short: 1.0 is written only by
# a scorer that saw every required test pass by name, and 0.0 from any failure
# path always carries harness_error=1.

set -euo pipefail

HELPERS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/helpers"
. "$HELPERS/lib.sh"

harness_init

step "1 locate repo"
REPO=$(find_repo)
log "repo: $REPO"

step "2 apply agent patch"
python3 "$HELPERS/apply_agent_patch.py" \
    --repo "$REPO" \
    --patch /logs/artifacts/model.patch \
    --config /tests/config.json \
    --test-patch /tests/test_patch.diff \
    --manifest "$VERIFIER_DIR/restore.json" \
    --agent-diff "$VERIFIER_DIR/agent_patch.diff" >>"$RUN_LOG" 2>&1 \
    || die "could not apply the agent and hidden test patches"

step "4 run tests"
RC_FILE=$(mktemp)
OUT_FILE="$VERIFIER_DIR/test-cmd-stdout.txt"
ERR_FILE="$VERIFIER_DIR/test-cmd-stderr.txt"
bash "$HELPERS/run_tests.sh" "$REPO" "$RUN_LOG" "$RC_FILE" "$OUT_FILE" "$ERR_FILE" \
    || die "the test command could not be launched"
TEST_RC=$(cat "$RC_FILE")

step "5 parse output"
# The runner's own streams, kept separate and free of this harness's output.
python3 /tests/log_parsers.py "$OUT_FILE" "$ERR_FILE" /tmp/results.json /tests/config.json \
    || die "log_parsers.py failed on the test output"
[ -s /tmp/results.json ] || die "log_parsers.py produced no results file"
cp -f /tmp/results.json "$VERIFIER_DIR/results.json"

step "6 score"
set +e
python3 "$HELPERS/score.py" \
    --results /tmp/results.json \
    --config /tests/config.json \
    --test-rc "$TEST_RC" \
    --verifier-dir "$VERIFIER_DIR" \
    --restore-manifest "$VERIFIER_DIR/restore.json" \
    --correctness /tmp/correctness.json 2>&1 | tee -a "$RUN_LOG"
SCORE_RC=${PIPESTATUS[0]}
set -e

# score.py has written its own reward.json and diagnostic; do not overwrite
# them with a vaguer one from the trap.
cp -f "$RUN_LOG" "$VERIFIER_DIR/test-output.txt" 2>/dev/null || true
trap - EXIT
exit "$SCORE_RC"
