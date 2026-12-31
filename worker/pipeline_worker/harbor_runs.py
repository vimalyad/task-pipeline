"""Model and oracle runs on Daytona through Harbor, with early stopping and replacement of unscored trials.

No language model is involved in waiting: this module polls the job folder on a timer and heartbeats to Temporal.

Wave 1:
- G01: a trial is scored only if the verifier ran AND nothing went wrong around it. An exception (result.json exception_info or
  exception.txt), an invalid reward, or a provider error (BetterRate 429/5xx/limit, Claude API errors) makes it "error",
  even when reward.txt exists, and errors are replaced.
- G02: a trial still running when Harbor exits (and not cancelled by our early stop) is "error" and replaced. run_stage
  reports decided = passes + fails + blocked; the workflow never decides a tier on fewer than the attempts.
- G03/G04: Harbor runs in its own process group, is registered, and is killed together with the job's Daytona sandboxes in a
  finally. A retried activity adopts an existing job folder instead of starting a duplicate job.
- G12: every sandbox Harbor creates for us carries our task-pipeline.* labels and an explicit auto-stop and TTL
  (docs/daytona-sandboxes.md). CleanupFamily, the end of every job and a periodic sweeper delete sandboxes found by a
  server-side label filter (re-checked here), including those whose earlier delete errored. Any non-2xx listing raises; a
  job counts as swept only when each of its deletes succeeded or returned 404. Snapshots are deleted by the exact names in
  our trial logs.
- Snapshot fallback: [harbor] snapshot_mode (read on every use) = "auto" runs with Daytona auto_snapshot and, when every
  error of a job is a snapshot-quota error, re-runs the same job as <job>-nosnap with auto_snapshot=false (image built in
  each sandbox, no snapshot) inside the same activity call; only the replacement trials count. "never" always runs
  without snapshots, "always" keeps the old behaviour (QuotaFull and the workflow's 15-minute wait). No snapshot is ever
  deleted to make room.
- G34: build hosts are declared in task.toml; the CLI only adds the harness hosts the model agents need (installers, model API).
- timeout-fail (Dec 4): [harbor] timeout_counts_as_fail (default true, re-read on every classification). A LADDER model's trial
  that ends with Harbor's AgentTimeoutError ("Agent execution timed out after N seconds") is a scored FAIL: reward 0 (even if
  the verifier then passed; the raw reward is kept as reward_raw), status "scored", agent_timeout=True, error prefixed
  "agent-timeout (scored fail): ", never replaced, as Micro1 counts it. Oracle timeouts, agent SETUP timeouts
  (AgentSetupTimeoutError), timeouts with a provider error in the log, usage limits/blocks and every other exception stay
  errors (replaced) or unscored exactly as before. run_stage reports agent_timeouts (already included in fails).
- Gateway guard: Harbor runs measure specific models, so they never go through the model gateway. _harbor_env() passes the
  worker's environment through gateway.scrub() and refuses to start a job if anything of the gateway survives.
- Optional Bedrock route for Haiku and Opus ([harbor] claude_ladder_provider = "bedrock", off by default): the same models on
  Amazon Bedrock instead of the subscription, so they do not wait for the subscription's usage limit.
"""
import asyncio
import hashlib
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import httpx
from temporalio.exceptions import ApplicationError

from .config import HARBOR, HOME, JOBS, RUN, SECRETS, STORE, _load_env_file, dryrun_cfg, settings
from .events import emit
from . import db, gateway, proc
from .agents import CLAUDE_RATE_RE, LIMIT_RE, RESET_RE, parse_reset

MODELS = {
    "oracle": ("oracle", None, False),
    "luna": ("codex", "openai/gpt-6-luna", True),
    "astra": ("codex", "openai/gpt-6.3-astra", True),
    "sol": ("codex", "openai/gpt-6.1-sol", True),
    "haiku": ("claude-code", "anthropic/claude-haiku-5-5", False),
    "opus": ("claude-code", "anthropic/claude-opus-5-5", False),
}
# Harness hosts: only the evaluated model agents need these (agent installers and model APIs). The task's own build hosts
# live in task.toml [environment] allowed_hosts, so the pre-screen uses the package's declared configuration.
HARNESS_ENV_HOSTS = ["raw.githubusercontent.com", "github.com", "nodejs.org", "registry.npmjs.org", "downloads.claude.ai",
                     "storage.googleapis.com", "archive.ubuntu.com", "security.ubuntu.com"]
AGENT_HOSTS = ["api.betterrate.staging.scalerailabs.com", "api.anthropic.com", "claude.ai", "platform.claude.com"]
BLOCK_RE = re.compile(r"(can't help with this|safety classifier)", re.I)
SNAP_RE = re.compile(r"harbor__[0-9a-f]{12}__snapshot")
# BetterRate / OpenAI-compatible provider failures in a Codex JSONL stream, and Claude API failures (G01)
CODEX_PROVIDER_RE = re.compile(r'"type"\s*:\s*"(error|turn\.failed)"|\b(429|500|502|503|504)\b[^\n]{0,80}(too many|rate|internal|gateway|unavailable|overload)'
                               r'|insufficient_quota|rate limit reached|stream disconnected|upstream connect error', re.I)
CLAUDE_PROVIDER_RE = re.compile(r'"api_error_status"\s*:\s*(429|5\d\d)|overloaded_error|"type"\s*:\s*"api_error"', re.I)
DAYTONA = "https://app.daytona.io/api"


def _hcfg() -> dict:
    return settings().get("harbor", {})


SNAPSHOT_MODES = ("auto", "never", "always")
NOSNAP_SUFFIX = "-nosnap"


def snapshot_mode() -> str:
    """[harbor] snapshot_mode, re-read on every use: auto (snapshot, fall back to no snapshot on quota), never, always."""
    m = str(_hcfg().get("snapshot_mode", "auto")).strip().lower()
    return m if m in SNAPSHOT_MODES else "auto"


AGENT_TIMEOUT_TAG = "agent-timeout (scored fail)"
AGENT_TIMEOUT_RE = re.compile(r"\bAgentTimeoutError\b")   # not AgentSetupTimeoutError (setup = infrastructure)


def timeout_counts_as_fail() -> bool:
    """[harbor] timeout_counts_as_fail, re-read on every use (default true): a ladder model's AgentTimeoutError is a scored fail."""
    v = _hcfg().get("timeout_counts_as_fail", True)
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(v)


def _is_nosnap_job(job: str) -> bool:
    """A job run with auto_snapshot=false: it creates no snapshot, so it never names one for cleanup."""
    return job.endswith(NOSNAP_SUFFIX) or (JOBS / job / ".nosnap").exists()


