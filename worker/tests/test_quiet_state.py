"""quiet_state: agents the pipeline started keep it busy; a session someone runs at a terminal does not."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pipeline_worker import health, proc

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
TTY = 34816   # pts/0

# pid -> (parent pid, controlling tty number)
PROCS = {
    10: (1, 0),        # the pipeline-worker main process
    11: (10, 0),       # sudo -> bwrap, started by the worker
    12: (11, 0),       # claude inside the sandbox
    13: (10, TTY + 1), # a claude the worker started on a pseudo-terminal
    20: (1, 0),        # the workspace agent
    21: (20, TTY),     # a login shell on pts/0
    22: (21, TTY),     # claude typed at that shell
    30: (1, 0),        # an orphaned claude with no terminal
}


@pytest.fixture
def host(monkeypatch, tmp_path):
    state = {"agents": [], "systemd": True}

    def sh(cmd, timeout=30):
        if cmd[:2] == ["pgrep", "-af"]:
            lines = [] if "harbor" in cmd[2] else state["agents"]
            return (0 if lines else 1), "\n".join(lines)
        if cmd[0] == "systemctl":
            if not state["systemd"]:
                return 1, ""
            if cmd[1] == "list-units":
                return 0, "pipeline-worker.service loaded active running Pipeline worker\n"
            return 0, "10\n"
        raise AssertionError(cmd)

    monkeypatch.setattr(health, "_sh", sh)
    monkeypatch.setattr(health, "_q", lambda sql, *a: [[NOW - timedelta(seconds=600)]])
    monkeypatch.setattr(health, "_now", lambda: NOW)
    monkeypatch.setattr(health, "_proc_parent_tty", PROCS.get)
    monkeypatch.setattr(proc, "REG", tmp_path / "run" / "procs")
    return state


def test_a_terminal_session_does_not_make_the_pipeline_busy(host):
    host["agents"] = ["22 claude"]
    q = health.quiet_state()
    assert q["quiet"] and q["agents"] == 0 and q["interactive"] == 1


def test_an_agent_the_worker_started_makes_it_busy(host):
    host["agents"] = ["12 claude -p review", "22 claude"]
    q = health.quiet_state()
    assert not q["quiet"] and (q["agents"], q["interactive"]) == (1, 1)
    assert q["reasons"] == ["1 codex/claude/bwrap process(es)"]


def test_a_terminal_under_a_pipeline_service_still_counts(host):
    host["agents"] = ["13 claude"]
    assert health.quiet_state()["agents"] == 1


def test_an_agent_without_a_terminal_counts_outside_the_services(host):
    host["agents"] = ["30 claude"]
    assert health.quiet_state()["agents"] == 1


def test_every_agent_counts_when_systemd_cannot_be_asked(host):
    host["systemd"] = False
    host["agents"] = ["22 claude"]
    q = health.quiet_state()
    assert not q["quiet"] and (q["agents"], q["interactive"]) == (1, 0)


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_parent_and_tty_come_from_proc():
    parent, tty = health._proc_parent_tty(os.getpid())
    assert parent == os.getppid() and isinstance(tty, int)
    assert health._proc_parent_tty(2 ** 22 + 7) is None
