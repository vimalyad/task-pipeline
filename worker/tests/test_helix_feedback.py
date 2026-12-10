import json

import pytest

from pipeline_worker.platforms.results import DeskItem, ReviewPoint
from pipeline_worker.swe import cli
from pipeline_worker.swe.feedback import IntakeError, report


def check(name="shape", state="failed", diagnostic="Expected an empty list", *, stage="checks", group="Example"):
    return {"check_name": name, "group_name": group, "state": state, "diagnostic": diagnostic, "stage": stage}


def snapshot(*rows, state="finished"):
    return {"schema": 1, "stage": "all", "runs": [{"state": state, "checks": list(rows)}]}


def save(tmp_path, body, name="saved.json"):
    path = tmp_path / name
    path.write_text(json.dumps(body))
    return path


def test_latest_snapshot_has_human_only_items_and_full_evidence(tmp_path):
    diagnostic = "Inspect the saved error details\n" + "z" * 2100
    data = snapshot(check(), check("working", "passed"), check("optional", "skipped"),
                    check("Leakage", "blocked", "Missing prerequisite", group="Probes"),
                    check("summary", "errored", diagnostic))
    data["runs"].insert(0, snapshot(check("old"))["runs"][0])
    result = report("example-task", checks=save(tmp_path, {"ok": True, "code": "OK", "data": data}))
    assert result["desk_source"] == "platform:helix"
    assert result["unique_results"] == {"checks": 5}
    items = [DeskItem(**item) for item in result["items"]]
    assert len(items) == 3
    by_status = {item.details["check_status"]: item for item in items}
    assert by_status["blocked"].details["blocking"] is False
    assert "Missing prerequisite" in by_status["blocked"].evidence
    assert by_status["failed"].details["blocking"] is True
    assert diagnostic in by_status["error"].evidence
    assert "Review the check error" in by_status["error"].details["next_step"]
    for item in items:
        assert item.kind == "human_only:review_feedback" and item.status == "open"
        assert item.details["who_can_act"] == ReviewPoint(**item.details["review_point"]).who_can_act == "human"


def test_check_identity_ignores_run_state_changes_in_evidence_and_row_order(tmp_path):
    one, two = check(diagnostic="second"), check(diagnostic="first")
    other_stage = check(stage="oracle")
    path = save(tmp_path, snapshot(one, two, other_stage))
    before = report("example", checks=path)
    assert len(before["items"]) == 2
    first, second = before["items"]
    assert first["file_or_field"] != second["file_or_field"]
    assert first["evidence"].endswith("first\nsecond")
    data = snapshot(other_stage, two, one, two)
    data["runs"][0]["check_run_id"] = "synthetic-new-run"
    assert report("example", checks=save(tmp_path, data)) == before
    after = report("example", checks=save(tmp_path, snapshot(check(state="blocked", diagnostic="changed"))))
    assert after["items"][0]["file_or_field"] == first["file_or_field"]
    assert after["items"][0]["evidence"] != first["evidence"]
    assert report("other", checks=path)["items"][0]["file_or_field"] != first["file_or_field"]


def test_check_key_uses_group_and_name_as_separate_parts(tmp_path):
    data = snapshot(check("b/c", group="a"), check("c", group="a/b"))
    items = report("example", checks=save(tmp_path, data))["items"]
    assert len({item["file_or_field"] for item in items}) == 2


def test_feedback_deduplicates_ignoring_line_endings_and_known_input_routing(tmp_path):
    point = ReviewPoint("reviewer", "Explain the empty state.\nInclude an example.", "human").to_dict()
    duplicate = {**point, "source": " reviewer ", "text": " " + point["text"].replace("\n", "\r\n") + " ",
                 "who_can_act": "agent"}
    different = {**point, "source": "another reviewer"}
    path = save(tmp_path, [point, duplicate, different])
    before = report("example", feedback=path)
    assert before["unique_results"] == {"feedback": 2}
    first, second = before["items"]
    assert first["file_or_field"] != second["file_or_field"]
    assert second["details"]["review_point"] == point
    assert report("example", feedback=save(tmp_path, [different, duplicate])) == before
    edited = report("example", feedback=save(tmp_path, [{**point, "text": "Clarify the heading"}]))
    assert edited["items"][0]["file_or_field"] not in {first["file_or_field"], second["file_or_field"]}


