"""Checks shared by BOTH task types (the common-check type), plus the type dispatcher.

Both terminalcraft and swe_multimodal are Harbor tasks: a parseable task.toml and an
environment/Dockerfile are required either way. Those genuinely-shared checks live here, so they are
not duplicated in the swe and terminal modules. ``run(task_dir, profile)`` then adds the
type-specific checks for the profile's kind.
"""
from __future__ import annotations

import tomllib
from pathlib import Path


def shared_problems(task_dir: str | Path) -> list[str]:
    """Checks that apply to both task types. Empty == clean."""
    task_dir = Path(task_dir)
    probs: list[str] = []
    tt = task_dir / "task.toml"
    if not tt.is_file():
        probs.append("task.toml is missing")
    else:
        try:
            tomllib.loads(tt.read_text())
        except tomllib.TOMLDecodeError as e:
            probs.append(f"task.toml does not parse: {e}")
    if not (task_dir / "environment" / "Dockerfile").is_file():
        probs.append("environment/Dockerfile is missing")
    return probs


def run(task_dir: str | Path, profile=None, **kw) -> dict:
    """Run the shared checks plus the type-specific checks for this profile.

    Returns {"type", "shared", "specific", "ok"}. ``type`` is "swe", "terminal" or "unknown" from
    the profile's kind. Extra kwargs (e.g. require_media) pass through to the swe checks.
    """
    from . import swe as swe_checks, terminal as terminal_checks
    kind = getattr(profile, "kind", None)
    shared = shared_problems(task_dir)
    if kind == "swemultimodal":
        label, specific = "swe", swe_checks.problems(task_dir, profile, **kw)
    elif kind == "terminalcraft":
        label, specific = "terminal", terminal_checks.problems(task_dir)
    else:
        label, specific = "unknown", []
    return {"type": label, "shared": shared, "specific": specific,
            "ok": not shared and not specific}
