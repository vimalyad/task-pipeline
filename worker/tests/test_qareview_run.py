"""The qa-review shadow run: when it starts, what it records, and that it never raises into the QC step."""
import asyncio
import json
from pathlib import Path

import pytest

try:
    from pipeline_worker import qareview_run
except Exception:      # needs the pipeline host's configuration
    pytest.skip("needs the pipeline host", allow_module_level=True)

COMMIT = "ab" * 20


def settings(mode="shadow", commit=COMMIT, base=""):
    return {"qa_review": mode, "qa_review_commit": commit, "qa_review_dir": base, "qa_review_reviewer": "claude",
            "qa_review_model": "claude-opus-5-5", "qa_review_timeout_min": 40, "qa_review_runs": 1}


@pytest.fixture
def events(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(qareview_run, "emit", lambda type_, fid, v, **p: seen.append((type_, fid, v, p)))
    monkeypatch.setattr(qareview_run, "STORE", tmp_path / "store")
    return seen


@pytest.mark.parametrize("st", [settings(mode="off"), settings(commit="")])
def test_nothing_starts_when_turned_off(monkeypatch, events, tmp_path, st):
    monkeypatch.setattr(qareview_run.qareview, "settings", lambda: st)
    assert qareview_run.launch(tmp_path, "fam", 1, "pre-ladder", "s", {}, "", ["FAIL"]) is None
    assert events == []


def test_a_review_that_cannot_start_is_recorded_not_raised(monkeypatch, events, tmp_path):
    monkeypatch.setattr(qareview_run.qareview, "settings", lambda: settings(base=str(tmp_path / "missing")))
    monkeypatch.setattr(qareview_run, "family_profile", lambda fid: "realm-terminalcraft")
    monkeypatch.setattr(qareview_run.gateway, "configured", lambda: True)
    monkeypatch.setattr(qareview_run.sandbox, "required", lambda: True)
    assert qareview_run.launch(tmp_path, "fam", 2, "pre-ladder", "s", {}, "", ["FAIL"]) is None
    [(kind, fid, v, payload)] = events
    assert (kind, fid, v) == ("qc.shadow", "fam", 2)
    assert "checker" in payload["error"].lower() and payload["out"].endswith("qa-review/v2-pre-ladder-s")


class FakeRun:
    def __init__(self, local, report):
        self._local, self._report, self.cleaned = local, report, False

    async def run(self, argv, **kw):
        out = Path(kw["out_path"]).with_suffix("")
        if self._report is not None:
            (out / "report.json").write_text(json.dumps(self._report))
        return 0, False

    def sync(self):
        return []

    def local(self, idx):
        return self._local

    def cleanup(self):
        self.cleaned = True


def prepared(tmp_path, report):
    out = tmp_path / "store" / "qc" / "fam" / "qa-review" / "v1-pre-ladder-s"
    out.mkdir(parents=True)
    run = FakeRun(tmp_path / "task", report)
    (tmp_path / "task").mkdir()
    return qareview_run.Prepared(run, ["python"], out, 40, {"phase": "pre-ladder", "model": "claude-opus-5-5"})


def test_a_finished_review_is_mapped_compared_and_recorded(monkeypatch, events, tmp_path):
    monkeypatch.setattr(qareview_run.agents, "claude_env", lambda prov: ({}, {}))
    qa = {"decision": "fix_first", "cost_usd": 0.5, "seconds": 3, "reviewer": "claude", "problems": {},
          "findings": [{"question_id": "V2", "status": "fail", "title": "Too strict", "severity": "moderate",
                        "part": "Evaluation", "needs_human": False, "fix": "Accept either order", "evidence": []}]}
    p = prepared(tmp_path, qa)
    ours = {"recommendation": "PASS", "required_fixes": [], "areas": {}}
    asyncio.run(qareview_run._shadow(p, "fam", 1, ours, "ours.json", ["FAIL", "HOLD"]))
    assert p.run.cleaned
    kinds = [e[0] for e in events]
    assert kinds == ["cost.recorded", "qc.shadow"]
    shadow = events[-1][3]
    assert shadow["recommendation"] == "HOLD" and shadow["decision"] == "fix_first"
    assert shadow["compare"]["agree"] is False and shadow["compare"]["theirs"]["blocking"] is True
    saved = json.loads(Path(shadow["report_path"]).read_text())
    assert saved["required_fixes"][0]["fix"] == "[V2] Accept either order"


def test_results_come_back_without_the_checker_scratch(monkeypatch, tmp_path):
    monkeypatch.setattr(qareview_run.agents, "claude_env", lambda prov: ({}, {}))
    qa = {"decision": "ship", "findings": [], "problems": {}}
    p = prepared(tmp_path, None)
    synced = tmp_path / "synced"
    (synced / "test-work" / "venv" / "bin").mkdir(parents=True)
    (synced / "test-work" / "venv" / "bin" / "python3").symlink_to("/only/inside/the/sandbox")
    (synced / "report.json").write_text(json.dumps(qa))
    p.synced = synced
    error, got = asyncio.run(qareview_run._review(p, "fam"))
    assert error is None and got == qa
    assert (p.out / "report.json").exists() and not (p.out / "test-work").exists() and not synced.exists()


def test_a_crashed_review_is_recorded_with_its_reason(monkeypatch, events, tmp_path):
    monkeypatch.setattr(qareview_run.agents, "claude_env", lambda prov: ({}, {}))
    p = prepared(tmp_path, None)
    asyncio.run(qareview_run._shadow(p, "fam", 1, {}, "ours.json", ["FAIL"]))
    [(kind, _, _, payload)] = events
    assert kind == "qc.shadow" and "no report.json" in payload["error"] and p.run.cleaned
