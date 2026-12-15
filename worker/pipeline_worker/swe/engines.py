"""Authoring engines: how the build gets a model to edit files (dependency and test-command fixes, docstrings).

plain         Claude Code in print mode through the control-usage gateway. Pipeline work only (deps, fixes,
              docstrings): the gateway env is built for that one command, with its own CLAUDE_CONFIG_DIR.
helix-author  `helix task author --harness claude --prompt`, a session recorded on Helix under the account. It goes
              through platforms.call() with the profile's action modes, so without a person's approval it returns
              an approve:author desk item and runs nothing.

Both report which files changed; anything outside the allowed globs is restored, or refused when it cannot be.
"""
from __future__ import annotations

import fnmatch
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Protocol

from ..platforms.contracts import Capability, call
from ..platforms.results import DeskItem
from .common import GATEWAY_ENV, LOCAL_BIN, base_env, data_dir, read_env_file
PLAIN_TOOLS = "Read,Edit,Write,Glob,Grep"
PLAIN_BLOCKED = "Bash,WebFetch,WebSearch,Task,NotebookEdit"
SNAPSHOT_SKIP = ("environment/repo/", "node_modules/", ".git/")


@dataclass
class EngineResult:
    engine: str
    ok: bool
    text: str = ""
    changed: list[str] = field(default_factory=list)
    reverted: list[str] = field(default_factory=list)
    desk_item: DeskItem | None = None
    usage: dict = field(default_factory=dict)
    seconds: float = 0.0


class AuthoringEngine(Protocol):
    name: str

    def edit(self, workdir: Path, prompt: str, allowed: list[str], *, max_turns: int = 30) -> EngineResult: ...


def gateway_env(config_dir: Path | None = None, env_file: Path = GATEWAY_ENV) -> dict[str, str]:
    """The env for one gateway-backed Claude Code command. Never exported globally; values are not logged."""
    config_dir = Path(config_dir) if config_dir else data_dir() / "claude-gateway"
    g = read_env_file(env_file)
    if not g.get("GATEWAY_ANTHROPIC_BASE_URL") or not g.get("GATEWAY_TOKEN"):
        raise RuntimeError(f"gateway sign-in missing in {env_file}")
    config_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(config_dir, 0o700)
    return base_env({"ANTHROPIC_BASE_URL": g["GATEWAY_ANTHROPIC_BASE_URL"], "ANTHROPIC_AUTH_TOKEN": g["GATEWAY_TOKEN"],
                     "CLAUDE_CONFIG_DIR": str(config_dir), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                     "DISABLE_AUTOUPDATER": "1"})


def snapshot(root: Path, include_repo: bool = False) -> dict[str, tuple[int, int]]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        if ".git" in dirnames:
            dirnames.remove(".git")
        if "node_modules" in dirnames:
            dirnames.remove("node_modules")
        if not include_repo and rel_dir.startswith("environment/repo/"):
            dirnames[:] = []
            continue
        for fn in filenames:
            st = os.lstat(os.path.join(dirpath, fn))
            out[rel_dir + fn] = (st.st_size, st.st_mtime_ns)
    return out


def changed_files(before: Mapping, after: Mapping) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def allowed_path(path: str, allowed: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, g) for g in allowed)


class _Backup:
    """Copies of the small files an engine might touch, so a change outside the allowed globs can be undone."""

    def __init__(self, root: Path, files: list[str]):
        self.root = root
        self.copies: dict[str, bytes | None] = {}
        for rel in files:
            p = root / rel
            self.copies[rel] = p.read_bytes() if p.is_file() else None

    def restore(self, rel: str) -> bool:
        if rel not in self.copies:
            p = self.root / rel
            if p.is_file():
                p.unlink()
                return True
            return False
        data = self.copies[rel]
        p = self.root / rel
        if data is None:
            if p.exists():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return True


