"""Runs authoring agents headless. Which engine runs is decided per stage ([stages.<name>] in pipeline.toml, snapshotted into
each family's workflow input): design, build and scout default to Claude Code first with Codex on BetterRate as fallback;
revise and repair never use the subscription: `codex` on BetterRate, or the `claude` CLI through the gateway when the stage's
provider is "gateway" (gateway.py). A gateway run that ends on a provider failure (unreachable, rejected, rate limited)
moves on to the stage's next engine and never sets the subscription's Claude-limit flag.

Every agent's full event stream is saved write-once under data/store/agents/, and a cost event is emitted. Billed (Codex)
runs reserve an estimate first (G61). Hitting a Claude usage limit raises UsageLimit with the reset time so the workflow can
wait instead of failing. Each engine gets min(stage timeout, time left in the activity - margin), so Claude plus the Codex
fallback never outlive the activity (G04), and the child process group is always killed in a finally.

G40: each engine attempt runs in the bubblewrap sandbox (sandbox.py) as the user taskbot. The caller says what the step may
write (copied into the run's scratch folder and copied back afterwards) and read (bound read only); the reference library
and the engine binaries are always bound read only. The engine gets only its own credential, as an environment variable:
CLAUDE_CODE_OAUTH_TOKEN for the `claude` CLI, ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN for the `claude` CLI through the gateway,
the BetterRate key (the provider's env_key) plus a minimal generated `codex` config for `codex`. Transcripts and prompts are still
written by the worker to data/store/agents/ (outside the sandbox).
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from temporalio.exceptions import ApplicationError

from .config import BETTERRATE_ONLY, GATEWAY, ROLE_STAGE, SECRETS, STORE, dryrun_cfg, engine_chain, settings, stage_cfg
from .events import emit
from . import db, gateway, proc, rvbuild, sandbox

LIMIT_RE = re.compile(r"(hit your [^\n]*limit|usage limit reached|rate limit reached for)", re.I)
# limitfb: Claude rate-limit errors (stream-json result / API error); checked only on the final result, never on the transcript body
CLAUDE_RATE_RE = re.compile(r'(rate_limit_error|"error"\s*:\s*"rate_limit"|api_error_status"?\s*:\s*429|\b429\b[^\n]{0,60}rate.?limit|ApiRateLimitError)', re.I)
# "resets Nov 29, 5pm (UTC)" and also the date-less "resets 3:07pm (Europe/Berlin)"
RESET_RE = re.compile(r"resets\s+(?:([A-Z][a-z]{2})[a-z]*\s+(\d{1,2}),?\s*(?:at\s+)?)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*\(([^)]+)\)", re.I)
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_reset(text: str, margin_min: int = 5) -> str:
    """Return an ISO time to resume at (the parsed reset + margin); one hour from now if the message has no parsable time."""
    m = RESET_RE.search(text or "")
    now = datetime.now(timezone.utc)
    if m:
        try:
            mon, day, hh, mm, ap, tz = m.groups()
            hh = int(hh) % 12 + (12 if ap.lower() == "pm" else 0)
            zone = ZoneInfo(tz.strip())
            if mon:
                local = datetime(now.year, MONTHS[mon.lower()[:3]], int(day), hh, int(mm or 0), tzinfo=zone)
                if local.astimezone(timezone.utc) < now - timedelta(days=1):
                    local = local.replace(year=now.year + 1)
            else:
                today = now.astimezone(zone)
                local = today.replace(hour=hh, minute=int(mm or 0), second=0, microsecond=0)
                if local.astimezone(timezone.utc) < now - timedelta(minutes=1):
                    local = local + timedelta(days=1)
            return (local.astimezone(timezone.utc) + timedelta(minutes=margin_min)).isoformat()
        except Exception:
            pass
    return (now + timedelta(hours=1)).isoformat()


def _price(model: str) -> tuple[float, float]:
    p = settings().get("prices", {}).get(model, settings().get("prices", {}).get("default", {}))
    return float(p.get("in_per_m", 1.25)), float(p.get("out_per_m", 10.0))


async def _run_streaming(cmd: list[str], cwd: Path, env: dict, out_path: Path, timeout_s: float, family_id: str | None = None) -> int:
    """Run a process in its own group, stream stdout to a write-once file, heartbeat; the group is killed in a finally."""
    rc, _ = await proc.run_logged(cmd, cwd=cwd, env=env, out_path=out_path, timeout_s=timeout_s, kind="agent", family_id=family_id)
    return rc


CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def claude_argv(binary: str, model: str, effort: str | None = None, extra: list[str] | None = None) -> list[str]:
    cmd = [binary, "-p", "--output-format", "stream-json", "--verbose", "--model", model, "--permission-mode", "bypassPermissions"]
    if effort and str(effort) in CLAUDE_EFFORTS:
        cmd += ["--effort", str(effort)]
    return cmd + list(extra or [])


def claude_env(provider: str = "") -> tuple[dict, dict]:
    """(secrets, plain env) for one `claude` CLI run: the subscription token, or the gateway's URL and token for this run."""
    if gateway.is_gateway(provider):
        return gateway.run_env(), {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    return {"CLAUDE_CODE_OAUTH_TOKEN": SECRETS.get("CLAUDE_CODE_OAUTH_TOKEN", "")}, {}


def _cmd(engine: str, model: str, prompt: str, cwd: Path, codex_sandbox: str | None, effort: str | None,
         provider: str = "") -> tuple[list[str], dict]:
    env = dict(os.environ)
    env["HOME"] = "/home/coder"
    env["PATH"] = "/home/coder/.local/bin:/opt/pipeline-tools/node/bin:/home/coder/.npm-global/bin:" + env.get("PATH", "")
    if engine == "claude":
        for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", *gateway.RUN_VARS):
            env.pop(k, None)
        secrets, plain = claude_env(provider)
        env.update(secrets)
        env.update(plain)
        if gateway.is_gateway(provider):
            import tempfile   # a config folder of its own, so the host's `claude` login is never used for this run
            env["CLAUDE_CONFIG_DIR"] = tempfile.mkdtemp(prefix="pl-claude-gw-")
        cmd = claude_argv("claude", model, effort)
    else:
        env["OPENAI_BASE_URL"] = SECRETS.get("OPENAI_BASE_URL", "")
        env["OPENAI_API_KEY"] = SECRETS.get("OPENAI_API_KEY", "")
        cmd = ["codex", "exec", "--json", "--model", model]
        if effort:
            cmd += ["-c", f"model_reasoning_effort={effort}"]
        if codex_sandbox:
            env["PATH"] = "/opt/pipeline-tools/node/bin:" + env["PATH"]
            cmd += ["--sandbox", codex_sandbox]
        else:
            cmd += ["--dangerously-bypass-approvals-and-sandbox"]
        cmd += ["--skip-git-repo-check", "-C", str(cwd), "-"]
    pf = host_prompt_file(prompt)
    env["PL_PROMPT_FILE"] = str(pf)
    return stdin_wrap(cmd, pf), env


CODEX_BIN = "/home/coder/.npm-global/bin/codex"

# The prompt never goes on a command line: an agent that runs `ps | grep <word from its prompt> | xargs kill` would match and
# kill its own engine (it happened). The engine reads it from stdin, redirected from a file by a tiny sh wrapper that execs it.
PROMPT_IN_SBX = "/home/agent/.pipeline-prompt.md"   # sandbox home (pipeline-sbx HOME_IN)
_STDIN_WRAP = 'exec "$@" < "$0"'


def stdin_wrap(cmd: list[str], prompt_path: str | Path) -> list[str]:
    """cmd with its stdin redirected from prompt_path (sh execs cmd, so only cmd's own argv stays in ps)."""
    return ["/bin/sh", "-c", _STDIN_WRAP, str(prompt_path), *cmd]


def sandbox_prompt(run: "sandbox.Run", prompt: str) -> str:
    """Write the prompt into the sandbox home; returns its path inside the sandbox."""
    if getattr(run, "plain", False):
        (run.dir / "home" / ".prompt.md").write_text(prompt or "")
        return rvbuild.SBX_HOME + "/.prompt.md"
    (run.dir / "home" / ".pipeline-prompt.md").write_text(prompt or "")
    return PROMPT_IN_SBX


def host_prompt_file(prompt: str) -> Path:
    """A private temp file with the prompt, for unsandboxed runs (the caller deletes it)."""
    import tempfile
    fd, p = tempfile.mkstemp(prefix="pl-prompt-", suffix=".md")
    with os.fdopen(fd, "w") as f:
        f.write(prompt or "")
    return Path(p)


OPENCODE_MAX_OUTPUT = "64000"   # tokens per reply of an opencode session


def _sandbox_cmd(engine: str, model: str, prompt: str, cwd: str, codex_sandbox: str | None, effort: str | None,
                 run: "sandbox.Run", provider: str = "") -> tuple[list[str], dict, dict]:
    """Engine command line inside the sandbox, the credential it gets (as environment variables, through the run's
    secrets file) and any plain environment it needs."""
    if engine == "opencode":
        # rv_build: an opencode session in the version folder at its real path; rv finds it by that path afterwards
        run.setup_opencode()
        cmd = ["/opt/sbx/bin/opencode", "run", "--format", "json", "--auto", "-m", model, "--dir", str(cwd)]
        if getattr(run, "title", None):
            cmd += ["--title", run.title]
        # opencode caps a reply at 32,000 tokens by default; a build that writes a large file in one reply ended there
        return stdin_wrap(cmd, sandbox_prompt(run, prompt)), rvbuild.credentials(), {"OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX": OPENCODE_MAX_OUTPUT}
    if engine == "claude":
        run.setup_claude()
        secrets, plain = claude_env(provider)
        return stdin_wrap(claude_argv("/opt/sbx/bin/claude", model, effort), sandbox_prompt(run, prompt)), secrets, plain
    key = run.setup_codex()
    cmd = [CODEX_BIN, "exec", "--json", "--model", model]
    if effort:
        cmd += ["-c", f"model_reasoning_effort={effort}"]
    # Codex's own Linux sandbox nests inside bwrap (checked): workspace-write keeps the scout's and QC's commands off the network
    cmd += ["--sandbox", codex_sandbox] if codex_sandbox else ["--dangerously-bypass-approvals-and-sandbox"]
    cmd += ["--skip-git-repo-check", "-C", str(cwd), "-"]
    return stdin_wrap(cmd, sandbox_prompt(run, prompt)), {key: SECRETS.get(key) or SECRETS.get("OPENAI_API_KEY", "")}, {}


async def _run_sandboxed(role: str, engine: str, model: str, prompt: str, cwd: Path, codex_sandbox: str | None, effort,
                         out: Path, budget: float, family_id: str, version, mounts: dict | None, dr: dict | None,
                         provider: str = "") -> tuple[int, str, list]:
    """One engine attempt in a fresh sandbox run: copy in, run, copy back, delete the run. Returns (rc, transcript, sync errors)."""
    m = mounts or {"rw": [(cwd, str(cwd), {})]}
    run = sandbox.Run(role, family_id, f"v{version or 0}-{engine}")
    run.plain = engine == "opencode" and role.startswith("build-")
    try:
        for host, dst, opts in m.get("rw", []):
            run.add_rw(Path(host) if host else None, dst, **(opts or {}))
        for item in m.get("ro", []):
            run.add_ro(*item) if isinstance(item, (tuple, list)) else run.add_ro(item)
        if engine == "opencode" and role.startswith("build-"):
            # the family's own opencode data folder (sessions db + snapshots), copied in and copied back like the version folder
            run.add_rw(rvbuild.data_dir(family_id), rvbuild.DATA_IN_SBX)
            run.title = f"{role.replace('build-', '').capitalize()} version {version or 0}"   # recorded with the session
        if not run.plain:
            run.add_library()
        run.add_tools()
        work = str(m.get("cwd") or cwd)
        if dr is not None:
            from . import mock
            cmd, ro = mock.sandbox_argv(role, family_id, version, engine, model, dr, m.get("mock"))
            for src, dst in ro:
                run.add_ro(src, dst)
            secrets, plain = {}, {}
        else:
            cmd, secrets, plain = _sandbox_cmd(engine, model, prompt, work, codex_sandbox, effort, run, provider)
        rc, _ = await run.run(cmd, cwd=work, out_path=out, timeout_s=budget, kind="agent", family_id=family_id,
                              env=plain, secrets=secrets, net=m.get("net", True))
        errs = await proc.in_thread(run.sync, kind="copy back")
        return rc, out.read_text(errors="replace"), errs
    finally:
        await proc.in_thread(run.cleanup, kind="cleanup")


async def run_agent(role: str, family_id: str, version: int | None, prompt: str, cwd: Path, timeout_s: int | None = None,
                    codex_sandbox: str | None = None, ctx: dict | None = None, mounts: dict | None = None) -> dict:
    """Run one authoring agent to completion. Returns {ok, engine, model, result, transcript}.

    codex_sandbox: when set (e.g. "workspace-write"), Codex runs with --sandbox <value> confined to cwd
    instead of --dangerously-bypass-approvals-and-sandbox (used by the research scout).
    mounts (G40): {"rw": [(host_dir, sandbox_path, {"sync": bool, "delete": bool, "exclude": [...]})],
                   "ro": [path | (host_path, sandbox_path)], "cwd": sandbox_path, "net": bool, "mock": {...}}."""
    stage = ROLE_STAGE.get(role, "build")
    cfg = stage_cfg(stage, ctx)
    chain = engine_chain(cfg) or [("claude", "opus", "")]
    dr = dryrun_cfg(family_id, ctx)
    if dr is not None:
        # dry runs use mock engines: the provider makes no difference there, so the scenarios behave as before
        plain = []
        for e, m, _ in chain:
            if not plain or plain[-1] != (e, m, ""):
                plain.append((e, m, ""))
        chain = plain
    if stage in BETTERRATE_ONLY:   # never the subscription: `codex` on BetterRate or `claude` through the gateway
        from .config import FAILOVER_DEFAULT, FAILOVER_MODEL
        chain = [c for c in chain if c[0] == "codex" or (c[0] == "claude" and c[2] == GATEWAY)] \
            or [("codex", cfg.get("model") if cfg.get("engine") == "codex" and cfg.get("model")
                 else FAILOVER_MODEL.get(stage, FAILOVER_DEFAULT), "")]
    # rv_build: a family scaffolded by rv builds, repairs and revises only as recorded opencode sessions (no other engine may
    # write its task files, or the rv record would not show who wrote them)
    rv_family = stage in rvbuild.STAGES and role.startswith("build-") and rvbuild.is_rv_family(family_id)
    if rv_family:
        if not sandbox.required():
            raise ApplicationError("rv_build needs the agent sandbox ([sandbox] enabled)", type="RvBuildConfig", non_retryable=True)
        chain = [("opencode", rvbuild.marker(family_id).get("model") or rvbuild.cfg()["model"], "")]
    # rv_build design_model: the design step of an rv family on the same provider as its builds (an ordinary, unrecorded
    # agent run in the family folder; nothing of it enters the task's rv record)
    if stage == "design" and rvbuild.cfg().get("design_model") and rvbuild.is_rv_family(family_id) and sandbox.required():
        chain = [("opencode", rvbuild.cfg()["design_model"], "")]
    # limitfb: while the Claude-limit flag is set, a `claude` stage runs on its `codex` fallback straight away (no subscription attempt).
    # The flag is about the subscription: `claude` through the gateway is not affected by it.
    from . import claude_limit
    lscope = claude_limit.scope_for(family_id)
    fallback_reason = None
    if any(e == "claude" and not p for e, _, p in chain) and claude_limit.failover_active(lscope):
        rest = _failover_chain(chain, stage)
        if rest[:1] != chain[:1]:
            fallback_reason = "claude_limited"
        chain = rest
    stage_timeout = float(cfg.get("timeout_min") or 240) * 60
    if timeout_s:
        stage_timeout = min(stage_timeout, timeout_s)
    adir = STORE / "agents" / family_id
    adir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    limit_reset = None
    last = {}
    i = 0
    while i < len(chain):
        engine, model, prov = chain[i]
        i += 1
        gw = prov == GATEWAY
        billed = engine in ("codex", "api") and not gw
        out = adir / f"{role}-v{version or 0}-{stamp}-{engine}{'-gateway' if gw else ''}.jsonl"
        attempt = {"engine": engine, "model": model, "stage": stage, "provider": prov or None, "mock": dr is not None,
                   "sandboxed": sandbox.sbx_settings()["enabled"], "engine_used": engine, "configured_engine": cfg.get("engine"),
                   "fallback_reason": fallback_reason if i > 1 or engine != "claude" else None}
        if gw and not gateway.configured():
            # nothing to run against: say so and move on to the stage's next engine
            last = {"ok": False, **attempt, "result": f"gateway not configured ({gateway.env_file()})", "transcript": None,
                    "duration_s": 0, "sync_errors": []}
            emit("agent.finished", family_id, version, role=role, **{k: v for k, v in last.items() if k != "result"},
                 result_tail=last["result"], limit_hit=False, gateway_error="unavailable")
            fallback_reason = "gateway_unavailable"
            continue
        save_prompt(out, prompt, role=role, engine=engine, model=model, family_id=family_id, version=version, cwd=cwd,
                    provider=prov or None)
        budget = proc.deadline_s(margin_s=600, cap_s=stage_timeout)   # G04: bounded by what is left of the activity
        rid = None
        if billed:
            # G61: reserve first; a blocked budget is a "budget" hold on the family, never a fallback to Claude.
            rid = db.reserve(family_id, f"agent:{role}", db.estimate("agent_codex"), ctx)
        t0 = time.time()
        usd, result_text, text, rc, is_error = 0.0, "", "", -1, True
        sync_errs = []
        try:
            mock_limit = None
            if dr is not None and engine == "claude":
                from . import mock
                mock_limit = mock.claude_limit_text(role, family_id, dr)
            if mock_limit is not None:
                # dry run: Claude answers with the weekly-limit message (no process, no model)
                text = json.dumps({"type": "result", "result": mock_limit, "is_error": True, "total_cost_usd": 0, "usage": {}}) + "\n"
                with out.open("x") as f:
                    f.write(text)
                rc = 1
            elif sandbox.required():
                rc, text, sync_errs = await _run_sandboxed(role, engine, model, prompt, cwd, codex_sandbox, cfg.get("effort"),
                                                           out, budget, family_id, version, mounts, dr, prov)
                if sync_errs:
                    rc = rc or -2
                if engine == "opencode" and dr is None and role.startswith("build-"):
                    traces = await proc.in_thread(rvbuild.write_traces, family_id, cwd, kind="rv export")
                    emit("rv.traces", family_id, version, role=role, **traces)
                    if not traces.get("ok"):
                        rc = rc or -3      # a step that is not in the rv record does not count as built in rv
                        text += "\n" + json.dumps({"type": "error", "error": {"message": "rv session export failed: "
                                                                               + str(traces.get("error") or "no sessions found")}}) + "\n"
            elif dr is not None:
                from . import mock
                rc, text = await mock.agent(role, family_id, version, cwd, out, engine, model, dr)
            else:
                cmd, env = _cmd(engine, model, prompt, cwd, codex_sandbox, cfg.get("effort"), prov)
                try:
                    rc = await _run_streaming(cmd, cwd, env, out, budget, family_id)
                finally:
                    Path(env["PL_PROMPT_FILE"]).unlink(missing_ok=True)
                    if env.get("CLAUDE_CONFIG_DIR", "").startswith("/tmp/pl-claude-gw-"):
                        import shutil
                        shutil.rmtree(env["CLAUDE_CONFIG_DIR"], ignore_errors=True)
                text = out.read_text(errors="replace")
            result_text, usd, tin, tout, is_error = _summarise(engine, text)
            if billed:
                pin, pout = _price(model)
                usd = tin / 1e6 * pin + tout / 1e6 * pout
            if dr is None:
                emit("cost.recorded", family_id, version, provider=_provider_name(engine, prov), model=model,
                     kind=f"agent:{role}", usd=round(usd or 0, 6), tokens_in=tin, tokens_out=tout, billed=billed)
        finally:
            if rid:
                db.settle(rid, usd if dr is None else 0.0, family_id, f"agent:{role}")
        limit_like = engine == "claude" and (bool(LIMIT_RE.search(result_text or "")) or bool(LIMIT_RE.search(text[-4000:]))
                                             or (is_error and bool(CLAUDE_RATE_RE.search(result_text or ""))))
        hit_limit = limit_like and not gw          # only the subscription's limit sets the Claude-limit flag
        gw_error = None
        if gw and (rc != 0 or is_error):
            gw_error = "limited" if limit_like else ("provider" if gateway_failed(text) else None)
        last = {"ok": rc == 0 and not is_error and not limit_like, **attempt, "result": (result_text or "")[-6000:],
                "transcript": str(out), "duration_s": int(time.time() - t0), "sync_errors": sync_errs}
        emit("agent.finished", family_id, version, role=role, **{k: v for k, v in last.items() if k != "result"},
             result_tail=last["result"][-1500:], limit_hit=hit_limit, **({"gateway_error": gw_error} if gw_error else {}))
        if gw_error:
            # the gateway did not serve this run: the stage's next engine takes over (the subscription flag is untouched)
            fallback_reason = "gateway_limited" if gw_error == "limited" else "gateway_error"
            continue
        if hit_limit:
            limit_text = (result_text or "") + "\n" + text[-4000:]
            limit_reset = parse_reset(limit_text, margin_min=0 if lscope == "dryrun" else 5)
            # limitfb: set the persisted flag (queue gate, failover, ladder waits) and fail over to Codex now
            try:
                claude_limit.mark_limited(lscope, f"agent:{role}", limit_text, family_id, reset_iso=limit_reset)
            except Exception:
                pass
            if claude_limit.cfg().get("enabled", True) and claude_limit.cfg().get("failover", True):
                rest = _failover_chain(chain[i:], stage)
                chain = chain[:i] + rest
                fallback_reason = "claude_limited"
            continue
        return last   # as before: only a usage limit (or a gateway failure) moves on to the stage's fallback engine
    if limit_reset:
        raise ApplicationError("All agent engines hit usage limits", limit_reset, type="UsageLimit", non_retryable=True)
    return last


def _provider_name(engine: str, provider: str) -> str:
    if provider == GATEWAY:
        return "gateway"
    if engine in ("codex", "api"):
        return "betterrate"
    return "bedrock" if engine == "opencode" else "claude-subscription"


GATEWAY_FAIL_STATUS = {401, 403, 404, 408, 429}


def gateway_failed(text: str) -> bool:
    """True when a `claude` CLI stream through the gateway ended because the gateway did not serve it: the final result
    carries a provider error (status or message), or the run ended while the `claude` CLI was still retrying the API."""
    final, retrying = None, False
    for line in (text or "").splitlines():
        try:
            o = json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict):
            continue
        if o.get("type") == "result":
            final, retrying = o, False
        elif o.get("type") == "system" and o.get("subtype") == "api_retry":
            retrying = True
        elif o.get("type") in ("assistant", "user"):
            retrying = False
    if final is None:
        return retrying
    try:
        st = int(final.get("api_error_status") or 0)
    except (TypeError, ValueError):
        st = 0
    if st in GATEWAY_FAIL_STATUS or st >= 500:
        return True
    return bool(final.get("is_error")) and bool(gateway.CLAUDE_FAIL_RE.search(str(final.get("result") or "")))


