"""Python worker: serves every activity on the pipeline-py task queue.

On start it reaps processes a killed worker left behind (and deletes their Harbor jobs' Daytona sandboxes), then runs the
periodic sandbox/snapshot sweeper (G12) next to the worker. Heartbeats are flushed at most every 5 s, so a cancel
(drop) reaches a running activity within seconds (G06).
"""
import asyncio
import logging
import threading
from datetime import timedelta

from temporalio.client import Client
from temporalio.worker import Worker

from .activities import ALL
from .config import TASK_QUEUE, TEMPORAL_ADDRESS, settings
from .events import emit, spool_replayer
from . import harbor_runs, proc

log = logging.getLogger("pipeline_worker")


async def sweeper():
    while True:
        await asyncio.sleep(float(settings().get("harbor", {}).get("sweep_every_min", 60)) * 60)
        try:
            r = await asyncio.to_thread(harbor_runs.sweep_once)
            (log.info if r.get("ok", True) else log.warning)("sweeper: %s", r)
        except Exception as e:
            log.warning("sweeper failed: %s", e)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    threading.Thread(target=spool_replayer, daemon=True).start()
    reaped = await asyncio.to_thread(proc.reap_stale, harbor_runs.delete_job_sandboxes)
    if reaped:
        log.warning("reaped %d leftover process groups from a previous worker: %s", len(reaped),
                    [(r.get("kind"), r.get("job") or r.get("family_id")) for r in reaped])
        emit("worker.reaped", None, None, items=reaped)
    try:   # G40: sandbox run folders left by a killed worker (their processes died with it)
        from . import sandbox
        n = await asyncio.to_thread(sandbox.sweep_runs, 6.0)
        if n:
            log.warning("deleted %d stale sandbox run folders", n)
    except Exception as e:
        log.warning("sandbox sweep failed: %s", e)
    # G61: reservations still open at start belong to activities of the dead previous worker (there is one worker); release
    # them so they do not hold budget. A retried activity reserves again.
    try:
        from . import db
        for rid, fid, usd in await asyncio.to_thread(db._open_reservations):
            db.settle(rid, 0.0, fid, "released at worker start")
            log.warning("released open budget reservation %s (%s, $%.2f) left by the previous worker", rid, fid, usd)
    except Exception as e:
        log.warning("could not release open reservations: %s", e)
    client = await Client.connect(TEMPORAL_ADDRESS)
    worker = Worker(client, task_queue=TASK_QUEUE, activities=ALL, max_concurrent_activities=24,
                    max_heartbeat_throttle_interval=timedelta(seconds=5),
                    default_heartbeat_throttle_interval=timedelta(seconds=5),
                    graceful_shutdown_timeout=timedelta(seconds=20))
    asyncio.get_running_loop().create_task(sweeper())
    from . import claude_limit   # limitfb: clears the Claude-limit flag at/after the reset (cheap Haiku probe, <= every 15 min)
    asyncio.get_running_loop().create_task(claude_limit.probe_loop())
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
