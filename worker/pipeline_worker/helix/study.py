"""`pipeline helix study <dir>`: a study pack so the person can learn the task before writing their own texts.

Files go to the profile's study_dir (~/helix-work/<task>/study/), each starting with the label "Study draft, not for
submission". They are never written into the task folder and never uploaded: write_draft() refuses any path inside a
task, and assert_no_study_drafts() (called before every upload) refuses a task folder that contains the label.
Model writing goes through the gateway (pipeline work); facts (diffs, tests, media, rollouts) are gathered here.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from .common import LOCAL_BIN, STUDY_LABEL, now, read_json, task_work_dir
from .engines import gateway_env

DRAFTS = ("task_explainer.md", "instruction.draft.md", "reasoning.draft.md", "rollouts.draft.md")
TEXT_EXTS = {".md", ".txt", ".toml", ".json", ".diff", ".patch", ".sh", ".py", ".ts", ".js", ".rs", ".go", ".yaml",
             ".yml", ".html", ""}


class StudyGuardError(RuntimeError):
    pass


def is_template_instruction(text: str) -> bool:
    body = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    return not body


def _inside(path: Path, folder: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
        return True
    except ValueError:
        return False


def find_task_root(path: Path) -> Path | None:
    """The nearest folder above path that is a task (has task.toml and environment/)."""
    p = Path(path).resolve()
    for d in [p, *p.parents]:
        if (d / "task.toml").is_file() and (d / "environment").is_dir():
            return d
    return None


def write_draft(study_dir: Path, name: str, body: str, task_dir: Path) -> Path:
    """Writes one labelled draft; refuses anything that would land inside the task folder or any other task."""
    study_dir = Path(study_dir)
    target = study_dir / name
    if _inside(target, task_dir) or find_task_root(study_dir) is not None:
        raise StudyGuardError(f"refusing to write a study draft inside a task folder: {target}")
    study_dir.mkdir(parents=True, exist_ok=True)
    text = body if body.startswith(STUDY_LABEL) else f"{STUDY_LABEL}\n\n{body.strip()}\n"
    target.write_text(text)
    return target


def assert_no_study_drafts(task_dir: Path, max_bytes: int = 2_000_000) -> None:
    """Refuses a task folder holding any file with the study label (checked before upload)."""
    hits = []
    label = STUDY_LABEL.encode()
    for p in Path(task_dir).rglob("*"):
        if not p.is_file() or ".git" in p.parts or "node_modules" in p.parts:
            continue
        if p.suffix.lower() not in TEXT_EXTS or p.stat().st_size > max_bytes:
            continue
        try:
            if label in p.read_bytes():
                hits.append(str(p.relative_to(task_dir)))
        except OSError:
            continue
        if p.name in DRAFTS:
            hits.append(str(p.relative_to(task_dir)))
    if hits:
        raise StudyGuardError(f"study drafts found inside the task, refusing: {sorted(set(hits))[:10]}")


def instruction_problems(text: str, media: list[str], forbidden: list[str]) -> list[str]:
    """What a symptom report must not do: name the cause or fix, mention tests/PRs/commits, or skip a media file."""
    out = []
    low = text.lower()
    for m in media:
        if f"/media/{m}" not in text:
            out.append(f"does not point to /media/{m}")
    for w in ("pull request", " pr ", "commit", "hidden test", "test_patch", "gold patch", "the fix is", "root cause"):
        if w in f" {low} ":
            out.append(f"mentions {w.strip()!r}")
    for ident in forbidden:
        if len(ident) > 3 and re.search(rf"\b{re.escape(ident)}\b", text):
            out.append(f"names {ident!r}, which the fix changes")
    return out


def changed_identifiers(gold_patch: str) -> list[str]:
    """Files and function-like names the gold patch touches (things an instruction must not name)."""
    names = set()
    for m in re.finditer(r"^\+\+\+ b/(.+)$", gold_patch, re.M):
        names.add(Path(m.group(1)).name)
        stem = Path(m.group(1)).stem
        if re.search(r"_|\d|[a-z][A-Z]", stem):
            names.add(stem)
    for m in re.finditer(r"^@@.*@@\s*(?:.*?\b(?:def|function|fn|func|class)\s+)?([A-Za-z_][A-Za-z0-9_]{3,})", gold_patch, re.M):
        names.add(m.group(1))
    return sorted(n for n in names if n and n not in ("index", "main", "test", "tests"))


def _ask(prompt: str, cwd: Path, model: str = "claude-opus-5-5", timeout: float = 1200) -> tuple[str, dict]:
    argv = [str(LOCAL_BIN / "claude"), "-p", prompt, "--output-format", "json", "--model", model,
            "--allowedTools", "Read,Glob,Grep", "--disallowedTools", "Bash,Edit,Write,WebFetch,WebSearch,Task,NotebookEdit",
            "--max-turns", "25"]
    p = subprocess.run(argv, cwd=cwd, env=gateway_env(), capture_output=True, text=True, timeout=timeout)
    try:
        j = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"claude returned no JSON (exit {p.returncode}): {(p.stderr or p.stdout)[-600:]}") from None
    if j.get("is_error"):
        raise RuntimeError(f"claude error: {str(j.get('result'))[:600]}")
    return str(j.get("result") or ""), {"usage": j.get("usage"), "cost_usd": j.get("total_cost_usd"),
                                        "model_usage": j.get("modelUsage")}


def facts_dir(task_dir: Path, task: str) -> Path:
    """A read-only bundle the model reads from: patches, test config, media, build and prescreen facts."""
    d = task_work_dir(task) / "study" / ".facts"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for rel in ("solution/gold_patch.diff", "tests/test_patch.diff", "tests/config.json", "task.toml"):
        src = Path(task_dir) / rel
        if src.is_file():
            shutil.copy2(src, d / rel.replace("/", "__"))
    media = Path(task_dir) / "environment" / "media"
    (d / "media").mkdir()
    for f in media.iterdir():
        if f.is_file() and f.name != ".template-placeholder":
            shutil.copy2(f, d / "media" / f.name)
    for name in ("build.json", "capture.json"):
        src = task_work_dir(task) / name
        if src.is_file():
            j = read_json(src, {})
            j.pop("script_text", None)
            (d / name).write_text(json.dumps(j, indent=2)[:200_000])
    pre = task_work_dir(task) / "prescreen" / "prescreen.json"
    if pre.is_file():
        shutil.copy2(pre, d / "prescreen.json")
    return d


def rollout_facts(task: str, f2p: list[str]) -> list[dict]:
    """Per prescreen trial: result, time, tokens, whether the agent looked at /media, files changed, failing tests."""
    pre = read_json(task_work_dir(task) / "prescreen" / "prescreen.json", {}) or {}
    out = []
    for st in pre.get("stages") or []:
        if st.get("skipped"):
            out.append({"stage": st["stage"], "model": st["model"], "skipped": st["skipped"]})
            continue
        job_dir = task_work_dir(task) / "prescreen" / "jobs" / st.get("job", "")
        for t in st.get("trials") or []:
            tdir = job_dir / t["trial"]
            agent_log = ""
            for p in (tdir / "agent").rglob("*") if (tdir / "agent").exists() else []:
                if p.is_file() and p.suffix in (".txt", ".jsonl", ".json") and p.stat().st_size < 50_000_000:
                    agent_log += p.read_text(errors="replace")
            opened = sorted(set(re.findall(r"/media/[A-Za-z0-9._-]+", agent_log)))
            patch = (tdir / "verifier" / "agent_patch.diff")
            changed = re.findall(r"^\+\+\+ b/(.+)$", patch.read_text(errors="replace"), re.M) if patch.exists() else []
            res = read_json(tdir / "verifier" / "results.json", {}) or {}
            statuses = {x["name"]: x["status"] for x in res.get("tests", [])}
            failing = sorted(n for n in f2p if statuses.get(n) != "PASSED") if statuses else []
            out.append({"stage": st["stage"], "model": st["model"], "variant": st.get("variant"), "trial": t["trial"],
                        "status": t["status"], "reward": t["reward"], "error": t.get("error"),
                        "duration_s": t.get("duration_s"), "usage": t.get("usage"), "media_mentioned": opened,
                        "files_changed": changed[:30], "f2p_failing": failing[:30],
                        "harness_error": t.get("harness_error")})
    return out


def write_pack(task_dir: Path, profile, *, task: str | None = None, only: list[str] | None = None) -> dict:
    task_dir = Path(task_dir).resolve()
    task = task or task_dir.name
    study = profile.study_path(task)
    if study is None:
        raise StudyGuardError("this profile keeps no study drafts")
    if _inside(study, task_dir):
        raise StudyGuardError(f"study_dir {study} is inside the task folder")
    facts = facts_dir(task_dir, task)
    cfg = read_json(task_dir / "tests" / "config.json", {}) or {}
    f2p = cfg.get("fail_to_pass") or []
    media = sorted(f.name for f in (facts / "media").iterdir())
    gold = (task_dir / "solution" / "gold_patch.diff").read_text()
    forbidden = changed_identifiers(gold)
    questions = ((profile.data.get("human") or {}).get("reasoning") or {}).get("questions") or []
    toml = tomllib.loads((task_dir / "task.toml").read_text())
    usage, written = {}, {}
    want = only or ["explainer", "instruction", "reasoning", "rollouts"]
    common = (f"Read the files in this folder: the gold patch (solution__gold_patch.diff), the hidden test patch "
              f"(tests__test_patch.diff), tests__config.json (fail_to_pass and pass_to_pass test IDs), task.toml, "
              f"build.json, capture.json (how the media was recorded) and the media in media/ ({', '.join(media) or 'none yet'}). "
              f"The upstream repository is at commit {toml.get('metadata', {}).get('base_commit', '')}. Write in plain, "
              f"simple English. Output only the document in Markdown, no preamble.")
    if "explainer" in want:
        text, u = _ask(common + "\n\nWrite task_explainer.md for the person who will own this task. Sections: The bug "
                       "(what a user sees); Root cause (where and why, naming files and functions); The fix, walked "
                       "through hunk by hunk; What the tests check (each fail_to_pass test in one line, and what the "
                       "pass_to_pass set guards); What the media shows (frame by frame or region by region, and which "
                       "detail in it a solver needs). Keep it under 900 words.", facts)
        written["task_explainer.md"] = str(write_draft(study, "task_explainer.md", text, task_dir))
        usage["explainer"] = u
    if "instruction" in want:
        text, u = _ask(common + "\n\nDraft instruction.md as a short symptom report (40-140 words) from a user's point "
                       "of view: what they did, what they saw, what they expected. Point to every media file by its "
                       f"/media/<name> path ({', '.join('/media/' + m for m in media) or 'none'}). Do NOT explain the "
                       "media, the cause or the fix; do not name source files, functions or the changed code; never "
                       "mention tests, pull requests or commits. Do not add headings.", facts)
        probs = instruction_problems(text, media, forbidden)
        note = ("\n\n---\nChecks on this draft: " + ("; ".join(probs) if probs else "points to all media; names no "
                "changed file or function; no mention of tests, PRs or commits") + "\n")
        written["instruction.draft.md"] = str(write_draft(study, "instruction.draft.md", text.strip() + "\n" + note
                                                          if probs else text, task_dir))
        if probs:
            written["instruction_problems"] = probs
        usage["instruction"] = u
    if "reasoning" in want:
        qs = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(questions))
        text, u = _ask(common + f"\n\nDraft short answers (2-5 sentences each) to these six Reasoning questions, as "
                       f"headings with the question text:\n{qs}\nFor 'How the media was made', describe the scripted "
                       f"capture from capture.json truthfully (real software at the base commit, recorded by script).",
                       facts)
        written["reasoning.draft.md"] = str(write_draft(study, "reasoning.draft.md", text, task_dir))
        usage["reasoning"] = u
    if "rollouts" in want:
        facts_list = rollout_facts(task, f2p)
        (facts / "rollouts.json").write_text(json.dumps(facts_list, indent=2))
        if not facts_list:
            body = "No prescreen results yet. Run `pipeline helix prescreen` first.\n"
        else:
            text, u = _ask(common + "\n\nrollouts.json lists our prescreen trials (stage, model, result, time, tokens, "
                           "media paths the agent mentioned, files it changed, fail_to_pass tests still failing). For each "
                           "trial write a short analysis: did it use the media and what did it learn from it, what did "
                           "it change, why it passed or failed. List infrastructure errors separately. Start with a "
                           "table of all trials.", facts)
            body = text
            usage["rollouts"] = u
        written["rollouts.draft.md"] = str(write_draft(study, "rollouts.draft.md", body, task_dir))
    assert_no_study_drafts(task_dir)
    meta = {"task": task, "study_dir": str(study), "written_at": now(), "files": written, "usage": usage}
    (Path(study) / ".study.json").write_text(json.dumps(meta, indent=2))
    return meta
