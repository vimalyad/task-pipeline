"""Build a swe_multimodal task folder from a merged upstream PR, up to the first human hold.

swe is assist mode: the pipeline automates the mechanical SWE-bench construction and verification, then HOLDS for the
person on what the profile reserves (instruction.md, the Reasoning answers, the media review, submit). With no model
and no person, from a PR and the platform's task template it can:

    scaffold  copy the template into a fresh folder and fill task.toml          (run.py's "download" stage)
    vendor    the repo at the merge base of the PR's base and head, without history -> environment/repo/
    split     the PR diff into the gold patch (source), the test patch (graded tests) and dropped changelog entries
    configs   solution/gold_patch.diff, tests/test_patch.diff, tests/config.json, task.toml, the Dockerfile deps block
    compute   F2P/P2P from the grading harness run at base and at gold (gold more than once: flaky tests drop out)
    grow      more nearby test files into the graded set until P2P reaches the aim or the time budget
    validate  the grading-ID linter (swe.checks) over the written config

An authoring engine (engines.py) may fix the Dockerfile deps block and the test command when the image does not build
or the tests do not tell base from gold, and may add What/How/Why docstrings to the F2P tests; every engine edit is
limited to named files and checked against the template's realm blocks. Human-only files are never written here.
The test runs are injected (``compute_tests``, see swe.runner) so this module stays import-safe and unit-testable.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import checks
from . import dockerfile as dfile
from . import ids as swe_ids
from .common import append_jsonl, base_env, now, read_json, run, task_name, task_work_dir, template_dir
from .patches import guess_language, is_test_path, parse_diff, protected_globs, split_diff

TEST_EXTS = {"pytest": (".py",), "vitest": (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs"),
             "jest": (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"), "mocha": (".js", ".ts", ".mjs")}

# Build stages in order. kind: "auto" runs unattended; "human" is a hold the person must clear.
BUILD_STAGES: tuple[tuple[str, str], ...] = (
    ("vendor", "auto"),
    ("split", "auto"),
    ("scaffold", "auto"),
    ("compute_ids", "auto"),     # injected (docker: the grading harness at base vs base+gold)
    ("validate_ids", "auto"),
    ("oracle", "auto"),          # injected (docker)
    ("qc", "auto"),              # rv check stages, waivers, media
    ("media", "human"),          # a scripted capture, reviewed and accepted by the person
    ("instruction", "human"),    # human-written, ai_drafts=false
    ("reasoning", "human"),      # the six metadata answers
    ("upload", "auto"),          # connector, approve-gated
    ("submit", "human"),
)


class BuildError(RuntimeError):
    pass


# git ------------------------------------------------------------------------------------------------------------------
def git(args: list[str], cwd: Path, timeout: float = 1800, check: bool = True, env_extra: dict | None = None,
        allow_file: bool = False) -> str:
    """git with no hooks, no system config and, unless the source is a local path we chose, no file:// transport."""
    env = base_env({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", **(env_extra or {})})
    proto = "always" if allow_file else "never"
    p = run(["git", "-c", "core.hooksPath=/dev/null", "-c", f"protocol.file.allow={proto}", *args], cwd=cwd, env=env,
            timeout=timeout, check=False)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed ({p.returncode}): {(p.stderr or p.stdout)[-300:]}")
    return p.stdout


def _is_local(source) -> bool:
    return isinstance(source, Path) or (isinstance(source, str) and not re.match(r"^[a-z]+://|^git@", source)
                                        and Path(source).is_dir())


def fetch_source(source, base: str, head: str, dest: Path, pr: int | None = None) -> Path:
    """A clone holding the base and head commits, in a fresh folder (untrusted content: never executed).
    A remote source fetches only the two commits (and refs/pull/<n>/head, which also covers squash-merged PRs)."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if _is_local(source):
        git(["clone", "--quiet", "--no-checkout", str(source), str(dest)], dest.parent, allow_file=True)
        return dest
    dest.mkdir(parents=True)
    git(["init", "-q"], dest)
    git(["remote", "add", "origin", str(source)], dest)
    refs = [base] + ([f"+refs/pull/{pr}/head:refs/remotes/origin/pr"] if pr else [head])
    git(["fetch", "-q", "origin", *refs], dest, timeout=3600)
    if pr and git(["rev-parse", "refs/remotes/origin/pr"], dest).strip() != head:
        git(["fetch", "-q", "origin", head], dest, timeout=3600)
    return dest


def vendor_from(clone: Path, commit: str, dest: Path) -> int:
    """Writes the tree at commit into an empty dest with no .git, as the platform ships environment/repo/."""
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise RuntimeError(f"{dest} is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
        git(["read-tree", commit], clone, env_extra=env)
        git(["checkout-index", "-a", f"--prefix={dest}/"], clone, timeout=3600, env_extra=env)
    return sum(1 for f in dest.rglob("*") if f.is_file())


def vendor_repo(source, base_commit: str, dest_repo: Path) -> Path:
    """Put the repo at ``base_commit`` into ``dest_repo`` with no .git. ``source`` is a local clone or a clone URL."""
    dest_repo = Path(dest_repo)
    if dest_repo.exists() and any(dest_repo.iterdir()):
        raise RuntimeError(f"{dest_repo} is not empty")
    if _is_local(source) and (Path(source) / ".git").exists():
        vendor_from(Path(source), base_commit, dest_repo)
        return dest_repo
    with tempfile.TemporaryDirectory() as td:
        clone = fetch_source(source, base_commit, base_commit, Path(td) / "clone")
        vendor_from(clone, base_commit, dest_repo)
    return dest_repo


def merge_base(repo: Path, base: str, head: str) -> str:
    return git(["merge-base", base, head], Path(repo)).strip() or base


def split_pr_diff(repo_dir: Path, base: str, head: str) -> dict:
    """Diff base..head and split it into the gold patch, the test patch and dropped changelog entries.
    Returns {gold, test, gold_files, test_files, dropped, notes}; gold/test are unified-diff strings."""
    diff = git(["diff", "--binary", "--no-color", "--no-ext-diff", base, head], Path(repo_dir), timeout=3600)
    sp = split_diff(diff)
    return {"gold": sp.gold_diff, "test": sp.test_diff, "gold_files": [f.path for f in sp.gold],
            "test_files": [f.path for f in sp.tests], "dropped": [f.path for f in sp.dropped], "notes": sp.notes,
            "diff": diff}


def _split_diff_by_file(diff: str) -> list[tuple[str, str]]:
    return [(f.path, f.text) for f in parse_diff(diff)]


# the task folder ------------------------------------------------------------------------------------------------------
def scaffold(out: Path, task: str, template: Path | None = None) -> Path:
    """A fresh task folder from the platform's template, with the task's id in task.toml."""
    template = Path(template) if template else template_dir()
    if not (template / "task.toml").is_file():
        raise BuildError(f"the task template is not installed at {template}; copy the files of a freshly downloaded "
                         f"task there (or set PIPELINE_SWE_TEMPLATE)")
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise BuildError(f"{out} exists and is not empty; pick a new folder")
    shutil.copytree(template, out, dirs_exist_ok=True)
    (out / "environment" / "repo" / "placeholder.md").unlink(missing_ok=True)
    toml = (out / "task.toml").read_text().replace("__ID__", task)
    (out / "task.toml").write_text(toml)
    return out


@dataclass
class ScaffoldSpec:
    base_commit: str
    gold_diff: str
    test_diff: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    test_cmd: str | list
    log_parser: str = "parse_log_pytest"
    repo_language: str = "python"
    description: str = ""
    protected_paths: list[str] = field(default_factory=list)
    before_repo_set_cmd: str = ""


def _config(task_dir: Path, spec: ScaffoldSpec) -> dict:
    cfg_path = Path(task_dir) / "tests" / "config.json"
    cfg = read_json(cfg_path, {}) or {}
    graded = [t.split("::", 1)[0] for t in (*spec.fail_to_pass, *spec.pass_to_pass) if "::" in t]
    protected = spec.protected_paths or protected_globs(
        [*_patch_paths(spec.test_diff), *(p for p in graded if is_test_path(p))])
    cfg.update({"before_repo_set_cmd": spec.before_repo_set_cmd or cfg.get("before_repo_set_cmd", ""),
                "protected_paths": protected, "fail_to_pass": list(spec.fail_to_pass),
                "pass_to_pass": list(spec.pass_to_pass), "test_cmd": spec.test_cmd, "log_parser": spec.log_parser})
    return cfg


def scaffold_configs(task_dir: Path, spec: ScaffoldSpec) -> list[str]:
    """Write the task-content files into a task folder that already holds the realm harness. Never touches
    tests/log_parsers.py, tests/test.sh or any other realm-managed file. Returns the files written."""
    task_dir = Path(task_dir)
    written: list[str] = []

    def _write(rel: str, text: str):
        p = task_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text if (not text or text.endswith("\n")) else text + "\n")
        written.append(rel)

    _write("solution/gold_patch.diff", spec.gold_diff)
    _write("tests/test_patch.diff", spec.test_diff)
    _write("tests/config.json", json.dumps(_config(task_dir, spec), indent=2))
    toml_path = task_dir / "task.toml"
    if toml_path.is_file():
        text = toml_path.read_text()
        text = _set_toml_scalar(text, "base_commit", spec.base_commit)
        if spec.description:
            text = _set_toml_scalar(text, "description", spec.description)
        text = _set_toml_scalar(text, "repo_language", spec.repo_language)
        for key, default in (("category", "bug_fix"), ("subcategory", "logic")):
            if re.search(rf'(?m)^{key}\s*=\s*""', text):
                text = _set_toml_scalar(text, key, default)
        toml_path.write_text(text)
        written.append("task.toml")
    return written


def _patch_paths(diff: str) -> list[str]:
    return [f.path for f in parse_diff(diff)]


def _set_toml_scalar(text: str, key: str, value: str) -> str:
    """Set a ``key = "value"`` line, replacing the first one if present, else appending. Minimal on purpose:
    realm-managed [blocks] are left untouched."""
    esc = value.replace("\\", "\\\\").replace('"', '\\"')
    line = f'{key} = "{esc}"'
    pat = re.compile(rf'(?m)^{re.escape(key)}\s*=.*$')
    if pat.search(text):
        return pat.sub(lambda _m: line, text, count=1)
    return text.rstrip("\n") + "\n" + line + "\n"


def _test_cmd_str(cmd) -> str | None:
    if isinstance(cmd, list):
        return cmd[0] if len(cmd) == 1 and isinstance(cmd[0], str) else None
    return cmd if isinstance(cmd, str) else None


def candidate_test_files(repo: Path, seeds: list[str], runner: str, limit: int = 400) -> list[str]:
    """Repo test files ordered by closeness to the seed files: same folder, then the parent's subfolders, and so on."""
    exts = TEST_EXTS.get(runner, ())
    if not exts:
        return []
    found = []
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in ("node_modules", ".git", "dist", "build", "target", ".venv")]
        for fn in filenames:
            rel = os.path.relpath(os.path.join(dirpath, fn), repo)
            base = os.path.basename(rel)
            if runner == "pytest" and not re.fullmatch(r"test_.*\.py|.*_test\.py", base):
                continue  # __init__.py, helpers and fixtures collect no tests
            if rel.endswith(exts) and is_test_path(rel) and not base.startswith("conftest"):
                found.append(rel)

    def distance(p: str) -> tuple:
        best = 99
        for s in seeds:
            a, b = PurePosixPath(p).parent.parts, PurePosixPath(s).parent.parts
            common = 0
            for x, y in zip(a, b):
                if x != y:
                    break
                common += 1
            best = min(best, (len(a) - common) + (len(b) - common))
        return (best, p)

    return sorted((f for f in found if f not in seeds), key=distance)[:limit]


# the build ------------------------------------------------------------------------------------------------------------
@dataclass
class BuildResult:
    task_dir: str
    done: list[str] = field(default_factory=list)       # auto stages completed
    hold: str | None = None                             # the human stage we stopped at
    problems: list[str] = field(default_factory=list)   # anything that blocks progress
    warnings: list[str] = field(default_factory=list)   # findings a person should read, not blocking
    manifest: dict = field(default_factory=dict)
    rounds: list[dict] = field(default_factory=list)
    engine_calls: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _engine_record(res, step: str) -> dict:
    return {"ts": now(), "step": step, "engine": res.engine, "ok": res.ok, "changed": res.changed,
            "reverted": res.reverted, "seconds": res.seconds, "usage": res.usage, "summary": res.text[:1500],
            "desk_item": res.desk_item.to_dict() if res.desk_item else None}


def _fix_round(engine, task_dir: Path, problem: str, meta: dict, template_df: str | None) -> dict:
    prompt = f"""You are fixing the build of a Harbor task folder (SWE Multimodal) in the current directory.
environment/repo/ is the upstream repository {meta.get('repo', '')} at commit {meta.get('base_commit', '')}, copied
without git history. The image is built from environment/ for linux/amd64 on 1 CPU and 12 GB RAM. Tests run inside it
with NO network, from /app (the repo), with the command(s) in tests/config.json "test_cmd", parsed by the "log_parser"
named there (a function in tests/log_parsers.py). The language is {meta.get('language')}; the test runner is
{meta.get('runner')}.

What failed:
{problem[-6000:]}

Fix it by editing ONLY:
- environment/Dockerfile, inside the block that starts with "{dfile.DEPS_START}" (before the repo is copied in) and,
  if a step needs the repo files, inside the block "{dfile.POST_START}" ... "{dfile.POST_END}" (after the repo setup;
  create that block right after "{dfile.REPO_END}" if it is missing). Anything written under /app by a post-repo step
  must be ignored by the repo's .gitignore.
- tests/config.json: only "test_cmd" and "log_parser".
Never change any "realm" block of the Dockerfile, never copy tests/ or solution/ into the image, never edit
environment/repo/, instruction.md or anything under tests/ except config.json. Install every package the tests need at
build time with exact versions where the repo pins them. Keep test_cmd running whole test files (no '::' node IDs)
and keep the files it runs: {', '.join(meta.get('test_targets', [])[:30])}.
Read the repo's own CI files, package manifests and test configs to decide. When done, reply with one short paragraph
saying what you changed and why."""
    res = engine.edit(task_dir, prompt, ["environment/Dockerfile", "tests/config.json"])
    if template_df is not None:
        bad = dfile.realm_blocks_match(template_df, (task_dir / "environment" / "Dockerfile").read_text())
        if bad:
            raise BuildError(f"the engine changed realm blocks of the Dockerfile: {bad}")
    return _engine_record(res, "fix")


def _describe(ids: dict | None, error: str) -> str:
    if error:
        return f"the tests did not run: {error}"
    return (f"base run: {ids.get('base_total', 0)} parsed tests; gold run: {ids.get('gold_total', 0)} parsed tests; "
            f"F2P found: {len(ids['fail_to_pass'])}; P2P found: {len(ids['pass_to_pass'])}; "
            f"broken by the gold patch: {ids['regressions'][:20]}")


def _timed_ids(task_dir: Path, compute_tests, gold_repeats: int) -> tuple[dict | None, str, float]:
    t0 = time.time()
    try:
        out = swe_ids.compute_ids(task_dir, compute_tests, gold_repeats=gold_repeats)
        return out, "", time.time() - t0
    except Exception as e:  # noqa: BLE001 - a build failure is a finding for the next fix round
        return None, str(e)[-4000:], time.time() - t0


def assemble(task_dir: Path, *, source, base_commit: str, head: str,
             fail_to_pass: list[str] | None = None, pass_to_pass: list[str] | None = None,
             test_cmd: str | list | None = None, description: str = "", log_parser: str | None = None,
             repo_language: str | None = None, compute_tests=None, pr: int | None = None, work_dir: Path | None = None,
             engine=None, fix_rounds: int = 0, gold_repeats: int = 1, min_p2p: int = 0, aim_p2p: int = 0,
             growth_rounds: int = 0, max_test_seconds: float = 900, docstrings: bool = False,
             template: Path | None = None, log: Path | None = None) -> BuildResult:
    """Run the auto build stages in order and stop at the first human hold.

    Vendor -> split -> scaffold the configs -> compute_ids (+ fix rounds, growth, docstrings) -> validate_ids. Oracle
    and QC are left to the caller; this returns at the ``media`` hold with a verified, scaffolded task folder.

    F2P/P2P: pass them in, OR pass ``compute_tests`` -- ``run_tests(apply_gold) -> log or status map`` (docker) --
    and assemble computes them from base and gold runs via ``swe.ids`` and writes them into tests/config.json.
    """
    fail_to_pass = list(fail_to_pass or [])
    pass_to_pass = list(pass_to_pass or [])
    task_dir = Path(task_dir)
    work = Path(work_dir) if work_dir else task_work_dir(task_name(task_dir))
    log = log or work / "build-log.jsonl"
    res = BuildResult(task_dir=str(task_dir))
    meta: dict = {"repo": str(source), "pr": pr}

    def note(event: str, **kw):
        append_jsonl(log, {"ts": now(), "event": event, **kw})

    try:
        clone = fetch_source(source, base_commit, head, work / "src" / "clone", pr)
        base = merge_base(clone, base_commit, head)
        if base != base_commit:
            res.warnings.append(f"base commit is the merge base {base[:12]}, not the PR's base {base_commit[:12]}")
        meta["base_commit"] = base
        files = vendor_from(clone, base, task_dir / "environment" / "repo")
        note("vendored", files=files, commit=base)
        res.done.append("vendor")
    except Exception as e:  # noqa: BLE001
        res.problems.append(f"vendor failed: {e}")
        return res

    try:
        split = split_pr_diff(clone, base, head)
        (work / "upstream.diff").write_text(split.pop("diff"))
        res.warnings.extend(split["notes"])
        res.done.append("split")
    except Exception as e:  # noqa: BLE001
        res.problems.append(f"split failed: {e}")
        return res
    if not split["test_files"]:
        res.problems.append("the PR has no test changes; write hidden tests before this task can be graded")
        return res

    language = repo_language or guess_language(split["gold_files"]) or "python"
    deps, post, info = dfile.defaults(language, task_dir / "environment" / "repo")
    runner_name = info["runner"]
    log_parser = log_parser or info["log_parser"]
    targets = [p for p in split["test_files"] if p.endswith(TEST_EXTS.get(runner_name, ())) or
               runner_name not in TEST_EXTS] or split["test_files"]
    if test_cmd is None:
        test_cmd = dfile.test_cmd(runner_name, targets if runner_name != "cargo" else [])
    meta.update(language=language, runner=runner_name, test_targets=targets)
    df_path = task_dir / "environment" / "Dockerfile"
    template_df = None
    tdf = (Path(template) if template else template_dir()) / "environment" / "Dockerfile"
    if df_path.is_file() and dfile.DEPS_START in df_path.read_text():
        template_df = tdf.read_text() if tdf.is_file() else df_path.read_text()
        if df_path.read_text() == template_df:
            df_path.write_text(dfile.compose(template_df, deps, post))

    spec = ScaffoldSpec(base_commit=base, gold_diff=split["gold"], test_diff=split["test"],
                        fail_to_pass=fail_to_pass, pass_to_pass=pass_to_pass,
                        test_cmd=[test_cmd] if isinstance(test_cmd, str) else test_cmd, log_parser=log_parser,
                        repo_language=language, description=description)
    try:
        scaffold_configs(task_dir, spec)
        res.done.append("scaffold")
    except Exception as e:  # noqa: BLE001
        res.problems.append(f"scaffold failed: {e}")
        return res

    computed = None
    if compute_tests is not None and not fail_to_pass and not pass_to_pass:
        for attempt in range(fix_rounds + 1):
            computed, error, secs = _timed_ids(task_dir, compute_tests, gold_repeats)
            res.rounds.append({"ts": now(), "kind": "tests", "attempt": attempt, "seconds": round(secs, 1),
                               "error": error[-1500:] if error else None,
                               **({k: len(v) for k, v in computed.items() if isinstance(v, list)} if computed else {})})
            if computed and computed["fail_to_pass"] and not computed["regressions"]:
                break
            if engine is None or attempt == fix_rounds:
                break
            try:
                res.engine_calls.append(_fix_round(engine, task_dir, _describe(computed, error), meta, template_df))
            except BuildError as e:
                res.problems.append(str(e))
                return res
            cfg = read_json(task_dir / "tests" / "config.json", {}) or {}
            spec.test_cmd, spec.log_parser = cfg.get("test_cmd") or spec.test_cmd, cfg.get("log_parser") or spec.log_parser
        if not computed or not computed["fail_to_pass"] or computed["regressions"]:
            res.problems.append("compute_ids failed: " + _describe(computed, error if not computed else ""))
            return res

        cmd = _test_cmd_str(spec.test_cmd)
        if growth_rounds and cmd and runner_name in TEST_EXTS:
            cands = candidate_test_files(task_dir / "environment" / "repo", targets, runner_name)
            batch, slowest = 4, secs / (1 + gold_repeats)
            for g in range(growth_rounds):
                if len(computed["pass_to_pass"]) >= aim_p2p or not cands or slowest > max_test_seconds * 0.6:
                    break
                add, cands = cands[:batch], cands[batch:]
                prev_cmd, prev = spec.test_cmd, computed
                spec.test_cmd = [cmd + " " + " ".join(dfile._q(p) for p in add)]
                scaffold_configs(task_dir, spec)
                grown, error, secs = _timed_ids(task_dir, compute_tests, gold_repeats)
                slowest = secs / (1 + gold_repeats)
                kept = bool(grown and set(prev["fail_to_pass"]) <= set(grown["fail_to_pass"])
                            and not grown["regressions"] and slowest <= max_test_seconds)
                res.rounds.append({"ts": now(), "kind": "grow", "added": add, "kept": kept, "seconds": round(secs, 1),
                                   "p2p": len(grown["pass_to_pass"]) if grown else None})
                if kept:
                    computed, cmd = grown, spec.test_cmd[0]
                else:
                    spec.test_cmd, computed = prev_cmd, prev
                    scaffold_configs(task_dir, spec)
                batch *= 2
        try:
            spec.fail_to_pass, spec.pass_to_pass = computed["fail_to_pass"], computed["pass_to_pass"]
            scaffold_configs(task_dir, spec)
            fail_to_pass, pass_to_pass = spec.fail_to_pass, spec.pass_to_pass
            res.done.append("compute_ids")
        except Exception as e:  # noqa: BLE001
            res.problems.append(f"compute_ids failed: {e}")
            return res
        if computed["flaky"]:
            res.warnings.append(f"{len(computed['flaky'])} flaky test(s) left out of F2P/P2P: {computed['flaky'][:5]}")
        if docstrings and engine is not None:
            try:
                add_docstrings(task_dir, engine, work, split["test_files"], computed, compute_tests, gold_repeats, res)
            except Exception as e:  # noqa: BLE001 - documentation is a nicety, never a blocker
                res.warnings.append(f"docstrings step failed: {str(e)[-500:]}")

    if min_p2p and len(pass_to_pass) < min_p2p:
        res.problems.append(f"only {len(pass_to_pass)} pass_to_pass tests (the profile needs at least {min_p2p})")
        return res
    id_problems = checks.grading_id_problems(task_dir)
    if id_problems:
        res.problems.extend(id_problems)
        return res
    res.done.append("validate_ids")
    res.manifest = {"gold_files": split["gold_files"], "test_files": split["test_files"], "dropped": split["dropped"],
                    "f2p": len(fail_to_pass), "p2p": len(pass_to_pass), "base_commit": base,
                    "language": language, "runner": runner_name, "log_parser": spec.log_parser,
                    "test_cmd": spec.test_cmd}
    res.hold = "media"  # next stage is human; oracle/qc run before this in production
    return res


def _test_files_of(ids: list[str], test_paths: list[str]) -> list[str]:
    files = []
    for t in ids:
        head = re.split(r"::| > ", t.split("|")[-1].strip(), 1)[0].strip()
        for p in test_paths:
            if head == p or head.endswith(p) or p.endswith(head):
                files.append(p)
    return sorted(set(files)) or list(test_paths)


def add_docstrings(task_dir: Path, engine, work: Path, test_paths: list[str], computed: dict, compute_tests,
                   gold_repeats: int, res: BuildResult) -> None:
    """Adds a What / How / Why docstring to every F2P test, then proves the F2P/P2P sets did not move."""
    scratch = work / "docstrings"
    if scratch.exists():
        shutil.rmtree(scratch)
    shutil.copytree(task_dir / "environment" / "repo", scratch, symlinks=True)
    env = base_env({"GIT_CONFIG_NOSYSTEM": "1"})
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=dev@localhost", "-c", "user.name=dev", "commit", "-qm", "base"]):
        run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=scratch, env=env, timeout=1800)
    run(["git", "apply", "--index", str(task_dir / "tests" / "test_patch.diff")], cwd=scratch, env=env)
    f2p = computed["fail_to_pass"]
    files = _test_files_of(f2p, test_paths)
    ids = "\n".join(f"- {t}" for t in f2p[:80])
    prompt = f"""The current directory is a repository with new or changed test files. These tests fail before a bug fix
and pass after it (fail_to_pass):
{ids}

For each of these tests, add documentation with three short labelled parts:
  What: the behaviour the test checks, in user-visible terms.
  How: what the test does to check it (inputs and assertions).
  Why: why this behaviour matters / what a regression would look like.
Use a docstring for Python tests and a comment block directly above the test for other languages; for data-driven
test files (fixtures, snapshots) use the format's own comment syntax only if it has one, else leave that file alone.
Edit only these files: {', '.join(files)}. Do not change any assertion, test name, parametrisation, import or test
logic, and do not describe the fix itself or name the source change. Reply with one line per test you documented."""
    er = engine.edit(scratch, prompt, files)
    res.engine_calls.append(_engine_record(er, "docstrings"))
    if not er.ok or not er.changed:
        res.warnings.append("F2P docstrings were not added: " + (er.text[:300] or "no change"))
        return
    run(["git", "add", "--", *test_paths], cwd=scratch, env=env)
    new_patch = run(["git", "diff", "--cached", "--binary", "--no-color", "HEAD", "--", *test_paths], cwd=scratch,
                    env=env).stdout
    patch = task_dir / "tests" / "test_patch.diff"
    old_patch = patch.read_text()
    patch.write_text(new_patch)
    again, error, _ = _timed_ids(task_dir, compute_tests, gold_repeats)
    if not again or again["fail_to_pass"] != f2p or again["pass_to_pass"] != computed["pass_to_pass"]:
        patch.write_text(old_patch)
        res.warnings.append("the docstring edit changed the graded test IDs; kept the test patch without docstrings")


def human_holds(profile) -> list[str]:
    """The stages this profile reserves for a person (from BUILD_STAGES + the profile's action table)."""
    reserved = {s for s, kind in BUILD_STAGES if kind == "human"}
    for cap in ("submit", "claim", "dispute", "message_agent", "run_eval"):
        if getattr(profile, "action", lambda c: "auto")(cap) == "human":
            reserved.add(cap)
    return sorted(reserved)
