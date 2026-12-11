"""The prescreen's rails: Bedrock-only model runs, the budget, labelled Daytona sandboxes and their cleanup."""
import json
import os
from pathlib import Path

import pytest

from pipeline_worker.platforms import load_profile
from pipeline_worker.swe import prescreen as ps

PROFILE = load_profile("helix-swe-multimodal")


def make_task(root: Path) -> Path:
    t = root / "task"
    (t / "environment" / "media").mkdir(parents=True)
    (t / "tests").mkdir()
    (t / "task.toml").write_text('schema_version = "1.1"\n[metadata]\ninstance_id = "demo"\n')
    (t / "instruction.md").write_text("<!--\ntemplate\n-->\n")
    (t / "environment" / "Dockerfile").write_text("FROM x\n")
    (t / "tests" / "config.json").write_text("{}")
    return t


def test_model_runs_refuse_routing_variables(tmp_path, monkeypatch):
    for bad in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "GATEWAY_TOKEN", "OPENAI_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"):
        with pytest.raises(RuntimeError):
            ps.assert_bedrock_only({"PATH": "/bin", bad: "x"})
    b, e = tmp_path / "bedrock.env", tmp_path / "evals.env"
    b.write_text("AWS_BEARER_TOKEN_BEDROCK=abc123456789\nAWS_REGION=us-east-1\n")
    e.write_text("DAYTONA_API_KEY=dtn_123\nOPENAI_BASE_URL=https://other\nOPENAI_API_KEY=k\n")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example")
    env = ps.harbor_env(b, e)
    assert set(env) - {"HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR", "PATH"} == {
        "DAYTONA_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION"}


def test_plan_follows_the_profile_and_skips_luna():
    full = ps.plan(PROFILE)
    got = [(p.stage, p.model, p.attempts, p.variant, bool(p.skipped)) for p in full]
    assert got == [("frontier", "opus", 4, "", False), ("no_media", "opus", 2, "strip_media", False),
                   ("cheap", "haiku", 4, "", False), ("cheap", "luna", 4, "", True)]
    assert all(p.harbor_model.startswith("bedrock/") for p in full if not p.skipped)
    assert "no usable provider" in [p for p in full if p.skipped][0].skipped
    smoke = ps.plan(PROFILE, {"frontier": 1, "no_media": 1, "cheap": 1})
    assert [(p.stage, p.attempts) for p in smoke if not p.skipped] == [("frontier", 1), ("no_media", 1), ("cheap", 1)]


def test_harbor_command_caps_the_agent_uses_bedrock_and_labels_the_sandboxes(tmp_path):
    t = make_task(tmp_path)
    (t / "task.toml").write_text('[agent]\ntimeout_sec = 7200.0\n')
    m = ps.agent_timeout_multiplier(t, 3600)
    assert m == 0.5
    sp = ps.StagePlan("frontier", "opus", "bedrock/global.anthropic.claude-opus-5-5", 4)
    cmd = ps.harbor_cmd(t, sp, "job-1", tmp_path / "jobs", m, "us-east-1", {"ANTHROPIC_DEFAULT_HAIKU_MODEL": "h"}, "run-1")
    assert cmd[cmd.index("-m") + 1] == "bedrock/global.anthropic.claude-opus-5-5"
    assert cmd[cmd.index("--agent-timeout-multiplier") + 1] == "0.5" and cmd[cmd.index("-e") + 1] == "daytona"
    assert "--allow-agent-host" in cmd and cmd[cmd.index("--allow-agent-host") + 1] == "bedrock-runtime.us-east-1.amazonaws.com"
    labels = [c for c in cmd if c.startswith("labels=")]
    assert json.loads(labels[0][len("labels="):]) == {"pipeline.owner": "helix-prescreen", "pipeline.run": "run-1",
                                                     "pipeline.job": "job-1"}
    assert not any("gateway" in c or "BASE_URL" in c for c in cmd)


def test_cleanup_deletes_only_this_jobs_or_this_runs_sandboxes():
    mine = {"pipeline.owner": "helix-prescreen", "pipeline.run": "run-1", "pipeline.job": "job-1"}
    sibling = dict(mine, **{"pipeline.job": "job-2"})
    other_run = dict(mine, **{"pipeline.run": "run-0"})
    assert ps._ours(mine, set(), "run-1", "job-1")
    assert not ps._ours(sibling, set(), "run-1", "job-1")
    assert ps._ours(sibling, set(), "run-1", "")
    assert not ps._ours(other_run, set(), "run-1", "")
    assert ps._ours({"harbor.session_id": "trial__a"}, {"trial"}, "", "x")
    assert not ps._ours({"harbor.session_id": "someone-else"}, {"trial"}, "run-1", "")


