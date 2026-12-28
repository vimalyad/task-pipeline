"""G40: every agent step (design, build, repair, revise, rework, QC, scout) and dev/validate.py runs in a bubblewrap sandbox
as the unprivileged user taskbot, through the root helper /usr/local/sbin/pipeline-sbx (source: deploy/sandbox/).

One Run = one scratch folder /srv/pipeline-sbx/runs/<run_id>/:
  w0, w1, ...  writable copies of host folders, bound inside at a chosen path (usually the same path as on the host, so prompts
               and the guide keep their paths); after the step the ones marked sync are copied back (rsync --safe-links, owner
               coder; symlinks that leave the folder, devices and sockets are dropped)
  home/        the step's private HOME (/home/agent): a fresh Claude Code / Codex config, nothing of ~coder
  tmp/         /tmp and /var/tmp
Read-only binds: the reference library, the guide, the template, the inputs the step needs (spec, parent version, evidence
jobs, the parent's human instruction) and the engine binaries. Nothing else of the host is visible: /home is an empty tmpfs,
so ~/.config/evals, ~/.codex, ~/.claude*, ~/pipeline/data (except what is bound), other families and ~/evals/tasks do not
exist inside. The engine credential reaches the sandbox as an environment variable only; it is handed to the helper in a 0600
file (data/run/sbx-secrets/, path on the command line), never through sudo's argv or environment, which sudo logs; egress rules for taskbot
(pipeline-sbx-net) block the host's own services (Postgres, Kafka, Temporal, the API, MCP) and the private network.
"""
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
import uuid
from pathlib import Path

from .config import DATA, HOME, REFLIB, SECRETS, settings
from . import proc

HELPER = "/usr/local/sbin/pipeline-sbx"
RUNS = Path("/srv/pipeline-sbx/runs")
SBX_HOME = "/home/agent"
QC_VENV = DATA / "qc-venv"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".venv")
AGENT_PATH = ":".join(["/opt/sbx/bin", str(HOME / ".npm-global" / "bin"), "/opt/pipeline-tools/node/bin", "/usr/local/bin",
                       "/usr/bin", "/bin"])
SECRETS_DIR = DATA / "run" / "sbx-secrets"      # 0700, owner coder; the helper accepts secrets files only from here


def write_secrets_file(run_id: str, secrets: dict) -> Path:
    """{KEY: value} as JSON in a new 0600 file (O_EXCL, no symlink follow) in the private secrets folder; returns its path."""
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    for old in SECRETS_DIR.glob("*.json"):   # left by a killed worker (the helper deletes each file it reads)
        try:
            if time.time() - old.stat().st_mtime > 6 * 3600:
                old.unlink()
        except OSError:
            pass
    p = SECRETS_DIR / f"{run_id}-{uuid.uuid4().hex[:12]}.json"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({k: str(v) for k, v in secrets.items()}, f)
    return p


CACHE_ENV = {"UV_CACHE_DIR": "/srv/cache/uv", "PIP_CACHE_DIR": "/srv/cache/pip", "XDG_CACHE_HOME": f"{SBX_HOME}/.cache",
             "UV_PYTHON_INSTALL_DIR": str(HOME / ".local" / "share" / "uv" / "python"), "DISABLE_AUTOUPDATER": "1",
             "PYTHONDONTWRITEBYTECODE": "1"}


class SandboxUnavailable(RuntimeError):
    pass


def sbx_settings() -> dict:
    s = settings().get("sandbox", {})
    return {"enabled": bool(s.get("enabled", True)), "validate": bool(s.get("validate", True)),
            "keep_runs": bool(s.get("keep_runs", False))}


def available() -> bool:
    return Path(HELPER).exists() and Path("/usr/bin/bwrap").exists() and RUNS.is_dir()


def required() -> bool:
    """True when steps must run sandboxed. Fails closed: enabled but not installed is an error, never a silent fallback."""
    if not sbx_settings()["enabled"]:
        return False
    if not available():
        raise SandboxUnavailable("the agent sandbox is enabled ([sandbox] enabled) but not installed: run "
                                 "sudo bash ~/pipeline/deploy/sandbox/install.sh")
    return True


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(s or "x"))[:60]


