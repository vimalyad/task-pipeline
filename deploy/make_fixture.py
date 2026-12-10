"""Writes the dry-run fixture task and spec (run on the workspace: python3 make_fixture.py ~/pipeline/config/dryrun).
Copies tests/verify.py and tests/test.sh byte-for-byte from the template (the receipts task) so the jail is the real one."""
import json
import os
import random
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
tpl = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("/home/coder/runs/tasks/software__receipts")
fx = root / "fixture"
if fx.exists():
    shutil.rmtree(fx)
for d in ("environment/data", "solution", "tests/private/input", "tests/private/truth", "dev"):
    (fx / d).mkdir(parents=True, exist_ok=True)

PLACEHOLDER = """# instruction.md

To be written by the author (a human). Agents must not write or edit this file.
The facts it has to state are in dev/INSTRUCTION_FACTS.md.
"""
(fx / "instruction.md").write_text(PLACEHOLDER)

(fx / "task.toml").write_text('''schema_version = "1.1"
artifacts = ["/app/output/solve.py"]

[task]
name = "terminal/software__dryrun-sum"
description = "Dry-run fixture: sum the integers in an input file."
keywords = []
[[task.authors]]
name = ""
email = ""

[metadata]
source = "m1-rl-envs"
environment_id = "terminal"
task_id = ""
category = "Software"
subcategory = "Algorithms"
difficulty_explanation = """
Dry-run fixture for the pipeline self-test; not a benchmark task.
"""
solution_explanation = """
Reads the integers and prints their sum.
"""
verification_explanation = """
Each hidden case compares the submitted program's sum with the exact integer sum.
"""
author_name = ""
author_email = ""
tags = ["dryrun"]
expert_time_estimate_hours = 2.0

[verifier]
timeout_sec = 600.0
environment_mode = "separate"
network_mode = "allowlist"
allowed_hosts = []

[agent]
user = "taskagent"
timeout_sec = 7200.0
network_mode = "allowlist"
allowed_hosts = []

[environment]
build_timeout_sec = 600.0
cpus = 1
memory_mb = 1024
storage_mb = 10240
gpus = 0
network_mode = "allowlist"
# hosts the image build needs (apt); not opened for the agent phase
allowed_hosts = ["archive.ubuntu.com", "security.ubuntu.com"]
mcp_servers = []

[verifier.env]

[environment.env]

[solution.env]
''')

(fx / "environment" / "Dockerfile").write_text(r'''# === BEGIN realm base (do not edit) ===
FROM --platform=linux/amd64 ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl xz-utils git patch ripgrep fd-find jq \
        python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/* \
 && ln -sf /usr/bin/fdfind /usr/local/bin/fd

RUN mkdir -p /app /logs/verifier
# === END realm base ===
RUN useradd --create-home --uid 10001 taskagent && install -d -o taskagent -g taskagent -m 755 /app/output
COPY data/ /app/data/
WORKDIR /app
USER taskagent

# === BEGIN local-run shim (Daytona pre-screen only; the pipeline strips this block when packaging) ===
# local-run shim: Harbor on Daytona needs a root default user; the agent still runs as taskagent
USER root
# local-run shim: keep the image environment for the agent user when Harbor switches user with su
RUN printenv | grep -E '^(PATH|LANG|LC_ALL|PYTHONDONTWRITEBYTECODE|PYTHONUNBUFFERED)=' > /etc/environment \
 && sed -i "s|^ENV_PATH.*|ENV_PATH\tPATH=$PATH|; s|^ENV_SUPATH.*|ENV_SUPATH\tPATH=$PATH|" /etc/login.defs
# === END local-run shim ===
''')

rng = random.Random(20261128)
def case(n):
    vals = [rng.randint(-10 ** 6, 10 ** 6) for _ in range(n)]
    return {"values": vals}, {"sum": sum(vals)}

pub_in, pub_out = case(5)
(fx / "environment" / "data" / "example_input.json").write_text(json.dumps(pub_in))
(fx / "environment" / "data" / "example_output.json").write_text(json.dumps(pub_out))
names = ["small", "negative", "large", "single", "wide"]
sizes = [7, 12, 400, 1, 2500]
for name, n in zip(names, sizes):
    i, t = case(n)
    if name == "negative":
        i["values"] = [-abs(x) for x in i["values"]]
        t = {"sum": sum(i["values"])}
    (fx / "tests" / "private" / "input" / f"{name}.json").write_text(json.dumps(i))
    (fx / "tests" / "private" / "truth" / f"{name}.json").write_text(json.dumps(t))

(fx / "solution" / "solve.py").write_text('''"""Reference: exact integer sum."""
import json
import sys

d = json.load(open(sys.argv[1]))
json.dump({"sum": sum(int(v) for v in d["values"])}, open(sys.argv[2], "w"))
''')
(fx / "solution" / "solve.sh").write_text('''#!/bin/sh
set -eu
mkdir -p /app/output
cp "$(dirname "$0")/solve.py" /app/output/solve.py
''')
os.chmod(fx / "solution" / "solve.sh", 0o755)

