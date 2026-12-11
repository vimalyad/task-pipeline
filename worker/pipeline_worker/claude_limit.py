"""Claude-limit mode (limitfb). Deterministic code, no model decides anything here.

One Claude Code subscription is shared by the design/build/scout/instruction agents and the Haiku/Opus ladder trials. When it
hits its usage (weekly) limit, a persisted flag says so until the reset:

- Detection: agents.run_agent (the 429 "You've hit your ... limit · resets ..." text, rate_limit errors) and Harbor
  claude-code trials (harbor_runs: limit text or ApiRateLimitError) call mark_limited(). The reset time is parsed from the
  message when present, else the existing backoff (one hour).
- Persistence: the event claude.limited / claude.restored (also claude.probe), projected by the API into the settings row
  `claude_limit` (dry-run families use the separate scope `claude_limit:dryrun`, so a dry run never touches the real flag).
  A short local cache covers the Kafka -> projection lag inside this process.
- While limited: the API's queue scheduler starts no new item; agent stages whose engine is claude run on their Codex
  fallback at once (agents.py); Haiku/Opus ladder stages return a usage-limit reset to the workflow, which waits in a
  usage_limit hold and retries (harbor_runs.py). Luna and Sol still run.
- Clearing: probe_loop() (in the worker) runs a cheap `claude -p` with Haiku at or after the reset time, at most every
  [claude_limit] probe_every_min (15) minutes while limited, and clears the flag when Claude answers. A manual flag without
  a reset time is cleared only by a human (dashboard, API or MCP).
"""
import asyncio
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import SECRETS, extra_setting, _db_setting
from .events import emit, emit_payload

log = logging.getLogger("pipeline_worker.claude_limit")
SCOPES = ("real", "dryrun")
_local: dict[str, dict] = {}       # scope -> last state this process wrote (covers the projection lag)
_last_probe: dict[str, float] = {}  # scope -> monotonic time of the last probe from this process


def key(scope: str) -> str:
    return "claude_limit" if scope == "real" else "claude_limit:dryrun"


def scope_for(family_id: str | None) -> str:
    return "dryrun" if family_id and str(family_id).startswith("dryrun-") else "real"


def cfg() -> dict:
    return extra_setting("claude_limit")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _parse(s) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def state(scope: str = "real") -> dict:
    """The current flag: the projected settings row, or this process's newer local write."""
    db = {}
    raw = _db_setting(key(scope))
    if raw:
        try:
            db = json.loads(raw) or {}
        except Exception:
            db = {}
    loc = _local.get(scope)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    if loc and (_parse(loc.get("updated_at")) or epoch) > (_parse(db.get("updated_at")) or epoch):
        return dict(loc)
    return db


def is_limited(scope: str = "real") -> bool:
    c = cfg()
    return bool(c.get("enabled", True)) and bool(state(scope).get("limited"))


def failover_active(scope: str = "real") -> bool:
    c = cfg()
    return is_limited(scope) and bool(c.get("failover", True))


def retry_at(scope: str = "real") -> str:
    """When a waiting stage should try again: the reset time if it is ahead, else the next probe slot."""
    st = state(scope)
    u = _parse(st.get("until"))
    now = _now()
    if u and u > now:
        return _iso(u)
    every = float(cfg().get("probe_every_min", 15) or 15)
    if scope == "dryrun":
        every = min(every, 1.0)
    return _iso(now + timedelta(minutes=every))


def _write(scope: str, st: dict, etype: str, family_id: str | None = None):
    st = dict(st)
    st["scope"] = scope
    st["updated_at"] = _iso(_now())
    _local[scope] = st
    # the state carries its own "family_id" key, so pass the payload as a dict (emit(**st) raised TypeError: multiple values)
    emit_payload(etype, family_id, None, None, st)


def mark_limited(scope: str, source: str, text: str = "", family_id: str | None = None, reset_iso: str | None = None) -> dict:
    """Sets (or extends) the flag. reset_iso: an already parsed reset; else parsed from text; else the 1 h backoff."""
    from .agents import RESET_RE, parse_reset
    known = bool(reset_iso) or bool(RESET_RE.search(text or ""))
    until = reset_iso or parse_reset(text or "", margin_min=0 if scope == "dryrun" else 5)
    cur = state(scope)
    if cur.get("limited"):
        cu = _parse(cur.get("until"))
        nu = _parse(until)
        # keep the later reset; never shorten a known reset with a guessed backoff
        if cu and nu and (cu >= nu or (cur.get("reset_known") and not known)):
            return cur
    st = {"limited": True, "until": until, "reset_known": known, "since": cur.get("since") if cur.get("limited") else _iso(_now()),
          "source": source, "family_id": family_id, "reason": (text or "")[-400:], "manual": False,
          "last_probe_at": cur.get("last_probe_at"), "last_probe_ok": cur.get("last_probe_ok")}
    log.warning("Claude limit (%s) from %s: until %s (reset %s)", scope, source, until, "parsed" if known else "unknown, backoff")
    _write(scope, st, "claude.limited", family_id)
    return st


