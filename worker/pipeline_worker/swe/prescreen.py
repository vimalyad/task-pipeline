"""`pipeline helix prescreen <dir>`: our own difficulty screen with real models, before Helix spends its rollouts.

Harbor on Daytona, stages from the profile (frontier opus x4, no_media opus x2 with the media stripped and the
instruction unchanged, cheap haiku x4; luna has no usable provider and is recorded as skipped). Models run on Bedrock
only: the Harbor process gets a clean environment with the Bedrock key, the region and the Daytona key, and nothing
that routes model traffic anywhere else (no gateway, no ANTHROPIC_BASE_URL). Every trial's tokens go to a ledger and
a run refuses to start when the estimate would pass the profile's budget. Every Daytona sandbox carries the labels
pipeline.owner=helix-prescreen and pipeline.run=<run id>, and each job's sandboxes are deleted when it ends.

Trials are classified with the pipeline's rules (harbor_runs.classify_trial): an exception, a provider error or an
invalid reward is an error, replaced in spirit by Helix's retries and never counted as a fail; an AgentTimeoutError is
a scored fail. Helix's verifier writes reward 1.0 (not "1"), so the reward is read from result.json.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import tomllib
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from ..platforms.results import EvalResult, ladder_from_results
from .common import (BEDROCK_ENV, EVALS_ENV, LOCAL_BIN, ROUTING_VARS, append_jsonl, base_env, data_dir, now,
                     read_env_file, read_json, task_work_dir, write_json)

HARBOR = LOCAL_BIN / "harbor"
LEDGER: Path | None = None          # None: bedrock-ledger.jsonl in the swe data dir
DAYTONA_API = "https://app.daytona.io/api"
ALLOWED_MODEL_VARS = {"AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION"}
BLOCK_RE = re.compile(r"(can't help with this|safety classifier)", re.I)
CLAUDE_PROVIDER_RE = re.compile(r'"api_error_status"\s*:\s*(429|5\d\d)|overloaded_error|"type"\s*:\s*"api_error"', re.I)
AGENT_TIMEOUT_RE = re.compile(r"\bAgentTimeoutError\b")
DEFAULT_TRIAL_ESTIMATE = {"opus": 8.0, "haiku": 0.6}
OWNER_LABEL = "helix-prescreen"


def ledger_path() -> Path:
    return LEDGER or data_dir() / "bedrock-ledger.jsonl"


class BudgetError(RuntimeError):
    pass


def harbor_env(bedrock_file: Path = BEDROCK_ENV, evals_file: Path = EVALS_ENV) -> dict[str, str]:
    """The only environment a model run gets: PATH/HOME, the Daytona key, the Bedrock key and region."""
    b = read_env_file(bedrock_file)
    d = read_env_file(evals_file).get("DAYTONA_API_KEY", "")
    if not b.get("AWS_BEARER_TOKEN_BEDROCK") or not b.get("AWS_REGION"):
        raise RuntimeError(f"no Bedrock key or region in {bedrock_file}")
    if not d:
        raise RuntimeError("no DAYTONA_API_KEY")
    env = base_env({"DAYTONA_API_KEY": d, "AWS_BEARER_TOKEN_BEDROCK": b["AWS_BEARER_TOKEN_BEDROCK"],
                    "AWS_REGION": b["AWS_REGION"]})
    assert_bedrock_only(env)
    return env


def assert_bedrock_only(env: dict) -> None:
    bad = [k for k in env if (k in ROUTING_VARS or k.startswith(("ANTHROPIC_", "OPENAI_", "GATEWAY_", "CLAUDE_CODE_")))
           and k not in ALLOWED_MODEL_VARS]
    if bad:
        raise RuntimeError(f"refusing to run models with routing variables set: {sorted(bad)}")


def bedrock_host(region: str) -> str:
    return f"bedrock-runtime.{region}.amazonaws.com"


@dataclass
class StagePlan:
    stage: str
    model: str
    harbor_model: str
    attempts: int
    variant: str = ""
    skipped: str = ""


def plan(profile, smoke: dict | None = None) -> list[StagePlan]:
    ps = profile.data.get("prescreen") or {}
    models, skip = ps.get("models") or {}, ps.get("skip") or {}
    out = []
    for s in profile.stages:
        n = (smoke or {}).get(s.name, s.attempts) if smoke is not None else s.attempts
        for m in s.models:
            if m in skip or m not in models:
                out.append(StagePlan(s.name, m, "", n, s.variant, skipped=str(skip.get(m) or "no Bedrock model in [prescreen.models]")))
            elif n > 0:
                out.append(StagePlan(s.name, m, models[m], n, s.variant))
    return out


def spent(ledger: Path | None = None) -> float:
    ledger = ledger or ledger_path()
    if not ledger.is_file():
        return 0.0
    total = 0.0
    for line in ledger.read_text().splitlines():
        try:
            total += float(json.loads(line).get("est_usd") or 0)
        except ValueError:
            pass
    return round(total, 2)


def trial_estimate(model: str, ledger: Path | None = None) -> float:
    """Average estimated cost of this model's finished trials so far, or a cautious default."""
    ledger = ledger or ledger_path()
    vals = []
    if ledger.is_file():
        for line in ledger.read_text().splitlines():
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if j.get("model") == model and j.get("est_usd"):
                vals.append(float(j["est_usd"]))
    return max(sum(vals) / len(vals), DEFAULT_TRIAL_ESTIMATE.get(model, 8.0)) if vals else DEFAULT_TRIAL_ESTIMATE.get(model, 8.0)


