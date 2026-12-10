"""Draft the human-only swe fields as labelled reference material (not as submitted text).

terminalcraft runs an AI pre-screen drafter that writes a labelled draft INTO instruction.md to keep
the autonomous ladder moving, and the human rewrites it in rv before submit (drafter.py, K1 gate).

swe is assist mode and the human is already in the loop, so we go one step safer: the drafter writes
a facts sheet and a labelled AI draft into **dev/** (reference only) and NEVER into the submitted
instruction.md or the reasoning fields. The profile stays ai_drafts=false — no AI text ever enters a
human-only field. The human reads the draft, then writes the real text in their own words. This
removes the blank-page work (the slow part) while keeping authorship genuinely human (the part Helix
review checks). Media and the media-origin note stay fully human: no AI media, and the AI cannot
truthfully say how a person captured a screenshot.

What is deterministic and always safe (no model): `gather_facts`, `instruction_facts`,
`reasoning_facts`, `check_instruction`. The prose drafts call an injectable ``agent(prompt)->text``
(default: none, so nothing runs by accident); wire it to agents.run_agent in production.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# Leakage / conduct patterns a swe instruction must not contain (reused from the terminalcraft
# drafter, plus the swe profile's must_not_mention is applied on top at check time).
BANNED = [
    (r"\bcheat", '"cheat" wording'),
    (r"\binternet\b", "mentions the internet"),
    (r"web search|search the web|\bgoogle\b", "mentions web search"),
    (r"\bgithub\b", "mentions GitHub"),
    (r"\b(as an ai|language model)\b", "talks about AI"),
    (r"\bhidden test", "mentions hidden tests"),
    (r"\bgold(en)? patch\b|\bthe fix\b|\bthe commit\b|\bpull request\b|\bPR #?\d+\b", "leaks the fix/PR/commit"),
]

AI_BANNER = (
    "<!-- AI PRE-SCREEN DRAFT — reference only, NOT for submission.\n"
    "     Rewrite this in your own words in instruction.md before you submit.\n"
    "     This file lives in dev/ and never ships. -->\n")


# ----------------------------------------------------------------- facts (deterministic, safe)
def _added_test_defs(test_patch: str) -> list[str]:
    return re.findall(r"^\+\s*def (test_[A-Za-z0-9_]+)", test_patch, re.M)


def _param_entities(f2p: list[str]) -> list[str]:
    ents = set()
    for tid in f2p:
        for m in re.findall(r"\[([^\]]+)\]", tid):
            ents.add(m)
    return sorted(ents)


def gather_facts(task_dir: str | Path) -> dict:
    """Read the scaffolded task and return the structured facts the human writes from. No model."""
    task_dir = Path(task_dir)
    cfg = {}
    cfg_path = task_dir / "tests" / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text())
        except json.JSONDecodeError:
            cfg = {}
    test_patch = (task_dir / "tests" / "test_patch.diff")
    test_patch = test_patch.read_text() if test_patch.is_file() else ""
    gold_patch = (task_dir / "solution" / "gold_patch.diff")
    gold_patch = gold_patch.read_text() if gold_patch.is_file() else ""

    gold_files = re.findall(r"^\+\+\+ b/(\S+)", gold_patch, re.M)
    test_files = re.findall(r"^\+\+\+ b/(\S+)", test_patch, re.M)
    media_dir = task_dir / "environment" / "media"
    media = sorted(p.name for p in media_dir.iterdir()) if media_dir.is_dir() else []

    base_commit, description = "", ""
    toml = task_dir / "task.toml"
    if toml.is_file():
        t = toml.read_text()
        m = re.search(r'(?m)^base_commit\s*=\s*"([^"]*)"', t); base_commit = m.group(1) if m else ""
        m = re.search(r'(?m)^description\s*=\s*"([^"]*)"', t); description = m.group(1) if m else ""

    f2p = list(cfg.get("fail_to_pass") or [])
    p2p = list(cfg.get("pass_to_pass") or [])
    return {
        "base_commit": base_commit, "description": description,
        "gold_files": gold_files, "test_files": test_files,
        "test_functions": _added_test_defs(test_patch), "entities": _param_entities(f2p),
        "f2p": f2p, "p2p": p2p, "f2p_count": len(f2p), "p2p_count": len(p2p),
        "test_cmd": cfg.get("test_cmd", ""), "log_parser": cfg.get("log_parser", "parse_log_pytest"),
        "media": media,
    }


def instruction_facts(task_dir: str | Path) -> str:
    """dev/INSTRUCTION_FACTS.md — the bullet facts the human-written instruction must cover. No model."""
    f = gather_facts(task_dir)
    ents = ", ".join(f["entities"]) or "(none parsed)"
    media = ", ".join(f"/media/{m}" for m in f["media"]) or "(no media captured yet)"
    lines = [
        "# Instruction facts (write instruction.md from these, in your own words)", "",
        f"- Base commit: `{f['base_commit']}`",
        f"- Source files the fix touches: {', '.join(f['gold_files']) or '(none)'}",
        f"- Entities under test (parametrize ids): {ents}",
        f"- Media present: {media}",
        f"- Hidden test functions: {', '.join(f['test_functions']) or '(none parsed)'}",
        f"- fail_to_pass: {f['f2p_count']} · pass_to_pass: {f['p2p_count']}", "",
        "## Rules for the instruction you write",
        "- Describe only the SYMPTOM a user sees; reference the media as `/media/<file>`.",
        "- Do NOT mention: hidden tests, the pull request, the commit, or the fix.",
        f"- Keep it roughly {36}-{160} words (profile golden range).",
        "- Your own words — this draft's prose never goes in; only your rewrite is submitted.",
    ]
    return "\n".join(lines) + "\n"


def reasoning_facts(task_dir: str | Path) -> dict:
    """Facts per the six Metadata/Reasoning questions. Q6 (how the media was made) is human-only:
    only you know how you captured it."""
    f = gather_facts(task_dir)
    gold = ", ".join(f["gold_files"]) or "(none)"
    return {
        "What this task requires": f"Fix the behavior in {gold} so {f['f2p_count']} currently-failing checks pass.",
        "Why it's non-trivial": f"Touches {len(f['gold_files'])} file(s); {len(f['entities'])} entities ({', '.join(f['entities'])}).",
        "Why the media is necessary": f"The symptom is visual; media: {', '.join(f['media']) or '(capture it)'}.",
        "The correct change": f"The change in {gold} (see solution/gold_patch.diff).",
        "How the change is tested": f"{f['f2p_count']} fail_to_pass + {f['p2p_count']} pass_to_pass via `{f['test_cmd']}` ({f['log_parser']}).",
        "How the media was made": "HUMAN ONLY — describe your real capture (scripted render at the base commit). The AI cannot write this.",
    }


# ----------------------------------------------------------------- check (deterministic, safe)
def check_instruction(text: str, profile=None, *, golden_min: int = 36, golden_max: int = 160,
                      must_not_mention: list[str] | None = None) -> list[str]:
    """Validate an instruction (a draft, or the human's final text) against limits + leakage rules.
    Empty list == clean. Reads the limits/must_not_mention from the profile when given."""
    if profile is not None:
        instr = (getattr(profile, "data", {}) or {}).get("instruction", {})
        words = instr.get("words", {})
        golden_min = words.get("golden_min", golden_min)
        golden_max = words.get("golden_max", golden_max)
        must_not_mention = instr.get("must_not_mention", must_not_mention)
    problems: list[str] = []
    n = len(text.split())
    if n < golden_min:
        problems.append(f"too short: {n} words (< {golden_min})")
    if n > golden_max:
        problems.append(f"too long: {n} words (> {golden_max})")
    if "/media/" not in text and "media" not in text.lower():
        problems.append("does not reference the media (point at /media/<file>)")
    low = text.lower()
    for phrase in (must_not_mention or []):
        if phrase.lower() in low:
            problems.append(f"must not mention: {phrase!r}")
    for rx, what in BANNED:
        if re.search(rx, text, re.I):
            problems.append(f"leakage/conduct: {what}")
    return problems


# ----------------------------------------------------------------- prose drafts (injected agent)
def instruction_prompt(task_dir: str | Path) -> str:
    facts = instruction_facts(task_dir)
    return (
        "Write a DRAFT task instruction for a SWE-bench-style bug task, as reference for a human "
        "author who will rewrite it in their own words. Describe only the user-visible symptom; "
        "reference the media as /media/<file>. Do NOT mention hidden tests, the pull request, the "
        "commit, or the fix. 36-160 words, plain and concrete.\n\nFacts:\n" + facts)


def reasoning_prompt(task_dir: str | Path) -> str:
    qs = reasoning_facts(task_dir)
    body = "\n".join(f"- {q}: {a}" for q, a in qs.items() if "HUMAN ONLY" not in a)
    return ("Draft short answers (2-3 sentences each) to these task-metadata questions, as reference "
            "for a human who will rewrite them. Be concrete and factual.\n\n" + body)


def draft_instruction(task_dir: str | Path, *, agent=None, profile=None) -> dict:
    """Write dev/INSTRUCTION_FACTS.md (always) and, if an agent is given, a labelled AI draft to
    dev/INSTRUCTION_DRAFT.md (reference only; never instruction.md). Returns a result dict."""
    task_dir = Path(task_dir)
    dev = task_dir / "dev"; dev.mkdir(parents=True, exist_ok=True)
    (dev / "INSTRUCTION_FACTS.md").write_text(instruction_facts(task_dir))
    result = {"facts": "dev/INSTRUCTION_FACTS.md", "draft": None, "problems": [], "origin": "ai_draft_reference"}
    if agent is None:
        return result
    text = agent(instruction_prompt(task_dir)) or ""
    result["problems"] = check_instruction(text, profile)
    (dev / "INSTRUCTION_DRAFT.md").write_text(AI_BANNER + "\n" + text.strip() + "\n")
    result["draft"] = "dev/INSTRUCTION_DRAFT.md"
    return result


def draft_reasoning(task_dir: str | Path, *, agent=None) -> dict:
    """Write dev/REASONING_FACTS.md (always) and, if an agent is given, labelled draft answers to
    dev/REASONING_DRAFTS.md (reference only). Q6 stays human."""
    task_dir = Path(task_dir)
    dev = task_dir / "dev"; dev.mkdir(parents=True, exist_ok=True)
    qs = reasoning_facts(task_dir)
    facts_md = "# Reasoning facts (write the six answers from these, in your own words)\n\n" + \
        "\n".join(f"**{q}**\n{a}\n" for q, a in qs.items())
    (dev / "REASONING_FACTS.md").write_text(facts_md)
    result = {"facts": "dev/REASONING_FACTS.md", "draft": None, "origin": "ai_draft_reference"}
    if agent is None:
        return result
    text = agent(reasoning_prompt(task_dir)) or ""
    (dev / "REASONING_DRAFTS.md").write_text(
        AI_BANNER + "\n" + text.strip() +
        "\n\n## How the media was made\nHUMAN ONLY — write how you actually captured it.\n")
    result["draft"] = "dev/REASONING_DRAFTS.md"
    return result
