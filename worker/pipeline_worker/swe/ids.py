"""Auto-compute FAIL_TO_PASS / PASS_TO_PASS from two test runs (build-order: last manual input).

SWE-bench construction of the grading contract:

    base state = base_commit + test_patch                 (the fix is NOT applied)
    gold state = base_commit + test_patch + gold_patch     (the fix IS applied)

    FAIL_TO_PASS = tests that FAIL at base and PASS at gold   (they prove the fix works)
    PASS_TO_PASS = tests that PASS at base and PASS at gold   (regression guard)

The two test runs happen in docker (heavy, environment-specific), so this module keeps only the
deterministic part: parse each log with the task's own ``tests/log_parsers.py`` (the same grader
Helix runs) and diff the two status maps. ``compute_from_logs`` is pure; ``compute_ids`` drives it
through an injected ``run_tests(apply_gold) -> log`` so the docker/rv execution stays pluggable.
``write_ids`` writes the result back into ``tests/config.json`` and re-runs the grading-ID linter,
so the only thing a human still supplies to the build is the PR itself.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import checks as swe_checks

# A test "fails" at base if the grader reports any of these (or does not report it at all).
_FAIL = {"FAILED", "FAIL", "ERROR", "XFAIL"}
_PASS = {"PASSED", "PASS", "XPASS", "OK"}


def compute_from_logs(task_dir: str | Path, base_log: str, gold_log: str,
                      python: str | None = None) -> dict:
    """Diff a base-state and a gold-state test log into the grading contract.

    Returns {"fail_to_pass", "pass_to_pass", "regressions"} with sorted ID lists. ``regressions`` are
    tests that passed at base but did NOT pass at gold -- the gold patch broke them; a non-empty list
    means the gold patch (or the test split) is wrong and should block.
    """
    base = swe_checks.parse_log(task_dir, base_log, python)
    gold = swe_checks.parse_log(task_dir, gold_log, python)

    f2p, p2p, regressions = [], [], []
    for name, gstatus in gold.items():
        bstatus = base.get(name)
        if gstatus in _PASS:
            if bstatus in _PASS:
                p2p.append(name)
            elif bstatus in _FAIL or bstatus is None:
                f2p.append(name)
    for name, bstatus in base.items():
        if bstatus in _PASS and gold.get(name) not in _PASS:
            regressions.append(name)
    return {"fail_to_pass": sorted(f2p), "pass_to_pass": sorted(p2p),
            "regressions": sorted(regressions)}


def compute_ids(task_dir: str | Path, run_tests, python: str | None = None) -> dict:
    """Run the suite in both states via ``run_tests(apply_gold: bool) -> log`` and diff.

    The caller's ``run_tests`` is responsible for the heavy part: build the image, check out
    base_commit, apply tests/test_patch.diff always and solution/gold_patch.diff only when
    ``apply_gold`` is True, run the test command, and return the combined log text.
    """
    base_log = run_tests(False)
    gold_log = run_tests(True)
    return compute_from_logs(task_dir, base_log, gold_log, python)


def write_ids(task_dir: str | Path, ids: dict, python: str | None = None) -> list[str]:
    """Write fail_to_pass / pass_to_pass into tests/config.json, then re-run the grading-ID linter.

    Returns the linter's problems (empty == the written IDs all round-trip through the grader).
    Refuses to write when there are no F2P IDs or when ``ids`` reports regressions.
    """
    task_dir = Path(task_dir)
    if ids.get("regressions"):
        raise ValueError(f"gold patch regresses {len(ids['regressions'])} test(s); fix the split "
                         f"before writing IDs: {ids['regressions'][:5]}")
    if not ids.get("fail_to_pass"):
        raise ValueError("no fail_to_pass IDs computed; nothing would prove the fix works")
    cfg_path = task_dir / "tests" / "config.json"
    cfg = json.loads(cfg_path.read_text()) if cfg_path.is_file() else {}
    cfg["fail_to_pass"] = list(ids["fail_to_pass"])
    cfg["pass_to_pass"] = list(ids["pass_to_pass"])
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n")
    return swe_checks.grading_id_problems(task_dir, python)


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m pipeline_worker.swe.ids",
                                 description="Compute FAIL_TO_PASS/PASS_TO_PASS from two test logs")
    ap.add_argument("task_dir")
    ap.add_argument("--base-log", required=True, help="test log from the base state (fix NOT applied)")
    ap.add_argument("--gold-log", required=True, help="test log from the gold state (fix applied)")
    ap.add_argument("--write", action="store_true", help="write the IDs into tests/config.json")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    ids = compute_from_logs(args.task_dir, Path(args.base_log).read_text(),
                            Path(args.gold_log).read_text())
    if args.write:
        problems = write_ids(args.task_dir, ids)
        ids["linter_problems"] = problems
    if args.json:
        print(json.dumps(ids, indent=2))
    else:
        print(f"fail_to_pass ({len(ids['fail_to_pass'])}): {ids['fail_to_pass']}")
        print(f"pass_to_pass ({len(ids['pass_to_pass'])}): {ids['pass_to_pass']}")
        if ids["regressions"]:
            print(f"REGRESSIONS ({len(ids['regressions'])}): {ids['regressions']}")
        if args.write:
            print(f"written; linter problems: {ids.get('linter_problems') or 'none'}")
    return 1 if ids["regressions"] else 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv[1:]))
