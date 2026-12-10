"""Check layer, split by task type so the three kinds are differentiable at a glance.

    checks/common.py     -- checks that apply to BOTH task types (shared) + the type dispatcher
    checks/swe.py        -- swe_multimodal-only checks (grading IDs, media)
    checks/terminal.py   -- terminalcraft-only checks (structure, template, network)

Each module exposes ``problems(...) -> list[str]`` (empty == clean). These are thin aggregators over
the real implementations (``pipeline_worker.swe.*`` and ``pipeline_worker.validation``); they move no
live code, they just give the three check types one named home each.

Dispatch by profile:  ``checks.common.run(task_dir, profile)`` runs the shared checks plus the
type-specific checks for that profile's kind, and returns a typed report.
"""
from . import common, swe, terminal

__all__ = ["common", "swe", "terminal"]
