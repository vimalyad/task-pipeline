"""The desk: one list of everything a person must do.

publish() records a DeskItem as a desk.item.created event; the API projects it into desk_items, once per
(source, kind, target). Sources are "family:<id>", "swe:<run>" or "platform:<name>".

call() is how worker code runs a connector action. It wraps platforms.contracts.call(): an action the profile keeps for
a person, or one the connector cannot do, goes on the desk; an "approve" action runs only when the desk holds an
approved record for that exact (source, approve:<capability>, target), and that record is marked done once the action
ran. Approving on the desk only records the decision: the action itself runs here, the next time the pipeline gets to it.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Mapping

from .platforms.contracts import ACTION_MODES, Capability, Connector, Outcome, call as contracts_call, target_of
from .platforms.results import DeskItem

CREATED = "desk.item.created"
RESOLVED = "desk.item.resolved"
SOURCE_RE = re.compile(r"^(family|swe|platform):\S{1,200}$")
# The API clips the same way before it keys an item, so a lookup here finds what was stored.
MAX_KIND, MAX_TARGET, MAX_EVIDENCE = 200, 2000, 4000
# Human-only fields that answer a platform review: they come with the review, not with the build.
AFTER_REVIEW = frozenset({"review_feedback", "review_reply"})

log = logging.getLogger("pipeline_worker.desk")
Emit = Callable[..., Any]
Lookup = Callable[[str, str, str], "dict | None"]


def family_source(family_id: str) -> str:
    return f"family:{family_id}"


def swe_source(run: str) -> str:
    return f"swe:{run}"


def platform_source(name: str) -> str:
    return f"platform:{name}"


def _check_source(source: str) -> str:
    if not isinstance(source, str) or not SOURCE_RE.match(source):
        raise ValueError(f"desk source must be family:<id>, swe:<run> or platform:<name>, got {source!r}")
    return source


def _plain(details: Any) -> dict:
    """details as plain JSON (paths and other objects become strings)."""
    if not isinstance(details, Mapping):
        return {}
    return json.loads(json.dumps(dict(details), default=str))


def _send(type_: str, family_id: str | None, payload: dict, emit: Emit | None) -> None:
    if emit is not None:
        emit(type_, family_id, None, **payload)
        return
    from .events import emit_payload
    emit_payload(type_, family_id, None, None, payload)


def publish(item: DeskItem, *, source: str, family_id: str | None = None, reopen: bool = False,
            emit: Emit | None = None) -> dict:
    """Puts one item on the desk (event desk.item.created) and returns the event payload.

    Idempotent per (source, kind, target): publishing an item that is already open, approved or dismissed changes
    nothing. reopen=True opens a done item again, for an action that is asked for again after it ran.
    """
    if not isinstance(item, DeskItem):
        raise TypeError(f"publish() takes a DeskItem, got {type(item).__name__}")
    _check_source(source)
    if item.status != "open":
        raise ValueError(f"only open items are published (got {item.status!r}); a person resolves them on the desk")
    target = str(item.file_or_field or "").strip()[:MAX_TARGET]
    if not target:
        raise ValueError("DeskItem.file_or_field (the target) is empty")
    payload = {"source": source, "kind": item.kind[:MAX_KIND], "target": target,
               "evidence": str(item.evidence or "")[:MAX_EVIDENCE], "details": _plain(item.details),
               "reopen": bool(reopen), "actor": "pipeline"}
    _send(CREATED, family_id, payload, emit)
    return payload


def resolve(item_id: str, status: str, note: str = "", *, family_id: str | None = None, emit: Emit | None = None) -> dict:
    """Records a resolution the pipeline made itself: an approved action ran (done), or the item no longer applies
    (dismissed). The pipeline never approves anything."""
    if status not in ("done", "dismissed"):
        raise ValueError(f"the pipeline only marks desk items done or dismissed, not {status!r}")
    payload = {"id": str(item_id), "status": status, "note": str(note or "")[:2000], "actor": "pipeline"}
    _send(RESOLVED, family_id, payload, emit)
    return payload


def _db_approval(source: str, kind: str, target: str) -> dict | None:
    from .db import _q
    rows = _q("select id::text, status from desk_items where source=%s and kind=%s and target=%s and status='approved'",
              source, kind, target)
    return {"id": rows[0][0], "status": rows[0][1]} if rows else None


def approval(source: str, capability: Capability | str, target: str, lookup: Lookup | None = None) -> dict | None:
    """The approved desk record for this exact call, or None. A database error counts as not approved."""
    cap = Capability(capability)
    try:
        return (lookup or _db_approval)(_check_source(source), f"approve:{cap.value}"[:MAX_KIND], str(target)[:MAX_TARGET])
    except Exception as e:  # noqa: BLE001 - fail closed: no record, no action
        log.warning("desk approval lookup failed for %s %s %s: %s", source, cap.value, target, e)
        return None


def call(connector: Connector, capability: Capability | str, *args: Any, source: str,
         actions: Mapping[str, str] | None = None, target: str = "", evidence: str = "", family_id: str | None = None,
         emit: Emit | None = None, lookup: Lookup | None = None, **kwargs: Any) -> Outcome:
    """contracts.call() with the desk behind it. Returns the same Outcome.

    - auto: runs the action (nothing on the desk).
    - human, or a capability the connector lacks: publishes the desk item and runs nothing.
    - approve: runs the action only when the desk has an approved record for (source, approve:<capability>, target);
      otherwise publishes the approval request. After the action ran, the approval is marked done, so the next call
      for the same target asks again.
    """
    _check_source(source)
    cap = Capability(capability)
    mode = (actions or {}).get(cap.value, "auto")
    if mode not in ACTION_MODES:
        raise ValueError(f"action mode for {cap} must be one of {ACTION_MODES}, got {mode!r}")
    granted = approval(source, cap, target_of(cap, args, target), lookup) if mode == "approve" else None
    out = contracts_call(connector, cap, *args, actions=actions, approved=granted is not None, target=target,
                         evidence=evidence, **kwargs)
    if out.desk_item is not None:
        publish(out.desk_item, source=source, family_id=family_id,
                reopen=out.desk_item.kind.startswith("approve:"), emit=emit)
    elif granted is not None:
        resolve(granted["id"], "done", f"the pipeline ran {cap.value} after this approval", family_id=family_id, emit=emit)
    return out


def human_work(profile: Any, target: str) -> list[DeskItem]:
    """The profile's human-only files and fields as desk items for one task folder (the pipeline never writes them).
    Fields that answer a platform review are left out; they come with the review."""
    if profile is None or not str(target or "").strip():
        return []
    human = (getattr(profile, "data", None) or {}).get("human") or {}
    required = set(human.get("submit_requires") or [])
    out: list[DeskItem] = []
    seen: set[str] = set()
    for pattern in getattr(profile, "human_only", ()) or ():
        name = pattern[:-2] if pattern.endswith(".*") else pattern
        if not name or name in AFTER_REVIEW or name in seen:
            continue
        seen.add(name)
        needed = name in required
        out.append(DeskItem(
            f"human_only:{name}", str(target),
            evidence=f"{name} is human-only in the {profile.id} profile: you write it yourself"
                     + ("; it is needed before submit." if needed else "."),
            details={"profile": profile.id, "field": name, "required_for_submit": needed}))
    return out
