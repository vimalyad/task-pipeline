"""Append-only audit log of every MCP call: ~/pipeline/data/logs/mcp-audit.jsonl."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading

AUDIT_PATH = os.environ.get("MCP_AUDIT_LOG", "/home/coder/pipeline/data/logs/mcp-audit.jsonl")
_SECRET_KEY = re.compile(r"token|password|passwd|secret|authorization|cookie|api[_-]?key", re.I)
_SECRET_VAL = re.compile(r"(Bearer\s+)\S+|pl_session=[^;\s]+", re.I)
_lock = threading.Lock()


def redact(v, depth: int = 0):
    if depth > 6:
        return "..."
    if isinstance(v, dict):
        return {k: ("[redacted]" if _SECRET_KEY.search(str(k)) else redact(x, depth + 1)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        out = [redact(x, depth + 1) for x in list(v)[:50]]
        return out + ([f"... {len(v) - 50} more"] if len(v) > 50 else [])
    if isinstance(v, str):
        v = _SECRET_VAL.sub(lambda m: (m.group(1) or "") + "[redacted]", v)
        return v if len(v) <= 500 else v[:500] + f"... [{len(v)} chars]"
    return v


def write(record: dict) -> None:
    rec = {"ts": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds"), **record}
    line = json.dumps(redact(rec), ensure_ascii=False, default=str) + "\n"
    with _lock:
        os.makedirs(os.path.dirname(AUDIT_PATH), exist_ok=True)
        # O_APPEND only: the file is never truncated or rewritten (it also works with `chattr +a`).
        fd = os.open(AUDIT_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
