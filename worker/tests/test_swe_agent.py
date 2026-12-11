"""Tests for swe.agent.drafting_agent (the run_agent -> agent(prompt) adapter)."""
from pathlib import Path

from pipeline_worker.swe import agent as swe_agent


def test_adapter_reads_draft_file(tmp_path):
    captured = {}
    async def fake_run(role, fid, v, prompt, cwd, *, ctx=None, mounts=None):
        captured.update(role=role, fid=fid, prompt=prompt, mounts=mounts)
        (Path(cwd) / swe_agent.OUT_NAME).write_text("# Drafted instruction\nbody")
        return {"ok": True, "engine": "codex", "model": "gpt"}
    ag = swe_agent.drafting_agent("fam-1", 3, work_dir=tmp_path, ro=[tmp_path], runner=fake_run)
    out = ag("Write the instruction from these facts.")
    assert out == "# Drafted instruction\nbody"
    # mounts mirror the terminalcraft pattern
    assert captured["role"] == "instruction" and captured["fid"] == "fam-1"
    assert captured["mounts"]["cwd"] == "/work/out"
    assert captured["mounts"]["rw"][0][1] == "/work/out"
    # the write-to-DRAFT.md instruction is appended
    assert swe_agent.OUT_NAME in captured["prompt"]


def test_adapter_returns_empty_when_nothing_written(tmp_path):
    async def fake_run(role, fid, v, prompt, cwd, *, ctx=None, mounts=None):
        return {"ok": True}  # writes no file
    ag = swe_agent.drafting_agent("fam", None, work_dir=tmp_path, runner=fake_run)
    assert ag("x") == ""


def test_adapter_raises_on_failure_with_no_text(tmp_path):
    async def fake_run(role, fid, v, prompt, cwd, *, ctx=None, mounts=None):
        return {"ok": False, "engine": "codex", "model": "gpt", "result": "boom"}
    ag = swe_agent.drafting_agent("fam", None, work_dir=tmp_path, runner=fake_run)
    try:
        ag("x")
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "failed" in str(e)


def test_adapter_feeds_the_study_drafts(tmp_path):
    # the adapter output becomes a labelled study draft outside the task, never instruction.md
    from pipeline_worker.platforms import load_profile
    from pipeline_worker.swe import study
    task = tmp_path / "task"
    (task / "tests").mkdir(parents=True)
    (task / "environment").mkdir()
    (task / "task.toml").write_text('[metadata]\ninstance_id = "demo-agent"\n')
    (task / "tests" / "config.json").write_text('{"fail_to_pass": ["a::b"], "pass_to_pass": []}')

    async def fake_run(role, fid, v, prompt, cwd, *, ctx=None, mounts=None):
        (Path(cwd) / swe_agent.OUT_NAME).write_text("DRAFTED BODY")
        return {"ok": True, "engine": "codex", "model": "gpt"}
    ag = swe_agent.drafting_agent("fam", 1, work_dir=tmp_path / "work", runner=fake_run)
    res = study.draft_instruction(task, agent=ag, profile=load_profile("helix-swe-multimodal"))
    draft = Path(res["draft"])
    assert "DRAFTED BODY" in draft.read_text() and not str(draft).startswith(str(task))
    assert not (task / "instruction.md").exists()
