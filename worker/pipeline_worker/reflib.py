"""Reference library (~/evals/reference): curated past tasks that the pipeline's agents read (read only, in their sandbox).

Layout: INDEX.md, then <category>/<slug>/CARD.md (+ task/ package for good examples, instruction.md and task.toml for too-easy
ones), categories good | superseded | too-easy | failed | external. Every CARD.md starts with a front-matter block
(--- key: value ... ---): id, title, category, tier, domain, status, data_sourcing_step, source.

Proposed cards: when a family finishes (family.final) or gets a Micro1 outcome (micro1.outcome), the API runs
`draft` here and records the result as a pending card (event reference.drafted). A human approves it into the library
(POST /api/reference/{id}/approve, which runs `approve`) or rejects it. Pending drafts live in data/reference/pending/,
never in the library, so agents never see an unapproved card.

CLI for the API (JSON on stdin, one JSON line on stdout):  python -m pipeline_worker.reflib
  {"op": "draft", "family_id": ..., "trigger": "final"|"micro1", "attempt": n?, "outcome": "..."?}
  {"op": "approve", "card_id": ..., "actor": "...", "note": "..."}
  {"op": "reject", "card_id": ..., "actor": "...", "reason": "..."}
  {"op": "list"}
"""
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time
from pathlib import Path

from .config import DATA, REFLIB, TASKS

PENDING = DATA / "reference" / "pending"
DRYRUN_LIB = DATA / "dryrun" / "reference-library"   # dry-run families' cards approve here, never into the real library
CATEGORIES = ["good", "superseded", "too-easy", "failed", "external"]
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules", ".git",
                                ".ipynb_checkpoints", ".DS_Store", ".pipeline")
IDENTITY_KEYS = re.compile(r'(?m)^(\s*(?:author_name|author_email|task_id|email)\s*=\s*)"[^"]*"')
AUTHORS_NAME = re.compile(r'(?ms)(\[\[task\.authors\]\].*?^\s*name\s*=\s*)"[^"]*"')
MB = 1024 * 1024


# ------------------------------------------------------------------------------------------------ packages
def scrub_toml(path: Path):
    """Library copies carry no author identity or Realm task id (the CARD records the id as a fact)."""
    if not path.is_file():
        return
    t = path.read_text(errors="replace")
    t2 = AUTHORS_NAME.sub(r'\1""', IDENTITY_KEYS.sub(r'\1""', t))
    if t2 != t:
        path.write_text("# reference copy: author fields and task_id blanked (see CARD.md)\n" + t2)


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _pointer(p: Path, src_root: Path, dst_root: Path, why: str):
    rel = p.relative_to(dst_root)
    size, sha = p.stat().st_size, _sha(p)
    p.unlink()
    p.with_name(p.name + ".POINTER.md").write_text(
        f"# Not copied: {rel}\n\n{why}\n\n- original: `{src_root / rel}`\n- size: {size} bytes\n- sha256: `{sha}`\n"
        "- rebuild it with the generator in dev/ (see dev/NOTES.md) or copy it from the original path.\n")


def copy_package(src: Path, dst: Path, max_file_mb: float = 16.0, max_total_mb: float = 48.0) -> dict:
    """Copy a task package for the library: no caches, no symlinks out, author fields scrubbed, files over max_file_mb
    replaced by a POINTER.md (path, size, sha256), and the largest remaining files pointed out until the copy fits max_total_mb."""
    src = Path(src).resolve()
    if dst.exists():
        shutil.rmtree(dst)
    def ignore(d, names):
        # caches, and every symlink (a link could pull in a huge or private tree; the library holds plain files only)
        return set(IGNORE(d, names)) | {n for n in names if os.path.islink(os.path.join(d, n))}

    shutil.copytree(src, dst, ignore=ignore, symlinks=False)
    pointed = []
    files = [p for p in dst.rglob("*") if p.is_file()]
    for p in files:
        if p.stat().st_size > max_file_mb * MB:
            _pointer(p, src, dst, f"larger than {max_file_mb:g} MB (library size cap)")
            pointed.append(str(p.relative_to(dst)))
    files = sorted((p for p in dst.rglob("*") if p.is_file()), key=lambda p: -p.stat().st_size)
    total = sum(p.stat().st_size for p in files)
    keep_names = re.compile(r"(?i)\.(py|sh|md|toml|txt|json|cfg|ini|yaml|yml|proto|dss|csv)$")
    for p in files:
        if total <= max_total_mb * MB:
            break
        if p.stat().st_size < 256 * 1024 or (keep_names.search(p.name) and p.stat().st_size < MB):
            continue
        sz = p.stat().st_size
        _pointer(p, src, dst, f"left out so the reference copy stays under {max_total_mb:g} MB")
        pointed.append(str(p.relative_to(dst)))
        total -= sz
    scrub_toml(dst / "task.toml")
    for p in [dst, *dst.rglob("*")]:
        try:
            os.chmod(p, (0o755 if p.is_dir() else 0o644) | (0o111 if p.is_file() and os.access(p, os.X_OK) else 0))
        except Exception:
            pass
    return {"files": sum(1 for p in dst.rglob("*") if p.is_file()), "bytes": sum(p.stat().st_size for p in dst.rglob("*") if p.is_file()),
            "pointers": pointed}


