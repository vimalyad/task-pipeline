"""Blocking work of a step must not stop the worker's event loop (every other activity would lose its heartbeat)."""
import asyncio
import importlib.util
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from pipeline_worker import agents, db, proc

HELPER = Path(__file__).resolve().parents[2] / "deploy" / "sandbox" / "pipeline-sbx"


def helper():
    loader = SourceFileLoader("pipeline_sbx", str(HELPER))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pipeline_sbx", loader))
    loader.exec_module(mod)
    return mod


def test_loop_runs_and_heartbeats_while_work_blocks(monkeypatch):
    beats = []
    monkeypatch.setattr(proc, "heartbeat", lambda d=None: beats.append(d))

    async def main():
        ticks = 0
        job = asyncio.ensure_future(proc.in_thread(lambda x: (time.sleep(0.5), x)[1], 7, kind="rv export", hb_every_s=0.1))
        while not job.done():
            await asyncio.sleep(0.02)
            ticks += 1
        return ticks, job.result()

    ticks, result = asyncio.run(main())
    assert result == 7 and ticks > 10
    assert len(beats) >= 3 and beats[0]["kind"] == "rv export"


def test_errors_come_through():
    def bad():
        raise ValueError("no")
    with pytest.raises(ValueError):
        asyncio.run(proc.in_thread(bad))


def test_cancellation_waits_for_the_work():
    done = []

    async def main():
        t = asyncio.ensure_future(proc.in_thread(lambda: (time.sleep(0.3), done.append(1)), hb_every_s=0.05))
        await asyncio.sleep(0.1)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert done == [1]
    asyncio.run(main())


def test_pause_notes_do_not_reach_agents(monkeypatch):
    rows = [("t1", "pause: hold this for now"), ("t2", "make c7 harder"), ("t3", "repair: fix the timeout")]
    monkeypatch.setattr(db, "_q", lambda *a: rows)
    assert [r["text"] for r in db.feedback_for("f")] == ["make c7 harder", "repair: fix the timeout"]


def test_opencode_reply_limit(monkeypatch):
    class Run:
        title = None
        def setup_opencode(self): pass
    monkeypatch.setattr(agents, "sandbox_prompt", lambda run, p: "/p")
    _, _, env = agents._sandbox_cmd("opencode", "m", "x", "/w", None, None, Run())
    assert int(env["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"]) > 32000


def test_parents_of_binds_are_created_readable(tmp_path):
    h = helper()
    ro = tmp_path / "tool"
    ro.write_text("x")
    h.ALLOWED_RO = [str(tmp_path)]
    (tmp_path / "w0").mkdir()
    argv = h.build_argv(str(tmp_path), {"argv": ["true"], "rw": [["w0", "/home/coder/a/v1"], ["w0", "/work/out"]],
                                        "ro": [[str(ro), "/opt/sbx/bin/tool"], [str(ro), "/home/coder/a/v1/dev/spec"]]}, 1, 1)
    dirs = [argv[i + 1] for i, a in enumerate(argv) if a == "--dir"]
    assert {"/work", "/opt/sbx", "/opt/sbx/bin", "/home/coder", "/home/coder/a"} <= set(dirs)
    assert not any(d.startswith("/home/coder/a/v1") for d in dirs)      # inside the writable bind: already there
    assert argv.index("/opt/sbx/bin") < argv.index("/opt/sbx/bin/tool")
