"""Tests for the swe_multimodal grading-ID linter (swe_checks.grading_id_problems)."""
import json
from pathlib import Path

import pytest

from pipeline_worker.swe.checks import grading_id_problems

# A compact but faithful stand-in for tests/log_parsers.py: the real
# parse_log_pytest name-first / status-first regex (keyed on \S+::\S+, so an
# empty '::' parametrize id never matches) plus the real CLI contract
# (STDOUT STDERR OUTPUT CONFIG -> {"tests": [{"name","status"}]}).
STUB_LOG_PARSERS = r'''
import json, re, sys
from pathlib import Path

_NAME_FIRST = re.compile(r"^(?P<name>\S+::\S+)\s+(?P<status>PASSED|FAILED|SKIPPED|ERROR)\b")
_STATUS_FIRST = re.compile(r"^(?P<status>PASSED|FAILED|SKIPPED|ERROR)\s+(?P<name>\S+::\S+)")

def parse_log_pytest(log):
    out = {}
    for line in log.splitlines():
        s = line.strip()
        if not s:
            continue
        m = _NAME_FIRST.match(s) or _STATUS_FIRST.match(s)
        if m:
            out[m.group("name")] = m.group("status")
    return out

NAME_TO_PARSER = {"parse_log_pytest": parse_log_pytest}

def main():
    stdout_log, stderr_log, output_path = sys.argv[1:4]
    config_path = sys.argv[4] if len(sys.argv) > 4 else None
    name = "parse_log_pytest"
    if config_path and Path(config_path).is_file():
        name = json.loads(Path(config_path).read_text()).get("log_parser") or name
    parser = NAME_TO_PARSER.get(name, parse_log_pytest)
    combined = ""
    for p in (stdout_log, stderr_log):
        if p and Path(p).is_file():
            combined += Path(p).read_text(errors="replace") + "\n"
    results = parser(combined)
    Path(output_path).write_text(json.dumps({"tests": [{"name": n, "status": s} for n, s in results.items()]}))

if __name__ == "__main__":
    main()
'''


def _make_task(tmp_path: Path, config: dict, parser_src: str = STUB_LOG_PARSERS) -> Path:
    tests = tmp_path / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    (tests / "log_parsers.py").write_text(parser_src)
    (tests / "config.json").write_text(json.dumps(config))
    return tmp_path


def test_clean_ids_round_trip(tmp_path):
    task = _make_task(tmp_path, {
        "log_parser": "parse_log_pytest",
        "fail_to_pass": ["tests/test_x.py::test_a[CLexer]", "tests/test_x.py::test_a[CppLexer]"],
        "pass_to_pass": ["tests/test_basic.py::test_lexer_classes[CLexer]"],
    })
    assert grading_id_problems(task) == []


def test_empty_param_snippet_id_is_flagged(tmp_path):
    # The real gotcha: an examplefile / snippet id ending in '::' (empty [param]).
    task = _make_task(tmp_path, {
        "log_parser": "parse_log_pytest",
        "fail_to_pass": ["tests/examplefiles/c/example.txt::"],
        "pass_to_pass": [],
    })
    probs = grading_id_problems(task)
    assert len(probs) == 1
    assert "invisible" in probs[0]
    assert "tests/examplefiles/c/example.txt::" in probs[0]


def test_mixed_good_and_bad(tmp_path):
    task = _make_task(tmp_path, {
        "log_parser": "parse_log_pytest",
        "fail_to_pass": ["tests/test_x.py::test_a", "tests/examplefiles/c/e.txt::"],
        "pass_to_pass": ["tests/test_x.py::test_b"],
    })
    probs = grading_id_problems(task)
    assert len(probs) == 1
    assert "tests/examplefiles/c/e.txt::" in probs[0]
    assert "fail_to_pass" in probs[0]