def _trial(root: Path, name: str, result: dict, log: str = "") -> Path:
    d = root / name
    (d / "agent").mkdir(parents=True)
    (d / "result.json").write_text(json.dumps(result))
    (d / "agent" / "claude-code.txt").write_text(log)
    return d


def test_classify_reads_rewards_and_pipeline_rules(tmp_path):
    ok = {"finished_at": "x", "verifier_result": {"rewards": {"reward": 1.0, "harness_error": 0}},
          "agent_result": {"n_input_tokens": 1000, "n_cache_tokens": 800, "n_output_tokens": 50}}
    assert ps.classify(_trial(tmp_path, "t__1", ok))["reward"] == 1
    fail = dict(ok, verifier_result={"rewards": {"reward": 0.0}})
    r = ps.classify(_trial(tmp_path, "t__2", fail))
    assert r["status"] == "scored" and r["reward"] == 0
    to = dict(fail, exception_info={"exception_type": "AgentTimeoutError", "exception_message": "after 3600 s"})
    r = ps.classify(_trial(tmp_path, "t__3", to))
    assert r["status"] == "scored" and r["reward"] == 0 and r["agent_timeout"]
    infra = dict(ok, exception_info={"exception_type": "DaytonaError", "exception_message": "sandbox died"})
    assert ps.classify(_trial(tmp_path, "t__4", infra))["status"] == "error"
    prov = ps.classify(_trial(tmp_path, "t__5", ok, log='{"type":"api_error","api_error_status":529}'))
    assert prov["status"] == "error"


def test_budget_and_estimates(tmp_path, monkeypatch):
    prices = PROFILE.data["prescreen"]["prices"]
    usd = ps.estimate_usd("opus", {"n_input_tokens": 2_000_000, "n_cache_tokens": 1_800_000, "n_output_tokens": 40_000}, prices)
    assert usd == round((200_000 * 5 + 1_800_000 * 0.4 + 40_000 * 20) / 1e6 * 1.1, 4)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"model": "opus", "est_usd": 145.0}) + "\n")
    monkeypatch.setattr(ps, "LEDGER", ledger)
    assert ps.spent() == 145.0
    t = make_task(tmp_path)
    (t / "instruction.md").write_text("The chart legend covers the axis labels, see /media/a.png.\n")
    with pytest.raises(ps.BudgetError):
        ps.prescreen(t, PROFILE, task="demo-budget", dry_run=True)
    assert not ps.task_work_dir("demo-budget").exists()


def test_the_ledger_defaults_to_the_swe_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_SWE_DATA", str(tmp_path / "data"))
    assert ps.ledger_path() == tmp_path / "data" / "bedrock-ledger.jsonl"


def test_dry_run_plans_every_stage_from_fresh_copies(tmp_path):
    t = make_task(tmp_path)
    (t / "environment" / "media" / "a.png").write_bytes(b"\x89PNG")
    (t / "instruction.md").write_text("The chart legend covers the axis labels, see /media/a.png.\n")
    res = ps.prescreen(t, PROFILE, task="demo-dry", dry_run=True, smoke=True)
    planned = [s for s in res.stages if s.get("dry_run")]
    assert sorted((s["stage"], s["model"]) for s in planned) == [("cheap", "haiku"), ("frontier", "opus"),
                                                                ("no_media", "opus")]
    assert [s for s in res.stages if s.get("skipped")][0]["model"] == "luna"
    assert res.run_id.startswith("demo-dry-") and res.projected_usd > 0


def test_strip_media_keeps_instruction_and_folder(tmp_path):
    t = make_task(tmp_path)
    (t / "environment" / "media" / "a.png").write_bytes(b"\x89PNG")
    out = ps.strip_media_copy(t, tmp_path / "nm", "Look at /media/a.png\n")
    assert sorted(p.name for p in (out / "environment" / "media").iterdir()) == [".template-placeholder"]
    assert (out / "instruction.md").read_text() == "Look at /media/a.png\n"
    assert (t / "environment" / "media" / "a.png").exists()


def test_the_instruction_falls_back_to_the_unlabelled_study_draft(tmp_path):
    t = make_task(tmp_path)
    with pytest.raises(RuntimeError, match="study draft"):
        ps.pick_instruction(t, "demo-pick")
    draft = ps.task_work_dir("demo-pick") / "study" / "instruction.draft.md"
    draft.parent.mkdir(parents=True)
    draft.write_text("Study draft, not for submission\n\nThe colours are wrong after an include, see /media/a.png.\n")
    text, src = ps.pick_instruction(t, "demo-pick")
    assert "Study draft" not in text and text.startswith("The colours") and src == str(draft)
    assert os.environ.get("ANTHROPIC_BASE_URL") is None
