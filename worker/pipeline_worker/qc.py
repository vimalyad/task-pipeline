"""QC review: a strict Micro1 TerminalCraft review of one task package by `codex` on BetterRate, or by the `claude` CLI through the
gateway when [stages.qc] has engine "claude" and provider "gateway" (never the subscription).

The package is copied to a scratch folder (the reviewer runs there, so it can probe the verifier without touching the real
version; `codex` with --sandbox workspace-write, the `claude` CLI without its web tools). The reviewer ends with one JSON report,
which is parsed, stored write-once under data/store/qc/, and (in the activity) emitted as qc.completed plus one finding per
problem. A gateway review that the gateway did not serve moves on to the stage's next engine (a `codex` fallback).

Standalone use, no events: python -m pipeline_worker.qc <task_dir> <out.json>
"""
import asyncio
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .config import DATA, GATEWAY, REFLIB, SECRETS, STORE, UV, dryrun_cfg, engine_chain, settings, stage_cfg
from . import agents, db, gateway, proc, sandbox

AREAS = ["prompt_quality", "inputs", "verifier", "realism", "scope_fairness", "task_toml", "leakage_gameability", "authorship",
         "data_sourcing"]
RECS = ("PASS", "HOLD", "FAIL")
VERDICTS = ("PASS", "CONCERN", "FAIL")
SCRATCH = Path("/tmp/pipeline-qc")
QC_VENV = DATA / "qc-venv"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", "node_modules", ".venv", "venv", ".pytest_cache",
                                ".mypy_cache", ".ruff_cache", ".cache", ".ipynb_checkpoints", ".DS_Store")

SCHEMA = """{"recommendation": "PASS" | "HOLD" | "FAIL",
 "areas": {"prompt_quality": {"verdict": "PASS" | "CONCERN" | "FAIL", "evidence": "..."}, "inputs": {...}, "verifier": {...},
           "realism": {...}, "scope_fairness": {...}, "task_toml": {...}, "leakage_gameability": {...}, "authorship": {...},
           "data_sourcing": {"verdict": ..., "evidence": "step <1|2|3>: ...", "step": 1 | 2 | 3 | null}},
 "required_fixes": [{"area": "<area>", "severity": "critical" | "major" | "minor",
                     "kind": "leak" | "underspecified" | "too_easy" | "verifier" | "realism" | "packaging" | "other",
                     "fix": "<concrete change: file, what, why>", "evidence": "<what you saw or ran>", "lesson": "<lesson id or omit>"}],
 "optional": ["<nice-to-have improvement>"],
 "human_required": ["<item only a human can do, e.g. 'instruction.md must be written by a human author'>"],
 "previous_fixes": [{"round": <n>, "fix": "<short>", "status": "holds" | "regressed" | "not_applied"}],
 "oscillation": {"detected": true | false, "summary": "<which facts are in tension, if detected>"},
 "lessons": [{"id": "<lesson id from the checklist>", "verdict": "pass" | "fail" | "n/a", "evidence": "<one line>"}]}"""

PROMPT = """You are a strict Micro1 TerminalCraft QC reviewer. Review the benchmark task package in the current directory ({scratch}).
It is a scratch copy made for you: you may run anything and create probe files inside it. Do not repair the package; report.

Layout: instruction.md is the assignment the solving agent sees. task.toml holds metadata, limits and verifier settings.
environment/ is the agent image (Dockerfile plus the data and documents it COPYs to the agent). solution/ is the reference
solution. tests/ is the separate verifier image (test.sh, verify.py, assessor.py or test_outputs.py, private inputs and truth).
dev/ is builder tooling that never reaches any image (generators, dev/validate.py, alternative / wrong / shortcut solvers).
The solving agent works offline with only instruction.md and what environment/Dockerfile copies in, and is judged only by tests/.

Review every area below. Run things rather than guess, and cite files, line numbers and command output as evidence.

EXHAUSTIVE SINGLE PASS. List EVERY issue you find in this one review, not just the first one or two: the builder fixes all of
them in one repair, and each extra review round costs a full rebuild. Rank required_fixes by severity (critical first: would be
rejected; major: a reviewer would likely object; minor: should change), and give each a kind (leak = the solver is told or can
read something it should infer; underspecified = the solver is not told something it needs; too_easy = a shortcut or a weak
model's route passes; verifier, realism, packaging, other). Before you finish, re-read the package once more looking only for
issues you have not listed yet.

DISCLOSURE CONTRACT. If dev/DISCLOSURE.md exists it states what the solver is told, what it must infer, what would count as a
leak and which engine or tool defaults must be stated. Check the package, dev/INSTRUCTION_FACTS.md and the data against it:
anything listed as a leak that the solver can read is a leak; anything the solver must be told (including the engine defaults)
that is missing is underspecified. A fix must never trade one for the other. If the task is built around hidden defects or
hidden state and dev/DISCLOSURE.md is missing, add a required fix (area leakage_gameability, kind underspecified) to write it.

1. prompt_quality: instruction.md is self-contained: the goal, every input path, the exact outputs (names, format, units,
   ordering, tolerances) and the judging rules. Every behaviour the verifier checks is stated in it or discoverable from the
   supplied data and documents. No hidden conventions. No method hints (it must not name the algorithm, the fault to look for or
   the steps to take).
2. inputs: the inputs are sufficient to solve the task and nothing leaks. Check every COPY/ADD line in environment/Dockerfile:
   the agent image must not receive solution/, tests/, dev/, private truth, or files from which the answers follow trivially.
3. verifier: it grades exactly what the instruction asks, no more and no less. Valid alternative answers are accepted (ordering,
   formatting, float tolerance, equivalent representations). Wrong, empty and shortcut answers fail. Probe it yourself: run
   tests/assessor.py (or the equivalent) on the reference output and on hand-made bad outputs (empty file, malformed JSON, missing
   fields, an answer copied from the public example, an answer right on the public case only, a perturbed answer), and run
   `python3 dev/validate.py` (add --json if it supports it) and read its table.
4. realism: real data and a real-world scenario a practitioner would recognise; nothing that looks staged, toy or synthetic
   without reason.
5. scope_fairness: solvable within the agent timeout and resource limits by a strong practitioner; every required fact is
   discoverable from the supplied material; difficulty comes from the problem, not from tricks or volume.
6. task_toml: metadata and the three explanations (difficulty, solution, verification) match the package as built; agent timeout
   between 2 and 6 hours; resources at most 4 vCPU, 16 GB memory, 30 GB storage; network_mode is an allowlist; [verifier]
   environment_mode = "separate" with artifacts declared; no literal answers or truth values in [verifier.env].
7. leakage_gameability: no answer leaks anywhere the agent can read (data, docs, file names, timestamps, metadata, comments);
   no way to pass without solving (hard-coding, reading truth, exploiting the jail or the assessor, degenerate outputs).
8. authorship: Micro1 forbids AI-written instructions and AI-authored technical documents. List instruction.md and every
   documentation file under environment/ (docs folders, README, manuals, *.md / *.txt prose) as HUMAN-REQUIRED items: a human
   must write or rewrite them before submission. The pipeline cannot fix this, so it is never a failure: give this area PASS
   (or CONCERN only for a separate problem), and put these files in human_required, never in required_fixes.
9. data_sourcing: the pipeline's mandatory data sourcing rule. Read the "## Data sourcing" section of dev/NOTES.md (and the
   sources and licences listed there): which step was used - 1 a real resource from the internet, 2 behaviour captured from
   real open-source software the builder ran, 3 synthetic data. For steps 1 and 2 every shipped data file needs a source URL
   and a licence stated on the source's OWN page (or in files that ship with the data, not just the hosting repo) that allows
   commercial redistribution (CC0, CC BY, CC BY-SA, ODbL, PDDL, MIT, Apache-2.0, BSD, public domain, U.S. Government work);
   NC, research-only, registration-locked or unlicensed data is a FAIL. For step 3 the generator, its parameters and seeds must
   be in dev/ and there must be a concrete justification why steps 1 and 2 were impossible; synthetic data without that
   justification is a FAIL with a required fix. Give the step in the evidence (and as "step").

Reference failure patterns. Before reviewing, read {reflib}/INDEX.md (section "Failure patterns") and the CARD.md files under
{reflib}/too-easy/ and {reflib}/good/ (read only, outside the package). If this package repeats a recorded failure pattern
(for example one clear mechanism with a fully specified output, protocol facts stated plainly in the notes, difficulty from a
pile of conventions, no "unresolved" answer where the evidence can be insufficient, staged evidence where a real system could
have been captured, a fractional or AI-judged score), report it as a required fix in the matching area (realism,
scope_fairness, verifier or leakage_gameability) and cite the card. Never copy anything from the library into your report
beyond a short citation.

Verdicts per area: PASS meets the bar; CONCERN is probably acceptable but a QC reviewer may object; FAIL would be rejected.
recommendation: PASS = submit as is (no FAIL area, no required fix); HOLD = must fix the listed items first, design is sound;
FAIL = fundamental defect (unsound verifier, leaked answers, unsolvable, staged). required_fixes are only things that must change,
each concrete enough for a builder agent to apply without asking. optional are nice-to-haves. human_required are the authorship
items and anything else only a human can do.

Environment: `python3` on PATH is Python 3.12 with numpy, scipy and pandas. There is no network and no Docker; read Dockerfiles
instead of building them. You have about {minutes} minutes; keep individual commands short (kill anything that runs over 5 min).

Your final message must end with exactly one JSON object in this shape, and nothing after it:
{schema}
"""


