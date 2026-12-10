"""`pipeline helix build <pr-url> --out <dir>`: a Helix SWE Multimodal task folder from a merged upstream PR.

Steps: PR metadata -> clone into a fresh folder -> base commit = merge-base of the PR's base and head -> scaffold from
the Helix template -> vendor the repo at the base commit without history -> split the PR diff -> Dockerfile and
config.json -> base and gold runs in Docker -> exact F2P/P2P from the parsed logs -> grow P2P -> F2P docstrings.

Model-driven steps (deps and test-command fixes, docstrings) go through an authoring engine. Human-only files
(instruction.md, the Reasoning answers, the media) are never written here: instruction.md keeps the template text.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import dockerfile as dfile
from .common import (PIPELINE_ROOT, PROFILE_ID, append_jsonl, base_env, now, read_json, run, safe_slug, task_work_dir,
                     write_json)
from .engines import AuthoringEngine, EngineResult
from .github import GitHub, parse_pr_url
from .patches import guess_language, is_test_path, protected_globs, split_pr_diff
from .testrun import build_image, image_git_clean, run_harness, split_ids

TEMPLATE_DIR = PIPELINE_ROOT / "profiles" / PROFILE_ID / "template"
TEST_EXTS = {"pytest": (".py",), "vitest": (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs"),
             "jest": (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"), "mocha": (".js", ".ts", ".mjs")}


@dataclass
class BuildState:
    task: str
    pr_url: str
    owner: str = ""
    repo: str = ""
    pr: int = 0
    title: str = ""
    base_commit: str = ""
    head_commit: str = ""
    merge_commit: str = ""
    language: str = ""
    runner: str = ""
    log_parser: str = ""
    test_targets: list[str] = field(default_factory=list)
    test_cmd: str | list = ""
    split_notes: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    fail_to_pass: list[str] = field(default_factory=list)
    pass_to_pass: list[str] = field(default_factory=list)
    flaky: list[str] = field(default_factory=list)
    image: dict = field(default_factory=dict)
    rounds: list[dict] = field(default_factory=list)
    engine_calls: list[dict] = field(default_factory=list)
    leaks: list[str] = field(default_factory=list)
    status: str = "started"
    problems: list[str] = field(default_factory=list)
    started_at: str = field(default_factory=now)
    finished_at: str = ""


class BuildError(RuntimeError):
    pass


def git(args: list[str], cwd: Path, timeout: float = 1800, check: bool = True, env_extra: dict | None = None) -> str:
    env = base_env({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", **(env_extra or {})})
    return run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never", *args], cwd=cwd, env=env,
               timeout=timeout, check=check).stdout


def fetch_pr(work: Path, owner: str, repo: str, pr: int, base_sha: str, head_sha: str) -> Path:
    """A clone of the base and PR head commits in a fresh empty folder (untrusted content: never executed)."""
    clone = work / "clone"
    if clone.exists():
        shutil.rmtree(clone)
    clone.mkdir(parents=True)
    git(["init", "-q"], clone)
    git(["remote", "add", "origin", f"https://github.com/{owner}/{repo}.git"], clone)
    git(["fetch", "-q", "origin", base_sha, f"+refs/pull/{pr}/head:refs/remotes/origin/pr"], clone, timeout=3600)
    have = git(["rev-parse", "refs/remotes/origin/pr"], clone).strip()
    if have != head_sha:
        git(["fetch", "-q", "origin", head_sha], clone, timeout=3600)
    return clone


def vendor(clone: Path, commit: str, dest: Path) -> int:
    """Writes the tree at commit into dest with no .git, as Helix ships environment/repo/."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    idx = clone / ".git" / "vendor-index"
    env = {"GIT_INDEX_FILE": str(idx)}
    git(["read-tree", commit], clone, env_extra=env)
    git(["checkout-index", "-a", f"--prefix={dest}/"], clone, timeout=3600, env_extra=env)
    idx.unlink(missing_ok=True)
    return sum(1 for _ in dest.rglob("*") if _.is_file())


