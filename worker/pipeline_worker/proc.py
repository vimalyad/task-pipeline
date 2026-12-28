"""Subprocess hygiene (G03/G04): every child runs in its own process group, is registered while it runs, and is killed
(group-wide) in a finally on completion, cancellation or timeout. On worker start, leftovers from a killed worker are
reaped and the Daytona sandboxes of their Harbor jobs deleted.
"""
import asyncio
import json
import os
import signal
import time
from pathlib import Path

from .config import RUN

REG = RUN / "procs"
REG.mkdir(parents=True, exist_ok=True)


def heartbeat(details: dict | None = None):
    """activity.heartbeat when inside an activity; a no-op in standalone runs."""
    try:
        from temporalio import activity
        activity.heartbeat(details or {})
    except Exception:
        pass


def register(pid: int, kind: str, family_id: str | None, job: str | None = None, cmd: list | None = None,
             priv: bool = False) -> Path:
    f = REG / f"{pid}.json"
    f.write_text(json.dumps({"pid": pid, "pgid": pid, "kind": kind, "family_id": family_id, "job": job, "started": time.time(),
                             "cmd": [str(c)[:200] for c in (cmd or [])][:12], "priv": priv}))
    return f


def unregister(pid: int):
    try:
        (REG / f"{pid}.json").unlink()
    except FileNotFoundError:
        pass


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return Path(f"/proc/{pid}").exists()     # a sandboxed step (sudo/bwrap, root-owned) that we may not signal ourselves
    except ProcessLookupError:
        return False


def same_process(j: dict) -> bool:
    """The registered pid is still the process we started (not a reused pid): its cmdline contains our command."""
    pid = int(j.get("pid", 0))
    if not pid or not alive(pid):
        return False
    try:
        cl = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode(errors="replace")
    except Exception:
        return False
    want = [str(c) for c in (j.get("cmd") or [])[1:4] if c]
    return bool(want) and all(w[:100] in cl for w in want)


SBX_HELPER = "/usr/local/sbin/pipeline-sbx"