# Optional: the Haiku and Opus ladder trials on Amazon Bedrock instead of the subscription ([harbor]
# claude_ladder_provider = "bedrock", off by default). Same models, a real provider; Harbor's claude-code agent reads
# AWS_BEARER_TOKEN_BEDROCK and AWS_REGION. The credentials come from the env file at run time, never from the repo.
BEDROCK_ENV_FILE = HOME / ".config" / "publisher" / "bedrock.env"
BEDROCK_VARS = ("AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION")
BEDROCK_MODELS = {"haiku": "global.anthropic.claude-haiku-5-5", "opus": "global.anthropic.claude-opus-5-5"}
BEDROCK_MARK = ".bedrock"


def claude_ladder_provider() -> str:
    """[harbor] claude_ladder_provider, re-read on every use: "subscription" (default) or "bedrock"."""
    v = str(_hcfg().get("claude_ladder_provider", "subscription")).strip().lower()
    return "bedrock" if v == "bedrock" else "subscription"


def on_bedrock(key: str) -> bool:
    return key in ("haiku", "opus") and claude_ladder_provider() == "bedrock"


def bedrock_env() -> dict:
    """AWS_BEARER_TOKEN_BEDROCK and AWS_REGION from [harbor] bedrock_env_file (default ~/.config/publisher/bedrock.env)."""
    f = str(_hcfg().get("bedrock_env_file") or "").strip()
    vals = _load_env_file(Path(os.path.expanduser(f)) if f else BEDROCK_ENV_FILE)
    missing = [k for k in BEDROCK_VARS if not vals.get(k)]
    if missing:
        raise ApplicationError(f"[harbor] claude_ladder_provider is bedrock but {', '.join(missing)} is not set in the Bedrock "
                               f"env file", type="BedrockConfig", non_retryable=True)
    return {k: vals[k] for k in BEDROCK_VARS}


def ladder_model(key: str, bedrock: bool = False) -> str | None:
    """The Harbor -m value: the subscription model, or bedrock/<id> ([harbor] bedrock_models overrides the ids)."""
    model = MODELS[key][1]
    if bedrock and key in ("haiku", "opus"):
        ids = {**BEDROCK_MODELS, **{k: str(v) for k, v in (_hcfg().get("bedrock_models") or {}).items() if v}}
        return f"bedrock/{ids[key]}"
    return model


def _harbor_env(bedrock: bool = False) -> dict:
    """The environment of a Harbor run. Model trials must be served by the provider under test, so nothing that could send
    them through the gateway survives (gateway.scrub: GATEWAY_*, ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN and any value that
    carries the gateway's token or host), whatever the worker's own environment holds."""
    env = dict(os.environ)
    env["PATH"] = "/home/coder/.local/bin:" + env.get("PATH", "")
    for k in ("DAYTONA_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        if SECRETS.get(k):
            env[k] = SECRETS[k]
    if bedrock:
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)   # Bedrock trials must not fall back to the subscription
        env.update(bedrock_env())
    else:
        for k in BEDROCK_VARS:
            env.pop(k, None)
    env = gateway.scrub(env)
    if gateway.leaks(env):   # scrub() is the only way in; this cannot happen, and if it ever did, no trial starts
        raise ApplicationError("Harbor environment still names the gateway", type="GatewayLeak", non_retryable=True)
    return env


def ladder_effort(key: str) -> str | None:
    """[harbor] ladder_effort (overlaid by the saved settings): the reasoning effort for this ladder model, None = harness default.
    Values outside what the agent accepts are ignored (claude-code: low..max; codex: none..max)."""
    if key not in ("luna", "sol", "haiku", "opus"):
        return None
    from .config import LADDER_EFFORTS, extra_setting
    v = str(extra_setting("ladder_effort").get(key) or "").strip().lower()
    allowed = LADDER_EFFORTS["claude" if key in ("haiku", "opus") else "codex"]
    return v if v in allowed else None


def _cmd(task_path: str, job: str, key: str, attempts: int, snapshot: bool = True, effort: str | None = None,
         bedrock: bool = False, family_id: str = "") -> list[str]:
    agent = MODELS[key][0]
    model = ladder_model(key, bedrock)
    c = [str(HARBOR), "run", "-p", task_path, "-a", agent]
    if model:
        c += ["-m", model]
    if effort and agent != "oracle":
        c += ["--ak", f"reasoning_effort={effort}"]   # claude-code: --effort / CLAUDE_CODE_EFFORT_LEVEL; codex: -c model_reasoning_effort
    c += ["-k", str(attempts), "-n", str(attempts), "-e", "daytona", "--ek", f"auto_snapshot={'true' if snapshot else 'false'}"]
    c += daytona_ek(sandbox_labels(job, family_id))
    c += ["-o", str(JOBS), "-y", "-q", "--debug", "--environment-build-timeout-multiplier", "3", "--job-name", job]
    if agent != "oracle":
        for h in _hcfg().get("harness_env_hosts", HARNESS_ENV_HOSTS):
            c += ["--allow-environment-host", h]
        for h in _hcfg().get("agent_hosts", AGENT_HOSTS):
            c += ["--allow-agent-host", h]
        if bedrock:
            # the Bedrock runtime endpoint of the configured region (derived at run time, never written in the repo)
            c += ["--allow-agent-host", f"bedrock-runtime.{bedrock_env()['AWS_REGION']}.amazonaws.com"]
    return c


