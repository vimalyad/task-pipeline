"""Tests for HelixConnector. The helix CLI is faked via an injectable runner (no device/network)."""
import json

from pipeline_worker.platforms import (Capability, HelixConnector, call, conformance_problems,
                                        load_profile)


class Proc:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def make(responses):
    """responses: dict mapping a argv-substring to a Proc (or callable argv->Proc)."""
    calls = []

    def runner(argv):
        calls.append(argv)
        joined = " ".join(argv)
        for key, resp in responses.items():
            if key in joined:
                return resp(argv) if callable(resp) else resp
        return Proc("", 0)

    runner.calls = calls
    return runner


def test_conforms_to_connector_protocol():
    assert conformance_problems(HelixConnector(runner=lambda a: Proc())) == []


def test_capabilities_are_the_auto_set():
    caps = HelixConnector(runner=lambda a: Proc()).capabilities()
    assert Capability.DOWNLOAD in caps and Capability.UPLOAD in caps and Capability.CHECKS in caps
    # human-gated / no-CLI actions are NOT declared -> they become desk items via call()
    assert Capability.SUBMIT not in caps and Capability.CLAIM not in caps and Capability.RUN_EVAL not in caps


def test_list_ideas_parses_and_limits():
    rows = [{"idea_ref": "i1", "title": "a"}, {"idea_ref": "i2", "title": "b"}, {"idea_ref": "i3"}]
    c = HelixConnector(runner=make({"task list": Proc(json.dumps({"tasks": rows}))}))
    out = c.list_ideas(limit=2)
    assert [r["idea_ref"] for r in out] == ["i1", "i2"]


def test_checks_normalise_to_checkresult_with_blocking():
    payload = {"checks": [
        {"name": "Oracle", "status": "Passed"},
        {"name": "Test quality", "status": "Failed", "message": "obscurely named"},
        {"name": "Probes", "status": "Blocked"},
        {"name": "Some advisory", "status": "passed"},
    ]}
    c = HelixConnector(runner=make({"task checks": Proc(json.dumps(payload))}))
    results = {r.name: r for r in c.checks("t")}
    assert results["Oracle"].status == "passed" and results["Oracle"].blocking
    assert results["Test quality"].status == "failed" and results["Test quality"].blocks
    assert results["Probes"].status == "blocked"
    assert results["Some advisory"].blocking is False  # not in BLOCKING_GATES


def test_eval_results_normalise():
    payload = {"evaluation": [
        {"stage": "frontier", "model": "opus", "attempts": 4, "passes": 1, "fails": 3},
    ]}
    c = HelixConnector(runner=make({"task checks": Proc(json.dumps(payload))}))
    evs = c.eval_results("t")
    assert len(evs) == 1 and evs[0].stage == "frontier" and evs[0].model_class == "opus"
    assert evs[0].attempts == 4 and evs[0].passes == 1


def test_feedback_handles_dicts_and_strings():
    payload = {"feedback": [{"source": "reviewer", "text": "fix media"}, "do the rename", {"nope": 1}]}
    c = HelixConnector(runner=make({"task checks": Proc(json.dumps(payload))}))
    fb = c.feedback("t")
    assert len(fb) == 2 and all(p.who_can_act == "human" for p in fb)


def test_upload_returns_dict():
    c = HelixConnector(runner=make({"task upload": Proc(json.dumps({"task_ref": "x", "uploaded": True}))}))
    assert c.upload("/tmp/x")["uploaded"] is True


def test_download_creates_and_finds_folder(tmp_path):
    def runner(argv):
        if argv[:3] == ["helix", "task", "download"]:
            (tmp_path / "my-task").mkdir()
        return Proc("", 0)
    c = HelixConnector(runner=runner)
    out = c.download("my-task", tmp_path)
    assert out == tmp_path / "my-task"


def test_call_routes_human_action_to_desk():
    # DISPUTE is "human" in the swe profile -> call() returns a desk item regardless of capability.
    profile = load_profile("helix-swe-multimodal")
    c = HelixConnector(runner=lambda a: Proc())
    outcome = call(c, Capability.DISPUTE, "task-ref", "Test quality", "reason", actions=profile.actions)
    assert not outcome.done
    assert outcome.desk_item.kind == "action:dispute"


def test_call_gates_approve_action():
    # UPLOAD is "approve" and declared: unapproved -> desk item; approved -> runs.
    profile = load_profile("helix-swe-multimodal")
    c = HelixConnector(runner=make({"task upload": Proc(json.dumps({"uploaded": True}))}))
    pending = call(c, Capability.UPLOAD, "/tmp/x", actions=profile.actions)
    assert not pending.done and pending.desk_item.kind == "approve:upload"
    done = call(c, Capability.UPLOAD, "/tmp/x", actions=profile.actions, approved=True)
    assert done.done and done.value["uploaded"] is True


def test_call_runs_auto_capability():
    rows = [{"idea_ref": "i1", "title": "a"}]
    c = HelixConnector(runner=make({"task list": Proc(json.dumps(rows))}))
    profile = load_profile("helix-swe-multimodal")
    outcome = call(c, Capability.LIST_IDEAS, 10, actions=profile.actions)
    assert outcome.done
    assert outcome.value[0]["idea_ref"] == "i1"