def copy_brief(src: Path, dst: Path):
    """Negative examples: only instruction.md and task.toml."""
    dst.mkdir(parents=True, exist_ok=True)
    for n in ("instruction.md", "task.toml"):
        if (Path(src) / n).is_file():
            shutil.copy(Path(src) / n, dst / n)
    scrub_toml(dst / "task.toml")


# ------------------------------------------------------------------------------------------------ cards
def front_matter(card: Path) -> dict:
    meta = {}
    try:
        lines = card.read_text(errors="replace").splitlines()
    except Exception:
        return meta
    if lines and lines[0].strip() == "---":
        for line in lines[1:60]:
            if line.strip() == "---":
                break
            k, _, v = line.partition(":")
            if k.strip():
                meta[k.strip()] = v.strip()
    return meta


def list_library(root: Path = REFLIB) -> dict:
    out = []
    for cat in CATEGORIES:
        for card in sorted((root / cat).glob("*/CARD.md")) + sorted((root / cat).glob("*/*/CARD.md")):
            m = front_matter(card)
            out.append({"id": m.get("id") or card.parent.name, "title": m.get("title"), "category": m.get("category") or cat,
                        "tier": m.get("tier"), "domain": m.get("domain"), "status": m.get("status"),
                        "data_sourcing_step": m.get("data_sourcing_step"), "source": m.get("source"),
                        "path": str(card.parent), "card": str(card), "has_package": (card.parent / "task").is_dir(),
                        "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(card.stat().st_mtime))})
    return {"root": str(root), "index": str(root / "INDEX.md"), "entries": out, "count": len(out)}


def _q(sql, *args):
    from . import db
    return db._q(sql, *args)


def _category(tier: str | None) -> str:
    t = str(tier or "").upper()
    if t in ("EASY", "MEDIUM", "HARD"):
        return "good"
    if "TOO_EASY" in t:
        return "too-easy"
    return "failed"


def _counts_line(c: dict | None) -> str:
    if not c:
        return "not laddered"
    parts = []
    for m in ("luna", "haiku", "sol", "opus"):
        x = c.get(m)
        if isinstance(x, dict):
            n = int(x.get("passes", 0)) + int(x.get("fails", 0)) + int(x.get("blocked", 0) or 0)
            parts.append(f"{m.capitalize()} {x.get('passes', 0)}/{n}")
    return ", ".join(parts) or "no model stages"


def _section(text: str, title_re: str) -> str:
    m = re.search(rf"(?ims)^#+\s*{title_re}\s*$(.*?)(?=^#+\s|\Z)", text or "")
    return m.group(1).strip() if m else ""


def draft(family_id: str, trigger: str = "final", attempt=None, outcome: str | None = None) -> dict:
    """A factual card for a finished family, from the pipeline DB and its files. Never calls a model."""
    from . import qc
    fam = _q("""select name, domain, status, tier, best_version, final::text, approach::text, dryrun, tier_override::text
                from families where id=%s""", family_id)
    if not fam:
        return {"error": f"no family {family_id}"}
    name, domain, status, tier, best, final, approach, dryrun, override = fam[0]
    approach = json.loads(approach or "{}")
    override = json.loads(override) if override else None
    cid = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{family_id}--{trigger}" + (f"-a{attempt}" if attempt else ""))
    folder = PENDING / cid
    if (folder / "meta.json").exists():
        meta = json.loads((folder / "meta.json").read_text())
        meta["existing"] = True
        return meta
    versions = _q("select version, tier, counts::text, path, mode from versions where family_id=%s order by version", family_id)
    qcs = _q("""select version, phase, recommendation, report::text from qc_reviews where family_id=%s order by ts""", family_id)
    subs = _q("""select attempt, realm_task_id, version, outcome, results::text from micro1_submissions where family_id=%s
                 order by attempt""", family_id)
    points = _q("""select attempt, source, status, text from micro1_review_points where family_id=%s order by ts""", family_id)
    finds = _q("""select category, count(*) from findings where family_id=%s group by 1 order by 2 desc""", family_id)
    eff_tier = (override or {}).get("tier") or tier
    best_path = next((Path(p) for v, _, _, p, _ in versions if v == best and p), None) or (TASKS / family_id / f"v{best}")
    spec = (TASKS / family_id / "spec.md")
    spec_text = spec.read_text(errors="replace") if spec.is_file() else ""
    ds = qc.datasource_check(best_path) if best_path.is_dir() else {"step": None, "verdict": "n/a", "evidence": "no package"}
    cat = _category(eff_tier)
    title = name or family_id
    L = ["---", f"id: {family_id}", f"title: {title}", f"category: {cat}", f"tier: {eff_tier or 'NONE'}", f"domain: {domain or ''}",
         "status: pending (drafted by the pipeline; a human approves it into the library)", f"data_sourcing_step: {ds.get('step')}",
         f"source: pipeline family {family_id} ({trigger})", f"dryrun: {str(bool(dryrun)).lower()}", "---", "",
         f"# {title}", "", "Drafted automatically from the pipeline's records (no model wrote this). Edit before approving if needed.", "",
         "## Facts", f"- Family: `{family_id}` ({status}); best version v{best}; tier {tier}"
         + (f" (human override: {override.get('tier')}, {override.get('reason')})" if override else ""),
         f"- Domain: {domain or '-'}; target tier {approach.get('target_tier', 'HARD')}; approach source {approach.get('source') or '-'}",
         f"- Package of the best version: `{best_path}`", "", "## Tier results per version"]
    for v, t, c, p, mode in versions:
        c = json.loads(c) if c else None
        L.append(f"- v{v} ({mode or '-'}): {t or 'not laddered'} - {_counts_line(c)}")
    L += ["", "## Why it landed there", f"- Tier rule result: {tier}. Ladder of the best version: "
          + _counts_line(next((json.loads(c) for v, _, c, _, _ in versions if v == best and c), None)) + ".",
          "- (Add the reviewer's reading of the trials here: which route passed, where failing attempts broke.)", "",
          "## QC findings"]
    if not qcs:
        L.append("- No QC review recorded.")
    for v, phase, rec, rep in qcs[-4:]:
        r = json.loads(rep or "{}")
        L.append(f"- v{v} {phase}: {rec}")
        for fx in (r.get("required_fixes") or [])[:6]:
            L.append(f"  - [{fx.get('area')}] {str(fx.get('fix'))[:300]}")
    L += ["", "## Micro1 feedback"]
    if not subs:
        L.append("- Not submitted to Realm (no Micro1 record in the pipeline).")
    for a, rid, v, oc, res in subs:
        res = json.loads(res or "{}")
        rq = res.get("qc") or {}
        L.append(f"- Attempt {a} (Realm task {rid}, v{v}): outcome {oc or 'none yet'}; oracle {res.get('oracle')}; "
                 f"realism {((rq.get('realism') or {}).get('tier'))}; scope {((rq.get('scope') or {}).get('verdict'))}")
        for f in ((rq.get("realism") or {}).get("findings") or [])[:6]:
            L.append(f"  - realism finding: {str(f)[:300]}")
    for a, src, st, text in points[:12]:
        L.append(f"  - point (attempt {a}, {src}, {st}): {str(text)[:300]}")
    if outcome:
        L.append(f"- Outcome that triggered this draft: {outcome}")
    L += ["", "## What made it hard", (_section(spec_text, r"(why it is hard|difficulty|what makes it hard)[^\n]*")[:1500]
                                       or "- (From the specification and task.toml difficulty_explanation; fill in.)"),
          "", "## What to avoid", "- (Failure patterns this family showed: fill in from the QC findings and the trials.)",
          f"- Findings by category: {', '.join(f'{c} {n}' for c, n in finds[:12]) or 'none'}", "",
          "## Data source and licence", (_section(spec_text, r"data sourcing")[:1500] or "- (See dev/NOTES.md of the package.)"),
          f"- Data sourcing step recorded in dev/NOTES.md: {ds.get('step')} (native check: {ds.get('verdict')}; {ds.get('evidence')})", ""]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "CARD.md").write_text("\n".join(L) + "\n")
    meta = {"card_id": cid, "family_id": family_id, "trigger": trigger, "attempt": attempt, "outcome": outcome, "category": cat,
            "tier": eff_tier, "title": title, "slug": re.sub(r"[^a-z0-9._-]+", "-", family_id.lower()), "path": str(folder / "CARD.md"),
            "package": str(best_path), "dryrun": bool(dryrun), "data_sourcing_step": ds.get("step"),
            "card_md": "\n".join(L)[:60000]}
    (folder / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


INDEX_BEGIN, INDEX_END = "<!-- BEGIN pipeline-approved (managed by POST /api/reference/{id}/approve) -->", "<!-- END pipeline-approved -->"


def _update_index(root: Path = REFLIB):
    idx = root / "INDEX.md"
    text = idx.read_text() if idx.exists() else "# Reference library\n"
    rows = []
    for e in list_library(root)["entries"]:
        if str(e.get("source") or "").startswith("pipeline family"):
            rows.append(f"| [{e['id']}]({Path(e['card']).relative_to(root).as_posix()}) | {e.get('category')} | {e.get('tier')} | "
                        f"{e.get('domain') or ''} | {e.get('data_sourcing_step')} |")
    block = INDEX_BEGIN + "\n| Entry | Category | Tier | Domain | Data step |\n|---|---|---|---|---|\n" + "\n".join(rows) + "\n" + INDEX_END
    if INDEX_BEGIN in text and INDEX_END in text:
        text = text[:text.index(INDEX_BEGIN)] + block + text[text.index(INDEX_END) + len(INDEX_END):]
    else:
        text = text.rstrip() + "\n\n## Approved from the pipeline\n" + block + "\n"
    idx.write_text(text)


def approve(card_id: str, actor: str = "", note: str = "") -> dict:
    folder = PENDING / card_id
    if not (folder / "meta.json").exists():
        return {"error": f"no pending card {card_id}"}
    meta = json.loads((folder / "meta.json").read_text())
    root = DRYRUN_LIB if meta.get("dryrun") else REFLIB
    dest = root / meta["category"] / meta["slug"]
    dest.mkdir(parents=True, exist_ok=True)
    if (dest / "CARD.md").exists():
        shutil.copy(dest / "CARD.md", dest / f"CARD-{time.strftime('%Y%m%dT%H%M%S')}.md")
    card = (folder / "CARD.md").read_text()
    card = card.replace("status: pending (drafted by the pipeline; a human approves it into the library)",
                        f"status: approved {time.strftime('%Y-%m-%d')}" + (f" by {actor}" if actor else ""))
    if note:
        card = card.rstrip() + f"\n\n## Approval note\n{note}\n"
    (dest / "CARD.md").write_text(card)
    pkg = Path(meta.get("package") or "")
    copied = None
    if pkg.is_dir():
        if meta["category"] == "good":
            copied = copy_package(pkg, dest / "task")
        else:
            copy_brief(pkg, dest)
    _update_index(root)
    meta.update({"approved": True, "library_path": str(dest), "copied": copied})
    (folder / "meta.json").write_text(json.dumps(meta, indent=1))
    return {"card_id": card_id, "library_path": str(dest), "copied": copied}


def reject(card_id: str, actor: str = "", reason: str = "") -> dict:
    folder = PENDING / card_id
    if not (folder / "meta.json").exists():
        return {"error": f"no pending card {card_id}"}
    meta = json.loads((folder / "meta.json").read_text())
    meta.update({"rejected": True, "reason": reason, "actor": actor})
    (folder / "meta.json").write_text(json.dumps(meta, indent=1))
    return {"card_id": card_id, "rejected": True}


def main() -> int:
    try:
        inp = json.loads(sys.stdin.read() or "{}")
        op = inp.get("op")
        if op == "draft":
            out = draft(str(inp["family_id"]), str(inp.get("trigger") or "final"), inp.get("attempt"), inp.get("outcome"))
        elif op == "approve":
            out = approve(str(inp["card_id"]), str(inp.get("actor") or ""), str(inp.get("note") or ""))
        elif op == "reject":
            out = reject(str(inp["card_id"]), str(inp.get("actor") or ""), str(inp.get("reason") or ""))
        elif op == "list":
            out = list_library()
        else:
            out = {"error": f"unknown op {op!r}"}
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
