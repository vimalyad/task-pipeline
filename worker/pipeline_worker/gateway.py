"""The model gateway for the pipeline's own model work.

A stage or loop whose provider is "gateway" ([stages.<name>] provider, [lessons] provider, [health] provider) runs through it:
- a `claude` CLI run gets ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN for that run only: through the sandbox's per-run
  secrets file, or the environment of that one process when the sandbox is off;
- a single-call step (analyze, parse, lessons, health) uses the `anthropic` SDK against the same URL and token (complete()).
GATEWAY_OPENAI_BASE_URL is never used (it needs a separate key).

The URL and token are read from the env file on every use (a quick-tunnel URL changes when the tunnel restarts). They are
never copied into config.SECRETS or the worker's own environment. Model trials must never reach the gateway, because it may
answer with a different model than the one being measured: harbor_runs builds the Harbor environment through scrub().
"""
import json
import os
import re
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


# ---------------------------------------------------------------------------------------------- one SDK call
@dataclass
class Reply:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    stop_reason: str
    request_id: str | None = None


def client(timeout_s: float = 120.0, max_retries: int = 2):
    import anthropic
    url, token = credentials()
    return anthropic.Anthropic(base_url=url, auth_token=token, timeout=timeout_s, max_retries=max_retries)


def _log(f, **rec):
    if f is not None:
        f.write(json.dumps({**rec, "ts": datetime.now(timezone.utc).isoformat()}) + "\n")
        f.flush()


def complete(prompt: str, *, model: str = DEFAULT_MODEL, system: str | None = None, effort: str = "low",
             max_tokens: int = 16000, timeout_s: float = 120.0, transcript: Path | None = None, _client=None) -> Reply:
    """One Messages call through the gateway. Returns the reply text; raises CallFailed when there is no usable answer
    (the stop reason is checked before the content is read). transcript: a new JSONL file with the request and the outcome."""
    import anthropic
    f = None
    if transcript is not None:
        Path(transcript).parent.mkdir(parents=True, exist_ok=True)
        f = open(transcript, "x", encoding="utf-8")
    try:
        messages = [{"role": "user", "content": prompt}]
        _log(f, type="request", provider=PROVIDER, model=model, effort=sdk_effort(effort), max_tokens=max_tokens,
             system=system, messages=messages)
        t0 = time.time()
        kw = {"system": system} if system else {}
        try:
            c = _client or client(timeout_s)
            msg = c.messages.create(model=model, max_tokens=max_tokens, messages=messages,
                                    output_config={"effort": sdk_effort(effort)}, **kw)
        except Unavailable as e:
            _log(f, type="error", kind="unavailable", message=str(e))
            raise CallFailed("unavailable", str(e)) from e
        except anthropic.APIStatusError as e:
            kind = _status_kind(e)
            rid = getattr(e, "request_id", None)
            _log(f, type="error", kind=kind, status=e.status_code, message=str(e.message)[:500], request_id=rid)
            raise CallFailed(kind, str(e.message)[:500], e.status_code, rid) from e
        except anthropic.APITimeoutError as e:
            _log(f, type="error", kind="timeout", message=str(e)[:300])
            raise CallFailed("timeout", str(e)[:300]) from e
        except anthropic.APIConnectionError as e:
            _log(f, type="error", kind="connection", message=str(e)[:300])
            raise CallFailed("connection", str(e)[:300]) from e
        u = msg.usage
        tin = int(u.input_tokens or 0) + int(getattr(u, "cache_read_input_tokens", 0) or 0) \
            + int(getattr(u, "cache_creation_input_tokens", 0) or 0)
        tout = int(u.output_tokens or 0)
        rid = getattr(msg, "_request_id", None)
        if msg.stop_reason == "refusal":
            sd = getattr(msg, "stop_details", None)
            why = f"category {getattr(sd, 'category', None)}: {getattr(sd, 'explanation', '') or ''}".strip()
            _log(f, type="error", kind="refusal", stop_reason=msg.stop_reason, message=why[:500], request_id=rid,
                 usage={"input": tin, "output": tout})
            raise CallFailed("refusal", why[:500], 200, rid)
        text = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
        _log(f, type="response", model=msg.model, stop_reason=msg.stop_reason, text=text, request_id=rid,
             usage={"input": tin, "output": tout}, duration_s=round(time.time() - t0, 2))
        if msg.stop_reason == "max_tokens":
            raise CallFailed("max_tokens", f"the reply hit max_tokens ({max_tokens}) and is cut off", 200, rid)
        if not text.strip():
            raise CallFailed("empty", f"no text in the reply (stop_reason {msg.stop_reason})", 200, rid)
        return Reply(text=text, model=msg.model or model, tokens_in=tin, tokens_out=tout, stop_reason=str(msg.stop_reason),
                     request_id=rid)
    finally:
        if f is not None:
            f.close()


def _status_kind(e) -> str:
    import anthropic
    for cls, kind in ((anthropic.AuthenticationError, "auth"), (anthropic.PermissionDeniedError, "permission"),
                      (anthropic.NotFoundError, "not_found"), (anthropic.RateLimitError, "rate_limit"),
                      (anthropic.BadRequestError, "bad_request"), (anthropic.OverloadedError, "overloaded"),
                      (anthropic.InternalServerError, "server")):
        if isinstance(e, cls):
            return kind
    return "status"


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    """A list-price estimate from [prices.<model>] (the gateway does not bill per token)."""
    p = settings().get("prices", {})
    row = p.get(model) or p.get(DEFAULT_MODEL) or p.get("default") or {}
    return tokens_in / 1e6 * float(row.get("in_per_m", 4.0)) + tokens_out / 1e6 * float(row.get("out_per_m", 20.0))
