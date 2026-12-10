"""Small async client for the pipeline API on localhost.

It logs in with the dashboard credentials and sends the session cookie itself: the API marks `pl_session` Secure, so a
plain-http client would never send it back on its own. The credentials and the cookie never leave this module.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextvars import ContextVar
from typing import Any

import httpx

ENV_FILE = "/home/coder/.config/evals/pipeline.env"
API_BASE = os.environ.get("PIPELINE_API", "http://127.0.0.1:8080")

# Set per tool call so every API request carries who acted.
ACTOR: ContextVar[str] = ContextVar("ACTOR", default="mcp:unknown")


def load_env_file(path: str = ENV_FILE) -> None:
    """Fill missing variables from pipeline.env (used by the stdio entry point, where systemd did not load it)."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip().removeprefix("export ").strip()
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                os.environ.setdefault(k, v)
    except OSError:
        pass


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Api:
    def __init__(self, base: str = API_BASE):
        self._base = base
        self._client: httpx.AsyncClient | None = None
        self._cookie: str | None = None
        self._lock = asyncio.Lock()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self._base, timeout=httpx.Timeout(60.0, connect=5.0))
        return self._client

    async def _login(self) -> None:
        user, pw = os.environ.get("DASHBOARD_USER"), os.environ.get("DASHBOARD_PASSWORD")
        if not user or not pw:
            raise ApiError(500, "DASHBOARD_USER / DASHBOARD_PASSWORD are not set for the MCP server")
        r = await self._http().post("/api/login", json={"username": user, "password": pw})
        self._http().cookies.clear()
        if r.status_code != 200:
            raise ApiError(502, f"pipeline API login failed (HTTP {r.status_code})")
        for v in r.headers.get_list("set-cookie"):
            if v.startswith("pl_session="):
                self._cookie = v.split(";", 1)[0]
                return
        raise ApiError(502, "pipeline API login returned no session cookie")

    async def request(self, method: str, path: str, *, params: dict | None = None, json_body: Any = None,
                      multipart: dict[str, str] | None = None) -> httpx.Response:
        content, headers = None, {}
        if multipart is not None:
            boundary = "mcp" + uuid.uuid4().hex
            parts = []
            for k, v in multipart.items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n'
                             f"Content-Type: text/plain; charset=utf-8\r\n\r\n{v}\r\n")
            parts.append(f"--{boundary}--\r\n")
            content = "".join(parts).encode("utf-8")
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif json_body is not None:
            content = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        for attempt in range(2):
            if self._cookie is None:
                async with self._lock:
                    if self._cookie is None:
                        await self._login()
            h = dict(headers, Cookie=self._cookie or "", **{"X-Actor": ACTOR.get()})
            r = await self._http().request(method, path, params=params, content=content, headers=h)
            self._http().cookies.clear()
            if r.status_code == 401 and attempt == 0:
                self._cookie = None
                continue
            return r
        return r

    async def call(self, method: str, path: str, **kw) -> tuple[int, Any]:
        """Returns (status, parsed body). Never raises for HTTP errors; network errors become status 0."""
        try:
            r = await self.request(method, path, **kw)
        except ApiError as e:
            return e.status, {"error": e.message}
        except httpx.HTTPError as e:
            return 0, {"error": f"pipeline API unreachable: {type(e).__name__}"}
        ctype = r.headers.get("content-type", "")
        if "json" in ctype:
            try:
                return r.status_code, r.json()
            except ValueError:
                pass
        return r.status_code, r.text
