"""Connector conformance kit: the checks every connector must pass, as helpers a connector's own test module calls.

    from pipeline_worker.platforms.conformance import assert_conformance, load_recordings

    def test_my_connector_conforms(tmp_path):
        assert_conformance(MyConnector(runner=...), actions=load_profile("my-profile").actions,
                           recordings=load_recordings(FIXTURES / "my-platform"), replay=connector_for_recording,
                           require_recordings=True)

What it checks:
  - the connector's shape (conformance_problems) and that each declared capability takes the documented arguments;
  - a capability the connector does not declare becomes a desk item and never reaches the connector;
  - an action kept for a person ("human") or waiting for approval ("approve") never reaches the connector;
  - with exercise=, each listed call returns the documented type, made of the normalised result classes;
  - with recordings=, every recorded read-only call replays to the recorded normalised result.

Nothing here talks to a platform by itself. The gating checks run against a stand-in that refuses every call, and the
real connector is only called for the capabilities a test lists in exercise= or replays from recordings.
"""
from __future__ import annotations

import inspect
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .contracts import Capability, Outcome, call, conformance_problems
from .results import CheckResult, EvalResult, ReviewPoint

C = Capability

# The positional arguments each capability takes, as documented beside Capability in contracts.py.
SIGNATURES: dict[Capability, tuple[str, ...]] = {
    C.LIST_IDEAS: ("limit",),
    C.DOWNLOAD: ("task_ref", "dest"),
    C.UPLOAD: ("task_dir",),
    C.CHECKS: ("task_ref",),
    C.RUN_EVAL: ("task_ref", "stage"),
    C.EVAL_RESULTS: ("task_ref",),
    C.FEEDBACK: ("task_ref",),
    C.AUTHOR: ("task_dir", "prompt"),
    C.SUBMIT: ("task_ref",),
    C.CLAIM: ("idea_ref",),
    C.DISPUTE: ("task_ref", "check", "reason"),
    C.MESSAGE_AGENT: ("task_ref", "text"),
    C.REFERENCES: ("task_ref", "dest"),
    C.STATUS: ("task_ref",),
}

# What each capability returns: (type, item type for lists).
RETURNS: dict[Capability, tuple[type, type | None]] = {
    C.LIST_IDEAS: (list, dict),
    C.DOWNLOAD: (Path, None),
    C.UPLOAD: (dict, None),
    C.CHECKS: (list, CheckResult),
    C.RUN_EVAL: (str, None),
    C.EVAL_RESULTS: (list, EvalResult),
    C.FEEDBACK: (list, ReviewPoint),
    C.AUTHOR: (dict, None),
    C.SUBMIT: (dict, None),
    C.CLAIM: (dict, None),
    C.DISPUTE: (dict, None),
    C.MESSAGE_AGENT: (dict, None),
    C.REFERENCES: (Path, None),
    C.STATUS: (dict, None),
}

# Calls that only read from the platform. Fixtures are recorded from these and nothing else.
READ_ONLY = frozenset({C.LIST_IDEAS, C.CHECKS, C.EVAL_RESULTS, C.FEEDBACK, C.STATUS})
# Calls that change something on the platform, record something there or spend its budget. download and references
# are in neither set: they read the platform but write local files.
PLATFORM_WRITES = frozenset({C.UPLOAD, C.RUN_EVAL, C.AUTHOR, C.SUBMIT, C.CLAIM, C.DISPUTE, C.MESSAGE_AGENT})

Caller = Callable[..., Outcome]


def _placeholders(cap: Capability) -> tuple[str, ...]:
    return tuple(f"conformance-{name}" for name in SIGNATURES[cap])


# --- shape -----------------------------------------------------------------------------------------------------------

def static_problems(connector: Any) -> list[str]:
    """conformance_problems() plus: every declared capability accepts its documented positional arguments."""
    problems = conformance_problems(connector)
    caps = getattr(connector, "capabilities", None)
    if not callable(caps):
        return problems
    for cap in sorted(c for c in caps() if isinstance(c, Capability)):
        method = getattr(connector, cap.value, None)
        if not callable(method):
            continue
        try:
            inspect.signature(method).bind(*_placeholders(cap))
        except TypeError:
            problems.append(f"{cap.value}() must accept ({', '.join(SIGNATURES[cap])})")
        except ValueError:
            pass  # no signature to inspect (a builtin); the exercise and replay checks still call it
    return problems


# --- gating ----------------------------------------------------------------------------------------------------------

