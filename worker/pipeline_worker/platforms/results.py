"""Normalised results: what every connector and kind hands the core, whatever the platform's own format."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

CHECK_STATUSES = ("passed", "failed", "blocked", "skipped", "error")
WHO_CAN_ACT = ("agent", "human")
DESK_STATUSES = ("open", "approved", "done", "dismissed")


def _count(name: str, v: int) -> None:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ValueError(f"{name} must be a non-negative int, got {v!r}")


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    blocking: bool
    message: str = ""
    source: str = ""          # who ran it: native, rv, helix, realm, ...

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("CheckResult.name is empty")
        if self.status not in CHECK_STATUSES:
            raise ValueError(f"CheckResult.status must be one of {CHECK_STATUSES}, got {self.status!r}")

    @property
    def blocks(self) -> bool:
        """A blocking check that did not pass stops the task."""
        return self.blocking and self.status != "passed" and self.status != "skipped"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class EvalResult:
    stage: str
    model_class: str          # the profile's model key: luna, opus, ...
    variant: str = ""         # "" = the task as is; strip_media, ...
    attempts: int = 0
    passes: int = 0
    errors: int = 0
    fails: int = 0
    blocked: int = 0          # provider refusals, counted apart from fails

    def __post_init__(self) -> None:
        if not self.stage or not self.model_class:
            raise ValueError("EvalResult needs a stage and a model_class")
        for k in ("attempts", "passes", "errors", "fails", "blocked"):
            _count(k, getattr(self, k))
        if self.passes + self.fails + self.blocked > self.attempts:
            raise ValueError(f"EvalResult {self.stage}/{self.model_class}: passes + fails + blocked exceed attempts")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ReviewPoint:
    source: str               # reviewer, check, feedback tab, ...
    text: str
    who_can_act: str

    def __post_init__(self) -> None:
        if self.who_can_act not in WHO_CAN_ACT:
            raise ValueError(f"ReviewPoint.who_can_act must be one of {WHO_CAN_ACT}, got {self.who_can_act!r}")
        if not self.text.strip():
            raise ValueError("ReviewPoint.text is empty")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class DeskItem:
    kind: str                 # capability:<name>, action:<name>, approve:<name>, human_only:<path or field>
    file_or_field: str
    evidence: str = ""
    status: str = "open"
    details: dict = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        if not self.kind:
            raise ValueError("DeskItem.kind is empty")
        if self.status not in DESK_STATUSES:
            raise ValueError(f"DeskItem.status must be one of {DESK_STATUSES}, got {self.status!r}")

    def to_dict(self) -> dict:
        return asdict(self)


def ladder_from_results(results: list[EvalResult]) -> dict[str, dict]:
    """Stage counts in the shape the tier rules read (the same keys a stored ladder uses)."""
    out: dict[str, dict] = {}
    for r in results:
        s = out.setdefault(r.stage, {"attempts": 0, "passes": 0, "fails": 0, "blocked": 0, "errors": 0})
        for k in ("attempts", "passes", "fails", "blocked", "errors"):
            s[k] += getattr(r, k)
    return out
