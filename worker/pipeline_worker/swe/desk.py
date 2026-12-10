"""`pipeline helix desk <dir>`: what is left for the person, and which approvals are pending, with evidence."""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

from ..platforms.contracts import Capability, call
from ..platforms.results import DeskItem
from .capture import status as capture_status
from .common import read_json, task_work_dir, write_json
from .study import is_template_instruction


def collect(task_dir: Path, profile, connector, task: str) -> list[DeskItem]:
    task_dir = Path(task_dir).resolve()
    work = task_work_dir(task)
    items: list[DeskItem] = []
    study = profile.study_path(task)
    build = read_json(work / "build.json", {}) or {}
    checks = read_json(work / "checks" / "checks.json", {}) or {}
    capture = read_json(work / "capture.json", None)
    pre = read_json(work / "prescreen" / "prescreen.json", None)
    cfg = read_json(task_dir / "tests" / "config.json", {}) or {}
    toml = tomllib.loads((task_dir / "task.toml").read_text())

    # human-only work, with the facts the person needs
    instr = (task_dir / "instruction.md").read_text()
    if is_template_instruction(instr):
        items.append(DeskItem("human_only:instruction.md", "instruction.md",
                              f"still the template comment; write your own symptom report pointing at /media files. "
                              f"Study draft (not for submission): {study / 'instruction.draft.md' if study else '-'}"))
    items.append(DeskItem("human_only:metadata.reasoning", "Helix Metadata tab: 6 Reasoning answers",
                          f"write them yourself on the website. Facts: F2P {len(cfg.get('fail_to_pass') or [])}, "
                          f"P2P {len(cfg.get('pass_to_pass') or [])}, gold patch {_diffstat(task_dir / 'solution' / 'gold_patch.diff')}. "
                          f"Study draft: {study / 'reasoning.draft.md' if study else '-'}"))
    if capture:
        items.append(DeskItem("human_only:metadata.media_origin", "How the media was made",
                              f"write it yourself; it is a scripted capture of the real software at commit "
                              f"{capture.get('base_commit', '')[:12]} in a container with no network: recipe "
                              f"{sorted(capture.get('recipe') or {})}, images {list((capture.get('images') or {}).values())[:2]}, "
                              f"outputs {[o['name'] for o in capture.get('outputs') or []]}, captured "
                              f"{capture.get('captured_at')}; your review: {(capture.get('review') or {}).get('note')}"))
    else:
        st = capture_status(task_dir, task, profile)
        if st["latest_run"] and (st["latest_review"] or {}).get("status") == "pending":
            items.append(DeskItem("review:media", "capture run " + str(st["latest_run"]),
                                  "look at every file of the latest capture run; if it shows the bug (not an error "
                                  "screen), accept it with `pipeline helix capture <dir> --accept \"<what it shows>\"`"))
        else:
            items.append(DeskItem("capture:media", "environment/media/",
                                  f"no accepted capture yet: write {st['recipe']}/inside.sh (and a Dockerfile for "
                                  f"tools if needed), then run `pipeline helix capture <dir>`"))
    items.append(DeskItem("human_only:rollout_analysis", "Helix Evaluation rollouts",
                          "after Helix runs Cheap and Frontier, open every rollout and write its analysis yourself. "
                          f"Our prescreen: {_pre_summary(pre)}; draft: {study / 'rollouts.draft.md' if study else '-'}"))
    authors = (toml.get("task") or {}).get("authors") or []
    if not authors:
        items.append(DeskItem("human_only:task.toml authors", "task.toml [task] authors",
                              "add the account holder's name and micro1 email (rv: task-has-single-micro1-author); "
                              "the toolkit writes no personal data"))
    sub = (toml.get("metadata") or {}).get("subcategory")
    items.append(DeskItem("review:task.toml subcategory", "task.toml [metadata] subcategory",
                          f"set to {sub!r} by the build; confirm (logic, validation, interface_type, concurrency, memory)"))
    items.append(DeskItem("human:run the task", task_dir.name,
                          "run the task yourself before submitting (Helix: you own the task and must explain it)"))

    # findings from the machine steps
    for p in build.get("problems") or []:
        items.append(DeskItem("fix:build", "build", p))
    for r in checks.get("results") or []:
        if r["status"] in ("failed", "error") and r.get("blocking"):
            items.append(DeskItem(f"fix:{r['name']}", r["name"], r.get("message", "")[:500]))
    for p in (checks.get("grading_ids") or {}).get("problems") or []:
        items.append(DeskItem("fix:grading-ids", "tests/config.json", p[:500]))
    for name, w in (checks.get("waivers") or {}).items():
        items.append(DeskItem(f"info:waived {name}", name, w.get("reason", ""), status="done"))
    if pre and pre.get("decision") and pre.get("decision") != profile.target:
        items.append(DeskItem("review:difficulty", "prescreen", f"our prescreen says {pre['decision']} "
                              f"(target {profile.target}): {_pre_summary(pre)}"))

    # platform actions: claim and submit are website-only, upload needs your approval
    acts = profile.actions
    ref = str(task_dir)
    for cap, ev in ((Capability.CLAIM, "claim the idea on the Helix website (limit: 3 unfinished)"),
                    (Capability.UPLOAD, f"`pipeline helix upload {ref} --approved` runs `helix task upload` in a "
                                        "Helix-downloaded task folder"),
                    (Capability.SUBMIT, "click Submit on the task page once your own texts are in")):
        out = call(connector, cap, ref, actions=acts, target=ref, evidence=ev)
        if out.desk_item:
            items.append(out.desk_item)
    return items


def _diffstat(p: Path) -> str:
    if not p.is_file():
        return "-"
    text = p.read_text(errors="replace")
    files = text.count("\ndiff --git ") + (1 if text.startswith("diff --git ") else 0)
    plus = sum(1 for l in text.splitlines() if l.startswith("+") and not l.startswith("+++"))
    minus = sum(1 for l in text.splitlines() if l.startswith("-") and not l.startswith("---"))
    return f"{files} file(s), +{plus}/-{minus}"


def _pre_summary(pre: dict | None) -> str:
    if not pre:
        return "not run"
    parts = [f"{e['stage']}/{e['model_class']} {e['passes']}/{e['attempts']}" + (f" ({e['errors']} errors)" if e['errors'] else "")
             for e in pre.get("evals") or []]
    return ", ".join(parts) + f" -> {pre.get('decision')}" + (" (smoke)" if pre.get("smoke") else "")


def render(items: list[DeskItem], task: str) -> str:
    rows = [f"# Desk: {task}", "", "| Status | Kind | Where | Evidence |", "|---|---|---|---|"]
    for i in items:
        rows.append(f"| {i.status} | {i.kind} | {i.file_or_field} | {i.evidence.replace('|', '/')[:400]} |")
    return "\n".join(rows) + "\n"


def write(task_dir: Path, profile, connector, task: str) -> tuple[list[DeskItem], Path]:
    items = collect(task_dir, profile, connector, task)
    work = task_work_dir(task)
    write_json(work / "desk.json", [i.to_dict() for i in items])
    (work / "desk.md").write_text(render(items, task))
    return items, work / "desk.md"


def record(task: str, item: DeskItem) -> None:
    """Appends one desk item from a person-facing command (claim / upload / submit) to the task's desk log."""
    p = task_work_dir(task) / "desk-actions.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(item.to_dict()) + "\n")
