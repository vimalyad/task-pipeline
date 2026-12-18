"""`pipeline helix <command>`: the swe_multimodal (Helix) pipeline, run by hand. The one command-line entry point.

  build      task folder from a merged PR, to the media hold   resume   QC with the accepted media, next hold
  check      grading IDs, rv stages + waivers, media (+ judges, probes, oracle)
  capture    run the capture recipe in a network-less container; --accept files the reviewed media
  prescreen  Harbor on Daytona, models on Bedrock only         study    study pack outside the task
  desk       what is left for the person                       ideas    rank the platform's seeded ideas
  feedback   report saved checks and review points offline
  status     read-only `helix status`
  claim / upload / submit   through platforms.call(): desk items unless --approved is given by a person
  release    drop your pick of a task                         picks    who picked what, and the pick log

Picks (swe.picks): `claim` and `build` mark the idea / PR as picked by you (--by NAME, else $PIPELINE_PICKER, else
user@host) and log it; someone else's pick refuses them (exit 3) unless --force-pick takes it over.

`build` and the dashboard's POST /api/swe/build run the same driver (swe.run); see docs/helix-swe.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..platforms.contracts import Capability, call
from ..platforms.profile import load_profile
from .common import PROFILE_ID, data_dir, task_name, task_work_dir, write_json


def _profile():
    return load_profile(PROFILE_ID)


def _connector():
    from ..platforms.helix import HelixConnector
    from .engines import gateway_env
    return HelixConnector(author_env=gateway_env)


def _task(a) -> str:
    return a.task or task_name(Path(a.task_dir))


def _engine(name: str, approved: bool = False):
    from .engines import make_engine
    if name == "none":
        return None
    if name == "helix-author":
        return make_engine(name, connector=_connector(), actions=_profile().actions, approved=approved)
    return make_engine(name)


def _pick_kwargs(a, source: str) -> dict:
    """picks.pick() keyword arguments for this CLI call: who (--by, $PIPELINE_PICKER or user@host) and from where."""
    from . import picks
    return {"by": picks.cli_picker(a.by), "source": source, "identity": picks.cli_identity(),
            "context": {"command": a.command}, "force": bool(getattr(a, "force_pick", False))}


def cmd_build(a) -> int:
    from . import run as swe_run, runner as swe_runner
    out = Path(a.out).expanduser().resolve()
    engine = _engine(a.engine)
    d = swe_run.Driver(make_test_runner=swe_runner.make_test_runner,
                       oracle=None if a.no_oracle else swe_runner.oracle,
                       make_engine=(lambda: engine) if engine else None, gold_repeats=a.gold_repeats,
                       aim_p2p=a.aim_p2p, growth_rounds=0 if a.no_growth else 4, docstrings=not a.no_docstrings,
                       ledger_path=Path(a.ledger).expanduser() if a.ledger else None,
                       pick={**_pick_kwargs(a, "cli:build"), "context": {"command": "build", "out": str(out)}})
    res = swe_run.run(a.pr, workdir=out.parent, driver=d, profile=_profile(), task_dir=out, task=a.task)
    print(res.to_json() if a.json else swe_run._format(res))
    if res.task_dir:
        print(f"build record: {swe_run.state_path(Path(res.task_dir))}")
    if any(p.startswith("pick refused:") for p in res.problems):
        return 3
    return 0 if res.ok else 1


def cmd_resume(a) -> int:
    from . import run as swe_run
    res = swe_run.run("", workdir=Path(a.task_dir).parent, driver=swe_run.Driver(), profile=_profile(),
                      task_dir=Path(a.task_dir), resume=True)
    print(res.to_json() if a.json else swe_run._format(res))
    return 0 if res.ok else 1


def cmd_check(a) -> int:
    from . import qc
    task = _task(a)
    rep = qc.preflight(Path(a.task_dir), profile=_profile(), stages=a.stage or None, llm_backend=a.llm_backend,
                       run_oracle=a.oracle, run_probe=a.probe, require_media=not a.no_media,
                       out_dir=task_work_dir(task) / "checks")
    print(json.dumps(rep, indent=2, default=str) if a.json else qc._format(rep))
    print(f"report: {task_work_dir(task) / 'checks' / 'checks.json'}")
    return 0 if rep["ready"] else 1


def cmd_capture(a) -> int:
    from . import capture as cap
    task, prof = _task(a), _profile()
    if a.status:
        print(json.dumps(cap.status(Path(a.task_dir), task, prof), indent=2))
        return 0
    if a.accept:
        rec = cap.accept(Path(a.task_dir), a.accept, prof, task=task, run_id=a.run, replace=a.replace)
        print(json.dumps({k: rec[k] for k in ("run", "outputs", "media_types", "review")}, indent=2))
        print(f"provenance: {task_work_dir(task) / 'capture.json'}")
        return 0
    rec = cap.capture(Path(a.task_dir), prof, task=task, image=a.image)
    print(json.dumps({k: rec[k] for k in ("run", "rc", "outputs", "images", "base_commit", "log_errors", "warnings",
                                          "problems", "out_dir")}, indent=2))
    if rec["problems"]:
        return 1
    print("look at every file in out_dir; if it shows the bug (not an error screen), file it with:\n"
          f"  pipeline helix capture {a.task_dir} --accept \"<what the media shows>\"")
    return 0


def cmd_prescreen(a) -> int:
    from .prescreen import prescreen
    res = prescreen(Path(a.task_dir), _profile(), task=_task(a), smoke=a.smoke,
                    instruction=Path(a.instruction) if a.instruction else None, dry_run=a.dry_run,
                    stages=a.stage or None)
    print(json.dumps({"run_id": res.run_id, "evals": res.evals, "decision": res.decision, "spend_usd": res.spend_usd,
                      "projected_usd": res.projected_usd, "spent_before_usd": res.spent_before_usd,
                      "tokens": res.tokens, "skipped": [s for s in res.stages if s.get("skipped")],
                      "instruction": res.instruction_source, "sandboxes_deleted": res.sandboxes_deleted}, indent=2))
    return 0


def cmd_study(a) -> int:
    from .study import write_pack
    meta = write_pack(Path(a.task_dir), _profile(), task=_task(a), only=a.only or None)
    print(json.dumps(meta["files"], indent=2))
    return 0


def cmd_desk(a) -> int:
    from . import desk
    task = _task(a)
    items, path = desk.write(Path(a.task_dir), _profile(), _connector(), task)
    print(desk.render(items, task))
    print(f"written: {path}")
    return 0


def cmd_ideas(a) -> int:
    from . import ideas, picks
    from .github import GitHub
    gh = GitHub(offline=a.offline, max_requests=a.max_requests)
    scores = ideas.rank(Path(a.ideas_dir).expanduser(), gh)
    marks = {m["key"]: m for m in picks.current()}
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "ranked.json", ideas.to_json(scores, marks))
    (out / "ranked.md").write_text("# Seeded ideas, ranked\n\n" + ideas.table(scores, marks=marks))
    print(ideas.table(scores, a.top, marks=marks))
    if marks:
        print(f"{len(marks)} picked (pipeline helix picks); pick one with: pipeline helix claim <idea>")
    print(f"{len(scores)} ideas; {gh.requests_made} GitHub requests; full table: {out / 'ranked.md'}")
    return 0


def cmd_action(a) -> int:
    """claim / upload / submit. Without --approved these only produce the desk item; with it, a person has approved
    this exact call and the connector runs it if it can (claim and submit exist only on the website)."""
    from . import desk, picks
    cap = Capability(a.command)
    ref = a.ref
    if a.command == "claim":
        # claiming is picking: mark the idea as yours (or stop at someone else's pick) before the desk item
        try:
            got = picks.pick(ref, **_pick_kwargs(a, "cli:claim"))
        except picks.PickConflict as e:
            print(f"pick refused: {e}", file=sys.stderr)
            return 3
        print(f"picked {got['key']} for {got['mark']['picked_by']} since {got['mark']['picked_at']} ({got['action']})",
              file=sys.stderr)
    target = Path(ref) if a.command == "upload" else ref
    out = call(_connector(), cap, target, actions=_profile().actions, approved=a.approved, target=str(ref))
    if out.done:
        print(json.dumps(out.value, indent=2, default=str))
        return 0
    task = task_name(Path(ref)) if a.command == "upload" and Path(ref).is_dir() else str(ref).rstrip("/").split("/")[-1]
    desk.record(task, out.desk_item)
    print(json.dumps(out.desk_item.to_dict(), indent=2))
    return 2


def cmd_release(a) -> int:
    from . import picks
    try:
        got = picks.release(a.ref, by=picks.cli_picker(a.by), source="cli:release", identity=picks.cli_identity(),
                            note=a.note or "", force=a.force)
    except picks.PickConflict as e:
        print(f"release refused: {e}", file=sys.stderr)
        return 3
    if got["action"] == "not_picked":
        print(f"{got['key']} is not picked")
        return 1
    print(f"released {got['key']} (picked by {got['mark'].get('picked_by')} since {got['mark'].get('picked_at')})")
    return 0


def cmd_picks(a) -> int:
    from . import picks
    marks, log = picks.current(), picks.history(a.log)
    if a.json:
        print(json.dumps({"marks": marks, "log": log}, indent=2, default=str))
        return 0
    if not marks:
        print("nothing is picked")
    for m in marks:
        title = (m.get("task") or {}).get("title") or (m.get("task") or {}).get("idea") or ""
        print(f"{m['key']}  PICKED by {m.get('picked_by')} since {m.get('picked_at')} via {m.get('source')}"
              + (f"  {title[:70]}" if title else ""))
    if a.log:
        print(f"\nlast {len(log)} log entries ({picks.log_path()}):")
        for r in log:
            print(f"  {r.get('ts')}  {r.get('action'):<15} {r.get('key')}  {r.get('picker')}  via {r.get('source')}")
    return 0


def cmd_feedback(a) -> int:
    from .feedback import IntakeError, report

    try:
        result = report(a.task, a.checks, a.feedback)
    except IntakeError as e:
        print(f"feedback intake: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


def cmd_status(a) -> int:
    from ..platforms.helix import redact_account
    out = call(_connector(), Capability.STATUS, Path(a.task_dir) if a.task_dir else None, actions=_profile().actions)
    print(json.dumps(redact_account(out.value if out.done else out.desk_item.to_dict()), indent=2))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pipeline helix", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("build", help="build a task folder from a merged PR, to the media hold")
    s.add_argument("pr", help="owner/repo#num or a PR URL")
    s.add_argument("--out", required=True, help="the new task folder (outside ~/helix-tasks)")
    s.add_argument("--task", help="the task name (task.toml instance_id and ~/helix-work/<task>); default: the folder name")
    s.add_argument("--engine", default="plain", choices=["plain", "helix-author", "none"],
                   help="who fixes deps and test commands and writes F2P docstrings (plain = gateway)")
    s.add_argument("--aim-p2p", type=int, default=100)
    s.add_argument("--gold-repeats", type=int, default=2)
    s.add_argument("--no-growth", action="store_true")
    s.add_argument("--no-docstrings", action="store_true")
    s.add_argument("--no-oracle", action="store_true")
    s.add_argument("--ledger", help="PR-identity ledger (default: the live one in the data store)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--by", help="who picks this PR (default: $PIPELINE_PICKER, else user@host)")
    s.add_argument("--force-pick", action="store_true", help="take the PR over from someone else's pick (logged)")
    s.set_defaults(fn=cmd_build)

    s = sub.add_parser("resume", help="QC with the accepted media and the next human hold")
    s.add_argument("task_dir")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_resume)

    s = sub.add_parser("check", help="grading IDs, rv stages with waivers, media; judges, probes and oracle opt-in")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.add_argument("--stage", action="append", help="a deterministic rv stage (repeatable)")
    s.add_argument("--llm-backend", choices=["claude-code"], help="run the rv judges through the gateway")
    s.add_argument("--probe", action="store_true", help="run rv probe with Claude Code on Bedrock (advisory, slow, billed)")
    s.add_argument("--oracle", action="store_true", help="one Harbor oracle trial on local Docker")
    s.add_argument("--no-media", action="store_true", help="skip the media checks (before the capture)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("capture", help="run the capture recipe; --accept files the reviewed media")
    s.add_argument("task_dir")
    s.add_argument("--task")
    s.add_argument("--image", help="an already built task image, by tag")
    s.add_argument("--accept", metavar="NOTE", help="what the media shows, after you looked at it")
    s.add_argument("--run", help="the capture run to accept (default: the latest)")
    s.add_argument("--replace", action="store_true", help="swap media already in the task")
    s.add_argument("--status", action="store_true")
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

    s = sub.add_parser("feedback", help="report saved checks and feedback offline as JSON")
    s.add_argument("--task", required=True, help="stable local label for these inputs (not a task path)")
    s.add_argument("--checks", type=Path, help="saved JSON all-stage check results")
    s.add_argument("--feedback", type=Path, help="saved JSON array of normalized review points")
    s.set_defaults(fn=cmd_feedback)

    s = sub.add_parser("ideas", help="rank the seeded ideas")
    s.add_argument("--ideas-dir", default=str(data_dir() / "ideas"))
    s.add_argument("--out", default=str(data_dir() / "ranking"))
    s.add_argument("--top", type=int, default=25)
    s.add_argument("--offline", action="store_true", help="use only cached GitHub answers")
    s.add_argument("--max-requests", type=int, default=50, help="GitHub API calls allowed this run")
    s.set_defaults(fn=cmd_ideas)

    for name, what in (("claim", "an idea ID or URL"), ("upload", "a Helix task folder"), ("submit", "a task name or URL")):
        s = sub.add_parser(name, help=f"{name} ({what}): a desk item unless --approved")
        s.add_argument("ref")
        s.add_argument("--approved", action="store_true", help="a person approved this exact call")
        if name == "claim":
            s.add_argument("--by", help="who picks this idea (default: $PIPELINE_PICKER, else user@host)")
            s.add_argument("--force-pick", action="store_true", help="take the idea over from someone else's pick (logged)")
        s.set_defaults(fn=cmd_action)

    s = sub.add_parser("release", help="drop the pick of an idea or PR (only its picker, unless --force)")
    s.add_argument("ref", help="the idea, PR URL or owner/repo#num that was picked")
    s.add_argument("--by", help="who releases (default: $PIPELINE_PICKER, else user@host)")
    s.add_argument("--note", help="why (logged)")
    s.add_argument("--force", action="store_true", help="release someone else's pick (logged)")
    s.set_defaults(fn=cmd_release)

    s = sub.add_parser("picks", help="who picked which idea / PR, and the pick log")
    s.add_argument("--log", type=int, default=20, help="how many log entries to show (0: none)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_picks)

    s = sub.add_parser("status", help="read-only helix status (account IDs masked)")
    s.add_argument("task_dir", nargs="?")
    s.set_defaults(fn=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
