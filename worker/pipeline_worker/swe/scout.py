"""merged-PR discovery scout for the swe_multimodal pipeline (build-order step 5).

Finds candidate *merged* GitHub PRs that could become swe_multimodal tasks and ranks them by
fitness, so the approach queue can be fed with BYO candidates when the seeded-idea queue is dry.
gh-CLI only (authenticated), so: targeted `gh search prs` + per-PR enrichment via `gh pr view`.

Ranking bakes in the v5 lessons (see docs/swe-qc-gates.md):
  * **media-essential**: the bug must manifest visually (render/colour/layout/plot/lexer/...). This
    is both the pipeline requirement and the edge -- text-only SWE-bench scrapers skip these.
  * **outside the SWE-bench canon**: the big scraped repos are where collisions live; down-rank them.
  * **small merged fix with tests touched**: the SWE-bench shape, easiest to vendor and verify.
  * **ledger dedup**: never propose a PR already built (swe_dedup) -- one PR -> one task.

All GitHub access goes through an injectable ``runner`` so this is testable without the network.
This module only *reads and ranks*; it proposes, it does not build or claim.
"""
import json
import subprocess
from pathlib import Path

from . import dedup as swe_dedup

# The heavily-scraped SWE-bench / SWE-bench-multimodal repos — collision-prone, down-rank hard.
CANON = {
    "django/django", "scikit-learn/scikit-learn", "matplotlib/matplotlib", "sympy/sympy",
    "pallets/flask", "psf/requests", "pytest-dev/pytest", "sphinx-doc/sphinx", "pydata/xarray",
    "astropy/astropy", "pylint-dev/pylint", "mwaskom/seaborn", "pandas-dev/pandas",
    "scrapy/scrapy", "pyvista/pyvista", "marshmallow-code/marshmallow",
}

# Keywords suggesting a bug with visual output (media is naturally essential).
VISUAL_KEYWORDS = (
    "render", "colour", "color", "highlight", "syntax", "lexer", "token", "draw", "plot",
    "chart", "image", "svg", "canvas", "pixel", "layout", "css", "style", "font", "theme",
    "diagram", "display", "visual", "screenshot", "graph", "icon", "paint", "shadow", "gradient",
)


def _run(cmd, runner, timeout_s=120):
    if runner is not None:
        return runner(cmd)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)


def search_prs(query: str, *, limit: int = 40, runner=None) -> list[dict]:
    """`gh search prs --merged`. Returns raw candidate dicts (number,title,url,repository,...)."""
    cmd = ["gh", "search", "prs", "--merged", "--limit", str(limit),
           "--json", "number,title,url,repository", query]
    try:
        proc = _run(cmd, runner)
    except FileNotFoundError:
        return []
    out = getattr(proc, "stdout", "") or ""
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def enrich_pr(url: str, *, runner=None) -> dict:
    """`gh pr view <url>` for files/body/diff size. Returns {} on failure."""
    cmd = ["gh", "pr", "view", url, "--json", "files,additions,deletions,body,title,url"]
    try:
        proc = _run(cmd, runner)
    except FileNotFoundError:
        return {}
    try:
        return json.loads(getattr(proc, "stdout", "") or "")
    except json.JSONDecodeError:
        return {}


def _repo_full_name(cand: dict) -> str:
    repo = cand.get("repository") or {}
    if isinstance(repo, dict):
        return (repo.get("nameWithOwner") or repo.get("name") or "").lower()
    return str(repo).lower()


def score_candidate(cand: dict, detail: dict | None = None, *, ledger_path: Path | None = None) -> dict:
    """Score a candidate 0..100 for swe_multimodal fitness. Returns {score, reasons, blocked, ...}.
    ``blocked`` is True when the PR is already in the ledger (never propose it)."""
    detail = detail or {}
    reasons: list[str] = []
    score = 0

    text = f"{cand.get('title','')} {detail.get('title','')} {detail.get('body','')}".lower()
    hits = sorted({k for k in VISUAL_KEYWORDS if k in text})
    if hits:
        score += min(40, 10 * len(hits))
        reasons.append(f"visual/media keywords: {', '.join(hits[:6])}")
    else:
        reasons.append("no visual keywords (media may not be essential — likely a poor swe_multimodal fit)")

    repo = _repo_full_name(cand)
    if repo in CANON:
        score -= 40
        reasons.append(f"{repo} is in the SWE-bench canon (collision-prone) — down-ranked")
    elif repo:
        score += 10
        reasons.append(f"{repo} is outside the obvious canon")

    files = detail.get("files") or []
    if files:
        paths = [f.get("path", "") for f in files if isinstance(f, dict)]
        touches_tests = any(("test" in p.lower()) for p in paths)
        if touches_tests:
            score += 20
            reasons.append("PR touches tests (SWE-bench shape)")
        else:
            reasons.append("PR touches no test files — F2P/P2P must be authored from scratch")
        churn = (detail.get("additions", 0) or 0) + (detail.get("deletions", 0) or 0)
        if 0 < churn <= 150:
            score += 20
            reasons.append(f"small fix ({churn} lines changed)")
        elif churn > 600:
            score -= 15
            reasons.append(f"large fix ({churn} lines) — harder to vendor/verify")

    # Ledger dedup — a hard block, not a score penalty.
    pr_id = swe_dedup.pr_identity(cand.get("url", "")) or swe_dedup.pr_identity(detail.get("url", ""))
    blocked = False
    if pr_id and pr_id in swe_dedup.load_ledger(ledger_path):
        blocked = True
        reasons.append(f"ALREADY BUILT ({pr_id}) — skip")

    return {"pr_id": pr_id, "url": cand.get("url") or detail.get("url"),
            "title": cand.get("title") or detail.get("title"),
            "repo": repo, "score": max(0, min(100, score)), "reasons": reasons, "blocked": blocked}


def discover(query: str, *, limit: int = 40, enrich: bool = True, ledger_path: Path | None = None,
             runner=None, min_score: int = 30) -> list[dict]:
    """Search, (optionally) enrich, score, drop ledger-blocked and low-score, and rank high-first.

    ``enrich`` makes one `gh pr view` per candidate (slower, better scores); off = title/repo only.
    """
    scored = []
    for cand in search_prs(query, limit=limit, runner=runner):
        detail = enrich_pr(cand.get("url", ""), runner=runner) if (enrich and cand.get("url")) else {}
        s = score_candidate(cand, detail, ledger_path=ledger_path)
        if s["blocked"] or s["score"] < min_score:
            continue
        scored.append(s)
    scored.sort(key=lambda s: s["score"], reverse=True)
    return scored
