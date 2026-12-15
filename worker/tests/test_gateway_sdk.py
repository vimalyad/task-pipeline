"""The gateway's single-call path (gateway.complete) against the real `anthropic` SDK with a mocked transport: the request it
sends, the stop reason checked before the content, typed errors. No network."""
import json

import pytest

from pipeline_worker import gateway

anthropic = pytest.importorskip("anthropic")
import httpx2  # noqa: E402  (the SDK's HTTP library)

GW_URL = "https://gw-test.example.net/gateway"
GW_TOKEN = "gw-test-token-0123456789"


@pytest.fixture(autouse=True)
def env_file(monkeypatch, tmp_path):
    f = tmp_path / "gateway.env"
    f.write_text(f"GATEWAY_ANTHROPIC_BASE_URL={GW_URL}\nGATEWAY_TOKEN={GW_TOKEN}\n")
    monkeypatch.setattr(gateway, "env_file", lambda: f)


def _client(handler):
    return anthropic.Anthropic(base_url=GW_URL, auth_token=GW_TOKEN, max_retries=0,
                               http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))


def _message(text="{}", stop="end_turn", **extra):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": stop,
            "stop_sequence": None, "content": [{"type": "text", "text": text}] if text is not None else [],
            "usage": {"input_tokens": 12, "output_tokens": 3}, **extra}


def test_complete_sends_the_agreed_request(tmp_path):
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), auth=req.headers.get("authorization"), key=req.headers.get("x-api-key"),
                    body=json.loads(req.content))
        return httpx2.Response(200, json=_message('{"category": "solved"}'))
    r = gateway.complete("hello", model="claude-opus-5-5", system="sys", _client=_client(handler), transcript=tmp_path / "t.jsonl")
    assert seen["url"] == GW_URL + "/v1/messages" and seen["auth"] == f"Bearer {GW_TOKEN}" and seen["key"] is None
    assert seen["body"]["max_tokens"] == 16000 and seen["body"]["output_config"] == {"effort": "low"}
    assert seen["body"]["model"] == "claude-opus-5-5" and seen["body"]["system"] == "sys"
    assert r.text == '{"category": "solved"}' and (r.tokens_in, r.tokens_out) == (12, 3)
    log = [json.loads(x) for x in (tmp_path / "t.jsonl").read_text().splitlines()]
    assert [x["type"] for x in log] == ["request", "response"] and GW_TOKEN not in (tmp_path / "t.jsonl").read_text()


def test_client_uses_the_env_file():
    c = gateway.client()
    assert str(c.base_url).rstrip("/") == GW_URL and c.auth_token == GW_TOKEN


@pytest.mark.parametrize("status,kind", [(401, "auth"), (403, "permission"), (404, "not_found"), (429, "rate_limit"),
                                         (400, "bad_request"), (529, "overloaded"), (500, "server")])
def test_complete_maps_status_errors_by_type(status, kind):
    h = lambda req: httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "m"}})
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p", _client=_client(h))
    assert e.value.kind == kind and e.value.status == status


def test_complete_checks_the_stop_reason_first():
    refusal = _message("partial", stop="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": "no"})
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p", _client=_client(lambda req: httpx2.Response(200, json=refusal)))
    assert e.value.kind == "refusal" and "cyber" in str(e.value)
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p", _client=_client(lambda req: httpx2.Response(200, json=_message("cut", stop="max_tokens"))))
    assert e.value.kind == "max_tokens"
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p", _client=_client(lambda req: httpx2.Response(200, json=_message(None))))
    assert e.value.kind == "empty"


def test_complete_reports_an_unreachable_gateway():
    def boom(req):
        raise httpx2.ConnectError("refused", request=req)
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p", _client=_client(boom))
    assert e.value.kind == "connection"


def test_complete_without_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "env_file", lambda: tmp_path / "absent.env")
    with pytest.raises(gateway.CallFailed) as e:
        gateway.complete("p")
    assert e.value.kind == "unavailable"
