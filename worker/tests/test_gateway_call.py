"""The gateway's single-call path (gateway.complete) against a stand-in `claude` CLI: what it is started with, the stop reason
checked before the content, typed errors, and nothing left behind. No network."""
import json
import os
import time

import pytest

from pipeline_worker import gateway

GW_URL = "https://gw-test.example.net/gateway"
GW_TOKEN = "gw-test-token-0123456789"
FAKE = """#!/usr/bin/env python3
import json, os, sys, time
d = os.path.dirname(os.path.abspath(__file__))
json.dump({"argv": sys.argv[1:], "stdin": sys.stdin.read(), "env": dict(os.environ), "cwd": os.getcwd()}, open(d + "/seen.json", "w"))
r = json.load(open(d + "/reply.json"))
time.sleep(r.get("sleep", 0))
print(r["out"])
sys.exit(r.get("rc", 0))
"""


@pytest.fixture(autouse=True)
def fake_cli(monkeypatch, tmp_path):
    f = tmp_path / "gateway.env"
    f.write_text(f"GATEWAY_ANTHROPIC_BASE_URL={GW_URL}\nGATEWAY_TOKEN={GW_TOKEN}\n")
    monkeypatch.setattr(gateway, "env_file", lambda: f)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(FAKE)
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "host-subscription-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-api-key")

    def reply(out=None, rc=0, sleep=0, **fields):
        msg = {"type": "result", "is_error": False, "api_error_status": None, "stop_reason": "end_turn", "result": "{}",
               "session_id": "s-1", "usage": {"input_tokens": 10, "cache_read_input_tokens": 2, "output_tokens": 3},
               "modelUsage": {"claude-opus-5-5": {}}, **fields}
        (bin_dir / "reply.json").write_text(json.dumps({"out": json.dumps(msg) if out is None else out, "rc": rc, "sleep": sleep}))
        return lambda: json.loads((bin_dir / "seen.json").read_text())
    return reply


def test_complete_runs_claude_code_without_tools(fake_cli, tmp_path):
    seen = fake_cli(result='{"category": "solved"}')
    r = gateway.complete("hello", system="sys", transcript=tmp_path / "t.jsonl")
    call = seen()
    argv, env = call["argv"], call["env"]
    assert call["stdin"] == "hello" and "hello" not in argv
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--system-prompt") + 1] == "sys"
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5" and argv[argv.index("--effort") + 1] == "low"
    assert env["ANTHROPIC_BASE_URL"] == GW_URL and env["ANTHROPIC_AUTH_TOKEN"] == GW_TOKEN
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "16000"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env   # never the host's own login
    assert env["HOME"] == env["CLAUDE_CONFIG_DIR"] and not os.path.exists(env["HOME"])
    assert r.text == '{"category": "solved"}' and (r.tokens_in, r.tokens_out) == (12, 3)
    text = (tmp_path / "t.jsonl").read_text()
    assert [json.loads(x)["type"] for x in text.splitlines()] == ["request", "response"] and GW_TOKEN not in text


@pytest.mark.parametrize("status,kind", [(401, "auth"), (403, "permission"), (404, "not_found"), (429, "rate_limit"),
                                         (400, "bad_request"), (529, "overloaded"), (500, "server")])
def test_complete_maps_status_errors(fake_cli, status, kind):
    fake_cli(is_error=True, api_error_status=status, result="API Error: m", rc=1)
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p")
    assert e.value.kind == kind and e.value.status == status


def test_complete_checks_the_stop_reason_first(fake_cli):
    for fields, kind in (({"stop_reason": "refusal", "result": "partial"}, "refusal"),
                         ({"stop_reason": "max_tokens", "result": "cut"}, "max_tokens"), ({"result": ""}, "empty")):
        fake_cli(**fields)
        with pytest.raises(gateway.CallFailed) as e:
            gateway.complete("p")
        assert e.value.kind == kind


def test_complete_reports_an_unreachable_gateway_and_unreadable_output(fake_cli):
    fake_cli(is_error=True, result="API Error: Connection error.", rc=1)
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p")
    assert e.value.kind == "connection"
    fake_cli(out="Segmentation fault", rc=139)
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p")
    assert e.value.kind == "status"


def test_complete_stops_at_the_timeout(fake_cli):
    fake_cli(sleep=30)
    t0 = time.time()
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p", timeout_s=1)
    assert e.value.kind == "timeout" and time.time() - t0 < 10


def test_complete_without_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "env_file", lambda: tmp_path / "absent.env")
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p")
    assert e.value.kind == "unavailable"
