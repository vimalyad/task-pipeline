"""Turns every finished trial into a finding with one model call (stage "analyze": engine api): on BetterRate, or through
the gateway with the `anthropic` SDK when the stage's provider is "gateway".

G08: best-effort and non-blocking. The HTTP call runs in a thread, the activity heartbeats after each trial, and each
finding has a deterministic id (job, trial, kind), so a retried activity never duplicates findings. The workflow ignores
an AnalyzeStage failure. The raw evidence (verifier gates, agent log tail) is always stored in the finding, with category
"unanalysed" if the model call fails, the stage engine is "none", or the budget is reached.
"""
import asyncio
import json
import uuid

import httpx

from .config import JOBS, SECRETS, dryrun_cfg, is_gateway, settings, stage_cfg
from .events import emit
from . import db, gateway, proc

CATEGORIES = ["solved", "wrong-approach", "edge-case-slip", "never-ran-own-code", "timeout", "crash",
              "provider-block", "usage-limit", "agent-timeout (scored fail)", "infrastructure-error", "verifier-suspect", "leak-suspect", "other"]
NS = uuid.UUID("6f1c3a52-6b0e-4f7e-9a51-2a8f2b9e0c11")

PROMPT = """You review one attempt by an AI coding agent on a benchmark task. Reply with JSON only:
{{"category": one of {cats}, "route": "how the attempt approached the task, one or two sentences",
"what_went_wrong": "if it failed, the concrete mistake; else empty", "fair": true if the result looks like a fair verdict on the
attempt rather than a task or verifier defect, "summary": "one sentence"}}

Model: {model}. Verifier reward: {reward}. Status: {status}. Gates: {gates}. Error: {error}.
Agent log tail:
{log}
"""


def finding_id(job, trial, kind="analyzer") -> str:
    return str(uuid.uuid5(NS, f"{job}/{trial}/{kind}"))


def _log_tail(job: str, trial: str) -> str:
    for name in ("claude-code.txt", "codex.txt", "oracle.txt"):
        p = JOBS / job / trial / "agent" / name
        if p.exists():
            return p.read_text(errors="replace")[-9000:]
    return ""


def _ask_gateway(prompt: str, family_id: str, version: int, model: str, effort) -> dict | None:
    """One SDK call through the gateway (not BetterRate spend: no reservation; the cost is a list-price estimate)."""
    try:
        r = gateway.complete(prompt, model=model, effort=effort or "low", timeout_s=90)
    except gateway.CallFailed:
        return None
    emit("cost.recorded", family_id, version, provider="gateway", model=model, kind="analyzer",
         usd=round(gateway.cost_usd(model, r.tokens_in, r.tokens_out), 6), tokens_in=r.tokens_in, tokens_out=r.tokens_out,
         billed=False)
    from .qc import extract_report
    return extract_report(r.text, key="category")