def scaffold(out: Path, task: str, st: BuildState, template: Path = TEMPLATE_DIR) -> None:
    if out.exists() and any(out.iterdir()):
        raise BuildError(f"{out} exists and is not empty; pick a new --out")
    shutil.copytree(template, out, dirs_exist_ok=True)
    (out / "environment" / "repo" / "placeholder.md").unlink(missing_ok=True)
    toml = (out / "task.toml").read_text()
    toml = toml.replace("__ID__", task)
    toml = re.sub(r'(?m)^base_commit = ""', f'base_commit = "{st.base_commit}"', toml)
    toml = re.sub(r'(?m)^repo_language = "python"', f'repo_language = "{st.language or "python"}"', toml)
    toml = re.sub(r'(?m)^category = ""', 'category = "bug_fix"', toml)
    toml = re.sub(r'(?m)^subcategory = ""', 'subcategory = "logic"', toml)
    (out / "task.toml").write_text(toml)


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
            if rel.endswith(exts) and is_test_path(rel) and not os.path.basename(rel).startswith("conftest"):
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


def _config(st: BuildState, test_paths: list[str], f2p=(), p2p=()) -> dict:
    tmpl = json.loads((TEMPLATE_DIR / "tests" / "config.json").read_text())
    graded = [test.split("::", 1)[0] for test in (*f2p, *p2p) if "::" in test]
    tmpl.update({"protected_paths": protected_globs([*test_paths, *(p for p in graded if is_test_path(p))]), "fail_to_pass": list(f2p), "pass_to_pass": list(p2p),
                 "test_cmd": st.test_cmd if isinstance(st.test_cmd, list) else [st.test_cmd],
                 "log_parser": st.log_parser})
    return tmpl


def _engine_round(engine: AuthoringEngine, out: Path, st: BuildState, problem: str, log: Path) -> EngineResult:
    template_df = (TEMPLATE_DIR / "environment" / "Dockerfile").read_text()
    prompt = f"""You are fixing the build of a Harbor task folder (Helix SWE Multimodal) in the current directory.
environment/repo/ is the upstream repository {st.owner}/{st.repo} at commit {st.base_commit}, copied without git history.
The image is built from environment/ for linux/amd64 on 1 CPU and 12 GB RAM. Tests run inside it with NO network, from
/app (the repo), with the command(s) in tests/config.json "test_cmd", parsed by the "log_parser" named there (a function
in tests/log_parsers.py). The language is {st.language}; the test runner is {st.runner}.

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
and keep the files it runs: {', '.join(st.test_targets[:30])}.
Read the repo's own CI files, package manifests and test configs to decide. When done, reply with one short paragraph
saying what you changed and why."""
    res = engine.edit(out, prompt, ["environment/Dockerfile", "tests/config.json"])
    st.engine_calls.append({"ts": now(), "step": "fix", "engine": res.engine, "ok": res.ok, "changed": res.changed,
                            "reverted": res.reverted, "seconds": res.seconds, "usage": res.usage,
                            "summary": res.text[:1500], "desk_item": res.desk_item.to_dict() if res.desk_item else None})
    append_jsonl(log, {"ts": now(), "event": "engine", "step": "fix", "ok": res.ok, "changed": res.changed})
    df = (out / "environment" / "Dockerfile").read_text()
    bad = dfile.realm_blocks_match(template_df, df)
    if bad:
        raise BuildError(f"the engine changed realm blocks of the Dockerfile: {bad}")
    cfg = read_json(out / "tests" / "config.json", {})
    if cfg.get("test_cmd"):
        st.test_cmd = cfg["test_cmd"] if isinstance(cfg["test_cmd"], list) and len(cfg["test_cmd"]) > 1 else (
            cfg["test_cmd"][0] if isinstance(cfg["test_cmd"], list) else cfg["test_cmd"])
    if cfg.get("log_parser"):
        st.log_parser = cfg["log_parser"]
    return res


