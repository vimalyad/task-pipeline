"""Smoke test of every pipeline MCP tool over the public tunnel, with the official MCP client.

usage: .venv/bin/python test_all.py [base-url] [--no-notify]   (default URL: ~/pipeline/data/tunnel_url.txt)

- Lists the tools and calls every read tool at least once.
- Calls every guarded tool with confirm=false only (dry run), and checks it changed nothing.
- Exercises only reversible writes, and reverses them:
    queue: add "zz mcp test", confirm then un-confirm its licence, move it, remove it;
    controls phase: reads, dry runs of every guarded tool, and the refusals (run_verdicts, instruction.md); Micro1 writes are
    not called (they are events and cannot be undone);
    notifications: mark one unread info-level notification read;
    author: set it on a dryrun-* family, then restore the previous values.
- approve_proposal / reject_proposal are checked against a proposal that is no longer `proposed` (409, no change).
- Never: global_resume/resume_task/release_hold/start_now/stage-settings saves/accept/drop for real, research
  submit/comment, pause_task, send_feedback, steer_task, global_pause, mark_all_notifications_read.
The token is read from ~/.config/evals/pipeline.env inside this process and never printed. Exit code 1 on any failure.
Requests are paced to stay under the server's 60 requests/minute limit.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import traceback

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from pipeline_mcp.api import load_env_file

TEST_TITLE = "zz mcp test"
PACE_S = 1.15  # about 52 requests per minute
READ_TOOLS = {"overview", "list_tasks", "get_task", "get_timeline", "list_packages", "get_trial", "get_agent_runs",
              "get_transcript", "list_queue", "list_research", "get_research", "list_findings", "costs",
              "notifications", "get_instruction", "get_stage_settings", "list_files", "read_file",
              "micro1_status", "list_agent_runs", "get_agent_transcript", "get_trial_detail", "list_version_files",
              "read_version_file", "file_history", "package_download_url",
              "claude_limit_status", "queue_intake_status", "health_status",
              "list_lessons", "lesson_repeats", "tier_calibration", "hard_candidates", "list_desk"}
GUARDED = {"pick_completed_task", "release_completed_task", "global_resume", "resume_task", "release_hold", "start_now", "set_licence_confirmed", "set_max_active",
           "update_stage_settings", "submit_research", "comment_proposal", "mark_all_notifications_read",
           "accept_task", "drop_task", "micro1_parse", "micro1_queue_rework", "edit_version_file", "stage_action",
           "override_tier", "set_task_stage_settings", "set_claude_limit", "set_queue_intake",
           "approve_lesson", "reject_lesson", "finalize_package", "resolve_desk_item"}
WRITE = {"add_to_queue", "move_queue_item", "remove_queue_item", "approve_proposal", "reject_proposal", "pause_task",
         "send_feedback", "steer_task", "mark_notification_read", "set_author", "global_pause",
         "micro1_add_submission", "micro1_set_results", "micro1_add_point", "micro1_update_point", "micro1_set_outcome"}

load_env_file()
TOKEN = os.environ.get("MCP_TOKEN", "")
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
NO_NOTIFY = "--no-notify" in sys.argv   # skip marking a notification read (it cannot be marked unread again)
if ARGS:
    BASE = ARGS[0].rstrip("/")
else:
    with open("/home/coder/pipeline/data/tunnel_url.txt", encoding="utf-8") as f:
        BASE = f.read().strip().rstrip("/")
URL = BASE + "/mcp"

results: list[tuple[str, bool, str]] = []
called: set[str] = set()


def check(name: str, cond, info: str = "") -> bool:
    ok = bool(cond)
    results.append((name, ok, info))
    print(f"{'PASS' if ok else 'FAIL'} {name} {info}".rstrip(), flush=True)
    return ok


def parse(res) -> dict:
    txt = "".join(c.text for c in res.content if getattr(c, "type", "") == "text")
    try:
        return json.loads(txt)
    except ValueError:
        return {"_raw": txt[:300]}


class Client:
    def __init__(self, s: ClientSession):
        self.s = s
        self.last = 0.0

    async def pace(self):
        wait = self.last + PACE_S - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self.last = time.monotonic()

    async def call(self, tool: str, args: dict | None = None) -> dict:
        await self.pace()
        called.add(tool)
        res = await self.s.call_tool(tool, args or {})
        out = parse(res)
        if res.isError:
            out.setdefault("error", out.get("_raw") or "tool error")
        return out


def c(o: dict) -> dict:
    return o.get("content") if isinstance(o.get("content"), dict) else {}


async def queue_state(cl: Client) -> tuple[list, list]:
    """(real items as (id, title) in order, all queued items). Dry-run items are ignored: the dry-run self-test of
    other agents adds and starts them concurrently."""
    lq = await cl.call("list_queue", {"limit": 500, "brief_chars": 20})
    items = c(lq).get("items", [])
    return [(i.get("id"), i.get("title")) for i in items if not i.get("dryrun")], items


async def run(cl: Client):
    # ------------------------------------------------------------------ tools
    tools = (await cl.s.list_tools()).tools
    names = {t.name for t in tools}
    expected = READ_TOOLS | GUARDED | WRITE
    check("list_tools", expected <= names, f"{len(tools)} tools; missing={sorted(expected - names)} "
                                           f"unexpected={sorted(names - expected)}")
    bad = [t.name for t in tools if ("instruction" in t.name and t.name != "get_instruction") or "verdict" in t.name
           or any(p in (t.inputSchema.get("properties") or {}) for p in ("verdict", "final_verdict"))]
    check("no instruction.md / verdict writers", not bad, str(bad))
    ann_bad = [t.name for t in tools if t.name in GUARDED and not (t.annotations and t.annotations.destructiveHint)]
    ann_bad += [t.name for t in tools if t.name in READ_TOOLS and not (t.annotations and t.annotations.readOnlyHint)]
    check("annotations (read-only / destructive)", not ann_bad, str(ann_bad))
    guarded_conf = [t.name for t in tools if t.name in GUARDED and "confirm" not in (t.inputSchema.get("properties") or {})]
    check("every guarded tool takes confirm", not guarded_conf, str(guarded_conf))

    # ------------------------------------------------------------------ read tools
    o = await cl.call("overview")
    paused0 = o.get("global_paused")   # the pipeline may be paused or running; this test never changes it
    check("overview", isinstance(paused0, bool) and "holds_by_kind" in o and isinstance(o.get("unread_notifications"), dict),
          f"paused={o.get('global_paused')} queued={o.get('queued')} holds={o.get('holds_by_kind')} "
          f"unread={(o.get('unread_notifications') or {}).get('total')} attention={len(c(o).get('attention', []))}")

    lt = await cl.call("list_tasks", {"limit": 500})
    rows = c(lt).get("items", [])
    check("list_tasks default hides dry runs", rows and not any(r.get("dryrun") for r in rows),
          f"total={c(lt).get('total')}")
    lt2 = await cl.call("list_tasks", {"dryrun": "only", "limit": 500})
    dry_rows = c(lt2).get("items", [])
    check("list_tasks dryrun=only", dry_rows and all(r.get("id", "").startswith("dryrun-") for r in dry_rows),
          f"total={c(lt2).get('total')}")
    lt3 = await cl.call("list_tasks", {"external": "only", "dryrun": "include", "limit": 500})
    ext_rows = c(lt3).get("items", [])
    check("list_tasks external=only", ext_rows and all(r.get("external") for r in ext_rows),
          f"total={c(lt3).get('total')} ids={[r['id'] for r in ext_rows][:3]}")
    lt4 = await cl.call("list_tasks", {"imported": "exclude", "dryrun": "include", "limit": 500})
    check("list_tasks imported=exclude", not any(r.get("imported") for r in c(lt4).get("items", [])),
          f"total={c(lt4).get('total')}")

    ext_id = next((r["id"] for r in ext_rows if r["id"].startswith("ext-pravah-")), None)
    gt = await cl.call("get_task", {"id": ext_id, "max_trials": 60})
    gc = c(gt)
    ext_trials = gc.get("trials", {}).get("shown", [])
    floats = [t for t in ext_trials if isinstance(t.get("reward_float"), float)]
    ladder_means = {f"{v}/{m}": r.get("mean_reward_float") for v, ms in gc.get("ladder", {}).items() for m, r in ms.items()}
    check("get_task pravah reward floats", gt.get("note") and gc.get("flags", {}).get("continuous_reward") and floats
          and all(isinstance(x, float) for x in ladder_means.values()),
          f"{ext_id}: trials_with_float={len(floats)}/{len(ext_trials)} means={ladder_means}")
    check("get_task holds/attention/author/packages", all(k in gc for k in ("holds", "attention", "author", "packages", "instructions")),
          f"holds={gc.get('holds')} attention={gc.get('attention')}")

    gcat = await cl.call("get_task", {"id": "catalogue-r4", "max_trials": 5})
    a = c(gcat).get("author") or {}
    check("get_task catalogue-r4", c(gcat).get("family", {}).get("id") == "catalogue-r4" and a.get("task_id"),
          f"tier={gcat.get('tier')} author.task_id={a.get('task_id')} imported={c(gcat).get('flags', {}).get('imported')}")

    tl = await cl.call("get_timeline", {"task_id": ext_id, "limit": 10, "types": ["run.finished"]})
    tli = c(tl).get("items", [])
    check("get_timeline imported (payload times, run.finished filter)",
          tli and all(i["type"] == "run.finished" for i in tli) and any(i["time_source"].startswith("payload") for i in tli)
          and any("mean reward" in i["line"] for i in tli),
          f"n={c(tl).get('total')} first={tli[0]['time']} via {tli[0]['time_source']}: {tli[0]['line'][:110]}" if tli else str(tl)[:200])

    dry_pkg = next((r["id"] for r in dry_rows if r.get("status") == "final"), None)
    tl2 = await cl.call("get_timeline", {"task_id": dry_pkg, "limit": 200, "oldest_first": True})
    lines = c(tl2).get("items", [])
    check("get_timeline dry-run family (event times, one-liners)",
          lines and lines[0]["type"] == "family.created" and all(i["time_source"] == "event" for i in lines),
          f"{dry_pkg}: n={c(tl2).get('total')} types={len(tl2.get('by_type', {}))} e.g. {[i['line'][:60] for i in lines[1:3]]}")

    lp = await cl.call("list_packages", {"task_id": dry_pkg})
    pk = lp.get("content") or []
    check("list_packages", pk and pk[0].get("path", "").endswith("-clean") and isinstance(pk[0].get("files"), list),
          f"{dry_pkg}: {[(p.get('version'), p.get('oracle')) for p in pk]} files={len(pk[0].get('files') or []) if pk else 0}")

    if floats:
        t0 = floats[0]
        tr = await cl.call("get_trial", {"job": t0["job"], "trial": t0["trial"]})
        sc = c(tr).get("score") or {}
        check("get_trial pravah (reward float, lookup without task_id)",
              isinstance(sc.get("reward_float"), float) and sc.get("family_id") == ext_id,
              f"{t0['job']}/{t0['trial']}: reward={sc.get('reward')} float={sc.get('reward_float')} "
              f"threshold={sc.get('pass_threshold')} passed={sc.get('passed')} folder={tr.get('folder')}")
    else:
        check("get_trial pravah", False, "no trial with a reward float to test")

    ar = await cl.call("get_agent_runs", {"task_id": dry_pkg})
    check("get_agent_runs", ar.get("total", 0) >= 1, f"{dry_pkg}: runs={ar.get('total')}")
    if ar.get("items"):
        tx = await cl.call("get_transcript", {"path": ar["items"][0]["path"], "max_chars": 800})
        check("get_transcript", isinstance(tx.get("content"), str) and tx.get("note"), f"total_chars={tx.get('total_chars')}")

    baseline, base_items = await queue_state(cl)
    check("list_queue licence_confirmed shown", base_items and all("licence_confirmed" in i for i in base_items),
          f"queued={len(baseline)}")

    lr = await cl.call("list_research")
    reqs = lr.get("content") if isinstance(lr.get("content"), list) else []
    check("list_research", isinstance(lr.get("content"), list) and lr.get("settings"), f"requests={len(reqs)}")
    decided = None
    if reqs:
        gr = await cl.call("get_research", {"id": reqs[0]["id"]})
        gcr = c(gr)
        chains = gcr.get("proposals", {}).get("chains", [])
        revs = [r for ch in chains for r in ch.get("revisions", [])]
        check("get_research (per-source verdicts, revision chains)",
              isinstance(gcr.get("source_verdicts"), list) and chains and all("revision" in r for r in revs),
              f"verdicts={[v.get('verdict') for v in gcr.get('source_verdicts', [])]} chains="
              f"{[[(r.get('revision'), r.get('status')) for r in ch['revisions']] for ch in chains]}")
        decided = next((r for r in revs if r.get("status") in ("approved", "rejected", "superseded")), None)

    lf = await cl.call("list_findings", {"task_id": ext_id, "limit": 3})
    check("list_findings", c(lf).get("total", 0) > 0, f"{ext_id}: total={c(lf).get('total')} by={lf.get('by_category')}")
    co = await cl.call("costs")
    check("costs", "by_model" in co, f"spent={co.get('spent_usd')}")
    nt = await cl.call("notifications", {"unread": True, "limit": 1000})
    unread = c(nt).get("items", [])
    check("notifications unread", isinstance(unread, list) and nt.get("unread_total") == len(unread),
          f"unread_total={nt.get('unread_total')} by_level={nt.get('by_level')}")
    gi = await cl.call("get_instruction", {"task_id": dry_pkg})
    check("get_instruction (read-only)", gi.get("read_only") is True and gi.get("gate_status") in ("submitted", "waiting", "not_needed"),
          f"{dry_pkg}: status={gi.get('gate_status')}")
    check("get_instruction shows origin", "origin" in gi and "ai_drafted" in gi, f"origin={gi.get('origin')} ai_drafted={gi.get('ai_drafted')}")
    gs = await cl.call("get_stage_settings")
    check("get_stage_settings (rounds and mode)", gs.get("hardening", {}).get("rounds") is not None
          and gs.get("hardening", {}).get("mode") in ("until_target", "always") and len(gs.get("stages") or {}) == 9,
          f"rounds={gs.get('hardening', {}).get('rounds')} mode={gs.get('hardening', {}).get('mode')} v={gs.get('version')}")
    gsi = gs.get("instruction") or {}
    check("get_stage_settings has instruction_mode and the instruction stage", gsi.get("mode") in ("ai_draft", "human")
          and gsi.get("allowed_modes") == ["ai_draft", "human"] and (gsi.get("stage") or {}).get("engine"), str(gsi)[:200])
    lfi = await cl.call("list_files", {"path": "logs", "limit": 5})
    check("list_files", lfi.get("total", 0) > 0, f"logs entries={lfi.get('total')}")
    rf = await cl.call("read_file", {"path": "logs/mcp-audit.jsonl", "max_chars": 300, "tail": True})
    check("read_file", isinstance(rf.get("content"), str) and rf.get("total_chars", 0) > 0, f"total_chars={rf.get('total_chars')}")

    # ------------------------------------------------------------------ controls phase reads (no change)
    ms = await cl.call("micro1_status", {"task_id": "catalogue-r4"})
    check("micro1_status catalogue-r4", ms.get("status") in ("rework_requested", "ready") and ms.get("note"), f"status={ms.get('status')}")
    la = await cl.call("list_agent_runs", {"task_id": dry_pkg})
    check("list_agent_runs", la.get("total", 0) >= 1 and all(i.get("id") for i in la.get("items", [])), f"{dry_pkg}: {la.get('total')}")
    tr_id = next((i["id"] for i in la.get("items", []) if i.get("transcript_path")), None)
    if tr_id:
        at = await cl.call("get_agent_transcript", {"run_id": tr_id, "limit": 5})
        check("get_agent_transcript", isinstance(at.get("content"), list) and at.get("note"), f"{tr_id}: total={at.get('total')}")
    else:
        await cl.call("get_agent_transcript", {"run_id": "x~y"})
        check("get_agent_transcript", False, "no run with a transcript")
    gtd = await cl.call("get_trial_detail", {"job": "nope", "trial": "nope"})
    check("get_trial_detail (unknown trial -> error)", gtd.get("error"), str(gtd.get("error"))[:80])
    lvf = await cl.call("list_version_files", {"task_id": dry_pkg, "version": 1})
    check("list_version_files", lvf.get("total", 0) > 3, f"files={lvf.get('total')}")
    rvf = await cl.call("read_version_file", {"task_id": dry_pkg, "version": 1, "path": "task.toml"})
    check("read_version_file", isinstance(rvf.get("content"), str) and len(rvf.get("sha256") or "") == 64)
    fh = await cl.call("file_history", {"task_id": dry_pkg, "version": 1, "path": "task.toml"})
    check("file_history", isinstance(fh.get("items"), list))
    pdu = await cl.call("package_download_url", {"task_id": dry_pkg, "version": 1, "kind": "clean"})
    check("package_download_url (path only)", str(pdu.get("path", "")).endswith("/download?kind=clean"), pdu.get("path"))
    msr = await cl.call("micro1_set_results", {"task_id": dry_pkg, "attempt": 1,
                                                "results": {"run_verdicts": [{"model": "luna", "run_ref": "1", "verdict": "TRUE_PASS", "rationale": "x"}]}})
    check("micro1_set_results refuses run_verdicts (no API call)", msr.get("ok") is False and msr.get("refused_fields"), msr.get("error"))
    evi = await cl.call("edit_version_file", {"task_id": dry_pkg, "version": 1, "path": "instruction.md", "content": "x",
                                              "base_sha256": "0", "note": "x", "confirm": True})
    check("edit_version_file refuses instruction.md", evi.get("error") and "human" in evi["error"], evi.get("error"))
    for name, args in [("micro1_parse", {"task_id": dry_pkg, "text": "Luna 1/4"}),
                       ("micro1_queue_rework", {"task_id": dry_pkg, "attempt": 1}),
                       ("edit_version_file", {"task_id": dry_pkg, "version": 1, "path": "dev/NOTES.md", "content": "x",
                                              "base_sha256": "0", "note": "dry"}),
                       ("stage_action", {"task_id": dry_pkg, "action": "skip_stage", "stage": "instruction"}),
                       ("override_tier", {"task_id": dry_pkg, "tier": "HARD", "reason": "dry run"}),
                       ("set_task_stage_settings", {"task_id": dry_pkg, "stages": {"qc": {"engine": "claude"}}})]:
        r = await cl.call(name, args)
        check(f"{name} dry run", r.get("dry_run") is True, str(r.get("would") or r.get("error"))[:140])

    # ------------------------------------------------------------------ guarded: dry runs only
    held = next((r["id"] for r in dry_rows if r.get("status") not in ("final", "failed", "dropped")), dry_pkg)
    dry_calls = [
        ("global_resume", {}),
        ("pick_completed_task", {"id": dry_pkg, "picked_by": "MCP smoke"}),
        ("release_completed_task", {"id": dry_pkg, "picked_by": "MCP smoke", "pick_id": "00000000-0000-0000-0000-000000000000"}),
        ("resume_task", {"id": held}),
        ("release_hold", {"task_id": held, "hold": "qc"}),
        ("set_max_active", {"n": 2}),
        ("update_stage_settings", {"hardening_mode": "always", "hardening_rounds": 4}),
        ("submit_research", {"title": "zz mcp dry run", "urls": ["https://example.com/paper"]}),
        ("mark_all_notifications_read", {}),
        ("accept_task", {"id": dry_pkg}),
        ("drop_task", {"id": dry_pkg}),
    ]
    if decided:
        dry_calls.append(("comment_proposal", {"id": decided["id"], "comment": "dry run only"}))
    for name, args in dry_calls:
        r = await cl.call(name, args)
        info = r.get("would") if isinstance(r.get("would"), str) else (r.get("would") or [""])[0] if r.get("would") else r.get("error")
        check(f"{name} dry run", r.get("dry_run") is True, str(info)[:140])
    um = await cl.call("update_stage_settings", {"instruction_mode": "human", "stages": {"instruction": {"timeout_min": 20}}})
    check("update_stage_settings dry run covers instruction_mode and the instruction stage", um.get("dry_run")
          and "instruction_mode" in (um.get("changes") or {}) and "stages.instruction.timeout_min" in (um.get("changes") or {}),
          str(um.get("changes"))[:200])
    us = await cl.call("update_stage_settings", {"stages": {"qc": {"engine": "claude"}}})
    check("update_stage_settings dry run reports invalid config", us.get("dry_run") and us.get("would_be_refused"),
          str(us.get("would_be_refused"))[:140])
    ri = await cl.call("release_hold", {"task_id": held, "hold": "instruction", "confirm": True})
    check("release_hold refuses the instruction hold", ri.get("error") and "human" in ri["error"], ri.get("error", "")[:100])

    # ------------------------------------------------------------------ research decisions: 409 contract, no change
    if decided:
        ap = await cl.call("approve_proposal", {"id": decided["id"]})
        check("approve_proposal on a decided proposal -> 409", ap.get("ok") is False and ap.get("status") == 409, ap.get("error", "")[:100])
        rj = await cl.call("reject_proposal", {"id": decided["id"], "reason": "contract test"})
        check("reject_proposal on a decided proposal -> 409", rj.get("ok") is False and rj.get("status") == 409, rj.get("error", "")[:100])

    # ------------------------------------------------------------------ reversible writes
    qid = None
    stale = [i for i, t in baseline if t == TEST_TITLE]
    for sid in stale:   # leftover from an aborted run
        await cl.call("remove_queue_item", {"id": sid})
    if stale:
        baseline, base_items = await queue_state(cl)
    try:
        add = await cl.call("add_to_queue", {"title": TEST_TITLE, "domain": "test", "target_tier": "EASY",
                                             "brief": "MCP reversible write test; removed immediately."})
        res = add.get("result") or {}
        qid = res.get("id")
        end_pos = res.get("position") or 0
        check("add_to_queue", add.get("ok") and qid and res.get("licence_confirmed") is False
              and end_pos >= len(baseline) + 1,
              f"position={res.get('position')} licence_confirmed={res.get('licence_confirmed')} source={res.get('source')}")
        if qid:
            d1 = await cl.call("set_licence_confirmed", {"queue_id": qid, "confirmed": True})
            check("set_licence_confirmed dry run", d1.get("dry_run") and d1.get("change") is True)
            l1 = await cl.call("set_licence_confirmed", {"queue_id": qid, "confirmed": True, "confirm": True})
            l2 = await cl.call("set_licence_confirmed", {"queue_id": qid, "confirmed": False, "confirm": True})
            check("set_licence_confirmed toggle on/off", (l1.get("result") or {}).get("licence_confirmed") is True
                  and (l2.get("result") or {}).get("licence_confirmed") is False)
            sn = await cl.call("start_now", {"queue_id": qid})
            check("start_now dry run", sn.get("dry_run") is True and sn.get("would_be_refused"), str(sn.get("would_be_refused")))
            mv = await cl.call("move_queue_item", {"id": qid, "position": 1})
            check("move_queue_item", mv.get("ok") and (mv.get("result") or {}).get("position") == 1)
            mv2 = await cl.call("move_queue_item", {"id": qid, "position": 999})
            check("move_queue_item back to the end", mv2.get("ok") and ((mv2.get("result") or {}).get("position") or 0) >= len(baseline) + 1,
                  f"position={(mv2.get('result') or {}).get('position')}")
            rm = await cl.call("remove_queue_item", {"id": qid})
            check("remove_queue_item", rm.get("ok") and (rm.get("result") or {}).get("status") == "removed")
            if rm.get("ok"):
                qid = None
    finally:
        if qid:
            await cl.call("remove_queue_item", {"id": qid})
    after, _ = await queue_state(cl)
    check("real queue unchanged (same items, same order, no zz item)",
          after == baseline and all(t != TEST_TITLE for _, t in after), f"real queued={len(after)}")

    info = [n for n in unread if n.get("level") == "info"]
    if NO_NOTIFY:
        check("mark_notification_read", True, "skipped (--no-notify)")
    elif info:
        target = info[-1]  # the oldest unread info-level one
        mk = await cl.call("mark_notification_read", {"id": target["id"]})
        await asyncio.sleep(1.5)
        nt2 = await cl.call("notifications", {"unread": True, "limit": 1000})
        still = [n["id"] for n in c(nt2).get("items", [])]
        check("mark_notification_read (one info-level)", mk.get("ok") and target["id"] not in still
              and nt2.get("unread_total") == len(unread) - 1,
              f"{target.get('kind')} unread {len(unread)} -> {nt2.get('unread_total')}")
    else:
        check("mark_notification_read", True, "skipped: no unread info-level notification")

    fam = dry_pkg
    g0 = await cl.call("get_task", {"id": fam, "max_trials": 0, "max_findings": 0})
    before = c(g0).get("author") or {}
    restore = {"name": before.get("name", ""), "email": before.get("email", ""), "realm_task_id": before.get("task_id", "")}
    try:
        sa = await cl.call("set_author", {"task_id": fam, "name": "zz mcp test", "email": "zz@example.com", "realm_task_id": "12345"})
        await asyncio.sleep(1.5)
        g1 = await cl.call("get_task", {"id": fam, "max_trials": 0, "max_findings": 0})
        a1 = c(g1).get("author") or {}
        check("set_author", sa.get("ok") and a1 == {"name": "zz mcp test", "email": "zz@example.com", "task_id": "12345"},
              f"{fam}: {a1}")
    finally:
        rs = await cl.call("set_author", {"task_id": fam, **restore})
        await asyncio.sleep(1.5)
        g2 = await cl.call("get_task", {"id": fam, "max_trials": 0, "max_findings": 0})
        a2 = c(g2).get("author") or {}
        check("set_author restored", rs.get("ok") and a2 == before, f"{a2}")

    # ------------------------------------------------------------------ end state
    # limitfb tools: reads, and dry runs of the two guarded toggles (they must change nothing)
    cls = await cl.call("claude_limit_status")
    check("claude_limit_status", isinstance(cls.get("limited"), bool) and "config" in cls, f"limited={cls.get('limited')}")
    qis = await cl.call("queue_intake_status")
    check("queue_intake_status", isinstance(qis.get("paused"), bool), f"paused={qis.get('paused')}")
    hs = await cl.call("health_status")
    check("health_status", "cost_today_usd" in hs or "error" not in hs, str(list(hs))[:200])
    d1 = await cl.call("set_claude_limit", {"limited": not cls.get("limited"), "reason": "mcp test dry run"})
    d2 = await cl.call("set_queue_intake", {"paused": not qis.get("paused"), "reason": "mcp test dry run"})
    cls2 = await cl.call("claude_limit_status")
    qis2 = await cl.call("queue_intake_status")
    check("set_claude_limit / set_queue_intake without confirm are dry runs and change nothing",
          d1.get("dry_run") and d2.get("dry_run") and cls2.get("limited") == cls.get("limited") and qis2.get("paused") == qis.get("paused"))

    # lessons build: reads, and dry runs of approve/reject that must change nothing
    ll = await cl.call("list_lessons", {"status": "all", "limit": 5})
    check("list_lessons", isinstance(ll.get("counts"), dict) and "content" in ll, str(ll.get("counts"))[:200])
    lr = await cl.call("lesson_repeats", {"limit": 5})
    check("lesson_repeats", "count" in lr, str(lr)[:160])
    tc = await cl.call("tier_calibration")
    check("tier_calibration", isinstance(tc.get("summary"), dict), str(tc.get("summary"))[:200])
    hc = await cl.call("hard_candidates", {"task_id": "phase-record-audit-before-re-phasing-4cc6e31a"})
    check("hard_candidates", "content" in hc or "error" in hc, str(hc)[:160])
    bad_id = await cl.call("approve_lesson", {"id": "not-a-lesson"})
    check("approve_lesson refuses a malformed id", "error" in bad_id and not bad_id.get("dry_run"), str(bad_id)[:120])
    items = ll.get("content") or []
    target = next((x for x in items if x.get("status") == "proposed"), items[0] if items else None)
    if target:
        before = (await cl.call("list_lessons", {"status": "all", "limit": 500})).get("counts")
        d3 = await cl.call("approve_lesson", {"id": target["id"]})
        d4 = await cl.call("reject_lesson", {"id": target["id"], "reason": "mcp test dry run"})
        after = (await cl.call("list_lessons", {"status": "all", "limit": 500})).get("counts")
        check("approve_lesson / reject_lesson without confirm are dry runs and change nothing",
              d3.get("dry_run") and d4.get("dry_run") and before == after, f"{target['id']}: {before} -> {after}")
    else:
        d3 = await cl.call("approve_lesson", {"id": "L-000000"})
        d4 = await cl.call("reject_lesson", {"id": "L-000000"})
        check("approve_lesson / reject_lesson dry runs (no lesson yet)", d3.get("dry_run") and d4.get("dry_run"), "")

    fp = await cl.call("finalize_package", {"task_id": "phase-record-audit-before-re-phasing-4cc6e31a"})
    check("finalize_package without confirm is a dry run", fp.get("dry_run") is True, str(fp)[:200])

    # desk: a read, and dry runs that must change nothing (approving is a record only, and still guarded)
    ld = await cl.call("list_desk", {"status": "all", "limit": 5})
    check("list_desk", isinstance(ld.get("counts"), dict) and "content" in ld, str(ld.get("counts"))[:200])
    bad_desk = await cl.call("resolve_desk_item", {"id": "not-an-id", "status": "done"})
    check("resolve_desk_item refuses a malformed id", "error" in bad_desk and not bad_desk.get("dry_run"), str(bad_desk)[:120])
    derived = await cl.call("resolve_desk_item", {"id": "hold:no-such-task:error", "status": "done"})
    check("resolve_desk_item refuses derived items", "error" in derived and not derived.get("dry_run"), str(derived)[:120])
    stored = next((x for x in (ld.get("content") or []) if not x.get("derived")), None)
    if stored:
        before = (await cl.call("list_desk", {"status": "all", "limit": 500})).get("counts")
        d5 = await cl.call("resolve_desk_item", {"id": stored["id"], "status": "dismissed"})
        after = (await cl.call("list_desk", {"status": "all", "limit": 500})).get("counts")
        check("resolve_desk_item without confirm is a dry run and changes nothing",
              d5.get("dry_run") and before == after, f"{stored['id']}: {before} -> {after}")
    else:
        d5 = await cl.call("resolve_desk_item", {"id": "00000000-0000-4000-8000-000000000000", "status": "done"})
        check("resolve_desk_item dry run (no stored item yet)", "error" in d5 or d5.get("dry_run"), str(d5)[:160])

    o2 = await cl.call("overview")
    check("global pause unchanged by this test", o2.get("global_paused") == paused0,
          f"before={paused0} after={o2.get('global_paused')} (this test never pauses or resumes)")
    check("every read tool called", READ_TOOLS <= called, f"missing={sorted(READ_TOOLS - called)}")
    check("every guarded tool dry-run", GUARDED <= called, f"missing={sorted(GUARDED - called)}")
    not_called = sorted((WRITE | GUARDED) - called)
    print(f"write tools not called on purpose (irreversible or spending): {not_called}")


async def main() -> int:
    if len(TOKEN) < 32:
        print("FAIL MCP_TOKEN missing from ~/.config/evals/pipeline.env")
        return 1
    t0 = time.monotonic()
    try:
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                instr = init.instructions or ""
                check("initialize", init.serverInfo.name == "pipeline" and "get_timeline" in instr and "Guarded" in instr,
                      f"server={init.serverInfo.name} instructions={len(instr)} chars")
                await run(Client(s))
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        check("no exception", False, f"{type(e).__name__}: {e}"[:300])
    bad = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed in {time.monotonic() - t0:.0f} s"
          + (f"; FAILED: {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
