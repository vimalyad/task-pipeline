#!/usr/bin/env python3
"""Tier replay: recompute the tier of every stored ladder and compare it with the tier the workflow recorded. Read only.

Run from ~/pipeline/worker:  .venv/bin/python ../bin/tier_replay.py [--java] [--json OUT] [--export FIXTURE]

Sources: every tier.decided event (one per ladder decision, reruns included) and every versions row with a tier
(its counts column). The rules are a line-for-line port of TaskFamilyWorkflowImpl.computeTier.
  --java     also run every ladder through the real computeTier in api/target/pipeline-api.jar
  --json     write the full report there
  --export   write the ladders (jobs and snapshots stripped) as a test fixture
A ladder computeTier cannot decide (a stage the rules need was never run) is counted as "undecidable": the workflow
keeps the recorded tier in that case, so it is listed but is not a disagreement.
Exit 0 only when no decidable ladder disagrees.
"""
import argparse
import json
import math
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, "/home/coder/pipeline/worker")

ROOT = Path("/home/coder/pipeline")
JAR = ROOT / "api" / "target" / "pipeline-api.jar"
JAVA = Path("/opt/pipeline-tools/jdk/bin/java")
INT_MAX, INT_MIN = 2**31 - 1, -(2**31)


def num(o) -> int:
    """TaskFamilyWorkflowImpl.num: Number.intValue(), else (int) Double.parseDouble(text), else 0."""
    if o is None or isinstance(o, bool):
        return 0
    if isinstance(o, int):
        return o
    try:
        d = float(o)
    except (TypeError, ValueError):
        return 0
    if math.isnan(d):
        return 0
    if math.isinf(d):
        return INT_MAX if d > 0 else INT_MIN
    return max(INT_MIN, min(INT_MAX, int(d)))


def compute_tier(lad: dict) -> str | None:
    """TaskFamilyWorkflowImpl.computeTier: None when a stage the rules need is missing."""
    l = lad.get("luna") if isinstance(lad.get("luna"), dict) else None
    h = lad.get("haiku") if isinstance(lad.get("haiku"), dict) else None
    if l is None or h is None:
        return None
    L, H = num(l.get("passes")), num(h.get("passes"))
    if num(h.get("blocked")) >= 2:
        return "NONE_BLOCKED"
    if not (L <= 3 and H <= 3 and L + H <= 5):
        return "NONE_TOO_EASY"
    s = lad.get("sol") if isinstance(lad.get("sol"), dict) else None
    if s is None:
        return None
    S = num(s.get("passes"))
    total = L + H + S
    if S > 6:
        return "EASY"
    if S > 4:
        return "NONE_ZERO_PASS" if total == 0 else "MEDIUM"
    o = lad.get("opus") if isinstance(lad.get("opus"), dict) else None
    if o is None:
        return None
    O = num(o.get("passes"))
    total += O
    if num(o.get("blocked")) >= 2:
        return "NONE_BLOCKED"
    if total == 0:
        return "NONE_ZERO_PASS"
    return "HARD" if O <= 2 else "MEDIUM"


def strip(lad: dict) -> dict:
    """The ladder without job names and snapshots (they never affect the tier)."""
    out = {}
    for k, v in lad.items():
        if k in ("jobs", "snapshots"):
            continue
        out[k] = {kk: vv for kk, vv in v.items() if kk != "jobs"} if isinstance(v, dict) else v
    return out


def load_ladders() -> list[dict]:
    import psycopg
    from pipeline_worker.config import pg_dsn

    rows = []
    with psycopg.connect(pg_dsn()) as conn:
        conn.read_only = True
        cur = conn.cursor()
        cur.execute("""select e.id::text, e.family_id, e.version, e.ts, e.payload, coalesce(f.legacy, false), coalesce(f.dryrun, false)
                       from events e left join families f on f.id = e.family_id
                       where e.type = 'tier.decided' order by e.ts""")
        for eid, fid, ver, ts, payload, legacy, dry in cur.fetchall():
            rows.append({"source": "event", "id": eid, "family_id": fid, "version": ver, "ts": ts.isoformat(),
                         "group": group(fid, legacy, dry), "recorded": payload.get("tier"), "ladder": strip(payload)})
        cur.execute("""select v.family_id, v.version, v.created_at, v.tier, v.counts, coalesce(f.legacy, false), coalesce(f.dryrun, false)
                       from versions v left join families f on f.id = v.family_id
                       where v.tier is not null order by v.family_id, v.version""")
        for fid, ver, ts, tier, counts, legacy, dry in cur.fetchall():
            rows.append({"source": "version", "id": f"{fid}/v{ver}", "family_id": fid, "version": ver,
                         "ts": ts.isoformat() if ts else None, "group": group(fid, legacy, dry),
                         "recorded": tier, "ladder": strip(counts or {})})
    return rows


