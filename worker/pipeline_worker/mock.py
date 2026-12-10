"""Mock engines for the zero-spend dry run. Used ONLY for dryrun-* families whose workflow input carries a dryrun script
(set by the token-protected internal API); config.dryrun_cfg enforces both conditions.

- agent: runs a real child process (so drop/kill drills can prove it dies), then copies the fixture task or edits it.
  It records the stage's configured engine and model (codex for revise/repair/qc), but never calls any model.
- harbor: a stand-in for `harbor run` that writes trial folders (reward.txt, exception.txt, result.json, unfinished trials)
  from the script, one trial at a time, so the real polling, early stop, classification and replacement code runs.
- qc / analyze: scripted outcomes.

Script (all optional), per family:
  {"agent_sleep_s": {"build-create": 600}, "family_cap_usd": 0.01,
   "ladder": {"v1": {"luna": {"pass": 4}, "sol": {"pass": 3, "errors": 1, "error_with_reward": 1, "running": 1}},
              "*": {...}},
   "clean_oracle": {"pass": 3} | "real",
   (per model also "timeouts": N / "timeout_with_reward": N = AgentTimeoutError with reward.txt 0 / 1, "setup_timeouts": N =
    AgentSetupTimeoutError; works for "oracle" in a ladder entry too)
   "qc": {"v1": ["FAIL", "FAIL", "FAIL"]}, "trial_sleep_s": 1}
Defaults give a HARD ladder: luna 1/4, haiku 1/4, sol 3/8, opus 1/4; oracle passes every run; QC PASS.
"""
import asyncio
import json
import os
import random
import shutil
import sys
import time
from pathlib import Path

from .config import DATA, DRYRUN_DIR, JOBS, family_dir, version_dir

STATE = DATA / "dryrun" / "state"
FIXTURE = DRYRUN_DIR / "fixture"
DEFAULT_LADDER = {"oracle": {"pass": 99}, "luna": {"pass": 1}, "haiku": {"pass": 1}, "sol": {"pass": 3}, "opus": {"pass": 1}}


def _state(fid: str) -> tuple[Path, dict]:
    STATE.mkdir(parents=True, exist_ok=True)
    p = STATE / f"{fid}.json"
    try:
        return p, json.loads(p.read_text())
    except Exception:
        return p, {}


def _save(p: Path, s: dict):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    os.replace(tmp, p)


def _script(dr: dict) -> dict:
    return dr.get("script") or {}


