"""Local pre-submit QC for swe_multimodal tasks (the build's qc stage and `pipeline helix check`).

Runs, locally and before `helix task upload`, the gates that mirror the platform's Quality Gates panel, so the platform
run is a formality rather than a discovery (see docs/swe-qc-gates.md):

  * grading-ID linter   (swe.checks.grading_id_problems)                  -> "Tests & grading" (subset)
  * rv check, stage by stage, with the profile's waivers and pending-human checks
  * media checks        (swe.media, the five deterministic sub-checks)
  * rv judges           (opt-in, only with an explicit --llm-backend, through the gateway)   -> advisory
  * rv probe            (opt-in, with an explicit agent, through the gateway)                -> advisory
  * Harbor oracle       (opt-in; local Docker, no model)

rv 0.0.155 ignores --skip-judges for this realm and a blocking failure in one stage skips every later stage, so each
deterministic stage runs on its own. rv's global judge and probe mode would bill the OpenRouter key in ~/.rv, which is
not ours, so judges and probes never run without an explicit backend. Judges are pipeline work (the gateway);
probes measure a model (Bedrock).

What is SERVER-ONLY and cannot be cleared here (surfaced in the report, never silently "passed"):
  * Media ablation, the Realism judge, the duplicate PR-link check, the Evaluation rollouts.

``ready`` is True only when the ID linter is clean, no rv check blocks (waived ones do not; checks that only wait on
the person's own text are listed under ``human_pending``) and, when required, the media checks are clean.
"""
from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..platforms.results import CheckResult
from . import checks as swe_checks
from . import media as swe_media
from .common import base_env, docker_group, now, redact, write_json

SERVER_ONLY = [
    "Media ablation (platform probe -- make the media essential / justify it in the rollout analysis)",
    "Realism score (platform judge)",
    "Duplicate PR-link (keyed on the upstream PR identity -- use the swe.dedup ledger before building)",
    "Evaluation rollouts (platform-run; `helix task run` is approve-gated)",
]
DEFAULT_STAGES = ["metadata", "files", "structure", "repo", "harness", "dynamic"]
DOCKER_STAGES = {"dynamic"}


@dataclass
class Waiver:
    check: str
    reason: str
    evidence: str = ""


def waivers_from_profile(profile) -> dict[str, Waiver]:
    out = {}
    for w in ((getattr(profile, "data", {}) or {}).get("checks") or {}).get("waivers") or []:
        out[w["check"]] = Waiver(w["check"], w["reason"], w.get("evidence", ""))
    return out


def pending_human_from_profile(profile) -> dict[str, str]:
    return dict(((getattr(profile, "data", {}) or {}).get("checks") or {}).get("pending_human") or {})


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


def _flatten_check_report(obj) -> list[dict]:
    """Tolerant extraction of (name, passed) rows from an rv JSON report that has no records."""
    rows: list[dict] = []

    def _passed(d: dict):
        for k in ("passed", "ok", "success"):
            if isinstance(d.get(k), bool):
                return d[k]
        status = str(d.get("status", d.get("result", ""))).lower()
        if status in ("pass", "passed", "ok", "success"):
            return True
        if status in ("fail", "failed", "error", "blocked"):
            return False
        return None

    def _walk(node, name_hint=""):
        if isinstance(node, dict):
            if any(k in node for k in ("name", "stage", "check")) and _passed(node) is not None:
                rows.append({"name": node.get("name") or node.get("stage") or node.get("check") or name_hint,
                             "passed": _passed(node)})
            for k, v in node.items():
                _walk(v, k)
        elif isinstance(node, list):
            for item in node:
                _walk(item, name_hint)

    _walk(obj)
    return rows


def _run(cmd, runner, timeout_s, env=None):
    if runner is not None:
        return runner(cmd)
    return subprocess.run(docker_group(cmd) if "--stage" in cmd and cmd[cmd.index("--stage") + 1] in DOCKER_STAGES
                          else cmd, cwd="/tmp", env=env or base_env(), capture_output=True, text=True,
                          timeout=timeout_s)


