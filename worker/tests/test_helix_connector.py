"""HelixConnector against synthetic CLI answers that keep the real envelope and field structure (every value replaced).
The helix binary is faked through the injectable runner: no device, account or network."""
import json
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.platforms import Capability, HelixConnector, call, conformance_problems, load_profile
from pipeline_worker.platforms.helix import (HelixCLIError, checks_from_cli, evals_from_cli, feedback_from_cli,
                                              redact_account)
from pipeline_worker.swe.study import StudyGuardError

from tests.test_fake_connector import assert_connector_contract

FIX = Path(__file__).parent / "fixtures" / "helix"
PROFILE = load_profile("helix-swe-multimodal")


class FakeCLI:
    """Answers like the helix binary from the fixtures; records every argv."""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, argv, cwd, timeout):
        self.calls.append((list(argv), cwd))
        key = " ".join(a for a in argv[1:] if not a.startswith("--") and a != "json")
        for prefix, fixture in self.answers.items():
            if key.startswith(prefix):
                return subprocess.CompletedProcess(argv, 0, (FIX / fixture).read_text(), "")
        body = {"ok": True, "code": "OK", "message": "done", "data": {"echo": argv[1:]}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")


def connector(tmp_path, **answers):
    cli = FakeCLI({"status": "status.json", "task list": "task-list.json", "task status": "task-status.json",
                   "task checks list": "checks-list.json", **answers})
    return HelixConnector(binary="/bin/helix", runner=cli, log_path=tmp_path / "calls.jsonl"), cli


def test_conforms_and_declares_only_what_the_cli_can_do(tmp_path):
    c, _ = connector(tmp_path)
    assert conformance_problems(c) == []
    assert_connector_contract(c)
    caps = c.capabilities()
    assert {Capability.CLAIM, Capability.SUBMIT, Capability.DISPUTE, Capability.MESSAGE_AGENT,
            Capability.LIST_IDEAS}.isdisjoint(caps)
    assert caps == {Capability.DOWNLOAD, Capability.REFERENCES, Capability.UPLOAD, Capability.CHECKS,
                    Capability.EVAL_RESULTS, Capability.FEEDBACK, Capability.RUN_EVAL, Capability.AUTHOR,
                    Capability.STATUS}


def test_person_only_and_missing_actions_become_desk_items(tmp_path):
    c, cli = connector(tmp_path)
    for cap in ("claim", "submit", "list_ideas"):
        out = call(c, cap, "some-task", actions=PROFILE.actions, approved=True)
        assert out.desk_item.kind == f"capability:{cap}"
    out = call(c, Capability.DISPUTE, "task-ref", "Group B/Check three", "reason", actions=PROFILE.actions)
    assert not out.done and out.desk_item.kind == "action:dispute"
    assert cli.calls == []


def test_every_call_asks_for_json_and_is_logged_without_the_account(tmp_path):
    c, cli = connector(tmp_path)
    st = call(c, Capability.STATUS, None, actions=PROFILE.actions)
    assert st.done and st.value["state"] == "healthy" and st.value["account"]["email"] == "<redacted>"
    tasks = c.list_tasks()
    assert tasks[0]["pipeline"] == "swe_multimodal"
    assert all(argv[-2:] == ["--output", "json"] for argv, _ in cli.calls)
    assert cli.calls[1][0][1:4] == ["task", "list", "--pipeline"]
    log = (tmp_path / "calls.jsonl").read_text().splitlines()
    assert len(log) == 2 and all(json.loads(line)["ok"] for line in log)


def test_fixtures_are_synthetic():
    for f in FIX.glob("*.json"):
        text = f.read_text()
        assert "@" not in text and "/home/coder" not in text, f
        assert "micro1" not in text, f
    status = json.loads((FIX / "status.json").read_text())["data"]
    assert status["account"]["user_id"] == "<redacted>" and status["installation"]["installation_id"] == "<redacted>"


def test_redact_account_masks_nested_ids_and_emails():
    out = redact_account({"a": {"email": "x@y.io", "user_id": "u1", "note": "mail me at z@q.org"}, "keep": 1})
    assert out == {"a": {"email": "<redacted>", "user_id": "<redacted>", "note": "mail me at <email>"}, "keep": 1}


def test_checks_are_normalised_with_blocking(tmp_path):
    c, cli = connector(tmp_path)
    res = c.checks("demo-task")
    assert len(res) == 9
    by = {r.name: r for r in res}
    assert by["Oracle/Oracle"].status == "passed" and by["Oracle/Oracle"].blocking
    assert by["Group B/Check three"].status == "failed" and by["Group B/Check three"].blocks
    assert by["Group B/Check four"].status == "skipped" and not by["Group B/Check four"].blocks
    assert by["Probes/Ablation"].status == "blocked" and by["Probes/Ablation"].blocking
    assert not by["Probes/Gameability"].blocking and not by["Probes/Leakage"].blocking
    assert cli.calls[0][0][1:6] == ["task", "checks", "list", "demo-task", "--stage"]


def test_feedback_is_the_diagnostics_of_checks_that_did_not_pass(tmp_path):
    c, _ = connector(tmp_path)
    fb = c.feedback("demo-task")
    assert {p.source for p in fb} == {"helix:Group B/Check three", "helix:Probes/Gameability", "helix:Probes/Altsolve",
                                     "helix:Probes/Leakage", "helix:Probes/Ablation"}
    assert all(p.who_can_act == "human" for p in fb)
    assert any("Synthetic failure." in p.text for p in fb)
    assert feedback_from_cli({"runs": []}) == []


def test_eval_results_group_attempts_by_stage():
    data = {"runs": [{"checks": [{"attempts": [
        {"evaluation_stage": "Frontier", "outcome": "scored_success"},
        {"evaluation_stage": "Frontier", "outcome": "scored_failure"},
        {"evaluation_stage": "Cheap", "outcome": "infrastructure_error"},
        {"evaluation_stage": None, "outcome": "scored_success"}]}]}]}
    ev = {e.stage: e for e in evals_from_cli(data)}
    assert ev["frontier"].attempts == 2 and ev["frontier"].passes == 1 and ev["frontier"].fails == 1
    assert ev["cheap"].errors == 1
    assert evals_from_cli(json.loads((FIX / "checks-list.json").read_text())["data"]) == []


def test_upload_waits_for_approval_and_refuses_study_drafts(tmp_path):
    c, cli = connector(tmp_path)
    task = tmp_path / "task"
    (task / "environment").mkdir(parents=True)
    (task / "task.toml").write_text("x")
    out = call(c, "upload", task, actions=PROFILE.actions)
    assert out.desk_item.kind == "approve:upload" and cli.calls == []
    (task / "notes.md").write_text("Study draft, not for submission\n\nhello\n")
    with pytest.raises(StudyGuardError):
        call(c, "upload", task, actions=PROFILE.actions, approved=True)
    assert cli.calls == []
    (task / "notes.md").unlink()
    done = call(c, "upload", task, actions=PROFILE.actions, approved=True)
    assert done.done and cli.calls[-1][0][1:3] == ["task", "upload"] and cli.calls[-1][1] == task
    assert "--allow-deletes" not in cli.calls[-1][0] and "--allow-other-author" not in cli.calls[-1][0]


def test_download_returns_the_folder_the_cli_reports(tmp_path):
    def answer(argv, cwd, timeout):
        body = {"ok": True, "code": "OK", "message": "downloaded", "data": {"path": str(tmp_path / "my-task")}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")
    c = HelixConnector(binary="/bin/helix", runner=answer, log_path=None)
    out = call(c, Capability.DOWNLOAD, "my-task", tmp_path, actions=PROFILE.actions)
    assert out.done and out.value == tmp_path / "my-task"


def test_author_and_run_eval_need_approval(tmp_path):
    c, cli = connector(tmp_path)
    assert call(c, "author", tmp_path, "edit x", actions=PROFILE.actions).desk_item.kind == "approve:author"
    assert call(c, "run_eval", tmp_path, "local", actions=PROFILE.actions).desk_item.kind == "approve:run_eval"
    assert cli.calls == []
    with pytest.raises(ValueError):
        c.run_eval(tmp_path, "Frontier")
    call(c, "author", tmp_path, "edit x", actions=PROFILE.actions, approved=True)
    argv = cli.calls[-1][0]
    assert argv[1:3] == ["task", "author"] and argv[argv.index("--harness") + 1] == "claude"
    assert argv[argv.index("--prompt") + 1] == "edit x" and "--new" in argv


def test_cli_failure_raises(tmp_path):
    def failing(argv, cwd, timeout):
        return subprocess.CompletedProcess(argv, 1, json.dumps({"ok": False, "code": "NOT_PAIRED", "message": "pair"}), "")
    c = HelixConnector(binary="/bin/helix", runner=failing, log_path=tmp_path / "l.jsonl")
    with pytest.raises(HelixCLIError) as e:
        c.status()
    assert e.value.code == "NOT_PAIRED"


def test_checks_from_cli_handles_no_runs():
    assert checks_from_cli({"runs": []}) == []


def test_default_log_lives_in_the_swe_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_SWE_DATA", str(tmp_path / "d"))
    c = HelixConnector(binary="/bin/helix", runner=FakeCLI({"status": "status.json"}))
    c.status()
    assert (tmp_path / "d" / "connector-calls.jsonl").is_file()


def test_every_method_sends_the_recorded_command_shape(tmp_path):
    """fixtures/helix/commands.json pins the argv per method; update it together with the connector."""
    shapes = json.loads((FIX / "commands.json").read_text())
    c, cli = connector(tmp_path)
    task = tmp_path / "task"
    task.mkdir()
    fill = {"<task_ref>": "demo-task", "<dest>": str(tmp_path / "dl"), "<task_dir>": str(task), "<prompt>": "p"}
    c.status(); c.status(task); c.list_tasks(); c.checks("demo-task"); c.feedback("demo-task")
    c.eval_results("demo-task"); c.download("demo-task", tmp_path / "dl"); c.references("demo-task", tmp_path / "dl")
    c.upload(task); c.run_eval(task, "local"); c.author(task, "p")
    sent = [argv[1:-2] for argv, _ in cli.calls]
    want = [[fill.get(a, a) for a in shapes[k]] for k in ("status", "task_status", "list_tasks", "checks", "feedback",
                                                          "eval_results", "download", "references", "upload",
                                                          "run_eval", "author")]
    assert sent == want
    assert all(argv[-2:] == ["--output", "json"] for argv, _ in cli.calls)
