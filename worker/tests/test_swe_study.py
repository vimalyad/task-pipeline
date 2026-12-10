"""Tests for swe.study: deterministic facts, the instruction check, labelled drafts outside the task, and the guards
that keep study files out of every task folder. The prose writer is faked; no model runs."""
import json
from pathlib import Path

import pytest

from pipeline_worker.platforms import load_profile
from pipeline_worker.swe import study
from pipeline_worker.swe.common import STUDY_LABEL
from pipeline_worker.swe.study import (StudyGuardError, assert_no_study_drafts, changed_identifiers, instruction_problems,
                                       is_template_instruction, write_draft)

PROFILE = load_profile("helix-swe-multimodal")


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
    (t / "task.toml").write_text('[metadata]\ninstance_id = "demo-study"\nbase_commit = "abc123"\n'
                                 '[task]\ndescription = "colours wrong"\n')
    return t


def test_gather_facts(tmp_path):
    f = study.gather_facts(_task(tmp_path))
    assert f["base_commit"] == "abc123"
    assert f["gold_files"] == ["pkg/lexer.py"]
    assert f["test_files"] == ["tests/test_hl.py"]
    assert f["test_functions"] == ["test_up"]
    assert f["entities"] == ["CLexer", "CppLexer"]
    assert f["media"] == ["bug.png"]
    assert f["f2p_count"] == 2 and f["p2p_count"] == 1


def test_instruction_facts_mentions_media_and_rules(tmp_path):
    md = study.instruction_facts(_task(tmp_path))
    assert "/media/bug.png" in md
    assert "your own words" in md.lower()
    assert "do not mention" in md.lower()


def test_reasoning_facts_keeps_media_origin_human(tmp_path):
    qs = study.reasoning_facts(_task(tmp_path))
    assert "HUMAN ONLY" in qs["How the media was made"]
    assert "fail_to_pass" in qs["How the change is tested"]


def test_check_instruction_flags_problems():
    probs = study.check_instruction("Fix the bug from the pull request.")
    assert any("too short" in p for p in probs)
    assert any("media" in p for p in probs)
    assert any("PR" in p or "pull request" in p.lower() for p in probs)


def test_check_instruction_uses_profile_limits():
    good = ("After an include line the following block comment shows wrong colours on screen; "
            "see /media/bug.png. " + "word " * 40)
    assert study.check_instruction(good, PROFILE) == []


def test_check_instruction_respects_must_not_mention():
    txt = "The symptom appears in /media/x.png when the hidden tests run. " + "word " * 40
    assert any("hidden test" in pr.lower() for pr in study.check_instruction(txt, PROFILE))


def test_facts_go_to_the_study_dir_labelled_and_never_into_the_task(tmp_path):
    t = _task(tmp_path)
    res = study.draft_instruction(t, profile=PROFILE)
    facts = Path(res["facts"])
    assert res["draft"] is None and facts.read_text().startswith(STUDY_LABEL)
    assert facts.parent == PROFILE.study_path("demo-study") and not str(facts).startswith(str(t))
    assert not (t / "instruction.md").exists() and not (t / "dev").exists()
    assert_no_study_drafts(t)


def test_draft_instruction_with_agent_writes_a_labelled_study_draft(tmp_path):
    t = _task(tmp_path)
    fake = lambda prompt: "A visible colouring bug appears after an include; see /media/bug.png. " + "word " * 40
    res = study.draft_instruction(t, agent=fake, profile=PROFILE)
    draft = Path(res["draft"])
    assert draft.name == "instruction.draft.md" and draft.read_text().startswith(STUDY_LABEL)
    assert res["problems"] == []
    assert not (t / "instruction.md").exists()


def test_draft_reasoning_labels_and_keeps_the_media_origin_human(tmp_path):
    t = _task(tmp_path)
    res = study.draft_reasoning(t, agent=lambda p: "Q1: do X.\nQ2: because Y.", profile=PROFILE)
    drafts = Path(res["draft"]).read_text()
    assert drafts.startswith(STUDY_LABEL) and "HUMAN ONLY" in drafts
    assert Path(res["facts"]).is_file()


def test_no_agent_means_no_prose_runs(tmp_path):
    t = _task(tmp_path)
    r1 = study.draft_instruction(t, profile=PROFILE)
    r2 = study.draft_reasoning(t, profile=PROFILE)
    assert r1["draft"] is None and r2["draft"] is None
    sd = PROFILE.study_path("demo-study")
    assert not (sd / "instruction.draft.md").exists() and not (sd / "reasoning.draft.md").exists()


def test_study_drafts_are_labelled_and_never_inside_the_task(tmp_path):
    t = _task(tmp_path)
    p = write_draft(tmp_path / "study", "instruction.draft.md", "The chart is wrong, see /media/a.png.", t)
    assert p.read_text().startswith(STUDY_LABEL)
    with pytest.raises(StudyGuardError):
        write_draft(t / "study", "x.md", "nope", t)
    with pytest.raises(StudyGuardError):
        write_draft(t / "environment" / "media", "x.md", "nope", tmp_path / "other")
    assert_no_study_drafts(t)
    (t / "environment" / "notes.md").write_text(p.read_text())
    with pytest.raises(StudyGuardError):
        assert_no_study_drafts(t)


def test_a_draft_file_name_in_the_task_is_refused_even_without_the_label(tmp_path):
    t = _task(tmp_path)
    (t / "instruction.facts.md").write_text("copied by hand\n")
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


def test_write_pack_labels_every_file_and_keeps_the_task_clean(tmp_path):
    t = _task(tmp_path)
    asked = []

    def ask(prompt, facts_dir):
        asked.append(prompt)
        assert (facts_dir / "solution__gold_patch.diff").is_file() and (facts_dir / "media" / "bug.png").is_file()
        return "The colours are wrong after an include, see /media/bug.png.", {"cost_usd": 0}

    meta = study.write_pack(t, PROFILE, task="demo-study", ask=ask)
    files = {k: Path(v) for k, v in meta["files"].items() if k.endswith(".md")}
    assert set(files) == {"task_explainer.md", "instruction.draft.md", "reasoning.draft.md", "rollouts.draft.md"}
    assert all(f.read_text().startswith(STUDY_LABEL) for f in files.values())
    assert "No prescreen results yet" in files["rollouts.draft.md"].read_text() and len(asked) == 3
    assert_no_study_drafts(t)
