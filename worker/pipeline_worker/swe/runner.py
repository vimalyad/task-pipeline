"""Production runners for the two heavy, environment-specific build stages.

These supply the ``make_test_runner`` and ``oracle`` callables that ``swe.run.Driver`` leaves as
injectable seams: the modules above build and verify logic, these actually drive docker and rv. Both
take an injectable command runner (``run``) so the orchestration and log handling are unit-tested with
fakes; the real ``docker`` / ``rv`` calls are exercised on a live build.

The container contract is the swe realm's (confirmed against a shipped task):
  * ``environment/Dockerfile`` is the build context's Dockerfile; it ``COPY repo/ /app/`` and sets
    ``WORKDIR /app``, flattening the repo's history. So the repo lives at ``/app``.
  * ``tests/config.json`` ``test_cmd`` is a LIST of independent commands, run from the repo.
  * base state  = test_patch.diff applied         (the fix NOT applied -> F2P tests fail)
  * gold state  = test_patch.diff + gold_patch.diff (the fix applied -> F2P tests pass)
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import qc

APP = "/app"               # where the Dockerfile puts the repo
_TESTS_MNT = "/t_tests"     # task tests/ mounted read-only in the container
_SOLN_MNT = "/t_solution"   # task solution/ mounted read-only in the container


def _test_cmds(task_dir: Path) -> list[str]:
    cfg = json.loads((task_dir / "tests" / "config.json").read_text())
    cmds = cfg.get("test_cmd") or []
    if isinstance(cmds, str):
        cmds = [cmds]
    return [c for c in cmds if isinstance(c, str) and c.strip()]


def _container_script(apply_gold: bool, cmds: list[str]) -> str:
    """The bash run inside the container for one state. Applies patches, then each test command in
    order (independent, like the grading harness), with combined output so log_parsers sees it all."""
    lines = ["set +e", f"cd {APP}",
             f"git apply --whitespace=nowarn {_TESTS_MNT}/test_patch.diff 2>&1 || true"]
    if apply_gold:
        lines.append(f"git apply --whitespace=nowarn {_SOLN_MNT}/gold_patch.diff 2>&1 || true")
    lines += [f"({c}) 2>&1" for c in cmds]
    return "\n".join(lines)


def make_docker_test_runner(task_dir, meta=None, *, run=subprocess.run, image_tag: str | None = None,
                            build_timeout: int = 3600, run_timeout: int = 1800):
    """Return ``run_tests(apply_gold) -> log`` that builds the task image once and runs the suite.

    Used as ``Driver.make_test_runner`` via ``make_test_runner(meta, task_dir)`` below. The image is
    built from ``environment/`` on the first call and reused for both states. ``run`` is injectable so
    the docker orchestration is testable; in production it is ``subprocess.run``.
    """
    task_dir = Path(task_dir)
    tag = image_tag or f"swe-task-{task_dir.name.lower()[:40]}"
    cmds = _test_cmds(task_dir)
    built = {"done": False}

    def _build():
        if built["done"]:
            return
        proc = run(["docker", "build", "-q", "-t", tag, str(task_dir / "environment")],
                   capture_output=True, text=True, timeout=build_timeout)
        if getattr(proc, "returncode", 1) != 0:
            raise RuntimeError(f"docker build failed: {str(getattr(proc, 'stderr', ''))[:400]}")
        built["done"] = True

    def run_tests(apply_gold: bool) -> str:
        if not cmds:
            raise RuntimeError("tests/config.json declares no test_cmd")
        _build()
        script = _container_script(apply_gold, cmds)
        proc = run(["docker", "run", "--rm",
                    "-v", f"{task_dir / 'tests'}:{_TESTS_MNT}:ro",
                    "-v", f"{task_dir / 'solution'}:{_SOLN_MNT}:ro",
                    tag, "bash", "-lc", script],
                   capture_output=True, text=True, timeout=run_timeout)
        return (getattr(proc, "stdout", "") or "") + (getattr(proc, "stderr", "") or "")

    return run_tests


def make_test_runner(meta, task_dir):
    """Adapter matching Driver.make_test_runner's (meta, task_dir) signature."""
    return make_docker_test_runner(task_dir, meta)


def rv_oracle(task_dir, *, executor: str = "docker", runner=None, timeout_s: int = 1800) -> dict:
    """Driver.oracle default: run ``rv oracle`` and return {ok, detail}. ok is None when rv could not
    run at all (treated by the driver as a skip-worthy problem rather than a pass)."""
    res = qc.run_rv_oracle(task_dir, executor=executor, runner=runner, timeout_s=timeout_s)
    if not res.get("ran"):
        return {"ok": False, "detail": res.get("error") or "rv oracle did not run"}
    return {"ok": res.get("ok") is True,
            "detail": f"rv oracle exit {res.get('exit_code')}"}
