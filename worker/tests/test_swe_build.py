"""Tests for the automated swe build (swe.build): vendor, split PR diff, scaffold, assemble.
Uses a real tiny git repo fixture (git is available in this environment)."""
import json
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.swe import build
from tests.test_swe_checks import STUB_LOG_PARSERS


def _git(args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"})


@pytest.fixture
def repo(tmp_path):
    """A repo with: base commit (buggy src + passing test file), then a fix commit that edits src
    AND adds a hidden test file. Returns (repo_path, base_sha, head_sha)."""
    r = tmp_path / "src-repo"
    r.mkdir()
    _git(["init", "-q"], r)
    _git(["symbolic-ref", "HEAD", "refs/heads/main"], r)
    (r / "pkg").mkdir()
    (r / "pkg" / "lexer.py").write_text("def highlight(x):\n    return x  # buggy\n")
    (r / "tests").mkdir()
    (r / "tests" / "test_existing.py").write_text("def test_smoke():\n    assert True\n")
    _git(["add", "-A"], r); _git(["commit", "-qm", "base"], r)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(r), capture_output=True, text=True).stdout.strip()
    # fix: edit source + add a hidden test
    (r / "pkg" / "lexer.py").write_text("def highlight(x):\n    return x.upper()  # fixed\n")
    (r / "tests" / "test_highlight.py").write_text("from pkg.lexer import highlight\n\ndef test_up():\n    assert highlight('a') == 'A'\n")
    _git(["add", "-A"], r); _git(["commit", "-qm", "fix"], r)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(r), capture_output=True, text=True).stdout.strip()
    return r, base, head


def test_vendor_strips_git_and_checks_out_base(tmp_path, repo):
    r, base, head = repo
    dest = tmp_path / "env" / "repo"
    build.vendor_repo(r, base, dest)
    assert (dest / "pkg" / "lexer.py").read_text().endswith("# buggy\n")  # base, not fixed
    assert not (dest / ".git").exists()


def test_vendor_refuses_nonempty(tmp_path, repo):
    r, base, _ = repo
    dest = tmp_path / "repo"; dest.mkdir(); (dest / "x").write_text("x")
    with pytest.raises(RuntimeError):
        build.vendor_repo(r, base, dest)


def test_split_pr_diff_separates_gold_and_test(repo):
    r, base, head = repo
    split = build.split_pr_diff(r, base, head)
    assert split["gold_files"] == ["pkg/lexer.py"]
    assert split["test_files"] == ["tests/test_highlight.py"]
    assert "upper()" in split["gold"]
    assert "test_up" in split["test"]
    assert "upper()" not in split["test"] and "test_up" not in split["gold"]


def test_split_diff_by_file_helper():
    diff = ("diff --git a/x.py b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/tests/t.py b/tests/t.py\n@@ -0,0 +1 @@\n+c\n")
    parts = dict(build._split_diff_by_file(diff))
    assert set(parts) == {"x.py", "tests/t.py"}


def test_scaffold_writes_content_files(tmp_path):
    task = tmp_path / "task"
    (task / "task.toml").parent.mkdir(parents=True, exist_ok=True)
    (task / "task.toml").write_text('schema_version = "1.1"\nbase_commit = ""\nrepo_language = ""\n')
    spec = build.ScaffoldSpec(
        base_commit="abc123", gold_diff="diff --git a/pkg/x.py b/pkg/x.py\n+fix\n",
        test_diff="diff --git a/tests/test_x.py b/tests/test_x.py\n+test\n",
        fail_to_pass=["tests/test_x.py::test_a"], pass_to_pass=["tests/test_x.py::test_b"],
        test_cmd="pytest -rA tests/test_x.py", description="A bug")
    written = build.scaffold_configs(task, spec)
    assert "solution/gold_patch.diff" in written and "tests/config.json" in written
    cfg = json.loads((task / "tests" / "config.json").read_text())
    assert cfg["fail_to_pass"] == ["tests/test_x.py::test_a"]
    assert cfg["protected_paths"] == ["tests/test_x.py"]  # hidden test protected by default
    toml = (task / "task.toml").read_text()
    assert 'base_commit = "abc123"' in toml and 'repo_language = "python"' in toml


