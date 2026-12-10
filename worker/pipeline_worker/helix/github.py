"""Read-only GitHub metadata with an on-disk cache.

Lookups go to the unauthenticated REST API (60 requests an hour), so every answer is cached by its API path and a cache
can be filled elsewhere, for example by `gh api` on a machine that is signed in: cache_key() is the only contract.
Responses are data from the internet: callers read fields, never execute anything from them.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .common import DATA

API = "https://api.github.com/"
CACHE_DIR = DATA / "github-cache"
PR_URL = re.compile(r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)")


class RateLimited(RuntimeError):
    pass


def cache_key(path: str) -> str:
    """repos/o/r/pulls/1/files?per_page=100 -> repos__o__r__pulls__1__files_per_page_100.json"""
    return re.sub(r"[^A-Za-z0-9._-]", "_", path.strip("/").replace("/", "__")) + ".json"


def parse_pr_url(url: str) -> tuple[str, str, int] | None:
    m = PR_URL.match(url or "")
    return (m.group(1), m.group(2), int(m.group(3))) if m else None


@dataclass
class GitHub:
    cache_dir: Path = CACHE_DIR
    offline: bool = False          # cache only: a miss returns None instead of a request
    max_requests: int = 50
    requests_made: int = 0

    def get(self, path: str):
        f = Path(self.cache_dir) / cache_key(path)
        if f.is_file():
            data = json.loads(f.read_text())
            return None if isinstance(data, dict) and data.get("__missing__") else data
        if self.offline or self.requests_made >= self.max_requests:
            return None
        self.requests_made += 1
        req = urllib.request.Request(API + path.lstrip("/"), headers={"Accept": "application/vnd.github+json",
                                                                       "User-Agent": "pipeline-helix-toolkit"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                data = {"__missing__": True, "status": 404}
            elif e.code in (403, 429):
                self.offline = True
                raise RateLimited(f"GitHub API refused {path}: HTTP {e.code}") from None
            else:
                raise
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))
        time.sleep(0.2)
        return None if isinstance(data, dict) and data.get("__missing__") else data

    # convenience lookups --------------------------------------------------------------------------------------------
    def pull(self, owner: str, repo: str, number: int):
        return self.get(f"repos/{owner}/{repo}/pulls/{number}")

    def pull_files(self, owner: str, repo: str, number: int) -> list[dict] | None:
        out: list[dict] = []
        for page in range(1, 31):
            chunk = self.get(f"repos/{owner}/{repo}/pulls/{number}/files?per_page=100&page={page}")
            if chunk is None:
                return out or None
            out += chunk
            if len(chunk) < 100:
                break
        return out

    def file_at(self, owner: str, repo: str, path: str, ref: str) -> str | None:
        """Text of one file at a commit, through the contents API (base64)."""
        import base64
        j = self.get(f"repos/{owner}/{repo}/contents/{path}?ref={ref}")
        if not isinstance(j, dict) or j.get("encoding") != "base64":
            return None
        try:
            return base64.b64decode(j.get("content", "")).decode("utf-8", errors="replace")
        except ValueError:
            return None