def mark_restored(scope: str, source: str, detail: str = "") -> dict:
    cur = state(scope)
    st = {"limited": False, "until": None, "previous_until": cur.get("until"), "since": None, "source": source,
          "reason": detail[-300:], "manual": False, "restored_at": _iso(_now()),
          "last_probe_at": cur.get("last_probe_at"), "last_probe_ok": cur.get("last_probe_ok")}
    log.warning("Claude limit (%s) cleared by %s", scope, source)
    _write(scope, st, "claude.restored")
    return st


def probe_due(scope: str, st: dict | None = None) -> bool:
    st = st if st is not None else state(scope)
    if not st.get("limited"):
        return False
    u = _parse(st.get("until"))
    if st.get("manual") and u is None:
        return False          # a manual flag without a reset time is cleared only by a human
    now = _now()
    if u and now < u:
        return False
    every_s = float(cfg().get("probe_every_min", 15) or 15) * 60
    if scope == "dryrun":
        every_s = min(every_s, 20.0)
    last = max(_last_probe.get(scope, 0.0), 0.0)
    lp = _parse(st.get("last_probe_at"))
    if lp and (now - lp).total_seconds() < every_s:
        return False
    return time.monotonic() - last >= every_s or last == 0.0


async def _probe_real() -> tuple[bool, str]:
    """One tiny `claude -p` with Haiku (prompt on stdin, no tools). ok = Claude answered without an error or a limit."""
    from .agents import LIMIT_RE, CLAUDE_RATE_RE
    from . import gateway
    env = gateway.scrub(dict(os.environ))   # the probe asks the subscription, never the gateway
    env["HOME"] = "/home/coder"
    env["PATH"] = "/home/coder/.local/bin:/opt/pipeline-tools/node/bin:/home/coder/.npm-global/bin:" + env.get("PATH", "")
    env["CLAUDE_CODE_OAUTH_TOKEN"] = SECRETS.get("CLAUDE_CODE_OAUTH_TOKEN", "")
    env.pop("ANTHROPIC_API_KEY", None)
    with tempfile.TemporaryDirectory(prefix="pl-probe-") as d:
        p = await asyncio.create_subprocess_exec(
            "claude", "-p", "--model", "haiku", "--output-format", "json", "--max-turns", "1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=d, env=env,
            start_new_session=True)
        try:
            out, _ = await asyncio.wait_for(p.communicate(b"Reply with the single word OK."), timeout=120)
        except asyncio.TimeoutError:
            try:
                p.kill()
            except Exception:
                pass
            return False, "probe timed out"
    text = out.decode(errors="replace")
    try:
        o = json.loads(text.strip().splitlines()[-1])
        res = str(o.get("result") or "")
        bad = bool(o.get("is_error")) or bool(LIMIT_RE.search(res)) or bool(CLAUDE_RATE_RE.search(res))
        return (p.returncode == 0 and not bad), res[-400:]
    except Exception:
        return False, text[-400:]


async def probe_once(scope: str) -> dict:
    """Probe now (caller checked probe_due). Clears the flag on success; on a new limit message moves the reset."""
    _last_probe[scope] = time.monotonic()
    st = state(scope)
    if scope == "dryrun":
        # mock probe: Claude answers once the reset time has passed, unless the dry run asked it to stay limited
        u = _parse(st.get("until"))
        ok = not st.get("mock_stay_limited") and (u is None or _now() >= u)
        detail = "mock probe (dry run)"
    else:
        ok, detail = await _probe_real()
    emit("claude.probe", None, None, scope=scope, ok=ok, detail=detail[-300:], at=_iso(_now()))
    if ok:
        return mark_restored(scope, "probe", detail)
    from .agents import RESET_RE
    if RESET_RE.search(detail or ""):
        return mark_limited(scope, "probe", detail)
    st = dict(state(scope))
    st["last_probe_at"], st["last_probe_ok"] = _iso(_now()), False
    _local[scope] = {**st, "updated_at": _iso(_now())}
    return st


async def probe_loop():
    """Runs in the worker: every 30 s, probe each limited scope whose reset time has passed (at most every probe_every_min)."""
    from .config import settings
    while True:
        await asyncio.sleep(30)
        for scope in SCOPES:
            try:
                # inside the try: a transient config error (e.g. an invalid pipeline.toml mid-edit) must not end the loop
                if scope == "dryrun" and not (settings().get("dryrun") or {}).get("enabled"):
                    continue
                if probe_due(scope):
                    r = await probe_once(scope)
                    log.info("claude probe (%s): %s", scope, "restored" if not r.get("limited") else "still limited")
            except Exception as e:
                log.warning("claude probe (%s) failed: %s", scope, e)
