"""Ranking the platform's seeded ideas for a person to claim (`pipeline helix ideas`).

An idea's JSON (from the Helix ideas page) and the public PR's metadata are both untrusted data: they are parsed for
fields and never executed. Each idea gets a 0-100 score with the reason for every point, so the person can disagree
with a rule and see exactly what it did.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from .github import GitHub, RateLimited, parse_pr_url
from .patches import guess_language, is_test_path

PERMISSIVE = {"MIT", "MIT-0", "APACHE-2.0", "BSD-2-CLAUSE", "BSD-3-CLAUSE", "0BSD", "BSD-0-CLAUSE", "ISC", "UNLICENSE",
              "CC0-1.0", "ZLIB", "BSL-1.0", "POSTGRESQL", "PSF-2.0", "PYTHON-2.0"}
COPYLEFT_OR_RESTRICTED = ("GPL", "LGPL", "AGPL", "MPL", "EPL", "CDDL", "SSPL", "BUSL", "ELASTIC", "CC-BY-SA", "CC-BY-NC",
                          "EUPL", "OSL")
# the template's tests/log_parsers.py has a parser for these runners
PARSERS = {"pytest": "parse_log_pytest", "jest": "parse_log_jest", "vitest": "parse_log_vitest",
           "go test": "parse_log_gotest", "cargo": "parse_log_cargo", "junit": "parse_log_junit",
           "dotnet": "parse_log_csharp", "googletest": "parse_log_googletest", "tap": "parse_log_bash",
           "mocha": "parse_log_js", "karma": "parse_log_karma", "phpunit": "parse_log_phpunit",
           "rspec": "parse_log_rspec_transformed_json", "dart": "parse_log_dart_v3"}
BROWSER_RUNNERS = {"playwright", "cypress", "webdriverio", "puppeteer"}
EASY_MEDIA = re.compile(r"\b(render(s|ed|ing)?|chart|plot|graph|legend|axis|axes|tick|pdf|svg|png|image|highlight(ing)?|"
                        r"colou?r(ed|s)?|font|glyph|typeset|syntax|lexer|terminal|tui|ansi|diagram|map|tile|canvas|"
                        r"label|export|print|preview|thumbnail|markdown|latex|math)\b", re.I)
SERVICE_HINTS = re.compile(r"\b(cluster|kubernetes|k8s|database|postgres|mysql|redis|kafka|oauth|login|sso|"
                           r"webhook|server|backend|api key|cloud|aws|gcp|azure|docker|container|agent|deployment)\b",
                           re.I)
DEV_SERVER_HINTS = re.compile(r"\b(hydration|ssr|dev server|devtools|console|hot reload|hmr|vite|webpack|"
                              r"service worker|extension)\b", re.I)
BROWSER_REPOS = re.compile(r"(playwright|puppeteer|selenium|webdriver|cypress)", re.I)
INTERACTION_HINTS = re.compile(r"\b(drag|hover|scroll|click|focus|keyboard|tab|escape|press|typing|resize|"
                               r"animation|touch|swipe|select(ion|ing)?|open(s|ing)?|clos(e|es|ing))\b", re.I)


@dataclass
class Idea:
    file: str
    slug: str
    title: str
    owner: str = ""
    repo: str = ""
    pr: int = 0
    pr_url: str = ""
    issue_url: str = ""
    media: list[str] = field(default_factory=list)
    hard_seed: bool = False
    generated_media: bool = False
    screen_with: str = ""          # e.g. "2/4"
    screen_without: str = ""       # e.g. "0/2"
    root_cause: str = ""


@dataclass
class Score:
    slug: str
    title: str
    score: int
    eligible: bool
    pr_url: str
    language: str = ""
    runner: str = ""
    log_parser: str = ""
    license: str = ""
    repo_size_mb: float | None = None
    media_kind: str = ""
    screening: str = ""
    reasons: list[str] = field(default_factory=list)


def _media_from_description(text: str) -> list[str]:
    m = re.search(r"^Media:\s*(.+?)\.\s*(The archive|$)", text, re.M)
    if not m:
        return []
    return [x.strip() for x in m.group(1).split(",") if x.strip()]


def load_idea(path: Path) -> Idea:
    d = json.loads(Path(path).read_text())
    title = str(d.get("title") or "")
    desc = str(d.get("description") or "")
    idea = Idea(file=Path(path).name, slug=title.split(":")[0].strip(), title=title)
    for link in (d.get("brief") or {}).get("reference_links") or []:
        url = str(link.get("url") or "")
        if link.get("label") == "Reference fix":
            idea.pr_url = url
            parsed = parse_pr_url(url)
            if parsed:
                idea.owner, idea.repo, idea.pr = parsed
        elif link.get("label") == "Issue":
            idea.issue_url = url
    low = title.lower()
    idea.hard_seed = "hard seed" in low
    idea.generated_media = "generated media" in low
    idea.media = _media_from_description(desc)
    m = re.search(r"passed (\d)/4 valid runs with media and (\d)/2 without media", desc)
    if m:
        idea.screen_with, idea.screen_without = f"{m.group(1)}/4", f"{m.group(2)}/2"
    elif re.search(r"failed all 4 runs with media|Opus 0/4", desc + title):
        idea.screen_with = "0/4"
    m = re.search(r"^Root cause:\s*(.+)$", desc, re.M)
    if m:
        idea.root_cause = m.group(1).strip()[:400]
    return idea


def detect_runner(language: str, test_paths: list[str], package_json: str | None) -> str:
    names = " ".join(test_paths)
    if language == "python" or any(p.endswith(".py") for p in test_paths):
        return "pytest"
    if language == "rust" or any(p.endswith(".rs") for p in test_paths):
        return "cargo"
    if language == "go" or any(p.endswith("_test.go") for p in test_paths):
        return "go test"
    if language in ("java", "kotlin"):
        return "junit"
    if language == "csharp":
        return "dotnet"
    if language in ("typescript", "javascript"):
        deps = ""
        if package_json:
            try:
                pj = json.loads(package_json)
                deps = " ".join(list((pj.get("devDependencies") or {}).keys()) + list((pj.get("dependencies") or {}).keys())
                                + list((pj.get("scripts") or {}).values()))
            except (ValueError, AttributeError):
                deps = package_json
        for runner in ("vitest", "jest", "karma", "mocha"):
            if re.search(rf"\b{runner}\b", deps):
                return runner
        for runner in BROWSER_RUNNERS:
            if re.search(rf"\b{runner}\b", deps) or runner in names:
                return runner
        return "unknown-js"
    return ""


def license_class(spdx: str) -> str:
    s = (spdx or "").upper()
    if s in PERMISSIVE:
        return "permissive"
    if any(s.startswith(c) for c in COPYLEFT_OR_RESTRICTED):
        return "restricted"
    return "unknown"


def media_kind(idea: Idea) -> str:
    exts = {PurePosixPath(m).suffix.lower() for m in idea.media}
    text = idea.title + " " + idea.root_cause
    if exts & {".mp4", ".webm", ".gif", ".mov"}:
        return "video"
    if ".pdf" in exts:
        return "rendered"
    if EASY_MEDIA.search(idea.title) and not INTERACTION_HINTS.search(idea.title):
        return "rendered"
    if INTERACTION_HINTS.search(text):
        return "interaction-screenshot"
    return "screenshot"


def score_idea(idea: Idea, gh: GitHub) -> Score:
    sc = Score(slug=idea.slug, title=idea.title, score=0, eligible=False, pr_url=idea.pr_url)
    r = sc.reasons
    if not idea.pr:
        r.append("excluded: no public fix PR linked (the reference fix is not a github.com pull request)")
        return sc
    try:
        pr = gh.pull(idea.owner, idea.repo, idea.pr)
        files = gh.pull_files(idea.owner, idea.repo, idea.pr) if pr else None
    except RateLimited as e:
        r.append(f"unscored: {e}")
        return sc
    if not pr:
        r.append("unscored: PR metadata not cached and not fetched")
        return sc
    if not pr.get("merged"):
        r.append("excluded: the fix PR is not merged")
        return sc
    paths = [f.get("filename", "") for f in files or []]
    tests = [p for p in paths if is_test_path(p)]
    base_repo = (pr.get("base") or {}).get("repo") or {}
    sc.language = (guess_language([p for p in paths if p not in tests]) or str(base_repo.get("language") or "")).lower()
    spdx = str(((base_repo.get("license") or {}) or {}).get("spdx_id") or "")
    sc.license = spdx
    size_kb = base_repo.get("size")
    sc.repo_size_mb = round(size_kb / 1024, 1) if isinstance(size_kb, int) else None
    pkg = None
    if sc.language in ("typescript", "javascript"):
        try:
            pkg = gh.file_at(idea.owner, idea.repo, "package.json", (pr.get("base") or {}).get("sha", ""))
        except RateLimited:
            pkg = None
    sc.runner = detect_runner(sc.language, tests, pkg)
    if BROWSER_REPOS.search(idea.repo):
        sc.runner = f"{sc.runner}+browser"
        r.append(f"note: {idea.owner}/{idea.repo} is a browser-automation project; its tests drive real browsers")
    sc.log_parser = PARSERS.get(sc.runner, "")
    sc.media_kind = media_kind(idea)
    sc.screening = f"{idea.screen_with or '?'} with media" + (f", {idea.screen_without} without" if idea.screen_without else "")
    points = 0

    lic = license_class(spdx)
    if lic == "permissive":
        points += 15
        r.append(f"+15 permissive licence ({spdx})")
    elif lic == "unknown":
        points += 5
        r.append(f"+5 licence not identified by GitHub ({spdx or 'none'}); read the LICENSE file before claiming")
    else:
        r.append(f"+0 licence {spdx} is not permissive: Helix redistributes the repo, so this idea is not eligible")

    if tests:
        points += 15
        r.append(f"+15 the PR changes {len(tests)} test file(s)")
    else:
        r.append("+0 the PR changes no test file; hidden tests must be written from scratch")

    if sc.runner.endswith("+browser"):
        points += 3
        r.append(f"+3 tests drive real browsers ({sc.runner}); slow and fragile on 1 CPU")
    elif sc.log_parser and sc.runner not in BROWSER_RUNNERS:
        points += 15
        r.append(f"+15 runner {sc.runner} has a template parser ({sc.log_parser})")
    elif sc.runner in BROWSER_RUNNERS:
        points += 3
        r.append(f"+3 tests look browser-driven ({sc.runner}); slow and fragile on 1 CPU")
    else:
        points += 5
        r.append(f"+5 runner not identified ({sc.runner or 'none'})")

    mb = sc.repo_size_mb
    heavy_js = sc.language in ("typescript", "javascript")
    if mb is None:
        points += 6
        r.append("+6 repo size unknown")
    else:
        size_pts = 20 if mb < 20 else 15 if mb < 80 else 9 if mb < 250 else 4 if mb < 600 else 0
        if heavy_js and size_pts > 4:
            size_pts -= 5
            r.append("-5 JS/TS install and test time on 1 CPU / 12 GB")
        points += size_pts
        r.append(f"+{size_pts} repo is {mb} MB on GitHub (history included)")

    kind = sc.media_kind
    media_pts = {"rendered": 20, "screenshot": 12, "interaction-screenshot": 8, "video": 5}[kind]
    if SERVICE_HINTS.search(idea.title + " " + idea.slug):
        media_pts = max(0, media_pts - 6)
        r.append("-6 the app seems to need running services to reproduce")
    elif DEV_SERVER_HINTS.search(idea.title + " " + idea.root_cause):
        media_pts = max(0, media_pts - 6)
        r.append("-6 reproducing needs a dev server and a browser console")
    points += media_pts
    r.append(f"+{media_pts} media is {kind} ({', '.join(idea.media) or 'names unknown'})")

    if idea.screen_with in ("1/4", "2/4") and idea.screen_without in ("0/2", ""):
        points += 15
        r.append(f"+15 screening already in band (Opus {idea.screen_with} with media, {idea.screen_without or '?'} without)")
    elif idea.screen_with == "0/4":
        points += 6
        r.append("+6 hard seed (Opus 0/4): needs bringing into band, e.g. recaptured media")
    elif idea.screen_with in ("3/4", "4/4") or (idea.screen_without and idea.screen_without != "0/2"):
        points += 2
        r.append(f"+2 screening out of band (Opus {idea.screen_with} with media, {idea.screen_without} without)")
    else:
        points += 8
        r.append("+8 screening result not stated")
    if idea.generated_media:
        r.append("note: seeded media was agent-generated; we capture our own either way")

    sc.score = points
    sc.eligible = lic != "restricted"
    return sc


def rank(ideas_dir: Path, gh: GitHub) -> list[Score]:
    scores = [score_idea(load_idea(p), gh) for p in sorted(Path(ideas_dir).glob("*.json"))]
    scores.sort(key=lambda s: (not s.eligible, -s.score, s.repo_size_mb if s.repo_size_mb is not None else 1e9, s.slug))
    return scores


def _mark(s: Score, marks: dict | None) -> dict | None:
    """The pick mark on an idea (swe.picks keys ideas by their fix PR, else by slug)."""
    if not marks:
        return None
    from .dedup import pr_identity
    return marks.get(pr_identity(s.pr_url or "") or "") or marks.get(f"idea:{s.slug}")


def table(scores: list[Score], limit: int | None = None, marks: dict | None = None) -> str:
    """Markdown table; ``marks`` (swe.picks marks by key) adds who picked each idea and since when."""
    rows = ["| # | Score | Idea | Lang / runner | Licence | Size MB | Media | Screening | Picked |",
            "|---|---|---|---|---|---|---|---|---|"]
    for i, s in enumerate(scores[:limit] if limit else scores, 1):
        flag = "" if s.eligible else " (not eligible)"
        m = _mark(s, marks)
        picked = f"PICKED by {m.get('picked_by')} since {m.get('picked_at')}" if m else ""
        rows.append(f"| {i} | {s.score}{flag} | [{s.slug}]({s.pr_url}) {s.title.split(':', 1)[-1].strip()[:70]} | "
                    f"{s.language or '?'} / {s.runner or '?'} | {s.license or '?'} | "
                    f"{'' if s.repo_size_mb is None else s.repo_size_mb} | {s.media_kind} | {s.screening} | {picked} |")
    return "\n".join(rows) + "\n"


def to_json(scores: list[Score], marks: dict | None = None) -> list[dict]:
    out = []
    for s in scores:
        m = _mark(s, marks)
        out.append({**asdict(s), "picked": ({k: m.get(k) for k in ("key", "picked_by", "picked_at", "source")}
                                            if m else None)})
    return out
