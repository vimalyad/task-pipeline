"""HelixConnector: the swe_multimodal platform connector, wrapping the `helix` CLI.

Conforms to the Connector protocol (contracts.py). It declares only the capabilities the CLI can
do unattended; the profile's [human.actions] table routes claim/submit/dispute/message_agent/
run_eval to the desk via call(), and anything undeclared here becomes a desk item automatically.

All CLI access goes through an injectable ``runner`` (default: shell out to `helix ... --output
json`), so this is testable without a paired device or network. The platform's exact JSON shapes
are parsed tolerantly; where a shape must be confirmed against a live Helix it is marked CONFIRM.

Scope note: this is the command/adapter layer. Wiring it into the Temporal workflow (so a built
swe family actually downloads/uploads/checks through it) is build-order step 4 and is deliberately
separate — see docs/steps-0-2-report.md and the swe profile [human.actions] table.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .contracts import Capability
from .results import CheckResult, EvalResult, ReviewPoint

# Gate names Helix treats as blocking (from the Quality Gates panel / docs/swe-qc-gates.md).
# Anything not listed is recorded non-blocking; the authoritative blocking flag is confirmed
# against a live run. CONFIRM.
BLOCKING_GATES = {
    "oracle", "prompt wording", "task & configuration", "environment & docker",
    "tests & grading", "leakage & hygiene", "multimodal quality", "test quality",
    "media ablation", "duplicate check",
}

_STATUS_MAP = {
    "passed": "passed", "pass": "passed", "ok": "passed", "success": "passed",
    "failed": "failed", "fail": "failed", "error": "error",
    "blocked": "blocked", "needs review": "blocked", "skipped": "skipped", "not run": "skipped",
}


def _norm_status(raw: object) -> str:
    return _STATUS_MAP.get(str(raw).strip().lower(), "error")


class HelixConnector:
    platform = "helix"

    def __init__(self, runner=None, *, timeout_s: int = 1800):
        """runner(argv) -> object with .returncode/.stdout/.stderr. Default shells out to helix."""
        self._runner = runner
        self._timeout_s = timeout_s

    def capabilities(self) -> frozenset[Capability]:
        # Only the CLI-backed, unattended-safe actions. CLAIM/SUBMIT/DISPUTE/MESSAGE_AGENT have no
        # unattended CLI path; RUN_EVAL exists (`helix task run`) but the profile keeps it human.
        return frozenset({
            Capability.LIST_IDEAS, Capability.DOWNLOAD, Capability.UPLOAD,
            Capability.CHECKS, Capability.EVAL_RESULTS, Capability.FEEDBACK, Capability.AUTHOR,
        })

    # -- plumbing ---------------------------------------------------------------
    def _run(self, argv: list[str], cwd: Path | None = None):
        if self._runner is not None:
            return self._runner(argv)
        return subprocess.run(argv, cwd=str(cwd) if cwd else None,
                              capture_output=True, text=True, timeout=self._timeout_s)

    def _json(self, argv: list[str], cwd: Path | None = None):
        """Run a helix command with JSON output and return the parsed object (or None)."""
        proc = self._run(argv + ["--output", "json"], cwd=cwd)
        if getattr(proc, "returncode", 0) not in (0, None):
            return None
        out = getattr(proc, "stdout", "") or ""
        # jsonl/json tolerance: take the last parseable JSON value on stdout.
        for chunk in (out, *reversed(out.splitlines())):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                return json.loads(chunk)
            except json.JSONDecodeError:
                continue
        return None

    @staticmethod
    def _as_list(obj, *keys) -> list:
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            for k in keys:
                if isinstance(obj.get(k), list):
                    return obj[k]
        return []

    # -- capabilities -----------------------------------------------------------
    def list_ideas(self, limit: int = 20) -> list[dict]:
        """`helix task list` — claimable seeded ideas (prefer these; they can't collide). CONFIRM fields."""
        obj = self._json(["helix", "task", "list"])
        rows = self._as_list(obj, "tasks", "ideas", "items")[:limit]
        return [dict(r) for r in rows if isinstance(r, dict)]

    def download(self, task_ref: str, dest: Path) -> Path:
        """`helix task download <ref>` into dest; returns the created task folder."""
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        self._run(["helix", "task", "download", task_ref], cwd=dest)
        # helix writes a folder for the task; return the single new dir if unambiguous, else dest.
        subdirs = [p for p in dest.iterdir() if p.is_dir()]
        return subdirs[0] if len(subdirs) == 1 else dest

    def upload(self, task_dir: Path) -> dict:
        """`helix task upload` from the task folder."""
        task_dir = Path(task_dir)
        obj = self._json(["helix", "task", "upload"], cwd=task_dir)
        return obj if isinstance(obj, dict) else {"task_dir": str(task_dir), "raw": obj}

    def checks(self, task_ref: str) -> list[CheckResult]:
        """`helix task checks` — the Quality Gates, normalised to CheckResult."""
        obj = self._json(["helix", "task", "checks"])
        out: list[CheckResult] = []
        for row in self._as_list(obj, "checks", "gates", "results"):
            if not isinstance(row, dict):
                continue
            name = row.get("name") or row.get("gate") or row.get("check") or ""
            if not name:
                continue
            status = _norm_status(row.get("status") or row.get("result"))
            blocking = bool(row.get("blocking")) or name.strip().lower() in BLOCKING_GATES
            out.append(CheckResult(name=name, status=status, blocking=blocking,
                                   message=str(row.get("message") or row.get("detail") or ""), source="helix"))
        return out

    def eval_results(self, task_ref: str) -> list[EvalResult]:
        """Rollout outcomes per stage/model, normalised to EvalResult. CONFIRM fields."""
        obj = self._json(["helix", "task", "checks"])
        out: list[EvalResult] = []
        for row in self._as_list(obj, "evaluation", "rollouts", "eval"):
            if not isinstance(row, dict):
                continue
            stage = row.get("stage") or row.get("name") or ""
            model = row.get("model_class") or row.get("model") or ""
            if not stage or not model:
                continue
            try:
                out.append(EvalResult(
                    stage=stage, model_class=model, variant=row.get("variant", "") or "",
                    attempts=int(row.get("attempts", 0) or 0), passes=int(row.get("passes", 0) or 0),
                    errors=int(row.get("errors", 0) or 0), fails=int(row.get("fails", 0) or 0),
                    blocked=int(row.get("blocked", 0) or 0)))
            except (ValueError, TypeError):
                continue
        return out

    def feedback(self, task_ref: str) -> list[ReviewPoint]:
        """Reviewer / check feedback, normalised to ReviewPoint. CONFIRM fields."""
        obj = self._json(["helix", "task", "checks"])
        out: list[ReviewPoint] = []
        for row in self._as_list(obj, "feedback", "review", "comments"):
            if isinstance(row, dict) and (row.get("text") or row.get("message")):
                out.append(ReviewPoint(source=row.get("source", "helix") or "helix",
                                       text=str(row.get("text") or row.get("message")),
                                       who_can_act="human"))
            elif isinstance(row, str) and row.strip():
                out.append(ReviewPoint(source="helix", text=row, who_can_act="human"))
        return out

    def author(self, task_dir: Path, prompt: str) -> dict:
        """`helix task author --harness claude --prompt ...` — a recorded edit session (the trace).
        Note: the real command needs a terminal; unattended use requires a PTY wrapper. CONFIRM."""
        task_dir = Path(task_dir)
        proc = self._run(["helix", "task", "author", "--harness", "claude", "--prompt", prompt], cwd=task_dir)
        return {"task_dir": str(task_dir), "returncode": getattr(proc, "returncode", None),
                "stdout_tail": (getattr(proc, "stdout", "") or "")[-1000:],
                "stderr_tail": (getattr(proc, "stderr", "") or "")[-1000:]}
