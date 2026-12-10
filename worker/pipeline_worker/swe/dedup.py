"""Pre-build duplicate gate for the swe_multimodal pipeline (build-order step 2).

Lesson from the first shipped task (v5): the Helix Duplicate check keys on **upstream
PR/issue identity**, not wording -- it flagged a same-PR collision with *0 of 151 word
sequences shared*. So text similarity can never catch a same-PR duplicate; only a
PR-identity ledger (or the server, at submit) can.

This gate therefore has two layers:
  1. **PR-identity ledger (authoritative, hard block).** One upstream PR -> at most one task,
     ever, across all our accounts. A candidate whose PR id is already in the ledger is refused
     before any build runs.
  2. **`rv check --similarity` (advisory).** Catches *text* near-duplicates of the problem
     statement against the realm dedup index. Never blocks on its own -- a same-PR collision has
     no text overlap, and a text near-dup may still be a legitimately different task.

Neither layer can see other trainers' private submissions, so BYO PRs still carry residual
collision risk that only surfaces server-side. Prefer `helix task list` seeded ideas (Helix won't
seed a taken PR). See docs/swe-qc-gates.md (F-1).
"""
import json
import re
import subprocess
from pathlib import Path

# owner/repo#number, from a PR/issue URL or a shorthand ref.
_PR_URL = re.compile(
    r"github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?:pull|issues)/(?P<num>\d+)", re.I)
_PR_SHORT = re.compile(r"^(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)#(?P<num>\d+)$")


def pr_identity(ref: str) -> str | None:
    """Normalise a PR/issue URL or ``owner/repo#num`` shorthand to ``owner/repo#num``.
    Case-folded on owner/repo so ``Pygments/Pygments#1`` == ``pygments/pygments#1``."""
    if not ref:
        return None
    ref = ref.strip()
    m = _PR_URL.search(ref) or _PR_SHORT.match(ref)
    if not m:
        return None
    return f"{m['owner'].lower()}/{m['repo'].lower()}#{m['num']}"


def _default_ledger() -> Path:
    from ..config import STORE  # lazy: keep this module importable without service config
    return STORE / "swe" / "pr_ledger.json"


def load_ledger(path: Path | None = None) -> dict:
    path = path or _default_ledger()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def record_pr(ref: str, *, task: str, slug: str = "", path: Path | None = None) -> str:
    """Add a PR id to the ledger (idempotent on the id). Returns the normalised id.
    Raises ValueError if the ref is not a recognisable PR identity."""
    pr_id = pr_identity(ref)
    if not pr_id:
        raise ValueError(f"not a recognisable PR/issue reference: {ref!r}")
    path = path or _default_ledger()
    ledger = load_ledger(path)
    import time
    ledger.setdefault(pr_id, {"task": task, "slug": slug, "ref": ref.strip(),
                              "recorded": time.strftime("%Y-%m-%dT%H:%M:%S")})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=2, sort_keys=True))
    return pr_id


def _parse_similarity_table(text: str) -> list[dict]:
    """Best-effort parse of ``rv check --similarity`` output into rows. Tolerant of format
    drift: picks up lines that carry a score and a task/problem identifier."""
    rows = []
    for line in text.splitlines():
        s = line.strip()
        # a row looks like: "<score>  <slug/title...>" or "<slug>  <score>%"
        m = re.search(r"(?P<score>\d{1,3}(?:\.\d+)?)\s*%", s) or re.match(r"^(?P<score>0?\.\d+|\d\.\d+)\b", s)
        if m and not s.lower().startswith(("similar", "score", "no ", "===")):
            rows.append({"score": m["score"], "line": s})
    return rows


def similarity_candidates(task_dir: str | Path, runner=None, timeout_s: int = 300) -> dict:
    """Run ``rv check --similarity`` on a task dir; return {ran, rows, error}. Advisory only.
    ``runner(cmd)`` is injectable for tests; default shells out to ``rv``."""
    task_dir = Path(task_dir)

    def _default_runner(cmd):
        return subprocess.run(cmd, cwd=str(task_dir), capture_output=True, text=True, timeout=timeout_s)

    runner = runner or _default_runner
    try:
        proc = runner(["rv", "check", "--similarity"])
    except FileNotFoundError:
        return {"ran": False, "rows": [], "error": "rv not found on PATH"}
    except Exception as e:  # noqa: BLE001 - advisory, never fatal
        return {"ran": False, "rows": [], "error": str(e)}
    out = (getattr(proc, "stdout", "") or "") + "\n" + (getattr(proc, "stderr", "") or "")
    return {"ran": True, "rows": _parse_similarity_table(out), "error": None}


def check_candidate(pr_ref: str, task_dir: str | Path | None = None, *,
                    ledger_path: Path | None = None, run_similarity: bool = True,
                    runner=None) -> dict:
    """The pre-build gate. Returns a verdict dict:
        ok:          False only on a hard block (PR id already in the ledger, or unparseable ref)
        pr_id:       normalised identity, or None
        reasons:     human-readable blocking reasons (empty when ok)
        warnings:    advisory notes (text near-dups, seeded-vs-BYO reminder)
        similarity:  the advisory similarity result (when run)
    A clean verdict does NOT guarantee the server won't flag a same-PR collision it can see and we
    can't -- it only guarantees we have not knowingly reused this PR.
    """
    pr_id = pr_identity(pr_ref)
    reasons: list[str] = []
    warnings: list[str] = []
    if not pr_id:
        return {"ok": False, "pr_id": None,
                "reasons": [f"could not parse a PR/issue identity from {pr_ref!r}"],
                "warnings": [], "similarity": None}

    ledger = load_ledger(ledger_path)
    if pr_id in ledger:
        prev = ledger[pr_id]
        reasons.append(f"PR {pr_id} is already in the ledger (task {prev.get('task')!r}); one PR -> one task")

    sim = None
    if task_dir and run_similarity:
        sim = similarity_candidates(task_dir, runner=runner)
        if sim["ran"] and sim["rows"]:
            warnings.append(f"rv --similarity found {len(sim['rows'])} text near-dup(s); review before building")
        elif not sim["ran"]:
            warnings.append(f"rv --similarity did not run ({sim['error']}); ledger check only")

    warnings.append("same-PR collisions are only authoritative server-side; prefer `helix task list` seeded ideas")
    return {"ok": not reasons, "pr_id": pr_id, "reasons": reasons, "warnings": warnings, "similarity": sim}
