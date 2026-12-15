"""Tests for the by-type check layer: checks/swe.py, checks/terminal.py, checks/common.py."""
import json
from pathlib import Path

import pytest

from pipeline_worker.checks import common, swe, terminal
from pipeline_worker.platforms import load_profile
from tests.test_swe_checks import STUB_LOG_PARSERS

# The terminal checks import pipeline_worker.config, which creates its folders under /home/coder/pipeline/data on import.
# Off the pipeline host (in CI) that folder is absent and cannot be created, so those tests run on the host only.
needs_host_data = pytest.mark.skipif(not Path("/home/coder/pipeline/data").is_dir(),
                                     reason="needs the pipeline host: /home/coder/pipeline/data is absent")


def _swe_task(tmp_path, *, media=True):
    t = tmp_path / "task"
    (t / "tests").mkdir(parents=True)
    (t / "environment").mkdir()
    (t / "environment" / "Dockerfile").write_text("FROM python:3.12\n")
    (t / "tests" / "log_parsers.py").write_text(STUB_LOG_PARSERS)
    (t / "tests" / "config.json").write_text(json.dumps(
        {"log_parser": "parse_log_pytest", "fail_to_pass": ["tests/t.py::test_a"], "pass_to_pass": []}))
    (t / "task.toml").write_text('schema_version = "1.1"\n')
    if media:
        (t / "environment" / "media").mkdir()
        (t / "environment" / "media" / "bug.png").write_bytes(b"\x89PNG\r\n")
        (t / "instruction.md").write_text("See /media/bug.png for the wrong colours. " + "word " * 40)
    return t


# ---- swe-check type ----
def test_swe_problems_clean(tmp_path):
    assert swe.problems(_swe_task(tmp_path)) == []


def test_swe_problems_flag_bad_id(tmp_path):
    t = _swe_task(tmp_path)
    (t / "tests" / "config.json").write_text(json.dumps(
        {"log_parser": "parse_log_pytest", "fail_to_pass": ["tests/x.txt::"], "pass_to_pass": []}))
    probs = swe.problems(t, require_media=False)
    assert any("invisible" in p for p in probs)


def test_swe_problems_flag_missing_media(tmp_path):
    probs = swe.problems(_swe_task(tmp_path, media=False))
    assert any("Media present" in p for p in probs)


# ---- terminal-check type ----
@needs_host_data
def test_terminal_problems_lists_missing_required(tmp_path):
    # an empty dir -> structural_problems reports missing REQUIRED files (terminalcraft shape)
    probs = terminal.problems(tmp_path)
    assert any("instruction.md" in p for p in probs)
    assert any("dev/validate.py" in p or "tests/test_outputs.py" in p for p in probs)


# ---- common-check type + dispatch ----
def test_shared_problems(tmp_path):
    assert any("task.toml is missing" in p for p in common.shared_problems(tmp_path))
    t = _swe_task(tmp_path)
    assert common.shared_problems(t) == []


def test_run_dispatches_to_swe(tmp_path):
    rep = common.run(_swe_task(tmp_path), load_profile("helix-swe-multimodal"))
    assert rep["type"] == "swe" and rep["ok"] is True
    assert rep["shared"] == [] and rep["specific"] == []


@needs_host_data
def test_run_dispatches_to_terminal(tmp_path):
    rep = common.run(tmp_path, load_profile("realm-terminalcraft"))
    assert rep["type"] == "terminal"
    assert rep["ok"] is False  # empty dir fails terminalcraft structure


def test_run_unknown_profile_runs_only_shared(tmp_path):
    rep = common.run(_swe_task(tmp_path), profile=None)
    assert rep["type"] == "unknown" and rep["specific"] == [] and rep["ok"] is True
