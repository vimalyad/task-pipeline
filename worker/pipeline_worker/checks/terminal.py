"""terminalcraft-only checks (the terminal-check type).

Aggregates the terminalcraft native checks into one entry point. The implementation stays in
``pipeline_worker.validation`` (live, and pinned by worker/tests/test_profiles.py); this is only a
clearly-named facade so the terminal-check type has a home next to swe and common.
"""
from __future__ import annotations

from pathlib import Path


def problems(task_dir: str | Path) -> list[str]:
    """All terminalcraft-only structural check problems for a task folder. Empty == clean.
    Covers required files, private-folder COPY, curl/xz-utils, allowlist network per phase, template
    identity, contract files, and the instruction-facts list."""
    from ..validation import structural_problems  # lazy: validation imports worker service modules
    return structural_problems(Path(task_dir))
