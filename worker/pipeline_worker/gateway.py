"""The model gateway for the pipeline's own model work.

A stage or loop whose provider is "gateway" ([stages.<name>] provider, [lessons] provider, [health] provider) runs through it:
- a `claude` CLI run gets ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN for that run only: through the sandbox's per-run
  secrets file, or the environment of that one process when the sandbox is off;
- a single-call step (analyze, parse, lessons, health) is one `claude -p` turn without tools, with the same URL and token
  (complete()). Not the `anthropic` SDK: the gateway's Claude accounts are subscriptions, which refuse plain API calls, so
  an SDK call only worked while the key's profile also had a Codex account.
GATEWAY_OPENAI_BASE_URL is never used (it needs a separate key).

The URL and token are read from the env file on every use (a quick-tunnel URL changes when the tunnel restarts). They are
never copied into config.SECRETS or the worker's own environment. Model trials must never reach the gateway, because it may
answer with a different model than the one being measured: harbor_runs builds the Harbor environment through scrub().
"""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .config import HOME, _load_env_file, settings

PROVIDER = "gateway"
PROVIDERS = ("", "default", PROVIDER)        # "" and "default" = the engine's usual provider (subscription / BetterRate)
ENGINES = ("claude", "api")                  # engines that can run through the gateway
DEFAULT_ENV_FILE = HOME / ".config" / "evals" / "gateway.env"
URL_VAR = "GATEWAY_ANTHROPIC_BASE_URL"
TOKEN_VAR = "GATEWAY_TOKEN"
RUN_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")   # what a `claude` CLI run through the gateway gets
DEFAULT_MODEL = "claude-opus-5-5"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# A `claude` CLI run through the gateway that ended on a provider-side failure (unreachable tunnel, rejected token, rate
# limit, overload, server error). Checked on the final result only; such a run moves on to the stage's next engine.
CLAUDE_FAIL_RE = re.compile(r'"api_error_status"\s*:\s*(401|403|404|408|429|5\d\d)|authentication_error|permission_error|'
                            r'rate_limit_error|overloaded_error|"api_error"|API Error|Invalid API key|Invalid bearer token|'
                            r'Connection error|ECONNREFUSED|ENOTFOUND|ETIMEDOUT|fetch failed|Please run /login', re.I)


class Unavailable(RuntimeError):
    """The gateway is not configured (no env file, or no URL or token in it)."""


class CallFailed(RuntimeError):
    """A single gateway call that gave no usable answer. kind: unavailable, auth, permission, not_found, rate_limit,
    bad_request, too_large, overloaded, server, status, timeout, connection, refusal, max_tokens, empty."""

    def __init__(self, kind: str, message: str, status: int | None = None, request_id: str | None = None):
        super().__init__(f"gateway {kind}: {message}")
        self.kind, self.status, self.request_id = kind, status, request_id


def env_file() -> Path:
    p = str((settings().get("gateway") or {}).get("env_file") or "").strip()
    return Path(os.path.expanduser(p)) if p else DEFAULT_ENV_FILE


def load() -> dict:
    """The env file's values, read now. Never logged, never exported."""
    try:
        return _load_env_file(env_file())
    except OSError:
        return {}


def credentials() -> tuple[str, str]:
    g = load()
    url, token = (g.get(URL_VAR) or "").strip(), (g.get(TOKEN_VAR) or "").strip()
    if not url or not token:
        raise Unavailable(f"gateway not configured: {URL_VAR} and {TOKEN_VAR} must be set in {env_file()}")
    return url, token


def configured() -> bool:
    try:
        credentials()
        return True
    except Unavailable:
        return False


def run_env() -> dict:
    """The two variables a `claude` CLI run through the gateway needs (for that run only)."""
    url, token = credentials()
    return {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": token}


def norm(provider) -> str:
    p = str(provider or "").strip().lower()
    return "" if p in ("", "default", "none") else p


def is_gateway(provider) -> bool:
    return norm(provider) == PROVIDER


def stage_provider(cfg: dict | None) -> str:
    """The provider a stage config asks for; only the claude and api engines can use the gateway."""
    cfg = cfg or {}
    p = norm(cfg.get("provider"))
    return p if p == PROVIDER and str(cfg.get("engine")) in ENGINES else ""


def parse_entry(entry: str) -> tuple[str, str, str]:
    """A fallback entry "engine", "engine:model", "engine@provider" or "engine@provider:model" -> (engine, provider, model)."""
    head, _, model = str(entry).partition(":")
    engine, _, provider = head.partition("@")
    return engine.strip(), norm(provider), model.strip()


def sdk_effort(effort) -> str:
    e = str(effort or "").strip().lower()
    return e if e in EFFORTS else "low"


# ---------------------------------------------------------------------------------------------- guard for model trials
def scrub(env: dict) -> dict:
    """env without anything that could send a run through the gateway: every GATEWAY_* name, ANTHROPIC_BASE_URL and
    ANTHROPIC_AUTH_TOKEN (model trials use their own provider's variables, never these), and any variable whose value
    carries the gateway's token or host."""
    g = load()
    token = (g.get(TOKEN_VAR) or "").strip()
    hosts = set()
    for k, v in g.items():
        if k.endswith("_URL") and v:
            h = urlparse(v.strip()).hostname
            if h:
                hosts.add(h.lower())
    out = {}
    for k, v in env.items():
        if k.startswith("GATEWAY_") or k in RUN_VARS:
            continue
        s = str(v or "")
        if (token and token in s) or any(h in s.lower() for h in hosts):
            continue
        out[k] = v
    return out


def leaks(env: dict) -> list[str]:
    """Names in env that scrub() would remove (empty = clean)."""
    kept = scrub(env)
    return sorted(k for k in env if k not in kept)


# ---------------------------------------------------------------------------------------------- one call
MAX_RETRIES = 2      # the CLI's own default would keep a rejected call going for minutes
STATUS_KINDS = {400: "bad_request", 401: "auth", 403: "permission", 404: "not_found", 413: "too_large", 429: "rate_limit",
                529: "overloaded"}
CONNECTION_RE = re.compile(r"Connection error|ECONNREFUSED|ECONNRESET|ENOTFOUND|ETIMEDOUT|fetch failed|Unable to connect", re.I)
NO_TOOLS_SYSTEM = "Answer the user's message directly, in the format it asks for."


@dataclass
class Reply:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    stop_reason: str
    request_id: str | None = None


def call_argv(model: str, effort: str, system: str | None) -> list[str]:
    """One turn, text in and text out: no tools, MCP servers, skills, settings files or saved session."""
    return ["claude", "-p", "--output-format", "json", "--model", model, "--effort", sdk_effort(effort), "--tools", "",
            "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "", "--no-session-persistence",
            "--system-prompt", system or NO_TOOLS_SYSTEM]


def _run_cli(argv: list[str], prompt: str, env: dict, cwd: str, timeout_s: float) -> tuple[int, str, str]:
    """The prompt goes in on stdin, never on the command line. The whole process group is killed on a timeout."""
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                         cwd=cwd, start_new_session=True)
    try:
        out, err = p.communicate(prompt, timeout=timeout_s)
        return p.returncode, out, err
    finally:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.communicate()


