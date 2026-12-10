"""Tests for the local pre-submit QC runner (swe_qc). rv is faked via injectable runners."""
import json

import pytest

from pipeline_worker.swe import qc as swe_qc
from pipeline_worker.swe.dedup import pr_identity  # noqa: F401 (import smoke)

# Reuse the faithful stub log_parsers from the swe_checks tests.
from tests.test_swe_checks import STUB_LOG_PARSERS


def _task(tmp_path, f2p, p2p=None):
    tests = tmp_path / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    (tests / "log_parsers.py").write_text(STUB_LOG_PARSERS)
    (tests / "config.json").write_text(json.dumps(
        {"log_parser": "parse_log_pytest", "fail_to_pass": f2p, "pass_to_pass": p2p or []}))
    return tmp_path


class Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_flatten_check_report_variants():
    rows = swe_qc._flatten_check_report({"checks": [
        {"name": "metadata", "passed": True},
        {"name": "dynamic", "status": "failed"},
    ]})
    assert {"name": "metadata", "passed": True} in rows
    assert {"name": "dynamic", "passed": False} in rows


def test_preflight_ready_when_ids_clean_and_check_passes(tmp_path):
    task = _task(tmp_path, ["tests/t.py::test_a[CLexer]"])
    runner = lambda cmd: Proc(0, stdout=json.dumps({"checks": [{"name": "structure", "passed": True}]}))
    rep = swe_qc.preflight(task, require_media=False, runner=runner)
    assert rep["ready"] is True
    assert rep["grading_ids"]["ok"] is True
    assert rep["rv_check"]["ok"] is True
    assert rep["rv_check"]["rows"] == [{"name": "structure", "passed": True}]


def test_preflight_not_ready_on_bad_id(tmp_path):
    task = _task(tmp_path, ["tests/examplefiles/c/x.txt::"])  # invisible id
    runner = lambda cmd: Proc(0, stdout="{}")
    rep = swe_qc.preflight(task, require_media=False, runner=runner)
    assert rep["ready"] is False
    assert rep["grading_ids"]["ok"] is False


def test_preflight_not_ready_on_rv_check_fail(tmp_path):
    task = _task(tmp_path, ["tests/t.py::test_a"])
    runner = lambda cmd: Proc(1, stdout=json.dumps({"checks": [{"name": "leakage", "status": "fail"}]}))
    rep = swe_qc.preflight(task, require_media=False, runner=runner)
    assert rep["ready"] is False
    assert rep["rv_check"]["ok"] is False


def test_preflight_server_only_always_listed(tmp_path):
    task = _task(tmp_path, ["tests/t.py::test_a"])
    rep = swe_qc.preflight(task, runner=lambda cmd: Proc(0, stdout="{}"))
    assert any("Media ablation" in s for s in rep["server_only"])
    assert any("Duplicate PR-link" in s for s in rep["server_only"])


def test_preflight_handles_missing_rv(tmp_path):
    task = _task(tmp_path, ["tests/t.py::test_a"])
    def boom(cmd):
        raise FileNotFoundError("rv")
    rep = swe_qc.preflight(task, runner=boom)
    assert rep["rv_check"]["ran"] is False
    assert rep["ready"] is False  # can't confirm check passed


def test_probe_is_advisory(tmp_path):
    task = _task(tmp_path, ["tests/t.py::test_a"])
    # rv check passes, probe finds a defect (exit 1): still ready (probe advisory).
    calls = []
    def runner(cmd):
        calls.append(cmd)
        if cmd[:2] == ["rv", "check"]:
            return Proc(0, stdout="{}")
        return Proc(1, stdout="gameability defect found")
    rep = swe_qc.preflight(task, run_probe=True, require_media=False, runner=runner)
    assert rep["ready"] is True
    assert rep["advisory"]["rv_probe"]["ok"] is False
    assert any(c[:2] == ["rv", "probe"] for c in calls)


def test_format_renders(tmp_path):
    task = _task(tmp_path, ["tests/t.py::test_a"])
    rep = swe_qc.preflight(task, require_media=False, runner=lambda cmd: Proc(0, stdout="{}"))
    text = swe_qc._format(rep)
    assert "READY TO UPLOAD: yes" in text
    assert "grading-ID linter" in text
    assert "server-only" in text