def run_rv_stage(task_dir, stage: str, *, runner=None, env=None, extra=None, out_dir: Path | None = None,
                 timeout_s: int = 5400) -> dict:
    """One `rv check <dir> --json --stage <stage>`; the parsed report with _rc and _seconds."""
    cmd = ["rv", "check", str(task_dir), "--json", "--stage", stage, *(extra or [])]
    t0 = time.time()
    p = _run(cmd, runner, timeout_s, env)
    secrets = [v for k, v in (env or {}).items() if k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")]
    stdout = redact(getattr(p, "stdout", "") or "", secrets)
    if out_dir is not None:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / f"rv-{stage}.json").write_text(stdout)
        (Path(out_dir) / f"rv-{stage}.err").write_text(redact(getattr(p, "stderr", "") or "", secrets))
    try:
        rep = json.loads(stdout or "{}")
    except ValueError:
        rep = {"error": f"rv printed no JSON (exit {getattr(p, 'returncode', None)})"}
    if not isinstance(rep, dict):
        rep = {"value": rep}
    rep["_rc"], rep["_seconds"] = getattr(p, "returncode", None), round(time.time() - t0, 1)
    return rep


def run_rv_check(task_dir, *, profile=None, stages: list[str] | None = None, runner=None,
                 out_dir: Path | None = None, timeout_s: int = 5400) -> dict:
    """The deterministic rv stages, each on its own. Returns {ran, ok, rows, results, stages, exit_code, error}.
    With rv's records, ok means no blocking failure after waivers; without them, the exit code decides."""
    task_dir = Path(task_dir)
    cfg = ((getattr(profile, "data", {}) or {}).get("checks") or {})
    stages = list(stages or cfg.get("deterministic_stages") or DEFAULT_STAGES)
    waivers, pending = waivers_from_profile(profile), pending_human_from_profile(profile)
    out = {"ran": True, "ok": True, "rows": [], "results": [], "stages": {}, "exit_code": 0, "error": None}
    for st in stages:
        try:
            rep = run_rv_stage(task_dir, st, runner=runner, out_dir=out_dir, timeout_s=timeout_s)
        except FileNotFoundError:
            return {"ran": False, "ok": None, "rows": [], "results": [], "stages": out["stages"], "exit_code": None,
                    "error": "rv not found on PATH"}
        except Exception as e:  # noqa: BLE001
            return {"ran": False, "ok": None, "rows": [], "results": [], "stages": out["stages"], "exit_code": None,
                    "error": str(e)}
        rc = rep.get("_rc")
        if rep.get("records"):
            results = normalise(rep, waivers, pending)
            stage_ok = not any(r.blocking and r.status in ("failed", "error") for r in results)
        else:
            results = []
            for row in _flatten_check_report({k: v for k, v in rep.items() if not k.startswith("_")}):
                if row not in out["rows"]:
                    out["rows"].append(row)
            stage_ok = rc == 0
        out["results"] += results
        out["stages"][st] = {"rc": rc, "seconds": rep.get("_seconds"), "records": len(rep.get("records") or []),
                             "ok": stage_ok, "error": rep.get("error")}
        out["ok"] = out["ok"] and stage_ok
        out["exit_code"] = max(out["exit_code"] or 0, rc or 0) if rc is not None else out["exit_code"]
    return out


def run_rv_judges(task_dir, profile, llm_backend: str, *, out_dir: Path | None = None, runner=None) -> dict:
    """rv's judge stage through the gateway (pipeline work); advisory only."""
    if llm_backend != "claude-code":
        raise ValueError("judges run only through the gateway with --llm-backend claude-code")
    from .engines import gateway_env
    env = gateway_env() if runner is None else None
    stage = ((getattr(profile, "data", {}) or {}).get("checks") or {}).get("judge_stage", "judgment")
    rep = run_rv_stage(task_dir, stage, runner=runner, env=env, extra=["--llm-backend", llm_backend], out_dir=out_dir)
    results = [CheckResult(c.name, c.status, False, c.message, "rv-judge")
               for c in normalise(rep, waivers_from_profile(profile), pending_human_from_profile(profile))]
    return {"ran": True, "rc": rep.get("_rc"), "results": results}


