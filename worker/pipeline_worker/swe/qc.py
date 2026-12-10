"""Local pre-submit QC for swe_multimodal tasks (build-order: the pre_submit_qc stage).

Runs, locally and before `helix task upload`, the gates that mirror the Helix Quality Gates
panel, so the platform run is a formality rather than a discovery (see docs/swe-qc-gates.md).

What this can run locally:
  * grading-ID linter   (swe_checks.grading_id_problems)         -> gate "Tests & grading" (subset)
  * rv check --json      (deterministic stages + advisory judges) -> gates 2-7
  * rv probe             (gameability/altsolve/alignment/leakage)  -> gate 9 (advisory)
  * rv oracle            (opt-in; boots docker, slow)              -> gate 1

What is SERVER-ONLY and cannot be cleared here (surfaced in the report, never silently "passed"):
  * Media ablation       (Helix multimodal probe, not an rv probe mode)
  * Realism score /20     (Helix AI judge)
  * Duplicate PR-link     (server keys on upstream PR identity; use swe_dedup ledger pre-build)
  * Evaluation rollouts   (human-gated `helix task run`)

The intended pipeline use: run `preflight()` after build/verify and hold for the human with the
report, so every locally-checkable gate is green before media capture + the human-only writing +
submit. `ready` is True only when the ID linter is clean and `rv check` exits 0.
"""
import json
import subprocess
import sys
from pathlib import Path

from . import checks as swe_checks
from . import media as swe_media

SERVER_ONLY = [
    "Media ablation (Helix multimodal probe — make media essential / justify in rollout analysis)",
    "Realism score /20 (Helix AI judge — aim Tier 1 >= 14)",
    "Duplicate PR-link (server keys on upstream PR identity — use swe_dedup ledger before building)",
    "Evaluation rollouts (human-gated `helix task run`)",
]


def _run(cmd, task_dir, runner, timeout_s):
    if runner is not None:
        return runner(cmd)
    return subprocess.run(cmd, cwd=str(task_dir), capture_output=True, text=True, timeout=timeout_s)


def _flatten_check_report(obj) -> list[dict]:
    """Tolerant extraction of (name, passed) rows from rv check --json, whatever the exact shape."""
    rows: list[dict] = []

    def _passed(d: dict):
        for k in ("passed", "ok", "success"):
            if isinstance(d.get(k), bool):
                return d[k]
        status = str(d.get("status", d.get("result", ""))).lower()
        if status in ("pass", "passed", "ok", "success"):
            return True
        if status in ("fail", "failed", "error", "blocked"):
            return False
        return None

    def _walk(node, name_hint=""):
        if isinstance(node, dict):
            if any(k in node for k in ("name", "stage", "check")) and _passed(node) is not None:
                rows.append({"name": node.get("name") or node.get("stage") or node.get("check") or name_hint,
                             "passed": _passed(node)})
            for k, v in node.items():
                _walk(v, k)
        elif isinstance(node, list):
            for item in node:
                _walk(item, name_hint)

    _walk(obj)
    return rows


def run_rv_check(task_dir, executor: str | None = "docker", runner=None, timeout_s: int = 1800) -> dict:
    """Run `rv check --json`. Returns {ran, ok, rows, exit_code, error}. ok is authoritative on exit
    code (0=pass); rows are the per-stage detail when the JSON parses."""
    task_dir = Path(task_dir)
    cmd = ["rv", "check", "--json"]
    if executor:
        cmd += ["--executor", executor]
    try:
        proc = _run(cmd, task_dir, runner, timeout_s)
    except FileNotFoundError:
        return {"ran": False, "ok": None, "rows": [], "exit_code": None, "error": "rv not found on PATH"}
    except Exception as e:  # noqa: BLE001
        return {"ran": False, "ok": None, "rows": [], "exit_code": None, "error": str(e)}
    code = getattr(proc, "returncode", None)
    rows = []
    try:
        rows = _flatten_check_report(json.loads(getattr(proc, "stdout", "") or ""))
    except (json.JSONDecodeError, TypeError):
        pass
    return {"ran": True, "ok": (code == 0) if code is not None else None,
            "rows": rows, "exit_code": code, "error": None}


def run_rv_probe(task_dir, mode: str = "all", runner=None, timeout_s: int = 3600) -> dict:
    """Run `rv probe -M <mode>`. Advisory: ok=True means no defects (exit 0)."""
    task_dir = Path(task_dir)
    try:
        proc = _run(["rv", "probe", "-M", mode], task_dir, runner, timeout_s)
    except FileNotFoundError:
        return {"ran": False, "ok": None, "exit_code": None, "error": "rv not found on PATH"}
    except Exception as e:  # noqa: BLE001
        return {"ran": False, "ok": None, "exit_code": None, "error": str(e)}
    code = getattr(proc, "returncode", None)
    return {"ran": True, "ok": (code == 0) if code is not None else None,
            "exit_code": code, "output": (getattr(proc, "stdout", "") or "")[-2000:], "error": None}