PRE_GATE_NOTE = """
Before the human instruction gate: instruction.md is still the pipeline placeholder BY DESIGN (Micro1 requires a human to write
it later; no agent may write it). Do not FAIL prompt_quality, recommend FAIL, or add a required fix because instruction.md is a
placeholder or because dev/INSTRUCTION_FACTS.md is not copied into the agent image (dev/ never ships; the human will write the
facts into instruction.md). Instead judge prompt_quality on dev/INSTRUCTION_FACTS.md as the list of facts the human
instruction will state: is every input path, output contract, tolerance and judging rule the verifier checks covered there,
with no method hints? Report missing or wrong facts as required fixes to dev/INSTRUCTION_FACTS.md, and list "instruction.md
must be written by a human author" under human_required.
"""


def is_pre_gate(task_path: Path) -> bool:
    from .instruction import PLACEHOLDER
    f = Path(task_path) / "instruction.md"
    try:
        from .rvprompts import PLACEHOLDER as RV_PLACEHOLDER
        return f.read_text(errors="replace").strip() in (PLACEHOLDER.strip(), RV_PLACEHOLDER.strip())
    except OSError:
        return False


def pre_gate_note(task_path: Path) -> str:
    return PRE_GATE_NOTE if is_pre_gate(task_path) else ""


def downgrade_pre_gate(report: dict, task_path: Path) -> dict:
    """Defence in depth: before the gate a FAIL whose only failing area is prompt_quality (the placeholder) and that has no
    required fix is not a blocking verdict; it becomes HOLD (non-blocking without fixes) and is marked as such."""
    if report.get("recommendation") != "FAIL" or report.get("required_fixes") or not is_pre_gate(task_path):
        return report
    fails = [n for n, a in (report.get("areas") or {}).items() if a.get("verdict") == "FAIL"]
    if set(fails) <= {"prompt_quality"}:
        report["recommendation"] = "HOLD"
        report["pre_gate_downgrade"] = "FAIL from prompt_quality on the placeholder instruction.md only; downgraded to HOLD"
    return report


DS_STEP_RE = re.compile(r"(?im)^[\s>*_`#-]*data[ -]sourcing step[*_`\s]*[:=-]?[*_`\s]*([123])\b")
DS_WHY_RE = re.compile(r"(?is)why not steps?\s*1\s*(?:and|&|,)\s*2\s*[:.-]\s*(\S.{40,})")
GEN_RE = re.compile(r"(?i)^(generate|gen_|synth|simulate|make_data|make_cases|tinygen|tracegen|world)\w*\.py$")


def datasource_check(task_dir: Path) -> dict:
    """Model-free check of the data sourcing record in dev/NOTES.md (deterministic, so it also runs on mock reviews).
    Returns {"verdict": PASS|CONCERN|FAIL, "step": 1|2|3|None, "evidence": str, "fix": str|None}."""
    notes = Path(task_dir) / "dev" / "NOTES.md"
    text = notes.read_text(errors="replace") if notes.is_file() else ""
    dev = Path(task_dir) / "dev"
    gens = sorted(p.name for p in dev.glob("*.py") if GEN_RE.match(p.name)) if dev.is_dir() else []
    m = DS_STEP_RE.search(text)
    step = int(m.group(1)) if m else None
    licence_links = [l for l in text.splitlines() if re.search(r"licen[cs]e", l, re.I) and re.search(r"https?://", l)]
    synthetic_words = bool(re.search(r"\b(fully synthetic|synthetic data|seeded generator|generated by|synthetic)\b", text, re.I))
    ev = [f"dev/NOTES.md {'present' if text else 'missing'}", f"recorded step: {step}", f"generator files in dev/: {gens or 'none'}",
          f"licence lines with a link: {len(licence_links)}"]
    if not text:
        return {"verdict": "FAIL", "step": None, "evidence": "; ".join(ev),
                "fix": "dev/NOTES.md is missing: add a '## Data sourcing' section with 'Data sourcing step: <1|2|3>', every data "
                       "file's source URL, licence and licence URL (from the source's own page), and for step 3 a "
                       "'Why not steps 1 and 2:' justification (pipeline data sourcing rule)."}
    if step is None:
        return {"verdict": "FAIL", "step": None, "evidence": "; ".join(ev),
                "fix": "dev/NOTES.md does not record which data sourcing step was used: add '## Data sourcing' with the line "
                       "'Data sourcing step: <1|2|3>' and the evidence for it (sources, licence links; for step 3 the "
                       "'Why not steps 1 and 2:' justification)."}
    if step == 3:
        why = DS_WHY_RE.search(text)
        if not why:
            return {"verdict": "FAIL", "step": 3, "evidence": "; ".join(ev) + "; no 'Why not steps 1 and 2:' justification",
                    "fix": "The package uses synthetic data (data sourcing step 3) without justifying it: either source real data "
                           "(step 1) or capture it from real software (step 2), or add to dev/NOTES.md a concrete 'Why not steps "
                           "1 and 2:' paragraph (what was searched, why no licensed real data or real system fits)."}
        if not gens:
            return {"verdict": "FAIL", "step": 3, "evidence": "; ".join(ev),
                    "fix": "Synthetic data (step 3) needs its generator, parameters and seeds in dev/ (for example dev/generate.py)."}
        return {"verdict": "PASS", "step": 3, "evidence": "; ".join(ev) + "; justification: " + why.group(1)[:200]}
    if not licence_links:
        return {"verdict": "FAIL", "step": step, "evidence": "; ".join(ev),
                "fix": f"Data sourcing step {step} needs licence evidence: for every shipped data file record the source URL, the "
                       "licence and the URL of the licence statement on the source's own page in dev/NOTES.md."}
    if step == 1 and gens and synthetic_words and not DS_WHY_RE.search(text):
        return {"verdict": "CONCERN", "step": 1, "evidence": "; ".join(ev) + "; a generator and 'synthetic' wording are present: "
                "say which parts are real and which are seeded", "fix": None}
    return {"verdict": "PASS", "step": step, "evidence": "; ".join(ev)}


def apply_datasource_check(report: dict, task_dir: Path) -> dict:
    """Merge the native data sourcing check into a normalised report: the worse verdict wins, a FAIL adds a required fix,
    and a PASS recommendation with a required fix becomes HOLD."""
    chk = datasource_check(task_dir)
    rank = {"PASS": 0, "CONCERN": 1, "FAIL": 2}
    area = (report.get("areas") or {}).get("data_sourcing") or {"verdict": "PASS", "evidence": ""}
    verdict = max(area.get("verdict", "PASS"), chk["verdict"], key=lambda x: rank.get(x, 1))
    model_ev = area.get("evidence", "")
    model_ev = "" if model_ev == "reviewer did not report this area" else model_ev
    report.setdefault("areas", {})["data_sourcing"] = {
        "verdict": verdict, "evidence": (f"native check: {chk['evidence']}" + (f" | reviewer: {model_ev}" if model_ev else ""))[:4000],
        "step": chk["step"]}
    report["data_sourcing"] = chk
    if chk["verdict"] == "FAIL" and chk.get("fix"):
        fixes = report.setdefault("required_fixes", [])
        if not any(f.get("area") == "data_sourcing" and f.get("fix") == chk["fix"] for f in fixes):
            fixes.append({"area": "data_sourcing", "fix": chk["fix"], "evidence": "native check: " + chk["evidence"]})
        if report.get("recommendation") == "PASS":
            report["recommendation"] = "HOLD"
    return report