def probe_env() -> dict:
    """Probes measure a model, so they run on Bedrock only (never the gateway): Claude Code with the Bedrock key."""
    from .common import BEDROCK_ENV, read_env_file
    b = read_env_file(BEDROCK_ENV)
    if not b.get("AWS_BEARER_TOKEN_BEDROCK") or not b.get("AWS_REGION"):
        raise RuntimeError(f"no Bedrock key or region in {BEDROCK_ENV}")
    return base_env({"AWS_BEARER_TOKEN_BEDROCK": b["AWS_BEARER_TOKEN_BEDROCK"], "AWS_REGION": b["AWS_REGION"],
                     "CLAUDE_CODE_USE_BEDROCK": "1"})


def run_rv_probe(task_dir, mode: str = "all", runner=None, timeout_s: int = 3600, agent: str = "claude-code") -> dict:
    """`rv probe -M <mode> --agent <agent>` with Claude Code on Bedrock. Advisory: ok=True means no defects."""
    task_dir = Path(task_dir)
    if not agent:
        return {"ran": False, "ok": None, "exit_code": None, "error": "probes run only with an explicit agent"}
    cmd = ["rv", "probe", str(task_dir), "-M", mode, "--agent", agent]
    try:
        if runner is not None:
            proc = runner(cmd)
        else:
            proc = subprocess.run(docker_group(cmd), cwd="/tmp", env=probe_env(), capture_output=True, text=True,
                                  timeout=timeout_s)
    except FileNotFoundError:
        return {"ran": False, "ok": None, "exit_code": None, "error": "rv not found on PATH"}
    except Exception as e:  # noqa: BLE001
        return {"ran": False, "ok": None, "exit_code": None, "error": str(e)}
    code = getattr(proc, "returncode", None)
    return {"ran": True, "ok": (code == 0) if code is not None else None,
            "exit_code": code, "output": (getattr(proc, "stdout", "") or "")[-2000:], "error": None}


def _load_swe_profile():
    try:
        from ..platforms import load_profile
        return load_profile("helix-swe-multimodal")
    except Exception:  # noqa: BLE001 - profile is optional; media.py falls back to defaults
        return None


