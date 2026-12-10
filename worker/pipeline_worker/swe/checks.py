"""Model-free checks for Helix swe_multimodal task versions.

Kept separate from ``validation.py`` on purpose: that module and its
``REQUIRED`` constant are the realm-terminalcraft contract (pinned by
``worker/tests/test_profiles.py``). The swe_multimodal pipeline has a different
task layout and a *different grading contract* -- SWE-bench-style
``fail_to_pass`` / ``pass_to_pass`` test IDs graded by ``tests/log_parsers.py``
-- so its checks live here and the running terminalcraft path stays untouched.

The one check implemented so far is the grading-ID linter (build-order step 1):
it catches the failure that cost the most on the first hand-built task -- test
IDs that the grader's log parser can never see, so the reward is stuck at 0 no
matter how the agent fixes the bug (e.g. Pygments snippet / examplefile IDs that
end in ``::`` with an empty parametrize id, which ``\\S+::\\S+`` never matches).

Why it is faithful: Helix grades by running ``tests/log_parsers.py`` over the
test output and matching the config's F2P/P2P IDs against the parser's *output
keys*. This linter feeds one synthetic PASSED line per ID through the task's
**own** ``tests/log_parsers.py`` (its real CLI) and flags any ID that does not
come back as an output key. If it does not round-trip here, grading can never
match it there.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

# Parsers that key tests on the verbose pytest node ID verbatim (name preserved)
# and accept a plain ``<id> PASSED`` / ``PASSED <id>`` line. For these the
# round-trip is exact, so a miss is a real defect. Other parsers transform the
# name or need surrounding context, so a synthetic single line can't prove a
# miss without false positives -- those are reported as "not verified" instead.
PYTEST_FAMILY = (
    "parse_log_pytest",
    "parse_log_pytest_options",
    "parse_log_pytest_v2",
    "parse_log_pytest_nebo",
)


def _synthetic_log(test_ids: list[str]) -> str:
    """One PASSED line per ID, in both name-first and status-first pytest forms,
    so whichever shape the parser expects, a visible ID is seen."""
    lines = []
    for tid in test_ids:
        lines.append(f"{tid} PASSED")
        lines.append(f"PASSED {tid}")
    return "\n".join(lines) + "\n"


def _run_grader(parser_path: Path, config_path: Path, log_text: str, python: str) -> dict:
    """Drive the task's own log_parsers.py CLI over a synthetic log and return
    its ``{"tests": [...]}`` output. Raises RuntimeError on any failure."""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        stdout_log = tdp / "stdout.log"
        stderr_log = tdp / "stderr.log"
        out_json = tdp / "out.json"
        stdout_log.write_text(log_text)
        stderr_log.write_text("")
        # -I: isolated (no cwd/PYTHONPATH/site), the untrusted-input convention.
        proc = subprocess.run(
            [python, "-I", str(parser_path), str(stdout_log), str(stderr_log),
             str(out_json), str(config_path)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"log_parsers.py exited {proc.returncode}: {proc.stderr.strip()[:400]}")
        if not out_json.is_file():
            raise RuntimeError("log_parsers.py wrote no output JSON")
        try:
            return json.loads(out_json.read_text())
        except json.JSONDecodeError as e:
            raise RuntimeError(f"log_parsers.py output was not JSON: {e}")


def _status_map(parsed: dict) -> dict[str, str]:
    """Normalise a log_parsers.py result into {name: STATUS} (status upper-cased).
    Accepts both the ``{"tests": [{"name", "status"}]}`` shape and a flat ``{name: status}`` map."""
    out: dict[str, str] = {}
    if isinstance(parsed, dict) and isinstance(parsed.get("tests"), list):
        for t in parsed["tests"]:
            if isinstance(t, dict) and t.get("name"):
                out[t["name"]] = str(t.get("status", "")).upper()
    elif isinstance(parsed, dict):
        for name, status in parsed.items():
            out[str(name)] = str(status).upper()
    return out


def parse_log(task_dir: str | Path, log_text: str, python: str | None = None) -> dict[str, str]:
    """Run the task's own tests/log_parsers.py over a REAL test log and return {name: STATUS}.

    This is the same grader Helix runs; swe.ids uses it to turn a base-state and a gold-state test
    log into FAIL_TO_PASS / PASS_TO_PASS. Raises RuntimeError if the grader can't run."""
    task_dir = Path(task_dir)
    python = python or sys.executable
    parser_path = task_dir / "tests" / "log_parsers.py"
    cfg_path = task_dir / "tests" / "config.json"
    if not parser_path.is_file():
        raise RuntimeError("tests/log_parsers.py is missing")
    if not cfg_path.is_file():
        raise RuntimeError("tests/config.json is missing")
    return _status_map(_run_grader(parser_path, cfg_path, log_text, python))