class _Reached(Exception):
    pass


class _Tripwire:
    """Stands in for a connector: the same platform and capabilities, and every capability method refuses to run."""

    def __init__(self, connector: Any):
        self.platform = connector.platform
        self._caps = connector.capabilities()
        self.reached: list[str] = []
        for cap in Capability:
            setattr(self, cap.value, self._refuse(cap.value))

    def capabilities(self) -> frozenset[Capability]:
        return self._caps

    def _refuse(self, name: str):
        def method(*args, **kwargs):
            self.reached.append(name)
            raise _Reached(name)
        return method


def _gated(caller: Caller, connector: Any, cap: Capability, expect_kind: str, actions: Mapping[str, str] | None = None,
           approved: bool = False) -> str | None:
    """Runs one call that must not reach the platform; returns the problem, or None."""
    how = f"{(actions or {}).get(cap.value, 'auto')} mode" + (", approved" if approved else "")
    want = f"{expect_kind}:{cap.value}"
    wire = _Tripwire(connector)
    try:
        out = caller(wire, cap, *_placeholders(cap), actions=actions, approved=approved)
    except _Reached:
        return f"{cap.value} reached the connector in {how}; it should have become a {want} desk item"
    if wire.reached:
        return f"{cap.value} reached the connector in {how}"
    if out is None or out.desk_item is None:
        return f"{cap.value} gave no desk item in {how}; expected {want}"
    item = out.desk_item
    if item.kind != want or item.status != "open":
        return f"{cap.value} gave desk item {item.kind!r} ({item.status}) in {how}; expected {want} (open)"
    return None


def missing_capability_problems(connector: Any, caller: Caller = call) -> list[str]:
    """Each capability the connector does not declare becomes a capability:<name> desk item, even when approved."""
    problems = []
    declared = connector.capabilities()
    for cap in Capability:
        if cap in declared:
            continue
        for kw in ({}, {"actions": {cap.value: "approve"}, "approved": True}):
            p = _gated(caller, connector, cap, "capability", **kw)
            if p:
                problems.append(p)
    return problems


def gating_problems(connector: Any, actions: Mapping[str, str] | None = None, caller: Caller = call) -> list[str]:
    """No action kept for a person, and no action waiting for approval, ever reaches the connector.

    Every declared capability is tried in human mode (also with approved=True: a person's action can't be approved
    by the pipeline) and in approve mode without approval. With actions (a profile's [human] actions table), every
    capability that table marks human or approve is tried exactly as the profile would run it.
    """
    problems = []
    declared = connector.capabilities()
    for cap in sorted(declared):
        for kw, kind in (({"actions": {cap.value: "human"}}, "action"),
                         ({"actions": {cap.value: "human"}, "approved": True}, "action"),
                         ({"actions": {cap.value: "approve"}}, "approve")):
            p = _gated(caller, connector, cap, kind, **kw)
            if p:
                problems.append(p)
    for name, mode in sorted((actions or {}).items()):
        cap = Capability(name)
        if mode not in ("human", "approve"):
            continue
        kind = "action" if mode == "human" else ("capability" if cap not in declared else "approve")
        p = _gated(caller, connector, cap, kind, actions=dict(actions))
        if p:
            problems.append(f"profile: {p}")
    return problems


def unguarded_writes(actions: Mapping[str, str]) -> list[str]:
    """Platform writes a profile lets the pipeline do with no person in the loop (mode auto, or not listed).

    Use it for a platform where the pipeline acts under someone's account: every write there should be approve or
    human, so this should be empty.
    """
    return sorted(c.value for c in PLATFORM_WRITES if actions.get(c.value, "auto") == "auto")


# --- results ---------------------------------------------------------------------------------------------------------

def type_problems(cap: Capability, value: Any) -> list[str]:
    """Whether a capability's return value has the documented type, made of the normalised result classes."""
    want, item = RETURNS[cap]
    if not isinstance(value, want):
        return [f"{cap.value}() returned {type(value).__name__}, not {want.__name__}"]
    if item is not None:
        bad = sorted({type(v).__name__ for v in value if not isinstance(v, item)})
        if bad:
            return [f"{cap.value}() returned items of type {', '.join(bad)}, not {item.__name__}"]
    return []