# ------------------------------------------------------------------------------------------ agent
async def agent(role: str, fid: str, version, cwd: Path, out: Path, engine: str, model: str, dr: dict) -> tuple[int, str]:
    from . import proc
    sc = _script(dr)
    sleeps = sc.get("agent_sleep_s") or {}
    secs = float(sleeps.get(role, sleeps.get("*", 1)) if isinstance(sleeps, dict) else sleeps)
    cmd = [sys.executable, "-m", "pipeline_worker.mock", "dryrun-mock-agent", fid, str(secs), engine]
    rc, _ = await proc.run_logged(cmd, cwd=Path("/home/coder/pipeline/worker"), env=dict(os.environ), out_path=out,
                                  timeout_s=secs + 120, kind="agent", family_id=fid)
    v = int(version or 0)
    fdir = family_dir(fid)
    if role == "design":
        shutil.copy(DRYRUN_DIR / "spec.md", fdir / "spec.md")
    elif role == "build-create":
        shutil.copytree(FIXTURE, version_dir(fid, v), dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    else:
        vd = version_dir(fid, v)
        (vd / "dev").mkdir(parents=True, exist_ok=True)
        with (vd / "dev" / "CHANGES.md").open("a") as f:
            f.write(f"\n- v{v} {role} (mock {engine}/{model}) at {time.strftime('%H:%M:%S')}\n")
        if role == "build-revise":
            with (vd / "dev" / "INSTRUCTION_FACTS.md").open("a") as f:
                f.write(f"- (changed in v{v}) The output file must also contain a \"count\" field: the number of integers.\n")
    return rc, out.read_text(errors="replace")


def limit_message(reset_in_s: float) -> str:
    """The Claude weekly-limit text with a reset time reset_in_s from now (rounded up to the minute, UTC)."""
    t = time.gmtime(time.time() + reset_in_s + 59)
    h12 = t.tm_hour % 12 or 12
    mon = time.strftime("%b", t)
    return (f"Claude AI usage limit reached. You've hit your weekly limit · resets {mon} {t.tm_mday}, "
            f"{h12}:{t.tm_min:02d}{'pm' if t.tm_hour >= 12 else 'am'} (UTC)")


def claude_limit_text(role: str, fid: str, dr: dict) -> str | None:
    """limitfb dry run: script {"claude_limit_on": {"design": 1}, "claude_reset_in_s": 120} makes the first N Claude runs of
    that role answer with the weekly-limit message. Returns the message, or None for a normal mock run."""
    sc = _script(dr)
    on = sc.get("claude_limit_on") or {}
    n = int(on.get(role, 0)) if isinstance(on, dict) else 0
    if n <= 0:
        return None
    p, st = _state(fid)
    k = f"claude_limit:{role}"
    if st.get(k, 0) >= n:
        return None
    st[k] = st.get(k, 0) + 1
    _save(p, st)
    return limit_message(float(sc.get("claude_reset_in_s", 120)))


MOCK_IN_SBX = "/opt/sbx/mock_agent.py"


def sandbox_argv(role: str, fid: str, version, engine: str, model: str, dr: dict, extra: dict | None = None) -> tuple[list, list]:
    """G40: the mock agent runs inside the sandbox (system Python, stdlib only) and does the step's file work there, so the
    dry run exercises the copy-in / copy-back, the probe of forbidden paths and ports, and the kill path. Returns
    (argv, read-only binds)."""
    sc = _script(dr)
    sleeps = sc.get("agent_sleep_s") or {}
    secs = float(sleeps.get(role, sleeps.get("*", 1)) if isinstance(sleeps, dict) else sleeps)
    v = int(version or 0)
    args = {"role": role, "version": v, "model": model, "fdir": str(family_dir(fid)), "vdir": str(version_dir(fid, v)),
            "fixture": str(FIXTURE), "spec_src": str(DRYRUN_DIR / "spec.md"), "reflib": "/home/coder/evals/reference",
            "notes_override": sc.get("notes_override"), **(extra or {})}
    argv = ["/usr/bin/python3", "-I", MOCK_IN_SBX, "dryrun-mock-agent", fid, str(secs), engine, json.dumps(args)]
    ro = [(Path(__file__).with_name("sbx_mock_agent.py"), MOCK_IN_SBX), (FIXTURE, None), (DRYRUN_DIR / "spec.md", None)]
    return argv, ro


# ------------------------------------------------------------------------------------------ harbor
def harbor_plan(fid: str, version: int, key: str, label, need: int, dr: dict, passes_so_far: int, snapshot: bool = True) -> list[str]:
    sc = _script(dr)
    if key == "oracle" and label == "clean":
        spec = sc.get("clean_oracle") or {"pass": 99}
    else:
        lad = sc.get("ladder") or {}
        spec = (lad.get(f"v{version}") or {}).get(key) or (lad.get("*") or {}).get(key) or DEFAULT_LADDER.get(key, {"pass": 0})
    if snapshot and (spec.get("quota_on_snapshot") or sc.get("quota_on_snapshot")):
        # Daytona snapshot quota full: every trial of a snapshot job fails at environment start; no-snapshot jobs run normally
        sl = float(spec.get("sleep_s", sc.get("trial_sleep_s", 1)))
        return [{"outcome": "quota", "sleep_s": sl, "snap": True} for _ in range(need)]
    p, st = _state(fid)
    k = f"v{version}:{key}:{label or ''}"
    s = st.setdefault(k, {"given": 0, "jobs": 0, "injected": False, "persist_left": int(spec.get("persist_jobs", 0)),
                          "limit_left": int(spec.get("limit_jobs", 1 if spec.get("limit") else 0))})
    plan: list[str] = []
    if s.get("limit_left", 0) > 0:
        # limitfb: the Claude usage limit hits this job (Nov 29 shape): N trials with ApiRateLimitError and the limit text,
        # the rest agent-setup timeouts (infrastructure errors)
        n = min(need, int(spec.get("limit", need)))
        plan = ["limit"] * n + ["setup_timeout"] * (need - n)
        s["limit_left"] -= 1
        s["jobs"] += 1
        _save(p, st)
        sl = float(spec.get("sleep_s", sc.get("trial_sleep_s", 1)))
        msg = limit_message(float(sc.get("claude_reset_in_s", 120)))
        return [{"outcome": o, "sleep_s": sl, "snap": snapshot, "text": msg} for o in plan]
    if s["persist_left"] > 0:
        plan = ["error"] * need
        s["persist_left"] -= 1
    else:
        if not s["injected"]:
            plan += ["error"] * int(spec.get("errors", 0)) + ["error_reward"] * int(spec.get("error_with_reward", 0)) \
                    + ["running"] * int(spec.get("running", 0)) + ["stuck"] * int(spec.get("stuck", 0)) \
                    + ["agent_timeout"] * int(spec.get("timeouts", 0)) + ["agent_timeout_reward"] * int(spec.get("timeout_with_reward", 0)) \
                    + ["setup_timeout"] * int(spec.get("setup_timeouts", 0))
            plan = plan[:need]
            s["injected"] = True
        P = int(spec.get("pass", 0))
        while len(plan) < need:
            if s["given"] < P:
                plan.append("pass")
                s["given"] += 1
            else:
                plan.append("fail")
        # passes first so early stopping triggers as soon as the limit is exceeded
        plan.sort(key=lambda x: {"pass": 0, "fail": 1}.get(x, 2))
    s["jobs"] += 1
    _save(p, st)
    sl = float(spec.get("sleep_s", sc.get("trial_sleep_s", 1)))
    return [{"outcome": o, "sleep_s": sl, "snap": snapshot} for o in plan]


def harbor_cmd(job: str, plan: list, fid: str) -> list[str]:
    pf = JOBS / job / ".mock-plan.json"
    pf.write_text(json.dumps(plan))
    return [sys.executable, "-m", "pipeline_worker.mock", "dryrun-mock-harbor", fid, job, str(pf)]


def _write_trial(job: str, i: int, outcome: str, snap: bool = True, text: str = ""):
    t = JOBS / job / f"dryrun-trial-{i}__{random.randbytes(3).hex()}"
    (t / "agent").mkdir(parents=True, exist_ok=True)
    (t / "verifier").mkdir(parents=True, exist_ok=True)
    (t / "trial.log").write_text(f"mock trial; snapshot harbor__{'d' * 6}{random.randbytes(3).hex()}__snapshot\n" if snap
                                 else "mock trial; auto_snapshot=false, image built in the sandbox\n")
    if outcome in ("running", "stuck"):
        return t
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    res = {"exception_info": None, "reward_valid": True, "finished_at": now, "agent_result": {"cost_usd": 0},
           "agent_execution": {"started_at": now, "finished_at": now}}
    if outcome == "quota":
        msg = "Failed to create snapshot: Snapshot quota exceeded. Maximum allowed: 100"
        res["exception_info"] = {"exception_type": "DaytonaBadRequestError", "exception_message": msg}
        (t / "exception.txt").write_text(f"daytona.common.errors.DaytonaBadRequestError: {msg}\n")
    if outcome in ("error", "error_reward"):
        res["exception_info"] = {"exception_type": "MockInfraError", "exception_message": "apt mirror not signed (mock)"}
        (t / "exception.txt").write_text("MockInfraError: apt mirror not signed (mock)\n")
    if outcome == "limit":
        res["exception_info"] = {"exception_type": "ApiRateLimitError", "exception_message": "Command failed (exit 1): claude ... (mock)"}
        (t / "exception.txt").write_text("harbor.trial.errors.ApiRateLimitError: Command failed (exit 1) (mock)\n")
        (t / "agent" / "claude-code.txt").write_text(json.dumps({"type": "result", "is_error": True, "result": text}) + "\n")
    if outcome == "setup_timeout":
        res["exception_info"] = {"exception_type": "AgentSetupTimeoutError", "exception_message": "Agent setup timed out after 360.0 seconds (mock)"}
        (t / "exception.txt").write_text("harbor.trial.errors.AgentSetupTimeoutError: Agent setup timed out after 360.0 seconds (mock)\n")
    if outcome in ("agent_timeout", "agent_timeout_reward"):
        res["exception_info"] = {"exception_type": "AgentTimeoutError", "exception_message": "Agent execution timed out after 7200.0 seconds (mock)"}
        (t / "exception.txt").write_text("harbor.trial.errors.AgentTimeoutError: Agent execution timed out after 7200.0 seconds (mock)\n")
    if outcome in ("pass", "fail", "error_reward", "agent_timeout", "agent_timeout_reward"):
        # Harbor still runs the verifier after an agent timeout, so a timed-out trial has a reward.txt
        (t / "verifier" / "reward.txt").write_text("1\n" if outcome in ("pass", "agent_timeout_reward") else "0\n")
    (t / "agent" / "oracle.txt").write_text(f"mock {outcome}\n")
    (t / "result.json").write_text(json.dumps(res))
    return t


def _main_harbor(fid: str, job: str, plan_file: str):
    plan = json.loads(Path(plan_file).read_text())
    for i, step in enumerate(plan):
        time.sleep(float(step.get("sleep_s", 1)))
        _write_trial(job, i, step["outcome"], step.get("snap", True), step.get("text", ""))
    if any(s["outcome"] == "stuck" for s in plan):
        time.sleep(10 ** 6)   # a hung Harbor: only a kill ends it


def _main_agent(fid: str, secs: str, engine: str):
    time.sleep(float(secs))
    if engine == "claude":
        print(json.dumps({"type": "result", "result": "mock agent finished", "is_error": False, "total_cost_usd": 0, "usage": {}}))
    else:
        print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "mock agent finished"}}))
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 0, "output_tokens": 0}}))


