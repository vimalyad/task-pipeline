"""swe_multimodal-only checks (the swe-check type).

Aggregates the swe check implementations into one entry point:
  * grading-ID linter   (pipeline_worker.swe.checks.grading_id_problems)
  * deterministic media (pipeline_worker.swe.media.media_problems)

For the fuller, docker-backed realm checks (rv check --realm swemultimodal / rv probe) and the
authoritative server gates (helix task checks), see pipeline_worker.swe.qc.
"""
from __future__ import annotations

from pathlib import Path

from ..swe import checks as grading
from ..swe import media as media_checks


def problems(task_dir: str | Path, profile=None, *, require_media: bool = True) -> list[str]:
    """All swe-only check problems for a task folder. Empty == clean.
    require_media=False skips the media checks (e.g. before the human has captured media)."""
    out = list(grading.grading_id_problems(task_dir))
    if require_media:
        out += media_checks.media_problems(task_dir, profile)
    return out