def _run_pair(out: Path, st: BuildState, image: str, gold_patch: str, test_paths: list[str], work: Path,
              gold_repeats: int, tag: str) -> tuple[dict, list]:
    cfg = _config(st, test_paths)
    runs_dir = work / "runs" / tag
    base = run_harness(out, image, "", cfg, runs_dir, "base")
    golds = [run_harness(out, image, gold_patch, cfg, runs_dir, f"gold{i + 1}") for i in range(gold_repeats)]
    ids = split_ids(base, golds)
    info = {"tag": tag, "test_cmd": st.test_cmd, "base_seconds": base.seconds, "gold_seconds": [g.seconds for g in golds],
            "base_tests": len(base.statuses), "gold_tests": [len(g.statuses) for g in golds],
            "f2p": len(ids["fail_to_pass"]), "p2p": len(ids["pass_to_pass"]), "flaky": ids["flaky"][:50],
            "broken_by_gold": ids["broken_by_gold"][:50],
            "errors": [x.error for x in [base, *golds] if x.error]}
    return {**ids, "info": info, "base": base, "golds": golds}, [base, *golds]


def _problem_text(res: dict) -> str:
    base, golds = res["base"], res["golds"]
    parts = [f"base run: {len(base.statuses)} parsed tests, error={base.error!r}",
             f"gold run: {len(golds[0].statuses)} parsed tests, error={golds[0].error!r}",
             f"F2P found: {len(res['fail_to_pass'])}, P2P found: {len(res['pass_to_pass'])}"]
    for hr in (golds[0], base):
        for name in ("test-cmd-stdout.txt", "test-cmd-stderr.txt"):
            p = Path(hr.out_dir) / "logs" / "verifier" / name
            if p.exists():
                parts.append(f"--- {hr.label} {name} (tail) ---\n" + p.read_text(errors="replace")[-2500:])
        p = Path(hr.out_dir) / "logs" / "harness.out"
        if p.exists():
            parts.append(f"--- {hr.label} harness output (tail) ---\n" + p.read_text(errors="replace")[-1500:])
    return "\n".join(parts)