def test_set_toml_scalar_replaces_and_appends():
    t = 'base_commit = "old"\n[verifier]\nx = 1\n'
    out = build._set_toml_scalar(t, "base_commit", "new")
    assert 'base_commit = "new"' in out and "[verifier]" in out
    out2 = build._set_toml_scalar(t, "description", "hi")
    assert out2.rstrip().endswith('description = "hi"')


def _downloaded_task(tmp_path):
    """Simulate a `helix task download` folder: harness present (log_parsers.py), task.toml skeleton."""
    task = tmp_path / "task"
    (task / "tests").mkdir(parents=True)
    (task / "tests" / "log_parsers.py").write_text(STUB_LOG_PARSERS)
    (task / "task.toml").write_text('schema_version = "1.1"\nbase_commit = ""\nrepo_language = ""\n')
    return task


def test_assemble_end_to_end_stops_at_media_hold(tmp_path, repo):
    r, base, head = repo
    task = _downloaded_task(tmp_path)
    res = build.assemble(
        task, source=r, base_commit=base, head=head,
        fail_to_pass=["tests/test_highlight.py::test_up"],
        pass_to_pass=["tests/test_existing.py::test_smoke"],
        test_cmd="pytest -rA tests/test_highlight.py tests/test_existing.py",
        description="highlight returns input unchanged")
    assert res.ok, res.problems
    assert res.done == ["vendor", "split", "scaffold", "validate_ids"]
    assert res.hold == "media"
    # vendored repo is at base (buggy), stripped of .git
    assert (task / "environment" / "repo" / "pkg" / "lexer.py").read_text().endswith("# buggy\n")
    assert not (task / "environment" / "repo" / ".git").exists()
    # gold/test split landed
    assert "upper()" in (task / "solution" / "gold_patch.diff").read_text()
    assert "test_up" in (task / "tests" / "test_patch.diff").read_text()
    assert res.manifest["gold_files"] == ["pkg/lexer.py"]


def test_assemble_computes_ids_when_test_runner_injected(tmp_path, repo):
    r, base, head = repo
    task = _downloaded_task(tmp_path)

    def run_tests(apply_gold):
        up = "PASSED" if apply_gold else "FAILED"
        return (f"tests/test_highlight.py::test_up {up}\n"
                "tests/test_existing.py::test_smoke PASSED\n")

    res = build.assemble(
        task, source=r, base_commit=base, head=head,
        test_cmd="pytest -rA", description="auto ids", compute_tests=run_tests)
    assert res.ok, res.problems
    assert "compute_ids" in res.done and "validate_ids" in res.done
    cfg = json.loads((task / "tests" / "config.json").read_text())
    assert cfg["fail_to_pass"] == ["tests/test_highlight.py::test_up"]
    assert cfg["pass_to_pass"] == ["tests/test_existing.py::test_smoke"]
    assert res.manifest["f2p"] == 1 and res.manifest["p2p"] == 1


def test_assemble_flags_unparseable_ids(tmp_path, repo):
    r, base, head = repo
    task = _downloaded_task(tmp_path)
    res = build.assemble(
        task, source=r, base_commit=base, head=head,
        fail_to_pass=["tests/examplefiles/x.txt::"],  # invisible to the grader
        pass_to_pass=[], test_cmd="pytest")
    assert not res.ok
    assert any("invisible" in p for p in res.problems)
    assert "validate_ids" not in res.done


def test_human_holds_reads_profile():
    from pipeline_worker.platforms import load_profile
    holds = build.human_holds(load_profile("helix-swe-multimodal"))
    assert "media" in holds and "instruction" in holds and "reasoning" in holds and "submit" in holds