def estimate_usd(model: str, usage: dict, prices: dict, margin: float = 1.1) -> float:
    p = prices.get(model) or {}
    n_in = int(usage.get("n_input_tokens") or 0)
    n_cache = int(usage.get("n_cache_tokens") or 0)
    n_out = int(usage.get("n_output_tokens") or 0)
    uncached = max(0, n_in - n_cache)
    usd = (uncached * p.get("input", 5.0) + n_cache * p.get("cache_read", 0.5) + n_out * p.get("output", 25.0)) / 1e6
    return round(usd * margin, 4)


def strip_media_copy(task_dir: Path, dest: Path, instruction: str) -> Path:
    """A run copy without media (the folder stays, empty but for the placeholder), instruction unchanged."""
    run_copy(task_dir, dest, instruction)
    media = dest / "environment" / "media"
    for f in media.iterdir():
        if f.name != ".template-placeholder":
            f.unlink() if f.is_file() else shutil.rmtree(f)
    (media / ".template-placeholder").touch()
    return dest


def run_copy(task_dir: Path, dest: Path, instruction: str) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(task_dir, dest, symlinks=True,
                    ignore=shutil.ignore_patterns(".helix*", "jobs", "qc_artifacts", ".seaworthy", "node_modules"))
    (dest / "instruction.md").write_text(instruction)
    return dest


def agent_timeout_multiplier(task_dir: Path, cap_sec: float) -> float:
    t = tomllib.loads((Path(task_dir) / "task.toml").read_text())
    sec = float((t.get("agent") or {}).get("timeout_sec") or 7200)
    return round(min(1.0, cap_sec / sec), 4)


def sandbox_labels(run_id: str, job: str) -> dict[str, str]:
    return {"pipeline.owner": OWNER_LABEL, "pipeline.run": run_id, "pipeline.job": job}


def harbor_cmd(copy: Path, sp: StagePlan, job: str, jobs_dir: Path, multiplier: float, region: str,
               extra_agent_env: dict | None = None, run_id: str = "") -> list[str]:
    c = [str(HARBOR), "run", "-p", str(copy), "-a", "claude-code", "-m", sp.harbor_model, "-k", str(sp.attempts),
         "-n", str(sp.attempts), "-e", "daytona", "--ek", "auto_snapshot=false",
         "--ek", "labels=" + json.dumps(sandbox_labels(run_id or job, job), separators=(",", ":")),
         "--ek", "auto_delete_interval_mins=0", "-o", str(jobs_dir), "-y", "-q",
         "--debug", "--environment-build-timeout-multiplier", "3", "--agent-timeout-multiplier", str(multiplier),
         "--job-name", job, "--allow-agent-host", bedrock_host(region)]
    for k, v in (extra_agent_env or {}).items():
        c += ["--ae", f"{k}={v}"]
    return c


