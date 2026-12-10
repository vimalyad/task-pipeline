"""`pipeline helix check <dir>`: rv's swemultimodal checks stage by stage, waivers, optional judges, and a local oracle.

rv 0.0.155 ignores --skip-judges for this realm and a blocking failure in one stage skips every later stage, so each
deterministic stage runs on its own. Judges run only with an explicit --llm-backend: rv's global mode would bill the
OpenRouter key in ~/.rv, which belongs to someone else. Judges go through the gateway (pipeline work).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..platforms.results import CheckResult
from .common import LOCAL_BIN, base_env, now, read_json, redact, run, write_json
from .engines import gateway_env

RV = LOCAL_BIN / "rv"
HARBOR = LOCAL_BIN / "harbor"
DOCKER_STAGES = {"dynamic"}


@dataclass
class Waiver:
    check: str
    reason: str
    evidence: str = ""


@dataclass
class CheckReport:
    task_dir: str
    results: list[CheckResult] = field(default_factory=list)
    stages: dict = field(default_factory=dict)
    oracle: dict = field(default_factory=dict)
    started_at: str = field(default_factory=now)

    def summary(self) -> dict:
        by = {}
        for r in self.results:
            by[r.status] = by.get(r.status, 0) + 1
        blocking = [r.name for r in self.results if r.blocks]
        return {"counts": by, "blocking": blocking, "oracle": self.oracle.get("reward"),
                "ok": not blocking and self.oracle.get("reward") in (1, 1.0, None)}


def waivers_from_profile(profile) -> dict[str, Waiver]:
    out = {}
    for w in (profile.data.get("checks") or {}).get("waivers") or []:
        out[w["check"]] = Waiver(w["check"], w["reason"], w.get("evidence", ""))
    return out


def pending_human_from_profile(profile) -> dict[str, str]:
    return dict((profile.data.get("checks") or {}).get("pending_human") or {})


def normalise(report: dict, waivers: dict[str, Waiver], pending: dict[str, str]) -> list[CheckResult]:
    """rv's records as CheckResults. A waived failure becomes skipped with the reason; a failure that only means a
    person has not written their part yet becomes blocked, pointing at the person."""
    out = []
    for rec in report.get("records") or []:
        cid = rec.get("check_id", "")
        o = rec.get("output") or {}
        outcome = o.get("outcome") if rec.get("status") == "completed" else rec.get("status")
        msg = str(o.get("message") or rec.get("error") or rec.get("justification") or "")[:1200]
        blocking = bool(rec.get("blocking", True))
        if outcome == "passed":
            status = "passed"
        elif outcome in ("skipped", "not_applicable"):
            status = "skipped"
        elif outcome == "failed":
            status = "failed"
            if cid in waivers:
                status, msg = "skipped", f"waived: {waivers[cid].reason} | rv said: {msg}"
            elif cid in pending:
                status, msg = "blocked", f"waiting on the person: {pending[cid]} | rv said: {msg}"
        else:
            status = "error"
        out.append(CheckResult(name=cid, status=status, blocking=blocking, message=msg, source="rv"))
    return out


def rv_stage(task_dir: Path, stage: str, out_dir: Path, *, env: dict | None = None, timeout: float = 5400,
             extra: list[str] | None = None) -> dict:
    argv = [str(RV), "check", str(task_dir), "--json", "--stage", stage, *(extra or [])]
    if stage in DOCKER_STAGES:
        inner = " ".join(_q(a) for a in argv)
        argv = ["sg", "docker", "-c", inner]
    t0 = time.time()
    p = run(argv, cwd=Path("/tmp"), env=env or base_env(), timeout=timeout, check=False)
    secrets = [v for k, v in (env or {}).items() if k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")]
    stdout = redact(p.stdout or "{}", secrets)
    (out_dir / f"rv-{stage}.json").write_text(stdout)
    (out_dir / f"rv-{stage}.err").write_text(redact(p.stderr or "", secrets))
    try:
        rep = json.loads(stdout)
    except ValueError:
        rep = {"records": [], "error": f"rv printed no JSON (exit {p.returncode})"}
    rep["_seconds"] = round(time.time() - t0, 1)
    rep["_rc"] = p.returncode
    return rep


def _q(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def oracle(task_dir: Path, jobs_dir: Path, job: str, timeout: float = 5400) -> dict:
    """One Harbor oracle trial on local Docker (no model, no network beyond the build)."""
    jobs_dir.mkdir(parents=True, exist_ok=True)
    argv = [str(HARBOR), "run", "-p", str(task_dir), "-a", "oracle", "-k", "1", "-n", "1", "-e", "docker",
            "-o", str(jobs_dir), "-y", "-q", "--job-name", job]
    inner = " ".join(_q(a) for a in argv)
    t0 = time.time()
    p = run(["sg", "docker", "-c", inner], cwd=jobs_dir, env=base_env(), timeout=timeout, check=False)
    res = {"job": job, "rc": p.returncode, "seconds": round(time.time() - t0, 1), "reward": None}
    trials = [t for t in (jobs_dir / job).glob("*__*") if t.is_dir()] if (jobs_dir / job).is_dir() else []
    for t in trials:
        j = read_json(t / "result.json", {}) or {}
        rw = ((j.get("verifier_result") or {}).get("rewards") or {})
        res.update({"trial": t.name, "reward": rw.get("reward"), "rewards": rw,
                    "exception": (j.get("exception_info") or {}).get("exception_type") if j.get("exception_info") else None})
    if not trials:
        res["error"] = (p.stderr or p.stdout or "")[-1500:]
    return res


def run_checks(task_dir: Path, profile, out_dir: Path, *, stages: list[str] | None = None, llm_backend: str | None = None,
               with_oracle: bool = True, oracle_jobs: Path | None = None) -> CheckReport:
    task_dir = Path(task_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = profile.data.get("checks") or {}
    stages = stages or list(cfg.get("deterministic_stages") or [])
    waivers, pending = waivers_from_profile(profile), pending_human_from_profile(profile)
    rep = CheckReport(task_dir=str(task_dir))
    if not set(stages) <= set(cfg.get("deterministic_stages", [])):
        raise ValueError("--stage accepts only deterministic stages; use --llm-backend for judges")
    for st in stages:
        r = rv_stage(task_dir, st, out_dir)
        rep.stages[st] = {"seconds": r["_seconds"], "rc": r["_rc"], "records": len(r.get("records") or []),
                          "error": r.get("error")}
        rep.results += normalise(r, waivers, pending)
        if not r.get("records"):
            rep.results.append(CheckResult(f"rv/{st}", "error", True, "no check records", "rv"))
    if llm_backend:
        if llm_backend != "claude-code":
            raise ValueError("judges run only through the gateway with --llm-backend claude-code")
        env = gateway_env()
        r = rv_stage(task_dir, cfg.get("judge_stage", "judgment"), out_dir, env=env, extra=["--llm-backend", llm_backend])
        rep.stages["judgment"] = {"seconds": r["_seconds"], "rc": r["_rc"], "records": len(r.get("records") or [])}
        rep.results += [CheckResult(c.name, c.status, False, c.message, "rv-judge")
                        for c in normalise(r, waivers, pending)]
    else:
        rep.stages["judgment"] = {"skipped": "no --llm-backend given (rv's default would bill the OpenRouter key in ~/.rv)"}
    if with_oracle:
        jobs = oracle_jobs or out_dir / "jobs"
        rep.oracle = oracle(task_dir, jobs, f"oracle-{int(time.time())}")
        ok = rep.oracle.get("reward") in (1, 1.0)
        rep.results.append(CheckResult("oracle/local-docker", "passed" if ok else "failed", True,
                                       json.dumps({k: rep.oracle.get(k) for k in ("reward", "rewards", "exception", "error")})[:800],
                                       "harbor"))
    write_json(out_dir / "checks.json", {"task_dir": str(task_dir), "started_at": rep.started_at, "finished_at": now(),
                                         "stages": rep.stages, "oracle": rep.oracle, "summary": rep.summary(),
                                         "waivers": {k: v.__dict__ for k, v in waivers.items()},
                                         "results": [r.to_dict() for r in rep.results]})
    return rep
