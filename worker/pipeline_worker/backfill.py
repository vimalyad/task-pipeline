"""One-off import of the work done before the pipeline existed (2026-11-27/28).

Archives every job folder and task folder write-once under data/store/legacy/, then emits events so the
dashboard shows the legacy families, versions, runs, trials, tiers and the agents' reports as findings.
Safe to re-run: archives are skipped if present and the import is guarded by a marker file.
"""
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from .config import HOME, STORE
from .events import emit
from .harbor_runs import classify_trial

RUNS = HOME / "runs"
LEG = STORE / "legacy"
MARK = LEG / ".imported"

ORIG = {"software__receipts": ("receipts", 1), "statistics__delayed-outcomes": ("delayed", 1),
        "engineering__particle-tomography": ("tomography", 1), "software__catalogue-recovery": ("catalogue", 1),
        "ml__filtration-world-model": ("worldmodel", 1), "engineering__dual-range-gauges": ("gauges", 1)}
NEW = {"phys-flyby-astrometry-recovery": "flyby", "ml-legacy-ranker-parity": "ranker", "sw-isolation-level-audit": "isolation",
       "aiserve-replay-stable-decode": "aiserve", "agent-resume-orphan-ledger": "agent-resume",
       "aieval-concurrent-trace-verdict": "aieval-trace"}
NAMES = {"receipts": ("Receipts / replicated index recovery", "software"), "delayed": ("Delayed outcomes (SBA loans)", "statistics"),
         "tomography": ("Multi-view particle tomography", "engineering"), "catalogue": ("Catalogue recovery (library journals)", "software"),
         "worldmodel": ("Battery world model (was filtration)", "ml"), "gauges": ("Dual-range gauges", "engineering"),
         "flyby": ("NEO flyby astrometry recovery", "physics"), "ranker": ("Legacy ranker parity", "ml"),
         "isolation": ("Isolation-level audit", "software"), "aiserve": ("Replay-stable decode (LLM serving)", "ai systems"),
         "agent-resume": ("Agent resume orphan ledger", "agentic ai"), "aieval-trace": ("Concurrent trace verdict (AI eval)", "ai evaluation")}
FINAL = {  # tier and counts from the scored current versions (see ~/submittable_2026-11-28_v1/README.md)
    "flyby": (1, "MEDIUM", {"luna": [1, 4], "haiku": [3, 4], "sol": [0, 8], "opus": [4, 4]}),
    "tomography": (2, "MEDIUM", {"luna": [2, 4], "haiku": [0, 4], "sol": [2, 8], "opus": [4, 4]}),
    "worldmodel": (2, "MEDIUM", {"luna": [0, 4], "haiku": [1, 4], "sol": [1, 8], "opus": [3, 3]}),
    "catalogue": (3, "EASY", {"luna": [0, 4], "haiku": [3, 4], "sol": [7, 8]}),
    "delayed": (2, "EASY", {"luna": [1, 4], "haiku": [3, 4], "sol": [8, 8]}),
    "receipts": (2, "EASY", {"luna": [1, 4], "haiku": [3, 4], "sol": [8, 8]}),
    "ranker": (1, "NONE_TOO_EASY", {"luna": [4, 4], "haiku": [4, 4]}),
    "isolation": (1, "NONE_TOO_EASY", {"luna": [2, 4], "haiku": [4, 4]}),
    "aiserve": (1, "NONE_TOO_EASY", {"luna": [3, 4], "haiku": [4, 4]}),
    "gauges": (1, "NONE_TOO_EASY", {"luna": [4, 4], "haiku": [4, 4]}),
}


def fid(short: str) -> str:
    return f"legacy-{short}"


def map_task(task: str, folder: bool = False):
    """Task name -> (family short name, version). Run trials use the folder name at run time, so an "-l1" task
    is always v1 there; as a folder, an "-l1" with an "-l1-v1" backup beside it holds a partial revision (v2)."""
    if task in ORIG:
        return ORIG[task]
    m = re.match(r"^(.*?)-r(\d+)$", task)
    if m and m.group(1) in {v[0] for v in ORIG.values()}:
        return m.group(1), int(m.group(2))
    m = re.match(r"^(.*?)-l(\d+)(-v1)?$", task)
    if m and m.group(1) in NEW:
        if folder and not m.group(3) and (RUNS / "new-tasks" / f"{task}-v1").exists():
            return NEW[m.group(1)], 2
        return NEW[m.group(1)], 1
    return None


def model_of(job: str) -> str:
    m = re.search(r"(?:^|-)(oracle|luna|haiku|sol|opus)(?:-|\d|$)", job)
    return m.group(1) if m else "unknown"


def archive(src: Path, dst: Path) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        subprocess.run(["tar", "-C", str(src.parent), "-czf", str(dst), src.name], check=False)
    h = hashlib.sha256()
    with dst.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return {"archive": str(dst), "sha256": h.hexdigest()}