def group(fid: str, legacy: bool, dry: bool) -> str:
    if legacy:
        return "legacy"
    if dry or (fid or "").startswith("dryrun-"):
        return "dryrun"
    return "real"


JAVA_ORACLE = """
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.*;
import java.util.*;

public class TierOracle {
    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        ObjectMapper om = new ObjectMapper();
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null; ) {
            Map<String, Object> lad = om.readValue(line, Map.class);
            System.out.println(String.valueOf(pipeline.workflow.TaskFamilyWorkflowImpl.computeTier(lad)));
        }
    }
}
"""


def java_tiers(ladders: list[dict]) -> list[str | None]:
    """Feeds each ladder through computeTier in the built API jar (read only; no Spring context, no Temporal)."""
    with tempfile.TemporaryDirectory(prefix="tier-replay-") as tmp:
        t = Path(tmp)
        with zipfile.ZipFile(JAR) as z:
            for n in z.namelist():
                if n.startswith(("BOOT-INF/classes/pipeline/", "BOOT-INF/lib/")) and not n.endswith("/"):
                    z.extract(n, t)
        (t / "TierOracle.java").write_text(JAVA_ORACLE)
        cp = f"{t}/BOOT-INF/classes:{t}/BOOT-INF/lib/*"
        stdin = "".join(json.dumps(l) + "\n" for l in ladders)
        r = subprocess.run([str(JAVA), "-cp", cp, str(t / "TierOracle.java")], input=stdin, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise RuntimeError("java oracle failed: " + r.stderr[-800:])
        out = r.stdout.splitlines()
        if len(out) != len(ladders):
            raise RuntimeError(f"java oracle returned {len(out)} lines for {len(ladders)} ladders")
        return [None if x == "null" else x for x in out]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--java", action="store_true", help="cross-check every ladder against computeTier in the API jar")
    ap.add_argument("--json", type=Path, help="write the full report here")
    ap.add_argument("--export", type=Path, help="write the ladders as a test fixture")
    a = ap.parse_args()

    rows = load_ladders()
    jt = java_tiers([r["ladder"] for r in rows]) if a.java else None
    summary: dict[str, dict] = {}
    disagree, undecidable = [], []
    for i, r in enumerate(rows):
        r["python"] = compute_tier(r["ladder"])
        if jt is not None:
            r["java"] = jt[i]
        port_ok = jt is None or r["java"] == r["python"]
        if r["python"] is None and port_ok:
            r["result"] = "undecidable"
            undecidable.append(r)
        elif r["python"] == r["recorded"] and port_ok:
            r["result"] = "agree"
        else:
            r["result"] = "disagree"
            disagree.append(r)
        s = summary.setdefault(f"{r['source']}/{r['group']}", {"ladders": 0, "agree": 0, "undecidable": 0, "disagree": 0})
        s["ladders"] += 1
        s[r["result"]] += 1

    total = len(rows)
    decidable = total - len(undecidable)
    agree = decidable - len(disagree)
    print(f"{'source/group':<18} {'ladders':>7} {'agree':>6} {'undecidable':>11} {'disagree':>8}")
    for k in sorted(summary):
        v = summary[k]
        print(f"{k:<18} {v['ladders']:>7} {v['agree']:>6} {v['undecidable']:>11} {v['disagree']:>8}")
    pct = 100.0 * agree / decidable if decidable else 0.0
    print(f"decidable: {agree}/{decidable} agree ({pct:.1f}%); undecidable (recorded tier kept): {len(undecidable)}"
          + ("; python port == java computeTier on every row" if a.java and all(r.get("java") == r["python"] for r in rows) else ""))
    for m in undecidable:
        print(f"UNDECIDABLE {m['source']} {m['family_id']}/v{m['version']} recorded={m['recorded']} stages={sorted(k for k, v in m['ladder'].items() if isinstance(v, dict))}")
    for m in disagree:
        print(f"DISAGREE {m['source']} {m['id']} v{m['version']} recorded={m['recorded']} python={m['python']}"
              + (f" java={m.get('java')}" if a.java else "") + f" ladder={json.dumps(m['ladder'])[:300]}")

    if a.json:
        a.json.parent.mkdir(parents=True, exist_ok=True)
        a.json.write_text(json.dumps({"total": total, "decidable": decidable, "agree": agree, "undecidable": len(undecidable),
                                      "disagree": len(disagree), "java_checked": a.java, "summary": summary, "ladders": rows},
                                     indent=1, default=str))
    if a.export:
        a.export.parent.mkdir(parents=True, exist_ok=True)
        keep = ("source", "id", "family_id", "version", "group", "recorded", "ladder")
        a.export.write_text(json.dumps([{k: r[k] for k in keep} for r in rows], indent=1, default=str) + "\n")
    return 0 if decidable and not disagree else 1


if __name__ == "__main__":
    sys.exit(main())