def classify_trial(tdir: Path, key: str, margin_min: int = 5) -> dict:
    r = {"trial": tdir.name, "reward": None, "status": "running", "blocked": False, "limit_reset": None,
         "duration_s": None, "cost_usd": 0.0, "snapshots": [], "gates": None, "error": None}
    rw = tdir / "verifier" / "reward.txt"
    exc = tdir / "exception.txt"
    log = ""
    for name in ("claude-code.txt", "codex.txt"):
        p = tdir / "agent" / name
        if p.exists():
            log = p.read_text(errors="replace")[-40000:]
    subscription = key in ("haiku", "opus") and not (tdir.parent / BEDROCK_MARK).exists()   # Bedrock: no subscription limit
    if key in ("haiku", "opus") and log:
        if BLOCK_RE.search(log):
            r["blocked"] = True
        if subscription and LIMIT_RE.search(log):
            r["limit_reset"] = parse_reset(log, margin_min=margin_min)
            r["limit_text"] = (LIMIT_RE.search(log).group(0) + " " + (RESET_RE.search(log).group(0) if RESET_RE.search(log) else ""))[:300]
    if subscription and not r["limit_reset"]:
        # limitfb (Nov 29): Harbor's ApiRateLimitError (Claude 429 / usage limit) is a usage limit, not an infrastructure
        # error: the stage waits for the reset instead of burning replacement rounds and ending inconclusive
        etxt = exc.read_text(errors="replace")[-4000:] if exc.exists() else ""
        try:
            ej = json.loads((tdir / "result.json").read_text()) if (tdir / "result.json").exists() else {}
            ei = ej.get("exception_info") or {}
            etxt += " " + (json.dumps(ei) if isinstance(ei, dict) else str(ei))
        except Exception:
            pass
        if "ApiRateLimitError" in etxt or CLAUDE_RATE_RE.search(etxt):
            r["limit_reset"] = parse_reset(log + "\n" + etxt, margin_min=margin_min)
            r["limit_text"] = "ApiRateLimitError (Claude rate/usage limit) " + (RESET_RE.search(log + etxt).group(0) if RESET_RE.search(log + etxt) else "")
    tl = tdir / "trial.log"
    if tl.exists():
        r["snapshots"] = sorted(set(SNAP_RE.findall(tl.read_text(errors="replace"))))
    res = tdir / "result.json"
    exc_info = None
    reward_valid = True
    finished = False
    if res.exists():
        try:
            j = json.loads(res.read_text())
            ar = j.get("agent_result") or {}
            r["cost_usd"] = float(ar.get("cost_usd") or 0)
            ae = j.get("agent_execution") or {}
            if ae.get("started_at") and ae.get("finished_at"):
                from datetime import datetime
                a = datetime.fromisoformat(str(ae["started_at"]).replace("Z", "+00:00"))
                b = datetime.fromisoformat(str(ae["finished_at"]).replace("Z", "+00:00"))
                r["duration_s"] = int((b - a).total_seconds())
            exc_info = j.get("exception_info")
            reward_valid = j.get("reward_valid") is not False
            finished = bool(j.get("finished_at"))
        except Exception:
            pass
    am = tdir / "verifier" / "assessment.json"
    if am.exists():
        try:
            g = json.loads(am.read_text()).get("gates") or {}
            r["gates"] = {k: bool((v or {}).get("passed")) for k, v in g.items()}
        except Exception:
            pass
    raw_reward = None
    if rw.exists():
        raw_reward = 1 if rw.read_text().strip() == "1" else 0
    provider = None
    if log:
        if key in ("luna", "sol", "astra") and (CODEX_PROVIDER_RE.search(log) or LIMIT_RE.search(log)):
            m = CODEX_PROVIDER_RE.search(log) or LIMIT_RE.search(log)
            provider = "provider error (BetterRate): " + m.group(0)[:120]
        elif key in ("haiku", "opus") and CLAUDE_PROVIDER_RE.search(log) and not r["limit_reset"]:
            provider = "provider error (Claude API): " + CLAUDE_PROVIDER_RE.search(log).group(0)[:120]
    err = None
    if exc_info:
        err = "exception: " + (str(exc_info.get("exception_type") or exc_info.get("type") or "") + " "
                               + str(exc_info.get("exception_message") or exc_info.get("message") or "")).strip()[:300] \
            if isinstance(exc_info, dict) else "exception: " + str(exc_info)[:300]
    elif exc.exists():
        err = exc.read_text(errors="replace").strip().splitlines()[-1][:300] if exc.stat().st_size else "exception"
    elif provider:
        err = provider
    elif raw_reward is not None and not reward_valid:
        err = "reward marked invalid by Harbor"
    if err and key != "oracle" and not provider and AGENT_TIMEOUT_RE.search(err) and timeout_counts_as_fail():
        # timeout-fail: the model used up its agent time budget = a model FAIL (reward 0 even when the verifier then passed),
        # scored, never replaced. The oracle's timeouts and timeouts with a provider error in the log stay errors (below).
        r["status"] = "scored"
        r["reward"] = 0
        r["agent_timeout"] = True
        r["error"] = f"{AGENT_TIMEOUT_TAG}: {err}"[:400]
        r["reward_raw"] = raw_reward
    elif err:
        r["status"] = "error"          # G01: never a model fail, even with reward.txt; replaced
        r["error"] = err
        r["reward_raw"] = raw_reward
    elif raw_reward is not None:
        r["reward"] = raw_reward
        r["status"] = "scored"
    elif finished:
        r["status"] = "error"
        r["error"] = "trial finished without a verifier reward"
    if r["blocked"] or r["limit_reset"]:
        r["status"] = "unscored"
        r["reward"] = None
        r.pop("agent_timeout", None)   # a usage limit / provider block wins over a timeout: unscored, not a fail
    return r


def scan_job(job: str, key: str) -> list[dict]:
    d = JOBS / job
    if not d.exists():
        return []
    margin = 0 if job.startswith("dryrun-") else 5
    out = [classify_trial(t, key, margin) for t in sorted(d.iterdir()) if t.is_dir() and "__" in t.name]
    if _is_nosnap_job(job):
        for t in out:
            t["snapshots"] = []
    return out


# ------------------------------------------------------------------------------------------ Daytona (only our resources)
# The organisation is shared with other projects, some of which also run Harbor with the same vN__xxxxxxx trial naming, so a
# sandbox is ours only when it carries our labels. Convention (docs/daytona-sandboxes.md):
#   task-pipeline.managed = "true"        task-pipeline.source = the component that created it ("harbor-run" here)
#   task-pipeline.family  = family id     task-pipeline.job    = Harbor job name
# Values are label_value()s: [A-Za-z0-9._-], at most 63 characters, so they stay far inside Daytona's limits.
LABEL_MANAGED = "task-pipeline.managed"
LABEL_SOURCE = "task-pipeline.source"
LABEL_FAMILY = "task-pipeline.family"
LABEL_JOB = "task-pipeline.job"
SOURCE_HARBOR_RUN = "harbor-run"
LABEL_VALUE_MAX = 63
_LABEL_BAD = re.compile(r"[^A-Za-z0-9._-]+")
# Lifetime backstops for a sandbox whose Harbor process died (worker killed or restarted): Harbor's keepalive refreshes
# activity every minute and re-arms the TTL while it owns a sandbox, so neither fires during a live trial.
SANDBOX_AUTO_STOP_MIN = 30
SANDBOX_TTL_MIN = 360


class DaytonaError(RuntimeError):
    """A Daytona API call answered with a non-2xx status (or a 2xx body that is not a listing)."""

    def __init__(self, method: str, path: str, status: int | None, detail: str = ""):
        self.status = status
        super().__init__(f"Daytona {method} {path} -> HTTP {status}" + (f": {detail}" if detail else ""))