class Run:
    def __init__(self, kind: str, family_id: str | None, label: str = ""):
        self.id = f"{_safe(kind)}-{_safe(family_id)}-{_safe(label) + '-' if label else ''}{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.dir = RUNS / self.id
        self.dir.mkdir(parents=True)
        (self.dir / "home").mkdir()
        (self.dir / "tmp").mkdir()
        self.rw: list[list] = []
        self.ro: list[list] = []
        self.sync_back: list[tuple[int, Path]] = []
        self.kind, self.family_id = kind, family_id
        self.plain = False      # rv_build sessions: neutral home, host name and environment inside the sandbox
        self.nested = False   # the engine starts its own bubblewrap inside (codex): the helper then allows user namespaces

    # ------------------------------------------------------------------ layout
    def add_rw(self, host: Path | None, dst: str | Path, *, copy: bool = True, sync: bool = True, delete: bool = True,
               exclude: tuple | list = (), ignore=None) -> Path:
        idx = len(self.rw)
        local = self.dir / f"w{idx}"
        if host is not None and copy and Path(host).is_dir():
            shutil.copytree(host, local, symlinks=True, ignore=ignore or IGNORE)
        else:
            local.mkdir(parents=True)
        self.rw.append([f"w{idx}", str(dst), {"delete": bool(delete), "exclude": [str(e) for e in exclude]}])
        if sync and host is not None:
            self.sync_back.append((idx, Path(host)))
        return local

    def add_ro(self, src: Path | str, dst: Path | str | None = None):
        if src and Path(src).exists():
            self.ro.append([str(src), str(dst or src)])

    def add_tools(self, python: bool = True):
        """Engine binaries (read only): claude, codex (+ node), uv and the managed Pythons, the QC Python 3.12 venv."""
        if self.plain:
            # an rv session gets only what it uses: opencode, uv and the managed Pythons
            self.add_ro(HOME / ".local" / "bin" / "uv", "/opt/sbx/bin/uv")
            self.add_ro(HOME / ".opencode" / "bin" / "opencode", "/opt/sbx/bin/opencode")
            self.add_ro(HOME / ".local" / "share" / "uv" / "python")
            lb = self.dir / "home" / ".local" / "bin"
            lb.mkdir(parents=True, exist_ok=True)
            try:
                (lb / "uv").symlink_to("/opt/sbx/bin/uv")
            except FileExistsError:
                pass
            return
        claude = Path(os.path.realpath(HOME / ".local" / "bin" / "claude"))
        self.add_ro(claude, "/opt/sbx/bin/claude")
        self.add_ro(HOME / ".local" / "bin" / "uv", "/opt/sbx/bin/uv")
        self.add_ro(HOME / ".opencode" / "bin" / "opencode", "/opt/sbx/bin/opencode")   # rv_build: opencode sessions
        self.add_ro("/opt/pipeline-tools/node")
        self.add_ro(HOME / ".npm-global")
        if python:
            self.add_ro(HOME / ".local" / "share" / "uv" / "python")
            self.add_ro(QC_VENV)
        # the guide's "~/.local/bin/uv" keeps working inside
        lb = self.dir / "home" / ".local" / "bin"
        lb.mkdir(parents=True, exist_ok=True)
        for n in ("uv", "claude"):
            try:
                (lb / n).symlink_to(f"/opt/sbx/bin/{n}")
            except FileExistsError:
                pass

    def add_library(self):
        self.add_ro(REFLIB)

    def setup_claude(self):
        (self.dir / "home" / ".claude").mkdir(exist_ok=True)
        (self.dir / "home" / ".claude.json").write_text(json.dumps(
            {"hasCompletedOnboarding": True, "bypassPermissionsModeAccepted": True, "autoUpdates": False}))

    def setup_opencode(self):
        """rv_build: a minimal opencode config in the sandbox home. The bubblewrap sandbox is the boundary, so the session may
        edit, run commands and read the read-only inputs outside its folder (guide, spec, reference library) without prompts."""
        d = self.dir / "home" / ".config" / "opencode"
        d.mkdir(parents=True, exist_ok=True)
        # opencode installs its plugin packages into both config folders at start-up, in-process; on a fresh home that takes
        # about four minutes at full CPU and stalls the session meanwhile. Seed both from the host's finished installs.
        for src, dst in ((HOME / ".config" / "opencode", d), (HOME / ".opencode", self.dir / "home" / ".opencode")):
            dst.mkdir(parents=True, exist_ok=True)
            for name in ("node_modules", "package.json", "package-lock.json", ".gitignore"):
                p = src / name
                if p.is_dir():
                    shutil.copytree(p, dst / name, symlinks=True, dirs_exist_ok=True)
                elif p.is_file():
                    shutil.copy2(p, dst / name)
        (d / "opencode.json").write_text(json.dumps({
            "$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled",
            "permission": {"edit": "allow", "bash": "allow", "webfetch": "allow", "external_directory": "allow"}}))

    def setup_codex(self) -> str:
        """A minimal Codex config in the sandbox home: the BetterRate provider (name, base_url, wire_api, env_key) from the
        host config, no other settings and no key (the key is the env_key variable). Returns the env_key name."""
        self.nested = True
        provider, table = "betterrate", {}
        try:
            host = tomllib.loads((HOME / ".codex" / "config.toml").read_text())
            provider = str(host.get("model_provider") or provider)
            table = dict((host.get("model_providers") or {}).get(provider) or {})
        except Exception:
            pass
        env_key = str(table.get("env_key") or "OPENAI_API_KEY")
        base = SECRETS.get("OPENAI_BASE_URL") or str(table.get("base_url") or "")
        lines = [f'model_provider = "{provider}"', "", f"[model_providers.{provider}]",
                 f'name = {json.dumps(str(table.get("name") or provider))}', f"base_url = {json.dumps(base)}",
                 f"env_key = {json.dumps(env_key)}"]
        if table.get("wire_api"):
            lines.append(f"wire_api = {json.dumps(str(table['wire_api']))}")
        d = self.dir / "home" / ".codex"
        d.mkdir(exist_ok=True)
        (d / "config.toml").write_text("\n".join(lines) + "\n")
        return env_key

    # ------------------------------------------------------------------ run
    async def run(self, argv: list[str], *, cwd: str, out_path: Path, timeout_s: float, kind: str, family_id: str | None,
                  env: dict | None = None, secrets: dict | None = None, net: bool = True, path: str | None = None,
                  open_mode: str = "wb", job: str | None = None) -> tuple[int, bool]:
        if self.plain:
            path = path or "/opt/sbx/bin:/usr/local/bin:/usr/bin:/bin"
            env = {**{k: v.replace(SBX_HOME, "/home/dev") for k, v in CACHE_ENV.items()}, **(env or {})}
        else:
            env = {**CACHE_ENV, **(env or {})}
        spec = {"argv": [str(a) for a in argv], "cwd": str(cwd), "rw": self.rw, "ro": self.ro, "net": bool(net),
                "nested": bool(self.nested),
                "path": path or AGENT_PATH, "env": env, "plain": bool(self.plain),
                "env_from_caller": sorted((secrets or {}).keys())}
        (self.dir / "spec.json").write_text(json.dumps(spec, indent=1))
        # Secrets never go into sudo's argv or environment (sudo logs --preserve-env values to the journal and auth.log):
        # they are written to a 0600 file owned by coder in a private 0700 folder, and only its PATH is passed. The helper
        # (root) reads it, deletes it, and exports the values inside the sandbox for taskbot only.
        caller = {"PATH": "/usr/bin:/bin"}
        cmd = ["sudo", "-n", HELPER, "exec", self.id]
        sfile = write_secrets_file(self.id, secrets) if secrets else None
        if sfile:
            cmd += ["--secrets-file", str(sfile)]
        try:
            return await proc.run_logged(cmd, cwd=self.dir, env=caller, out_path=out_path, timeout_s=timeout_s, kind=kind,
                                         family_id=family_id, job=job, open_mode=open_mode, priv=True)
        finally:
            if sfile:
                try:
                    sfile.unlink()          # normally the helper already deleted it
                except FileNotFoundError:
                    pass

    def sync(self) -> list[str]:
        """Copy the writable folders marked sync back to their host folders. Returns error strings (empty when all worked)."""
        errs = []
        for idx, host in self.sync_back:
            r = subprocess.run(["sudo", "-n", HELPER, "sync", self.id, str(idx), str(host)], capture_output=True, text=True)
            if r.returncode != 0:
                errs.append(f"sync w{idx} -> {host}: rc {r.returncode} {r.stderr[-500:]}")
        return errs

    def local(self, idx: int) -> Path:
        return self.dir / f"w{idx}"

    def cleanup(self):
        if sbx_settings()["keep_runs"]:
            return
        subprocess.run(["sudo", "-n", HELPER, "cleanup", self.id], capture_output=True)


def sweep_runs(max_age_h: float = 24.0) -> int:
    """Delete run folders older than max_age_h (left by a killed worker)."""
    n = 0
    if not RUNS.is_dir():
        return 0
    for d in RUNS.iterdir():
        try:
            if time.time() - d.stat().st_mtime > max_age_h * 3600:
                subprocess.run(["sudo", "-n", HELPER, "cleanup", d.name], capture_output=True)
                n += 1
        except Exception:
            pass
    return n