def _failover_chain(chain: list[tuple[str, str, str]], stage: str) -> list[tuple[str, str, str]]:
    """chain without the subscription's `claude` entries (`claude` through the gateway stays); if no `codex` entry is left, the stage's
    default `codex` model (BetterRate)."""
    from .config import FAILOVER_DEFAULT, FAILOVER_MODEL
    out = [(e, m, p) for e, m, p in chain if not (e == "claude" and p != GATEWAY)]
    if not any(e == "codex" for e, _, _ in out):
        out.append(("codex", FAILOVER_MODEL.get(stage, FAILOVER_DEFAULT), ""))
    return out


def save_prompt(transcript: Path, prompt: str, **meta) -> Path | None:
    """The prompt next to its transcript, write-once: <same stem>.prompt.md (never fails the run)."""
    name = transcript.name
    p = transcript.with_name((name[:-len(".jsonl")] if name.endswith(".jsonl") else transcript.stem) + ".prompt.md")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        head = "".join(f"<!-- {k}: {v} -->\n" for k, v in meta.items() if v is not None)
        with p.open("x", encoding="utf-8") as f:
            f.write(head + "\n" + (prompt or ""))
        os.chmod(p, 0o444)
        return p
    except FileExistsError:
        return p
    except Exception:
        return None


