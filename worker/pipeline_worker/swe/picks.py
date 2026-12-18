"""Who picked which swe task, and when (`pipeline helix claim|build|release|picks`, POST /api/swe/build).

A *task* here is one Helix seeded idea, which is one upstream pull request: the PR identity (`owner/repo#num`, see
`dedup.pr_identity`) is the key, so an idea's slug, its file name, its PR URL and `owner/repo#num` all name the same
task. A ref that names no PR and no cached idea is kept as `idea:<ref>`.

Picking marks the task as taken by one person, so two people never claim or build the same one. Every pick path calls
`pick()`:

  pipeline helix claim <idea>     (CLI, before the claim desk item)
  pipeline helix build <pr>       (CLI, through swe.run.run)
  POST /api/swe/build {pr}        (dashboard: the API runs this module, then the SweBuild activity runs swe.run.run)

A second pick by someone else is refused (`PickConflict`; the CLI exits 3, the API answers 409) unless it is forced,
which is logged as a takeover. The same person picking again is a `repick` and keeps the original time. `release()`
(`pipeline helix release`, POST /api/swe/picks/release) removes the mark; only the picker may release it without force.

Storage, next to the other swe ledgers in the data dir (`PIPELINE_SWE_DATA`, default ~/pipeline/data/helix):

  picks/marks.json   the current marks, {"marks": {key: mark}}; rewritten atomically under a lock (the API reads it)
  picks/picks.jsonl  append-only log, one JSON line per pick, repick, refused pick, takeover, release and refused release

Each log line: ts (UTC ISO), action, key, picker, source (the path: cli:claim, cli:build, dashboard:swe-build,
worker:swe-build, cli:release, dashboard:release), identity (the user, host, ssh client, actor the path has: names and
ids only), task (the ref, idea slug, file and title), context, and for conflicts and takeovers the holder it met.
Token-shaped strings are masked; no secret is ever read here.

`python -m pipeline_worker.swe.picks` reads one JSON request on stdin and prints one JSON line (the API's entry point):
{"op": "pick"|"release"|"list", "ref", "by", "source", "identity", "context", "force", "note"}.
"""
from __future__ import annotations

import contextlib
import fcntl
import getpass
import json
import os
import re
import socket
import sys
from pathlib import Path

from . import dedup
from .common import _LONG_TOKEN, append_jsonl, data_dir, now, read_json, write_json

MAX_NAME = 80
_SAFE_REF = re.compile(r"[^A-Za-z0-9._:/#@+-]+")


class PickConflict(RuntimeError):
    """The task is picked by someone else (pick), or the releaser is not its picker (release)."""

    def __init__(self, mark: dict, verb: str = "pick"):
        self.mark = mark
        key, by = mark.get("key"), mark.get("picked_by")
        hint = (f"ask {by} to release it (pipeline helix release {key}), or take it over with --force-pick "
                f"(API: force=true)" if verb == "pick"
                else "only the picker releases it; --force (API: force=true) releases it anyway")
        super().__init__(f"{key} is already picked by {by} since {mark.get('picked_at')} "
                         f"(via {mark.get('source')}); {hint}")


def picks_dir(data: Path | None = None) -> Path:
    return Path(data or data_dir()) / "picks"


def marks_path(data: Path | None = None) -> Path:
    return picks_dir(data) / "marks.json"


def log_path(data: Path | None = None) -> Path:
    return picks_dir(data) / "picks.jsonl"


