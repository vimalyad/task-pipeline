"""Auto-compute FAIL_TO_PASS / PASS_TO_PASS from two test runs (build-order: last manual input).

SWE-bench construction of the grading contract:

    base state = base_commit + test_patch                 (the fix is NOT applied)
    gold state = base_commit + test_patch + gold_patch     (the fix IS applied)

    FAIL_TO_PASS = tests that FAIL at base and PASS at gold   (they prove the fix works)
    PASS_TO_PASS = tests that PASS at base and PASS at gold   (regression guard)

The test runs happen in docker (heavy, environment-specific), so this module keeps only the
deterministic part: parse each log with the task's own ``tests/log_parsers.py`` (the same grader
Helix runs) and diff the status maps. ``compute_from_logs`` / ``compute_from_statuses`` are pure;
``compute_ids`` drives them through an injected ``run_tests(apply_gold)``, which returns either the
log text or the grader's {test: STATUS} map (the harness runner in swe.runner returns the map). The
gold state can run more than once: a test that does not pass in every gold run is flaky and is left
out of both lists.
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


def compute_from_statuses(base: dict, golds: list[dict]) -> dict:
    """Diff a base-state status map and one or more gold-state maps into the grading contract.

    Returns {"fail_to_pass", "pass_to_pass", "regressions", "flaky"} with sorted ID lists. A test is
    F2P when it passes in every gold run and failed (or was absent) at base, P2P when it passes at base
    and in every gold run. ``regressions`` passed at base but not in some gold run -- the gold patch
    broke them; a non-empty list means the gold patch (or the test split) is wrong and should block.
    ``flaky`` passed in some gold runs but not all, and is in neither list.
    """
    golds = [g for g in golds if g is not None] or [{}]
    passing = [{n for n, s in g.items() if s in _PASS} for g in golds]
    always, ever = set.intersection(*passing), set.union(*passing)
    f2p, p2p = [], []
    for name in always:
        bstatus = base.get(name)
        if bstatus in _PASS:
            p2p.append(name)
        elif bstatus in _FAIL or bstatus is None:
            f2p.append(name)
    regressions = [n for n, s in base.items() if s in _PASS and n not in ever]
    return {"fail_to_pass": sorted(f2p), "pass_to_pass": sorted(p2p), "regressions": sorted(regressions),
            "flaky": sorted(ever - always)}


def compute_from_logs(task_dir: str | Path, base_log: str, gold_log: str,
                      python: str | None = None) -> dict:
    """Diff a base-state and a gold-state test log (each parsed by the task's own grader)."""
    base = swe_checks.parse_log(task_dir, base_log, python)
    gold = swe_checks.parse_log(task_dir, gold_log, python)
    return compute_from_statuses(base, [gold])


def _statuses(task_dir, result, python) -> dict:
    if isinstance(result, dict):
        return {str(k): str(v).upper() for k, v in result.items()}
    return swe_checks.parse_log(task_dir, result or "", python)


def compute_ids(task_dir: str | Path, run_tests, python: str | None = None, gold_repeats: int = 1) -> dict:
    """Run the suite at base once and at gold ``gold_repeats`` times via ``run_tests(apply_gold)``, and diff.

    The caller's ``run_tests`` is responsible for the heavy part: build the image, apply
    tests/test_patch.diff always and solution/gold_patch.diff only when ``apply_gold`` is True, run
    the test command, and return the log text or the grader's status map.
    """
    base = _statuses(task_dir, run_tests(False), python)
    golds = [_statuses(task_dir, run_tests(True), python) for _ in range(max(1, gold_repeats))]
    out = compute_from_statuses(base, golds)
    out["base_total"], out["gold_total"] = len(base), max(len(g) for g in golds)
    return out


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
