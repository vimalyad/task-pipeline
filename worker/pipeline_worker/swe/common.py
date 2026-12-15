"""Paths, logging, redaction and process helpers shared by the swe package."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping

HOME = Path.home()
PIPELINE_ROOT = Path(__file__).resolve().parents[3]
PROFILE_ID = "helix-swe-multimodal"
WORK_ROOT = HOME / "helix-work"
# caches, ledgers and logs: the live release's data dir unless PIPELINE_SWE_DATA points elsewhere (a worktree run)
DEFAULT_DATA = HOME / "pipeline" / "data" / "helix"
GATEWAY_ENV = HOME / ".config" / "evals" / "gateway.env"
BEDROCK_ENV = HOME / ".config" / "publisher" / "bedrock.env"
EVALS_ENV = HOME / ".config" / "evals" / "env"
LOCAL_BIN = HOME / ".local" / "bin"
STUDY_LABEL = "Study draft, not for submission"

# variables that would send model traffic somewhere other than where we chose; never inherited by a model run
ROUTING_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL",
                "OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "AWS_BEARER_TOKEN_BEDROCK", "GATEWAY_TOKEN",
                "GATEWAY_ANTHROPIC_BASE_URL", "GATEWAY_OPENAI_BASE_URL", "GATEWAY_PORTAL_URL", "HTTPS_PROXY",
                "HTTP_PROXY", "ALL_PROXY")

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_TOKEN = re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|ABSK[A-Za-z0-9+/=]{20,}|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-.]+)")


DEFAULT_TEMPLATE = "~/helix-work/_template"


def data_dir() -> Path:
    return Path(os.environ.get("PIPELINE_SWE_DATA") or DEFAULT_DATA).expanduser()


def template_dir(profile=None) -> Path:
    """The platform's task template (kept outside the repository): PIPELINE_SWE_TEMPLATE, else the profile's path."""
    if os.environ.get("PIPELINE_SWE_TEMPLATE"):
        return Path(os.environ["PIPELINE_SWE_TEMPLATE"]).expanduser()
    path = ((getattr(profile, "data", None) or {}).get("template") or {}).get("path") if profile is not None else None
    return Path(path or DEFAULT_TEMPLATE).expanduser()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def task_work_dir(task: str) -> Path:
    """~/helix-work/<task>: scratch space, capture scripts and study packs live here, never inside the task."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", task):
        raise ValueError("invalid task name")
    return WORK_ROOT / task


def read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = re.sub(r"^export\s+", "", line).split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Masks emails, token-shaped strings and any exact secret value."""
    for s in secrets:
        if s and len(s) > 6:
            text = text.replace(s, "<secret>")
    text = _EMAIL.sub("<email>", text)
    return _LONG_TOKEN.sub("<token>", text)


def append_jsonl(path: Path, record: Mapping) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def write_json(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=False, default=str) + "\n")
    tmp.replace(path)
    return path


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return default


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def base_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """A minimal environment with no model-routing variables at all; callers add exactly what a step needs."""
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR") if k in os.environ}
    env["PATH"] = f"{LOCAL_BIN}:/usr/local/bin:/usr/bin:/bin"
    env.update(extra or {})
    return env


class CommandError(RuntimeError):
    def __init__(self, argv: list[str], rc: int, out: str, err: str):
        super().__init__(f"{shlex.join(argv)[:300]} exited {rc}: {(err or out).strip()[-1500:]}")
        self.argv, self.rc, self.out, self.err = argv, rc, out, err


def run(argv: list[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, timeout: float | None = None,
        check: bool = True, log: Path | None = None, input: str | None = None) -> subprocess.CompletedProcess:
    """Runs one command with an explicit environment (base_env() when none is given) and optional log of argv and rc."""
    t0 = time.time()
    p = subprocess.run(argv, cwd=cwd, env=dict(env) if env is not None else base_env(), capture_output=True, text=True,
                       timeout=timeout, input=input)
    if log is not None:
        append_jsonl(log, {"ts": now(), "argv": [a if len(a) < 400 else a[:400] + "..." for a in argv],
                           "cwd": str(cwd or ""), "rc": p.returncode, "seconds": round(time.time() - t0, 1)})
    if check and p.returncode != 0:
        raise CommandError(argv, p.returncode, p.stdout, p.stderr)
    return p


DOCKER_SOCK = Path("/var/run/docker.sock")


def docker_direct() -> bool:
    """True when this process may use the Docker socket itself (the worker service has the docker group)."""
    return DOCKER_SOCK.exists() and os.access(DOCKER_SOCK, os.R_OK | os.W_OK)


def docker_argv(*args: str) -> list[str]:
    """Docker directly when the socket is ours, else through passwordless sudo (a login shell without the group)."""
    return ["docker", *args] if docker_direct() else ["sudo", "-n", "docker", *args]


def docker_group(argv: list[str]) -> list[str]:
    """A command that talks to Docker itself (rv, harbor): as is with the docker group, else under `sg docker`."""
    return list(argv) if docker_direct() else ["sg", "docker", "-c", shlex.join(argv)]


def safe_slug(text: str, limit: int = 80) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].rstrip("-") or "task"


def task_name(task_dir: Path) -> str:
    """The task's instance_id from task.toml (what the work folder is named after), else the folder name."""
    import tomllib
    try:
        t = tomllib.loads((Path(task_dir) / "task.toml").read_text())
        name = str((t.get("metadata") or {}).get("instance_id") or "").strip()
    except (OSError, ValueError):
        name = ""
    return name or Path(task_dir).resolve().name