def classify(tdir: Path) -> dict:
    """One trial, following harbor_runs.classify_trial's rules, with Helix's reward.json read from result.json."""
    r = {"trial": tdir.name, "status": "running", "reward": None, "error": None, "duration_s": None, "usage": {},
         "rewards": {}, "harness_error": None}
    log = ""
    for name in ("claude-code.txt",):
        p = tdir / "agent" / name
        if p.exists():
            log = p.read_text(errors="replace")[-60000:]
    j = read_json(tdir / "result.json", None)
    if j is None:
        return r
    ar = j.get("agent_result") or {}
    r["usage"] = {k: ar.get(k) for k in ("n_input_tokens", "n_cache_tokens", "n_output_tokens", "cost_usd")}
    ae = j.get("agent_execution") or {}
    if ae.get("started_at") and ae.get("finished_at"):
        from datetime import datetime
        a = datetime.fromisoformat(str(ae["started_at"]).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(ae["finished_at"]).replace("Z", "+00:00"))
        r["duration_s"] = int((b - a).total_seconds())
    rewards = (j.get("verifier_result") or {}).get("rewards") or {}
    r["rewards"] = rewards
    r["harness_error"] = rewards.get("harness_error")
    exc = j.get("exception_info")
    err = None
    if exc:
        err = (str(exc.get("exception_type") or "") + " " + str(exc.get("exception_message") or "")).strip()[:300] \
            if isinstance(exc, dict) else str(exc)[:300]
    provider = CLAUDE_PROVIDER_RE.search(log)
    blocked = bool(BLOCK_RE.search(log))
    raw = rewards.get("reward")
    if err and AGENT_TIMEOUT_RE.search(err) and not provider:
        r.update(status="scored", reward=0, error=f"agent-timeout (scored fail): {err}", agent_timeout=True)
    elif err:
        r.update(status="error", error=err)
    elif provider:
        r.update(status="error", error="provider error (Claude API): " + provider.group(0)[:120])
    elif raw is not None and j.get("reward_valid") is not False:
        r.update(status="scored", reward=1 if float(raw) >= 1.0 else 0)
    elif j.get("finished_at"):
        r.update(status="error", error="trial finished without a verifier reward")
    if blocked:
        r.update(status="unscored", reward=None, error="provider refusal")
    return r


def _ours(labels: dict, trials: set[str], run_id: str, job: str = "") -> bool:
    """A sandbox of this job (its pipeline.job label, or a harbor.session_id naming one of its trials), or, with no job
    given, any sandbox of this run."""
    if labels.get("pipeline.owner") == OWNER_LABEL and run_id and labels.get("pipeline.run") == run_id:
        if not job or labels.get("pipeline.job") == job:
            return True
    sid = labels.get("harbor.session_id", "")
    return bool(sid) and any(sid == t or sid.startswith(t + "__") for t in trials)


def daytona_cleanup(job_dir: Path, api_key: str, run_id: str = "", job: str | None = None) -> int:
    """Deletes this job's Daytona sandboxes; with job=None and a run_id, every sandbox the run labelled (final sweep)."""
    trials = {t.name for t in job_dir.iterdir() if t.is_dir() and "__" in t.name} if job_dir.is_dir() else set()
    job = job_dir.name if job is None and job_dir.is_dir() else job
    if (not trials and not run_id) or not api_key:
        return 0
    deleted, cursor = 0, None
    for _ in range(100):
        url = f"{DAYTONA_API}/sandbox?limit=200" + (f"&cursor={cursor}" if cursor else "")
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                j = json.loads(resp.read().decode())
        except Exception:
            break
        items = j.get("items", []) if isinstance(j, dict) else (j or [])
        for s in items:
            if _ours(s.get("labels") or {}, trials, run_id, job or ""):
                try:
                    d = urllib.request.Request(f"{DAYTONA_API}/sandbox/{s['id']}", method="DELETE",
                                               headers={"Authorization": f"Bearer {api_key}"})
                    urllib.request.urlopen(d, timeout=30)
                    deleted += 1
                except Exception:
                    pass
        cursor = j.get("nextCursor") if isinstance(j, dict) else None
        if not cursor or not items:
            break
    return deleted


