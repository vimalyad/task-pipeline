"""End-to-end test of the pipeline MCP server with the official MCP Python client. Never prints the token.

usage: .venv/bin/python test_client.py <base-url>      (e.g. https://x.trycloudflare.com)
"""
import asyncio
import json
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from pipeline_mcp.api import load_env_file
import os

load_env_file()
TOKEN = os.environ["MCP_TOKEN"]
URL = sys.argv[1].rstrip("/") + "/mcp"


def j(res):
    txt = "".join(c.text for c in res.content if getattr(c, "type", "") == "text")
    try:
        return json.loads(txt)
    except ValueError:
        return {"_raw": txt[:300]}


async def main():
    results = []

    def check(name, cond, info=""):
        results.append((name, bool(cond)))
        print(f"{'PASS' if cond else 'FAIL'} {name} {info}")

    async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            check("initialize", init.serverInfo.name == "pipeline", f"server={init.serverInfo.name} instructions={len(init.instructions or '')} chars")
            tools = (await s.list_tools()).tools
            names = {t.name for t in tools}
            check("list_tools", len(tools) >= 37, f"{len(tools)} tools")
            forbidden = [n for n in names if "instruction" in n and n != "get_instruction" or "verdict" in n]
            check("no instruction/verdict writers", not forbidden, str(forbidden))

            o = j(await s.call_tool("overview", {}))
            check("overview", o.get("global_paused") is True and "budget" in o and "content" in o,
                  f"paused={o.get('global_paused')} queued={o.get('queued')} spent={o.get('budget', {}).get('spent_usd')}")
            lt = j(await s.call_tool("list_tasks", {"filter": "legacy", "limit": 5}))
            items = lt.get("content", {}).get("items", [])
            check("list_tasks", len(items) > 0, f"legacy total={lt.get('content', {}).get('total')}")
            gt = j(await s.call_tool("get_task", {"id": "legacy-gauges"}))
            c = gt.get("content", {})
            check("get_task legacy-gauges", c.get("family", {}).get("id") == "legacy-gauges" and "ladder" in c and gt.get("note"),
                  f"drafts={len(c.get('drafts', []))} ladder_versions={list(c.get('ladder', {}))} findings={c.get('findings', {}).get('total')} chars={len(json.dumps(gt))}")
            lq = j(await s.call_tool("list_queue", {}))
            n_q = lq.get("content", {}).get("total")
            check("list_queue", isinstance(n_q, int), f"queued={n_q} max_active={lq.get('max_active')}")
            lr = j(await s.call_tool("list_research", {}))
            check("list_research", isinstance(lr.get("content"), list), f"requests={len(lr.get('content') or [])}")
            co = j(await s.call_tool("costs", {}))
            check("costs", "by_model" in co, f"spent={co.get('spent_usd')}")
            rf = j(await s.call_tool("read_file", {"path": "logs/backfill.log", "max_chars": 500, "tail": True}))
            check("read_file log", rf.get("note") and isinstance(rf.get("content"), str) and rf.get("total_chars", 0) > 0,
                  f"total_chars={rf.get('total_chars')} truncated={rf.get('truncated')}")
            ar = j(await s.call_tool("get_agent_runs", {"task_id": "selftest"}))
            check("get_agent_runs", ar.get("total", 0) >= 1, f"runs={ar.get('total')}")
            if ar.get("items"):
                tr = j(await s.call_tool("get_transcript", {"path": ar["items"][0]["path"], "max_chars": 800}))
                check("get_transcript", isinstance(tr.get("content"), str), f"total_chars={tr.get('total_chars')}")
            gtr = j(await s.call_tool("get_trial", {"job": "selftest-v1-oracle-1", "trial": "catalogue-r3__cyFEmGD", "max_chars": 1500}))
            check("get_trial", "grade" in gtr.get("content", {}), f"grade_files={list(gtr.get('content', {}).get('grade', {}))}")
            nt = j(await s.call_tool("notifications", {"unread": True}))
            check("notifications (404 ok)", "content" in nt or nt.get("status") == 404, f"status={nt.get('status', 200)}")
            gr = j(await s.call_tool("global_resume", {}))
            check("global_resume dry run", gr.get("dry_run") is True, f"would_start_next={[x.get('title') for x in gr.get('would_start_next', [])]}")
            dt = j(await s.call_tool("drop_task", {"id": "legacy-gauges"}))
            check("drop_task dry run", dt.get("dry_run") is True)

            # One reversible write: add a test queue item, then remove it.
            add = j(await s.call_tool("add_to_queue", {"title": "zz mcp test", "domain": "test", "brief": "MCP reversible write test; removed immediately.", "target_tier": "EASY"}))
            qid = (add.get("result") or {}).get("id")
            check("add_to_queue", add.get("ok") and qid, f"position={(add.get('result') or {}).get('position')} source={(add.get('result') or {}).get('source')}")
            if qid:
                rm = j(await s.call_tool("remove_queue_item", {"id": qid}))
                check("remove_queue_item", rm.get("ok"), f"status={(rm.get('result') or {}).get('status')}")
            lq2 = j(await s.call_tool("list_queue", {}))
            titles = [i.get("title") for i in lq2.get("content", {}).get("items", [])]
            check("queue unchanged", lq2.get("content", {}).get("total") == n_q and "zz mcp test" not in titles,
                  f"queued={lq2.get('content', {}).get('total')}")
            o2 = j(await s.call_tool("overview", {}))
            check("still globally paused", o2.get("global_paused") is True)
    bad = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed", "FAILED: " + ", ".join(bad) if bad else "")


asyncio.run(main())