def _summarise(engine: str, text: str):
    """Pull the final message, cost and token counts out of a JSONL agent stream."""
    result, usd, tin, tout, is_error = "", 0.0, 0, 0, False
    for line in text.splitlines():
        try:
            o = json.loads(line)
        except Exception:
            continue
        if engine == "claude" and o.get("type") == "result":
            result = str(o.get("result") or "")
            usd = float(o.get("total_cost_usd") or 0)
            u = o.get("usage") or {}
            tin = int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0))
            tout = int(u.get("output_tokens", 0))
            is_error = bool(o.get("is_error"))
        if engine == "opencode":
            part = o.get("part") or {}
            if o.get("type") == "text" and part.get("text"):
                result = str(part["text"])
            if o.get("type") == "step_finish":
                tk = part.get("tokens") or {}
                cache = tk.get("cache") or {}
                tin += int(tk.get("input", 0)) + int(cache.get("read", 0)) + int(cache.get("write", 0))
                tout += int(tk.get("output", 0)) + int(tk.get("reasoning", 0))
                usd += float(part.get("cost") or 0)
            if o.get("type") == "error":
                is_error = True
                result = json.dumps(o.get("error") or o)[:2000]
        if engine in ("codex", "api"):
            if o.get("type") in ("turn.completed",) and o.get("usage"):
                u = o["usage"]
                tin += int(u.get("input_tokens", 0))
                tout += int(u.get("output_tokens", 0))
            if o.get("type") == "item.completed" and (o.get("item") or {}).get("type") in ("agent_message", "assistant_message"):
                result = str(o["item"].get("text") or result)
            if o.get("type") in ("error", "turn.failed"):
                is_error = True
                result = json.dumps(o)[:2000]
    return result, usd, tin, tout, is_error
