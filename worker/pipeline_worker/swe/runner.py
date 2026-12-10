"""Production runners for the two heavy, environment-specific build stages.

These supply the ``make_test_runner`` and ``oracle`` callables that ``swe.run.Driver`` leaves as injectable seams. Both
run the task the way the platform's verifier does:

  * tests: the task image is built from environment/ (rebuilt whenever the Dockerfile changes, so an engine fix round
    takes effect), and tests/test.sh -- the realm's own grading harness -- runs inside it with no network, 1 CPU and
    12 GB, once with an empty model patch (base) and once with the gold patch (gold). The harness writes the parsed
    per-test statuses, so the F2P/P2P IDs are exactly what the platform's logs will contain.
  * oracle: one Harbor oracle trial on local Docker (no model), whose reward must be 1.

The heavy calls are injectable (``build`` / ``harness`` / ``run``), so orchestration is unit-tested with fakes.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import harness as swe_harness
from .common import LOCAL_BIN, base_env, docker_group, read_json, run as run_cmd, task_name, task_work_dir

HARBOR = LOCAL_BIN / "harbor"


def _env_hash(task_dir: Path) -> str:
    """What the image depends on besides the vendored repo: the Dockerfile and the small files next to it."""
    h = hashlib.sha256()
    env = Path(task_dir) / "environment"
    for p in sorted(env.rglob("*")):
        if p.is_file() and "repo" not in p.relative_to(env).parts[:1]:
            h.update(str(p.relative_to(env)).encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def make_harness_runner(task_dir, *, work_dir: Path | None = None, build=None, harness=None):
    """Return ``run_tests(apply_gold) -> {test: STATUS}`` over the task's own grading harness.

    ``build(task_dir, log_dir) -> {"tag": ...}`` and ``harness(task_dir, image, model_patch, config, out_dir, label)
    -> HarnessRun`` default to swe.harness; tests pass fakes."""
    task_dir = Path(task_dir)
    work = Path(work_dir) if work_dir else task_work_dir(task_name(task_dir))
    build = build or swe_harness.build_image
    harness = harness or swe_harness.run_harness
    state = {"image": None, "hash": None, "n": 0}

    def run_tests(apply_gold: bool) -> dict:
        cfg = read_json(task_dir / "tests" / "config.json", {}) or {}
        if not cfg.get("test_cmd"):
            raise RuntimeError("tests/config.json declares no test_cmd")
        h = _env_hash(task_dir)
        if state["hash"] != h:
            state["image"] = build(task_dir, work / "logs")["tag"]
            state["hash"] = h
        state["n"] += 1
        label = f"{'gold' if apply_gold else 'base'}-{state['n']}"
        patch = (task_dir / "solution" / "gold_patch.diff").read_text() if apply_gold else ""
        hr = harness(task_dir, state["image"], patch, cfg, work / "runs" / time.strftime("%Y%m%dT%H%M%S"), label)
        if hr.error and not hr.statuses:
            raise RuntimeError(f"{label} run: {hr.error}")
        return dict(hr.statuses)

    run_tests.state = state
    return run_tests


def make_test_runner(meta, task_dir, work_dir: Path | None = None):
    """Adapter matching Driver.make_test_runner's (meta, task_dir) signature."""
    return make_harness_runner(task_dir, work_dir=work_dir or (meta or {}).get("work_dir"))


def oracle(task_dir, *, jobs_dir: Path | None = None, run=None, timeout: float = 5400) -> dict:
    """Driver.oracle default: one Harbor oracle trial on local Docker. Returns {ok, detail, reward, ...}."""
    task_dir = Path(task_dir).resolve()
    jobs = Path(jobs_dir) if jobs_dir else task_work_dir(task_name(task_dir)) / "oracle"
    jobs.mkdir(parents=True, exist_ok=True)
    job = f"oracle-{int(time.time())}"
    argv = docker_group([str(HARBOR), "run", "-p", str(task_dir), "-a", "oracle", "-k", "1", "-n", "1", "-e", "docker",
                         "-o", str(jobs), "-y", "-q", "--job-name", job])
    t0 = time.time()
    try:
        p = (run or run_cmd)(argv, cwd=jobs, env=base_env(), timeout=timeout, check=False)
    except FileNotFoundError:
        return {"ok": False, "detail": "harbor not found", "reward": None}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(e).__name__}: {e}", "reward": None}
    res = {"job": job, "rc": getattr(p, "returncode", None), "seconds": round(time.time() - t0, 1), "reward": None}
    trials = [t for t in (jobs / job).glob("*__*") if t.is_dir()] if (jobs / job).is_dir() else []
    for t in trials:
        j = read_json(t / "result.json", {}) or {}
        rw = ((j.get("verifier_result") or {}).get("rewards") or {})
        res.update({"trial": t.name, "reward": rw.get("reward"), "rewards": rw,
                    "exception": (j.get("exception_info") or {}).get("exception_type") if j.get("exception_info") else None})
    if not trials:
        res["error"] = (getattr(p, "stderr", "") or getattr(p, "stdout", "") or "")[-1500:]
    res["ok"] = res["reward"] in (1, 1.0)
    res["detail"] = (f"harbor oracle reward {res['reward']}" if trials else
                     f"harbor oracle wrote no trial (exit {res['rc']}): {res.get('error', '')[-300:]}")
    return res


def rewards_json(res: dict) -> str:
    return json.dumps({k: res.get(k) for k in ("reward", "rewards", "exception", "error")})[:800]
