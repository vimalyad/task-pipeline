from pathlib import Path

import pytest

from pipeline_worker import qareview


def finding(qid: str, status: str, title: str, severity: str | None = None, part: str = "Instruction",
            **fields: object) -> dict:
    return {"question_id": qid, "status": status, "title": title, "severity": severity, "part": part,
            "needs_human": False, "fix": "", "evidence": [], **fields}


def report(*findings: dict, decision: str = "ship") -> dict:
    return {"decision": decision, "reviewer": "codex", "cost_usd": 0.03, "seconds": 9.5,
            "findings": list(findings), "problems": {}}


@pytest.mark.parametrize(("severity", "decision", "expected"), [
    (None, "ship", "PASS"), ("low", "ship", "PASS"), ("moderate", "fix_first", "HOLD"), ("severe", "hold", "FAIL")])
def test_recommendation_follows_fixable_findings(severity, decision, expected):
    findings = [finding("I1", "fail", "Sample", severity)] if severity else []
    raw = qareview.to_raw(report(*findings, decision=decision))
    assert raw["recommendation"] == expected
    assert raw["qa_review"]["decision"] == decision


def test_a_finding_only_a_person_can_resolve_does_not_block():
    raw = qareview.to_raw(report(finding("I1", "fail", "Needs a signature", "severe", needs_human=True), decision="hold"))
    assert raw["recommendation"] == "PASS" and raw["qa_review"]["decision"] == "hold"
    assert raw["areas"]["qa_instruction"]["verdict"] == "CONCERN"


def test_a_failed_finding_without_severity_counts_as_moderate():
    raw = qareview.to_raw(report(finding("V2", "fail", "Too strict", None, part="Evaluation")))
    assert raw["qa_review"]["counts"]["moderate"] == 1
    assert raw["required_fixes"][0]["severity"] == "major" and raw["recommendation"] == "HOLD"


def test_required_fixes_and_worst_verdict_per_part():
    evidence = [{"path": "sample", "quote": quote} for quote in ("x" * 330, "second", "y" * 320, "fourth")]
    qa = report(finding("I1", "fail", "Wrong total", "moderate", fix="Recount rows"),
                finding("I2", "fail", "Empty table", "severe", evidence=evidence),
                finding("I3", "fail", "Spelling", "low", fix="Correct label"),
                finding("V3", "fail", "Rounding", "moderate", part="Reference solution"), decision="hold")
    raw = qareview.to_raw(qa)
    assert raw["recommendation"] == "FAIL"
    assert raw["areas"] == {"qa_instruction": {"verdict": "FAIL", "evidence": "Wrong total | Empty table | Spelling"},
                            "qa_reference_solution": {"verdict": "CONCERN", "evidence": "Rounding"}}
    assert raw["required_fixes"] == [
        {"fix": "[I1] Recount rows", "area": "qa_instruction", "severity": "major", "evidence": ""},
        {"fix": "[I2] Empty table", "area": "qa_instruction", "severity": "critical",
         "evidence": " | ".join(["sample: " + "x" * 292, "sample: second", "sample: " + "y" * 292])},
        {"fix": "[V3] Rounding", "area": "qa_reference_solution", "severity": "major", "evidence": ""}]
    assert raw["optional"] == ["[I3] Correct label"]
    assert raw["human_required"] == []
    assert raw["qa_review"] == {"decision": "hold", "counts": {"severe": 1, "moderate": 2, "low": 1, "unknown": 0},
                                "unknown": [], "reviewer": "codex", "cost_usd": 0.03, "seconds": 9.5}


@pytest.mark.parametrize("severity", ["severe", "moderate", "low"])
def test_human_fixes_take_precedence_at_every_severity(severity):
    raw = qareview.to_raw(report(finding("I1", "fail", "Pick a unit", severity, needs_human=True)))
    assert raw["human_required"] == ["[I1] Pick a unit"]
    assert raw["required_fixes"] == raw["optional"] == []
    assert raw["qa_review"]["counts"][severity] == 1
    assert raw["areas"]["qa_instruction"]["verdict"] == "CONCERN"
    assert raw["recommendation"] == "PASS"


