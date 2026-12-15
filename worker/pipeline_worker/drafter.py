"""Instruction drafter: an AI PRE-SCREEN draft of instruction.md, so the ladder can measure a version without waiting at the
human instruction gate. Micro1 requires a human-written instruction.md for the real submission, so every draft is labelled
origin "ai_draft" (instruction record, family flag, Micro1 checklist, HANDOFF.md, dashboard) and the human rewrites it in rv.

Runs as its own service (systemd unit pipeline-instruction-drafter, `python -m pipeline_worker.drafter`), outside the Temporal
workflow (no workflow code changed). Every [pipeline] instruction_drafter_every_s (60 s) it looks for families that hold an
`instruction` hold whose latest instruction row is `waiting`, when [pipeline] instruction_mode = "ai_draft" (API: GET/PUT
/api/settings/stages). Dry-run families only when [dryrun] enabled AND their script opts in ("instruction_drafter": true;
"instruction_mode" overrides the mode for that family, "instruction_fail" makes the mock fail).

Per (family, version), under a Postgres advisory lock (and an in-process set) so there are never two drafts:
  1. instruction.drafting
  2. run_agent(role "instruction", stage config [stages.instruction], sandboxed): the version's environment/ tests/ solution/
     dev/, the spec, the facts checklist and (revision) the previous instruction are read only; the reference library is bound
     by run_agent; the agent writes only /work/out/instruction.md (synced back to data/tasks/<fid>/.pipeline/instruction-drafts/).
     The transcript, prompt and cost are recorded by run_agent as for every agent.
  3. a cheap model-free check (length, placeholder, every path of the facts list present, no ground-rules / internet / cheat
     text, no wording that makes Haiku refuse). Gaps -> one revision pass with the gap list, then the check again.
  4. instruction.drafted, then PUT /api/families/{id}/instruction {text, origin: "ai_draft", run_id, version}; the API stores it
     write-once (instruction.submitted with origin) and the workflow continues to the ladder.
On any failure: instruction.draft_failed (the API turns it into a notification) and the hold stays for the human. A 409 (a
person submitted first, or the gate moved on) is recorded as draft_failed with superseded=true (no notification).
"""
import asyncio
import hashlib
import json
import logging
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from .config import (AGENT_GUIDE, REFLIB, RUN, SECRETS, bind_provider, effective_stages, family_dir, instruction_mode, pg_dsn,
                     settings, version_dir)
from .events import emit
from . import agents, proc, sandbox

log = logging.getLogger("pipeline_worker.drafter")
API = "http://127.0.0.1:8080/api"
MAX_ATTEMPTS = 2          # a drafter killed mid-draft (restart) retries once; a reported failure never retries by itself
PLACEHOLDER_MARK = "To be written by the author"
BANNED = [(r"\bcheat", "\"cheat\" wording"), (r"ground rules", "generic ground rules"), (r"\binternet\b", "mentions the internet"),
          (r"web search|search the web|\bgoogle\b", "mentions web search"), (r"\bgithub\b", "mentions GitHub"),
          (r"(do not|don't|must not) (use|consult|look up|access) (any )?(external|online|documentation)", "bans external sources"),
          (r"\b(as an ai|language model)\b", "talks about AI")]
REFUSAL = ["biolog", "medic", "patient", "pathogen", "cell culture", "assay", "enzyme", "ferment", "pharma", "toxin",
           "lab protocol", "weapon", "explosive", "exploit", "malware", "jailbreak", "surveillance"]


# ---------------------------------------------------------------------------------------------- db + api helpers
def _q(sql, *args):
    with psycopg.connect(pg_dsn(), connect_timeout=5) as c:
        return c.execute(sql, args).fetchall()