def qc_settings() -> dict:
    s = settings().get("qc", {})
    return {"enabled": bool(s.get("enabled", True)), "model": str(s.get("model", "gpt-6.1-sol")),
            "timeout_min": float(s.get("timeout_min", 45)), "block_on": list(s.get("block_on", ["FAIL", "HOLD"])),
            "human_only_nonblocking": bool(s.get("human_only_nonblocking", True))}


def _heartbeat(details: dict):
    try:
        activity.heartbeat(details)
    except RuntimeError:
        pass  # not inside an activity (standalone run)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def _write_once(path: Path, data: str) -> Path:
    """Never overwrite: if the name is taken, add a timestamp (and a counter)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    p, n = path, 0
    while p.exists():
        n += 1
        p = path.with_name(f"{path.stem}-{_stamp()}{'' if n == 1 else f'-{n}'}{path.suffix}")
    with p.open("x") as f:
        f.write(data)
    return p


def ensure_python() -> Path:
    """A Python 3.12 with numpy/scipy/pandas the sandboxed reviewer can use (uv needs network and a writable cache)."""
    py = QC_VENV / "bin" / "python"
    if not py.exists():
        import subprocess
        subprocess.run([str(UV), "venv", "-q", "--python", "3.12", str(QC_VENV)], check=True)
        subprocess.run([str(UV), "pip", "install", "-q", "--python", str(py), "numpy", "scipy", "pandas"], check=True)
    return QC_VENV / "bin"


def copy_task(task_path: Path, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(task_path, dest, ignore=IGNORE, symlinks=True)
    return dest


async def _run_codex(cmd: list[str], cwd: Path, env: dict, out_path: Path, timeout_s: float, family_id: str | None = None) -> tuple[int, bool]:
    """Stream Codex JSONL to a write-once file, heartbeat, kill the process group at the timeout or on cancellation."""
    return await proc.run_logged(cmd, cwd=cwd, env=env, out_path=out_path, timeout_s=timeout_s, kind="qc", family_id=family_id,
                                 open_mode="xb")


def _messages(text: str) -> list[str]:
    """Agent message texts from a `codex` JSONL stream or a `claude` CLI stream-json transcript, in order."""
    out = []
    for line in text.splitlines():
        try:
            o = json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict):
            continue
        it = o.get("item") or {}
        if o.get("type") == "item.completed" and it.get("type") in ("agent_message", "assistant_message") and it.get("text"):
            out.append(str(it["text"]))
        if o.get("type") == "assistant":
            content = (o.get("message") or {}).get("content") or []
            texts = [str(b.get("text")) for b in content if isinstance(b, dict) and b.get("type") == "text" and b.get("text")]
            if texts:
                out.append("\n".join(texts))
    return out


def extract_report(text: str, key: str = "recommendation") -> dict | None:
    """The last JSON object in `text` that has `key` (tolerates code fences and prose around it). Also used by research.py."""
    dec = json.JSONDecoder()
    found = None
    i = text.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(text, i)
            if isinstance(obj, dict) and key in obj:
                found = obj
                i = text.find("{", end)
                continue
        except Exception:
            pass
        i = text.find("{", i + 1)
    return found


def _authorship_items(task_dir: Path) -> list[str]:
    items = ["instruction.md must be written by a human author (Micro1 forbids AI-written instructions)"]
    env = task_dir / "environment"
    docs = []
    if env.exists():
        for p in sorted(env.rglob("*")):
            rel = p.relative_to(task_dir).as_posix()
            if p.is_file() and (p.suffix.lower() in (".md", ".txt", ".rst", ".pdf", ".html", ".adoc")
                                or p.name.lower().startswith("readme")) and not p.name.upper().startswith("LICENSE"):
                docs.append(rel)
    if docs:
        shown = ", ".join(docs[:30]) + (f" and {len(docs) - 30} more" if len(docs) > 30 else "")
        items.append(f"technical documents under environment/ must be human-authored: {shown}")
    return items


SEVERITIES = ["critical", "major", "minor"]
KINDS = ("leak", "underspecified", "too_easy", "verifier", "realism", "packaging", "other")
LEAK_RE = re.compile(r"\b(leak\w*|hint\w*|announc\w*|reveal\w*|disclos\w*|suspicion|give[s]? away|tells? the solver|"
                     r"seed-bearing|answers? (?:is|are) (?:visible|readable)|do(?:es)? not (?:tell|announce))", re.I)
EASY_RE = re.compile(r"\b(too easy|shortcut|trivial\w*|solvable without|degenerate|baseline\b.{0,60}\b(?:pass|succeed|fail)\w*)", re.I)
UNDER_RE = re.compile(r"\b(underspecif\w*|unspecified|not stated|unstated|clarify|define[sd]?|state the|state that|states? which|"
                      r"missing (?:fact|rule)|ambigu\w*|add\b.{0,60}INSTRUCTION_FACTS|complete dev/INSTRUCTION_FACTS|"
                      r"engine defaults?|document the)", re.I)


def classify_fix(fx: dict) -> str:
    """The reviewer's kind when valid, else a keyword reading of the fix (older reports have no kind)."""
    k = str(fx.get("kind") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if k in KINDS:
        return k
    t = f"{fx.get('fix', '')}"
    if LEAK_RE.search(t):
        return "leak"
    if EASY_RE.search(t):
        return "too_easy"
    if UNDER_RE.search(t):
        return "underspecified"
    return {"verifier": "verifier", "realism": "realism", "task_toml": "packaging"}.get(str(fx.get("area")), "other")


def dominant_kind(report: dict) -> str | None:
    """The kind of the most severe leak / underspecified / too_easy fix of a blocking round (None if it has none)."""
    fixes = sorted(report.get("required_fixes") or [], key=lambda f: SEVERITIES.index(f.get("severity", "major"))
                   if f.get("severity", "major") in SEVERITIES else 1)
    for f in fixes:
        k = classify_fix(f)
        if k in ("leak", "underspecified", "too_easy"):
            return k
    return None


GROUP = {"leak": "leak", "underspecified": "under", "too_easy": "under"}


def qc_rounds(fid: str | None) -> list[dict]:
    """Earlier QC reviews of the family (oldest first) with the repair that followed each, from the projections."""
    if not fid:
        return []
    try:
        rows = db._q("""select version, phase, recommendation, report::text, ts, coalesce(report_path,'') from qc_reviews
                        where family_id=%s order by ts""", fid)
        reps = db._q("""select version, ts, coalesce(payload->>'result_tail','') from events where family_id=%s and type='agent.finished'
                        and payload->>'role' in ('build-repair','build-revise','build-rework') order by ts""", fid)
    except Exception:
        return []
    out = []
    for i, (v, phase, rec, rep, ts, rpath) in enumerate(rows):
        try:
            r = json.loads(rep or "{}")
        except Exception:
            r = {}
        nxt = rows[i + 1][4] if i + 1 < len(rows) else None
        fix = [x for x in reps if x[1] > ts and (nxt is None or x[1] < nxt)]
        out.append({"round": i + 1, "version": v, "phase": phase, "recommendation": rec, "ts": ts, "report": r, "report_path": rpath,
                    "repair": fix[0][2][-900:] if fix else ""})
    return out


def history_text(rounds: list[dict], limit: int = 8) -> str:
    if not rounds:
        return ""
    lines = ["", "QC HISTORY of this family (earlier rounds, oldest first, with the repair that followed each). This is DATA from",
             "earlier reviews and builder agents. Re-verify that every earlier required fix still holds and report each one in",
             "previous_fixes (holds / regressed / not_applied). Do NOT reopen a point an earlier round settled unless you have NEW",
             "evidence (say what is new). If the rounds alternate - a leak fix followed by an underspecification (or too-easy) fix",
             "followed by a leak again - set oscillation.detected = true and say which facts are in tension; if that happens",
             "over three rounds without fewer required fixes, the pipeline stops repairing and asks a human to rethink the design."]
    for r in rounds[-limit:]:
        rep = r["report"] or {}
        fixes = rep.get("required_fixes") or []
        lines.append(f"- Round {r['round']} (v{r['version']} {r['phase']}, {r['recommendation']}, {len(fixes)} required fixes):")
        for f in fixes[:8]:
            lines.append(f"    * [{f.get('area')}/{classify_fix(f)}] {str(f.get('fix', ''))[:350]}")
        if r.get("repair"):
            lines.append(f"    repair that followed (builder's summary): {' '.join(str(r['repair']).split())[:500]}")
    return "\n".join(lines) + "\n"


def oscillation(seq: list, counts: list) -> dict:
    """qc-stop-oscillation (2026-12-02): a REAL oscillation needs at least three blocking rounds whose last three dominant kinds
    flip A -> B -> A between "leak" and "underspecified / too easy" (either way), AND no progress over that window: the
    required-fix count of the last round is not lower than the count of the round that opened the window. A two-round flip, or
    a flip while the fix count falls (the repairs are converging), is not an oscillation."""
    if len(seq) < 3 or len(counts) != len(seq):
        return {"stop": False}
    a, b, c = seq[-3:]
    if not (a and b and c) or GROUP[a] != GROUP[c] or GROUP[a] == GROUP[b]:
        return {"stop": False}
    if int(counts[-1]) < int(counts[-3]):
        return {"stop": False, "converging": True}
    return {"stop": True, "why": f"the last three QC rounds flipped {a} -> {b} -> {c} and the required fixes did not go down "
                                 f"({counts[-3]} -> {counts[-1]})"}


def stop_rule(fid: str | None, v: int, phase: str, report: dict, blocking: bool, report_path: str = "") -> dict:
    """B.5 stop rule (qc-stop-oscillation): stop repairing a version and put the family on a design_rethink hold only on a
    real oscillation (see oscillation(): >= 3 blocking pre-ladder rounds, an A -> B -> A flip between leak and
    underspecified / too easy, and a required-fix count that did not decrease). The reviewer's own oscillation flag is
    quoted in the summary but no longer stops the repairs on its own. The result carries the round kinds and fix counts
    (sequence, fix_counts) so the workflow can check the same rule."""
    out = {"stop": False, "rule": 2}
    if not fid or not blocking or phase not in ("pre-ladder", "rerun"):
        return out
    # the current round may already be projected (qc.completed is emitted first): leave it out by its report path
    prev = [r for r in qc_rounds(fid) if r["version"] == v and r["phase"] in ("pre-ladder", "rerun")
            and (not report_path or r.get("report_path") != report_path)
            and r["recommendation"] in ("HOLD", "FAIL") and (r["report"] or {}).get("required_fixes")]
    cur = dominant_kind(report)
    seq = [dominant_kind(r["report"]) for r in prev] + [cur]
    counts = [len((r["report"] or {}).get("required_fixes") or []) for r in prev] + [len(report.get("required_fixes") or [])]
    out.update({"sequence": seq, "fix_counts": counts, "rounds": len(seq)})
    osc = oscillation(seq, counts)
    if osc.get("converging"):
        out["converging"] = True
    if osc["stop"]:
        out["stop"] = True
        out["why"] = osc["why"]
        rev = (report.get("oscillation") or {}).get("summary") or ""
        out["summary"] = (f"QC is going back and forth on v{v}: {out['why']} (round kinds: {', '.join(str(x) for x in seq)}; "
                          f"required fixes per round: {', '.join(str(x) for x in counts)}). "
                          + (f"Reviewer: {rev} " if rev else "")
                          + "More repairs would keep trading a leak for an underspecification. Rethink the design: decide what the "
                            "solver is told and what it must infer (dev/DISCLOSURE.md), then use repair_from_hold with that decision, "
                            "release the hold to run the ladder anyway, or drop.")[:1800]
    return out


def qc_extras(family_id: str | None, phase: str) -> tuple[str, list[str], int]:
    """(prompt text, lesson ids, history rounds): QC history (B.2) and the lessons checklist (A.4)."""
    if not family_id or family_id in ("standalone",):
        return "", [], 0
    rounds = qc_rounds(family_id)
    txt = history_text(rounds)
    try:
        from . import lessons as L
        lt, ids = L.qc_checklist(family_id)
    except Exception:
        lt, ids = "", []
    return txt + lt, ids, len(rounds)


def apply_lessons(report: dict, ids: list[str]) -> dict:
    try:
        from . import lessons as L
        report["lessons"] = L.qc_verdicts(report.get("lessons"), ids)
    except Exception:
        report["lessons"] = []
    return report


def normalise(raw: dict | None, task_dir: Path, raw_text: str, parse_route: str) -> dict:
    """Coerce the reviewer's JSON into the fixed shape; authorship is always HUMAN-REQUIRED, never a failure."""
    if raw is None:
        return {"recommendation": "UNPARSED", "areas": {}, "required_fixes": [], "optional": [],
                "human_required": _authorship_items(task_dir), "raw_text": raw_text[-20000:], "parse": parse_route}
    rec = str(raw.get("recommendation", "")).strip().upper()
    areas = {}
    for name, a in (raw.get("areas") or {}).items():
        a = a if isinstance(a, dict) else {"verdict": str(a)}
        v = str(a.get("verdict", "")).strip().upper()
        areas[str(name)] = {"verdict": v if v in VERDICTS else "CONCERN", "evidence": str(a.get("evidence", ""))[:4000]}
    for name in AREAS:
        areas.setdefault(name, {"verdict": "CONCERN", "evidence": "reviewer did not report this area"})
    human = [str(x if isinstance(x, str) else json.dumps(x)) for x in (raw.get("human_required") or [])]
    fixes = []
    for fx in raw.get("required_fixes") or []:
        fx = fx if isinstance(fx, dict) else {"area": "other", "fix": str(fx), "evidence": ""}
        item = {"area": str(fx.get("area", "other")), "fix": str(fx.get("fix", ""))[:4000], "evidence": str(fx.get("evidence", ""))[:4000]}
        sev = str(fx.get("severity", "")).strip().lower()
        item["severity"] = sev if sev in SEVERITIES else "major"
        item["kind"] = classify_fix({**item, "kind": fx.get("kind")})
        if fx.get("lesson"):
            item["lesson"] = str(fx.get("lesson"))[:40]
        if item["area"] == "authorship":
            human.append(item["fix"])
        else:
            fixes.append(item)
    if areas["authorship"]["verdict"] == "FAIL":
        areas["authorship"]["verdict"] = "CONCERN"
    for item in _authorship_items(task_dir):
        if item not in human:
            human.append(item)
    if rec not in RECS:
        rec = "UNPARSED"
    fixes.sort(key=lambda f: SEVERITIES.index(f.get("severity", "major")))
    osc = raw.get("oscillation") if isinstance(raw.get("oscillation"), dict) else {}
    return {"recommendation": rec, "areas": areas, "required_fixes": fixes,
            "optional": [str(x if isinstance(x, str) else json.dumps(x)) for x in (raw.get("optional") or [])],
            "human_required": human, "parse": parse_route,
            "previous_fixes": [x for x in (raw.get("previous_fixes") or []) if isinstance(x, dict)][:60],
            "oscillation": {"detected": bool(osc.get("detected")), "summary": str(osc.get("summary") or "")[:1500]},
            "lessons": [x for x in (raw.get("lessons") or []) if isinstance(x, dict)][:80]}


# ---------------------------------------------------------------- human-only items (qc-human-only, 2026-12-04)
# Items no agent can do inside the pipeline: the rights holder's grant for first-party material, runs on the hosted /
# separate verifier or a submission runner (no Docker here), timed blind or clean-room solves and the model ladder after the
# human gate. They are non-blocking human pre-submission items: the prompt asks the reviewer to put them in human_required,
# and apply_human_only moves any that still land in required_fixes (conservatively, clause by clause).

HUMAN_ONLY_NOTE = """
HUMAN-ONLY PRE-SUBMISSION ITEMS. Some things only the human user can do, outside this pipeline. Put them in human_required,
never in required_fixes, and never let them by themselves make an area FAIL or the recommendation HOLD or FAIL:
(a) a commercial redistribution grant, release or signature from the rights holder for first-party, benchmark-authored data,
    code or captures (the human user is the rights holder; only they can sign);
(b) running anything on the hosted, separate or production verifier, a submission runner or a hosted build allowlist, or
    running the exact packaged image through tests/test.sh in the hosted runtime (there is no Docker in this sandbox);
(c) a timed blind or clean-room solve, expert authoring time measured from an independent solve, or the model ladder after
    the human instruction gate (the pipeline runs the ladder itself).
The agent-doable parts stay required fixes when they are missing: the licence notice (for example CC BY 4.0 for first-party
material) with its per-file mapping in dev/NOTES.md, licence or public-domain evidence for third-party data, probe and harness
code, the in-sandbox verifier checks (dev/validate.py, tests/assessor.py), and task.toml estimates and timeouts within the
allowed range. Write each required fix with only the agent-doable work in it and list the human part separately in
human_required.
"""

HUMAN_ONLY_TAG = "qc-human-only"
_HO_GRANT = re.compile(r"\bgrants?\b", re.I)
_HO_GRANT_CTX = re.compile(r"redistribut|rights?[- ]holder|licen[cs]|licensor|provenance|attribut", re.I)
# a grant clause that also asks for agent-doable licence work (notice, mapping, URLs) stays required
_HO_GRANT_AGENT = re.compile(r"\bnotices?\b|\bCC[- ]?BY\b|attribution|\bmap(?:ping|s)?\b|per-path|per-file|\bURLs?\b|"
                             r"licen[cs]e (?:text|file)|public[- ]domain|manifest", re.I)
_HO_HOSTED = re.compile(r"\bhosted\b|(?:submission|hosted|supported|target|that|actual|production|separate[- ]verifier) runner\b|"
                        r"host with Docker|(?:supported|actual|intended|hosted|production) (?:verifier )?host\b|\bcontainer\b|"
                        r"\bimage\b|tests/Dockerfile|build allowlist|production (?:separate[- ])?verifier|target (?:verifier )?runtime|actual (?:hosted )?(?:separate )?verifier",
                        re.I)
# a run verb, not part of a file name (dev/validate.py) and not 'build allowlist'
_HO_RUN = re.compile(r"(?<![\w/.-])(?:run|runs|rerun|running|build(?! allowlist)|demonstrate|exercise|execute|publish|attach|"
                     r"validate|confirm|resolve)(?![\w/.-])", re.I)
_HO_BLIND = re.compile(r"clean[- ]room|\bblind solve|timed (?:independent )?solve|time a blind|timed attempts?|timed trial|"
                       r"timed authoring run|fresh solve|independent solve\b|clean solve|independent timed", re.I)
_HO_LADDER = re.compile(r"\bladder\b", re.I)
_HO_LADDER_CTX = re.compile(r"human instruction gate|human author(?:ing|ship)|\bladder the\b|\b(?:run|rerun|complete)\b", re.I)
_HO_ALT = re.compile(r"\bor (?:a |the |clearly )?(?:documented|justified|existing|matching|revise|identify|document|justify)", re.I)
# leading verbs of agent-doable work (edit files, write code): such a clause is never moved
_HO_AGENT_LEADS = {"add", "write", "extend", "implement", "make", "enforce", "give", "change", "correct", "bound", "apply", "align",
                   "remove", "update", "define", "clarify", "bundle", "regenerate", "initialize", "distinguish", "reconcile",
                   "package", "set", "revise", "state", "map", "anchor", "identify", "put", "declare", "establish",
                   "ensure", "refresh", "qualify", "label", "describe", "support", "audit", "ship", "copy", "fix", "move",
                   "delete", "rename", "split"}
_HO_DEP_LEADS = {"record", "save", "archive", "attach", "confirm"}
_HO_FILES = re.compile(r"\.json\b|\.txt\b|reward|assessment|transcript|\blogs?\b", re.I)
_HO_DEP_IF = re.compile(r"\b(?:grant|runner|host|tier|solve|budget|backend|neither|misses|startup)\b", re.I)
_HO_RESULT = re.compile(r"\b(?:result|results|transcript|outcome|outcomes|evidence|reward|measured|observed)\b", re.I)
_HO_CLAUSE = re.compile(r",?\s+(?:and|then)\s+(?=(?:then\s+)?(?:ship|map|identify|update|package|add|publish|preserve|keep|put|"
                        r"anchor|link|bundle|refresh|record|extend|state|include|retain|use|attach|confirm|save|document)\b)|"
                        r",\s+then\s+", re.I)


def _ho_clauses(text: str) -> list[str]:
    """Sentences; a sentence that does not open with an agent verb is also cut at ', and <verb>' (a piece under four words
    is merged into the next, so 'Complete and record the ladder' stays whole)."""
    out = []
    for s in re.split(r"(?<=[.;])\s+(?=[A-Z/])", text.strip()):
        w = re.findall(r"[A-Za-z]+", s)
        if not w or w[0].lower() in _HO_AGENT_LEADS:
            out.append(s.strip())
            continue
        parts, carry = [], ""
        for c in [c.strip() for c in _HO_CLAUSE.split(s) if c and c.strip()]:
            c = f"{carry} and {c}" if carry else c
            if len(c.split()) < 4:
                carry = c
                continue
            parts.append(c)
            carry = ""
        if carry:
            parts = parts[:-1] + [f"{parts[-1]} and {carry}"] if parts else [carry]
        out += parts
    return out


def _ho_kind(clause: str, grant_ctx: bool) -> tuple[str, str | None]:
    """('H', category) human-only, ('D', None) only records or uses the human step's result, ('Q', None) a keep/preserve
    qualifier, ('A', None) agent-doable (the conservative default)."""
    words = re.findall(r"[A-Za-z]+", clause)
    lead = words[0].lower() if words else ""
    nxt = words[1].lower() if len(words) > 1 else ""
    if grant_ctx and _HO_GRANT.search(clause):
        return ("A", None) if _HO_GRANT_AGENT.search(clause) else ("H", "rights_grant")
    if lead in _HO_AGENT_LEADS:
        return "A", None
    if lead == "replace" or (lead == "use" and nxt not in ("the", "that", "its", "attempt", "actual", "passing", "those")):
        return "A", None
    if _HO_ALT.search(clause):
        return "A", None
    if _HO_BLIND.search(clause) or (_HO_LADDER.search(clause) and _HO_LADDER_CTX.search(clause)):
        return "H", "blind_solve"
    if _HO_HOSTED.search(clause) and _HO_RUN.search(clause):
        return "H", "hosted_run"
    if lead in _HO_DEP_LEADS or (lead == "use") or (lead == "include" and _HO_RESULT.search(clause)) \
            or (lead == "if" and _HO_DEP_IF.search(clause)) or (lead == "retain" and _HO_FILES.search(clause)):
        return "D", None
    if lead in ("preserve", "keep", "retain"):
        return "Q", None
    return "A", None


def _ho_join(clauses: list[str]) -> str:
    out = []
    for c in clauses:
        c = c.strip()
        c = c[0].upper() + c[1:] if c else c
        out.append(c if c.endswith((".", ";")) else c + ".")
    return " ".join(out)


def split_human_only(fix: str) -> dict:
    """Classify one required fix. Returns {"action": "keep" | "move" | "split", "categories": [...], "human": str, "agent": str}.
    move: every clause is human-only, records its result, or only says what to keep. split: the human-only clauses (and the
    ones that record their result) move and the agent-doable clauses stay required. Anything unrecognised stays required."""
    text = str(fix or "")
    grant_ctx = bool(_HO_GRANT_CTX.search(text))
    clauses = _ho_clauses(text)
    kinds = [_ho_kind(c, grant_ctx) for c in clauses]
    cats = sorted({c for k, c in kinds if k == "H" and c})
    if not cats:
        return {"action": "keep", "categories": [], "human": "", "agent": text}
    if all(k in ("H", "D", "Q") for k, _ in kinds):
        return {"action": "move", "categories": cats, "human": text, "agent": ""}
    human = [c for c, (k, _) in zip(clauses, kinds) if k in ("H", "D")]
    agent = [c for c, (k, _) in zip(clauses, kinds) if k in ("A", "Q")]
    return {"action": "split", "categories": cats, "human": _ho_join(human), "agent": _ho_join(agent)}


def human_only_enabled() -> bool:
    try:
        return bool(settings().get("qc", {}).get("human_only_nonblocking", True))
    except Exception:
        return True


def human_only_note() -> str:
    return HUMAN_ONLY_NOTE if human_only_enabled() else ""


def apply_human_only(report: dict, enabled: bool | None = None) -> dict:
    """Deterministic safety net after parsing: move human-only required fixes to human_required (logged in moved_human_only
    with moved_by "qc-human-only"), downgrade a FAIL area whose only required fixes were moved to CONCERN, and recompute the
    recommendation: no FAIL area and no required fix -> PASS; no FAIL area, fixes left and none critical -> HOLD; else as is."""
    if enabled is None:
        enabled = human_only_enabled()
    if not enabled or report.get("recommendation") not in RECS:
        return report
    areas = report.get("areas") or {}
    before = {n: a.get("verdict") for n, a in areas.items()}
    kept, moved = [], []
    human = report.setdefault("human_required", [])
    for fx in report.get("required_fixes") or []:
        r = split_human_only(fx.get("fix", ""))
        if r["action"] == "keep" or fx.get("area") == "data_sourcing" and str(fx.get("evidence", "")).startswith("native check"):
            kept.append(fx)
            continue
        rec = {"area": fx.get("area"), "severity": fx.get("severity"), "kind": fx.get("kind"), "categories": r["categories"],
               "fix": r["human"], "split": r["action"] == "split", "moved_by": HUMAN_ONLY_TAG}
        if r["action"] == "split":
            rec["original_fix"] = fx.get("fix", "")
            kept.append({**fx, "fix": r["agent"], "split_by": HUMAN_ONLY_TAG})
        moved.append(rec)
        line = f"Before submission (human-only, {', '.join(r['categories'])}; moved from QC required fixes, {fx.get('area')}): {r['human']}"
        if line not in human:
            human.append(line)
    if not moved:
        return report
    report["required_fixes"] = kept
    report["moved_human_only"] = moved
    left = {f.get("area") for f in kept}
    downgraded = []
    for m in moved:
        n = m["area"]
        if n in areas and areas[n].get("verdict") == "FAIL" and n not in left and not m["split"]:
            areas[n]["verdict"] = "CONCERN"
            areas[n]["evidence"] = (f"[{HUMAN_ONLY_TAG}: FAIL downgraded, its only required fixes were human-only] "
                                    + str(areas[n].get("evidence", "")))[:4000]
            downgraded.append(n)
    rec0 = report["recommendation"]
    fail_left = any(a.get("verdict") == "FAIL" for a in areas.values())
    critical_left = any(f.get("severity") == "critical" for f in kept)
    rec1 = rec0
    if not fail_left and not kept:
        rec1 = "PASS"
    elif not fail_left and rec0 == "FAIL" and not critical_left:
        rec1 = "HOLD"
    report["recommendation"] = rec1
    report["human_only"] = {"moved": len(moved), "split": sum(1 for m in moved if m["split"]), "downgraded_areas": downgraded,
                            "recommendation_before": rec0, "recommendation_after": rec1,
                            "areas_before": {n: before[n] for n in downgraded}}
    return report


def counts(report: dict) -> dict:
    areas = report.get("areas") or {}
    return {"required_fixes": len(report.get("required_fixes") or []), "optional": len(report.get("optional") or []),
            "human_required": len(report.get("human_required") or []),
            "moved_human_only": len(report.get("moved_human_only") or []),
            "fail_areas": sum(1 for a in areas.values() if a.get("verdict") == "FAIL"),
            "concern_areas": sum(1 for a in areas.values() if a.get("verdict") == "CONCERN")}


def qc_chain(sc: dict, cfg: dict | None = None) -> list[tuple[str, str, str]]:
    """The reviewers to try, in order: `codex` on BetterRate, or the `claude` CLI through the gateway (never the subscription)."""
    cfg = cfg or qc_settings()
    chain = [c for c in engine_chain(sc) if c[0] == "codex" or (c[0] == "claude" and c[2] == GATEWAY)]
    if chain and chain[0][0] == "codex" and not sc.get("model"):
        chain[0] = ("codex", cfg["model"], "")
    return chain or [("codex", sc.get("model") if sc.get("engine") == "codex" and sc.get("model") else cfg["model"], "")]


CLAUDE_QC_ARGS = ["--disallowedTools", "WebFetch", "WebSearch"]   # the review works offline, like `codex` workspace-write


def attempt_path(transcript: Path, engine: str, provider: str = "") -> Path:
    """The transcript of one reviewer attempt: <stem>-codex.jsonl, or <stem>-claude-gateway.jsonl."""
    t = Path(transcript)
    tag = f"{engine}{'-gateway' if provider == GATEWAY else ''}"
    if t.name.endswith("-codex.jsonl"):
        return t.with_name(t.name[:-len("-codex.jsonl")] + f"-{tag}.jsonl")
    return t if engine == "codex" else t.with_name(f"{t.stem}-{tag}.jsonl")


async def review(task_path: Path, phase: str, transcript: Path, scratch_name: str, ctx: dict | None = None,
                 family_id: str | None = None) -> dict:
    """Copy, run the reviewer, parse. Returns {report, transcript, engine, provider, model, usd, billed, tokens_in, tokens_out,
    rc, timed_out, engine_error, error_text}."""
    cfg = qc_settings()
    sc = stage_cfg("qc", ctx)            # never the subscription: `codex` on BetterRate, or `claude` through the gateway
    cfg["timeout_min"] = float(sc.get("timeout_min") or cfg["timeout_min"])
    task_path = Path(task_path).resolve()
    if not (task_path / "instruction.md").exists() and not (task_path / "task.toml").exists():
        raise ApplicationError(f"{task_path} is not a task folder", type="QcBadInput", non_retryable=True)
    pybin = ensure_python()
    chain = qc_chain(sc, cfg)
    res, skipped = None, []
    for k, (engine, model, prov) in enumerate(chain):
        more = k + 1 < len(chain)
        if prov == GATEWAY and not gateway.configured():
            skipped.append({"engine": engine, "provider": prov, "why": f"gateway not configured ({gateway.env_file()})"})
            continue
        res = await _attempt(engine, model, prov, task_path, phase, attempt_path(transcript, engine, prov),
                             f"{scratch_name}-{k}" if k else scratch_name, cfg, sc, family_id, pybin)
        res["skipped"] = list(skipped)
        if res.get("gateway_error") and more:
            skipped.append({"engine": engine, "provider": prov, "why": f"gateway {res['gateway_error']}",
                            "transcript": res["transcript"]})
            continue
        return res
    if res is not None:
        return res
    why = "; ".join(x["why"] for x in skipped) or "no reviewer configured"
    report = normalise(None, task_path, why, "unparsed")
    report.update({"phase": phase, "model": None, "task_path": str(task_path), "transcript": None, "duration_s": 0,
                   "timed_out": False, "usd": 0.0})
    return {"report": report, "transcript": None, "engine": chain[0][0], "provider": chain[0][2] or None, "model": chain[0][1],
            "usd": 0.0, "billed": False, "tokens_in": 0, "tokens_out": 0, "rc": -1, "timed_out": False, "engine_error": True,
            "error_text": why, "gateway_error": "unavailable", "skipped": skipped}


def _prompt(scratch: str, task_path: Path, cfg: dict, family_id: str | None, phase: str) -> tuple[str, list, int]:
    prompt = PROMPT.format(scratch=scratch, minutes=int(cfg["timeout_min"] * 0.8), schema=SCHEMA, reflib=REFLIB)
    prompt += pre_gate_note(task_path)
    prompt += human_only_note()
    extra, lesson_ids, nrounds = qc_extras(family_id, phase)
    return prompt + extra, lesson_ids, nrounds


def _codex_argv(binary: str, model: str, sc: dict, workdir: str) -> list[str]:
    cmd = [binary, "exec", "--json", "--model", model]
    if sc.get("effort"):
        cmd += ["-c", f"model_reasoning_effort={sc['effort']}"]
    return cmd + ["--sandbox", "workspace-write", "--skip-git-repo-check", "-C", workdir, "-"]


async def _attempt(engine: str, model: str, prov: str, task_path: Path, phase: str, transcript: Path, scratch_name: str,
                   cfg: dict, sc: dict, family_id: str | None, pybin: Path) -> dict:
    """One reviewer run. G40: in the sandbox as taskbot on a scratch copy at /work/task, with the reference library read only,
    the QC Python and only this engine's credential (the BetterRate key, or the gateway's URL and token for this run)."""
    timeout_s = min(cfg["timeout_min"] * 60, proc.deadline_s(300))
    sandboxed = sandbox.required()
    t0 = time.time()
    if sandboxed:
        run = sandbox.Run("qc", family_id or "standalone", phase if engine == "codex" else f"{phase}-{engine}")
        try:
            run.add_rw(task_path, "/work/task", sync=False)
            run.add_library()
            run.add_tools()
            prompt, lesson_ids, nrounds = _prompt("/work/task", task_path, cfg, family_id, phase)
            if engine == "claude":
                run.setup_claude()
                argv = agents.claude_argv("/opt/sbx/bin/claude", model, sc.get("effort"), CLAUDE_QC_ARGS)
                secrets, plain = agents.claude_env(prov)
            else:
                key = run.setup_codex()
                argv = _codex_argv(agents.CODEX_BIN, model, sc, "/work/task")
                secrets, plain = {key: SECRETS.get(key) or SECRETS.get("OPENAI_API_KEY", "")}, {}
            cmd = agents.stdin_wrap(argv, agents.sandbox_prompt(run, prompt))
            agents.save_prompt(Path(transcript), prompt, role="qc", phase=phase, engine=engine, model=model, family_id=family_id,
                               sandboxed=True, provider=prov or None)
            rc, timed_out = await run.run(cmd, cwd="/work/task", out_path=Path(transcript), kind="qc", family_id=family_id,
                                          timeout_s=timeout_s, open_mode="xb", env=plain, secrets=secrets,
                                          path=f"{sandbox.QC_VENV}/bin:" + sandbox.AGENT_PATH)
        finally:
            run.cleanup()
        review_dir = task_path
    else:
        scratch = copy_task(task_path, SCRATCH / scratch_name / "task")
        env = dict(os.environ)
        env["HOME"] = "/home/coder"
        env["PATH"] = f"{pybin}:/opt/pipeline-tools/node/bin:/home/coder/.npm-global/bin:/home/coder/.local/bin:" + env.get("PATH", "/usr/bin:/bin")
        env.pop("VIRTUAL_ENV", None)
        prompt, lesson_ids, nrounds = _prompt(str(scratch), task_path, cfg, family_id, phase)
        cfgdir = None
        if engine == "claude":
            for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", *gateway.RUN_VARS):
                env.pop(k, None)
            secrets, plain = agents.claude_env(prov)
            env.update(secrets)
            env.update(plain)
            import tempfile   # a config folder of its own, so the host's `claude` login is never used for this run
            cfgdir = tempfile.mkdtemp(prefix="pl-claude-gw-")
            env["CLAUDE_CONFIG_DIR"] = cfgdir
            argv = agents.claude_argv("/home/coder/.local/bin/claude", model, sc.get("effort"), CLAUDE_QC_ARGS)
        else:
            env["OPENAI_API_KEY"] = SECRETS.get("OPENAI_API_KEY", "")
            if SECRETS.get("OPENAI_BASE_URL"):
                env["OPENAI_BASE_URL"] = SECRETS["OPENAI_BASE_URL"]
            argv = _codex_argv("/home/coder/.npm-global/bin/codex", model, sc, str(scratch))
        agents.save_prompt(Path(transcript), prompt, role="qc", phase=phase, engine=engine, model=model, family_id=family_id,
                           provider=prov or None)
        pf = agents.host_prompt_file(prompt)
        try:
            rc, timed_out = await _run_codex(agents.stdin_wrap(argv, pf), scratch, env, Path(transcript), timeout_s, family_id)
        finally:
            pf.unlink(missing_ok=True)
            if cfgdir:
                shutil.rmtree(cfgdir, ignore_errors=True)
        review_dir = scratch
    text = Path(transcript).read_text(errors="replace")
    result_text, cc_usd, tin, tout, is_error = agents._summarise(engine, text)
    billed = engine == "codex"
    if billed:
        pin, pout = agents._price(model)
        usd = tin / 1e6 * pin + tout / 1e6 * pout
    else:
        usd = float(cc_usd or 0) or gateway.cost_usd(model, tin, tout)   # list-price estimate; the gateway is not BetterRate
    report, _ = _parse_review(text, result_text, review_dir)
    if not sandboxed:
        shutil.rmtree(SCRATCH / scratch_name, ignore_errors=True)
    apply_lessons(report, lesson_ids)
    report.update({"phase": phase, "model": model, "engine": engine, "provider": prov or None, "task_path": str(task_path),
                   "transcript": str(transcript), "duration_s": int(time.time() - t0), "timed_out": timed_out,
                   "usd": round(usd, 6), "sandboxed": sandboxed, "history_rounds": nrounds})
    engine_error = (rc != 0 or is_error) and report["recommendation"] == "UNPARSED" and not timed_out
    gw_error = None
    if prov == GATEWAY and engine_error:
        gw_error = "limited" if agents.LIMIT_RE.search(result_text or "") else ("provider" if agents.gateway_failed(text) else None)
    return {"report": report, "transcript": str(transcript), "engine": engine, "provider": prov or None, "model": model,
            "usd": usd, "billed": billed, "tokens_in": tin, "tokens_out": tout, "rc": rc, "timed_out": timed_out,
            "engine_error": engine_error, "error_text": result_text if engine_error else "", "gateway_error": gw_error}


def _parse_review(text: str, result_text: str, task_path: Path) -> tuple[dict, list]:
    msgs = _messages(text)
    raw, route = None, "unparsed"
    if msgs:
        raw = extract_report(msgs[-1])
        route = "last_message"
    if raw is None and msgs:
        raw = extract_report("\n".join(msgs))
        route = "all_messages"
    if raw is None:
        raw = extract_report(text.replace('\\"', '"').replace("\\n", "\n"))
        route = "full_transcript"
    report = normalise(raw, task_path, msgs[-1] if msgs else (result_text or text[-20000:]), route if raw else "unparsed")
    if report["recommendation"] != "UNPARSED":
        apply_datasource_check(report, task_path)
    return report, msgs


@activity.defn(name="QcReview")
async def qc_review(inp: dict) -> dict:
    from .events import emit
    fid, v, phase = inp["family_id"], int(inp["version"]), str(inp.get("phase", "pre-ladder"))
    task_path = Path(inp["task_path"])
    cfg = qc_settings()
    if not cfg["enabled"]:
        return {"skipped": True, "recommendation": "SKIPPED", "required_fixes": [], "phase": phase}
    ctx = inp.get("ctx") or {}
    from . import instruction
    instruction.guard(fid, v, task_path, ctx)      # K1: QC reads the stored human instruction (or the placeholder before the gate)
    dr = dryrun_cfg(fid, ctx)
    # G61: reserve before a billed review (a `codex` reviewer on BetterRate, first or as the fallback); a blocked budget is a
    # "budget" hold (never a fallback to the subscription). A review through the gateway is not BetterRate spend.
    billed_chain = dr is not None or any(e == "codex" for e, _, _ in qc_chain(stage_cfg("qc", ctx), cfg))
    rid = db.reserve(fid, f"agent:qc-{phase}", db.estimate("qc"), ctx) if billed_chain else None
    stamp = _stamp()
    transcript = STORE / "agents" / fid / f"qc-v{v}-{phase}-{stamp}-codex.jsonl"
    try:
        if dr is not None:
            res = await _mock_review(fid, v, task_path, phase, transcript, dr, ctx)
        else:
            res = await review(task_path, phase, transcript, f"{fid}-v{v}-{phase}-{stamp}", ctx, fid)
            if res.get("transcript"):
                emit("cost.recorded", fid, v, provider="gateway" if res.get("provider") == GATEWAY else "betterrate",
                     model=res["model"], kind=f"agent:qc-{phase}", usd=round(res["usd"], 6), tokens_in=res["tokens_in"],
                     tokens_out=res["tokens_out"], billed=bool(res.get("billed")))
    finally:
        if rid:
            r = locals().get("res", {})
            db.settle(rid, r.get("usd", 0.0) if dr is None and r.get("billed") else 0.0, fid, f"agent:qc-{phase}")
    if res["engine_error"] and phase != "final":
        # Let Temporal retry; after that the workflow pauses the family with the error (resume retries).
        raise ApplicationError(f"QC reviewer failed (rc {res['rc']}): {res['error_text'][:500]}", type="QcEngineError")
    # qc-human-only: human-only required fixes become non-blocking human_required items (before the pre-gate downgrade)
    report = downgrade_pre_gate(apply_human_only(res["report"]), task_path)
    rpath = _write_once(STORE / "qc" / fid / f"v{v}-{phase}.json", json.dumps(report, indent=1))
    c = counts(report)
    rec = report["recommendation"]
    emit("qc.completed", fid, v, phase=phase, recommendation=rec, counts=c, report_path=str(rpath),
         transcript=res["transcript"], model=res["model"], engine=res.get("engine", "codex"), provider=res.get("provider"),
         mock=dr is not None, usd=round(res["usd"], 6), timed_out=res["timed_out"], report=report)
    log_path = res["transcript"]
    for fx in report["required_fixes"]:
        emit("finding.created", fid, v, source="qc", category=f"qc:{fx['area']}", summary=f"QC required fix: {fx['fix']}"[:500],
             evidence={"route": f"qc {phase} review, required fix", "phase": phase, "recommendation": rec, "fix": fx["fix"],
                       "evidence": fx["evidence"], "log_path": log_path, "report_path": str(rpath)})
    for name, a in report["areas"].items():
        if a["verdict"] in ("FAIL", "CONCERN"):
            emit("finding.created", fid, v, source="qc", category=f"qc:{name}",
                 summary=f"QC {name}: {a['verdict']} - {a['evidence']}"[:500],
                 evidence={"route": f"qc {phase} review, area verdict {a['verdict']}", "phase": phase, "recommendation": rec,
                           "verdict": a["verdict"], "evidence": a["evidence"], "log_path": log_path, "report_path": str(rpath)})
    block = rec in cfg["block_on"] and (rec == "FAIL" or bool(report["required_fixes"]))
    out = {"recommendation": rec, "required_fixes": report["required_fixes"], "counts": c, "report_path": str(rpath),
           "phase": phase, "blocking": block, "usd": round(res["usd"], 6)}
    if dr is None:
        # qa-review beside this review ([qc] qa_review): it runs in the background and never decides anything here
        try:
            from . import qareview_run
            qareview_run.launch(task_path, fid, v, phase, stamp, report, str(rpath), cfg["block_on"])
        except Exception as e:
            activity.logger.warning("qa-review shadow could not start: %s", e)
    # lessons build: a QC "fail" on an approved lesson is a repeated mistake (A.5)
    try:
        from . import lessons as L
        L.record_qc_repeats(fid, v, phase, report, str(rpath))
    except Exception as e:
        activity.logger.warning("lessons: repeat check failed: %s", e)
    # B.5 stop rule: the workflow (getVersion qc-stop-rule) turns stop_repairs into a design_rethink hold
    try:
        sr = stop_rule(fid, v, phase, report, block, str(rpath))
    except Exception as e:
        sr = {"stop": False, "error": str(e)[:200]}
    if sr.get("stop"):
        out["stop_repairs"] = True
        out["stop_summary"] = sr["summary"]
        out["stop_rule"] = sr.get("rule", 2)
        out["stop_sequence"] = sr.get("sequence")
        out["stop_fix_counts"] = sr.get("fix_counts")
        emit("qc.oscillation", fid, v, phase=phase, report_path=str(rpath), sequence=sr.get("sequence"), why=sr.get("why"),
             fix_counts=sr.get("fix_counts"), summary=sr["summary"])
    return out


async def _mock_review(fid: str, v: int, task_path: Path, phase: str, transcript: Path, dr: dict, ctx: dict) -> dict:
    """Dry run: a scripted recommendation, recorded as the qc stage's engine (codex) and model; no model is called."""
    from . import mock
    sc = stage_cfg("qc", ctx)
    rec = mock.qc_recommendation(fid, v, phase, dr)
    agents.save_prompt(Path(transcript), PROMPT.format(scratch="/work/task", minutes=1, schema=SCHEMA, reflib=REFLIB)
                       + human_only_note() + qc_extras(fid, phase)[0], role="qc", phase=phase, engine="codex", model=sc.get("model"), family_id=fid, mock=True)
    if sandbox.required():
        run = sandbox.Run("qc", fid, f"{phase}-mock")
        try:
            run.add_rw(Path(task_path), "/work/task", sync=False)
            run.add_library()
            cmd, ro = mock.sandbox_argv("qc", fid, v, "codex", sc.get("model"), dr, {"vdir": "/work/task"})
            for src, dst in ro:
                run.add_ro(src, dst)
            rc, _ = await run.run(cmd, cwd="/work/task", out_path=Path(transcript), timeout_s=120, kind="qc", family_id=fid,
                                  open_mode="xb")
        finally:
            run.cleanup()
    else:
        rc, _ = await proc.run_logged([sys.executable, "-m", "pipeline_worker.mock", "dryrun-mock-agent", fid, "1", "codex"],
                                      cwd=Path("/home/coder/pipeline/worker"), env=dict(os.environ), out_path=transcript,
                                      timeout_s=120, kind="qc", family_id=fid, open_mode="xb")
    kinds = mock.qc_kinds(fid, v, phase, dr)
    fixes = [{"area": "verifier", "fix": "mock required fix: tighten the tolerance check", "evidence": "mock"}]
    if kinds:
        fixes = [{"area": "leakage_gameability" if k == "leak" else "prompt_quality", "severity": "critical", "kind": k,
                  "fix": f"mock required fix of kind {k}", "evidence": "mock"} for k in kinds]
    extra, lesson_ids, nrounds = qc_extras(fid, phase)
    lv = (dr.get("script") or {}).get("qc_lesson_verdict")
    raw = {"recommendation": rec, "areas": {a: {"verdict": "PASS" if rec == "PASS" else "CONCERN", "evidence": "mock"} for a in AREAS},
           "required_fixes": [] if rec == "PASS" else fixes,
           "optional": [], "human_required": [],
           "lessons": [{"id": i, "verdict": lv, "evidence": "mock lesson verdict"} for i in lesson_ids] if lv else []}
    if rec == "FAIL":
        raw["areas"]["verifier"]["verdict"] = "FAIL"
    report = normalise(raw, Path(task_path), "mock", "mock")
    apply_datasource_check(report, Path(task_path))
    apply_lessons(report, lesson_ids)
    report.update({"phase": phase, "model": sc.get("model"), "engine": "codex", "mock": True, "task_path": str(task_path),
                   "transcript": str(transcript), "duration_s": 1, "timed_out": False, "usd": 0.0, "history_rounds": nrounds,
                   "prompt_extra": extra[-6000:]})
    return {"report": report, "transcript": str(transcript), "model": sc.get("model"), "usd": 0.0, "tokens_in": 0, "tokens_out": 0,
            "rc": rc, "timed_out": False, "engine_error": False, "error_text": ""}


def summary_text(report: dict, out: Path) -> str:
    lines = [f"QC recommendation: {report['recommendation']}  (model {report.get('model')}, {report.get('duration_s')} s, "
             f"${report.get('usd', 0):.2f}{', TIMED OUT' if report.get('timed_out') else ''})"]
    for name, a in (report.get("areas") or {}).items():
        lines.append(f"  {name:<20} {a['verdict']:<8} {a['evidence'][:150]}")
    if report.get("required_fixes"):
        lines.append("Required fixes:")
        lines += [f"  - [{f['area']}] {f['fix'][:300]}" for f in report["required_fixes"]]
    if report.get("human_required"):
        lines.append("Human required:")
        lines += [f"  - {h[:300]}" for h in report["human_required"]]
    if report.get("moved_human_only"):
        lines.append(f"Moved to human-only by {HUMAN_ONLY_TAG}: {len(report['moved_human_only'])} required fix(es) "
                     f"(recommendation {(report.get('human_only') or {}).get('recommendation_before')} -> "
                     f"{report['recommendation']})")
    if report.get("optional"):
        lines.append(f"Optional: {len(report['optional'])} items (see report)")
    lines.append(f"Report: {out}\nTranscript: {report.get('transcript')}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    """Standalone review of any task folder. Emits no pipeline events and records no cost in the ledger."""
    if len(argv) < 2:
        print("usage: python -m pipeline_worker.qc <task_dir> <out.json>", file=sys.stderr)
        return 2
    task_dir, out = Path(argv[0]).resolve(), Path(argv[1]).resolve()
    if db.budget_state(None)["blocked"]:
        print("BetterRate budget reached; not running QC", file=sys.stderr)
        return 3
    if out.exists():
        print(f"{out} exists; refusing to overwrite", file=sys.stderr)
        return 2
    stamp = _stamp()
    transcript = out.with_name(out.stem + "-codex.jsonl")
    if transcript.exists():
        transcript = out.with_name(f"{out.stem}-{stamp}-codex.jsonl")
    res = asyncio.run(review(task_dir, "standalone", transcript, f"standalone-{task_dir.name}-{stamp}"))
    apply_human_only(res["report"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res["report"], indent=1))
    print(summary_text(res["report"], out))
    if res["engine_error"]:
        print(f"reviewer error: {res['error_text'][:500]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
