"""TerminalCraft: the Realm task kind the pipeline builds today, behind the Kind contract.

A thin wrapper. The checks are pipeline_worker.validation's and the template is the one the build agents copy
(config/template), so nothing here changes what the running activities do. validation imports the worker's config and
event modules, which touch the live data folders and Kafka, so it is imported only when a method needs it.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path
from types import ModuleType

from ..platforms.profile import Profile, load_profile
from ..platforms.results import CheckResult

ROOT = Path(__file__).resolve().parents[3]

# First match names the check a validation problem belongs to.
_CHECK_NAMES = (
    (r"^missing ", "required-files"),
    (r"Dockerfile|agent image", "agent-image"),
    (r"task\.toml", "task-toml"),
    (r"contract", "no-contract-files"),
    (r"INSTRUCTION_FACTS", "facts-list"),
    (r"solver|wrong approach|shortcut|validate\.py", "solvers"),
)


def check_name(problem: str) -> str:
    for pattern, name in _CHECK_NAMES:
        if re.search(pattern, problem):
            return f"terminalcraft/{name}"
    return "terminalcraft/structure"


def results_from_problems(problems: list[str], passed_name: str) -> list[CheckResult]:
    if not problems:
        return [CheckResult(passed_name, "passed", True, source="native")]
    return [CheckResult(check_name(p), "failed", True, p, source="native") for p in problems]


class TerminalCraftKind:
    kind = "terminalcraft"

    def __init__(self, profile: Profile | None = None, *, validation: ModuleType | None = None,
                 template: Path | None = None):
        self.profile = profile or load_profile("realm-terminalcraft")
        if self.profile.kind != self.kind:
            raise ValueError(f"profile {self.profile.id} is of kind {self.profile.kind!r}, not {self.kind!r}")
        self.rv_realm = self.profile.rv_realm
        self.template = Path(template) if template else ROOT / self.profile.data["template"]["path"]
        self._validation = validation

    @property
    def validation(self) -> ModuleType:
        if self._validation is None:
            self._validation = importlib.import_module("..validation", __package__)
        return self._validation

    def required_files(self) -> list[str]:
        return list(self.validation.REQUIRED)

    def protected_paths(self) -> list[str]:
        """The human-only entries of the profile that are files (instruction.md); the rest are fields."""
        return [p for p in self.profile.human_only if "." in p or "/" in p]

    def check(self, task_dir: Path) -> list[CheckResult]:
        """The structural checks of native validation (no solvers run, nothing written)."""
        return results_from_problems(self.validation.structural_problems(Path(task_dir)), "terminalcraft/structure")

    async def validate(self, inp: dict) -> dict:
        """The full native validation of a family version, exactly as the ValidateVersion activity runs it."""
        return await self.validation.validate_version(inp)

    @staticmethod
    def results(validated: dict) -> list[CheckResult]:
        """The outcome of validate() as normalised results."""
        problems = list(validated.get("problems") or [])
        if not problems and not validated.get("ok"):
            problems = ["validation did not pass"]
        return results_from_problems(problems, "terminalcraft/validation")

    def prepare_variant(self, task_dir: Path, variant: str, dest: Path) -> Path:
        """TerminalCraft tasks run only as they are; there are no variants to prepare."""
        if variant:
            raise ValueError(f"terminalcraft has no {variant!r} variant")
        return Path(task_dir)