# ------------------------------------------------------------------------------------------ QC
def qc_recommendation(fid: str, version: int, phase: str, dr: dict) -> str:
    sc = _script(dr)
    if phase == "final":
        return str(sc.get("qc_final", "PASS"))
    seq = (sc.get("qc") or {}).get(f"v{version}") or (sc.get("qc") or {}).get("*") or ["PASS"]
    p, st = _state(fid)
    k = f"qc:v{version}"
    n = st.get(k, 0)
    st[k] = n + 1
    _save(p, st)
    return str(seq[min(n, len(seq) - 1)])


def qc_kinds(fid: str, version: int, phase: str, dr: dict) -> list[str] | None:
    """Lessons build dry run: {"qc_kinds": {"v1": ["leak", "underspecified"]}} gives the n-th pre-ladder review of v1 a required
    fix of that kind (a list entry may itself be a list of kinds), so the QC stop rule can be driven."""
    seq = ((_script(dr).get("qc_kinds") or {}).get(f"v{version}")) if phase != "final" else None
    if not seq:
        return None
    _, st = _state(fid)
    n = max(0, int(st.get(f"qc:v{version}", 1)) - 1)    # qc_recommendation already counted this review
    k = seq[min(n, len(seq) - 1)]
    return list(k) if isinstance(k, list) else [k]


if __name__ == "__main__":
    if sys.argv[1] == "dryrun-mock-harbor":
        _main_harbor(*sys.argv[2:5])
    elif sys.argv[1] == "dryrun-mock-agent":
        _main_agent(*sys.argv[2:5])
