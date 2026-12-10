"""Grade /app/output/solve.py on the hidden cases.

verify.py runs once per session and assesses every case; its last stdout line is the
verdict. A harness failure is an error, a candidate failure is data.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ASSESSMENT = Path("/logs/verifier/assessment.json")
CASES = ['aliases', 'case', 'resampled', 'restarted', 'shuffled', 'wide']


@pytest.fixture(scope="session")
def evaluation():
    run = subprocess.run([sys.executable, "-I", str(HERE / "verify.py")], capture_output=True, text=True)
    lines = run.stdout.strip().splitlines()
    if run.returncode != 0 or not lines:
        pytest.fail(f"verify.py harness failure (status {run.returncode}): {run.stderr.strip()[-600:]}")
    report = json.loads(lines[-1])
    try:
        ASSESSMENT.parent.mkdir(parents=True, exist_ok=True)
        ASSESSMENT.write_text(json.dumps(report, indent=2))
    except OSError:  # diagnostics only
        pass
    return report


@pytest.mark.parametrize("case", CASES)
def test_required_artifact_replay(evaluation, case):
    """Check the designated replay against its private reference outcome."""
    assert case in evaluation.get("gates", {}), evaluation.get("reason", "missing replay")
    details = evaluation["gates"][case]
    assert details["passed"] is True, details


def test_all_replays_present(evaluation):
    """Require every incident and hidden replay to contribute to the binary verdict."""
    assert set(evaluation.get("gates", {})) == set(CASES)
    assert evaluation["passed"] is True