def result_problems(connector: Any, exercise: Mapping[Capability | str, tuple], caller: Caller = call) -> list[str]:
    """Calls each listed capability with its arguments (approved, so approve-mode actions run) and checks the type.

    Only list calls that are safe to make in a test: a fake, or a connector wired to recorded answers.
    """
    problems = []
    for name, args in exercise.items():
        cap = Capability(name)
        if cap not in connector.capabilities():
            problems.append(f"exercise lists {cap.value}, which the connector does not declare")
            continue
        out = caller(connector, cap, *args, approved=True)
        if not out.done:
            problems.append(f"{cap.value} gave desk item {out.desk_item.kind!r} instead of a result")
            continue
        problems += type_problems(cap, out.value)
    return problems


# --- recordings ------------------------------------------------------------------------------------------------------

class RecordingError(ValueError):
    pass


class UnrecordedCall(AssertionError):
    """A connector under test tried to run a command no recording answers."""


@dataclass(frozen=True)
class Recording:
    """One read-only platform call as it really happened, and what the connector must make of it.

    raw is what the platform returned (a CLI's stdout, an API body) with nothing secret in it; expect is the
    normalised result (see normalise()) a person checked against the platform's own page.
    """
    name: str
    capability: Capability
    args: tuple
    raw: Any
    expect: Any
    kwargs: Mapping = field(default_factory=dict)
    command: tuple[str, ...] = ()     # for a CLI connector: the exact argv that produced raw
    returncode: int = 0
    note: str = ""


def normalise(value: Any) -> Any:
    """A result in plain JSON form, so it can be stored in a fixture and compared."""
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [normalise(v) for v in value]
    if isinstance(value, dict):
        return {str(k): normalise(v) for k, v in value.items()}
    return value