def main():
    if MARK.exists() and "--force" not in sys.argv:
        print("already imported; pass --force to emit events again")
        return
    LEG.mkdir(parents=True, exist_ok=True)
    # 1. whole collections, write-once
    for src, name in [(HOME / "tasks", "original-task-collection"), (HOME / "submittable_2026-11-28_v1", "submittable_2026-11-28_v1"),
                      (RUNS / "tasks", "runs-tasks-patched-copies")]:
        if src.exists():
            a = archive(src, LEG / f"{name}.tar.gz")
            emit("legacy.archived", None, None, source=str(src), **a)
            print("archived", src)
    # 2. families
    for short, (name, domain) in NAMES.items():
        emit("family.created", fid(short), None, name=name, domain=domain, legacy=True, start_paused=False,
             brief=f"Imported from the work done on 2026-11-27/28 before the pipeline existed.")
    # 3. task versions: every folder is archived; the primary ones become versions
    versions = []
    for base in [RUNS / "tasks", RUNS / "new-tasks"]:
        for d in sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []:
            a = archive(d, LEG / "folders" / base.name / f"{d.name}.tar.gz")
            emit("legacy.archived", None, None, source=str(d), **a)
            mv = map_task(d.name, folder=True)
            if not mv:
                continue
            short, v = mv
            emit("version.created", fid(short), v, mode="legacy", path=str(d), summary=f"legacy folder {d.name}", parent=None)
            versions.append((short, v, a))
    scored_versions = set()
    # 4. runs and trials from every job folder
    groups = {"jobs": RUNS / "jobs", "superseded": RUNS / "superseded", "invalid-env": RUNS / "invalid-env", "failed-setup": RUNS / "failed-setup"}
    n_runs = 0
    for group, gdir in groups.items():
        if not gdir.exists():
            continue
        for job in sorted(p for p in gdir.iterdir() if p.is_dir()):
            a = archive(job, LEG / "jobs" / group / f"{job.name}.tar.gz")
            key = model_of(job.name)
            by_task = defaultdict(list)
            for t in sorted(p for p in job.iterdir() if p.is_dir() and "__" in p.name):
                tr = classify_trial(t, key)
                tr["job"] = job.name
                by_task[t.name.rsplit("__", 1)[0]].append(tr)
            for task, trials in by_task.items():
                mv = map_task(task)
                short, v = mv if mv else ("unmapped", 0)
                scored = [x for x in trials if x["status"] == "scored"]
                emit("run.finished", fid(short), v, model=key, jobs=[job.name], legacy_group=group, counted=group == "jobs",
                     task=task, archive=a["archive"], sha256=a["sha256"],
                     passes=sum(x["reward"] == 1 for x in scored), fails=sum(x["reward"] == 0 for x in scored),
                     unscored=sum(x["status"] in ("error", "unscored", "running") for x in trials),
                     blocked=sum(x["blocked"] for x in trials), cancelled=0, early_stopped=False,
                     snapshots=sorted({s for x in trials for s in x["snapshots"]}), trials=trials)
                for x in trials:
                    if x["blocked"]:
                        cat = "provider-block"
                    elif x["status"] == "error":
                        cat = "infrastructure-error"
                    elif x["reward"] == 1:
                        cat = "solved"
                    elif x["reward"] == 0:
                        cat = "unanalysed"
                    else:
                        cat = "other"
                    emit("finding.created", fid(short), v, source="legacy-import", category=cat,
                         summary=f"{key} attempt in {job.name} ({group}): reward {x['reward']}, status {x['status']}",
                         evidence={**{k: x.get(k) for k in ("job", "trial", "reward", "status", "gates", "error", "duration_s", "blocked")},
                                   "log_path": str(job / x["trial"] / "agent"), "group": group})
                n_runs += 1
                if group == "jobs" and key == "oracle" and any(x["reward"] == 1 for x in trials):
                    scored_versions.add((short, v))
    for short, v, a in versions:
        ok = (short, v) in scored_versions
        emit("version.validated", fid(short), v, ok=ok,
             problems=[] if ok else ["no passing oracle run recorded for this folder (legacy import)"], table=None, **a)
    # 5. agents' written reports as findings
    rep = LEG / "legacy-reports-2026-11-28.json"
    if rep.exists():
        for r in json.loads(rep.read_text()):
            res = r.get("result")
            text = ""
            if isinstance(res, dict):
                for k in ("summary", "instructions", "failure_analysis", "how_models_solved_or_failed", "notes", "redesign", "spec"):
                    if res.get(k):
                        text = str(res[k])
                        break
            emit("finding.created", fid(r["family"]) if r.get("family") else None, None, source="legacy-agent-report",
                 category=f"report:{r.get('kind')}", summary=(text or json.dumps(res))[:480],
                 evidence={"workflow": r.get("workflow"), "label": r.get("label"), "report": res})
    # 6. tiers and final state
    for short, (v, tier, counts) in FINAL.items():
        c = {m: {"passes": p, "fails": n - p} for m, (p, n) in counts.items()}
        emit("tier.decided", fid(short), v, tier=tier, **c)
        emit("family.final", fid(short), v, status="final", best_version=v, best_tier=tier, reason="imported", ladders={f"v{v}": c})
    for short in ("agent-resume", "aieval-trace"):
        emit("family.final", fid(short), None, status="failed", best_version=0, best_tier="NONE",
             reason="builder stopped by the Fable usage limit before the task was finished")
    MARK.write_text("done\n")
    print("imported", n_runs, "runs")


if __name__ == "__main__":
    main()
