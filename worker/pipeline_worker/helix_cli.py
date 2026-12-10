"""`pipeline helix <command>`: the Helix SWE Multimodal assist toolkit, run by hand.

  ideas      rank the seeded ideas                         build    task folder from a merged PR
  check      rv stages + waivers (+ judges) + local oracle  capture  run the capture script, file the media
  prescreen  Harbor on Daytona, models on Bedrock           study    study pack outside the task
  desk       what is left for the person                    status   read-only `helix status`
  claim / upload / submit   through call(): desk items unless --approved is given by a person
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .helix.common import DATA, PROFILE_ID, task_name, task_work_dir, write_json
from .platforms.contracts import Capability, call
from .platforms.profile import load_profile


def _connector():
    from .helix.engines import gateway_env
    from .platforms.helix import HelixConnector
    return HelixConnector(author_env=gateway_env)


def cmd_ideas(a) -> int:
    from .helix import ideas
    from .helix.github import GitHub
    gh = GitHub(offline=a.offline, max_requests=a.max_requests)
    scores = ideas.rank(Path(a.ideas_dir).expanduser(), gh)
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "ranked.json", ideas.to_json(scores))
    (out / "ranked.md").write_text("# Helix seeded ideas, ranked\n\n" + ideas.table(scores))
    print(ideas.table(scores, a.top))
    print(f"{len(scores)} ideas; {gh.requests_made} GitHub requests; full table: {out / 'ranked.md'}, reasons: {out / 'ranked.json'}")
    return 0


def _engine(name: str, approved: bool = False):
    from .helix.engines import make_engine
    if name == "helix-author":
        prof = load_profile(PROFILE_ID)
        return make_engine(name, connector=_connector(), actions=prof.actions, approved=approved)
    return make_engine(name)


def cmd_build(a) -> int:
    from .helix.build import build
    st = build(a.pr_url, Path(a.out), _engine(a.engine), task=a.task, aim_p2p=a.aim_p2p, min_p2p=a.min_p2p,
               max_test_seconds=a.max_test_seconds, gold_repeats=a.gold_repeats, docstrings=not a.no_docstrings)
    print(json.dumps({k: (v if not isinstance(v, list) or len(v) < 8 else f"[{len(v)} items]") for k, v in st.__dict__.items()
                      if k not in ("rounds", "engine_calls")}, indent=2, default=str))
    print(f"build record: {task_work_dir(st.task) / 'build.json'}")
    return 0 if st.status.startswith("built") else 1


def cmd_check(a) -> int:
    from .helix.checks import run_checks
    prof = load_profile(PROFILE_ID)
    task = a.task or task_name(Path(a.task_dir))
    rep = run_checks(Path(a.task_dir), prof, task_work_dir(task) / "checks", stages=a.stage or None,
                     llm_backend=a.llm_backend, with_oracle=not a.no_oracle)
    s = rep.summary()
    for r in rep.results:
        if r.status != "passed":
            print(f"{r.status:8} {'BLOCKS' if r.blocks else '      '} {r.name}: {r.message[:160]}")
    print(json.dumps(s, indent=2))
    return 0 if s["ok"] else 1


def cmd_capture(a) -> int:
    from .helix.capture import capture
    task = a.task or task_name(Path(a.task_dir))
    rec = capture(Path(a.task_dir), task=task, image=a.image, replace=a.replace)
    print(json.dumps({k: rec[k] for k in ("outputs", "images", "base_commit", "captured_at", "media_types")}, indent=2))
    print(f"provenance: {task_work_dir(task) / 'capture.json'}")
    return 0


def cmd_prescreen(a) -> int:
    from .helix.prescreen import prescreen
    prof = load_profile(PROFILE_ID)
    task = a.task or task_name(Path(a.task_dir))
    res = prescreen(Path(a.task_dir), prof, task=task, smoke=a.smoke, instruction=Path(a.instruction) if a.instruction else None,
                    dry_run=a.dry_run, stages=a.stage or None)
    print(json.dumps({"evals": res.evals, "decision": res.decision, "spend_usd": res.spend_usd, "tokens": res.tokens,
                      "skipped": [s for s in res.stages if s.get("skipped")], "instruction": res.instruction_source,
                      "sandboxes_deleted": res.sandboxes_deleted}, indent=2))
    return 0


def cmd_study(a) -> int:
    from .helix.study import write_pack
    prof = load_profile(PROFILE_ID)
    task = a.task or task_name(Path(a.task_dir))
    meta = write_pack(Path(a.task_dir), prof, task=task, only=a.only or None)
    print(json.dumps(meta["files"], indent=2))
    return 0


def cmd_desk(a) -> int:
    from .helix import desk
    prof = load_profile(PROFILE_ID)
    task = a.task or task_name(Path(a.task_dir))
    items, path = desk.write(Path(a.task_dir), prof, _connector(), task)
    print(desk.render(items, task))
    print(f"written: {path}")
    return 0


def cmd_action(a) -> int:
    """claim / upload / submit. Without --approved these only produce the desk item; with it, a person has approved
    this exact call and the connector runs it if it can (claim and submit exist only on the website)."""
    from .helix import desk
    prof = load_profile(PROFILE_ID)
    cap = Capability(a.command)
    ref = a.ref
    target = Path(ref) if a.command == "upload" else ref
    out = call(_connector(), cap, target, actions=prof.actions, approved=a.approved, target=str(ref))
    if out.done:
        print(json.dumps(out.value, indent=2, default=str))
        return 0
    task = task_name(Path(ref)) if a.command == "upload" and Path(ref).is_dir() else str(ref).rstrip("/").split("/")[-1]
    desk.record(task, out.desk_item)
    print(json.dumps(out.desk_item.to_dict(), indent=2))
    return 2


def cmd_status(a) -> int:
    conn = _connector()
    out = call(conn, Capability.STATUS, Path(a.task_dir) if a.task_dir else None, actions=load_profile(PROFILE_ID).actions)
    from .platforms.helix import redact_account
    print(json.dumps(redact_account(out.value if out.done else out.desk_item.to_dict()), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pipeline helix", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("ideas", help="rank the seeded ideas")
    s.add_argument("--ideas-dir", default=str(DATA / "ideas"))
    s.add_argument("--out", default=str(DATA / "ranking"))
    s.add_argument("--top", type=int, default=25)
    s.add_argument("--offline", action="store_true", help="use only cached GitHub answers")
    s.add_argument("--max-requests", type=int, default=50, help="unauthenticated GitHub API calls allowed this run")
    s.set_defaults(fn=cmd_ideas)

    s = sub.add_parser("build", help="build a task folder from a merged PR")
    s.add_argument("pr_url")
    s.add_argument("--out", required=True)
    s.add_argument("--task", help="task name (default <repo>-pr<n>)")
    s.add_argument("--engine", default="plain", choices=["plain", "helix-author"])
    s.add_argument("--aim-p2p", type=int, default=100)
    s.add_argument("--min-p2p", type=int, default=15)
    s.add_argument("--max-test-seconds", type=float, default=900)
    s.add_argument("--gold-repeats", type=int, default=2)
    s.add_argument("--no-docstrings", action="store_true")
    s.set_defaults(fn=cmd_build)

    s = sub.add_parser("check", help="rv stages, waivers, judges (opt-in) and the local oracle")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.add_argument("--stage", action="append")
    s.add_argument("--llm-backend", choices=["claude-code"], help="run the rv judges through the gateway")
    s.add_argument("--no-oracle", action="store_true")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("capture", help="run ~/helix-work/<task>/capture/capture.sh and file the media")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.add_argument("--image", help="an already built task image tag")
    s.add_argument("--replace", action="store_true")
    s.set_defaults(fn=cmd_capture)

    s = sub.add_parser("prescreen", help="Harbor on Daytona with Bedrock models")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.add_argument("--smoke", action="store_true", help="the profile's [prescreen] smoke counts instead of full stages")
    s.add_argument("--stage", action="append")
    s.add_argument("--instruction", help="instruction text to screen with (default: instruction.md, else the study draft)")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_prescreen)

    s = sub.add_parser("study", help="study pack in the profile's study_dir")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.add_argument("--only", action="append", choices=["explainer", "instruction", "reasoning", "rollouts"])
    s.set_defaults(fn=cmd_study)

    s = sub.add_parser("desk", help="the person's checklist with evidence")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.set_defaults(fn=cmd_desk)

    for name, what in (("claim", "an idea ID or URL"), ("upload", "a Helix task folder"), ("submit", "a task name or URL")):
        s = sub.add_parser(name, help=f"{name} ({what}): a desk item unless --approved")
        s.add_argument("ref")
        s.add_argument("--approved", action="store_true", help="a person approved this exact call")
        s.set_defaults(fn=cmd_action)

    s = sub.add_parser("status", help="read-only helix status (account IDs masked)")
    s.add_argument("task_dir", nargs="?")
    s.set_defaults(fn=cmd_status)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