def preflight(task_dir, *, run_probe: bool = False, run_oracle: bool = False, require_media: bool = True,
              executor: str | None = "docker", runner=None, profile=None, stages: list[str] | None = None,
              llm_backend: str | None = None, out_dir: Path | None = None, oracle=None) -> dict:
    """Aggregate the locally-checkable gates into one report (written to out_dir/checks.json when given).

    ready == True  <=>  grading-ID linter clean AND no blocking rv check AND (media checks clean, when required).
    Judges, probes and the oracle (when run) are reported; only the oracle's failure is listed under ``blocking``.
    """
    task_dir = Path(task_dir)
    profile = profile or _load_swe_profile()
    id_problems = swe_checks.grading_id_problems(task_dir)
    check = run_rv_check(task_dir, profile=profile, stages=stages, runner=runner, out_dir=out_dir)
    report = {
        "task_dir": str(task_dir), "started_at": now(),
        "grading_ids": {"ok": not id_problems, "problems": id_problems},
        "rv_check": {k: v for k, v in check.items() if k != "results"},
        "results": [r.to_dict() for r in check.get("results") or []],
        "human_pending": [r.name for r in check.get("results") or [] if r.status == "blocked"],
        "waivers": {k: v.__dict__ for k, v in waivers_from_profile(profile).items()},
        "server_only": SERVER_ONLY,
        "advisory": {},
    }
    media_ok = True
    if require_media:
        media_problems = swe_media.media_problems(task_dir, profile)
        report["media"] = {"ok": not media_problems, "problems": media_problems}
        media_ok = not media_problems
    if llm_backend:
        j = run_rv_judges(task_dir, profile, llm_backend, out_dir=out_dir, runner=runner)
        report["advisory"]["rv_judges"] = {"ran": True, "ok": not any(r.status in ("failed", "error")
                                                                     for r in j["results"]),
                                           "exit_code": j["rc"], "error": None}
        report["results"] += [r.to_dict() for r in j["results"]]
    if run_probe:
        report["advisory"]["rv_probe"] = run_rv_probe(task_dir, runner=runner)
    oracle_ok = True
    if run_oracle:
        from . import runner as swe_runner
        o = (oracle or swe_runner.oracle)(task_dir, jobs_dir=(Path(out_dir) / "jobs") if out_dir else None)
        report["oracle"] = o
        oracle_ok = bool(o.get("ok"))
        report["results"].append(CheckResult("oracle/local-docker", "passed" if oracle_ok else "failed", True,
                                             swe_runner.rewards_json(o), "harbor").to_dict())
    report["blocking"] = [r["name"] for r in report["results"]
                          if r["blocking"] and r["status"] in ("failed", "error")]
    report["ready"] = bool(not id_problems and check.get("ok") is True and media_ok and oracle_ok)
    report["finished_at"] = now()
    if out_dir is not None:
        write_json(Path(out_dir) / "checks.json", report)
    return report


def _format(report: dict) -> str:
    lines = [f"pre-submit QC -- {report['task_dir']}", ""]
    g = report["grading_ids"]
    lines.append(f"[{'PASS' if g['ok'] else 'FAIL'}] grading-ID linter")
    for p in g["problems"]:
        lines.append(f"        - {p}")
    c = report["rv_check"]
    if not c["ran"]:
        lines.append(f"[SKIP] rv check ({c['error']})")
    else:
        lines.append(f"[{'PASS' if c['ok'] else 'FAIL'}] rv check (stages: "
                     + ", ".join(f"{k} {'ok' if v.get('ok') else 'FAIL'}" for k, v in c["stages"].items()) + ")")
        for row in c["rows"]:
            lines.append(f"        {'ok' if row['passed'] else 'FAIL'}: {row['name']}")
    for r in report.get("results") or []:
        if r["status"] != "passed":
            mark = "BLOCKS" if r["blocking"] and r["status"] in ("failed", "error") else r["status"]
            lines.append(f"        {mark}: {r['name']}: {r['message'][:160]}")
    if "media" in report:
        m = report["media"]
        lines.append(f"[{'PASS' if m['ok'] else 'FAIL'}] media checks (present/limits/filenames/references/safety)")
        for p in m["problems"]:
            lines.append(f"        - {p}")
    if "oracle" in report:
        lines.append(f"[{'PASS' if report['oracle'].get('ok') else 'FAIL'}] oracle ({report['oracle'].get('detail')})")
    for name, res in report.get("advisory", {}).items():
        if not res["ran"]:
            lines.append(f"[SKIP] {name} ({res['error']})")
        else:
            lines.append(f"[{'ok' if res['ok'] else 'defects'}] {name} (advisory, exit {res['exit_code']})")
    if report.get("human_pending"):
        lines.append("")
        lines.append("waiting on the person: " + ", ".join(report["human_pending"]))
    lines.append("")
    lines.append("server-only (cannot clear locally):")
    for s in report["server_only"]:
        lines.append(f"        - {s}")
    lines.append("")
    if report["ready"] and report.get("human_pending"):
        lines.append("READY TO UPLOAD: not yet (machine checks clean; the person's part is still open)")
    else:
        lines.append(f"READY TO UPLOAD: {'yes' if report['ready'] else 'no'}")
    return "\n".join(lines)
