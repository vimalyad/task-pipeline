import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).resolve().parents[1]
if str(WORKER) not in sys.path:
    sys.path.insert(0, str(WORKER))
TEMPLATE = Path(__file__).resolve().parent / "fixtures" / "swe-template"


@pytest.fixture(autouse=True)
def _swe_scratch(tmp_path_factory, monkeypatch):
    """swe code writes its work dirs, data and study drafts under HOME; tests keep all of that in a temp dir and use
    a synthetic task template."""
    root = tmp_path_factory.mktemp("swe-home")
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setattr("pipeline_worker.swe.common.WORK_ROOT", root / "helix-work")
    monkeypatch.setenv("PIPELINE_SWE_DATA", str(root / "data"))
    monkeypatch.setenv("PIPELINE_SWE_TEMPLATE", str(TEMPLATE))
    yield root