def label_value(s) -> str:
    """A label value within the convention: [A-Za-z0-9._-], starting and ending alphanumeric, at most 63 characters. A value
    that does not fit as is keeps a readable prefix and ends in a hash of the full input, so it stays unique and stable."""
    s = str(s)
    v = _LABEL_BAD.sub("-", s).strip("-._")
    if v == s and 0 < len(v) <= LABEL_VALUE_MAX:
        return v
    h = hashlib.sha256(s.encode()).hexdigest()[:8]
    head = v[:LABEL_VALUE_MAX - len(h) - 1].rstrip("-._")
    return f"{head}-{h}" if head else h


def owned_labels(source: str = SOURCE_HARBOR_RUN, *, family: str = "", job: str = "") -> dict[str, str]:
    """The label filter for our sandboxes of one source, narrowed to a family and/or a job when given."""
    out = {LABEL_MANAGED: "true", LABEL_SOURCE: source}
    if family:
        out[LABEL_FAMILY] = label_value(family)
    if job:
        out[LABEL_JOB] = label_value(job)
    return out


def sandbox_labels(job: str, family_id: str = "", source: str = SOURCE_HARBOR_RUN) -> dict[str, str]:
    """The labels every sandbox of this Harbor job is created with."""
    return owned_labels(source, family=family_id or "", job=job)


def sandbox_lifecycle() -> dict[str, int]:
    """[harbor] sandbox_auto_stop_min / sandbox_ttl_min (re-read on every use; positive integers, else the defaults). A stop
    deletes the sandbox at once (auto_delete_interval_mins=0)."""
    h = _hcfg()

    def minutes(name: str, default: int) -> int:
        v = h.get(name, default)
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else default
    return {"auto_stop_interval_mins": minutes("sandbox_auto_stop_min", SANDBOX_AUTO_STOP_MIN),
            "auto_delete_interval_mins": 0,
            "ttl_minutes": minutes("sandbox_ttl_min", SANDBOX_TTL_MIN)}


def daytona_ek(labels: dict[str, str]) -> list[str]:
    """Harbor --ek arguments for our labels and the explicit auto-stop / auto-delete / TTL (Harbor's Daytona environment
    parses each value as JSON, so labels arrive as a dict of strings and the minutes as integers)."""
    out = ["--ek", "labels=" + json.dumps(labels, separators=(",", ":"), sort_keys=True)]
    for k, v in sandbox_lifecycle().items():
        out += ["--ek", f"{k}={v}"]
    return out


def _daytona(method: str, path: str, **kw):
    h = {"Authorization": f"Bearer {SECRETS.get('DAYTONA_API_KEY', '')}"}
    return httpx.request(method, DAYTONA + path, headers=h, timeout=30, **kw)


def _detail(r) -> str:
    try:
        j = r.json()
        msg = j.get("message") or j.get("error") if isinstance(j, dict) else None
    except Exception:
        msg = None
    return str(msg)[:160] if msg else ""


def _get_json(path: str, params: dict):
    """GET that raises DaytonaError on any non-2xx status: a 401 or 429 must never read as an empty listing."""
    r = _daytona("GET", path, params=params)
    if not 200 <= r.status_code < 300:
        raise DaytonaError("GET", path, r.status_code, _detail(r))
    try:
        return r.json()
    except ValueError:
        raise DaytonaError("GET", path, r.status_code, "response is not JSON")


def _has_labels(s: dict, labels: dict[str, str]) -> bool:
    got = s.get("labels") or {}
    return all(got.get(k) == v for k, v in labels.items())


def list_sandboxes(labels: dict[str, str]) -> list[dict]:
    """Our sandboxes carrying every one of these labels: filtered by the server (labels=<JSON>), including those whose delete
    errored (includeErroredDeleted, hidden otherwise), following nextCursor. Each item is re-checked here, so a server that
    ignored the filter can never widen a delete to other projects' sandboxes. Any non-2xx response raises DaytonaError."""
    if (labels or {}).get(LABEL_MANAGED) != "true" or not labels.get(LABEL_SOURCE):
        raise ValueError("list_sandboxes needs our managed and source labels; it never lists the whole organisation")
    q = json.dumps(labels, separators=(",", ":"), sort_keys=True)
    out, seen, cursor = [], set(), None
    for _ in range(200):
        params = {"limit": 200, "labels": q, "includeErroredDeleted": "true"}
        if cursor:
            params["cursor"] = cursor
        j = _get_json("/sandbox", params)
        if not isinstance(j, (dict, list)):
            raise DaytonaError("GET", "/sandbox", 200, "unexpected listing shape")
        items = j.get("items", []) if isinstance(j, dict) else j
        for s in items:
            if isinstance(s, dict) and s.get("id") and s["id"] not in seen and _has_labels(s, labels):
                seen.add(s["id"])
                out.append(s)
        cursor = j.get("nextCursor") if isinstance(j, dict) else None
        if not cursor or not items:
            return out
    raise DaytonaError("GET", "/sandbox", 200, "listing did not end after 200 pages")


def _empty_result() -> dict:
    return {"found": 0, "deleted": [], "gone": [], "pending": [], "failed": []}


def cleanup_ok(r: dict) -> bool:
    """Every sandbox found was deleted or was already gone (404); nothing failed or is still being destroyed."""
    return not r["failed"] and not r["pending"]


def delete_sandboxes(items: list[dict]) -> dict:
    """Deletes each sandbox. 2xx = deleted, 404 = already gone, a sandbox Daytona is already destroying = pending; any other
    status or a transport error is recorded in "failed" (with the job label) and never raised, so the rest still run."""
    res = _empty_result()
    for s in items:
        if (s.get("labels") or {}).get(LABEL_MANAGED) != "true":
            raise ValueError(f"refusing to delete sandbox {s.get('id')}: it does not carry {LABEL_MANAGED}=true")
        sid = s["id"]
        res["found"] += 1
        state = str(s.get("state") or "").lower()
        if state == "destroyed":
            res["gone"].append(sid)
            continue
        if state == "destroying":
            res["pending"].append(sid)
            continue
        job = (s.get("labels") or {}).get(LABEL_JOB)
        try:
            r = _daytona("DELETE", f"/sandbox/{sid}")
        except httpx.HTTPError as e:
            res["failed"].append({"id": sid, "job": job, "status": None, "error": f"{type(e).__name__}: {e}"[:200]})
            continue
        if 200 <= r.status_code < 300:
            res["deleted"].append(sid)
        elif r.status_code == 404:
            res["gone"].append(sid)
        else:
            res["failed"].append({"id": sid, "job": job, "status": r.status_code, "error": _detail(r)})
    return res


