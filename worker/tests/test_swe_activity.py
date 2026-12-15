"""Tests for the SweBuild Temporal activity: event emission and result shape (fakes, no git/docker)."""
import asyncio
from pathlib import Path

import pytest
from temporalio.exceptions import ApplicationError

# The activity imports pipeline_worker.config, which creates its folders under /home/coder/pipeline/data on import.
# Off the pipeline host (in CI) that folder is absent and cannot be created, so this module runs on the host only.
if not Path("/home/coder/pipeline/data").is_dir():
    pytest.skip("needs the pipeline host: /home/coder/pipeline/data is absent", allow_module_level=True)

from pipeline_worker.swe import activity as swe_activity
from pipeline_worker.swe import run as swe_run


@pytest.fixture
def events(monkeypatch):
    seen = []
    monkeypatch.setattr(swe_activity, "emit",
                        lambda type_, fam=None, ver=None, **p: seen.append((type_, fam, p)))
    return seen


def _fake_run_to_media(monkeypatch):
    def fake_run(pr, *, workdir, driver, profile=None, task_dir=None, resume=False):
        res = swe_run.RunResult(pr=pr, task_dir="/tmp/task")
        for stage in ("resolve", "dedup", "download", "assemble", "oracle", "qc", "draft"):
            res.done.append(stage)
            if driver.on_stage:
                driver.on_stage(stage, res)
        res.hold = "media"
        res.meta = {"manifest": {"f2p": 1, "p2p": 2}, "qc": {"server_only": ["Realism"]}}
        return res
    monkeypatch.setattr(swe_run, "run", fake_run)


def test_activity_emits_started_stages_and_held(monkeypatch, events):
    _fake_run_to_media(monkeypatch)
    out = asyncio.run(swe_activity.swe_build({"pr": "o/r#5", "request_id": "req1"}))
    assert out["ok"] and out["hold"] == "media"
    types = [t for t, _, _ in events]
    assert types[0] == "swe.build.started"
    assert types.count("swe.build.stage") == 7
    assert types[-1] == "swe.build.held"
    # family id derived from PR identity, shared by every event
    fams = {f for _, f, _ in events}
    assert fams == {"swe-o__r-5"}
    # held event carries the manifest + server-only gates
    held = [p for t, _, p in events if t == "swe.build.held"][0]
    assert held["manifest"] == {"f2p": 1, "p2p": 2} and held["server_only"] == ["Realism"]


def test_activity_emits_failed_on_problem(monkeypatch, events):
    def fake_run(pr, *, workdir, driver, profile=None, task_dir=None, resume=False):
        res = swe_run.RunResult(pr=pr, task_dir="/tmp/task")
        res.done.append("resolve")
        res.problems.append("dedup failed: PR already in ledger")
        if driver.on_stage:
            driver.on_stage("dedup", res)
        return res
    monkeypatch.setattr(swe_run, "run", fake_run)
    out = asyncio.run(swe_activity.swe_build({"pr": "o/r#5", "request_id": "req2"}))
    assert not out["ok"]
    types = [t for t, _, _ in events]
    assert "swe.build.started" in types and types[-1] == "swe.build.failed"
    failed = [p for t, _, p in events if t == "swe.build.failed"][0]
    assert "already in ledger" in failed["error"]
    # the failed stage event is marked not-ok
    stage_ev = [p for t, _, p in events if t == "swe.build.stage"][0]
    assert stage_ev["ok"] is False


def test_activity_rejects_bad_input():
    with pytest.raises(ApplicationError):
        asyncio.run(swe_activity.swe_build({"pr": "not-a-pr-ref"}))
    with pytest.raises(ApplicationError):
        asyncio.run(swe_activity.swe_build({}))


def test_activity_is_registered_in_ALL():
    from pipeline_worker.activities import ALL
    names = {getattr(a, "__temporal_activity_definition").name for a in ALL
             if hasattr(a, "__temporal_activity_definition")}
    assert "SweBuild" in names
