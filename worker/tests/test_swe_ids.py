"""Tests for swe.ids: auto-compute FAIL_TO_PASS / PASS_TO_PASS from two test logs."""
import json
from pathlib import Path

from pipeline_worker.swe import ids
from tests.test_swe_checks import STUB_LOG_PARSERS


def _task(tmp_path):
    t = tmp_path / "task"
    (t / "tests").mkdir(parents=True)
    (t / "tests" / "log_parsers.py").write_text(STUB_LOG_PARSERS)
    (t / "tests" / "config.json").write_text(json.dumps(
        {"log_parser": "parse_log_pytest", "fail_to_pass": [], "pass_to_pass": []}))
    return t


def _log(pairs):
    # pairs: list of (name, status)
    return "\n".join(f"{n} {s}" for n, s in pairs) + "\n"


def test_f2p_and_p2p_from_diff(tmp_path):
    t = _task(tmp_path)
    base = _log([("pkg/test_x.py::test_bug", "FAILED"),
                 ("pkg/test_x.py::test_keep", "PASSED"),
                 ("pkg/test_x.py::test_other", "PASSED")])
    gold = _log([("pkg/test_x.py::test_bug", "PASSED"),
                 ("pkg/test_x.py::test_keep", "PASSED"),
                 ("pkg/test_x.py::test_other", "PASSED")])
    out = ids.compute_from_logs(t, base, gold)
    assert out["fail_to_pass"] == ["pkg/test_x.py::test_bug"]
    assert out["pass_to_pass"] == ["pkg/test_x.py::test_keep", "pkg/test_x.py::test_other"]
    assert out["regressions"] == []


def test_test_absent_at_base_counts_as_f2p(tmp_path):
    # a brand-new test added by the test_patch has no base result at all -> fail->pass
    t = _task(tmp_path)
    base = _log([("pkg/test_x.py::test_keep", "PASSED")])
    gold = _log([("pkg/test_x.py::test_new", "PASSED"),
                 ("pkg/test_x.py::test_keep", "PASSED")])
    out = ids.compute_from_logs(t, base, gold)
    assert out["fail_to_pass"] == ["pkg/test_x.py::test_new"]
    assert out["pass_to_pass"] == ["pkg/test_x.py::test_keep"]


def test_regression_detected(tmp_path):
    t = _task(tmp_path)
    base = _log([("pkg/test_x.py::test_bug", "FAILED"), ("pkg/test_x.py::test_keep", "PASSED")])
    gold = _log([("pkg/test_x.py::test_bug", "PASSED"), ("pkg/test_x.py::test_keep", "FAILED")])
    out = ids.compute_from_logs(t, base, gold)
    assert out["regressions"] == ["pkg/test_x.py::test_keep"]


def test_compute_ids_runs_both_states(tmp_path):
    t = _task(tmp_path)
    calls = []
    def run_tests(apply_gold):
        calls.append(apply_gold)
        if apply_gold:
            return _log([("pkg/test_x.py::test_bug", "PASSED")])
        return _log([("pkg/test_x.py::test_bug", "FAILED")])
    out = ids.compute_ids(t, run_tests)
    assert calls == [False, True]
    assert out["fail_to_pass"] == ["pkg/test_x.py::test_bug"]


def test_write_ids_updates_config_and_lints(tmp_path):
    t = _task(tmp_path)
    out = {"fail_to_pass": ["pkg/test_x.py::test_bug"],
           "pass_to_pass": ["pkg/test_x.py::test_keep"], "regressions": []}
    problems = ids.write_ids(t, out)
    cfg = json.loads((t / "tests" / "config.json").read_text())
    assert cfg["fail_to_pass"] == ["pkg/test_x.py::test_bug"]
    assert cfg["pass_to_pass"] == ["pkg/test_x.py::test_keep"]
    assert problems == []  # round-trips through the grader


def test_write_ids_refuses_regressions(tmp_path):
    t = _task(tmp_path)
    out = {"fail_to_pass": ["a::b"], "pass_to_pass": [], "regressions": ["x::y"]}
    try:
        ids.write_ids(t, out)
        assert False, "expected ValueError"
    except ValueError as e:
        assert "regress" in str(e)


def test_write_ids_refuses_empty_f2p(tmp_path):
    t = _task(tmp_path)
    try:
        ids.write_ids(t, {"fail_to_pass": [], "pass_to_pass": ["a::b"], "regressions": []})
        assert False, "expected ValueError"
    except ValueError as e:
        assert "fail_to_pass" in str(e)