def _guarded(workdir: Path, allowed: list[str], fn: Callable[[], EngineResult]) -> EngineResult:
    before = snapshot(workdir)
    backup = _Backup(workdir, list(before))
    t0 = time.time()
    res = fn()
    res.seconds = round(time.time() - t0, 1)
    if res.desk_item is not None:
        return res
    for rel in changed_files(before, snapshot(workdir)):
        if allowed_path(rel, allowed):
            res.changed.append(rel)
        elif backup.restore(rel):
            res.reverted.append(rel)
    return res


class PlainEngine:
    """Claude Code (`claude -p`) through the gateway, with file tools only (no shell, no web)."""

    name = "plain"

    def __init__(self, model: str = "claude-opus-5-5", claude: Path = LOCAL_BIN / "claude",
                 env_factory: Callable[[], dict] = gateway_env, runner=None, timeout: float = 1800):
        self.model, self.claude, self.env_factory, self.timeout = model, claude, env_factory, timeout
        self.runner = runner

    def edit(self, workdir: Path, prompt: str, allowed: list[str], *, max_turns: int = 30) -> EngineResult:
        def go() -> EngineResult:
            argv = [str(self.claude), "-p", prompt, "--output-format", "json", "--model", self.model,
                    "--permission-mode", "acceptEdits", "--allowedTools", PLAIN_TOOLS, "--disallowedTools", PLAIN_BLOCKED,
                    "--max-turns", str(max_turns)]
            if self.runner is not None:
                p = self.runner(argv, workdir)
            else:
                import subprocess
                p = subprocess.run(argv, cwd=workdir, env=self.env_factory(), capture_output=True, text=True,
                                   timeout=self.timeout)
            text, usage, ok = (p.stdout or "")[-4000:], {}, p.returncode == 0
            try:
                j = json.loads(p.stdout)
                text = str(j.get("result") or "")
                usage = {"usage": j.get("usage") or {}, "cost_usd": j.get("total_cost_usd"),
                         "turns": j.get("num_turns"), "model_usage": j.get("modelUsage") or {}}
                ok = ok and not j.get("is_error")
            except (ValueError, TypeError, AttributeError):
                if not ok:
                    text = (p.stderr or p.stdout or "")[-2000:]
            return EngineResult(self.name, ok, text=text, usage=usage)

        return _guarded(Path(workdir), allowed, go)


class HelixAuthorEngine:
    """A recorded `helix task author --harness claude --prompt` turn, gated by the profile's `author` action mode.
    The connector signs the session in with its own author_env at run time; nothing secret passes through call()."""

    name = "helix-author"

    def __init__(self, connector, actions: Mapping[str, str], approved: bool = False):
        self.connector, self.actions, self.approved = connector, dict(actions), approved

    def edit(self, workdir: Path, prompt: str, allowed: list[str], *, max_turns: int = 30) -> EngineResult:
        workdir = Path(workdir)
        evidence = f"recorded author session on Helix under the account; prompt: {prompt[:300]}"
        if not any(workdir.glob(".helix*")):
            evidence = "not a Helix task folder (no .helix* state): " + evidence

        def go() -> EngineResult:
            out = call(self.connector, Capability.AUTHOR, workdir, prompt, actions=self.actions, approved=self.approved,
                       target=str(workdir), evidence=evidence)
            if not out.done:
                return EngineResult(self.name, False, text=out.desk_item.evidence, desk_item=out.desk_item)
            return EngineResult(self.name, True, text=json.dumps(out.value)[:4000])

        return _guarded(workdir, allowed, go)


def make_engine(name: str, **kw) -> AuthoringEngine:
    if name == "plain":
        return PlainEngine(**{k: v for k, v in kw.items() if k in ("model", "runner", "env_factory", "timeout")})
    if name == "helix-author":
        return HelixAuthorEngine(kw["connector"], kw["actions"], approved=kw.get("approved", False))
    raise ValueError(f"unknown authoring engine {name!r} (plain, helix-author)")


def copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, symlinks=True)
