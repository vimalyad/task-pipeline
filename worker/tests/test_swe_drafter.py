"""Tests for the swe drafter: deterministic facts, instruction check, and labelled reference drafts.
The prose agent is faked; no model runs. Drafts must never land in instruction.md."""
import json
from pathlib import Path

from pipeline_worker.swe import drafter
from pipeline_worker.platforms import load_profile


def _task(tmp_path):
    t = tmp_path / "task"
    (t / "tests").mkdir(parents=True)
    (t / "solution").mkdir()
    (t / "environment" / "media").mkdir(parents=True)
    (t / "tests" / "config.json").write_text(json.dumps({
        "fail_to_pass": ["tests/test_hl.py::test_up[CLexer]", "tests/test_hl.py::test_up[CppLexer]"],
        "pass_to_pass": ["tests/test_basic.py::test_smoke"],
        "test_cmd": "pytest -rA tests/test_hl.py", "log_parser": "parse_log_pytest"}))
    (t / "tests" / "test_patch.diff").write_text(
        "--- a/tests/test_hl.py\n+++ b/tests/test_hl.py\n@@\n+def test_up(lexer):\n+    assert True\n")
    (t / "solution" / "gold_patch.diff").write_text(
        "--- a/pkg/lexer.py\n+++ b/pkg/lexer.py\n@@\n-    return x\n+    return x.upper()\n")
    (t / "environment" / "media" / "bug.png").write_bytes(b"\x89PNG")
    (t / "task.toml").write_text('base_commit = "abc123"\ndescription = "colours wrong"\n')
    return t


def test_gather_facts(tmp_path):
    f = drafter.gather_facts(_task(tmp_path))
    assert f["base_commit"] == "abc123"
    assert f["gold_files"] == ["pkg/lexer.py"]
    assert f["test_files"] == ["tests/test_hl.py"]
    assert f["test_functions"] == ["test_up"]
    assert f["entities"] == ["CLexer", "CppLexer"]
    assert f["media"] == ["bug.png"]
    assert f["f2p_count"] == 2 and f["p2p_count"] == 1


def test_instruction_facts_mentions_media_and_rules(tmp_path):
    md = drafter.instruction_facts(_task(tmp_path))
    assert "/media/bug.png" in md
    assert "your own words" in md.lower()
    assert "do not mention" in md.lower()


def test_reasoning_facts_keeps_media_origin_human(tmp_path):
    qs = drafter.reasoning_facts(_task(tmp_path))
    assert "HUMAN ONLY" in qs["How the media was made"]
    assert "fail_to_pass" in qs["How the change is tested"]


def test_check_instruction_flags_problems():
    # too short, no media ref, leaks the PR
    probs = drafter.check_instruction("Fix the bug from the pull request.")
    assert any("too short" in p for p in probs)
    assert any("media" in p for p in probs)
    assert any("PR" in p or "pull request" in p.lower() for p in probs)


def test_check_instruction_uses_profile_limits():
    p = load_profile("helix-swe-multimodal")
    good = ("After an include line the following block comment shows wrong colours on screen; "
            "see /media/bug.png. " + "word " * 40)
    probs = drafter.check_instruction(good, p)
    assert probs == [], probs


def test_check_instruction_respects_must_not_mention():
    p = load_profile("helix-swe-multimodal")
    txt = "The symptom appears in /media/x.png when the hidden tests run. " + "word " * 40
    probs = drafter.check_instruction(txt, p)
    assert any("hidden test" in pr.lower() for pr in probs)


def test_draft_instruction_writes_facts_only_without_agent(tmp_path):
    t = _task(tmp_path)
    res = drafter.draft_instruction(t)
    assert res["draft"] is None
    assert (t / "dev" / "INSTRUCTION_FACTS.md").is_file()
    # crucially: instruction.md is NOT written by the drafter
    assert not (t / "instruction.md").exists()


def test_draft_instruction_with_agent_writes_labelled_dev_file(tmp_path):
    t = _task(tmp_path)
    fake = lambda prompt: "A visible colouring bug appears after an include; see /media/bug.png. " + "word " * 40
    res = drafter.draft_instruction(t, agent=fake)
    draft = t / "dev" / "INSTRUCTION_DRAFT.md"
    assert draft.is_file()
    assert "AI PRE-SCREEN DRAFT" in draft.read_text()
    # never writes the submitted field
    assert not (t / "instruction.md").exists()


def test_draft_reasoning_labels_and_keeps_q6_human(tmp_path):
    t = _task(tmp_path)
    res = drafter.draft_reasoning(t, agent=lambda p: "Q1: do X.\nQ2: because Y.")
    drafts = (t / "dev" / "REASONING_DRAFTS.md").read_text()
    assert "AI PRE-SCREEN DRAFT" in drafts
    assert "HUMAN ONLY" in drafts  # media-origin stays human
    assert (t / "dev" / "REASONING_FACTS.md").is_file()


def test_no_agent_means_no_prose_runs(tmp_path):
    # Safety: without an injected agent, nothing calls a model; only facts are produced.
    t = _task(tmp_path)
    r1 = drafter.draft_instruction(t)
    r2 = drafter.draft_reasoning(t)
    assert r1["draft"] is None and r2["draft"] is None
    assert not (t / "dev" / "INSTRUCTION_DRAFT.md").exists()
    assert not (t / "dev" / "REASONING_DRAFTS.md").exists()