def grading_id_problems(task_dir: str | Path, python: str | None = None) -> list[str]:
    """Return a list of problem strings for F2P/P2P IDs the grader can't see.

    Empty list == every ID round-trips through the task's own grader. Mirrors
    ``validation.structural_problems``: each string is a human-readable defect.
    """
    task_dir = Path(task_dir)
    python = python or sys.executable  # the worker's own interpreter (>=3.12)
    cfg_path = task_dir / "tests" / "config.json"
    parser_path = task_dir / "tests" / "log_parsers.py"
    probs: list[str] = []

    if not cfg_path.is_file():
        return ["tests/config.json is missing (fail_to_pass / pass_to_pass grading contract)"]
    if not parser_path.is_file():
        return ["tests/log_parsers.py is missing (needed to grade fail_to_pass / pass_to_pass)"]

    try:
        cfg = json.loads(cfg_path.read_text())
    except json.JSONDecodeError as e:
        return [f"tests/config.json is not valid JSON: {e}"]

    f2p = list(cfg.get("fail_to_pass") or [])
    p2p = list(cfg.get("pass_to_pass") or [])
    parser_name = cfg.get("log_parser") or "parse_log_pytest"

    if not f2p:
        probs.append("tests/config.json has no fail_to_pass IDs (nothing proves the bug is fixed)")

    ids = f2p + p2p
    if not ids:
        return probs

    try:
        parsed = _run_grader(parser_path, cfg_path, _synthetic_log(ids), python)
    except RuntimeError as e:
        probs.append(f"could not run the grader to validate IDs: {e}")
        return probs

    seen = {t.get("name") for t in parsed.get("tests", []) if isinstance(t, dict)}

    if parser_name not in PYTEST_FAMILY:
        # Can't prove a miss without false positives; surface it, don't block hard.
        probs.append(
            f"grading-ID linter does not yet verify log_parser {parser_name!r} "
            f"(only {', '.join(PYTEST_FAMILY)}); check F2P/P2P IDs by hand"
        )
        return probs

    label = f"log_parser {parser_name!r}"
    for tid in f2p:
        if tid not in seen:
            probs.append(
                f"fail_to_pass ID is invisible to {label} -- grading can never see it PASS, "
                f"so the reward is stuck at 0 (likely an empty '::' parametrize id): {tid}"
            )
    for tid in p2p:
        if tid not in seen:
            probs.append(f"pass_to_pass ID is invisible to {label}: {tid}")
    return probs


def _main(argv: list[str]) -> int:
    """Run the grading-ID linter on a task folder. Usable before the swe
    validator is wired: ``python -m pipeline_worker.swe.checks <task_dir>``."""
    if len(argv) != 1:
        print("usage: python -m pipeline_worker.swe.checks <task_dir>", file=sys.stderr)
        return 2
    task_dir = Path(argv[0])
    if not task_dir.is_dir():
        print(f"not a directory: {task_dir}", file=sys.stderr)
        return 2
    problems = grading_id_problems(task_dir)
    if not problems:
        print(f"OK: every fail_to_pass / pass_to_pass ID round-trips through the grader ({task_dir})")
        return 0
    print(f"{len(problems)} grading-ID problem(s) in {task_dir}:", file=sys.stderr)
    for p in problems:
        print(f"  - {p}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