class Api:
    """Minimal client for the pipeline API (stdlib only): the same dashboard login the MCP server and the dry run use."""

    def __init__(self):
        self.cookie = None

    def _login(self):
        body = json.dumps({"username": SECRETS.get("DASHBOARD_USER", ""), "password": SECRETS.get("DASHBOARD_PASSWORD", "")}).encode()
        req = urllib.request.Request(API + "/login", data=body, method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            for h in r.headers.get_all("Set-Cookie") or []:
                m = re.match(r"pl_session=([^;]+)", h)
                if m:
                    self.cookie = m.group(1)
        if not self.cookie:
            raise RuntimeError("API login returned no session cookie")

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        for again in (True, False):
            if not self.cookie:
                self._login()
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(API + path, data=data, method=method,
                                         headers={"Content-Type": "application/json", "Cookie": "pl_session=" + self.cookie})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.status, json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                if e.code == 401 and again:
                    self.cookie = None
                    continue
                try:
                    return e.code, json.loads(e.read() or b"{}")
                except Exception:
                    return e.code, {}
        return 401, {}


# ---------------------------------------------------------------------------------------------- what to draft
def _waiting() -> list[dict]:
    rows = _q("""
        select f.id, f.approach::text, coalesce(f.stage_overrides::text, '{}'), i.version, coalesce(i.facts_md, ''), i.prefill
        from families f join instructions i on i.family_id = f.id
        where i.status = 'waiting' and not f.legacy
          and f.status not in ('final', 'failed', 'dropped', 'rejected')
          and exists (select 1 from jsonb_array_elements(f.holds) h where h->>'kind' = 'instruction')
          and i.version = (select max(version) from instructions j where j.family_id = f.id)""")
    out = []
    for fid, approach, overrides, v, facts, prefill in rows:
        try:
            ctx = json.loads(approach or "{}")
        except Exception:
            ctx = {}
        try:
            ov = json.loads(overrides or "{}")
        except Exception:
            ov = {}
        out.append({"fid": fid, "ctx": ctx if isinstance(ctx, dict) else {}, "overrides": ov if isinstance(ov, dict) else {},
                    "version": int(v), "facts": facts, "prefill": prefill})
    return out


def mode_for(fid: str, ctx: dict) -> str | None:
    """ai_draft | human, or None when this family is never drafted (a dry run that did not opt in, or dry runs disabled)."""
    if fid.startswith("dryrun-"):
        if not bool((settings().get("dryrun") or {}).get("enabled", False)):
            return None
        sc = (ctx.get("dryrun") or {}).get("script") or {}
        if not sc.get("instruction_drafter"):
            return None
        return str(sc.get("instruction_mode") or instruction_mode())
    return instruction_mode()


def _history(fid: str, v: int) -> dict:
    rows = _q("""select type, payload from events where family_id=%s and version=%s
                 and type in ('instruction.drafting', 'instruction.drafted', 'instruction.draft_failed')""", fid, v)
    return {"drafting": sum(1 for t, _ in rows if t == "instruction.drafting"),
            "failed": any(t == "instruction.draft_failed" for t, _ in rows)}


def stage_config(item: dict) -> dict:
    """Family override > the family's snapshot > the global effective config (same precedence as the API)."""
    cfg = dict(effective_stages().get("instruction") or {})
    snap = (item["ctx"].get("stages") or {}).get("instruction")
    if isinstance(snap, dict):
        cfg.update(bind_provider(snap))   # a snapshot taken before providers existed means the engine's usual one
    ov = item["overrides"].get("instruction")
    if isinstance(ov, dict):
        cfg.update(ov)
    return cfg


# ---------------------------------------------------------------------------------------------- the cheap check
def check(text: str, facts: str) -> tuple[list[str], list[str]]:
    """Returns (hard errors, gaps). Hard errors fail the draft; gaps get one revision pass and are recorded."""
    hard, gaps = [], []
    t = (text or "").strip()
    words = len(t.split())
    if not t:
        return ["out/instruction.md is missing or empty"], []
    if PLACEHOLDER_MARK.lower() in t.lower():
        hard.append("the text is still the placeholder")
    if words < 120:
        hard.append(f"far too short ({words} words)")
    elif words < 250:
        gaps.append(f"short ({words} words; aim for about 300-600)")
    elif words > 800:
        gaps.append(f"long ({words} words; aim for about 300-600, keep only what the job needs)")
    low = t.lower()
    for path in sorted(set(p.rstrip(".,;:)`'\"") for p in re.findall(r"/app/[A-Za-z0-9._/\-]+", facts or ""))):
        if path and path not in t:
            gaps.append(f"does not state the path {path} from the facts checklist")
    for rx, what in BANNED:
        if re.search(rx, low):
            gaps.append(f"remove: {what}")
    hits = sorted({w for w in REFUSAL if w in low})
    if hits:
        gaps.append("reword neutrally (wording that makes Claude Haiku refuse): " + ", ".join(hits))
    return hard, gaps


# ---------------------------------------------------------------------------------------------- prompts
RULES = """Rules for the text:
1. Coworker voice: write it the way a colleague asks for help at work: the situation, what is needed, where the inputs are,
   what to deliver. Plain English. Headings, lists, file paths, formulas and precise technical detail are fine.
2. The whole assignment is in this one file: the goal, every deliverable and every task-specific requirement. Every behaviour
   the tests check must be stated (or be unambiguously discoverable in the supplied files): each output path (absolute), file
   name, format, keys or columns, units, precision or tolerance, ordering, how any verdict or label is decided, and the exact
   run command when the tests run a program the agent writes.
3. Input paths exactly as the agent sees them inside its container (map environment/ files through environment/Dockerfile),
   never host paths.
4. State the limits that really apply (time per case, memory, offline data), and only those.
5. NO method hints: never say which algorithm, model, library, formula or trick to use, which mechanisms interact, where the
   traps are, or anything from solution/ or dev/ beyond the required facts. Never mention tests/, solution/, dev/ or the
   hidden cases' content.
6. No generic "ground rules", no "do not cheat", nothing about the internet, web search, GitHub or documentation access
   (network access is configured in task.toml, not in the prompt).
7. Avoid the wording that makes Claude Haiku refuse (the list in the guide: life science, biology, medicine, patients, ...);
   describe the domain neutrally.
8. No requirements beyond what the tests check, and no dump of every fact a practitioner would find by looking at the files.
9. About 300-600 words.
10. Write ONLY /work/out/instruction.md. Everything else you can see is read only; write no other file."""


def draft_prompt(fid: str, v: int, vdir: Path, spec: Path, req: Path, prev: Path | None) -> str:
    revision = ""
    if prev:
        revision = f"""
THIS IS A REVISION (v{v}). The previous version's instruction is at {prev} (read only). Start from that text and change only
what this version changed: read {vdir}/dev/INSTRUCTION_NOTES.md and {vdir}/dev/CHANGES.md (if present) and the facts checklist,
compare with the package, and keep everything else as it was."""
    return f"""You are drafting instruction.md for a benchmark task (family {fid}, version v{v}) as an AI PRE-SCREEN DRAFT. The model
tests will run on your text now; a person rewrites the instruction before it is submitted anywhere, and your draft is labelled
as AI-written everywhere.

Read (all read only):
- the task package {vdir}: environment/ (what the agent gets; environment/Dockerfile shows the paths inside the container),
  tests/ (what is checked), solution/ (the reference solution: read it to know what is required, never reveal its method),
  dev/ (builder notes: INSTRUCTION_FACTS.md, NOTES.md, INSTRUCTION_NOTES.md if present). task.toml has the limits.
- the design spec {spec}
- the facts checklist {req}: every fact on it must be stated.
- the reference library {REFLIB}: INDEX.md, and 2-3 of the good examples' task/instruction.md (good/*/task/instruction.md) to
  calibrate voice, length and detail. Never copy their wording or content.
- the guide {AGENT_GUIDE} (see "Wording that makes Claude Haiku refuse").
{revision}
{RULES}

Before you finish, go through tests/ check by check and make sure the draft states each requirement a check depends on; fix
any gap in the file. If {vdir}/dev/DISCLOSURE.md exists, follow it: state everything it says the solver is told (including the
engine or tool defaults it lists) and nothing it lists as a leak.
{_lessons(fid)}
Then reply with a short summary of what you covered (the summary is for the log; the file is what counts)."""


def _lessons(fid: str) -> str:
    try:
        from . import lessons
        return lessons.render_block(fid, "instruction")
    except Exception:
        return ""


def gap_prompt(fid: str, v: int, vdir: Path, gaps: list[str]) -> str:
    return f"""Your AI pre-screen draft of instruction.md for task family {fid} v{v} is at /work/out/instruction.md. An automatic
check found these gaps:
{chr(10).join('- ' + g for g in gaps)}

Revise /work/out/instruction.md ONCE to fix them. The task package is {vdir} (read only); tests/ shows what is checked. Keep what
is already right.

{RULES}"""


# ---------------------------------------------------------------------------------------------- one draft
def _prev_instruction(fid: str, v: int, ctx: dict) -> Path | None:
    from . import instruction
    for pv in range(v - 1, 0, -1):
        if instruction.stored(fid, pv).exists():
            return instruction.stored(fid, pv)
    return None


async def _agent(fid, v, prompt, out_dir: Path, run_ctx, ro, mock_extra):
    mounts = {"rw": [(out_dir, "/work/out", {})], "ro": ro, "cwd": "/work/out", "mock": {"out": "/work/out", **mock_extra}}
    return await agents.run_agent("instruction", fid, v, prompt, out_dir, ctx=run_ctx, mounts=mounts)


def _still_waiting(fid: str, v: int) -> bool:
    r = _q("""select i.status, exists (select 1 from families f, jsonb_array_elements(f.holds) h
                                       where f.id = i.family_id and h->>'kind' = 'instruction')
              from instructions i where i.family_id=%s and i.version=%s""", fid, v)
    return bool(r) and r[0][0] == "waiting" and bool(r[0][1])


async def draft(item: dict, api: Api, attempt: int) -> dict:
    fid, v, ctx = item["fid"], item["version"], item["ctx"]
    cfg = stage_config(item)
    run_ctx = dict(ctx)
    run_ctx["stages"] = {**(ctx.get("stages") or {}), "instruction": cfg}
    sc = ((ctx.get("dryrun") or {}).get("script") or {}) if fid.startswith("dryrun-") else {}
    prev = _prev_instruction(fid, v, ctx) if item.get("prefill") else None
    emit("instruction.drafting", fid, v, attempt=attempt, engine=cfg.get("engine"), model=cfg.get("model"),
         fallback=cfg.get("fallback"), revision=prev is not None, prefill_from=str(prev) if prev else None)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    work = family_dir(fid) / ".pipeline" / "instruction-drafts" / f"v{v}-{stamp}"
    inp, out = work / "in", work / "out"
    inp.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    req = inp / "REQUIREMENTS.md"
    req.write_text(item["facts"] or "(no facts checklist was recorded; derive the facts from the spec and the tests)\n")
    vdir = version_dir(fid, v)
    spec = family_dir(fid) / "spec.md"
    ro = [AGENT_GUIDE, spec, vdir, inp] + ([prev] if prev else [])
    runs, gaps, text = [], [], ""
    try:
        if not sandbox.required():
            raise RuntimeError("the agent sandbox is disabled ([sandbox] enabled = false); the drafter only runs sandboxed")
        res = await _agent(fid, v, draft_prompt(fid, v, vdir, spec, req, prev), out, run_ctx, ro,
                           {"facts": str(req), "prefill": str(prev) if prev else None, "fail": bool(sc.get("instruction_fail"))})
        runs.append(res)
        f = out / "instruction.md"
        text = f.read_text(errors="replace") if f.exists() else ""
        hard, gaps = check(text, item["facts"])
        if not res.get("ok") and not text.strip():
            raise RuntimeError(f"the agent failed ({res.get('engine')}/{res.get('model')}): {str(res.get('result') or '')[-300:]}")
        if hard or gaps:
            log.info("%s v%d: gaps after the first pass: %s", fid, v, hard + gaps)
            res2 = await _agent(fid, v, gap_prompt(fid, v, vdir, hard + gaps), out, run_ctx, ro,
                                {"facts": str(req), "prefill": None, "gaps": hard + gaps, "gap_pass": True, "fail": False})
            runs.append(res2)
            text = f.read_text(errors="replace") if f.exists() else ""
            hard, gaps = check(text, item["facts"])
        if hard:
            raise RuntimeError("the draft failed the check: " + "; ".join(hard))
        if not _still_waiting(fid, v):
            emit("instruction.draft_failed", fid, v, attempt=attempt, superseded=True,
                 reason="the gate closed while drafting (a person submitted, or the task moved on); the draft was not submitted",
                 run_id=_run_id(fid, runs[-1]))
            return {"ok": False, "superseded": True}
        mode = mode_for(fid, ctx)
        if mode != "ai_draft":
            emit("instruction.draft_failed", fid, v, attempt=attempt, superseded=True,
                 reason=f"instruction mode changed to {mode} while drafting; the draft was not submitted", run_id=_run_id(fid, runs[-1]))
            return {"ok": False, "superseded": True}
        run_id = _run_id(fid, runs[-1])
        sha = hashlib.sha256((text if text.endswith("\n") else text + "\n").encode()).hexdigest()
        emit("instruction.drafted", fid, v, attempt=attempt, run_id=run_id, run_ids=[_run_id(fid, r) for r in runs],
             engine=runs[-1].get("engine"), model=runs[-1].get("model"), words=len(text.split()), gaps=gaps,
             passes=len(runs), sha256=sha, draft_path=str(out / "instruction.md"), revision=prev is not None)
        st, body = await asyncio.to_thread(api.call, "PUT", f"/families/{fid}/instruction",
                                           {"text": text, "origin": "ai_draft", "run_id": run_id, "version": v})
        if st == 200:
            log.info("%s v%d: AI draft submitted (%s, %d words)", fid, v, run_id, len(text.split()))
            return {"ok": True, "run_id": run_id, "sha256": body.get("sha256")}
        sup = st == 409
        emit("instruction.draft_failed", fid, v, attempt=attempt, superseded=sup, run_id=run_id,
             reason=f"submit answered HTTP {st}: {body.get('error') or body}")
        return {"ok": False, "superseded": sup}
    except Exception as e:
        log.exception("%s v%d: draft failed", fid, v)
        emit("instruction.draft_failed", fid, v, attempt=attempt, superseded=False, reason=str(e)[:500],
             run_id=_run_id(fid, runs[-1]) if runs else None)
        return {"ok": False, "error": str(e)}


def _run_id(fid: str, res: dict | None) -> str | None:
    t = (res or {}).get("transcript")
    return f"{fid}~{Path(t).name[:-len('.jsonl')]}" if t else None


# ---------------------------------------------------------------------------------------------- loop
class Drafter:
    def __init__(self):
        self.api = Api()
        self.tasks: dict[tuple, asyncio.Task] = {}

    async def _one(self, item: dict, attempt: int):
        key = f"instruction-draft:{item['fid']}:v{item['version']}"
        conn = await asyncio.to_thread(psycopg.connect, pg_dsn(), autocommit=True, connect_timeout=5)
        try:
            got = conn.execute("select pg_try_advisory_lock(hashtext(%s))", (key,)).fetchone()[0]
            if not got:
                log.info("%s: another drafter holds the lock", key)
                return
            if not _still_waiting(item["fid"], item["version"]):
                return
            await draft(item, self.api, attempt)
        finally:
            try:
                conn.close()   # releases the session advisory lock
            except Exception:
                pass

    async def tick(self) -> list[str]:
        for k in [k for k, t in self.tasks.items() if t.done()]:
            self.tasks.pop(k)
        started = []
        for item in await asyncio.to_thread(_waiting):
            key = (item["fid"], item["version"])
            if key in self.tasks:
                continue
            mode = mode_for(item["fid"], item["ctx"])
            if mode != "ai_draft":
                continue
            h = await asyncio.to_thread(_history, *key)
            if h["failed"] or h["drafting"] >= MAX_ATTEMPTS:
                continue   # a failed draft leaves the gate to the human
            self.tasks[key] = asyncio.get_running_loop().create_task(self._one(item, h["drafting"] + 1))
            started.append(f"{key[0]} v{key[1]}")
        return started

    async def run(self, once: bool = False):
        while True:
            try:
                s = await self.tick()
                if s:
                    log.info("drafting: %s", s)
            except Exception:
                log.exception("drafter tick failed")
            if once:
                if self.tasks:
                    await asyncio.gather(*self.tasks.values(), return_exceptions=True)
                return
            every = float((settings().get("pipeline") or {}).get("instruction_drafter_every_s", 60))
            await asyncio.sleep(max(10.0, every))


async def main(argv: list[str]):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # own process registry: the worker reaps data/run/procs/ at its start, which must never kill a running draft
    proc.REG = RUN / "procs-drafter"
    proc.REG.mkdir(parents=True, exist_ok=True)
    reaped = await asyncio.to_thread(proc.reap_stale, None)
    if reaped:
        log.warning("reaped %d leftover drafter process groups", len(reaped))
    log.info("instruction drafter started (mode %s)", instruction_mode())
    await Drafter().run(once="--once" in argv)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