def _log(f, **rec):
    if f is not None:
        f.write(json.dumps({**rec, "ts": datetime.now(timezone.utc).isoformat()}) + "\n")
        f.flush()


def complete(prompt: str, *, model: str = DEFAULT_MODEL, system: str | None = None, effort: str = "low",
             max_tokens: int = 16000, timeout_s: float = 120.0, transcript: Path | None = None) -> Reply:
    """One question through the gateway. Returns the reply text; raises CallFailed when there is no usable answer
    (the stop reason is checked before the content is read). transcript: a new JSONL file with the request and the outcome."""
    f = None
    if transcript is not None:
        Path(transcript).parent.mkdir(parents=True, exist_ok=True)
        f = open(transcript, "x", encoding="utf-8")
    home = None

    def fail(kind: str, message: str, status: int | None = None, rid: str | None = None, **more):
        _log(f, type="error", kind=kind, status=status, message=message[:500], request_id=rid, **more)
        return CallFailed(kind, message[:500], status, rid)
    try:
        _log(f, type="request", provider=PROVIDER, model=model, effort=sdk_effort(effort), max_tokens=max_tokens,
             system=system, messages=[{"role": "user", "content": prompt}])
        t0 = time.time()
        try:
            creds = run_env()
        except Unavailable as e:
            raise fail("unavailable", str(e)) from e
        # A home of its own: the host's `claude` login and settings are never used, and nothing else is passed on.
        home = tempfile.mkdtemp(prefix="pl-claude-call-")
        env = {"PATH": os.environ.get("PATH", ""), "HOME": home, "CLAUDE_CONFIG_DIR": home, "LANG": "C.UTF-8",
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max_tokens),
               "CLAUDE_CODE_MAX_RETRIES": str(MAX_RETRIES), **creds}
        try:
            rc, out, err = _run_cli(call_argv(model, effort, system), prompt, env, home, timeout_s)
        except subprocess.TimeoutExpired as e:
            raise fail("timeout", f"no reply within {timeout_s:g}s") from e
        except OSError as e:
            raise fail("unavailable", f"the claude CLI did not start: {e}") from e
        try:
            msg = json.loads(out)
            if not isinstance(msg, dict):
                raise ValueError
        except ValueError:
            raise fail("status", f"claude exited with {rc} and no JSON result: {(err or out)[-300:]}") from None
        text, stop = str(msg.get("result") or ""), str(msg.get("stop_reason") or "")
        u = msg.get("usage") or {}
        tin = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        tout = int(u.get("output_tokens") or 0)
        rid = msg.get("session_id")
        usage = {"input": tin, "output": tout}
        status = msg.get("api_error_status")
        if stop == "refusal":
            raise fail("refusal", text or "the model refused", 200, rid, stop_reason=stop, usage=usage)
        if stop == "max_tokens" or "output token maximum" in text:
            raise fail("max_tokens", f"the reply hit max_tokens ({max_tokens}) and is cut off", 200, rid, usage=usage)
        if msg.get("is_error") or rc != 0:
            status = int(status) if status else None
            kind = STATUS_KINDS.get(status) or ("server" if status and status >= 500 else "connection"
                                               if status is None and CONNECTION_RE.search(text) else "status")
            raise fail(kind, text or f"claude exited with {rc}", status, rid)
        served = next(iter(msg.get("modelUsage") or {}), model)
        _log(f, type="response", model=served, stop_reason=stop, text=text, request_id=rid, usage=usage,
             duration_s=round(time.time() - t0, 2))
        if not text.strip():
            raise fail("empty", f"no text in the reply (stop_reason {stop})", 200, rid)
        return Reply(text=text, model=served, tokens_in=tin, tokens_out=tout, stop_reason=stop, request_id=rid)
    finally:
        if home:
            shutil.rmtree(home, ignore_errors=True)
        if f is not None:
            f.close()


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    """A list-price estimate from [prices.<model>] (the gateway does not bill per token)."""
    p = settings().get("prices", {})
    row = p.get(model) or p.get(DEFAULT_MODEL) or p.get("default") or {}
    return tokens_in / 1e6 * float(row.get("in_per_m", 4.0)) + tokens_out / 1e6 * float(row.get("out_per_m", 20.0))
