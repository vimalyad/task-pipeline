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


# --- template scaffold, engine fix rounds, growth --------------------------------------------------------------------
from pipeline_worker.swe import dockerfile as dfile  # noqa: E402
from pipeline_worker.swe.engines import EngineResult  # noqa: E402

TEMPLATE = Path(__file__).parent / "fixtures" / "swe-template"


def test_scaffold_copies_the_template_and_names_the_task(tmp_path):
    out = build.scaffold(tmp_path / "demo-task", "demo-task")
    toml = (out / "task.toml").read_text()
    assert 'instance_id = "demo-task"' in toml and "__ID__" not in toml
    assert (out / "tests" / "log_parsers.py").is_file() and not (out / "environment" / "repo" / "placeholder.md").exists()
    with pytest.raises(build.BuildError):
        build.scaffold(out, "demo-task")


def test_scaffold_needs_an_installed_template(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_SWE_TEMPLATE", str(tmp_path / "missing"))
    with pytest.raises(build.BuildError, match="not installed"):
        build.scaffold(tmp_path / "t", "t")


def _template_task(tmp_path):
    return build.scaffold(tmp_path / "demo", "demo")


def test_assemble_on_the_template_fills_deps_and_keeps_realm_blocks(tmp_path, repo):
    r, base, head = repo
    t = _template_task(tmp_path)
    res = build.assemble(t, source=r, base_commit=base, head=head,
                         fail_to_pass=["tests/test_highlight.py::test_up"],
                         pass_to_pass=["tests/test_existing.py::test_smoke"], work_dir=tmp_path / "work")
    assert res.ok, res.problems
    df = (t / "environment" / "Dockerfile").read_text()
    assert "pytest" in df and dfile.realm_blocks_match((TEMPLATE / "environment" / "Dockerfile").read_text(), df) == []
    cfg = json.loads((t / "tests" / "config.json").read_text())
    assert cfg["test_cmd"][0].startswith("python -m pytest") and "tests/test_highlight.py" in cfg["test_cmd"][0]
    toml = (t / "task.toml").read_text()
    assert f'base_commit = "{base}"' in toml and 'category = "bug_fix"' in toml and 'subcategory = "logic"' in toml
    assert (tmp_path / "work" / "upstream.diff").is_file() and not (t / "dev").exists()


class FakeEngine:
    name = "fake"

    def __init__(self, edit_fn):
        self.edit_fn, self.prompts = edit_fn, []

    def edit(self, workdir, prompt, allowed, *, max_turns=30):
        self.prompts.append(prompt)
        changed = self.edit_fn(Path(workdir))
        return EngineResult(self.name, True, text="fixed", changed=changed)


def test_a_failing_first_run_gets_an_engine_fix_round(tmp_path, repo):
    r, base, head = repo
    t = _template_task(tmp_path)
    state = {"fixed": False}

    def run_tests(apply_gold):
        if not state["fixed"]:
            raise RuntimeError("docker build failed: No module named pkg")
        return {"tests/test_highlight.py::test_up": "PASSED" if apply_gold else "FAILED",
                "tests/test_existing.py::test_smoke": "PASSED"}

    def fix(workdir):
        df = workdir / "environment" / "Dockerfile"
        df.write_text(df.read_text().replace(dfile.DEPS_START + "\n", dfile.DEPS_START + "\nRUN echo fixed\n", 1))
        state["fixed"] = True
        return ["environment/Dockerfile"]

    eng = FakeEngine(fix)
    res = build.assemble(t, source=r, base_commit=base, head=head, compute_tests=run_tests, engine=eng,
                         fix_rounds=2, gold_repeats=2, work_dir=tmp_path / "work")
    assert res.ok, res.problems
    assert len(eng.prompts) == 1 and "No module named pkg" in eng.prompts[0]
    assert [x["kind"] for x in res.rounds] == ["tests", "tests"] and res.engine_calls[0]["step"] == "fix"
    assert json.loads((t / "tests" / "config.json").read_text())["fail_to_pass"] == ["tests/test_highlight.py::test_up"]


def test_an_engine_that_breaks_a_realm_block_stops_the_build(tmp_path, repo):
    r, base, head = repo
    t = _template_task(tmp_path)

    def run_tests(apply_gold):
        raise RuntimeError("docker build failed")

    def vandal(workdir):
        df = workdir / "environment" / "Dockerfile"
        df.write_text(df.read_text().replace("git clean -Xfd", "git clean -xfd"))
        return ["environment/Dockerfile"]

    res = build.assemble(t, source=r, base_commit=base, head=head, compute_tests=run_tests, engine=FakeEngine(vandal),
                         fix_rounds=1, work_dir=tmp_path / "work")
    assert not res.ok and any("realm blocks" in p for p in res.problems)


def test_no_f2p_after_the_rounds_is_a_problem(tmp_path, repo):
    r, base, head = repo
    t = _template_task(tmp_path)
    res = build.assemble(t, source=r, base_commit=base, head=head, work_dir=tmp_path / "work",
                         compute_tests=lambda gold: {"tests/test_existing.py::test_smoke": "PASSED"})
    assert not res.ok and any("compute_ids failed" in p and "F2P found: 0" in p for p in res.problems)


def test_flaky_tests_drop_out_and_min_p2p_is_enforced(tmp_path, repo):
    r, base, head = repo
    t = _template_task(tmp_path)
    runs = iter([{"tests/test_highlight.py::test_up": "FAILED", "tests/test_existing.py::test_smoke": "PASSED",
                  "tests/test_existing.py::test_flaky": "PASSED"},
                 {"tests/test_highlight.py::test_up": "PASSED", "tests/test_existing.py::test_smoke": "PASSED",
                  "tests/test_existing.py::test_flaky": "PASSED"},
                 {"tests/test_highlight.py::test_up": "PASSED", "tests/test_existing.py::test_smoke": "PASSED",
                  "tests/test_existing.py::test_flaky": "FAILED"}])
    res = build.assemble(t, source=r, base_commit=base, head=head, compute_tests=lambda gold: next(runs),
                         gold_repeats=2, min_p2p=15, work_dir=tmp_path / "work")
    assert any("flaky" in w for w in res.warnings)
    assert not res.ok and any("only 1 pass_to_pass" in p for p in res.problems)


def test_growth_adds_nearby_test_files_and_keeps_a_good_round(tmp_path, repo):
    r, base, head = repo
    t = _template_task(tmp_path)
    seen = []

    def run_tests(apply_gold):
        cmd = json.loads((t / "tests" / "config.json").read_text())["test_cmd"][0]
        seen.append(cmd)
        out = {"tests/test_highlight.py::test_up": "PASSED" if apply_gold else "FAILED"}
        if "tests/test_existing.py" in cmd:
            out["tests/test_existing.py::test_smoke"] = "PASSED"
        return out

    res = build.assemble(t, source=r, base_commit=base, head=head, compute_tests=run_tests, growth_rounds=2,
                         aim_p2p=5, work_dir=tmp_path / "work")
    assert res.ok, res.problems
    grow = [x for x in res.rounds if x["kind"] == "grow"]
    assert grow and grow[0]["kept"] and grow[0]["added"] == ["tests/test_existing.py"]
    cfg = json.loads((t / "tests" / "config.json").read_text())
    assert cfg["pass_to_pass"] == ["tests/test_existing.py::test_smoke"] and "tests/test_existing.py" in cfg["test_cmd"][0]


def test_a_pr_without_test_changes_is_refused(tmp_path):
    r = tmp_path / "src-repo"
    r.mkdir()
    _git(["init", "-q"], r)
    (r / "a.py").write_text("x = 1\n")
    _git(["add", "-A"], r); _git(["commit", "-qm", "base"], r)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(r), capture_output=True, text=True).stdout.strip()
    (r / "a.py").write_text("x = 2\n")
    _git(["add", "-A"], r); _git(["commit", "-qm", "fix"], r)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(r), capture_output=True, text=True).stdout.strip()
    res = build.assemble(_template_task(tmp_path), source=r, base_commit=base, head=head, work_dir=tmp_path / "w")
    assert not res.ok and any("no test changes" in p for p in res.problems)


def test_growth_candidates_are_test_modules_only(tmp_path):
    repo = tmp_path / "r"
    (repo / "tests" / "ui").mkdir(parents=True)
    for name in ("__init__.py", "mocks.py", "test_a.py", "b_test.py", "conftest.py"):
        (repo / "tests" / "ui" / name).write_text("")
    assert build.candidate_test_files(repo, ["tests/ui/test_new.py"], "pytest") == ["tests/ui/b_test.py",
                                                                                   "tests/ui/test_a.py"]