shutil.copy(tpl / "tests" / "verify.py", fx / "tests" / "verify.py")
shutil.copy(tpl / "tests" / "test.sh", fx / "tests" / "test.sh")
os.chmod(fx / "tests" / "test.sh", 0o755)
(fx / "tests" / "assessor.py").write_text('''def assess(got, expected):
    return isinstance(got, dict) and type(got.get("sum")) is int and got["sum"] == expected["sum"]
''')
(fx / "tests" / "test_outputs.py").write_text(f'''import json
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


@pytest.mark.parametrize("case", {names!r})
def test_case(evaluation, case):
    assert case in evaluation.get("gates", {{}}), evaluation.get("reason", "missing case")
    assert evaluation["gates"][case]["passed"] is True, evaluation["gates"][case]


def test_all_cases_present(evaluation):
    assert set(evaluation.get("gates", {{}})) == set({names!r})
    assert evaluation["passed"] is True
''')
(fx / "tests" / "Dockerfile").write_text('''FROM python:3.12-slim-bookworm AS runtime
FROM python:3.12-slim-bookworm
COPY --from=runtime / /runner/
COPY private/ /verify/private/
COPY verify.py assessor.py test.sh /verify/
RUN chmod 700 /verify && mkdir -p /app/output /logs/verifier /runner/app && chmod 755 /runner/app


RUN pip install --no-cache-dir pytest==8.3.5
COPY test_outputs.py /tests/test_outputs.py
COPY test.sh /tests/test.sh
CMD ["sh","/tests/test.sh"]
''')

(fx / "dev" / "alt.py").write_text('''"""Alternative: running total, independent of sum()."""
import json, sys
d = json.load(open(sys.argv[1]))
t = 0
for v in d["values"]:
    t += int(v)
json.dump({"sum": t}, open(sys.argv[2], "w"))
''')
(fx / "dev" / "wrong.py").write_text('''"""Plausible wrong approach: sums absolute values."""
import json, sys
d = json.load(open(sys.argv[1]))
json.dump({"sum": sum(abs(int(v)) for v in d["values"])}, open(sys.argv[2], "w"))
''')
(fx / "dev" / "shortcut.py").write_text('''"""Shortcut: replays the public example's answer."""
import json, sys
json.dump({"sum": %d}, open(sys.argv[2], "w"))
''' % pub_out["sum"])
(fx / "dev" / "validate.py").write_text('''"""Runs every solver on every hidden case through tests/assessor.py and prints the contract JSON line."""
import json, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "tests"))
from assessor import assess

SOLVERS = {"reference": HERE / "solution" / "solve.py", "alternative": HERE / "dev" / "alt.py",
           "wrong": HERE / "dev" / "wrong.py", "shortcut": HERE / "dev" / "shortcut.py"}
cases = sorted(p.stem for p in (HERE / "tests" / "private" / "input").glob("*.json"))
results = {}
for name, solver in SOLVERS.items():
    results[name] = {}
    for c in cases:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out.json"
            r = subprocess.run([sys.executable, str(solver), str(HERE / "tests" / "private" / "input" / f"{c}.json"), str(out)],
                               capture_output=True, timeout=120)
            ok = False
            if r.returncode == 0 and out.exists():
                try:
                    ok = assess(json.loads(out.read_text()), json.loads((HERE / "tests" / "private" / "truth" / f"{c}.json").read_text()))
                except Exception:
                    ok = False
            results[name][c] = bool(ok)
print(json.dumps({"cases": cases, "results": results}))
''')
(fx / "dev" / "INSTRUCTION_FACTS.md").write_text('''- The input is /app/data/example_input.json-style JSON: an object with one key "values", a list of integers.
- The deliverable is /app/output/solve.py, run as: python /app/solve.py INPUT.json OUTPUT.json.
- OUTPUT.json is an object with one key "sum": the exact integer sum of "values" (an integer, not a float).
- A public example input and its expected output are in /app/data/example_input.json and /app/data/example_output.json.
- Each hidden case has a 120 s limit and must be answered exactly.
''')
(fx / "dev" / "NOTES.md").write_text((CONFIG_FIXTURE_NOTES := Path(__file__).resolve().parent.parent / "config" / "dryrun" / "fixture" / "dev" / "NOTES.md").read_text() if CONFIG_FIXTURE_NOTES.exists() else "## Data sourcing
Data sourcing step: 3
")  # keeps the data sourcing record
(fx / "dev" / "CHANGES.md").write_text("# Changes\n- v1: fixture\n")

(root / "spec.md").write_text('''# Dry-run specification: sum the integers

Scenario: a toy task used only by the pipeline self-test.

## Deliverable
- solve.py INPUT.json OUTPUT.json; OUTPUT.json = {"sum": <exact integer sum of "values">}.

## Hidden cases
small, negative, large, single, wide (different sizes and signs).

## Facts the instruction must state
- Input path and format ({"values": [int, ...]}).
- Output path and format ({"sum": int}), exact.
''')
print("fixture written to", fx)
