"""qa-review beside the pipeline's own QC review (shadow mode): one checker run in the agent sandbox, recorded and compared.

The QC step launches it after its own review and does not wait for it. The task is copied into the sandbox when the run
is launched, so a repair build that changes the folder afterwards does not change what is reviewed. The result is stored
beside the QC report (data/store/qc/<family>/qa-review/) and emitted as qc.shadow; it never decides anything.

Standalone: `python -m pipeline_worker.qareview_run <task_dir> [--compare QC_REPORT.json]` (bin/pipeline qa-review)
reviews any task folder, waits for the result and emits no pipeline events.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import agents, db, gateway, qareview, sandbox
from .config import DATA, GATEWAY, STORE
from .events import emit

log = logging.getLogger(__name__)

SBX_TASK = "/work/task"
SBX_OUT = "/work/qa-out"
SBX_CHECKER = "/opt/qa-review"
SBX_POLICIES = "/opt/qa-policies"
MAX_RUNNING = 2                              # shadow reviews at once in one worker
DEFAULT_PROFILE = "realm-terminalcraft"      # families created before profiles have none
# The sandbox helper syncs a run's writable folder back only to a few places; this is the one meant for QC scratch.
SYNC_ROOT = Path("/tmp/pipeline-qc")
SCRATCH_DIR = "test-work"                    # the checker's own work folder inside its results

_jobs: set[asyncio.Task] = set()
_slots: asyncio.Semaphore | None = None


@dataclass
class Prepared:
    run: "sandbox.Run"
    argv: list[str]
    out: Path
    timeout_min: int
    info: dict = field(default_factory=dict)
    synced: Path | None = None       # where the helper copies the checker's results back, before they move to out


def base_dir(st: dict) -> Path:
    return Path(st["qa_review_dir"]) if st.get("qa_review_dir") else DATA / "qa-review"


def family_profile(fid: str | None) -> str:
    """The profile a family started with; the TerminalCraft profile for older families or when it cannot be read."""
    if not fid:
        return DEFAULT_PROFILE
    try:
        rows = db._q("select profile_id from families where id=%s", fid)
    except Exception:
        return DEFAULT_PROFILE
    return str(rows[0][0]) if rows and rows[0][0] else DEFAULT_PROFILE


def prepare(task_path: Path, out: Path, fid: str | None, phase: str, profile: str, st: dict | None = None) -> Prepared:
    """The sandbox for one review, with the task copied in now. Raises when it cannot be set up."""
    st = st or qareview.settings()
    if st["qa_review_reviewer"] != "claude":
        raise ValueError("only the claude reviewer through the gateway runs qa-review")
    if not gateway.configured():
        raise RuntimeError(f"the gateway is not configured ({gateway.env_file()})")
    if not sandbox.required():
        raise RuntimeError("qa-review runs only in the agent sandbox")
    base = base_dir(st)
    checker = qareview.checker_dir(base, st["qa_review_commit"])
    names = [p.name for p in qareview.policies(base, profile)]
    from .qc import is_pre_gate
    if is_pre_gate(task_path) and (base / "policies" / "pre-gate.md").is_file():
        names.append("pre-gate.md")
    out.mkdir(parents=True)
    # Made here, as this user, before the helper (root) would make it for the first sync: QC also uses it as scratch.
    SYNC_ROOT.mkdir(parents=True, exist_ok=True)
    run = sandbox.Run("qc", fid or "standalone", f"{phase}-qa-review")
    synced = SYNC_ROOT / f"qa-review-{run.id}"
    try:
        # Everything is copied in now (the helper mounts only its own read-only sources); the checker is small.
        run.add_rw(task_path, SBX_TASK, sync=False)
        run.add_rw(synced, SBX_OUT, copy=False, sync=True)
        run.add_rw(checker, SBX_CHECKER, sync=False)
        run.add_rw(base / "policies", SBX_POLICIES, sync=False)
        run.add_tools()
        run.setup_claude()
    except Exception:
        run.cleanup()
        raise
    argv = qareview.argv(f"{sandbox.QC_VENV}/bin/python", SBX_TASK, SBX_OUT, [f"{SBX_POLICIES}/{n}" for n in names],
                         "claude", st["qa_review_model"], st["qa_review_runs"], st["qa_review_timeout_min"])
    info = {"phase": phase, "mode": st["qa_review"], "commit": st["qa_review_commit"], "out": str(out),
            "reviewer": "claude", "model": st["qa_review_model"], "profile": profile, "policies": names}
    return Prepared(run, argv, out, st["qa_review_timeout_min"], info, synced)


def launch(task_path: Path, fid: str, v: int, phase: str, stamp: str, ours: dict, ours_path: str,
           block_on: list[str]) -> str | None:
    """Starts a shadow review in the background when qa-review is turned on; returns its out folder, or None.

    Never raises: a review that cannot start is recorded as a qc.shadow event with an error.
    """
    st = qareview.settings()
    if st["qa_review"] == "off" or not st["qa_review_commit"]:
        return None
    out = STORE / "qc" / fid / "qa-review" / f"v{v}-{phase}-{stamp}"
    try:
        p = prepare(task_path, out, fid, phase, family_profile(fid), st)
    except Exception as e:
        emit("qc.shadow", fid, v, phase=phase, mode=st["qa_review"], commit=st["qa_review_commit"], out=str(out),
             error=f"{type(e).__name__}: {e}"[:500])
        return None
    job = asyncio.get_running_loop().create_task(_shadow(p, fid, v, ours, ours_path, block_on))
    _jobs.add(job)
    job.add_done_callback(_jobs.discard)
    return str(out)


async def _shadow(p: Prepared, fid: str, v: int, ours: dict, ours_path: str, block_on: list[str]) -> None:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(MAX_RUNNING)
    async with _slots:
        res = await finish(p, fid)
    info = {**p.info, "seconds": res["seconds"]}
    if res["error"]:
        emit("qc.shadow", fid, v, **info, error=res["error"])
        return
    theirs, usd = res["report"], res["usd"]
    if usd:
        emit("cost.recorded", fid, v, provider="gateway", model=info["model"], kind=f"agent:qc-{info['phase']}-qa-review",
             usd=round(usd, 6), tokens_in=0, tokens_out=0, billed=False)
    emit("qc.shadow", fid, v, **info, report_path=res["report_path"], qa_report=str(p.out / "report.json"),
         ours_path=ours_path, recommendation=theirs["recommendation"], decision=theirs["qa_review"]["decision"],
         counts=theirs["qa_review"]["counts"], compare=qareview.compare(ours, theirs, block_on), usd=round(usd, 6))


async def finish(p: Prepared, fid: str | None) -> dict:
    """Runs the checker and maps its result. {error, report, report_path, usd, seconds}; never raises."""
    t0 = time.time()
    res = {"error": None, "report": None, "report_path": None, "usd": 0.0, "seconds": 0}
    try:
        error, qa = await _review(p, fid)
        if error:
            res["error"] = error
        else:
            res["report"] = _report(qa, p.run.local(0), p.out)    # the task as it was reviewed
            res["usd"] = float(qa.get("cost_usd") or 0.0)
            path = p.out.parent / f"{p.out.name}.json"
            path.write_text(json.dumps(res["report"], indent=1))
            res["report_path"] = str(path)
    except Exception as e:
        log.exception("qa-review for %s", fid)
        res["error"] = f"{type(e).__name__}: {e}"[:500]
    finally:
        p.run.cleanup()
    res["seconds"] = int(time.time() - t0)
    return res


async def _review(p: Prepared, fid: str | None) -> tuple[str | None, dict]:
    """Runs the checker; (error, report.json). The error is None when the review ran and its report can be used."""
    secrets, plain = agents.claude_env(GATEWAY)
    rc, timed_out = await p.run.run(p.argv, cwd=SBX_OUT, out_path=p.out.parent / f"{p.out.name}.log", kind="qc",
                                    family_id=fid, timeout_s=p.timeout_min * 60 + 300,
                                    env={**plain, "PYTHONPATH": SBX_CHECKER}, secrets=secrets,
                                    path=f"{sandbox.QC_VENV}/bin:" + sandbox.AGENT_PATH, open_mode="xb")
    errors = p.run.sync()
    if p.synced is not None and p.synced.is_dir():
        # The reports and logs only: test-work is the reviewer's scratch (a task copy and test environments, hundreds
        # of MB, with links that only resolve inside the sandbox).
        shutil.copytree(p.synced, p.out, dirs_exist_ok=True, symlinks=True, ignore=shutil.ignore_patterns(SCRATCH_DIR))
        shutil.rmtree(p.synced, ignore_errors=True)
        if p.synced.exists():
            log.warning("qa-review: could not remove %s (is %s owned by another user?)", p.synced, SYNC_ROOT)
    if timed_out:
        return f"qa-review ran past {p.timeout_min} minutes (rc {rc})", {}
    if errors:
        return "; ".join(errors)[:500], {}
    try:
        qa = json.loads((p.out / "report.json").read_text())
    except FileNotFoundError:
        qa = None
    except ValueError:
        qa = {}
    reason = qareview.crash_reason(qa)
    return (f"{reason} (rc {rc})" if reason else None), (qa or {})


def _report(qa: dict, task_dir: Path, out: Path) -> dict:
    """The checker's result as a pipeline QC report, with the pipeline's own checks applied as for any review."""
    from . import qc
    report = qareview.to_report(qa, task_dir, out / "report.json")
    qc.apply_datasource_check(report, task_dir)
    return qc.downgrade_pre_gate(qc.apply_human_only(report), task_dir)


def main(args: list[str]) -> int:
    """Standalone review of any task folder; emits no pipeline events and records no cost."""
    ap = argparse.ArgumentParser(prog="pipeline qa-review")
    ap.add_argument("task_dir", type=Path)
    ap.add_argument("--profile", default=DEFAULT_PROFILE, help="whose policy files to use")
    ap.add_argument("--compare", type=Path, help="a pipeline QC report to compare the result with")
    ap.add_argument("--out", type=Path, help="results folder (default data/store/qc/standalone/qa-review/<task>-<time>)")
    ap.add_argument("--commit", help="the checker version to use instead of [qc] qa_review_commit")
    a = ap.parse_args(args)
    st = qareview.settings()
    if a.commit:
        st["qa_review_commit"] = a.commit
    if not st["qa_review_commit"]:
        print("set [qc] qa_review_commit in config/pipeline.toml, or pass --commit", file=sys.stderr)
        return 2
    task = a.task_dir.resolve()
    name = f"{task.parent.name}-{task.name}" if task.name.startswith("v") else task.name
    out = (a.out or STORE / "qc" / "standalone" / "qa-review" / f"{name}-{time.strftime('%Y%m%dT%H%M%S')}").resolve()
    try:
        p = prepare(task, out, None, "standalone", a.profile, st)
    except Exception as e:
        print(f"cannot start: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(f"reviewing {task} (policies: {', '.join(p.info['policies']) or 'none'}); results in {out}", flush=True)
    res = asyncio.run(finish(p, None))
    if res["error"]:
        print(f"qa-review failed after {res['seconds']} s: {res['error']}", file=sys.stderr)
        return 1
    rep = res["report"]
    print(json.dumps({"recommendation": rep["recommendation"], "decision": rep["qa_review"]["decision"],
                      "counts": rep["qa_review"]["counts"], "required_fixes": len(rep["required_fixes"]),
                      "seconds": res["seconds"], "usd": round(res["usd"], 4), "report": res["report_path"]}, indent=1))
    if a.compare:
        ours = json.loads(a.compare.read_text())
        print(json.dumps(qareview.compare(ours, rep), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
