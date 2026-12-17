"""Translate qa-review results and prepare checker invocations for QC."""
import json
import re
from collections.abc import Sequence
from pathlib import Path


RECOMMENDATIONS = {"ship": "PASS", "fix_first": "HOLD", "hold": "FAIL"}
FIX_SEVERITIES = {"severe": "critical", "moderate": "major"}
CRASH_TITLE = "The reviewer's answer could not be used."
# normalise() fills every area of the pipeline's own review that a reviewer left out with this evidence.
AUTO_AREA = "reviewer did not report this area"
# Areas the pipeline's own checks decide after any review (authorship items, the data sourcing record).
OWN_CHECKS = ("authorship", "data_sourcing")


def crash_reason(report: dict | None) -> str | None:
    """Describe a missing, unreadable or crashed review in one line."""
    if report is None:
        return "qa-review: no report.json"
    unreadable = "qa-review: unreadable report.json"
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        return unreadable

    crashed = []
    for finding in report["findings"]:
        if not isinstance(finding, dict):
            return unreadable
        if finding.get("status") == "unknown" and finding.get("title") == CRASH_TITLE:
            part = finding.get("part")
            if not isinstance(part, str):
                return unreadable
            if part not in crashed:
                crashed.append(part)
    if not crashed:
        decision = report.get("decision")
        return None if isinstance(decision, str) and decision in RECOMMENDATIONS else unreadable

    problems = report.get("problems", {})
    if not isinstance(problems, dict) or any(
        not isinstance(messages, list) or not all(isinstance(msg, str) for msg in messages)
        for messages in problems.values()
    ):
        return unreadable
    timed_out = any("TimeoutExpired" in msg for messages in problems.values() for msg in messages)
    messages = [message for part in crashed for message in problems.get(part, [])]
    outcome = "timed out" if timed_out else "crashed"
    reason = f"qa-review {outcome} ({', '.join(crashed)})"
    detail = " ".join(" | ".join(messages).split())[:300]
    return " ".join(reason.split()) + (f": {detail}" if detail else "")


def to_raw(qa: dict) -> dict:
    """Map a completed checker result to the input shape for QC normalization.

    The recommendation follows the findings the builder can fix: a severe one is FAIL, a moderate one HOLD, none PASS.
    A finding only a person can resolve never makes a part FAIL or the recommendation block; the checker's own
    decision is kept in the qa_review block.
    """
    areas: dict[str, dict[str, str]] = {}
    required = []
    optional = []
    human = []
    unknown = []
    counts = dict.fromkeys(("severe", "moderate", "low", "unknown"), 0)
    for finding in qa["findings"]:
        slug = "qa_" + re.sub(r"[^a-z0-9]+", "_", finding["part"].lower()).strip("_")
        area = areas.setdefault(slug, {"verdict": "PASS", "evidence": ""})
        status = finding["status"]
        title = finding["title"]
        prefix = f"[{finding['question_id']}] "
        if status == "unknown":
            unknown.append(prefix + title)
            counts["unknown"] += 1
        if status != "fail":
            continue

        severity = finding.get("severity")
        if severity not in counts or severity == "unknown":
            severity = "moderate"       # a failed finding without a usable severity
        counts[severity] += 1
        human_only = bool(finding.get("needs_human"))
        if area["verdict"] != "FAIL":
            area["verdict"] = "FAIL" if severity == "severe" and not human_only else "CONCERN"
        area["evidence"] = " | ".join(filter(None, (area["evidence"], title)))[:500]
        fix = prefix + ((finding.get("fix") or "").strip() or title)
        if human_only:
            human.append(fix)
        elif severity == "low":
            optional.append(fix)
        else:
            evidence = [f"{item['path']}: {item['quote']}"[:300] for item in finding.get("evidence", [])[:3]]
            required.append({"area": slug, "severity": FIX_SEVERITIES[severity], "fix": fix,
                             "evidence": " | ".join(evidence)})

    if any(fix["severity"] == "critical" for fix in required):
        recommendation = "FAIL"
    else:
        recommendation = "HOLD" if required else "PASS"
    return {"recommendation": recommendation, "areas": areas, "required_fixes": required,
            "optional": optional, "human_required": human,
            "qa_review": {"decision": qa["decision"], "counts": counts, "unknown": unknown,
                          "cost_usd": qa.get("cost_usd"), "seconds": qa.get("seconds"), "reviewer": qa.get("reviewer")}}