def _job_trials(job: str) -> set[str]:
    d = JOBS / job
    return {t.name for t in d.iterdir() if t.is_dir() and "__" in t.name} if d.exists() else set()


def _is_daytona_job(job: str) -> bool:
    return (JOBS / job / ".daytona").exists() or ((JOBS / job).exists() and not (JOBS / job / ".mock").exists())


def delete_job_sandboxes(job: str) -> dict:
    """Deletes this job's sandboxes, found by our labels on the server. A failed listing raises DaytonaError; failed deletes
    are returned in "failed". Mock (dry-run) jobs make no Daytona call."""
    if not _is_daytona_job(job):
        return _empty_result()
    return delete_sandboxes(list_sandboxes(owned_labels(job=job)))


def _cleanup_job(job: str, family_id: str | None) -> dict | None:
    """End of a job (or adoption of an interrupted one): delete its sandboxes and record what happened. Never raises: the
    sweeper retries what is left, and auto-stop / TTL remove the rest."""
    try:
        r = delete_job_sandboxes(job)
    except Exception as e:
        emit("sandboxes.cleanup_failed", family_id, None, job=job, error=f"{type(e).__name__}: {e}"[:300])
        return None
    if r["deleted"]:
        emit("sandboxes.deleted", family_id, None, job=job, count=len(r["deleted"]))
    if r["failed"]:
        emit("sandboxes.cleanup_failed", family_id, None, job=job, failed=r["failed"], pending=r["pending"])
    return r


def _delete_snapshots(names: set[str]) -> tuple[list[str], list[dict]]:
    """Deletes snapshots by exact name (names come only from our trial logs), paging through every page. A non-2xx listing
    raises DaytonaError; a delete answered with anything but 2xx or 404 is returned as a failure."""
    names = {n for n in names if SNAP_RE.fullmatch(n)}
    deleted: list[str] = []
    failed: list[dict] = []
    if not names:
        return deleted, failed
    page, total = 1, 1
    while page <= total and page <= 500:
        j = _get_json("/snapshots", {"limit": 100, "page": page})
        items = j.get("items", []) if isinstance(j, dict) else []
        total = int(j.get("totalPages") or 1) if isinstance(j, dict) else 1
        for s in items:
            if s.get("name") in names:
                try:
                    r = _daytona("DELETE", f"/snapshots/{s['id']}")
                except httpx.HTTPError as e:
                    failed.append({"name": s["name"], "status": None, "error": f"{type(e).__name__}: {e}"[:200]})
                    continue
                if 200 <= r.status_code < 300 or r.status_code == 404:
                    deleted.append(s["name"])
                else:
                    failed.append({"name": s["name"], "status": r.status_code, "error": _detail(r)})
        if len(deleted) + len(failed) == len(names) or not items:
            break
        page += 1
    return deleted, failed


def delete_snapshots(names: set[str]) -> list[str]:
    """Like _delete_snapshots, raising DaytonaError when any delete failed (after trying all of them)."""
    deleted, failed = _delete_snapshots(names)
    if failed:
        raise DaytonaError("DELETE", "/snapshots", failed[0]["status"], f"{len(failed)} snapshot(s) not deleted: "
                           + ", ".join(f["name"] for f in failed[:5]))
    return deleted


def _quota_hit(job: str, t: dict) -> bool:
    p = JOBS / job / t["trial"] / "exception.txt"
    return p.exists() and "quota exceeded" in p.read_text(errors="replace").lower()


def _is_quota_error(job: str, t: dict) -> bool:
    return t.get("status") == "error" and ("quota" in str(t.get("error") or "").lower() or _quota_hit(job, t))


def _all_quota(job: str, trials: list[dict]) -> bool:
    """True when the job had errors and every one of them is a Daytona snapshot-quota error."""
    errs = [t for t in trials if t.get("status") == "error"]
    return bool(errs) and all(_is_quota_error(job, t) for t in errs)


