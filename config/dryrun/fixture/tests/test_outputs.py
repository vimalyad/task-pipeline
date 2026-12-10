import json
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.fixture(scope="session")
def evaluation():
    code = "import runpy,sys;sys.path.insert(0,'/verify');runpy.run_path('/verify/verify.py',run_name='__main__')"
    completed = subprocess.run([sys.executable, "-I", "-c", code], check=True, capture_output=True, text=True)
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    Path("/logs/verifier/assessment.json").write_text(json.dumps(report))
    return report


@pytest.mark.parametrize("case", ['small', 'negative', 'large', 'single', 'wide'])
def test_case(evaluation, case):
    assert case in evaluation.get("gates", {}), evaluation.get("reason", "missing case")
    assert evaluation["gates"][case]["passed"] is True, evaluation["gates"][case]


def test_all_cases_present(evaluation):
    assert set(evaluation.get("gates", {})) == set(['small', 'negative', 'large', 'single', 'wide'])
    assert evaluation["passed"] is True
