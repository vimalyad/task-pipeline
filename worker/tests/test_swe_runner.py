"""Tests for swe.runner (the grading-harness test runner and the Harbor oracle) and swe.harness, with fakes."""
import json
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.swe import harness as swe_harness
from pipeline_worker.swe import runner as swe_runner
from pipeline_worker.swe.harness import HarnessRun


def _task(tmp_path, cmds=None):
    t = tmp_path / "task"
    (t / "tests").mkdir(parents=True)
    (t / "solution").mkdir(parents=True)
    (t / "environment").mkdir(parents=True)
    (t / "environment" / "Dockerfile").write_text("FROM python:3.12\n")
    (t / "tests" / "config.json").write_text(json.dumps(
        {"test_cmd": cmds if cmds is not None else ["python -m pytest -v tests/"]}))
    (t / "tests" / "test_patch.diff").write_text("diff\n")
    (t / "solution" / "gold_patch.diff").write_text("GOLD\n")
    return t


def _fakes(statuses=None):
    calls = {"build": 0, "runs": []}

    def build(task_dir, log_dir):
        calls["build"] += 1
        return {"tag": "helix-local/demo:latest"}

    def harness(task_dir, image, model_patch, config, out_dir, label):
        calls["runs"].append((image, model_patch, config, label))
        return HarnessRun(label, dict(statuses or {"a": "PASSED"}))
    return build, harness, calls


def test_runner_builds_once_and_runs_base_then_gold(tmp_path):
    t = _task(tmp_path)
    build, harness, calls = _fakes({"t::a": "PASSED"})
    run_tests = swe_runner.make_harness_runner(t, work_dir=tmp_path / "w", build=build, harness=harness)
    assert run_tests(False) == {"t::a": "PASSED"}
    run_tests(True)
    assert calls["build"] == 1
    (base_img, base_patch, base_cfg, base_label), (_, gold_patch, _, gold_label) = calls["runs"]
    assert base_img == "helix-local/demo:latest" and base_patch == "" and gold_patch == "GOLD\n"
    assert base_label.startswith("base") and gold_label.startswith("gold")
    assert base_cfg["test_cmd"] == ["python -m pytest -v tests/"]


def test_runner_rebuilds_when_the_dockerfile_changes(tmp_path):
    t = _task(tmp_path)
    build, harness, calls = _fakes()
    run_tests = swe_runner.make_harness_runner(t, work_dir=tmp_path / "w", build=build, harness=harness)
    run_tests(False)
    (t / "environment" / "Dockerfile").write_text("FROM python:3.12\nRUN pip install x\n")
    run_tests(True)
    assert calls["build"] == 2


def test_runner_reads_the_test_command_on_every_run(tmp_path):
    t = _task(tmp_path, cmds=["pytest tests/a.py"])
    build, harness, calls = _fakes()
    run_tests = swe_runner.make_harness_runner(t, work_dir=tmp_path / "w", build=build, harness=harness)
    run_tests(False)
    (t / "tests" / "config.json").write_text(json.dumps({"test_cmd": ["pytest tests/a.py tests/b.py"]}))
    run_tests(False)
    assert calls["runs"][1][2]["test_cmd"] == ["pytest tests/a.py tests/b.py"]


def test_runner_raises_on_build_failure(tmp_path):
    t = _task(tmp_path)

    def build(task_dir, log_dir):
        raise RuntimeError("docker build failed: no space left")
    with pytest.raises(RuntimeError, match="docker build failed"):
        swe_runner.make_harness_runner(t, work_dir=tmp_path / "w", build=build, harness=lambda *a: None)(False)


def test_runner_raises_when_no_test_cmd(tmp_path):
    t = _task(tmp_path, cmds=[])
    build, harness, _ = _fakes()
    with pytest.raises(RuntimeError, match="no test_cmd"):
        swe_runner.make_harness_runner(t, build=build, harness=harness)(False)


def test_runner_raises_when_the_harness_parsed_nothing(tmp_path):
    t = _task(tmp_path)
    build, _, _ = _fakes()

    def harness(*a):
        return HarnessRun("base-1", {}, error="the harness wrote no results.json")
    with pytest.raises(RuntimeError, match="no results.json"):
        swe_runner.make_harness_runner(t, work_dir=tmp_path / "w", build=build, harness=harness)(False)


def test_make_test_runner_adapter_signature(tmp_path):
    t = _task(tmp_path)
    assert callable(swe_runner.make_test_runner({"source": "x", "work_dir": tmp_path / "w"}, t))


def test_harness_runs_with_no_network_and_the_platform_limits(tmp_path, monkeypatch):
    t = _task(tmp_path)
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        logs = Path(argv[argv.index("-v", argv.index("-v") + 1) + 1].split(":")[0])
        (logs / "verifier" / "results.json").write_text(json.dumps({"tests": [{"name": "t::a", "status": "PASSED"}]}))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(swe_harness, "run", fake_run)
    hr = swe_harness.run_harness(t, "img:1", "", {"test_cmd": ["pytest"]}, tmp_path / "runs", "base")
    argv = seen["argv"]
    assert argv[argv.index("--network") + 1] == "none" and "--cpus=1" in argv and "--memory=12g" in argv
    assert any(a.endswith(":/tests:ro") for a in argv)
    assert hr.statuses == {"t::a": "PASSED"} and not hr.error


def _oracle_run(reward, tmp_path):
    def run(argv, **kw):
        job = argv[-1] if argv[0] != "sg" else argv[-1].split()[-1]
        trial = Path(kw["cwd"]) / job / "task__abc"
        trial.mkdir(parents=True)
        (trial / "result.json").write_text(json.dumps({"verifier_result": {"rewards": {"reward": reward}}}))
        return subprocess.CompletedProcess(argv, 0, "", "")
    return run


def test_oracle_maps_pass(tmp_path):
    t = _task(tmp_path)
    out = swe_runner.oracle(t, jobs_dir=tmp_path / "jobs", run=_oracle_run(1.0, tmp_path))
    assert out["ok"] is True and "reward 1.0" in out["detail"]


def test_oracle_maps_fail(tmp_path):
    t = _task(tmp_path)
    out = swe_runner.oracle(t, jobs_dir=tmp_path / "jobs", run=_oracle_run(0.0, tmp_path))
    assert out["ok"] is False


def test_oracle_maps_missing_harbor(tmp_path):
    t = _task(tmp_path)

    def boom(argv, **kw):
        raise FileNotFoundError("harbor")
    out = swe_runner.oracle(t, jobs_dir=tmp_path / "jobs", run=boom)
    assert out["ok"] is False and "not found" in out["detail"].lower()


def test_oracle_without_a_trial_is_not_a_pass(tmp_path):
    t = _task(tmp_path)
    out = swe_runner.oracle(t, jobs_dir=tmp_path / "jobs",
                            run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "image build failed"))
    assert out["ok"] is False and "no trial" in out["detail"]