_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_SECRET_SHAPES = {
    "an API key": re.compile(r"\b(?:sk|rk)-[A-Za-z0-9_-]{16,}"),
    "a GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    "a JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\."),
    "an AWS key id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "a bearer token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}"),
    "a Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "a private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def secret_shapes(value: Any) -> list[str]:
    """The kinds of secret-looking strings in value (never the strings themselves)."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return [kind for kind, rx in _SECRET_SHAPES.items() if rx.search(text)]


def _recording(name: str, data: Mapping) -> Recording:
    if not _NAME.match(name):
        raise RecordingError(f"{name}: a recording name is lower-case letters, digits, '.', '-' and '_'")
    missing = [k for k in ("capability", "args", "raw", "expect") if k not in data]
    if missing:
        raise RecordingError(f"{name}: missing {', '.join(missing)}")
    try:
        cap = Capability(data["capability"])
    except ValueError:
        raise RecordingError(f"{name}: {data['capability']!r} is not a capability") from None
    if cap not in READ_ONLY:
        raise RecordingError(f"{name}: {cap.value} is not a read-only call; record fixtures only from "
                             f"{', '.join(sorted(c.value for c in READ_ONLY))}")
    if not isinstance(data["args"], list) or not isinstance(data.get("kwargs", {}), dict):
        raise RecordingError(f"{name}: args must be a list and kwargs a table")
    command = data.get("command", [])
    if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
        raise RecordingError(f"{name}: command must be a list of strings")
    shapes = secret_shapes({"raw": data["raw"], "command": command, "args": data["args"]})
    if shapes:
        raise RecordingError(f"{name}: looks like it holds {', '.join(shapes)}; remove it before saving")
    return Recording(name=name, capability=cap, args=tuple(data["args"]), raw=data["raw"], expect=data["expect"],
                     kwargs=dict(data.get("kwargs", {})), command=tuple(command),
                     returncode=int(data.get("returncode", 0)), note=str(data.get("note", "")))


def load_recordings(folder: Path) -> list[Recording]:
    """Every <name>.json recording in a folder, validated, in name order."""
    folder = Path(folder)
    if not folder.is_dir():
        raise RecordingError(f"{folder}: no such folder")
    out = []
    for f in sorted(folder.glob("*.json")):
        if f.name.startswith("."):
            continue
        try:
            data = json.loads(f.read_text())
        except json.JSONDecodeError as e:
            raise RecordingError(f"{f.name}: not valid JSON: {e}") from None
        if not isinstance(data, dict):
            raise RecordingError(f"{f.name}: must hold one JSON object")
        out.append(_recording(f.stem, data))
    return out


def save_recording(folder: Path, name: str, capability: Capability | str, args: Iterable, raw: Any, expect: Any, *,
                   kwargs: Mapping | None = None, command: Iterable[str] = (), returncode: int = 0, note: str = "",
                   overwrite: bool = False) -> Path:
    """Writes one recording after the same checks load_recordings() makes: read-only calls only, nothing secret.

    expect may be the connector's own output; it is normalised before it is stored. Review it against the platform
    before committing: a recording pins whatever it holds.
    """
    data = {"capability": Capability(capability).value, "args": [normalise(a) for a in args], "raw": raw,
            "expect": normalise(expect), "kwargs": normalise(dict(kwargs or {})), "command": list(command),
            "returncode": returncode, "note": note}
    _recording(name, data)
    path = Path(folder) / f"{name}.json"
    if path.exists() and not overwrite:
        raise RecordingError(f"{path} exists; pass overwrite=True to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return path


class ReplayRunner:
    """A subprocess.run stand-in for CLI connectors. It answers each recorded command with its recorded output and
    raises UnrecordedCall for any other command, so a test can never reach the real CLI.

    A connector takes it where it would take subprocess.run, and calls it as runner(argv, capture_output=True,
    text=True, ...). Only exact argv matches are answered.
    """

    def __init__(self, recordings: Iterable[Recording]):
        self._answers = {r.command: r for r in recordings if r.command}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv, *args, **kwargs) -> subprocess.CompletedProcess:
        key = tuple(str(a) for a in argv)
        self.calls.append(key)
        rec = self._answers.get(key)
        if rec is None:
            raise UnrecordedCall(f"no recording answers: {' '.join(key)}")
        stdout = rec.raw if isinstance(rec.raw, str) else json.dumps(rec.raw)
        return subprocess.CompletedProcess(list(key), rec.returncode, stdout=stdout, stderr="")


def replay_problems(replay: Callable[[Recording], Any], recordings: Iterable[Recording],
                    caller: Caller = call) -> list[str]:
    """Builds a connector for each recording with replay(recording), makes the recorded call and compares the
    normalised result with the recorded one."""
    problems = []
    for rec in recordings:
        connector = replay(rec)
        if rec.capability not in connector.capabilities():
            problems.append(f"{rec.name}: the connector does not declare {rec.capability.value}")
            continue
        try:
            out = caller(connector, rec.capability, *rec.args, **dict(rec.kwargs))
        except UnrecordedCall as e:
            problems.append(f"{rec.name}: {e}")
            continue
        if not out.done:
            problems.append(f"{rec.name}: gave desk item {out.desk_item.kind!r} instead of a result")
            continue
        problems += [f"{rec.name}: {p}" for p in type_problems(rec.capability, out.value)]
        got = normalise(out.value)
        if got != rec.expect:
            problems.append(f"{rec.name}: {rec.capability.value} replayed to {_short(got)}, recorded {_short(rec.expect)}")
    return problems


def _short(value: Any, limit: int = 240) -> str:
    text = json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= limit else text[:limit] + "..."


# --- all together ----------------------------------------------------------------------------------------------------

def conformance_report(connector: Any, *, actions: Mapping[str, str] | None = None,
                       exercise: Mapping[Capability | str, tuple] | None = None,
                       recordings: Iterable[Recording] = (), replay: Callable[[Recording], Any] | None = None,
                       require_recordings: bool = False, caller: Caller = call) -> list[str]:
    """Every conformance problem of one connector (empty = conforms). See the module docstring for what is checked.

    actions: a profile's [human] actions table, to check the connector under that profile's gates.
    exercise: {capability: args} of calls that are safe to make (a fake, or a connector wired to recordings).
    recordings, replay: recorded read-only calls, and a function building the connector that answers one of them.
    require_recordings: every read-only capability the connector declares must have at least one recording.
    """
    problems = static_problems(connector)
    if not callable(getattr(connector, "capabilities", None)) or not isinstance(getattr(connector, "platform", None), str):
        return problems
    problems += missing_capability_problems(connector, caller)
    problems += gating_problems(connector, actions, caller)
    if exercise:
        problems += result_problems(connector, exercise, caller)
    recordings = list(recordings)
    if recordings:
        if replay is None:
            problems.append("recordings were given without a replay function to build the connector for each")
        else:
            problems += replay_problems(replay, recordings, caller)
    if require_recordings:
        covered = {r.capability for r in recordings}
        for cap in sorted((connector.capabilities() & READ_ONLY) - covered):
            problems.append(f"{cap.value} is declared but has no recording")
    return problems


def assert_conformance(connector: Any, **kwargs: Any) -> None:
    """pytest helper: fails with every problem conformance_report() finds."""
    problems = conformance_report(connector, **kwargs)
    assert not problems, f"{type(connector).__name__} does not conform:\n  - " + "\n  - ".join(problems)
