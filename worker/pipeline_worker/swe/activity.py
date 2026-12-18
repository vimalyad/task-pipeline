"""The Temporal activity that runs one swe_multimodal build on the shared worker.

Registered in ``pipeline_worker.activities.ALL`` as ``SweBuild`` (name must match the Java
``SweBuildWorkflow``). It drives ``swe.run.run`` to the media human hold and emits ``swe.*`` events
through the same ``events.emit`` path as every other stage, so swe runs land in Kafka -> the generic
``events`` table -> the dashboard, exactly like research/build do.

Assist mode: the activity stops at the media hold and emits ``swe.build.held``; it never writes
instruction.md or any human-only field, and never submits. The build heartbeats every minute while it
runs, so the workflow's heartbeat timeout only fires when the worker itself is gone.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .. import desk
from ..config import STORE
from ..events import emit
from . import dedup, run as swe_run, runner as swe_runner

HEARTBEAT_S = 60

# where task folders are built on the worker (under the shared data store)
SWE_TASKS = STORE / "swe" / "tasks"
log = logging.getLogger("pipeline_worker.swe.activity")


def _family_id(pr: str, request_id: str) -> str:
    ident = dedup.pr_identity(pr)
    return f"swe-{ident.replace('/', '__').replace('#', '-')}" if ident else f"swe-{request_id}"


def _profile():
    try:
        from ..platforms import load_profile
        return load_profile("helix-swe-multimodal")
    except Exception:  # noqa: BLE001
        return None


def _emit_stage(fam: str, request_id: str):
    """Build the driver's on_stage hook: one swe.build.stage event per completed/failed stage."""
    def on_stage(stage: str, res: swe_run.RunResult) -> None:
        failed = bool(res.problems) and stage not in res.done
        emit("swe.build.stage", fam, None, request_id=request_id, stage=stage,
             ok=not failed, done=list(res.done), task_dir=res.task_dir,
             problem=(res.problems[-1] if failed and res.problems else None))
    return on_stage


def _desk_human_work(fam: str, task_dir: str, profile) -> None:
    """Puts the profile's human-only work for a held build on the desk (idempotent per task). Never fails the build."""
    try:
        for item in desk.human_work(profile, task_dir):
            desk.publish(item, source=desk.swe_source(fam), family_id=fam, emit=emit)
    except Exception as e:  # noqa: BLE001 - the desk is bookkeeping; the build result stands
        log.warning("could not put the human-only work of %s on the desk: %s", fam, e)


def _pick(inp: dict, pr: str, request_id: str, resume: bool) -> dict | None:
    """The pick for a new build: the name the dashboard sent (else its actor), names and ids only."""
    if not pr or resume:
        return None
    actor = str(inp.get("actor") or "human (dashboard)")[:80]
    return {"by": str(inp.get("picked_by") or actor), "source": "worker:swe-build",
            "identity": {"actor": actor, "request_id": request_id},
            "context": {"request_id": request_id}, "force": bool(inp.get("force_pick"))}


def _heartbeat(detail: str) -> None:
    try:
        activity.heartbeat(detail)
    except RuntimeError:  # not inside an activity (tests)
        pass


@activity.defn(name="SweBuild")
async def swe_build(inp: dict) -> dict:
    """Run one swe build to the media hold. inp: {pr, request_id, resume?, task_dir?, picked_by?, actor?,
    force_pick?}. A new build picks the PR for picked_by (swe.picks; someone else's pick fails the build). Emits
    swe.build.started, a swe.build.stage per stage, and swe.build.held / swe.build.failed."""
    pr = str(inp.get("pr") or "").strip()
    request_id = str(inp.get("request_id") or uuid.uuid4().hex)
    resume = bool(inp.get("resume"))
    task_dir = inp.get("task_dir")

    if not pr and not (resume and task_dir):
        raise ApplicationError("SweBuild needs a 'pr' (or resume + task_dir)", type="SweBadInput",
                               non_retryable=True)
    if pr and not dedup.pr_identity(pr):
        raise ApplicationError(f"could not parse a PR identity from {pr!r}", type="SweBadInput",
                               non_retryable=True)

    fam = _family_id(pr, request_id)
    emit("swe.build.started", fam, None, request_id=request_id, pr=pr, resume=resume)

    # Production driver: the grading harness in docker (computes F2P/P2P), the Harbor oracle, and the gateway
    # authoring engine for dependency fixes and F2P docstrings.
    driver = swe_run.Driver(on_stage=_emit_stage(fam, request_id),
                            make_test_runner=swe_runner.make_test_runner,
                            oracle=swe_runner.oracle,
                            make_engine=swe_run._plain_engine,
                            pick=_pick(inp, pr, request_id, resume))
    workdir = SWE_TASKS
    workdir.mkdir(parents=True, exist_ok=True)
    profile = _profile()

    # The driver is synchronous (git / subprocess / docker); run it off the event loop and heartbeat meanwhile.
    job = asyncio.ensure_future(asyncio.to_thread(
        swe_run.run, pr, workdir=workdir, driver=driver, profile=profile,
        task_dir=Path(task_dir) if task_dir else None, resume=resume))
    while True:
        done, _ = await asyncio.wait({job}, timeout=HEARTBEAT_S)
        if done:
            break
        _heartbeat(fam)
    res = job.result()

    result = {"ok": res.ok, "pr": pr, "request_id": request_id, "task_dir": res.task_dir,
              "done": res.done, "hold": res.hold, "problems": res.problems, "warnings": res.warnings}
    if res.ok:
        _desk_human_work(fam, res.task_dir, profile)
        emit("swe.build.held", fam, None, request_id=request_id, hold=res.hold,
             task_dir=res.task_dir, done=res.done, warnings=res.warnings,
             manifest=res.meta.get("manifest"), server_only=(res.meta.get("qc") or {}).get("server_only"))
    else:
        emit("swe.build.failed", fam, None, request_id=request_id, task_dir=res.task_dir,
             done=res.done, error="; ".join(res.problems)[:2000])
    return result