def run_rv_oracle(task_dir, executor: str = "docker", runner=None, timeout_s: int = 1800) -> dict:
    task_dir = Path(task_dir)
    try:
        proc = _run(["rv", "oracle", "--executor", executor], task_dir, runner, timeout_s)
    except FileNotFoundError:
        return {"ran": False, "ok": None, "exit_code": None, "error": "rv not found on PATH"}
    except Exception as e:  # noqa: BLE001
        return {"ran": False, "ok": None, "exit_code": None, "error": str(e)}
    code = getattr(proc, "returncode", None)
    return {"ran": True, "ok": (code == 0) if code is not None else None,
            "exit_code": code, "error": None}


def _load_swe_profile():
    try:
        from ..platforms import load_profile
        return load_profile("helix-swe-multimodal")
    except Exception:  # noqa: BLE001 - profile is optional; media.py falls back to defaults
        return None


def preflight(task_dir, *, run_probe: bool = False, run_oracle: bool = False,
              require_media: bool = True, executor: str | None = "docker", runner=None,
              profile=None) -> dict:
    """Aggregate the locally-checkable gates into one report.

    ready == True  <=> grading-ID linter clean AND rv check exits 0 AND (media checks clean,
    when require_media). Probe/oracle (when run) and all judges are advisory, never gate `ready`.
    """
    task_dir = Path(task_dir)
    id_problems = swe_checks.grading_id_problems(task_dir)
    check = run_rv_check(task_dir, executor=executor, runner=runner)
    profile = profile or _load_swe_profile()

    report = {
        "task_dir": str(task_dir),
        "grading_ids": {"ok": not id_problems, "problems": id_problems},
        "rv_check": check,
        "server_only": SERVER_ONLY,
        "advisory": {},
    }
    media_ok = True
    if require_media:
        media_problems = swe_media.media_problems(task_dir, profile)
        report["media"] = {"ok": not media_problems, "problems": media_problems}
        media_ok = not media_problems

    if run_probe:
        report["advisory"]["rv_probe"] = run_rv_probe(task_dir, runner=runner)
    if run_oracle:
        report["advisory"]["rv_oracle"] = run_rv_oracle(task_dir, executor=executor or "docker", runner=runner)

    report["ready"] = bool(not id_problems and check.get("ok") is True and media_ok)
    return report


def _format(report: dict) -> str:
    lines = [f"pre-submit QC — {report['task_dir']}", ""]
    g = report["grading_ids"]
    lines.append(f"[{'PASS' if g['ok'] else 'FAIL'}] grading-ID linter")
    for p in g["problems"]:
        lines.append(f"        - {p}")
    c = report["rv_check"]
    if not c["ran"]:
        lines.append(f"[SKIP] rv check ({c['error']})")
    else:
        lines.append(f"[{'PASS' if c['ok'] else 'FAIL'}] rv check (exit {c['exit_code']})")
        for row in c["rows"]:
            mark = "ok" if row["passed"] else "FAIL"
            lines.append(f"        {mark}: {row['name']}")
    if "media" in report:
        m = report["media"]
        lines.append(f"[{'PASS' if m['ok'] else 'FAIL'}] media checks (present/limits/filenames/references/safety)")
        for p in m["problems"]:
            lines.append(f"        - {p}")
    for name, res in report.get("advisory", {}).items():
        if not res["ran"]:
            lines.append(f"[SKIP] {name} ({res['error']})")
        else:
            lines.append(f"[{'ok' if res['ok'] else 'defects'}] {name} (advisory, exit {res['exit_code']})")
    lines.append("")
    lines.append("server-only (cannot clear locally):")
    for s in report["server_only"]:
        lines.append(f"        - {s}")
    lines.append("")
    lines.append(f"READY TO UPLOAD: {'yes' if report['ready'] else 'no'}")
    return "\n".join(lines)


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m pipeline_worker.swe.qc",
                                 description="Local pre-submit QC for a swe_multimodal task folder")
    ap.add_argument("task_dir")
    ap.add_argument("--probe", action="store_true", help="also run rv probe (slow)")
    ap.add_argument("--oracle", action="store_true", help="also run rv oracle (slow)")
    ap.add_argument("--no-media", action="store_true", help="skip the media checks (e.g. before capture)")
    ap.add_argument("--executor", default="docker")
    ap.add_argument("--json", action="store_true", help="print the raw report as JSON")
    args = ap.parse_args(argv)
    if not Path(args.task_dir).is_dir():
        print(f"not a directory: {args.task_dir}", file=sys.stderr)
        return 2
    report = preflight(args.task_dir, run_probe=args.probe, run_oracle=args.oracle,
                       require_media=not args.no_media, executor=args.executor)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(_format(report))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