@dataclass
class PrescreenResult:
    task: str
    started_at: str = field(default_factory=now)
    finished_at: str = ""
    smoke: bool = False
    instruction_source: str = ""
    stages: list[dict] = field(default_factory=list)
    evals: list[dict] = field(default_factory=list)
    ladder: dict = field(default_factory=dict)
    decision: str | None = None
    spend_usd: float = 0.0
    tokens: dict = field(default_factory=dict)
    sandboxes_deleted: int = 0
    run_id: str = ""
    projected_usd: float = 0.0
    spent_before_usd: float = 0.0


def pick_instruction(task_dir: Path, task: str, explicit: Path | None = None) -> tuple[str, str]:
    """The person's instruction.md when written; else the study draft (outside the task, label stripped)."""
    from .study import STUDY_LABEL, is_template_instruction
    if explicit:
        text = Path(explicit).read_text()
        src = str(explicit)
    else:
        text = (Path(task_dir) / "instruction.md").read_text()
        src = "instruction.md"
        if is_template_instruction(text):
            draft = task_work_dir(task) / "study" / "instruction.draft.md"
            if not draft.is_file():
                raise RuntimeError("instruction.md is still the template and there is no study draft to screen with; "
                                   "run `pipeline helix study` first or pass --instruction")
            text, src = draft.read_text(), str(draft)
    lines = [l for l in text.splitlines() if STUDY_LABEL not in l]
    text = re.sub(r"<!--.*?-->", "", "\n".join(lines), flags=re.S).strip() + "\n"
    if len(text.split()) < 5:
        raise RuntimeError(f"the instruction from {src} is empty")
    return text, src


