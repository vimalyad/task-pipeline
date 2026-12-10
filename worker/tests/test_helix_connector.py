"""HelixConnector against recorded read-only CLI answers (account email, user and installation IDs redacted)."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.helix.study import StudyGuardError
from pipeline_worker.platforms import Capability, call, load_profile
from pipeline_worker.platforms.helix import HelixCLIError, HelixConnector, checks_from_cli, evals_from_cli, redact_account

from test_fake_connector import assert_connector_contract

FIX = Path(__file__).parent / "fixtures" / "helix"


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


def test_declares_only_what_the_cli_can_do(tmp_path):
    c, _ = connector(tmp_path)
    assert_connector_contract(c)
    caps = c.capabilities()
    assert {Capability.CLAIM, Capability.SUBMIT, Capability.DISPUTE, Capability.MESSAGE_AGENT, Capability.FEEDBACK,
            Capability.LIST_IDEAS}.isdisjoint(caps)
    assert caps == {Capability.DOWNLOAD, Capability.REFERENCES, Capability.UPLOAD, Capability.CHECKS,
                    Capability.EVAL_RESULTS, Capability.RUN_EVAL, Capability.AUTHOR, Capability.STATUS}


def test_claim_and_submit_become_desk_items(tmp_path):
    c, cli = connector(tmp_path)
    actions = load_profile("helix-swe-multimodal").actions
    for cap in ("claim", "submit"):
        out = call(c, cap, "some-task", actions=actions, approved=True)
        assert out.desk_item.kind == f"capability:{cap}"
    assert cli.calls == []


def test_every_call_asks_for_json_and_is_logged_without_the_account(tmp_path):
    c, cli = connector(tmp_path)
    st = c.status()
    assert st["state"] == "healthy" and st["account"]["email"] == "<redacted>"
    tasks = c.list_tasks()
    assert tasks[0]["pipeline"] == "swe_multimodal"
    assert all(argv[-2:] == ["--output", "json"] for argv, _ in cli.calls)
    assert cli.calls[1][0][1:4] == ["task", "list", "--pipeline"]
    log = (tmp_path / "calls.jsonl").read_text().splitlines()
    assert len(log) == 2 and all(json.loads(l)["ok"] for l in log)


def test_fixtures_hold_no_account_identifiers():
    for f in FIX.glob("*.json"):
        text = f.read_text()
        assert "@" not in text, f
        assert "/home/coder" not in text, f
    status = json.loads((FIX / "status.json").read_text())["data"]
    assert status["account"]["user_id"] == "<redacted>"
    assert status["installation"]["installation_id"] == "<redacted>"


def test_redact_account_masks_nested_ids_and_emails():
    out = redact_account({"a": {"email": "x@y.io", "user_id": "u1", "note": "mail me at z@q.org"}, "keep": 1})
    assert out == {"a": {"email": "<redacted>", "user_id": "<redacted>", "note": "mail me at <email>"}, "keep": 1}


def test_checks_are_normalised(tmp_path):
    c, cli = connector(tmp_path)
    res = c.checks("pygments-task")
    assert len(res) == 45
    by = {r.name: r for r in res}
    assert by["Oracle/Oracle"].status == "passed"
    assert by["Multimodal quality/Test quality"].status == "failed" and by["Multimodal quality/Test quality"].blocks
    assert by["Probes/Media ablation"].status == "blocked" and by["Probes/Media ablation"].blocking
    assert not by["Probes/Gameability"].blocking and not by["Probes/Leakage"].blocking
    assert cli.calls[0][0][1:6] == ["task", "checks", "list", "pygments-task", "--stage"]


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
    actions = load_profile("helix-swe-multimodal").actions
    task = tmp_path / "task"
    (task / "environment").mkdir(parents=True)
    (task / "task.toml").write_text("x")
    out = call(c, "upload", task, actions=actions)
    assert out.desk_item.kind == "approve:upload" and cli.calls == []
    (task / "notes.md").write_text("Study draft, not for submission\n\nhello\n")
    with pytest.raises(StudyGuardError):
        call(c, "upload", task, actions=actions, approved=True)
    assert cli.calls == []
    (task / "notes.md").unlink()
    call(c, "upload", task, actions=actions, approved=True)
    assert cli.calls[-1][0][1:3] == ["task", "upload"] and cli.calls[-1][1] == task
    assert "--allow-deletes" not in cli.calls[-1][0] and "--allow-other-author" not in cli.calls[-1][0]


def test_author_and_run_eval_need_approval(tmp_path):
    c, cli = connector(tmp_path)
    actions = load_profile("helix-swe-multimodal").actions
    assert call(c, "author", tmp_path, "edit x", actions=actions).desk_item.kind == "approve:author"
    assert call(c, "run_eval", tmp_path, "local", actions=actions).desk_item.kind == "approve:run_eval"
    assert cli.calls == []
    with pytest.raises(ValueError):
        c.run_eval(tmp_path, "Frontier")
    call(c, "author", tmp_path, "edit x", actions=actions, approved=True)
    argv = cli.calls[-1][0]
    assert argv[1:3] == ["task", "author"] and argv[argv.index("--harness") + 1] == "claude"
    assert argv[argv.index("--prompt") + 1] == "edit x" and "--new" in argv


def test_cli_failure_raises(tmp_path):
    def failing(argv, cwd, timeout):
        return subprocess.CompletedProcess(argv, 1, json.dumps({"ok": False, "code": "NOT_PAIRED", "message": "pair first"}), "")
    c = HelixConnector(binary="/bin/helix", runner=failing, log_path=tmp_path / "l.jsonl")
    with pytest.raises(HelixCLIError) as e:
        c.status()
    assert e.value.code == "NOT_PAIRED"


def test_help_texts_match_the_capabilities():
    """The recorded --help texts are the source for what the connector declares."""
    task_help = (FIX / "help-task.txt").read_text()
    for word in ("author", "download", "upload", "references", "checks", "status", "run"):
        assert f"\n  {word} " in task_help
    assert not re.search(r"\n  (claim|submit)\s", task_help)
    assert "Evaluation stage that runs on your computer" in (FIX / "help-task-run.txt").read_text()
    for f in FIX.glob("help-*.txt"):
        assert "--output <OUTPUT>" in f.read_text(), f


def test_checks_from_cli_handles_no_runs():
    assert checks_from_cli({"runs": []}) == []
