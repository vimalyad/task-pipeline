"""Tests for the end-to-end driver swe.run (orchestration, holds, resume, caching) with fakes."""
import json
from pathlib import Path

from pipeline_worker.swe import run as swe_run


class _BR:
    def __init__(self, problems=None, manifest=None):
        self.problems = problems or []
        self.manifest = manifest or {"f2p": 1, "p2p": 2}


def _task_with_media(task_dir, media=True):
    task_dir.mkdir(parents=True, exist_ok=True)
    if media:
        (task_dir / "environment" / "media").mkdir(parents=True, exist_ok=True)
        (task_dir / "environment" / "media" / "bug.png").write_bytes(b"\x89PNG\r\n")
        (task_dir / "instruction.md").write_text("See /media/bug.png")


def _driver(tmp_path, **over):
    calls = []
    def resolve(pr):
        calls.append("resolve")
        return {"source": "https://github.com/o/r.git", "base_commit": "b", "head": "h",
                "test_cmd": "pytest", "description": "a bug"}
    def download(pr, dest):
        calls.append("download"); Path(dest).mkdir(parents=True, exist_ok=True)
        _task_with_media(Path(dest), media=over.get("media", True)); return dest
    def assemble(task_dir, **kw):
        calls.append("assemble"); return _BR()
    def dedup_check(pr, **kw):
        calls.append("dedup"); return {"ok": True, "reasons": [], "warnings": ["note"]}
    def qc(task_dir, **kw):
        calls.append("qc")
        return {"ready": True, "rv_check": {"ran": True, "ok": True}, "server_only": ["Realism"],
                "media": {"ok": True, "problems": []}}
    d = swe_run.Driver(resolve_pr=resolve, download=download, assemble=assemble,
                       dedup_check=dedup_check, qc=qc,
                       draft_instruction=lambda t, **k: calls.append("draft_i"),
                       draft_reasoning=lambda t, **k: calls.append("draft_r"),
                       ledger_path=tmp_path / "ledger.json")
    d._calls = calls
    for k, v in over.items():
        if hasattr(d, k):
            setattr(d, k, v)
    return d


def test_full_run_stops_at_media_hold(tmp_path):
    d = _driver(tmp_path)
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert res.ok, res.problems
    assert res.done == ["resolve", "dedup", "download", "assemble", "oracle", "qc", "draft"]
    assert res.hold == "media"
    assert "note" in res.warnings
    # state persisted for resume, outside the task folder
    path = swe_run.state_path(Path(res.task_dir))
    assert not str(path).startswith(res.task_dir) and not (Path(res.task_dir) / "dev").exists()
    state = json.loads(path.read_text())
    assert state["hold"] == "media"


def test_dedup_block_stops_early(tmp_path):
    d = _driver(tmp_path)
    d.dedup_check = lambda pr, **kw: {"ok": False, "reasons": ["PR o/r#5 already in ledger"], "warnings": []}
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert not res.ok
    assert res.done == ["resolve"]
    assert any("already in ledger" in p for p in res.problems)


def test_assemble_problem_stops(tmp_path):
    d = _driver(tmp_path)
    d.assemble = lambda task_dir, **kw: _BR(problems=["grading ID invisible"])
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert not res.ok
    assert "assemble" not in res.done and "qc" not in res.done
    assert any("invisible" in p for p in res.problems)


def test_oracle_skipped_with_warning_when_no_runner(tmp_path):
    d = _driver(tmp_path)  # oracle is None by default
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert "oracle" in res.done
    assert any("oracle skipped" in w for w in res.warnings)


def test_oracle_failure_stops(tmp_path):
    d = _driver(tmp_path)
    d.oracle = lambda task_dir: {"ok": False, "detail": "2/3 rollouts solved"}
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert not res.ok and "qc" not in res.done
    assert any("oracle did not pass" in p for p in res.problems)


def test_resume_advances_to_instruction_when_media_ok(tmp_path):
    d = _driver(tmp_path)
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert res.hold == "media"
    res2 = swe_run.run("o/r#5", workdir=tmp_path, driver=d,
                       task_dir=Path(res.task_dir), resume=True)
    assert res2.hold == "instruction"
    assert res2.ok


def test_resume_holds_on_missing_media(tmp_path):
    d = _driver(tmp_path)
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    # media QC now reports a problem
    d.qc = lambda task_dir, **kw: {"ready": False, "rv_check": {"ran": True, "ok": True},
                                   "server_only": [], "media": {"ok": False, "problems": ["Media present: none"]}}
    res2 = swe_run.run("o/r#5", workdir=tmp_path, driver=d,
                       task_dir=Path(res.task_dir), resume=True)
    assert res2.hold == "media"
    assert any("Media present" in p for p in res2.problems)


def test_a_rerun_skips_the_stages_already_done(tmp_path):
    d = _driver(tmp_path)
    d.oracle = lambda task_dir: {"ok": False, "detail": "reward 0"}
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert res.done == ["resolve", "dedup", "download", "assemble"] and not res.ok
    d._calls.clear()
    d.oracle = lambda task_dir: {"ok": True, "detail": "reward 1"}
    res2 = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert res2.ok and res2.hold == "media"
    assert "resolve" not in d._calls and "assemble" not in d._calls and "qc" in d._calls


def test_qc_without_media_reports_what_waits_on_the_person(tmp_path):
    d = _driver(tmp_path)
    d.qc = lambda task_dir, **kw: {"ready": True, "rv_check": {"ran": True, "ok": True}, "server_only": [],
                                   "human_pending": ["swemultimodal/instruction-filled-out"]}
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert res.ok and res.meta["qc"]["human_pending"] == ["swemultimodal/instruction-filled-out"]


def test_the_task_folder_gets_its_name_and_never_holds_its_work_dir(tmp_path):
    from pipeline_worker.swe.common import task_work_dir
    out = swe_run._create_task("o/r#5", task_work_dir("demo-run") / "task", None, task="demo-run")
    assert 'instance_id = "demo-run"' in (out / "task.toml").read_text()
    assert swe_run.state_path(out) == task_work_dir("demo-run") / "build.json"
    import pytest
    with pytest.raises(RuntimeError, match="inside the task folder"):
        swe_run._create_task("o/r#5", task_work_dir("demo-two"), None)