def archive_job(job: str) -> dict:
    src = JOBS / job
    dst = STORE / "jobs" / f"{job}.tar.gz"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() and src.exists():
        subprocess.run(["tar", "-C", str(JOBS), "-czf", str(dst), job], check=False)
    sha = None
    if dst.exists():
        h = hashlib.sha256()
        with dst.open("rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        sha = h.hexdigest()
    return {"archive": str(dst), "sha256": sha}


# ------------------------------------------------------------------------------------------ one Harbor job
async def _run_job(task_path: str, job: str, key: str, attempts: int, stop_above: int | None, family_id: str,
                   mock_plan: list | None = None, poll_s: float = 30.0, max_s: float | None = None,
                   snapshot: bool = True, effort: str | None = None, bedrock: bool = False) -> list[dict]:
    """Run one Harbor job to completion, stopping early once passes exceed stop_above. The process group and the job's
    sandboxes are always cleaned up in the finally (normal exit, early stop, cancellation or timeout)."""
    (JOBS / job).mkdir(parents=True, exist_ok=True)
    if not snapshot:
        (JOBS / job / ".nosnap").write_text("")
    if mock_plan is not None:
        (JOBS / job / ".mock").write_text(json.dumps(mock_plan))
        from . import mock
        cmd = mock.harbor_cmd(job, mock_plan, family_id)
    else:
        (JOBS / job / ".daytona").write_text("")
        if bedrock:
            (JOBS / job / BEDROCK_MARK).write_text("")
        cmd = _cmd(task_path, job, key, attempts, snapshot, effort, bedrock=bedrock, family_id=family_id)
    log = open(JOBS.parent / "logs" / f"{job}.out", "ab")
    p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=_harbor_env(bedrock and mock_plan is None),
                         start_new_session=True)
    proc.register(p.pid, "harbor", family_id, job, cmd)
    stopped = False
    timed_out = False
    last_scan = 0.0
    t_start = time.time()
    try:
        while p.poll() is None:
            await asyncio.sleep(min(5.0, poll_s))
            if max_s is not None and time.time() - t_start > max_s:
                timed_out = True      # bounded job (the clean-package oracle): unfinished trials become errors
                emit("stage.job_timeout", family_id, None, job=job, max_s=max_s)
                break
            if time.time() - last_scan < poll_s:
                proc.heartbeat({"job": job})
                continue
            last_scan = time.time()
            trials = scan_job(job, key)
            passes = sum(1 for t in trials if t["reward"] == 1)
            proc.heartbeat({"job": job, "passes": passes, "done": sum(t["status"] != "running" for t in trials)})
            if stop_above is not None and passes > stop_above and not stopped:
                stopped = True
                try:
                    os.killpg(p.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
                for _ in range(30):
                    if p.poll() is not None:
                        break
                    await asyncio.sleep(2)
                emit("stage.early_stop", family_id, None, job=job, passes=passes, limit=stop_above)
                break
    finally:
        if p.poll() is None:
            proc.kill_group(p.pid)
        else:
            proc.kill_group(p.pid, grace_s=1)
        proc.unregister(p.pid)
        log.close()
        if mock_plan is None:
            await asyncio.to_thread(_cleanup_job, job, family_id)
    trials = scan_job(job, key)
    for t in trials:
        if t["status"] == "running":
            if stopped:
                t["status"] = "cancelled"
            else:
                t["status"] = "error"     # G02: still running when Harbor exited: replaced, never silently dropped
                t["error"] = f"trial did not finish within the {int(max_s)} s job limit" if timed_out else "trial still running when Harbor exited"
    (JOBS / job / ".pipeline-done.json").write_text(json.dumps({"stopped": stopped, "trials": len(trials), "ts": time.time()}))
    return trials


def _adopt(job: str, key: str, family_id: str | None = None) -> list[dict] | None:
    """A job folder from an earlier attempt of this same step (worker restart or retry): reuse it, never start a duplicate.
    A finished job is reused as is; an interrupted one has its processes and sandboxes killed and its unfinished trials
    become errors (replaced)."""
    d = JOBS / job
    if not d.exists():
        return None
    if not (d / ".pipeline-done.json").exists():
        proc.kill_registered(job=job)
        _cleanup_job(job, family_id)
    trials = scan_job(job, key)
    for t in trials:
        if t["status"] == "running":
            t["status"] = "error"
            t["error"] = "trial interrupted (worker restart); replaced"
    if not (d / ".pipeline-done.json").exists():
        (d / ".pipeline-done.json").write_text(json.dumps({"adopted": True, "trials": len(trials), "ts": time.time()}))
    emit("job.adopted", None, None, job=job, trials=len(trials))
    return trials


async def run_stage(inp: dict) -> dict:
    family_id, version, key = inp["family_id"], int(inp["version"]), inp["model"]
    ctx = inp.get("ctx") or {}
    attempts = int(inp.get("attempts", 4))
    stop_above = inp.get("stop_when_passes_exceed")
    task_path = inp["task_path"]
    billed = MODELS[key][2]
    dr = dryrun_cfg(family_id, ctx)
    label = inp.get("label")
    if dr is not None and key == "oracle" and label == "clean" and (dr.get("script") or {}).get("clean_oracle") == "real":
        dr = None   # the dry run's one optional real Daytona oracle, on the stripped clean package (no model, minutes of Daytona)
    from . import instruction, claude_limit
    bedrock = on_bedrock(key) and dr is None
    claude_model = key in ("haiku", "opus") and not bedrock   # the subscription's Claude-limit rules apply
    lscope = claude_limit.scope_for(family_id)
    effort = ladder_effort(key)
    if claude_model and claude_limit.is_limited(lscope):
        # limitfb: Claude is limited. Haiku/Opus trials cannot be replaced by OpenAI models (Micro1 tiers need them), so the
        # stage starts nothing and hands the workflow a reset time: it waits in a usage_limit hold, then retries the
        # missing trials. Never an inconclusive error hold.
        until = claude_limit.retry_at(lscope)
        emit("stage.limit_wait", family_id, version, model=key, attempts=attempts, until=until, label=label,
             reason="Claude limit flag is set; Haiku/Opus trials wait for the reset")
        return {"family_id": family_id, "version": version, "model": key, "jobs": [], "attempts": attempts, "passes": 0,
                "fails": 0, "unscored": 0, "errors_replaced": 0, "blocked": 0, "cancelled": 0, "decided": 0,
                "limit_reset": until, "early_stopped": False, "snapshots": [], "trials": [], "label": label,
                "short": True, "claude_limited": True, "effort": effort or "default"}
    instruction.guard(family_id, version, Path(task_path), ctx)   # K1: tests always run on the human-written instruction.md
    base = f"{family_id}-v{version}-{key}{'-' + str(label) if label else ''}-{inp.get('round', 1)}"
    reps = int(settings().get("pipeline", {}).get("replacement_rounds", 2))
    max_s = None
    if label == "clean":
        # K2: the stripped package may not run on Daytona at all (Harbor needs the shims there), so this check is bounded
        # and not replaced; its result is recorded on the package (rv oracle on a Docker host is the authoritative run).
        max_s = float(settings().get("pipeline", {}).get("clean_oracle_timeout_min", 20)) * 60
        reps = 0
    all_trials, jobs = [], []
    need = attempts
    poll_s = 2.0 if dr else float(_hcfg().get("poll_s", 30))
    async def one_job(job: str, n: int, lim, passes_so_far: int, snapshot: bool) -> list[dict]:
        trials = _adopt(job, key, family_id)
        if trials is not None:
            return trials
        rid = None
        if billed:
            trial_kind = "eval_luna_trial" if key == "luna" else "eval_sol_trial"
            rid = db.reserve(family_id, f"eval:{key}", db.estimate(trial_kind, n), ctx)
        plan = None
        if dr is not None:
            from . import mock
            plan = mock.harbor_plan(family_id, version, key, label, n, dr, passes_so_far, snapshot=snapshot)
        try:
            return await _run_job(task_path, job, key, n, lim, family_id, plan, poll_s, max_s, snapshot=snapshot, effort=effort,
                                  bedrock=bedrock)
        finally:
            if rid:
                db.settle(rid, sum(t.get("cost_usd") or 0 for t in scan_job(job, key)), family_id, f"eval:{key}")

    # dry-run test knob: "snapshot_mode_seq" = the modes returned by successive reads in this call (the last one repeats),
    # to simulate the setting being changed while a job runs
    mode_seq = list((dr.get("script") or {}).get("snapshot_mode_seq") or []) if dr is not None else []

    def cur_mode() -> str:
        if mode_seq:
            return mode_seq.pop(0) if len(mode_seq) > 1 else mode_seq[0]
        return snapshot_mode()

    nosnap = cur_mode() == "never"
    for rep in range(reps + 1):  # first run plus replacement rounds for errored (infrastructure) trials
        job0 = base if rep == 0 else f"{base}-r{rep}"
        job = job0 + NOSNAP_SUFFIX if nosnap else job0
        jobs.append(job)
        passes_so_far = sum(1 for t in all_trials if t["reward"] == 1)
        lim = None if stop_above is None else max(-1, int(stop_above) - passes_so_far)
        trials = await one_job(job, need, lim, passes_so_far, snapshot=not nosnap)
        # fall back unless the mode is "always" (a job started under "auto" may finish after a switch to "never")
        if not nosnap and cur_mode() != "always" and _all_quota(job, trials):
            # snapshot quota full: re-run the same job without a snapshot, now, in this activity call. The quota-errored
            # trials are not counted (not errors, not replaced); trials of the job that did run are kept.
            kept = [t for t in trials if t["status"] != "error"]
            for t in kept:
                t["job"] = job
            emit("job.archived", family_id, version, job=job, **archive_job(job))
            nosnap = True
            job = job0 + NOSNAP_SUFFIX
            jobs.append(job)
            emit("harbor.snapshot_fallback", family_id, version, job=job0, nosnap_job=job, model=key, label=label,
                 quota_errors=len(trials) - len(kept), trials=need - len(kept), mode="auto")
            kp = sum(1 for t in kept if t["reward"] == 1)
            lim2 = None if stop_above is None else max(-1, int(stop_above) - passes_so_far - kp)
            trials = kept + await one_job(job, need - len(kept), lim2, passes_so_far + kp, snapshot=False)
        stopped_early = stop_above is not None and sum(1 for t in all_trials + trials if t["reward"] == 1) > int(stop_above)
        if len(trials) < need and not stopped_early:
            # G02: attempts that never got a trial folder (Harbor or the worker died first) are errors, replaced like any other
            for i in range(need - len(trials)):
                trials.append({"trial": f"{job}__missing-{i}", "reward": None, "status": "error", "blocked": False, "limit_reset": None,
                               "duration_s": None, "cost_usd": 0.0, "snapshots": [], "gates": None,
                               "error": "trial never started (Harbor exited or the worker restarted first)"})
        for t in trials:
            t.setdefault("job", job)
        all_trials += trials
        arch = archive_job(job)
        emit("job.archived", family_id, version, job=job, **arch)
        for t in trials:
            if t["cost_usd"]:
                emit("cost.recorded", family_id, version,
                     provider="betterrate" if billed else ("bedrock" if bedrock else "claude-subscription"),
                     model=MODELS[key][1] or "oracle", kind=f"eval:{key}", usd=t["cost_usd"], tokens_in=0, tokens_out=0, billed=billed)
        if stop_above is not None and sum(1 for t in all_trials if t["reward"] == 1) > int(stop_above):
            break
        hit = [t for t in trials if t.get("limit_reset")]
        if claude_model and hit:
            # limitfb: the usage limit hit this job. Set the persisted flag and stop here (no replacement rounds while
            # limited); the workflow waits for the reset and reruns the missing trials.
            try:
                claude_limit.mark_limited(lscope, f"harbor:{key}", " ".join(str(t.get("limit_text") or "") for t in hit[:2]),
                                          family_id, reset_iso=max(t["limit_reset"] for t in hit))
            except Exception:
                pass
            break
        retry = [t for t in trials if t["status"] == "error"]
        if retry and all("quota" in str(t.get("error") or "").lower() or _quota_hit(job, t) for t in retry):
            emit("run.finished", family_id, version, model=key, jobs=jobs, attempts=attempts, passes=0, fails=0, unscored=len(retry),
                 blocked=0, cancelled=0, early_stopped=False, snapshots=[], trials=all_trials, quota_full=True)
            raise ApplicationError("Daytona snapshot quota is full", type="QuotaFull", non_retryable=True)
        if not retry:
            break
        need = len(retry)
        for t in retry:
            t["replaced"] = True
    scored = [t for t in all_trials if t["status"] == "scored"]
    passes = sum(t["reward"] == 1 for t in scored)
    fails = sum(t["reward"] == 0 for t in scored)
    blocked = sum(t["blocked"] for t in all_trials)
    out = {
        "family_id": family_id, "version": version, "model": key, "jobs": jobs, "attempts": attempts,
        "passes": passes, "fails": fails,
        "agent_timeouts": sum(1 for t in scored if t.get("agent_timeout")),   # timeout-fail: already counted in fails
        "unscored": sum(t["status"] in ("error", "unscored") and not t.get("replaced") for t in all_trials),
        "errors_replaced": sum(1 for t in all_trials if t.get("replaced")),
        "blocked": blocked,
        "cancelled": sum(t["status"] == "cancelled" for t in all_trials),
        "decided": passes + fails + blocked,
        "limit_reset": max([t["limit_reset"] for t in all_trials if t["limit_reset"]], default=None),
        "early_stopped": stop_above is not None and passes > int(stop_above),
        "snapshots": sorted({s for t in all_trials for s in t["snapshots"]}),
        "trials": all_trials,
        "label": label,
        "effort": effort or "default",
        **({"provider": "bedrock"} if bedrock else {}),
    }
    out["short"] = not out["early_stopped"] and out["decided"] < attempts
    if claude_model and out["short"]:
        # limitfb: a short Haiku/Opus stage while (or because) Claude is limited waits and retries; never inconclusive
        try:
            if claude_limit.is_limited(lscope):
                ra = claude_limit.retry_at(lscope)
                out["limit_reset"] = max(out["limit_reset"] or ra, ra)
                out["claude_limited"] = True
        except Exception:
            pass
    emit("run.finished", family_id, version, **{k: v for k, v in out.items() if k not in ("family_id", "version")})
    return out


async def cleanup_snapshots(inp: dict) -> dict:
    names = set(inp.get("snapshots") or [])
    fid = inp.get("family_id")
    if dryrun_cfg(fid, inp.get("ctx")) is not None:
        names = set()   # mock snapshot names do not exist on Daytona
    deleted = await asyncio.to_thread(delete_snapshots, names) if names else []
    emit("snapshots.deleted", fid, inp.get("version"), deleted=deleted)
    return {"deleted": deleted}


def _family_jobs(fid: str) -> list[str]:
    return sorted(d.name for d in JOBS.iterdir() if d.is_dir() and d.name.startswith(fid + "-v"))


def _job_snapshots(job: str) -> set[str]:
    out = set()
    if _is_nosnap_job(job):
        return out
    for t in _job_trials(job):
        tl = JOBS / job / t / "trial.log"
        if tl.exists():
            out |= set(SNAP_RE.findall(tl.read_text(errors="replace")))
    return out


def cleanup_family_sync(fid: str, keep_version: int = 0) -> dict:
    """G12: on finish or drop. Kills any process left for the family, deletes every sandbox labelled with this family, and
    every snapshot from our trial logs except the final version's. Failures and errors are recorded in family.cleaned
    (ok=false); cleanup_family then fails the activity so Temporal retries it, and the sweeper retries after that."""
    killed = proc.kill_registered(family_id=fid)
    # belt and braces: Harbor or mock processes for this family that are not registered (e.g. from before wave 1)
    try:
        out = subprocess.run(["pgrep", "-f", "--", f"--job-name {fid}-v|dryrun-mock-[a-z]+ {fid}"], capture_output=True, text=True).stdout
        for pid in [int(x) for x in out.split()]:
            if pid != os.getpid():
                try:
                    os.killpg(pid, signal.SIGKILL)
                except Exception:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except Exception:
                        pass
                killed.append(pid)
    except Exception:
        pass
    jobs = _family_jobs(fid)
    real = [j for j in jobs if _is_daytona_job(j)]
    sbx = _empty_result()
    snaps_deleted: list[str] = []
    snap_failures: list[dict] = []
    errors: list[str] = []
    if real:
        try:
            sbx = delete_sandboxes(list_sandboxes(owned_labels(family=fid)))
        except Exception as e:
            errors.append(f"sandboxes: {type(e).__name__}: {e}"[:300])
        keep = set()
        if keep_version:
            for j in real:
                if j.startswith(f"{fid}-v{keep_version}-") and "-clean-" not in j:
                    keep |= _job_snapshots(j)
        names = set().union(*[_job_snapshots(j) for j in real]) - keep
        try:
            snaps_deleted, snap_failures = _delete_snapshots(names)
        except Exception as e:
            errors.append(f"snapshots: {type(e).__name__}: {e}"[:300])
    res = {"jobs": len(jobs), "daytona_jobs": len(real), "killed": killed,
           "sandboxes_found": sbx["found"], "sandboxes_deleted": len(sbx["deleted"]), "sandboxes_gone": len(sbx["gone"]),
           "sandboxes_pending": sbx["pending"], "sandbox_failures": sbx["failed"],
           "snapshots_deleted": snaps_deleted, "snapshot_failures": snap_failures, "kept_version": keep_version,
           "errors": errors, "ok": not (errors or sbx["failed"] or snap_failures)}
    emit("family.cleaned", fid, None, **res)
    return res


async def cleanup_family(inp: dict) -> dict:
    res = await asyncio.to_thread(cleanup_family_sync, inp["family_id"], int(inp.get("keep_version") or 0))
    if not res["ok"]:
        n = len(res["sandbox_failures"]) + len(res["snapshot_failures"])
        raise ApplicationError(f"Daytona clean-up incomplete: {n} delete(s) failed; " + "; ".join(res["errors"])[:500],
                               type="DaytonaCleanupIncomplete")
    return res


SWEPT = RUN / "swept.json"


def _save_swept(done: dict):
    tmp = SWEPT.with_name(SWEPT.name + ".tmp")
    tmp.write_text(json.dumps(done))
    tmp.replace(SWEPT)


def sweep_once() -> dict:
    """Periodic sweeper (G12): the sandboxes of finished (not running) Daytona jobs, found with one server-side label filter,
    and the snapshots of finished families except the final version's. A job is marked swept only when every delete of its
    sandboxes succeeded or returned 404 (snapshots: when none of its snapshot deletes failed), so anything that failed is
    retried on the next run; failures and listing errors are reported in sweeper.cleaned."""
    try:
        done = json.loads(SWEPT.read_text()) if SWEPT.exists() else {}
    except Exception:
        done = {}
    live = proc.live_jobs()
    jobs = [d.name for d in JOBS.iterdir() if d.is_dir() and (d / ".daytona").exists() and d.name not in live
            and (d / ".pipeline-done.json").exists() and not done.get("sbx:" + d.name)]
    res = {"jobs_checked": len(jobs), "jobs_swept": 0, "sandboxes_deleted": 0, "sandboxes_gone": 0, "sandboxes_pending": [],
           "sandbox_failures": [], "snapshots_deleted": [], "snapshot_failures": [], "errors": []}
    if jobs:
        try:
            ours = list_sandboxes(owned_labels())
        except Exception as e:
            ours = None
            res["errors"].append(f"sandbox listing: {type(e).__name__}: {e}"[:300])
        if ours is not None:
            by_job: dict[str, list[dict]] = {}
            for s in ours:
                by_job.setdefault((s.get("labels") or {}).get(LABEL_JOB, ""), []).append(s)
            for j in jobs:
                r = delete_sandboxes(by_job.get(label_value(j), []))
                res["sandboxes_deleted"] += len(r["deleted"])
                res["sandboxes_gone"] += len(r["gone"])
                res["sandboxes_pending"] += r["pending"]
                res["sandbox_failures"] += r["failed"]
                if cleanup_ok(r):
                    done["sbx:" + j] = time.time()
                    res["jobs_swept"] += 1
            _save_swept(done)
    # families that finished: delete snapshots of their non-final versions
    fams = {}
    for d in JOBS.iterdir():
        if not (d.is_dir() and (d / ".daytona").exists()) or done.get("snap:" + d.name):
            continue
        m = re.match(r"(.+)-v(\d+)-", d.name)
        if m:
            fams.setdefault(m.group(1), []).append((int(m.group(2)), d.name))
    snap_jobs: dict[str, set[str]] = {}
    for fid, js in fams.items():
        row = db.family_row(fid)
        if not row or row["status"] not in ("final", "failed", "dropped", "rejected"):
            continue
        keep_v = row["best_version"] if row["status"] == "final" else None
        for v, j in js:
            if j in live:
                continue
            if keep_v is not None and v == keep_v and "-clean-" not in j:
                continue
            snap_jobs[j] = _job_snapshots(j)
    names = set().union(*snap_jobs.values()) if snap_jobs else set()
    bad: set[str] | None = set()
    if names:
        try:
            res["snapshots_deleted"], res["snapshot_failures"] = _delete_snapshots(names)
            bad = {f["name"] for f in res["snapshot_failures"]}
        except Exception as e:
            bad = None
            res["errors"].append(f"snapshot listing: {type(e).__name__}: {e}"[:300])
    if bad is not None:
        for j, ns in snap_jobs.items():
            if not ns & bad:
                done["snap:" + j] = time.time()
    _save_swept(done)
    res["ok"] = not (res["errors"] or res["sandbox_failures"] or res["snapshot_failures"])
    if res["sandboxes_deleted"] or res["snapshots_deleted"] or not res["ok"]:
        emit("sweeper.cleaned", None, None, **res)
    return res
