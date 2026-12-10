#!/bin/bash
#
# Standard TerminalCraft verifier. The only task specific file is
# tests/test_outputs.py, which this runs. Keep the reward tail below byte
# identical across every task: pytest exits 0 -> reward 1, otherwise reward 0.
#
# -I is load-bearing, not style. `-m` puts the cwd on sys.path[0] and python
# honours PYTHON* env vars. Without -I a file left in the working directory, or a
# PYTHONPATH pointing at other code, could shadow a module the suite imports.

mkdir -p /logs/verifier
python3 -I -m pytest "$(dirname "$0")/test_outputs.py" -rA
status=$?

# Whatever happened above, a reward file that is already there (read-only, or a
# directory) must not survive to be read as the verdict.
chmod -R u+rwX /logs/verifier/reward.txt /logs/verifier/reward.json 2>/dev/null
rm -rf /logs/verifier/reward.txt /logs/verifier/reward.json
(exit "$status")

if [ $? -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
  echo '{"reward": 1.0, "resolved": 1}' > /logs/verifier/reward.json
else
  echo 0 > /logs/verifier/reward.txt
  echo '{"reward": 0.0, "resolved": 0}' > /logs/verifier/reward.json
fi