def test_to_report_keeps_qa_review_parts_and_the_pipeline_checks(tmp_path):
    try:
        from pipeline_worker import qc  # noqa: F401  (needs the pipeline host's configuration)
    except Exception:
        pytest.skip("needs the pipeline host")
    qa = report(finding("V2", "fail", "Too strict", "moderate", part="Evaluation"), decision="fix_first")
    out = qareview.to_report(qa, tmp_path, tmp_path / "report.json")
    assert set(out["areas"]) == {"qa_evaluation", "authorship", "data_sourcing"}
    assert out["areas"]["authorship"]["verdict"] == out["areas"]["data_sourcing"]["verdict"] == "PASS"
    assert out["recommendation"] == "HOLD" and out["required_fixes"][0]["area"] == "qa_evaluation"
    assert out["qa_review"]["report_path"] == str(tmp_path / "report.json")


def test_pass_unknown_and_not_applicable():
    raw = qareview.to_raw(report(finding("I1", "unknown", "Sample missing", needs_human=True),
                                 finding("I2", "pass", "Matches sample"),
                                 finding("V3", "not_applicable", "No table", part="Reference solution")))
    assert raw["areas"] == {part: {"verdict": "PASS", "evidence": ""} for part in ("qa_instruction", "qa_reference_solution")}
    assert raw["required_fixes"] == raw["optional"] == raw["human_required"] == []
    assert raw["qa_review"]["unknown"] == ["[I1] Sample missing"]
    assert raw["qa_review"]["counts"] == {"severe": 0, "moderate": 0, "low": 0, "unknown": 1}


def test_low_failure_and_short_area_evidence():
    title = "x" * 600
    raw = qareview.to_raw(report(finding("I1", "fail", title, "low")))
    assert raw["areas"]["qa_instruction"] == {"verdict": "CONCERN", "evidence": title[:500]}
    assert raw["optional"] == ["[I1] " + title]


def test_missing_and_unreadable_reports():
    assert "no report.json" in qareview.crash_reason(None)
    for invalid in ({}, {"findings": "broken"}, {"findings": [None]}, {"findings": [], "decision": []}):
        assert "unreadable" in qareview.crash_reason(invalid).lower()


def test_only_exact_unknown_marker_means_crash():
    marker = "The reviewer's answer could not be used."
    qa = report(finding("I1", "unknown", marker + " Extra"), finding("I2", "pass", marker))
    qa["problems"] = {"Instruction": ["sample warning"]}
    assert qareview.crash_reason(qa) is None
    qa["findings"][0]["title"] = marker
    assert qareview.crash_reason(qa) == "qa-review crashed (Instruction): sample warning"
    qa["problems"] = {}
    assert qareview.crash_reason(qa) == "qa-review crashed (Instruction)"
    qa["problems"] = {"Instruction": 1}
    assert "unreadable" in qareview.crash_reason(qa)


def test_timeout_beyond_truncated_problem_text():
    marker = "The reviewer's answer could not be used."
    qa = report(finding("I1", "unknown", marker), finding("I2", "unknown", marker),
                finding("V3", "unknown", marker, part="Reference solution"))
    qa["problems"] = {"Instruction": ["first\n" + "x" * 400], "Reference solution": ["TimeoutExpired"]}
    assert qareview.crash_reason(qa) == "qa-review timed out (Instruction, Reference solution): first " + "x" * 294


def test_compare_shadow_results():
    ours = {"recommendation": "HOLD", "required_fixes": [{}],
            "areas": {"a": {"verdict": "FAIL"}, "b": {"verdict": "CONCERN"}}}
    theirs = {"recommendation": "FAIL", "required_fixes": [], "areas": {}}
    assert qareview.compare(ours, theirs) == {
        "ours": {"recommendation": "HOLD", "required_fixes": 1, "blocking": True, "areas_failed": ["a"]},
        "theirs": {"recommendation": "FAIL", "required_fixes": 0, "blocking": True, "areas_failed": []}, "agree": False}
    assert not qareview.compare(ours, theirs, block_on=["FAIL"])["ours"]["blocking"]
    assert not qareview.compare(ours, theirs, block_on=[])["theirs"]["blocking"]
    theirs["recommendation"] = "HOLD"
    comparison = qareview.compare(ours, theirs)
    assert comparison["agree"] and not comparison["theirs"]["blocking"]
    ours["recommendation"] = "PASS"
    assert not qareview.compare(ours, theirs)["ours"]["blocking"]


