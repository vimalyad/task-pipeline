"""Runs every solver on every hidden case through tests/assessor.py and prints the contract JSON line."""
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