def test_bad_pass_to_pass_id_is_flagged(tmp_path):
    task = _make_task(tmp_path, {
        "log_parser": "parse_log_pytest",
        "fail_to_pass": ["tests/test_x.py::test_a"],
        "pass_to_pass": ["bad id with no node sep"],
    })
    probs = grading_id_problems(task)
    assert len(probs) == 1
    assert "pass_to_pass" in probs[0]


def test_no_fail_to_pass_is_flagged(tmp_path):
    task = _make_task(tmp_path, {"log_parser": "parse_log_pytest", "fail_to_pass": [], "pass_to_pass": []})
    probs = grading_id_problems(task)
    assert any("no fail_to_pass" in p for p in probs)


def test_missing_config(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "log_parsers.py").write_text(STUB_LOG_PARSERS)
    probs = grading_id_problems(tmp_path)
    assert probs and "config.json is missing" in probs[0]


def test_missing_log_parsers(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "config.json").write_text(json.dumps({"fail_to_pass": ["a::b"], "pass_to_pass": []}))
    probs = grading_id_problems(tmp_path)
    assert probs and "log_parsers.py is missing" in probs[0]


def test_unverified_parser_family_is_surfaced(tmp_path):
    task = _make_task(tmp_path, {
        "log_parser": "parse_log_django",
        "fail_to_pass": ["app.tests.FooTest::test_a"],
        "pass_to_pass": [],
    })
    probs = grading_id_problems(task)
    assert any("does not yet verify" in p for p in probs)


# Integration: validate against the REAL vendored log_parsers.py if the shipped
# task is present in this environment. Skips cleanly elsewhere (e.g. CI).
REAL_TASK = Path.home() / (
    "helix-tasks/swe_multimodal/tasks/"
    "pygments-c-c-lexer-multi-line-comment-after-include-loses-comment-coloring"
)


@pytest.mark.skipif(not REAL_TASK.exists(), reason="shipped Pygments task not present here")
def test_real_shipped_task_has_clean_ids():
    assert grading_id_problems(REAL_TASK) == []


@pytest.mark.skipif(not REAL_TASK.exists(), reason="shipped Pygments task not present here")
def test_real_parser_flags_a_planted_empty_param_id(tmp_path):
    # Copy the real 3808-line log_parsers.py, plant a snippet-style id, expect a flag.
    import shutil
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copy(REAL_TASK / "tests" / "log_parsers.py", tests / "log_parsers.py")
    (tests / "config.json").write_text(json.dumps({
        "log_parser": "parse_log_pytest",
        "fail_to_pass": ["tests/examplefiles/c/example.c.output::"],
        "pass_to_pass": [],
    }))
    probs = grading_id_problems(tmp_path)
    assert len(probs) == 1 and "invisible" in probs[0]


# vitest keys names verbatim from "✓ <name>" lines, so the round-trip is exact.
TEMPLATE_PARSERS = Path.home() / "helix-work/_template/tests/log_parsers.py"


@pytest.mark.skipif(not TEMPLATE_PARSERS.is_file(), reason="helix template not present")
def test_vitest_ids_round_trip_through_real_parser(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "log_parsers.py").write_text(TEMPLATE_PARSERS.read_text())
    good = "src/a.test.ts > Suite > nested > does the thing"
    (tests / "config.json").write_text(json.dumps({
        "log_parser": "parse_log_vitest", "fail_to_pass": [good], "pass_to_pass": [],
    }))
    assert grading_id_problems(tmp_path) == []


@pytest.mark.skipif(not TEMPLATE_PARSERS.is_file(), reason="helix template not present")
def test_vitest_id_the_parser_truncates_is_flagged(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "log_parsers.py").write_text(TEMPLATE_PARSERS.read_text())
    # The parser strips a trailing duration, so this ID can never be matched.
    bad = "src/a.test.ts > waits 50 ms"
    (tests / "config.json").write_text(json.dumps({
        "log_parser": "parse_log_vitest", "fail_to_pass": [bad], "pass_to_pass": [],
    }))
    probs = grading_id_problems(tmp_path)
    assert any("invisible" in p and bad in p for p in probs)