def _group_alive(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False


def kill_group(pid: int, grace_s: float = 5.0, priv: bool = False):
    """SIGTERM the whole group, then SIGKILL whatever is left. priv: a sandboxed step (G40), whose group (sudo -> bwrap, both
    root) only the root helper may signal; bwrap's die-with-parent and PID namespace take everything inside down with it."""
    if priv:
        import subprocess
        for sig in ("TERM", "KILL"):
            if not _group_alive(pid):
                return
            subprocess.run(["sudo", "-n", SBX_HELPER, "kill-pg", str(pid), sig], capture_output=True, timeout=20)
            deadline = time.time() + (grace_s if sig == "TERM" else 2)
            while time.time() < deadline and _group_alive(pid):
                time.sleep(0.2)
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.time() + (grace_s if sig == signal.SIGTERM else 1)
        while time.time() < deadline:
            try:
                os.killpg(pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.2)


def live_jobs() -> set[str]:
    out = set()
    for f in REG.glob("*.json"):
        try:
            j = json.loads(f.read_text())
            if j.get("job") and same_process(j):
                out.add(j["job"])
        except Exception:
            pass
    return out


def kill_registered(job: str | None = None, family_id: str | None = None, kinds: set | None = None) -> list[int]:
    """Kills registered process groups for one job or one family (used on retry adoption and family cleanup)."""
    killed = []
    for f in REG.glob("*.json"):
        try:
            j = json.loads(f.read_text())
        except Exception:
            continue
        if kinds and j.get("kind") not in kinds:
            continue
        if (job and j.get("job") == job) or (family_id and j.get("family_id") == family_id):
            pid = int(j["pid"])
            if same_process(j):
                kill_group(pid, priv=bool(j.get("priv")))
                killed.append(pid)
            f.unlink(missing_ok=True)
    return killed


def reap_stale(delete_sandboxes=None) -> list[dict]:
    """Worker start: anything still registered belongs to a dead worker. Kill it and clean its Harbor job's sandboxes."""
    out = []
    for f in REG.glob("*.json"):
        try:
            j = json.loads(f.read_text())
        except Exception:
            f.unlink(missing_ok=True)
            continue
        pid = int(j.get("pid", 0))
        if same_process(j):
            kill_group(pid, priv=bool(j.get("priv")))
        if j.get("job") and delete_sandboxes and j.get("kind") == "harbor":
            try:
                j["sandbox_cleanup"] = delete_sandboxes(j["job"])   # deleted / gone / pending / failed sandbox ids
            except Exception as e:
                j["sandboxes_error"] = str(e)
        out.append(j)
        f.unlink(missing_ok=True)
    return out


async def run_logged(cmd: list[str], *, cwd: Path, env: dict, out_path: Path, timeout_s: float, kind: str,
                     family_id: str | None, job: str | None = None, open_mode: str = "wb",
                     hb_every_s: float = 5.0, priv: bool = False) -> tuple[int, bool]:
    """Runs cmd in a new session (own process group), streams stdout+stderr to out_path, heartbeats, and always kills
    the group in a finally (cancellation, timeout or normal exit). Returns (returncode, timed_out)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                limit=1 << 26, start_new_session=True)
    register(proc.pid, kind, family_id, job, cmd, priv)
    start, last_hb, timed_out = time.time(), 0.0, False
    try:
        with out_path.open(open_mode) as f:
            while True:
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=hb_every_s)
                except asyncio.TimeoutError:
                    line = None
                if line:
                    f.write(line)
                    f.flush()
                elif line == b"" and proc.stdout.at_eof():
                    break
                if time.time() - last_hb >= hb_every_s:
                    heartbeat({"elapsed_s": int(time.time() - start), "bytes": out_path.stat().st_size, "kind": kind})
                    last_hb = time.time()
                if time.time() - start > timeout_s:
                    timed_out = True
                    break
        if not timed_out:
            try:
                return await asyncio.wait_for(proc.wait(), timeout=30), False
            except asyncio.TimeoutError:
                timed_out = True
        return -9, timed_out
    finally:
        if proc.returncode is None:
            kill_group(proc.pid, 5.0, priv)   # synchronous: a second cancellation must not interrupt the kill
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except Exception:
                pass
        else:
            kill_group(proc.pid, 1, priv)   # stray grandchildren left in the group
        unregister(proc.pid)


async def in_thread(fn, *args, kind: str = "work", hb_every_s: float = 5.0):
    """Runs blocking work in a thread while the event loop and this activity's heartbeat go on. Called directly, a long copy
    or export would stop every other activity of the worker, and they would all lose their heartbeat and restart.
    A cancellation waits for the work to end first, so nothing it still uses is deleted under it."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    start, cancelled = time.time(), None
    while not task.done():
        try:
            await asyncio.wait({task}, timeout=hb_every_s)
        except asyncio.CancelledError as e:
            cancelled = e
        if not task.done() and cancelled is None:
            heartbeat({"elapsed_s": int(time.time() - start), "kind": kind})
    if cancelled is not None:
        task.exception()   # retrieved, so it is not reported as lost
        raise cancelled
    return task.result()


def deadline_s(margin_s: float = 600.0, cap_s: float | None = None) -> float:
    """Seconds left in this activity's start-to-close timeout, minus a margin (so a fallback engine never outlives it)."""
    left = cap_s if cap_s is not None else 10 ** 9
    try:
        from temporalio import activity
        from datetime import datetime, timezone
        info = activity.info()
        if info.start_to_close_timeout and info.started_time:
            end = info.started_time + info.start_to_close_timeout
            left = min(left, (end - datetime.now(timezone.utc)).total_seconds() - margin_s)
    except Exception:
        pass
    return max(60.0, left)
