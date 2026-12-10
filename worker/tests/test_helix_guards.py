"""The toolkit's safety rails: authoring engines, study drafts, and Bedrock-only model runs with a budget."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.helix import prescreen as ps
from pipeline_worker.helix.common import STUDY_LABEL
from pipeline_worker.helix.engines import HelixAuthorEngine, PlainEngine, gateway_env
from pipeline_worker.helix.study import (StudyGuardError, assert_no_study_drafts, changed_identifiers, instruction_problems,
                                         is_template_instruction, write_draft)
from pipeline_worker.platforms import load_profile
from pipeline_worker.platforms.helix import HelixConnector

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


# authoring engines -------------------------------------------------------------------------------------------------
def test_plain_engine_reverts_edits_outside_the_allowed_files(tmp_path):
    t = make_task(tmp_path)

    def fake_claude(argv, cwd):
        assert "--disallowedTools" in argv and "Bash" in argv[argv.index("--disallowedTools") + 1]
        (cwd / "environment" / "Dockerfile").write_text("FROM x\nRUN pip install y\n")
        (cwd / "instruction.md").write_text("the model wrote this")
        (cwd / "extra.txt").write_text("stray")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"result": "done", "usage": {"output_tokens": 5}}), "")

    res = PlainEngine(runner=fake_claude).edit(t, "fix it", ["environment/Dockerfile", "tests/config.json"])
    assert res.ok and res.changed == ["environment/Dockerfile"]
    assert sorted(res.reverted) == ["extra.txt", "instruction.md"]
    assert (t / "instruction.md").read_text() == "<!--\ntemplate\n-->\n" and not (t / "extra.txt").exists()


def test_helix_author_engine_needs_approval_and_runs_nothing_without_it(tmp_path):
    t = make_task(tmp_path)
    calls = []

    def runner(argv, cwd, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "code": "OK", "data": {"session": "s"}}), "")

    conn = HelixConnector(binary="/bin/helix", runner=runner, log_path=tmp_path / "log.jsonl")
    res = HelixAuthorEngine(conn, PROFILE.actions).edit(t, "add deps", ["environment/Dockerfile"])
    assert not res.ok and res.desk_item.kind == "approve:author" and calls == []
    res = HelixAuthorEngine(conn, PROFILE.actions, approved=True).edit(t, "add deps", ["environment/Dockerfile"])
    assert res.ok and calls[0][1:3] == ["task", "author"] and calls[0][-2:] == ["--output", "json"]
    assert "--harness" in calls[0] and calls[0][calls[0].index("--harness") + 1] == "claude"


def test_gateway_env_is_built_per_command(tmp_path, monkeypatch):
    f = tmp_path / "gateway.env"
    f.write_text("GATEWAY_ANTHROPIC_BASE_URL=https://gw.example/v1\nGATEWAY_TOKEN=tok-123456789\n")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    env = gateway_env(tmp_path / "cfg", f)
    assert env["ANTHROPIC_BASE_URL"] == "https://gw.example/v1" and env["ANTHROPIC_AUTH_TOKEN"] == "tok-123456789"
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "cfg") and oct((tmp_path / "cfg").stat().st_mode)[-3:] == "700"
    assert "ANTHROPIC_BASE_URL" not in os.environ


# study drafts ------------------------------------------------------------------------------------------------------
def test_study_drafts_are_labelled_and_never_inside_the_task(tmp_path):
    t = make_task(tmp_path)
    study = tmp_path / "study"
    p = write_draft(study, "instruction.draft.md", "The chart is wrong, see /media/a.png.", t)
    assert p.read_text().startswith(STUDY_LABEL)
    with pytest.raises(StudyGuardError):
        write_draft(t / "study", "x.md", "nope", t)
    with pytest.raises(StudyGuardError):
        write_draft(t / "environment" / "media", "x.md", "nope", tmp_path / "other")
    assert_no_study_drafts(t)
    (t / "environment" / "notes.md").write_text(p.read_text())
    with pytest.raises(StudyGuardError):
        assert_no_study_drafts(t)


def test_profile_study_dir_is_outside_any_task():
    path = PROFILE.study_path("demo")
    assert str(path).endswith("helix-work/demo/study") and PROFILE.data["human"]["study_label"] == STUDY_LABEL


def test_instruction_checks():
    assert is_template_instruction("<!--\nwrite here\n-->\n") and not is_template_instruction("<!-- x -->\nreal text")
    gold = "diff --git a/pkg/legend.py b/pkg/legend.py\n+++ b/pkg/legend.py\n@@ -1 +1 @@ def place_legend(x):\n"
    ids = changed_identifiers(gold)
    assert "legend.py" in ids and "place_legend" in ids
    probs = instruction_problems("The legend overlaps. place_legend is wrong, see the pull request.", ["a.png"], ids)
    assert any("/media/a.png" in p for p in probs) and any("place_legend" in p for p in probs)
    assert any("pull request" in p for p in probs)
    assert instruction_problems("The legend overlaps the axis, see /media/a.png.", ["a.png"], ids) == []


# prescreen ---------------------------------------------------------------------------------------------------------
def test_model_runs_refuse_routing_variables(tmp_path):
    for bad in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "GATEWAY_TOKEN", "OPENAI_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"):
        with pytest.raises(RuntimeError):
            ps.assert_bedrock_only({"PATH": "/bin", bad: "x"})
    b, e = tmp_path / "bedrock.env", tmp_path / "evals.env"
    b.write_text("AWS_BEARER_TOKEN_BEDROCK=abc123456789\nAWS_REGION=us-east-1\n")
    e.write_text("DAYTONA_API_KEY=dtn_123\nOPENAI_BASE_URL=https://other\nOPENAI_API_KEY=k\n")
    os.environ["ANTHROPIC_BASE_URL"] = "https://gateway.example"
    try:
        env = ps.harbor_env(b, e)
    finally:
        del os.environ["ANTHROPIC_BASE_URL"]
    assert set(env) - {"HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR", "PATH"} == {
        "DAYTONA_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION"}


def test_plan_follows_the_profile_and_skips_luna():
    full = ps.plan(PROFILE)
    got = [(p.stage, p.model, p.attempts, p.variant, bool(p.skipped)) for p in full]
    assert got == [("frontier", "opus", 4, "", False), ("no_media", "opus", 2, "strip_media", False),
                   ("cheap", "haiku", 4, "", False), ("cheap", "luna", 4, "", True)]
    assert all(p.harbor_model.startswith("bedrock/") for p in full if not p.skipped)
    smoke = ps.plan(PROFILE, {"frontier": 1, "no_media": 1, "cheap": 1})
    assert [(p.stage, p.attempts) for p in smoke if not p.skipped] == [("frontier", 1), ("no_media", 1), ("cheap", 1)]


def test_harbor_command_caps_the_agent_and_uses_bedrock(tmp_path):
    t = make_task(tmp_path)
    (t / "task.toml").write_text('[agent]\ntimeout_sec = 7200.0\n')
    m = ps.agent_timeout_multiplier(t, 3600)
    assert m == 0.5
    sp = ps.StagePlan("frontier", "opus", "bedrock/global.anthropic.claude-opus-5-5", 4)
    cmd = ps.harbor_cmd(t, sp, "job", tmp_path / "jobs", m, "us-east-1", {"ANTHROPIC_DEFAULT_HAIKU_MODEL": "h"})
    assert cmd[cmd.index("-m") + 1] == "bedrock/global.anthropic.claude-opus-5-5"
    assert cmd[cmd.index("--agent-timeout-multiplier") + 1] == "0.5" and cmd[cmd.index("-e") + 1] == "daytona"
    assert not any("gateway" in c or "BASE_URL" in c for c in cmd)


def _trial(root: Path, name: str, result: dict, log: str = "") -> Path:
    d = root / name
    (d / "agent").mkdir(parents=True)
    (d / "result.json").write_text(json.dumps(result))
    (d / "agent" / "claude-code.txt").write_text(log)
    return d


def test_classify_reads_helix_rewards_and_pipeline_rules(tmp_path):
    ok = {"finished_at": "x", "verifier_result": {"rewards": {"reward": 1.0, "harness_error": 0}},
          "agent_result": {"n_input_tokens": 1000, "n_cache_tokens": 800, "n_output_tokens": 50}}
    assert ps.classify(_trial(tmp_path, "t__1", ok))["reward"] == 1
    fail = dict(ok, verifier_result={"rewards": {"reward": 0.0}})
    assert ps.classify(_trial(tmp_path, "t__2", fail)) | {} == ps.classify(tmp_path / "t__2")
    assert ps.classify(tmp_path / "t__2")["status"] == "scored" and ps.classify(tmp_path / "t__2")["reward"] == 0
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
    monkeypatch.setattr("pipeline_worker.helix.common.WORK_ROOT", tmp_path / "work")
    assert ps.spent() == 145.0
    t = make_task(tmp_path)
    (t / "instruction.md").write_text("The chart legend covers the axis labels, see /media/a.png.\n")
    with pytest.raises(ps.BudgetError):
        ps.prescreen(t, PROFILE, task="demo-budget", dry_run=True)
    assert not (tmp_path / "work").exists()


def test_strip_media_keeps_instruction_and_folder(tmp_path):
    t = make_task(tmp_path)
    (t / "environment" / "media" / "a.png").write_bytes(b"\x89PNG")
    out = ps.strip_media_copy(t, tmp_path / "nm", "Look at /media/a.png\n")
    assert sorted(p.name for p in (out / "environment" / "media").iterdir()) == [".template-placeholder"]
    assert (out / "instruction.md").read_text() == "Look at /media/a.png\n"
    assert (t / "environment" / "media" / "a.png").exists()