def build(pr_url: str, out: Path, engine: AuthoringEngine, *, task: str | None = None, gh: GitHub | None = None,
          aim_p2p: int = 100, min_p2p: int = 15, max_test_seconds: float = 900, gold_repeats: int = 2,
          fix_rounds: int = 4, growth_rounds: int = 4, docstrings: bool = True) -> BuildState:
    parsed = parse_pr_url(pr_url)
    if not parsed:
        raise BuildError(f"not a GitHub pull request URL: {pr_url}")
    owner, repo, num = parsed
    task = task or safe_slug(f"{repo}-pr{num}", 60)
    out = Path(out).expanduser().resolve()
    work = task_work_dir(task)
    work.mkdir(parents=True, exist_ok=True)
    log = work / "build-log.jsonl"
    st = BuildState(task=task, pr_url=pr_url, owner=owner, repo=repo, pr=num)
    state_file = work / "build.json"

    def save(status: str | None = None):
        if status:
            st.status = status
        write_json(state_file, st.__dict__)

    gh = gh or GitHub()
    pr = gh.pull(owner, repo, num)
    if not pr:
        raise BuildError(f"no metadata for {pr_url} (GitHub rate limit or not found)")
    if not pr.get("merged"):
        raise BuildError(f"{pr_url} is not merged")
    st.title, st.merge_commit = str(pr.get("title") or ""), str(pr.get("merge_commit_sha") or "")
    base_sha, st.head_commit = pr["base"]["sha"], pr["head"]["sha"]
    append_jsonl(log, {"ts": now(), "event": "start", "pr": pr_url, "out": str(out)})

    clone = fetch_pr(work / "src", owner, repo, num, base_sha, st.head_commit)
    st.base_commit = git(["merge-base", base_sha, st.head_commit], clone).strip()
    diff = git(["diff", "--binary", "--no-color", "--no-ext-diff", st.base_commit, st.head_commit], clone, timeout=3600)
    (work / "upstream.diff").write_text(diff)
    sp = split_pr_diff(diff)
    st.split_notes, st.dropped = sp.notes, [f.path for f in sp.dropped]
    st.language = guess_language([f.path for f in sp.gold]) or str((pr["base"].get("repo") or {}).get("language") or "").lower()
    save("cloned")

    scaffold(out, task, st)
    files = vendor(clone, st.base_commit, out / "environment" / "repo")
    append_jsonl(log, {"ts": now(), "event": "vendored", "files": files, "commit": st.base_commit})
    (out / "solution" / "gold_patch.diff").write_text(sp.gold_diff)
    (out / "tests" / "test_patch.diff").write_text(sp.test_diff)
    test_paths = [f.path for f in sp.tests]
    if not test_paths:
        st.problems.append("the PR has no test changes; write hidden tests before this task can be graded")
        save("needs-tests")
        return st

    deps, post, info = dfile.defaults(st.language, out / "environment" / "repo")
    st.runner, st.log_parser = info["runner"], info["log_parser"]
    template_df = (TEMPLATE_DIR / "environment" / "Dockerfile").read_text()
    (out / "environment" / "Dockerfile").write_text(dfile.compose(template_df, deps, post))
    runnable = [p for p in test_paths if p.endswith(TEST_EXTS.get(st.runner, ())) or st.runner not in TEST_EXTS]
    st.test_targets = runnable or test_paths
    st.test_cmd = dfile.test_cmd(st.runner, st.test_targets if st.runner not in ("cargo",) else [])
    (out / "tests" / "config.json").write_text(json.dumps(_config(st, test_paths), indent=2) + "\n")
    save("scaffolded")

    gold = sp.gold_diff
    result = None
    for attempt in range(fix_rounds + 1):
        try:
            st.image = build_image(out, work / "logs")
        except Exception as e:
            st.rounds.append({"ts": now(), "kind": "build", "ok": False, "error": str(e)[-3000:]})
            save()
            if attempt == fix_rounds:
                raise BuildError(f"the image does not build: {str(e)[-1500:]}") from None
            _engine_round(engine, out, st, f"docker build failed:\n{e}", log)
            continue
        st.leaks = image_git_clean(st.image["tag"])
        result, _ = _run_pair(out, st, st.image["tag"], gold, test_paths, work, gold_repeats, f"fix{attempt}")
        st.rounds.append({"ts": now(), "kind": "tests", **result["info"]})
        save()
        if result["fail_to_pass"] and not result["broken_by_gold"]:
            break
        if attempt == fix_rounds:
            break
        _engine_round(engine, out, st, _problem_text(result), log)
    if not result or not result["fail_to_pass"]:
        st.problems.append("no fail_to_pass test found: the tests do not tell base from gold")
        save("failed")
        return st

    # grow the graded set until P2P reaches the aim, the runtime budget, or the candidates run out
    if st.runner in TEST_EXTS:
        cands = candidate_test_files(out / "environment" / "repo", st.test_targets, st.runner)
        batch = 4
        for g in range(growth_rounds):
            if len(result["pass_to_pass"]) >= aim_p2p or not cands:
                break
            slowest = max([result["info"]["base_seconds"], *result["info"]["gold_seconds"]])
            if slowest > max_test_seconds * 0.6:
                break
            add, cands = cands[:batch], cands[batch:]
            prev_targets, prev_cmd, prev = list(st.test_targets), st.test_cmd, result
            st.test_targets = st.test_targets + add
            if not isinstance(prev_cmd, str):
                st.test_targets = prev_targets
                break
            st.test_cmd = prev_cmd + " " + " ".join(dfile._q(path) for path in add)
            result, _ = _run_pair(out, st, st.image["tag"], gold, test_paths, work, gold_repeats, f"grow{g}")
            st.rounds.append({"ts": now(), "kind": "grow", "added": add, **result["info"]})
            ok = (set(prev["fail_to_pass"]) <= set(result["fail_to_pass"]) and not result["broken_by_gold"]
                  and max([result["info"]["base_seconds"], *result["info"]["gold_seconds"]]) <= max_test_seconds)
            if not ok:
                st.test_targets, st.test_cmd, result = prev_targets, prev_cmd, prev
                st.rounds[-1]["kept"] = False
            batch *= 2
            save()
    if len(result["pass_to_pass"]) < min_p2p:
        st.problems.append(f"only {len(result['pass_to_pass'])} pass_to_pass tests (Helix needs at least {min_p2p})")

    st.fail_to_pass, st.pass_to_pass, st.flaky = result["fail_to_pass"], result["pass_to_pass"], result["flaky"]
    (out / "tests" / "config.json").write_text(json.dumps(_config(st, test_paths, st.fail_to_pass, st.pass_to_pass),
                                                          indent=2) + "\n")
    save("graded")

    if docstrings:
        try:
            add_docstrings(out, st, engine, work, test_paths, gold, gold_repeats, log)
        except Exception as e:
            st.problems.append(f"docstrings step failed: {str(e)[-800:]}")
    st.finished_at = now()
    save("built" if not st.problems else "built-with-problems")
    return st


