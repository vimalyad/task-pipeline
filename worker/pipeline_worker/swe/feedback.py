"""Report saved Helix checks and normalized feedback without a connector or a task folder."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ..platforms.helix import STATE_TO_STATUS, checks_from_cli
from ..platforms.results import WHO_CAN_ACT, DeskItem, ReviewPoint


class IntakeError(ValueError):
    """Input cannot be reported reliably."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise IntakeError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _invalid_constant(value: str) -> None:
    raise IntakeError(f"invalid JSON constant {value}")


def _load(path: Path, normalize):
    try:
        if not path.is_file():
            raise IntakeError("expected a regular JSON file")
        return normalize(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object,
                                    parse_constant=_invalid_constant))
    except json.JSONDecodeError as e:
        raise IntakeError(f"{path}: invalid JSON at line {e.lineno}, column {e.colno}: {e.msg}") from e
    except (OSError, ValueError, RecursionError) as e:
        raise IntakeError(f"{path}: {e}") from e


def _text(value, where: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise IntakeError(f"{where}: expected {'a string' if empty else 'a non-empty string'}")
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _checks(document) -> tuple[int, list]:
    if not isinstance(document, dict):
        raise IntakeError("checks: expected a JSON object")
    if {"ok", "code", "message", "data"} & document.keys():
        if document.get("ok") is not True or document.get("code") != "OK":
            raise IntakeError(f"saved check command did not succeed (code={document.get('code')!r}): "
                              f"{document.get('message') or 'no message'}")
        document = document.get("data")
    if not isinstance(document, dict) or type(document.get("schema")) is not int or document["schema"] != 1:
        raise IntakeError("checks: expected schema 1 check data")
    if document.get("stage") != "all":
        raise IntakeError("checks: expected an all-stage snapshot")
    runs = document.get("runs")
    if not isinstance(runs, list) or not runs:
        raise IntakeError("checks.runs: expected at least one saved run")
    run = runs[-1]  # Same ordering as the connector; do not fall back to stale results.
    if not isinstance(run, dict):
        raise IntakeError("checks.runs[-1]: expected an object")
    if run.get("state") != "finished":
        raise IntakeError(f"checks.runs[-1]: expected a finished run (state={run.get('state')!r})")
    rows = run.get("checks")
    if not isinstance(rows, list) or not rows:
        raise IntakeError("checks.runs[-1].checks: expected at least one check")

    keys = []
    validated = []
    for index, row in enumerate(rows):
        where = f"checks.runs[-1].checks[{index}]"
        if not isinstance(row, dict):
            raise IntakeError(f"{where}: expected an object")
        stage, group, name = (_text(row.get(key), f"{where}.{key}")
                              for key in ("stage", "group_name", "check_name"))
        state = row.get("state")
        if not isinstance(state, str) or state not in STATE_TO_STATUS:
            raise IntakeError(f"{where} ({stage}: {group}/{name}): unknown check state {state!r}")
        diagnostic = row.get("diagnostic")
        keys.append((stage, group, name))
        message = "" if diagnostic is None else _text(diagnostic, f"{where}.diagnostic", empty=True)
        validated.append({"group_name": group, "check_name": name, "state": state, "diagnostic": message})

    grouped = {}
    for key, result in zip(keys, checks_from_cli({"runs": [{"checks": validated}]}), strict=True):
        first, messages = grouped.setdefault(key, (result, set()))
        if first.status != result.status:
            raise IntakeError(f"checks.runs[-1].checks: conflicting states for {key!r}: "
                              f"{first.status} and {result.status}")
        if result.message:
            messages.add(result.message)

    items = []
    for key, (result, messages) in sorted(grouped.items()):
        if result.status in ("passed", "skipped"):
            continue
        stage, _, _ = key
        source = f"helix:{result.name}"
        evidence = f"{stage}: {result.name}: {result.status} ({'blocking' if result.blocks else 'advisory'})"
        if messages:
            evidence += "\n" + "\n".join(sorted(messages))
        next_step = {
            "failed": "Review the failed check and decide what needs correction.",
            "blocked": "Review the prerequisite or hold before deciding how to proceed.",
            "error": "Review the check error before treating it as a task defect.",
        }[result.status]
        items.append((('check', *key), ReviewPoint(source, evidence, "human"), next_step,
                      {"stage": stage, "check": result.name, "check_status": result.status, "blocking": result.blocks}))
    return len(grouped), items


def _feedback(document) -> tuple[int, list]:
    if not isinstance(document, list):
        raise IntakeError("feedback: expected a JSON array of ReviewPoint objects")
    points = {}
    for index, row in enumerate(document):
        where = f"feedback[{index}]"
        if not isinstance(row, dict) or row.keys() != {"source", "text", "who_can_act"}:
            raise IntakeError(f"{where}: expected exactly source, text and who_can_act")
        source = _text(row["source"], f"{where}.source")
        text = _text(row["text"], f"{where}.text")
        if row["who_can_act"] not in WHO_CAN_ACT:
            raise IntakeError(f"{where}.who_can_act: expected a known ReviewPoint route")
        points[source, text] = ReviewPoint(source, text, "human")
    return len(points), [(('feedback', source, text), point, "Read the feedback and decide how to respond.", {})
                         for (source, text), point in sorted(points.items())]


def report(task: str, checks: Path | None = None, feedback: Path | None = None) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", task):
        raise IntakeError("--task must be a stable task label (1–160 letters, digits, dots, underscores or hyphens)")
    if checks is None and feedback is None:
        raise IntakeError("provide --checks, --feedback, or both")

    counts = {}
    items = []
    for name, path, normalize in (("checks", checks, _checks), ("feedback", feedback, _feedback)):
        if path is None:
            continue
        counts[name], candidates = _load(path, normalize)
        for key, point, next_step, details in candidates:
            digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode("ascii")).hexdigest()
            item = DeskItem("human_only:review_feedback", f"{task}:{digest}", evidence=point.text,
                            details={"origin": key[0], "who_can_act": "human", "review_point": point.to_dict(),
                                     "next_step": next_step, **details})
            items.append(item.to_dict())
    return {"schema": 1, "task": task, "desk_source": "platform:helix", "unique_results": counts, "items": items}