def _mask(value):
    """Masks token-shaped strings anywhere in a JSON-like value (identities and context carry names and ids only)."""
    if isinstance(value, str):
        return _LONG_TOKEN.sub("<token>", value)[:500]
    if isinstance(value, dict):
        return {str(k): _mask(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask(v) for v in value]
    return value


def clean_name(name: str) -> str:
    """A picker name: printable, one line, at most 80 characters, never token-shaped."""
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    s = "".join(c for c in s if c.isprintable())[:MAX_NAME]
    if not s:
        raise ValueError("a picker name is required")
    if _LONG_TOKEN.search(s):
        raise ValueError("the picker name looks like a token; use a name")
    return s


def cli_identity() -> dict:
    """Who runs the CLI: names and ids only (user, host, pid, the ssh client address, the coder workspace)."""
    try:
        user = os.environ.get("USER") or getpass.getuser()
    except Exception:  # noqa: BLE001
        user = "unknown"
    ident = {"user": user, "host": socket.gethostname(), "pid": os.getpid()}
    ssh = (os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT") or "").split()
    if ssh:
        ident["ssh_client"] = ssh[0]
    for var, key in (("CODER_WORKSPACE_NAME", "workspace"), ("CODER_WORKSPACE_OWNER_NAME", "workspace_owner")):
        if os.environ.get(var):
            ident[key] = os.environ[var]
    return ident


def cli_picker(by: str | None = None) -> str:
    """--by, else $PIPELINE_PICKER, else <user>@<host>."""
    ident = cli_identity()
    return clean_name(by or os.environ.get("PIPELINE_PICKER") or f"{ident['user']}@{ident['host']}")


def _find_idea(ref: str, pr_id: str | None, ideas_dir: Path) -> dict | None:
    """The cached seeded idea a ref names: by file name, slug, or its fix PR. None when no cached idea matches."""
    from .ideas import load_idea
    if not ideas_dir.is_dir():
        return None
    stem = ref.rstrip("/").split("/")[-1].removesuffix(".json").lower()
    for path in sorted(ideas_dir.glob("*.json")):
        try:
            idea = load_idea(path)
        except (OSError, ValueError):
            continue
        if path.stem.lower() == stem or (idea.slug and idea.slug.lower() == stem) or \
                (pr_id and dedup.pr_identity(idea.pr_url) == pr_id):
            return {"idea": idea.slug, "idea_file": path.name, "title": idea.title[:200], "pr_url": idea.pr_url}
    return None


def task_key(ref: str, ideas_dir: Path | None = None) -> tuple[str, dict]:
    """(key, task info) for an idea ID, idea file, slug, PR URL or owner/repo#num."""
    ref = str(ref or "").strip()
    if not ref:
        raise ValueError("a task reference is required (an idea, a PR URL or owner/repo#num)")
    if ref.startswith("idea:"):
        return ref[:200], {"ref": ref}
    pr_id = dedup.pr_identity(ref)
    info: dict = {"ref": ref[:300]}
    idea = _find_idea(ref, pr_id, Path(ideas_dir) if ideas_dir else data_dir() / "ideas")
    if idea:
        info.update(idea)
        pr_id = pr_id or dedup.pr_identity(idea.get("pr_url") or "")
    if pr_id:
        info["pr"] = pr_id
        return pr_id, info
    return "idea:" + (_SAFE_REF.sub("-", ref).strip("-")[:160] or "unnamed"), info


@contextlib.contextmanager
def _locked(data: Path | None):
    d = picks_dir(data)
    d.mkdir(parents=True, exist_ok=True)
    with (d / ".lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _marks(data: Path | None) -> dict:
    d = read_json(marks_path(data), {}) or {}
    m = d.get("marks") if isinstance(d, dict) else None
    return m if isinstance(m, dict) else {}


def _save_marks(marks: dict, data: Path | None) -> None:
    write_json(marks_path(data), {"updated_at": now(), "marks": marks})


def _log(record: dict, data: Path | None) -> None:
    append_jsonl(log_path(data), _mask(record))


def _holder(mark: dict) -> dict:
    return {k: mark.get(k) for k in ("picked_by", "picked_at", "source")}


def pick(ref: str, *, by: str, source: str, identity: dict | None = None, context: dict | None = None,
         force: bool = False, data: Path | None = None, ideas_dir: Path | None = None) -> dict:
    """Mark the task as picked by ``by`` and log it. Returns {"action": pick|repick|takeover, "key", "mark"}.
    Raises PickConflict (after logging the refusal) when someone else holds it and ``force`` is not set."""
    by = clean_name(by)
    key, info = task_key(ref, ideas_dir)
    with _locked(data):
        marks = _marks(data)
        cur = marks.get(key)
        ts = now()
        rec = {"ts": ts, "key": key, "picker": by, "source": source, "identity": identity or {}, "task": info,
               "context": context or {}}
        if cur and cur.get("picked_by") != by and not force:
            _log({**rec, "action": "refused", "held_by": _holder(cur)}, data)
            raise PickConflict(cur)
        if cur and cur.get("picked_by") == by:
            action = "repick"
            mark = {**cur, "last_at": ts, "last_source": source}
        else:
            action = "takeover" if cur else "pick"
            mark = _mask({"key": key, "picked_by": by, "picked_at": ts, "source": source, "task": info,
                          "identity": identity or {}, "context": context or {}})
            if cur:
                rec["previous"] = _holder(cur)
                mark["previous"] = _holder(cur)
        marks[key] = mark
        _save_marks(marks, data)
        _log({**rec, "action": action}, data)
    return {"action": action, "key": key, "mark": mark}


def release(ref: str, *, by: str, source: str, identity: dict | None = None, note: str = "", force: bool = False,
            data: Path | None = None, ideas_dir: Path | None = None) -> dict:
    """Remove the mark and log it. Returns {"action": release|not_picked, "key", "mark"}. Raises PickConflict (after
    logging the refusal) when ``by`` is not the picker and ``force`` is not set."""
    by = clean_name(by)
    key, info = task_key(ref, ideas_dir)
    with _locked(data):
        marks = _marks(data)
        cur = marks.get(key)
        if not cur:
            return {"action": "not_picked", "key": key, "mark": None}
        rec = {"ts": now(), "key": key, "picker": by, "source": source, "identity": identity or {}, "task": info,
               "context": {}, "note": str(note or "")[:500], "held_by": _holder(cur)}
        if cur.get("picked_by") != by and not force:
            _log({**rec, "action": "release_refused"}, data)
            raise PickConflict(cur, verb="release")
        del marks[key]
        _save_marks(marks, data)
        _log({**rec, "action": "release", "forced": bool(force and cur.get("picked_by") != by)}, data)
    return {"action": "release", "key": key, "mark": cur}


def current(data: Path | None = None) -> list[dict]:
    """The current marks, oldest pick first."""
    return sorted(_marks(data).values(), key=lambda m: (str(m.get("picked_at") or ""), str(m.get("key"))))


def mark_for(ref: str, data: Path | None = None) -> dict | None:
    """The mark on a PR URL / owner/repo#num / key, without resolving ideas (cheap; for listings)."""
    marks = _marks(data)
    pr_id = dedup.pr_identity(ref or "")
    return marks.get(pr_id or str(ref or ""))


def history(limit: int = 50, data: Path | None = None) -> list[dict]:
    """The last ``limit`` log lines, newest last."""
    path = log_path(data)
    if int(limit) <= 0 or not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines()[-int(limit):]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def describe(mark: dict | None) -> str:
    return f"{mark.get('picked_by')} since {mark.get('picked_at')}" if mark else ""


def main() -> int:
    """One JSON request on stdin -> one JSON line on stdout (the API runs this)."""
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        print(json.dumps({"error": "bad JSON request", "status": 400}))
        return 0
    op = req.get("op")
    try:
        if op == "list":
            print(json.dumps({"marks": current(), "log": history(int(req.get("limit") or 50))}))
        elif op in ("pick", "release"):
            kw = {"by": req.get("by") or "", "source": str(req.get("source") or f"api:{op}")[:80],
                  "identity": req.get("identity") or {}, "force": bool(req.get("force"))}
            if op == "pick":
                out = pick(str(req.get("ref") or ""), context=req.get("context") or {}, **kw)
            else:
                out = release(str(req.get("ref") or ""), note=str(req.get("note") or ""), **kw)
            print(json.dumps({"ok": True, **out}, default=str))
        else:
            print(json.dumps({"error": f"unknown op {op!r}", "status": 400}))
    except PickConflict as e:
        print(json.dumps({"error": str(e), "status": 409, "mark": e.mark}, default=str))
    except ValueError as e:
        print(json.dumps({"error": str(e), "status": 400}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
