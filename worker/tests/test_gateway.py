"""The model gateway as a provider for the pipeline's own model work (gateway.py and its callers), with the gateway mocked:
no test here reaches the network, the database, Kafka or the live data folders."""
import ast
import asyncio
import json
from pathlib import Path

import pytest

from pipeline_worker import agents, config, events, gateway, harbor_runs, qc, sandbox

GW_URL = "https://gw-test.example.net/gateway"
GW_TOKEN = "gw-test-token-0123456789"
OPENAI_SIDE = "https://gw-test.example.net/gateway/api/v1"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Events go to a list; the gateway env file, the store and the sandbox folders are temporary."""
    sent = []
    monkeypatch.setattr(events, "emit_payload", lambda t, f, v, i, p: sent.append((t, f, v, p)) or {})
    envf = tmp_path / "gateway.env"
    envf.write_text(f"GATEWAY_ANTHROPIC_BASE_URL={GW_URL}\nGATEWAY_OPENAI_BASE_URL={OPENAI_SIDE}\nGATEWAY_TOKEN={GW_TOKEN}\n")
    monkeypatch.setattr(gateway, "env_file", lambda: envf)
    monkeypatch.setattr(agents, "STORE", tmp_path / "store")
    monkeypatch.setattr(sandbox, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(sandbox, "SECRETS_DIR", tmp_path / "secrets")
    (tmp_path / "runs").mkdir()
    return sent


def _settings(monkeypatch, module, data):
    monkeypatch.setattr(module, "settings", lambda: data)


# ---------------------------------------------------------------------------------------------- guard: model trials
def _dirty_environ(monkeypatch):
    monkeypatch.setenv("GATEWAY_TOKEN", GW_TOKEN)
    monkeypatch.setenv("GATEWAY_ANTHROPIC_BASE_URL", GW_URL)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", GW_URL)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", GW_TOKEN)
    monkeypatch.setenv("SOME_TOOL_TOKEN", "prefix-" + GW_TOKEN)
    monkeypatch.setenv("SOME_PROXY", "https://GW-TEST.example.net/x")
    monkeypatch.setenv("KEEP_ME", "unrelated")


def _assert_clean(env: dict):
    for k, v in env.items():
        assert not k.startswith("GATEWAY_"), k
        assert k not in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"), k
        assert GW_TOKEN not in str(v), k
        assert "gw-test.example.net" not in str(v).lower(), k


def test_harbor_env_never_carries_the_gateway(monkeypatch):
    _dirty_environ(monkeypatch)
    _settings(monkeypatch, harbor_runs, {"harbor": {}})
    monkeypatch.setattr(harbor_runs, "SECRETS", {"OPENAI_BASE_URL": OPENAI_SIDE, "OPENAI_API_KEY": GW_TOKEN,
                                                 "CLAUDE_CODE_OAUTH_TOKEN": "sub-token", "DAYTONA_API_KEY": "d"})
    env = harbor_runs._harbor_env()
    _assert_clean(env)
    assert env["KEEP_ME"] == "unrelated" and env["CLAUDE_CODE_OAUTH_TOKEN"] == "sub-token" and env["DAYTONA_API_KEY"] == "d"
    assert "OPENAI_BASE_URL" not in env and "OPENAI_API_KEY" not in env   # pointed at the gateway: dropped, the trial fails


def test_harbor_env_on_bedrock_is_clean_too(monkeypatch, tmp_path):
    _dirty_environ(monkeypatch)
    bed = tmp_path / "bedrock.env"
    bed.write_text("AWS_BEARER_TOKEN_BEDROCK=bed-token\nAWS_REGION=test-region-1\n")
    _settings(monkeypatch, harbor_runs, {"harbor": {"claude_ladder_provider": "bedrock", "bedrock_env_file": str(bed)}})
    monkeypatch.setattr(harbor_runs, "SECRETS", {"CLAUDE_CODE_OAUTH_TOKEN": "sub-token"})
    env = harbor_runs._harbor_env(bedrock=True)
    _assert_clean(env)
    assert env["AWS_BEARER_TOKEN_BEDROCK"] == "bed-token" and env["AWS_REGION"] == "test-region-1"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_harbor_env_without_gateway_file_still_drops_the_run_variables(monkeypatch, tmp_path):
    monkeypatch.setattr(gateway, "env_file", lambda: tmp_path / "missing.env")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example/x")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "t")
    monkeypatch.setenv("GATEWAY_TOKEN", "t")
    _settings(monkeypatch, harbor_runs, {"harbor": {}})
    monkeypatch.setattr(harbor_runs, "SECRETS", {})
    env = harbor_runs._harbor_env()
    assert not {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "GATEWAY_TOKEN"} & set(env)


def test_every_harbor_process_gets_the_scrubbed_environment():
    tree = ast.parse(Path(harbor_runs.__file__).read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr in ("Popen", "run", "call", "check_call", "check_output", "create_subprocess_exec")]
    assert calls
    for c in calls:
        env = next((k.value for k in c.keywords if k.arg == "env"), None)
        argv = ast.unparse(c.args[0]) if c.args else ""
        if "cmd" in argv or "HARBOR" in argv:
            assert env is not None and "_harbor_env" in ast.unparse(env), ast.unparse(c)


def test_claude_limit_probe_never_uses_the_gateway(monkeypatch):
    from pipeline_worker import claude_limit
    _dirty_environ(monkeypatch)
    seen = {}

    async def fake_exec(*argv, **kw):
        seen.update(kw["env"])
        raise RuntimeError("stop")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(RuntimeError):
        asyncio.run(claude_limit._probe_real())
    _assert_clean(seen)


# ---------------------------------------------------------------------------------------------- Bedrock ladder option
def test_bedrock_ladder_is_off_by_default(monkeypatch):
    _settings(monkeypatch, harbor_runs, {"harbor": {}})
    assert harbor_runs.claude_ladder_provider() == "subscription"
    assert not harbor_runs.on_bedrock("haiku") and not harbor_runs.on_bedrock("luna")
    assert harbor_runs.ladder_model("opus") == "anthropic/claude-opus-5-5"


def test_model_cohorts_request_all_slots(monkeypatch):
    _settings(monkeypatch, harbor_runs, {"harbor": {}})
    for key, attempts in [("luna", 4), ("haiku", 4), ("sol", 8), ("opus", 4), ("astra", 4)]:
        cmd = harbor_runs._cmd("/t", "job", key, attempts)
        assert cmd[cmd.index("-k") + 1] == cmd[cmd.index("-n") + 1] == str(attempts)
        if key == "astra":
            assert cmd[cmd.index("-a") + 1] == "codex"
            assert cmd[cmd.index("-m") + 1] == "openai/gpt-6.3-astra"


def test_bedrock_ladder_command(monkeypatch, tmp_path):
    bed = tmp_path / "bedrock.env"
    bed.write_text("AWS_BEARER_TOKEN_BEDROCK=x\nAWS_REGION=test-region-1\n")
    _settings(monkeypatch, harbor_runs, {"harbor": {"claude_ladder_provider": "bedrock", "bedrock_env_file": str(bed)}})
    assert harbor_runs.on_bedrock("haiku") and harbor_runs.on_bedrock("opus") and not harbor_runs.on_bedrock("sol")
    c = harbor_runs._cmd("/t", "job", "haiku", 4, bedrock=True)
    assert c[c.index("-m") + 1] == "bedrock/global.anthropic.claude-haiku-5-5"
    assert "bedrock-runtime.test-region-1.amazonaws.com" in c
    c = harbor_runs._cmd("/t", "job", "sol", 8, bedrock=False)
    assert c[c.index("-m") + 1] == "openai/gpt-6.1-sol" and not any("bedrock" in x for x in c)


def test_bedrock_ladder_needs_its_credentials(monkeypatch, tmp_path):
    (tmp_path / "b.env").write_text("AWS_REGION=r\n")
    _settings(monkeypatch, harbor_runs, {"harbor": {"claude_ladder_provider": "bedrock", "bedrock_env_file": str(tmp_path / "b.env")}})
    with pytest.raises(Exception, match="AWS_BEARER_TOKEN_BEDROCK"):
        harbor_runs.bedrock_env()


def test_bedrock_trial_never_sets_the_subscription_limit(tmp_path):
    job = tmp_path / "job"
    for marked in (False, True):
        t = job / f"job__t{int(marked)}"
        (t / "agent").mkdir(parents=True)
        (t / "agent" / "claude-code.txt").write_text("You've hit your weekly limit · resets 3am (UTC)")
        (job / harbor_runs.BEDROCK_MARK).unlink(missing_ok=True)
        if marked:
            (job / harbor_runs.BEDROCK_MARK).write_text("")
        r = harbor_runs.classify_trial(t, "haiku")
        assert bool(r["limit_reset"]) is (not marked)


# ---------------------------------------------------------------------------------------------- stage config
def _no_db(monkeypatch, saved=None):
    monkeypatch.setattr(config, "_db_setting", lambda k: json.dumps(saved) if saved is not None else None)


def test_stage_cfg_keeps_claude_through_the_gateway_for_qc_revise_repair(monkeypatch):
    _no_db(monkeypatch)
    ctx = {"stages": {n: {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                          "fallback": ["claude:opus", "claude@gateway:claude-opus-5-5", "codex:gpt-6.2-sol"]}
                      for n in ("qc", "revise", "repair")}}
    for n in ("qc", "revise", "repair"):
        c = config.stage_cfg(n, ctx)
        assert c["engine"] == "claude" and c["provider"] == "gateway"
        assert c["fallback"] == ["claude@gateway:claude-opus-5-5", "codex:gpt-6.2-sol"]   # never the subscription


def test_stage_cfg_still_refuses_the_subscription_for_qc(monkeypatch):
    _no_db(monkeypatch)
    c = config.stage_cfg("qc", {"stages": {"qc": {"engine": "claude", "model": "opus", "fallback": ["claude"]}}})
    assert c["engine"] == "codex" and c["fallback"] == [] and c["provider"] == ""
    c = config.stage_cfg("qc", {"stages": {"qc": {"engine": "codex", "provider": "gateway", "model": "gpt-6.1-sol"}}})
    assert c["engine"] == "codex" and c["provider"] == ""   # the gateway has no codex engine


def test_engine_chain_carries_the_provider(monkeypatch):
    monkeypatch.setattr(config, "settings", lambda: {"agents": {"claude_model": "opus", "codex_model": "gpt-6.1-sol"}})
    chain = config.engine_chain({"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                 "fallback": ["claude:opus", "claude@gateway", "codex", "api@gateway:m"]})
    assert chain == [("claude", "claude-opus-5-5", "gateway"), ("claude", "opus", ""), ("claude", "opus", "gateway"),
                     ("codex", "gpt-6.1-sol", ""), ("api", "m", "gateway")]


def test_a_saved_version_without_provider_means_the_usual_provider(monkeypatch):
    toml = {"stages": {"qc": {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5"},
                       "analyze": {"engine": "api", "provider": "gateway", "model": "claude-opus-5-5"}},
            "health": {"provider": "gateway", "model": "claude-opus-5-5"}}
    monkeypatch.setattr(config, "settings", lambda: toml)
    _no_db(monkeypatch)
    eff = config.effective_stages()
    assert eff["qc"]["provider"] == "gateway" and eff["analyze"]["provider"] == "gateway"
    assert config.extra_setting("health")["provider"] == "gateway"
    saved = {"stages": {"qc": {"engine": "codex", "model": "gpt-6.2-sol"}, "analyze": {"timeout_min": 5}},
             "health": {"model": "gpt-6.1-sol"}}
    _no_db(monkeypatch, saved)
    eff = config.effective_stages()
    assert (eff["qc"]["engine"], eff["qc"]["provider"]) == ("codex", "")
    assert eff["analyze"]["provider"] == "gateway"   # no engine in that layer: the provider stays
    h = config.extra_setting("health")
    assert (h["model"], h["provider"]) == ("gpt-6.1-sol", "")


# ---------------------------------------------------------------------------------------------- agent runs
class FakeRun:
    def __init__(self, tmp):
        self.dir = tmp
        (tmp / "home").mkdir(parents=True, exist_ok=True)
        self.plain = False

    def setup_claude(self):
        pass


def test_sandboxed_claude_run_gets_the_gateway_only(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "SECRETS", {"CLAUDE_CODE_OAUTH_TOKEN": "sub-token", "OPENAI_API_KEY": "br"})
    cmd, secrets, plain = agents._sandbox_cmd("claude", "claude-opus-5-5", "p", "/work", None, "high", FakeRun(tmp_path), "gateway")
    assert secrets == {"ANTHROPIC_BASE_URL": GW_URL, "ANTHROPIC_AUTH_TOKEN": GW_TOKEN}
    assert plain == {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    assert "--effort" in cmd and GW_TOKEN not in " ".join(cmd) and GW_URL not in " ".join(cmd)
    _, secrets, plain = agents._sandbox_cmd("claude", "opus", "p", "/work", None, None, FakeRun(tmp_path), "")
    assert secrets == {"CLAUDE_CODE_OAUTH_TOKEN": "sub-token"} and plain == {}


def test_gateway_credentials_reach_the_sandbox_only_through_the_secrets_file(tmp_path, monkeypatch):
    seen = {}

    async def fake_run_logged(cmd, **kw):
        path = cmd[cmd.index("--secrets-file") + 1]
        seen["secrets"] = json.loads(Path(path).read_text())
        seen["argv"] = cmd
        seen["env"] = kw["env"]
        return 0, False
    monkeypatch.setattr(sandbox.proc, "run_logged", fake_run_logged)
    run = sandbox.Run("qc", "fam", "t")
    asyncio.run(run.run(["/opt/sbx/bin/claude"], cwd="/work", out_path=tmp_path / "o.jsonl", timeout_s=60, kind="qc",
                        family_id="fam", env={"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}, secrets=gateway.run_env()))
    spec = (run.dir / "spec.json").read_text()
    assert seen["secrets"] == {"ANTHROPIC_BASE_URL": GW_URL, "ANTHROPIC_AUTH_TOKEN": GW_TOKEN}
    assert json.loads(spec)["env_from_caller"] == ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"]
    assert GW_TOKEN not in spec and GW_URL not in spec
    assert GW_TOKEN not in " ".join(seen["argv"]) and seen["env"] == {"PATH": "/usr/bin:/bin"}
    assert not list((tmp_path / "secrets").glob("*.json"))          # deleted after the step


def _agent_env(monkeypatch, stage_cfg, outcomes, limited=False):
    """run_agent with the sandboxed engine replaced: outcomes[i] is the transcript text of attempt i."""
    from pipeline_worker import claude_limit
    calls = []

    async def fake_sbx(role, engine, model, prompt, cwd, codex_sandbox, effort, out, budget, family_id, version, mounts, dr,
                       provider=""):
        text = outcomes[len(calls)]
        calls.append((engine, model, provider))
        out.write_text(text)
        return (1 if '"is_error": true' in text else 0), text, []
    monkeypatch.setattr(agents, "_run_sandboxed", fake_sbx)
    monkeypatch.setattr(agents.sandbox, "required", lambda: True)
    monkeypatch.setattr(agents.sandbox, "sbx_settings", lambda: {"enabled": True})
    monkeypatch.setattr(agents, "stage_cfg", lambda stage, ctx=None: dict(stage_cfg))
    monkeypatch.setattr(agents.rvbuild, "is_rv_family", lambda fid: False)
    monkeypatch.setattr(agents.rvbuild, "cfg", lambda: {})
    monkeypatch.setattr(config, "settings", lambda: {"agents": {}})
    monkeypatch.setattr(claude_limit, "failover_active", lambda scope: limited)
    marked = []
    monkeypatch.setattr(claude_limit, "mark_limited", lambda *a, **k: marked.append(a))
    monkeypatch.setattr(claude_limit, "cfg", lambda: {"enabled": True, "failover": True})
    monkeypatch.setattr(agents.db, "reserve", lambda *a, **k: "rid")
    monkeypatch.setattr(agents.db, "settle", lambda *a, **k: None)
    monkeypatch.setattr(agents.db, "estimate", lambda *a, **k: 1.0)
    return calls, marked


OK = json.dumps({"type": "result", "result": "done", "is_error": False, "total_cost_usd": 0.5,
                 "usage": {"input_tokens": 10, "output_tokens": 5}}) + "\n"
GW_401 = (json.dumps({"type": "system", "subtype": "api_retry", "attempt": 1, "error_status": 401,
                      "error": "authentication_failed"}) + "\n"
          + json.dumps({"type": "result", "is_error": True, "api_error_status": 401,
                        "result": "API Error: 401 authentication_error"}) + "\n")
GW_LIMIT = json.dumps({"type": "result", "is_error": True, "result": "You've hit your weekly limit · resets 3am (UTC)"}) + "\n"
CODEX_OK = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "built"}}) + "\n"


def test_a_gateway_run_that_works_is_the_only_run(monkeypatch, isolated):
    calls, marked = _agent_env(monkeypatch, {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                             "fallback": ["claude:opus", "codex:gpt-6.1-sol"]}, [OK])
    res = asyncio.run(agents.run_agent("build-create", "fam", 1, "p", Path("/work")))
    assert res["ok"] and res["provider"] == "gateway" and calls == [("claude", "claude-opus-5-5", "gateway")]
    cost = [p for t, f, v, p in isolated if t == "cost.recorded"]
    assert cost[0]["provider"] == "gateway" and cost[0]["billed"] is False


def test_a_gateway_failure_moves_on_without_touching_the_subscription_flag(monkeypatch, isolated):
    calls, marked = _agent_env(monkeypatch, {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                             "fallback": ["claude:opus", "codex:gpt-6.1-sol"]}, [GW_401, GW_LIMIT, CODEX_OK])
    res = asyncio.run(agents.run_agent("design", "fam", None, "p", Path("/work")))
    assert calls == [("claude", "claude-opus-5-5", "gateway"), ("claude", "opus", ""), ("codex", "gpt-6.1-sol", "")]
    assert res["engine"] == "codex" and res["fallback_reason"] == "claude_limited"
    assert len(marked) == 1 and marked[0][1] == "agent:design"     # only the subscription's own limit set the flag
    fin = [p for t, f, v, p in isolated if t == "agent.finished"]
    assert fin[0]["gateway_error"] == "provider" and fin[1]["fallback_reason"] == "gateway_error"


def test_a_gateway_rate_limit_is_not_the_subscription_limit(monkeypatch):
    calls, marked = _agent_env(monkeypatch, {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                             "fallback": ["codex:gpt-6.2-sol"]}, [GW_LIMIT, CODEX_OK])
    res = asyncio.run(agents.run_agent("build-repair", "fam", 2, "p", Path("/work")))
    assert [c[0] for c in calls] == ["claude", "codex"] and not marked and res["fallback_reason"] == "gateway_limited"


def test_the_subscription_limit_keeps_the_gateway_run(monkeypatch):
    calls, marked = _agent_env(monkeypatch, {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                             "fallback": ["claude:opus", "codex:gpt-6.1-sol"]}, [OK], limited=True)
    res = asyncio.run(agents.run_agent("scout", "fam", None, "p", Path("/work")))
    assert res["ok"] and calls == [("claude", "claude-opus-5-5", "gateway")] and res["fallback_reason"] is None


def test_revise_never_runs_on_the_subscription(monkeypatch):
    calls, _ = _agent_env(monkeypatch, {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                        "fallback": ["claude:opus", "codex:gpt-6.2-sol"]}, [GW_401, CODEX_OK])
    asyncio.run(agents.run_agent("build-revise", "fam", 2, "p", Path("/work")))
    assert calls == [("claude", "claude-opus-5-5", "gateway"), ("codex", "gpt-6.2-sol", "")]


def test_an_unconfigured_gateway_is_skipped(monkeypatch, tmp_path):
    monkeypatch.setattr(gateway, "env_file", lambda: tmp_path / "none.env")
    calls, _ = _agent_env(monkeypatch, {"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                                        "fallback": ["codex:gpt-6.1-sol"]}, [CODEX_OK])
    res = asyncio.run(agents.run_agent("instruction", "fam", 1, "p", Path("/work")))
    assert calls == [("codex", "gpt-6.1-sol", "")] and res["fallback_reason"] == "gateway_unavailable"


def test_gateway_failed_reads_only_the_end_of_the_stream():
    assert agents.gateway_failed(GW_401)
    retrying = json.dumps({"type": "system", "subtype": "api_retry", "error_status": None, "error": "unknown"}) + "\n"
    assert agents.gateway_failed(retrying)                       # killed while still retrying the API
    tool_noise = json.dumps({"type": "user", "message": {"content": "curl: Connection error"}}) + "\n" + \
        json.dumps({"type": "result", "is_error": True, "result": "max turns reached"}) + "\n"
    assert not agents.gateway_failed(tool_noise)
    assert not agents.gateway_failed(OK)


# ---------------------------------------------------------------------------------------------- QC
def test_qc_chain_and_transcripts():
    cfg = {"model": "gpt-6.1-sol"}
    assert qc.qc_chain({"engine": "claude", "provider": "gateway", "model": "claude-opus-5-5",
                        "fallback": ["claude:opus", "codex:gpt-6.1-sol"]}, cfg) == \
        [("claude", "claude-opus-5-5", "gateway"), ("codex", "gpt-6.1-sol", "")]
    assert qc.qc_chain({"engine": "codex", "model": "", "fallback": []}, cfg) == [("codex", "gpt-6.1-sol", "")]
    t = Path("/s/qc-v1-pre-ladder-20261210T000000-codex.jsonl")
    assert qc.attempt_path(t, "claude", "gateway").name == "qc-v1-pre-ladder-20261210T000000-claude-gateway.jsonl"
    assert qc.attempt_path(t, "codex") == t


REPORT = {"recommendation": "HOLD", "areas": {a: {"verdict": "PASS", "evidence": "ok"} for a in qc.AREAS},
          "required_fixes": [{"area": "verifier", "severity": "major", "kind": "verifier", "fix": "tighten", "evidence": "x"}],
          "optional": [], "human_required": []}


def _claude_review_stream(report: dict) -> str:
    msg = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Review done.\n" + json.dumps(report)}]}}
    res = {"type": "result", "is_error": False, "result": "Review done.\n" + json.dumps(report), "total_cost_usd": 0.7,
           "usage": {"input_tokens": 1000, "output_tokens": 200}}
    return json.dumps(msg) + "\n" + json.dumps(res) + "\n"


def test_messages_reads_claude_streams():
    assert qc._messages(_claude_review_stream({"a": 1}))[0].endswith('{"a": 1}')


def _task(tmp_path) -> Path:
    t = tmp_path / "task"
    (t / "dev").mkdir(parents=True)
    (t / "task.toml").write_text("")
    (t / "instruction.md").write_text("Do the thing.")
    return t


def test_qc_review_through_the_gateway(monkeypatch, tmp_path):
    seen = {}

    class QcRun(FakeRun):
        def __init__(self, kind, fid, label):
            super().__init__(tmp_path / "run")
            self.id = "r"

        def add_rw(self, *a, **k):
            pass

        def add_library(self):
            pass

        def add_tools(self, *a, **k):
            pass

        def setup_codex(self):
            raise AssertionError("no codex attempt expected")

        async def run(self, cmd, **kw):
            seen.update(cmd=cmd, secrets=kw["secrets"], env=kw["env"])
            Path(kw["out_path"]).write_text(_claude_review_stream(REPORT))
            return 0, False

        def cleanup(self):
            pass
    monkeypatch.setattr(qc.sandbox, "Run", QcRun)
    monkeypatch.setattr(qc.sandbox, "required", lambda: True)
    monkeypatch.setattr(qc, "ensure_python", lambda: tmp_path)
    monkeypatch.setattr(qc, "qc_extras", lambda fid, phase: ("", [], 0))
    monkeypatch.setattr(qc, "stage_cfg", lambda n, ctx=None: {"engine": "claude", "provider": "gateway",
                                                              "model": "claude-opus-5-5", "fallback": ["codex:gpt-6.1-sol"]})
    monkeypatch.setattr(qc, "settings", lambda: {"qc": {}})
    monkeypatch.setattr(config, "settings", lambda: {"agents": {}})
    res = asyncio.run(qc.review(_task(tmp_path), "pre-ladder", tmp_path / "qc-v1-pre-ladder-x-codex.jsonl", "s", None, "fam"))
    assert res["engine"] == "claude" and res["provider"] == "gateway" and not res["billed"]
    assert res["report"]["recommendation"] in ("HOLD", "FAIL") and res["report"]["required_fixes"]
    assert res["transcript"].endswith("-claude-gateway.jsonl")
    assert seen["secrets"] == {"ANTHROPIC_BASE_URL": GW_URL, "ANTHROPIC_AUTH_TOKEN": GW_TOKEN}
    assert "--disallowedTools" in seen["cmd"] and "/opt/sbx/bin/claude" in seen["cmd"]


def test_qc_falls_back_to_codex_when_the_gateway_fails(monkeypatch, tmp_path):
    tried = []

    async def fake_attempt(engine, model, prov, task_path, phase, transcript, scratch_name, cfg, sc, family_id, pybin):
        tried.append((engine, prov, transcript.name))
        bad = prov == "gateway"
        return {"report": {"recommendation": "UNPARSED" if bad else "PASS"}, "transcript": str(transcript), "engine": engine,
                "provider": prov or None, "model": model, "usd": 0.0, "billed": engine == "codex", "tokens_in": 0,
                "tokens_out": 0, "rc": 1 if bad else 0, "timed_out": False, "engine_error": bad, "error_text": "",
                "gateway_error": "provider" if bad else None}
    monkeypatch.setattr(qc, "_attempt", fake_attempt)
    monkeypatch.setattr(qc, "ensure_python", lambda: tmp_path)
    monkeypatch.setattr(qc, "stage_cfg", lambda n, ctx=None: {"engine": "claude", "provider": "gateway",
                                                              "model": "claude-opus-5-5", "fallback": ["codex:gpt-6.1-sol"]})
    monkeypatch.setattr(qc, "settings", lambda: {"qc": {}})
    monkeypatch.setattr(config, "settings", lambda: {"agents": {}})
    res = asyncio.run(qc.review(_task(tmp_path), "pre-ladder", tmp_path / "qc-v1-x-codex.jsonl", "s", None, "fam"))
    assert [t[:2] for t in tried] == [("claude", "gateway"), ("codex", "")]
    assert tried[0][2] == "qc-v1-x-claude-gateway.jsonl" and tried[1][2] == "qc-v1-x-codex.jsonl"
    assert res["engine"] == "codex" and res["skipped"][0]["why"] == "gateway provider"


# ---------------------------------------------------------------------------------------------- single-call stages
def _reply(text):
    return gateway.Reply(text=text, model="claude-opus-5-5", tokens_in=100, tokens_out=20, stop_reason="end_turn")


def test_analyze_through_the_gateway(monkeypatch, isolated):
    from pipeline_worker import analyze
    asked = {}

    def fake_complete(prompt, **kw):
        asked.update(kw)
        return _reply('```json\n{"category": "wrong-approach", "summary": "s", "fair": true}\n```')
    monkeypatch.setattr(gateway, "complete", fake_complete)
    monkeypatch.setattr(gateway, "settings", lambda: {"prices": {}})
    monkeypatch.setattr(analyze.db, "reserve", lambda *a, **k: pytest.fail("the gateway is not BetterRate spend"))
    r = analyze._ask_gateway("p", "fam", 1, "claude-opus-5-5", None)
    assert r["category"] == "wrong-approach" and asked["effort"] == "low"
    cost = [p for t, f, v, p in isolated if t == "cost.recorded"][0]
    assert cost["provider"] == "gateway" and cost["billed"] is False and cost["usd"] > 0
    monkeypatch.setattr(gateway, "complete", lambda p, **kw: (_ for _ in ()).throw(gateway.CallFailed("auth", "no")))
    assert analyze._ask_gateway("p", "fam", 1, "claude-opus-5-5", None) is None


def test_parse_through_the_gateway(monkeypatch, tmp_path):
    from pipeline_worker import realm_parse
    monkeypatch.setattr(config, "STORE", tmp_path / "store")
    asked = {}

    def fake_complete(prompt, **kw):
        asked.update(kw, prompt=prompt)
        return _reply('{"runs": {"sol": {"passes": 2, "total": 8}}}')
    monkeypatch.setattr(gateway, "complete", fake_complete)
    monkeypatch.setattr(gateway, "settings", lambda: {"prices": {}})
    out = realm_parse.parse({"family_id": "fam", "text": "Sol 2/8 passed", "stage": {"engine": "api", "provider": "gateway",
                                                                                     "model": "claude-opus-5-5"}})
    assert out["method"] == "model" and out["suggestion"]["runs"]["sol"] == {"passes": 2, "total": 8}
    assert asked["system"] == realm_parse.SYSTEM and "REALM_TEXT" in asked["prompt"]
    assert out["transcript"].endswith("-api-gateway.jsonl")


def test_lessons_and_health_through_the_gateway(monkeypatch, tmp_path):
    from pipeline_worker import health, lessons
    monkeypatch.setattr(lessons, "STORE", tmp_path / "store")
    monkeypatch.setattr(health, "STORE", tmp_path / "store")
    monkeypatch.setattr(lessons, "settings", lambda: {"lessons": {"provider": "gateway", "model": "claude-opus-5-5"}})
    monkeypatch.setattr(gateway, "settings", lambda: {"prices": {}})
    monkeypatch.setattr(lessons.db, "reserve", lambda *a, **k: pytest.fail("the gateway is not BetterRate spend"))
    monkeypatch.setattr(gateway, "complete", lambda p, **kw: _reply('{"items": [{"action": "skip", "refs": ["F1"], "why": "x"}]}'))
    r = asyncio.run(lessons.codex_json("p", owner="system-lessons", family_id=None, role="lessons", version=None, key="items",
                                       model="claude-opus-5-5", effort="medium", kind="agent:lessons"))
    assert r["ok"] and r["result"]["items"][0]["action"] == "skip" and r["transcript"].endswith("-api-gateway.jsonl")
    monkeypatch.setattr(gateway, "complete", lambda p, **kw: _reply('{"diagnosis": "d", "actions": [], "needs_human": []}'))
    h = health.run_gateway("p", {"provider": "gateway", "model": "claude-opus-5-5"})
    assert h["ok"] and h["result"]["diagnosis"] == "d"