def to_report(qa: dict, task_dir: Path, report_path: Path) -> dict:
    """Normalize the review and retain the checker metadata and report location."""
    from .qc import normalise

    raw = to_raw(qa)
    report = normalise(raw, task_dir, json.dumps(qa), "qa-review")
    # normalise() adds the pipeline review's own areas as "not reported"; qa-review covers the task through its parts.
    for name, area in list(report["areas"].items()):
        if name in raw["areas"] or area.get("evidence") != AUTO_AREA:
            continue
        if name in OWN_CHECKS:
            report["areas"][name] = {"verdict": "PASS", "evidence": "not part of qa-review; the pipeline's own check decides"}
        else:
            del report["areas"][name]
    report["qa_review"] = {**raw["qa_review"], "report_path": str(report_path)}
    return report


def compare(ours: dict, theirs: dict, block_on: Sequence[str] = ("FAIL", "HOLD")) -> dict:
    """Summarize each review's recommendation, blocking decision and failed areas."""
    def summary(report: dict) -> dict:
        rec = report["recommendation"]
        fixes = len(report["required_fixes"])
        return {"recommendation": rec, "required_fixes": fixes,
                "blocking": rec in block_on and (rec == "FAIL" or fixes > 0),
                "areas_failed": sorted(name for name, area in report["areas"].items() if area["verdict"] == "FAIL")}

    return {"ours": summary(ours), "theirs": summary(theirs), "agree": ours["recommendation"] == theirs["recommendation"]}


def _bounded_int(value: object, default: int, low: int, high: int) -> int:
    if type(value) is not int and not isinstance(value, str):
        return default
    try:
        return max(low, min(high, int(value)))
    except ValueError:
        return default


def settings(cfg: dict | None = None) -> dict:
    """Read checker settings from the pipeline configuration's qc section."""
    if cfg is None:
        from .config import settings as pipeline_settings

        cfg = pipeline_settings()
    qc = cfg.get("qc", {})
    mode = qc.get("qa_review")
    reviewer = qc.get("qa_review_reviewer")
    return {"qa_review": mode if mode in ("shadow", "on") else "off",
            "qa_review_commit": qc.get("qa_review_commit", ""), "qa_review_dir": qc.get("qa_review_dir", ""),
            "qa_review_reviewer": reviewer if reviewer in ("claude", "codex") else "claude",
            "qa_review_model": qc.get("qa_review_model", "claude-opus-5-5"),
            "qa_review_timeout_min": _bounded_int(qc.get("qa_review_timeout_min"), 40, 5, 120),
            "qa_review_runs": _bounded_int(qc.get("qa_review_runs"), 1, 1, 5)}


def checker_dir(base: Path, commit: str) -> Path:
    """Locate a checker installation matching its pinned commit."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Expected a full lowercase commit SHA")
    directory = base / "checkers" / commit
    if not (directory / "qa_review" / "cli.py").is_file():
        raise ValueError(f"Missing checker CLI in {directory}")
    marker = directory / ".commit"
    if not marker.is_file():
        raise ValueError(f"Missing commit marker in {directory}")
    try:
        installed = marker.read_text(encoding="ascii").removesuffix("\n")
    except OSError as exc:
        raise ValueError(f"Unreadable commit marker in {directory}") from exc
    if installed != commit:
        raise ValueError(f"Commit marker does not match {commit}")
    return directory


def policies(base: Path, profile_id: str) -> list[Path]:
    """Select existing common and profile policies in CLI order."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile_id):
        raise ValueError("Invalid policy profile id")
    directory = base / "policies"
    paths = [directory / "common.md"]
    if profile_id != "common":
        paths.append(directory / f"{profile_id}.md")
    return [path for path in paths if path.is_file()]


def argv(python: str, task: str, out: str, policies: list[str], reviewer: str, model: str, runs: int,
         timeout_min: int | None, resume: str | None = None, traces: Sequence[str] = ()) -> list[str]:
    """Build the argument vector for the checker CLI."""
    args = [python, "-c", "import sys; from qa_review.cli import main; sys.exit(main())", task]
    for path in policies:
        args.extend(["--policy", path])
    args.extend(["--reviewer", reviewer, "--model", model, "--out", out])
    if runs > 1:
        args.extend(["--runs", str(runs)])
    if timeout_min is not None:
        args.extend(["--timeout", str(timeout_min)])
    if resume:
        args.extend(["--resume", resume])
    if traces:
        args.extend(["--traces", *traces])
    return args
