"""Tests for swe.runner: the docker test runner (compute_ids) and the rv oracle runner, with fakes."""
import json
from pathlib import Path

from pipeline_worker.swe import runner as swe_runner


class Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _task(tmp_path, cmds=None):
    t = tmp_path / "task"
    (t / "tests").mkdir(parents=True)
    (t / "solution").mkdir(parents=True)
    (t / "environment").mkdir(parents=True)
    (t / "environment" / "Dockerfile").write_text("FROM python:3.12\n")
    (t / "tests" / "config.json").write_text(json.dumps(
        {"test_cmd": cmds if cmds is not None else ["python -m pytest -v tests/"]}))
    (t / "tests" / "test_patch.diff").write_text("diff\n")
    (t / "solution" / "gold_patch.diff").write_text("diff\n")
    return t


def test_test_runner_builds_once_and_runs_both_states(tmp_path):
    t = _task(tmp_path)
    calls = []
    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[:2] == ["docker", "build"]:
            return Proc(0, stdout="sha256:abc\n")
        return Proc(0, stdout="2 passed, 1 failed\n")
    run_tests = swe_runner.make_docker_test_runner(t, run=run)

    base = run_tests(False)
    gold = run_tests(True)
    assert "passed" in base and "passed" in gold
    # image built exactly once
    assert sum(1 for c in calls if c[:2] == ["docker", "build"]) == 1
    # two docker runs
    runs = [c for c in calls if c[:2] == ["docker", "run"]]
    assert len(runs) == 2
    # base script applies only the test patch; gold applies gold too
    base_script = runs[0][-1]
    gold_script = runs[1][-1]
    assert "test_patch.diff" in base_script and "gold_patch.diff" not in base_script
    assert "test_patch.diff" in gold_script and "gold_patch.diff" in gold_script
    assert "cd /app" in base_script


def test_test_runner_mounts_tests_and_solution(tmp_path):
    t = _task(tmp_path)
    runs = []
    def run(cmd, **kw):
        if cmd[:2] == ["docker", "run"]:
            runs.append(cmd)
        return Proc(0, stdout="ok")
    swe_runner.make_docker_test_runner(t, run=run)(True)
    flat = " ".join(runs[0])
    assert "/t_tests:ro" in flat and "/t_solution:ro" in flat


def test_test_runner_raises_on_build_failure(tmp_path):
    t = _task(tmp_path)
    def run(cmd, **kw):
        return Proc(1, stderr="no space left") if cmd[:2] == ["docker", "build"] else Proc(0)
    try:
        swe_runner.make_docker_test_runner(t, run=run)(False)
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "docker build failed" in str(e)


def test_test_runner_combines_multiple_commands(tmp_path):
    t = _task(tmp_path, cmds=["pytest tests/a.py", "pytest tests/b.py"])
    seen = {}
    def run(cmd, **kw):
        if cmd[:2] == ["docker", "run"]:
            seen["script"] = cmd[-1]
        return Proc(0, stdout="out")
    swe_runner.make_docker_test_runner(t, run=run)(False)
    assert "pytest tests/a.py" in seen["script"] and "pytest tests/b.py" in seen["script"]


def test_runner_raises_when_no_test_cmd(tmp_path):
    t = _task(tmp_path, cmds=[])
    try:
        swe_runner.make_docker_test_runner(t, run=lambda *a, **k: Proc(0))(False)
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "no test_cmd" in str(e)


def test_make_test_runner_adapter_signature(tmp_path):
    t = _task(tmp_path)
    rt = swe_runner.make_test_runner({"source": "x"}, t)
    assert callable(rt)


def test_rv_oracle_maps_pass(tmp_path):
    t = _task(tmp_path)
    out = swe_runner.rv_oracle(t, runner=lambda cmd, **kw: Proc(0))
    assert out["ok"] is True and "exit 0" in out["detail"]


def test_rv_oracle_maps_fail(tmp_path):
    t = _task(tmp_path)
    out = swe_runner.rv_oracle(t, runner=lambda cmd, **kw: Proc(1))
    assert out["ok"] is False


def test_rv_oracle_maps_missing_rv(tmp_path):
    t = _task(tmp_path)
    def boom(cmd, **kw):
        raise FileNotFoundError("rv")
    out = swe_runner.rv_oracle(t, runner=boom)
    assert out["ok"] is False and "not found" in out["detail"].lower()
