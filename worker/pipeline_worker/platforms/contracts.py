"""The Kind and Connector contracts, and the one way the core calls a platform.

A connector declares what it can do in capabilities(). The core never calls a connector method directly: it goes
through call(), which turns a missing capability, or an action the profile keeps for a person, into a DeskItem
instead of an error. A new platform therefore works on day one with no capabilities at all, by hand.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable

from .results import CheckResult, DeskItem, EvalResult, ReviewPoint


class Capability(StrEnum):
    LIST_IDEAS = "list_ideas"          # list_ideas(limit: int) -> list[dict]
    DOWNLOAD = "download"              # download(task_ref: str, dest: Path) -> Path
    UPLOAD = "upload"                  # upload(task_dir: Path) -> dict
    CHECKS = "checks"                  # checks(task_ref: str) -> list[CheckResult]
    RUN_EVAL = "run_eval"              # run_eval(task_ref: str, stage: str) -> str (run id)
    EVAL_RESULTS = "eval_results"      # eval_results(task_ref: str) -> list[EvalResult]
    FEEDBACK = "feedback"              # feedback(task_ref: str) -> list[ReviewPoint]
    AUTHOR = "author"                  # author(task_dir: Path, prompt: str) -> dict   (a recorded edit session)
    SUBMIT = "submit"                  # submit(task_ref: str) -> dict
    CLAIM = "claim"                    # claim(idea_ref: str) -> dict
    DISPUTE = "dispute"                # dispute(task_ref: str, check: str, reason: str) -> dict
    MESSAGE_AGENT = "message_agent"    # message_agent(task_ref: str, text: str) -> dict
    REFERENCES = "references"          # references(task_ref: str, dest: Path) -> Path   (a claimed idea's brief and files)
    STATUS = "status"                  # status(task_ref: str | Path | None) -> dict     (sync state, read only)


# auto: the pipeline does it. approve: the pipeline does it once a person approved this exact call.
# human: only a person does it; the pipeline puts it on the desk.
ACTION_MODES = ("auto", "approve", "human")


@runtime_checkable
class Connector(Protocol):
    """Talks to one platform. Every method beyond these two is optional and must be declared in capabilities()."""

    platform: str

    def capabilities(self) -> frozenset[Capability]: ...


@runtime_checkable
class Kind(Protocol):
    """How to build, check and pre-screen one sort of task; where it can, it calls the matching rv realm."""

    kind: str
    rv_realm: str

    def required_files(self) -> list[str]: ...

    def protected_paths(self) -> list[str]: ...

    def check(self, task_dir: Path) -> list[CheckResult]: ...

    def prepare_variant(self, task_dir: Path, variant: str, dest: Path) -> Path: ...


@dataclass(frozen=True)
class Outcome:
    capability: Capability
    value: Any = None
    desk_item: DeskItem | None = None

    @property
    def done(self) -> bool:
        return self.desk_item is None


def target_of(capability: Capability | str, args: tuple, target: str = "") -> str:
    """What a call is about, as its desk item names it: the given target, else the first argument, else the capability."""
    return target or (str(args[0]) if args else Capability(capability).value)


def call(connector: Connector, capability: Capability | str, *args: Any, actions: Mapping[str, str] | None = None,
         approved: bool = False, target: str = "", evidence: str = "", **kwargs: Any) -> Outcome:
    """Runs one platform action, or returns the desk item a person must handle instead.

    actions is the profile's [human] actions table; a capability it does not list is "auto". A declared capability
    that raises still raises: only a missing capability or a person-only action becomes a desk item.
    """
    cap = Capability(capability)
    mode = (actions or {}).get(cap.value, "auto")
    if mode not in ACTION_MODES:
        raise ValueError(f"action mode for {cap} must be one of {ACTION_MODES}, got {mode!r}")
    where = target_of(cap, args, target)
    details = {"args": [str(a) for a in args], "kwargs": {k: str(v) for k, v in kwargs.items()}}
    if mode == "human":
        return Outcome(cap, desk_item=DeskItem(f"action:{cap}", where, evidence or
                                               f"{connector.platform}: {cap} is done by a person (profile)", details=details))
    if cap not in connector.capabilities():
        return Outcome(cap, desk_item=DeskItem(f"capability:{cap}", where, evidence or
                                               f"the {connector.platform} connector cannot {cap} yet; do it by hand",
                                               details=details))
    if mode == "approve" and not approved:
        return Outcome(cap, desk_item=DeskItem(f"approve:{cap}", where, evidence or
                                               f"{connector.platform}: approve this {cap} first", details=details))
    method = getattr(connector, cap.value, None)
    if not callable(method):
        raise TypeError(f"{type(connector).__name__} declares {cap} but has no callable {cap.value}()")
    return Outcome(cap, value=method(*args, **kwargs))


def conformance_problems(connector: Any) -> list[str]:
    """What keeps an object from being a usable connector (empty = conforms)."""
    problems = []
    if not isinstance(getattr(connector, "platform", None), str) or not connector.platform:
        problems.append("platform must be a non-empty string")
    caps = getattr(connector, "capabilities", None)
    if not callable(caps):
        return problems + ["capabilities() is missing"]
    declared = caps()
    if not isinstance(declared, frozenset):
        problems.append("capabilities() must return a frozenset")
    for c in declared:
        if not isinstance(c, Capability):
            problems.append(f"capabilities() returned {c!r}, not a Capability")
        elif not callable(getattr(connector, c.value, None)):
            problems.append(f"declares {c.value} but has no callable {c.value}()")
    return problems


RESULT_TYPES = {
    Capability.CHECKS: CheckResult,
    Capability.EVAL_RESULTS: EvalResult,
    Capability.FEEDBACK: ReviewPoint,
}
