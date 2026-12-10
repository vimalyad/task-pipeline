"""Automated build of a swe_multimodal task from a merged PR (mirrors terminalcraft's build chain).

terminalcraft runs design -> build (agent) -> validate -> oracle -> QC -> [human instruction gate]
-> ladder -> decide -> final, all driven by the Temporal workflow. swe is *assist* mode: the
pipeline automates the mechanical SWE-bench construction and verification, then HOLDS for the human
on the things the profile reserves (instruction.md, reasoning, media, submit).

This module automates the maximum of the build stage. From a merged PR + a downloaded Helix task
folder (which supplies the realm harness: tests/log_parsers.py, tests/test.sh, task.toml skeleton)
it can, with no model and no human:

    vendor    clone the repo, checkout the base commit, strip .git  -> environment/repo/
    split     split the PR diff into gold (source) vs test patches   -> the two .diff files
    scaffold  write solution/gold_patch.diff, tests/test_patch.diff,
              tests/config.json (f2p/p2p/test_cmd/log_parser/protected_paths), set task.toml
    validate  grading-ID linter (swe.checks) over the scaffolded config
    (oracle/qc are injectable: they boot docker; see swe.qc)

Then it stops at the human holds. F2P/P2P can be computed by running the suite at base vs base+gold
(docker); that step is injected by the caller (``compute_ids``) so this module stays import-safe and
unit-testable. Git runs through an injectable ``run`` for the same reason, defaulting to subprocess.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import checks
from . import ids as swe_ids

# A changed file is a "test" file (-> test_patch) when its path matches this; else it is "source"
# (-> gold_patch). Conventional pytest layouts; override per repo if needed.
TEST_PATH_RE = re.compile(r"(^|/)(tests?/|conftest\.py$|test_[^/]*\.py$|[^/]*_test\.py$)")

# Build stages in order. kind: "auto" runs unattended; "human" is a hold the person must clear.
BUILD_STAGES: tuple[tuple[str, str], ...] = (
    ("vendor", "auto"),
    ("split", "auto"),
    ("scaffold", "auto"),
    ("compute_ids", "auto"),     # injected (docker: run suite at base vs base+gold)
    ("validate_ids", "auto"),
    ("oracle", "auto"),          # injected (docker)
    ("qc", "auto"),              # injected (rv check/probe)
    ("media", "human"),          # real capture, written by the person
    ("instruction", "human"),    # human-written, ai_drafts=false
    ("reasoning", "human"),      # the six metadata answers
    ("upload", "auto"),          # connector, approve-gated
    ("submit", "human"),
)


def _run_default(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=600)


def _git(args: list[str], cwd: Path, run) -> str:
    proc = (run or _run_default)(["git", *args], cwd)
    if getattr(proc, "returncode", 0) not in (0, None):
        raise RuntimeError(f"git {' '.join(args)} failed ({proc.returncode}): {getattr(proc,'stderr','')[:300]}")
    return getattr(proc, "stdout", "") or ""


def vendor_repo(source: str | Path, base_commit: str, dest_repo: Path, *, run=None) -> Path:
    """Put the repo at ``base_commit`` into ``dest_repo`` with no .git. ``source`` may be a local
    path (copied) or a clone URL. Returns dest_repo."""
    dest_repo = Path(dest_repo)
    if dest_repo.exists() and any(dest_repo.iterdir()):
        raise RuntimeError(f"{dest_repo} is not empty")
    dest_repo.parent.mkdir(parents=True, exist_ok=True)
    _git(["clone", "--quiet", str(source), str(dest_repo)], dest_repo.parent, run)
    _git(["checkout", "--quiet", base_commit], dest_repo, run)
    shutil.rmtree(dest_repo / ".git", ignore_errors=True)
    return dest_repo


def _split_diff_by_file(diff: str) -> list[tuple[str, str]]:
    """Split a unified `git diff` into (path, hunk_text) per file, keyed on the b/ path."""
    out, cur_path, buf = [], None, []
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if cur_path is not None:
                out.append((cur_path, "".join(buf)))
            buf = [line]
            m = re.search(r" b/(\S+)\s*$", line)
            cur_path = m.group(1) if m else None
        else:
            buf.append(line)
    if cur_path is not None:
        out.append((cur_path, "".join(buf)))
    return out


def split_pr_diff(repo_dir: Path, base: str, head: str, *, run=None,
                  test_re: re.Pattern = TEST_PATH_RE) -> dict:
    """Diff base..head and split into gold (source) and test patches by path.
    Returns {gold, test, gold_files, test_files}. gold/test are unified-diff strings."""
    diff = _git(["diff", "--no-color", f"{base}..{head}"], Path(repo_dir), run)
    gold_parts, test_parts, gold_files, test_files = [], [], [], []
    for path, chunk in _split_diff_by_file(diff):
        if test_re.search(path):
            test_parts.append(chunk); test_files.append(path)
        else:
            gold_parts.append(chunk); gold_files.append(path)
    return {"gold": "".join(gold_parts), "test": "".join(test_parts),
            "gold_files": gold_files, "test_files": test_files}


@dataclass
class ScaffoldSpec:
    base_commit: str
    gold_diff: str
    test_diff: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    test_cmd: str
    log_parser: str = "parse_log_pytest"
    repo_language: str = "python"
    description: str = ""
    protected_paths: list[str] = field(default_factory=list)
    before_repo_set_cmd: str = ""


def scaffold_configs(task_dir: Path, spec: ScaffoldSpec) -> list[str]:
    """Write the task-content files into a downloaded Helix task folder (which already holds the
    realm harness). Does NOT touch tests/log_parsers.py or tests/test.sh (realm-managed). Returns the
    list of files written/updated."""
    task_dir = Path(task_dir)
    written: list[str] = []

    def _write(rel: str, text: str):
        p = task_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text if text.endswith("\n") else text + "\n")
        written.append(rel)

    _write("solution/gold_patch.diff", spec.gold_diff)
    _write("tests/test_patch.diff", spec.test_diff)

    config = {
        "before_repo_set_cmd": spec.before_repo_set_cmd,
        # default: protect the hidden-test files so the agent can't edit what grades it
        "protected_paths": spec.protected_paths or sorted(set(_patch_paths(spec.test_diff))),
        "fail_to_pass": spec.fail_to_pass,
        "pass_to_pass": spec.pass_to_pass,
        "test_cmd": spec.test_cmd,
        "log_parser": spec.log_parser,
    }
    _write("tests/config.json", json.dumps(config, indent=2))

    # task.toml: set base_commit / description / repo_language without clobbering realm-managed blocks.
    toml_path = task_dir / "task.toml"
    if toml_path.is_file():
        text = toml_path.read_text()
        text = _set_toml_scalar(text, "base_commit", spec.base_commit)
        if spec.description:
            text = _set_toml_scalar(text, "description", spec.description)
        text = _set_toml_scalar(text, "repo_language", spec.repo_language)
        toml_path.write_text(text)
        written.append("task.toml")
    return written


def _patch_paths(diff: str) -> list[str]:
    return [p for p, _ in _split_diff_by_file(diff)]


def _set_toml_scalar(text: str, key: str, value: str) -> str:
    """Set a top-level ``key = "value"`` line, replacing it if present, else appending. Minimal on
    purpose: realm-managed [blocks] are left untouched."""
    esc = value.replace("\\", "\\\\").replace('"', '\\"')
    line = f'{key} = "{esc}"'
    pat = re.compile(rf'(?m)^{re.escape(key)}\s*=.*$')
    if pat.search(text):
        return pat.sub(line, text, count=1)
    return text.rstrip("\n") + "\n" + line + "\n"


@dataclass
class BuildResult:
    task_dir: str
    done: list[str] = field(default_factory=list)       # auto stages completed
    hold: str | None = None                             # the human stage we stopped at
    problems: list[str] = field(default_factory=list)   # anything that blocks progress
    manifest: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


def assemble(task_dir: Path, *, source, base_commit: str, head: str,
             fail_to_pass: list[str] | None = None, pass_to_pass: list[str] | None = None,
             test_cmd: str, description: str = "", log_parser: str = "parse_log_pytest",
             repo_language: str = "python", run=None, compute_tests=None) -> BuildResult:
    """Run the auto build stages in order and stop at the first human hold.

    Vendor -> split -> scaffold -> compute_ids -> validate_ids. Oracle and QC are left to the caller
    (docker); this returns at the ``media`` hold with a verified, scaffolded task folder.

    F2P/P2P: pass them in, OR pass ``compute_tests`` -- an injected ``run_tests(apply_gold) -> log``
    (docker) -- and assemble computes them from a base-state vs gold-state run via ``swe.ids`` and
    writes them into tests/config.json. With neither, validate_ids flags the missing IDs.
    """
    fail_to_pass = list(fail_to_pass or [])
    pass_to_pass = list(pass_to_pass or [])
    task_dir = Path(task_dir)
    res = BuildResult(task_dir=str(task_dir))
    repo = task_dir / "environment" / "repo"
    try:
        vendor_repo(source, base_commit, repo, run=run)
        res.done.append("vendor")
    except Exception as e:  # noqa: BLE001
        res.problems.append(f"vendor failed: {e}")
        return res

    # Split must run against a repo WITH history; the vendored env/repo has .git stripped, so diff a
    # cached clone that still has history.
    try:
        split = split_pr_diff(_history_repo(source, run=run, scratch=task_dir), base_commit, head, run=run)
        res.done.append("split")
    except Exception as e:  # noqa: BLE001
        res.problems.append(f"split failed: {e}")
        return res

    spec = ScaffoldSpec(
        base_commit=base_commit, gold_diff=split["gold"], test_diff=split["test"],
        fail_to_pass=fail_to_pass, pass_to_pass=pass_to_pass, test_cmd=test_cmd,
        log_parser=log_parser, repo_language=repo_language, description=description)
    try:
        scaffold_configs(task_dir, spec)
        res.done.append("scaffold")
    except Exception as e:  # noqa: BLE001
        res.problems.append(f"scaffold failed: {e}")
        return res

    # compute_ids: derive F2P/P2P from a base vs base+gold run when a test runner is injected and the
    # caller did not pass IDs. write_ids updates tests/config.json and refuses regressions / empty F2P.
    if compute_tests is not None and not fail_to_pass and not pass_to_pass:
        try:
            computed = swe_ids.compute_ids(task_dir, compute_tests)
            swe_ids.write_ids(task_dir, computed)
            fail_to_pass, pass_to_pass = computed["fail_to_pass"], computed["pass_to_pass"]
            res.done.append("compute_ids")
        except Exception as e:  # noqa: BLE001
            res.problems.append(f"compute_ids failed: {e}")
            return res

    id_problems = checks.grading_id_problems(task_dir)
    if id_problems:
        res.problems.extend(id_problems)
        return res
    res.done.append("validate_ids")

    res.manifest = {"gold_files": split["gold_files"], "test_files": split["test_files"],
                    "f2p": len(fail_to_pass), "p2p": len(pass_to_pass)}
    res.hold = "media"  # next stage is human; oracle/qc should run before this in production
    return res


def _history_repo(source, *, run, scratch: Path) -> Path:
    """A clone WITH history to diff against (the vendored env/repo has .git stripped). Cached under
    the task's dev/ scratch so repeated calls reuse it."""
    cache = Path(scratch) / "dev" / ".source-clone"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        _git(["clone", "--quiet", str(source), str(cache)], cache.parent, run)
    return cache


def human_holds(profile) -> list[str]:
    """The stages this profile reserves for a person (from BUILD_STAGES + the profile's action table)."""
    reserved = {s for s, kind in BUILD_STAGES if kind == "human"}
    for cap in ("submit", "claim", "dispute", "message_agent", "run_eval"):
        if getattr(profile, "action", lambda c: "auto")(cap) == "human":
            reserved.add(cap)
    return sorted(reserved)
