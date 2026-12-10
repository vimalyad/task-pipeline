"""ASGI middleware: bearer-token auth (constant-time) and rate limits for the HTTP transport."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections import defaultdict, deque

from . import audit

WINDOW_S = 60.0
MAX_REQUESTS_PER_TOKEN = 60   # per minute, per valid token
MAX_FAILED_AUTH_PER_IP = 10   # per minute, per client IP


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def client_ip(scope, headers: dict[str, str]) -> str:
    # The server only listens on 127.0.0.1 behind Caddy and cloudflared; Cloudflare sets Cf-Connecting-Ip at its edge.
    ip = headers.get("cf-connecting-ip") or headers.get("x-forwarded-for", "").split(",")[0].strip()
    if not ip and scope.get("client"):
        ip = scope["client"][0]
    return ip or "unknown"


def _prune(q: deque, now: float) -> None:
    while q and now - q[0] > WINDOW_S:
        q.popleft()


class BearerAuth:
    def __init__(self, app, token: str):
        if not token or len(token) < 32:
            raise SystemExit("MCP_TOKEN is missing or too short (need at least 32 characters)")
        self.app = app
        self._token = token.encode("utf-8")
        self._token_id = hashlib.sha256(self._token).hexdigest()[:8]
        self._fails: dict[str, deque] = defaultdict(deque)
        self._reqs: dict[str, deque] = defaultdict(deque)

    async def _reply(self, send, status: int, msg: str, extra: list | None = None):
        body = json.dumps({"error": msg}).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())] + (extra or [])
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        h = _headers(scope)
        ip = client_ip(scope, h)
        now = time.monotonic()
        fails = self._fails[ip]
        _prune(fails, now)
        if len(fails) >= MAX_FAILED_AUTH_PER_IP:
            audit.write({"event": "http", "outcome": "rate_limited_auth", "ip": ip, "path": scope.get("path")})
            return await self._reply(send, 429, "too many failed authentication attempts; retry later",
                                     [(b"retry-after", str(int(WINDOW_S - (now - fails[0])) + 1).encode())])
        auth = h.get("authorization", "")
        given = auth[7:].strip().encode("utf-8") if auth[:7].lower() == "bearer " else b""
        if not hmac.compare_digest(given, self._token):
            fails.append(now)
            audit.write({"event": "http", "outcome": "unauthorized", "ip": ip, "path": scope.get("path"),
                         "had_auth_header": bool(auth)})
            return await self._reply(send, 401, "unauthorized", [(b"www-authenticate", b'Bearer realm="pipeline-mcp"')])
        reqs = self._reqs[self._token_id]
        _prune(reqs, now)
        if len(reqs) >= MAX_REQUESTS_PER_TOKEN:
            audit.write({"event": "http", "outcome": "rate_limited", "ip": ip, "key_id": self._token_id})
            return await self._reply(send, 429, "rate limit: 60 requests per minute",
                                     [(b"retry-after", str(int(WINDOW_S - (now - reqs[0])) + 1).encode())])
        reqs.append(now)
        return await self.app(scope, receive, send)