def prescreen(task_dir: Path, profile, *, task: str | None = None, smoke: bool = False, instruction: Path | None = None,
              dry_run: bool = False, stages: list[str] | None = None) -> PrescreenResult:
    task_dir = Path(task_dir).resolve()
    task = task or task_dir.name
    ps = profile.data.get("prescreen") or {}
    budget = float(ps.get("budget_usd") or 150)
    cap = float(ps.get("agent_timeout_cap_sec") or 3600)
    prices = ps.get("prices") or {}
    smoke_counts = dict(ps.get("smoke") or {"frontier": 1, "no_media": 1, "cheap": 1}) if smoke else None
    plans = [p for p in plan(profile, smoke_counts) if not stages or p.stage in stages]
    res = PrescreenResult(task=task, smoke=smoke)
    text, res.instruction_source = pick_instruction(task_dir, task, instruction)
    projected = sum(p.attempts * trial_estimate(p.model) for p in plans if not p.skipped)
    already = spent()
    if already + projected > budget:
        raise BudgetError(f"Bedrock estimate {already:.2f} spent + {projected:.2f} projected passes the {budget:.0f} USD cap")
    res.projected_usd, res.spent_before_usd = round(projected, 2), already
    work = task_work_dir(task) / "prescreen"
    jobs = work / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    mult = agent_timeout_multiplier(task_dir, cap)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    run_id = res.run_id = f"{task[:40]}-{stamp}"
    copies_dir = work / "copies" / stamp
    copies = {"": run_copy(task_dir, copies_dir / "with_media", text)}
    if any(p.variant == "strip_media" for p in plans):
        copies["strip_media"] = strip_media_copy(task_dir, copies_dir / "no_media", text)
    env = harbor_env() if not dry_run else base_env()
    region = env.get("AWS_REGION", "us-east-1")
    haiku_id = (ps.get("models") or {}).get("haiku", "").split("/", 1)[-1]
    extra = {"ANTHROPIC_DEFAULT_HAIKU_MODEL": haiku_id, "ANTHROPIC_SMALL_FAST_MODEL": haiku_id} if haiku_id else {}
    threads, outs = [], {}

    def one(sp: StagePlan):
        job = f"{task[:40]}-{sp.stage}-{sp.model}-{stamp}"
        cmd = harbor_cmd(copies[sp.variant], sp, job, jobs, mult, region, extra, run_id)
        rec = {"stage": sp.stage, "model": sp.model, "harbor_model": sp.harbor_model, "attempts": sp.attempts,
               "variant": sp.variant, "job": job, "cmd": cmd, "started_at": now()}
        if dry_run:
            rec["dry_run"] = True
            outs[(sp.stage, sp.model)] = rec
            return
        import subprocess
        t0 = time.time()
        with (work / f"{job}.log").open("w") as logf:
            p = subprocess.Popen(cmd, cwd=work, env=env, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                rc = p.wait(timeout=cap + 2 * 3600)
            except subprocess.TimeoutExpired:
                p.kill()
                rc = -9
        rec.update(rc=rc, seconds=round(time.time() - t0, 1), finished_at=now())
        trials = [classify(t) for t in sorted((jobs / job).glob("*__*")) if t.is_dir()]
        rec["trials"] = trials
        rec["sandboxes_deleted"] = daytona_cleanup(jobs / job, env.get("DAYTONA_API_KEY", ""), run_id, job)
        for t in trials:
            est = estimate_usd(sp.model, t["usage"], prices)
            t["est_usd"] = est
            append_jsonl(ledger_path(), {"ts": now(), "task": task, "job": job, "trial": t["trial"], "stage": sp.stage,
                                  "model": sp.model, "status": t["status"], **{k: v for k, v in t["usage"].items()},
                                  "est_usd": est})
        outs[(sp.stage, sp.model)] = rec

    for sp in plans:
        if sp.skipped:
            res.stages.append({"stage": sp.stage, "model": sp.model, "skipped": sp.skipped})
            continue
        th = threading.Thread(target=one, args=(sp,), daemon=False)
        th.start()
        threads.append(th)
    for th in threads:
        th.join()
    if not dry_run:
        res.sandboxes_deleted += daytona_cleanup(jobs / "__none__", env.get("DAYTONA_API_KEY", ""), run_id, "")
        shutil.rmtree(copies_dir, ignore_errors=True)
    evals = []
    for (stage, model), rec in sorted(outs.items()):
        res.stages.append(rec)
        trials = rec.get("trials") or []
        passes = sum(1 for t in trials if t["status"] == "scored" and t["reward"] == 1)
        fails = sum(1 for t in trials if t["status"] == "scored" and t["reward"] == 0)
        errors = sum(1 for t in trials if t["status"] in ("error", "running"))
        blocked = sum(1 for t in trials if t["status"] == "unscored")
        res.sandboxes_deleted += rec.get("sandboxes_deleted", 0)
        for t in trials:
            for k in ("n_input_tokens", "n_cache_tokens", "n_output_tokens"):
                res.tokens[f"{model}.{k}"] = res.tokens.get(f"{model}.{k}", 0) + int(t["usage"].get(k) or 0)
            res.spend_usd += t.get("est_usd") or 0
        if not dry_run:
            evals.append(EvalResult(stage=stage, model_class=model, variant=rec["variant"], attempts=len(trials),
                                    passes=passes, fails=fails, errors=errors, blocked=blocked))
    res.evals = [e.to_dict() for e in evals]
    res.ladder = ladder_from_results(evals)
    res.decision = profile.decide(res.ladder) if evals else None
    res.spend_usd = round(res.spend_usd, 2)
    res.finished_at = now()
    write_json(work / f"prescreen-{stamp}.json", res.__dict__)
    write_json(work / "prescreen.json", res.__dict__)
    return res