@pytest.mark.parametrize(("body", "message"), [
    ({"ok": False, "code": "EXAMPLE_ERROR", "message": "Snapshot unavailable"}, "EXAMPLE_ERROR.*Snapshot unavailable"),
    ({"ok": 1, "code": "OK", "data": snapshot(check())}, "did not succeed"),
    ({**snapshot(check()), "schema": True}, "expected schema 1"),
    ({**snapshot(check()), "stage": "checks"}, "expected an all-stage snapshot"),
    ({**snapshot(check()), "runs": []}, "expected at least one saved run"),
    (snapshot(), "expected at least one check"),
    (snapshot(check(), state="pending"), "expected a finished run.*pending"),
    (snapshot(check(state="new-state")), "unknown check state 'new-state'"),
    (snapshot(check(state=[])), "unknown check state"),
    (snapshot(check(name=" ")), "check_name: expected a non-empty string"),
    (snapshot(check(diagnostic={})), "diagnostic: expected a string"),
    (snapshot(check(), check(state="passed")), "conflicting states"),
])
def test_bad_check_input_fails_closed(tmp_path, body, message):
    with pytest.raises(IntakeError, match=message):
        report("example", checks=save(tmp_path, body))


@pytest.mark.parametrize(("body", "message"), [
    ({}, "expected a JSON array"),
    ([{"source": "reviewer"}], "expected exactly source, text and who_can_act"),
    ([{"source": "reviewer", "text": "a note", "who_can_act": "unknown"}], "expected a known ReviewPoint route"),
    ([{"source": "", "text": "a note", "who_can_act": "human"}], "source: expected a non-empty string"),
])
def test_bad_feedback_fails_closed(tmp_path, body, message):
    with pytest.raises(IntakeError, match=message):
        report("example", feedback=save(tmp_path, body))


def test_cli_is_local_and_reports_no_partial_results(tmp_path, capsys, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("the offline command must not initialize a connector, load a profile or start a process")

    monkeypatch.setattr(cli, "_connector", unexpected)
    monkeypatch.setattr(cli, "_profile", unexpected)
    monkeypatch.setattr("subprocess.Popen", unexpected)
    checks = save(tmp_path, snapshot(check()), "checks.json")
    feedback = save(tmp_path, [ReviewPoint("reviewer", "Check the label", "human").to_dict()], "feedback.json")
    args = ["feedback", "--task", "example", "--checks", str(checks), "--feedback", str(feedback)]
    assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert not err
    result = json.loads(out)
    assert result["unique_results"] == {"checks": 1, "feedback": 1}
    assert len(result["items"]) == 2
    assert [p.name for p in sorted(tmp_path.iterdir())] == ["checks.json", "feedback.json"]

    for invalid, error in [('{"a":', "line 1, column"), ('{"a": 1, "a": 2}', "duplicate JSON key"),
                           ('[NaN]', "invalid JSON constant")]:
        feedback.write_text(invalid)
        assert cli.main(args) == 2
        out, err = capsys.readouterr()
        assert not out and str(feedback) in err and error in err
    feedback.unlink()
    assert cli.main(args) == 2
    out, err = capsys.readouterr()
    assert not out and str(feedback) in err and "regular JSON file" in err


def test_empty_feedback_is_distinct_from_missing_input(tmp_path):
    assert report("example", feedback=save(tmp_path, []))["items"] == []
    with pytest.raises(IntakeError, match="provide --checks"):
        report("example")
    with pytest.raises(IntakeError, match="stable task label"):
        report("../example", feedback=save(tmp_path, []))


def test_incomplete_latest_run_does_not_fall_back(tmp_path):
    data = snapshot(check())
    data["runs"].append({"state": "pending", "checks": []})
    with pytest.raises(IntakeError, match="expected a finished run"):
        report("example", checks=save(tmp_path, data))


def test_clean_snapshot_is_a_successful_empty_report(tmp_path):
    path = save(tmp_path, snapshot(check("fine", "passed"), check("optional", "skipped")))
    result = report("example", checks=path)
    assert result["unique_results"] == {"checks": 2}
    assert result["items"] == []