def _test_files_of(ids: list[str], test_paths: list[str]) -> list[str]:
    files = []
    for t in ids:
        head = re.split(r"::| > ", t.split("|")[-1].strip(), 1)[0].strip()
        for p in test_paths:
            if head == p or head.endswith(p) or p.endswith(head):
                files.append(p)
    return sorted(set(files)) or list(test_paths)


def add_docstrings(out: Path, st: BuildState, engine: AuthoringEngine, work: Path, test_paths: list[str], gold: str,
                   gold_repeats: int, log: Path) -> None:
    """Adds a What / How / Why docstring to every F2P test, then proves the F2P/P2P sets did not move."""
    scratch = work / "docstrings"
    if scratch.exists():
        shutil.rmtree(scratch)
    shutil.copytree(out / "environment" / "repo", scratch, symlinks=True)
    env = base_env({"GIT_CONFIG_NOSYSTEM": "1"})
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=dev@localhost", "-c", "user.name=dev", "commit", "-qm", "base"]):
        run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=scratch, env=env, timeout=1800)
    run(["git", "apply", "--index", str(out / "tests" / "test_patch.diff")], cwd=scratch, env=env)
    files = _test_files_of(st.fail_to_pass, test_paths)
    ids = "\n".join(f"- {t}" for t in st.fail_to_pass[:80])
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
    res = engine.edit(scratch, prompt, files)
    st.engine_calls.append({"ts": now(), "step": "docstrings", "engine": res.engine, "ok": res.ok, "changed": res.changed,
                            "reverted": res.reverted, "seconds": res.seconds, "usage": res.usage,
                            "summary": res.text[:1500], "desk_item": res.desk_item.to_dict() if res.desk_item else None})
    if not res.ok or not res.changed:
        st.problems.append("F2P docstrings were not added: " + (res.text[:300] or "no change"))
        return
    run(["git", "add", "--", *test_paths], cwd=scratch, env=env)
    new_patch = run(["git", "diff", "--cached", "--binary", "--no-color", "HEAD", "--", *test_paths], cwd=scratch,
                    env=env).stdout
    old_patch = (out / "tests" / "test_patch.diff").read_text()
    (out / "tests" / "test_patch.diff").write_text(new_patch)
    result, _ = _run_pair(out, st, st.image["tag"], gold, test_paths, work, gold_repeats, "docstrings")
    st.rounds.append({"ts": now(), "kind": "docstrings", **result["info"]})
    if result["fail_to_pass"] != st.fail_to_pass or result["pass_to_pass"] != st.pass_to_pass:
        (out / "tests" / "test_patch.diff").write_text(old_patch)
        st.problems.append("docstring edit changed the graded test IDs; kept the test patch without docstrings")
    append_jsonl(log, {"ts": now(), "event": "docstrings", "changed": res.changed})