def _ask(prompt: str, family_id: str, version: int, model: str, ctx: dict | None) -> dict | None:
    rid = None
    try:
        rid = db.reserve(family_id, "analyzer", db.estimate("analyzer_run") / 8, ctx)
    except Exception:
        return None   # budget reached (or DB down): keep the raw evidence only
    usd = 0.0
    try:
        r = httpx.post(SECRETS["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions", timeout=90,
                       headers={"Authorization": f"Bearer {SECRETS['OPENAI_API_KEY']}"},
                       json={"model": model, "messages": [{"role": "user", "content": prompt}],
                             "response_format": {"type": "json_object"}})
        j = r.json()
        u = j.get("usage") or {}
        p = settings().get("prices", {}).get(model, {})
        usd = u.get("prompt_tokens", 0) / 1e6 * float(p.get("in_per_m", 0.25)) + u.get("completion_tokens", 0) / 1e6 * float(p.get("out_per_m", 2.0))
        emit("cost.recorded", family_id, version, provider="betterrate", model=model, kind="analyzer", usd=round(usd, 6),
             tokens_in=u.get("prompt_tokens", 0), tokens_out=u.get("completion_tokens", 0), billed=True)
        return json.loads(j["choices"][0]["message"]["content"])
    except Exception:
        return None
    finally:
        db.settle(rid, usd, family_id, "analyzer")


async def analyze_stage(inp: dict) -> dict:
    run = inp["run"]
    ctx = inp.get("ctx") or {}
    family_id, version, model = run["family_id"], int(run["version"]), run["model"]
    cfg = stage_cfg("analyze", ctx)
    mock = dryrun_cfg(family_id, ctx) is not None
    findings = []
    for t in run["trials"]:
        proc.heartbeat({"trial": t.get("trial"), "done": len(findings)})
        if t["status"] == "cancelled":
            continue
        evidence = {"job": t.get("job"), "trial": t["trial"], "model": model, "reward": t["reward"], "status": t["status"],
                    "gates": t.get("gates"), "error": t.get("error"), "blocked": t["blocked"], "limit_reset": t["limit_reset"],
                    "duration_s": t.get("duration_s"), "replaced": bool(t.get("replaced")),
                    "agent_timeout": bool(t.get("agent_timeout")), "reward_raw": t.get("reward_raw"),
                    "log_path": str(JOBS / str(t.get("job")) / t["trial"] / "agent")}
        if t["blocked"]:
            res = {"category": "provider-block", "summary": f"{model} attempt stopped by the provider's safety filter", "fair": False}
        elif t["limit_reset"]:
            res = {"category": "usage-limit", "summary": f"{model} attempt hit a usage limit (resets {t['limit_reset']})", "fair": False}
        elif t.get("agent_timeout") or str(t.get("error") or "").startswith("agent-timeout (scored fail)"):
            # timeout-fail: a ladder model's AgentTimeoutError is a scored fail (reward 0), never replaced
            res = {"category": "agent-timeout (scored fail)", "fair": True,
                   "summary": f"{model} attempt timed out (scored fail, reward 0, not replaced; verifier raw reward {t.get('reward_raw')}): {t.get('error')}"}
        elif t["status"] == "error":
            res = {"category": "infrastructure-error", "summary": f"{model} attempt errored (replaced, not a model fail): {t.get('error')}", "fair": False}
        elif mock:
            res = {"category": "solved" if t["reward"] == 1 else "wrong-approach", "summary": f"mock analysis ({cfg.get('engine')}): reward {t['reward']}",
                   "fair": True, "route": "mock"}
        elif cfg.get("engine") in ("none", None):
            res = {"category": "unanalysed", "summary": f"{model} attempt reward {t['reward']} (analyzer off)"}
        else:
            prompt = PROMPT.format(cats=CATEGORIES, model=model, reward=t["reward"], status=t["status"], gates=t.get("gates"),
                                   error=t.get("error"), log=_log_tail(str(t.get("job")), t["trial"]))
            if is_gateway(cfg.get("provider")):
                res = await asyncio.to_thread(_ask_gateway, prompt, family_id, version, cfg.get("model") or gateway.DEFAULT_MODEL,
                                              cfg.get("effort"))
            else:
                res = await asyncio.to_thread(_ask, prompt, family_id, version, cfg.get("model") or "gpt-5.4-mini", ctx)
            res = res or {"category": "unanalysed", "summary": f"{model} attempt reward {t['reward']}"}
        f = {"category": str(res.get("category", "other")), "summary": str(res.get("summary", ""))[:500],
             "evidence": {**evidence, "route": res.get("route"), "what_went_wrong": res.get("what_went_wrong"), "fair": res.get("fair"),
                          "analyzer_engine": "mock" if mock else cfg.get("engine"),
                          "analyzer_provider": None if mock else (cfg.get("provider") or None)}}
        await asyncio.to_thread(emit, "finding.created", family_id, version, finding_id(t.get("job"), t["trial"]), source="analyzer", **f)
        findings.append(f)
    return {"count": len(findings), "categories": sorted({f["category"] for f in findings})}
