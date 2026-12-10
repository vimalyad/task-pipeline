"""Contract test of FakeConnector. assert_connector_contract is the part every real connector must pass too."""
import hashlib

import pytest

from pipeline_worker.platforms import (Capability, CheckResult, Connector, DeskItem, EvalResult, FakeConnector, ReviewPoint,
                                       call, conformance_problems, ladder_from_results, load_profile)
from pipeline_worker.platforms.contracts import RESULT_TYPES


def assert_connector_contract(connector):
    assert isinstance(connector, Connector)
    assert conformance_problems(connector) == []
    for cap in Capability:
        if cap not in connector.capabilities():
            out = call(connector, cap, "task-1")
            assert not out.done and out.value is None
            assert out.desk_item.kind == f"capability:{cap}" and out.desk_item.status == "open"


def tree(path):
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(path.rglob("*")) if p.is_file()}


def test_full_fake_round_trip(tmp_path):
    evals = [EvalResult("frontier", "opus", attempts=4, passes=1, fails=3),
             EvalResult("no_media", "opus", "strip_media", attempts=2, passes=0, fails=2),
             EvalResult("cheap", "haiku", attempts=4, passes=2, fails=2),
             EvalResult("cheap", "luna", attempts=4, passes=1, fails=2, errors=1)]
    fake = FakeConnector(eval_results={"task-1": evals},
                         feedback={"task-1": [ReviewPoint("reviewer", "Name the failing test in the media caption.", "human")]})
    assert_connector_contract(fake)

    task = call(fake, Capability.DOWNLOAD, "task-1", tmp_path).value
    assert (task / "task.toml").is_file()
    up = call(fake, "upload", task).value
    assert up["files"] == 2 and len(up["sha256"]) == 64
    run_id = call(fake, "run_eval", "task-1", "frontier").value
    assert fake.runs[run_id] == ("task-1", "frontier")

    for cap, args in [(Capability.CHECKS, ("task-1",)), (Capability.EVAL_RESULTS, ("task-1",)), (Capability.FEEDBACK, ("task-1",))]:
        values = call(fake, cap, *args).value
        assert values and all(isinstance(v, RESULT_TYPES[cap]) for v in values), cap
    assert not any(c.blocks for c in call(fake, "checks", "task-1").value)

    ladder = ladder_from_results(call(fake, "eval_results", "task-1").value)
    assert ladder["cheap"] == {"attempts": 8, "passes": 3, "fails": 4, "blocked": 0, "errors": 1}
    assert load_profile("helix-swe-multimodal").decide(ladder) == "READY"
    assert [c[0] for c in fake.calls] == ["download", "upload", "run_eval", "checks", "eval_results", "feedback", "checks",
                                         "eval_results"]


def test_checks_before_upload_fail_and_block():
    res = call(FakeConnector(), "checks", "never-uploaded").value
    assert [r.status for r in res] == ["failed"] and res[0].blocks


def test_no_capabilities_means_desk_items_not_errors(tmp_path):
    fake = FakeConnector(capabilities=[])
    assert_connector_contract(fake)
    items = [call(fake, cap, tmp_path / "pkg.zip").desk_item for cap in Capability]
    assert all(isinstance(i, DeskItem) for i in items)
    assert items[0].file_or_field.endswith("pkg.zip")
    assert fake.calls == []


def test_profile_keeps_person_only_actions_off_the_platform(tmp_path):
    helix = load_profile("helix-swe-multimodal")
    fake = FakeConnector()
    for cap in ("dispute", "message_agent"):
        out = call(fake, cap, "task-1", actions=helix.actions)
        assert out.desk_item.kind == f"action:{cap}", cap
    for cap in ("claim", "submit", "run_eval"):
        out = call(fake, cap, "task-1", actions=helix.actions)
        assert out.desk_item.kind == f"approve:{cap}", cap
    assert fake.calls == [] and fake.submitted == [] and fake.claimed == [] and fake.disputes == [] and fake.messages == []
    pkg = tmp_path / "task-1"
    pkg.mkdir()
    (pkg / "task.toml").write_text("x")
    assert call(fake, "upload", pkg, actions=helix.actions).desk_item.kind == "approve:upload"
    assert call(fake, "upload", pkg, actions=helix.actions, approved=True).done
    assert call(fake, "claim", "idea-1", actions=helix.actions, approved=True).done and fake.claimed


def test_approve_mode_waits_for_a_person(tmp_path):
    realm = load_profile("realm-terminalcraft")
    fake = FakeConnector()
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.txt").write_text("x")
    out = call(fake, "upload", pkg, actions=realm.actions)
    assert out.desk_item.kind == "approve:upload" and fake.uploads == {}
    assert call(fake, "upload", pkg, actions=realm.actions, approved=True).done and "pkg" in fake.uploads


def test_author_records_a_session_and_edits_nothing(tmp_path):
    task = tmp_path / "task"
    (task / "environment" / "media").mkdir(parents=True)
    (task / "instruction.md").write_text("human text\n")
    (task / "environment" / "media" / "bug.png").write_bytes(b"\x89PNG")
    before = tree(task)
    fake = FakeConnector()
    s = call(fake, "author", task, "Reply with the task name. Do not edit any file.").value
    assert s["uploaded"] and s["session_id"] in [x["session_id"] for x in fake.sessions]
    assert tree(task) == before


def test_declared_but_missing_method_is_a_contract_error():
    class Broken:
        platform = "broken"

        def capabilities(self):
            return frozenset({Capability.UPLOAD})

    assert conformance_problems(Broken()) == ["declares upload but has no callable upload()"]
    with pytest.raises(TypeError):
        call(Broken(), "upload", "x")
    with pytest.raises(ValueError):
        call(FakeConnector(), "upload", "x", actions={"upload": "maybe"})
    with pytest.raises(ValueError):
        call(FakeConnector(), "teleport", "x")


def test_result_types_validate():
    with pytest.raises(ValueError):
        CheckResult("x", "green", True)
    with pytest.raises(ValueError):
        EvalResult("frontier", "opus", attempts=2, passes=3)
    with pytest.raises(ValueError):
        EvalResult("frontier", "opus", attempts=-1)
    with pytest.raises(ValueError):
        ReviewPoint("reviewer", "text", "robot")
    with pytest.raises(ValueError):
        DeskItem("capability:upload", "x", status="pending")
    assert CheckResult("x", "failed", True).blocks
    assert not CheckResult("x", "failed", False).blocks
    assert not CheckResult("x", "skipped", True).blocks
    assert CheckResult("x", "passed", True).to_dict()["status"] == "passed"
