#!/usr/bin/env python3
"""Builds ~/evals/reference from the curated cards (CARDS_DIR, written by hand) and the task folders they describe.

  cd ~/pipeline/worker && .venv/bin/python ../bin/build_reflib.py <cards_dir>

Packages are copied with pipeline_worker.reflib.copy_package (no caches, author fields and task_id blanked, files over the
size cap replaced by POINTER.md); negative examples get only instruction.md and task.toml; external material gets cards only
(plus two Pravah instructions and our approach write-ups with a "reference only" banner). Re-running rebuilds the library
(cards and packages are replaced; entries approved from the pipeline are kept).
"""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, "/home/coder/pipeline/worker")
from pipeline_worker import reflib  # noqa: E402

H = Path("/home/coder")
LIB = reflib.REFLIB
READY = H / "evals/tasks/ready/2026-11-28_v1"
ITER = H / "evals/tasks/archive/iterations"
PRAVAH = H / "evals/research/external/pravah-samples"
PACKAGES = {
    "good/catalogue-r4": H / "evals/tasks/active/catalogue-r4",
    "good/flyby": READY / "medium__phys-flyby-astrometry-recovery",
    "good/tomography": READY / "medium__tomography",
    "good/worldmodel": READY / "medium__battery-world-model",
    "good/delayed": READY / "easy__delayed-outcomes",
    "good/receipts": READY / "easy__receipts",
    "superseded/catalogue-recovery-r3": READY / "easy__catalogue-recovery",
}
BRIEFS = {
    "too-easy/ranker": ITER / "ml-legacy-ranker-parity-l1-v1",
    "too-easy/isolation": ITER / "sw-isolation-level-audit-l1-v1",
    "too-easy/aiserve": ITER / "aiserve-replay-stable-decode-l1",
    "too-easy/gauges": H / "runs/tasks/engineering__dual-range-gauges",
}
BANNER = ("> **REFERENCE ONLY - NEVER COPY.** External material (another vendor's task, or our review of one). Learn the kind of\n"
          "> problem; never copy its questions, data, cases, verifiers or wording.\n\n")


def main(cards: Path):
    LIB.mkdir(parents=True, exist_ok=True)
    keep = {e["path"] for e in reflib.list_library()["entries"] if str(e.get("source") or "").startswith("pipeline family")}
    for cat in ("good", "superseded", "too-easy", "external"):
        for d in sorted((LIB / cat).glob("*")) if (LIB / cat).exists() else []:
            if str(d) not in keep and d.is_dir():
                shutil.rmtree(d)
    shutil.copytree(cards, LIB, dirs_exist_ok=True)
    report = {}
    for rel, src in PACKAGES.items():
        report[rel] = reflib.copy_package(src, LIB / rel / "task")
        if (LIB / rel / "task" / "SCORES.json").exists():
            shutil.copy(LIB / rel / "task" / "SCORES.json", LIB / rel / "SCORES.json")
    for rel, src in BRIEFS.items():
        reflib.copy_brief(src, LIB / rel)
    for slug in ("fault-hunt-s7", "fault-identification-b-dense-day1"):
        dst = LIB / "external/pravah" / slug / "instruction.md"
        dst.write_text(BANNER + (PRAVAH / slug / "instruction.md").read_text(errors="replace"))
    for f in sorted((H / "evals/approaches").glob("*.md")):
        (LIB / "external/approaches" / f.name).write_text(BANNER + f.read_text(errors="replace"))
    for p in [LIB, *LIB.rglob("*")]:
        p.chmod(0o755 if p.is_dir() else (0o755 if p.stat().st_mode & 0o100 else 0o644))
    total = sum(p.stat().st_size for p in LIB.rglob("*") if p.is_file())
    for rel, r in report.items():
        print(f"{rel:40s} {r['files']:5d} files {r['bytes'] / 1e6:7.1f} MB  pointers: {r['pointers'] or '-'}")
    print(f"library: {LIB}  {sum(1 for _ in LIB.rglob('CARD.md'))} cards  {total / 1e6:.1f} MB")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