def test_settings_defaults_and_overrides():
    assert qareview.settings({}) == {"qa_review": "off", "qa_review_dir": "", "qa_review_commit": "",
                                     "qa_review_reviewer": "claude", "qa_review_model": "claude-opus-5-5",
                                     "qa_review_timeout_min": 40, "qa_review_runs": 1}
    qc = {"qa_review": "on", "qa_review_dir": "/check", "qa_review_commit": "a" * 40, "qa_review_reviewer": "codex",
          "qa_review_model": "sample", "qa_review_timeout_min": 15, "qa_review_runs": 2}
    assert qareview.settings({"qc": qc}) == qc


@pytest.mark.parametrize(("mode", "runs", "timeout", "expected"), [
    ("shadow", 0, 150, ("shadow", 1, 120)), ("other", 7, 2, ("off", 5, 5)),
    ("on", "bad", None, ("on", 1, 40))])
def test_settings_validation(mode, runs, timeout, expected):
    cfg = qareview.settings({"qc": {"qa_review": mode, "qa_review_reviewer": "other",
                                    "qa_review_runs": runs, "qa_review_timeout_min": timeout}})
    assert (cfg["qa_review"], cfg["qa_review_runs"], cfg["qa_review_timeout_min"]) == expected
    assert cfg["qa_review_reviewer"] == "claude"


@pytest.mark.parametrize("commit", ["", "../sample", "A" * 40, "a" * 39, "a" * 41, "g" * 40])
def test_invalid_checker_commit(tmp_path, commit):
    with pytest.raises(ValueError, match="SHA"):
        qareview.checker_dir(tmp_path, commit)


def test_checker_installation(tmp_path: Path):
    commit = "abcde12345" * 4
    install = tmp_path / "checkers" / commit
    (install / "qa_review").mkdir(parents=True)
    marker = install / ".commit"
    marker.write_text(commit)
    with pytest.raises(ValueError):
        qareview.checker_dir(tmp_path, commit)
    (install / "qa_review" / "cli.py").touch()
    assert qareview.checker_dir(tmp_path, commit) == install
    marker.write_text(commit + "\n")
    assert qareview.checker_dir(tmp_path, commit) == install
    marker.write_text("0" * 40)
    with pytest.raises(ValueError):
        qareview.checker_dir(tmp_path, commit)
    marker.unlink()
    with pytest.raises(ValueError):
        qareview.checker_dir(tmp_path, commit)


def test_policy_order_and_missing_files(tmp_path: Path):
    folder = tmp_path / "policies"
    folder.mkdir()
    common = folder / "common.md"
    profile = folder / "2-sample.md"
    assert qareview.policies(tmp_path, "2-sample") == []
    profile.touch()
    assert qareview.policies(tmp_path, "2-sample") == [profile]
    common.touch()
    assert qareview.policies(tmp_path, "2-sample") == [common, profile]
    assert qareview.policies(tmp_path, "common") == [common]
    (folder / "folder.md").mkdir()
    assert qareview.policies(tmp_path, "folder") == [common]


@pytest.mark.parametrize("profile", ["", "../outside", "/absolute", "Sample", "-sample", "a_b", "a/b", "a\n"])
def test_invalid_profile(tmp_path, profile):
    with pytest.raises(ValueError):
        qareview.policies(tmp_path, profile)


def test_checker_argv():
    start = ["python", "-c", "import sys; from qa_review.cli import main; sys.exit(main())", "task dir"]
    flags = ["--reviewer", "claude", "--model", "sample", "--out", "out dir"]
    assert qareview.argv("python", "task dir", "out dir", [], "claude", "sample", 1, None) == start + flags
    args = qareview.argv("python", "task dir", "out dir", ["a", "b c"], "claude", "sample", 3, 10)
    assert args == start + ["--policy", "a", "--policy", "b c"] + flags + ["--runs", "3", "--timeout", "10"]
    args = qareview.argv("python", "task dir", "out dir", [], "claude", "sample", 1, 5, "previous", ["t 1", "t2"])
    assert args == start + flags + ["--timeout", "5", "--resume", "previous", "--traces", "t 1", "t2"]
