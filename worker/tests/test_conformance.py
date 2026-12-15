"""The connector conformance kit, applied to FakeConnector, HelixConnector, every connector the platforms package
exports and a small CLI-style connector, plus tests that the kit catches each kind of broken connector."""
import json
import subprocess
from pathlib import Path

import pytest

from pipeline_worker import platforms
from pipeline_worker.platforms import (Capability, CheckResult, EvalResult, FakeConnector, HelixConnector, Outcome,
                                       ReviewPoint, list_profiles, load_profile)
from pipeline_worker.platforms.conformance import (PLATFORM_WRITES, READ_ONLY, SIGNATURES, RecordingError, ReplayRunner,
                                                   UnrecordedCall, assert_conformance, conformance_report,
                                                   load_recordings, save_recording, unguarded_writes)

FIXTURES = Path(__file__).parent / "fixtures" / "connectors"


def fake_for(rec):
    """Builds the FakeConnector that answers one recording (its raw is the fake's scripted answer)."""
    task = rec.args[0] if rec.args else None
    if rec.capability == Capability.LIST_IDEAS:
        return FakeConnector(ideas=rec.raw)
    if rec.capability == Capability.CHECKS:
        return FakeConnector(checks={task: [CheckResult(**d) for d in rec.raw]})
    if rec.capability == Capability.EVAL_RESULTS:
        return FakeConnector(eval_results={task: [EvalResult(**d) for d in rec.raw]})
    if rec.capability == Capability.STATUS:
        return FakeConnector()
    return FakeConnector(feedback={task: [ReviewPoint(**d) for d in rec.raw]})


def fake_exercise(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "task.toml").write_text("x")
    return {"list_ideas": (5,), "download": ("task-x", tmp_path / "dl"), "upload": (pkg,), "checks": ("task-1",),
            "run_eval": ("task-1", "frontier"), "eval_results": ("task-1",), "feedback": ("task-1",),
            "author": (pkg, "Reply with the task name. Do not edit any file."), "submit": ("task-1",),
            "claim": ("idea-1",), "dispute": ("task-1", "leakage", "reason"), "message_agent": ("task-1", "hello"),
            "references": ("task-x", tmp_path / "refs"), "status": ("task-1",)}


class ExampleCliConnector:
    """What a CLI-backed connector looks like: one runner seam, the platform's JSON in, normalised results out."""

    platform = "examplecli"
    _STATUS = {"pass": "passed", "fail": "failed", "blocked": "blocked", "skip": "skipped"}

    def __init__(self, runner=subprocess.run):
        self._run = runner

    def capabilities(self):
        return frozenset({Capability.CHECKS, Capability.FEEDBACK})

    def _json(self, *argv):
        p = self._run(["examplecli", *argv, "--output", "json"], capture_output=True, text=True, check=False)
        if p.returncode != 0:
            raise RuntimeError(f"examplecli {argv[0]} failed with {p.returncode}")
        return json.loads(p.stdout)

    def checks(self, task_ref):
        return [CheckResult(c["name"], self._STATUS.get(c["state"], "error"), bool(c.get("required")),
                            c.get("detail", ""), source="examplecli") for c in self._json("checks", task_ref)["checks"]]

    def feedback(self, task_ref):
        return [ReviewPoint(f"reviewer:{p['from']}", p["text"], "human" if p.get("author_only") else "agent")
                for p in self._json("feedback", task_ref)["points"]]


# --- the kit applied ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("profile_id", list_profiles())
def test_fake_connector_conforms_under_every_profile(profile_id, tmp_path):
    assert_conformance(FakeConnector(), actions=load_profile(profile_id).actions, exercise=fake_exercise(tmp_path),
                       recordings=load_recordings(FIXTURES / "fake"), replay=fake_for, require_recordings=True)


def profiles_using(platform):
    return [p for p in list_profiles() if load_profile(p).connector == platform]


class ScriptedHelix:
    """Answers the helix commands that are not read-only (download, references, upload, author) with canned CLI
    envelopes, so their return types can be checked without the CLI. Recordings never hold these calls."""

    def __init__(self, dest):
        self.dest = dest
        self.calls = []

    def __call__(self, argv, *args, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(tuple(argv))
        data = {}
        if argv[1:3] == ["task", "download"]:
            data = {"path": str(self.dest / argv[3])}
        elif argv[1:4] == ["task", "references", "download"]:
            data = {"path": str(self.dest / f"{argv[4]}-references")}
        elif argv[1:3] == ["task", "upload"]:
            data = {"task_ref": "task-1", "uploaded": True}
        if "path" in data:
            Path(data["path"]).mkdir(parents=True)
        stdout = json.dumps({"ok": True, "code": "OK", "message": "scripted", "data": data})
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")


@pytest.mark.parametrize("profile_id", profiles_using("helix"))
def test_helix_connector_conforms_under_every_helix_profile(profile_id, tmp_path):
    recs = load_recordings(FIXTURES / "helix")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    runner = ScriptedHelix(tmp_path / "dl")
    assert_conformance(HelixConnector(binary="helix", runner=runner, log_path=None),
                       actions=load_profile(profile_id).actions,
                       exercise={"download": ("task-1", tmp_path / "dl"), "references": ("task-1", tmp_path / "dl"),
                                 "upload": (pkg,),
                                 "author": (pkg, "Reply with the task name. Do not edit any file.")},
                       recordings=recs, replay=lambda rec: HelixConnector(binary="helix", runner=ReplayRunner([rec]), log_path=None),
                       require_recordings=True)
    assert [c[:3] for c in runner.calls] == [("helix", "task", "download"), ("helix", "task", "references"),
                                             ("helix", "task", "upload"), ("helix", "task", "author")]


def test_helix_profiles_include_the_live_one_and_the_drafts():
    helix = profiles_using("helix")
    assert "helix-swe-multimodal" in helix and len(helix) >= 7
    assert all(load_profile(p).mode == "off" for p in helix if p != "helix-swe-multimodal")


EXPORTED = sorted(n for n in platforms.__all__ if n.endswith("Connector") and n != "Connector")


def test_the_connectors_on_main_are_exported():
    assert {"FakeConnector", "HelixConnector"} <= set(EXPORTED)


@pytest.mark.parametrize("name", EXPORTED)
def test_every_exported_connector_passes_the_gating_checks(name):
    """Built with no arguments, which never reaches a platform; checked under each profile that names it (every
    profile when none does). The gating checks only ever call a stand-in."""
    connector = getattr(platforms, name)()
    for pid in profiles_using(connector.platform) or list_profiles():
        assert_conformance(connector, actions=load_profile(pid).actions)


@pytest.mark.parametrize("caps", [[], ["download", "checks"], ["checks", "eval_results", "feedback", "upload"]])
def test_a_partial_fake_conforms(caps):
    helix = load_profile("helix-swe-multimodal")
    fake = FakeConnector(capabilities=caps)
    assert_conformance(fake, actions=helix.actions)
    assert fake.calls == []


def test_a_cli_connector_replays_its_recordings():
    recs = load_recordings(FIXTURES / "examplecli")
    assert {r.capability for r in recs} == {Capability.CHECKS, Capability.FEEDBACK}
    runner = ReplayRunner(recs)
    assert_conformance(ExampleCliConnector(runner), recordings=recs,
                       replay=lambda rec: ExampleCliConnector(ReplayRunner([rec])), require_recordings=True)
    assert runner.calls == []    # the gating checks never touched the connector itself
    out = ExampleCliConnector(runner).checks("task-1")
    assert [c.status for c in out] == ["passed", "failed", "blocked"] and out[1].blocks


def test_replay_runner_refuses_any_unrecorded_command():
    runner = ReplayRunner(load_recordings(FIXTURES / "examplecli"))
    with pytest.raises(UnrecordedCall):
        ExampleCliConnector(runner).checks("task-2")
    with pytest.raises(UnrecordedCall):
        runner(["examplecli", "submit", "task-1"])
    assert runner.calls[-1] == ("examplecli", "submit", "task-1")


def test_tables_cover_every_capability():
    assert set(SIGNATURES) == set(Capability)
    assert not READ_ONLY & PLATFORM_WRITES
    assert set(Capability) - READ_ONLY - PLATFORM_WRITES == {Capability.DOWNLOAD, Capability.REFERENCES}


def test_helix_profiles_gate_every_platform_write():
    helix = [p for p in list_profiles() if p.startswith("helix-")]
    assert "helix-swe-multimodal" in helix
    for pid in helix:
        assert unguarded_writes(load_profile(pid).actions) == [], pid
    assert unguarded_writes({"upload": "approve"}) == sorted(c.value for c in PLATFORM_WRITES - {Capability.UPLOAD})


# --- the kit catches broken connectors ----------------------------------------------------------------------------------

def test_kit_finds_a_missing_method_and_a_wrong_signature():
    class Broken:
        platform = "broken"

        def capabilities(self):
            return frozenset({Capability.UPLOAD, Capability.CHECKS})

        def checks(self):
            return []

    problems = conformance_report(Broken())
    assert "declares upload but has no callable upload()" in problems
    assert "checks() must accept (task_ref)" in problems


def test_kit_finds_results_that_are_not_normalised(tmp_path):
    class Raw:
        platform = "raw"

        def capabilities(self):
            return frozenset({Capability.CHECKS, Capability.RUN_EVAL, Capability.UPLOAD})

        def checks(self, task_ref):
            return [{"name": "oracle", "status": "passed"}]

        def run_eval(self, task_ref, stage):
            return 17

        def upload(self, task_dir):
            return {"ok": True}

    problems = conformance_report(Raw(), exercise={"checks": ("t",), "run_eval": ("t", "frontier"), "upload": (tmp_path,),
                                                   "submit": ("t",)})
    assert "checks() returned items of type dict, not CheckResult" in problems
    assert "run_eval() returned int, not str" in problems
    assert "exercise lists submit, which the connector does not declare" in problems
    assert not any(p.startswith("upload") for p in problems)


def test_kit_finds_a_gate_that_leaks():
    def leaky(connector, capability, *args, actions=None, approved=False, **kw):
        cap = Capability(capability)
        return Outcome(cap, value=getattr(connector, cap.value)(*args))

    def forgets_approval(connector, capability, *args, actions=None, approved=False, **kw):
        cap = Capability(capability)
        mode = (actions or {}).get(cap.value, "auto")
        if mode == "human":
            from pipeline_worker.platforms import DeskItem
            return Outcome(cap, desk_item=DeskItem(f"action:{cap}", "x"))
        if cap not in connector.capabilities():
            from pipeline_worker.platforms import DeskItem
            return Outcome(cap, desk_item=DeskItem(f"capability:{cap}", "x"))
        return Outcome(cap, value=getattr(connector, cap.value)(*args))

    helix = load_profile("helix-swe-multimodal")
    fake = FakeConnector(capabilities=["checks", "submit"])
    leaks = conformance_report(fake, actions=helix.actions, caller=leaky)
    assert any(p.startswith("submit reached the connector") for p in leaks)
    assert any(p.startswith("claim reached the connector") for p in leaks)    # not declared, still reached
    assert any(p.startswith("profile: submit reached") for p in leaks)
    slips = conformance_report(fake, actions=helix.actions, caller=forgets_approval)
    assert slips and all("approve" in p for p in slips)
    assert fake.calls == [] and fake.submitted == []


def test_kit_finds_a_replay_mismatch_and_a_missing_recording():
    recs = load_recordings(FIXTURES / "examplecli")
    wrong = [r for r in recs if r.capability == Capability.CHECKS]
    problems = conformance_report(ExampleCliConnector(), recordings=wrong,
                                  replay=lambda rec: ExampleCliConnector(ReplayRunner([])), require_recordings=True)
    assert any(p.startswith("checks-task-1: no recording answers: examplecli checks task-1") for p in problems)
    assert "feedback is declared but has no recording" in problems
    assert "recordings were given without a replay function to build the connector for each" in \
        conformance_report(ExampleCliConnector(), recordings=wrong)


def test_a_recording_that_no_longer_matches_is_reported(tmp_path):
    rec = load_recordings(FIXTURES / "examplecli")[0]
    data = json.loads((FIXTURES / "examplecli" / f"{rec.name}.json").read_text())
    data["expect"][0]["status"] = "failed"
    (tmp_path / f"{rec.name}.json").write_text(json.dumps(data))
    changed = load_recordings(tmp_path)
    problems = conformance_report(ExampleCliConnector(), recordings=changed,
                                  replay=lambda r: ExampleCliConnector(ReplayRunner([r])))
    assert len(problems) == 1 and "replayed to" in problems[0] and "recorded" in problems[0]


# --- recording ----------------------------------------------------------------------------------------------------------

def test_recordings_come_only_from_read_only_calls(tmp_path):
    for cap in sorted(PLATFORM_WRITES | {Capability.DOWNLOAD}):
        with pytest.raises(RecordingError, match="not a read-only call"):
            save_recording(tmp_path, f"x-{cap.value}", cap, ["task-1"], {}, {})
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "submit.json").write_text(json.dumps({"capability": "submit", "args": ["t"], "raw": {}, "expect": {}}))
    with pytest.raises(RecordingError, match="not a read-only call"):
        load_recordings(tmp_path)


def test_recordings_refuse_anything_that_looks_secret(tmp_path):
    shaped = {"an API key": "sk-" + "a1B2" * 6, "a JWT": "eyJ" + "x" * 12 + "." + "y" * 12 + ".z",
              "a bearer token": "Bearer " + "t" * 24, "a GitHub token": "ghp_" + "Q" * 30}
    for kind, value in shaped.items():
        with pytest.raises(RecordingError, match=kind) as e:
            save_recording(tmp_path, "leak", "checks", ["task-1"], {"stdout": f"auth {value}"}, [])
        assert value not in str(e.value)
    with pytest.raises(RecordingError, match="an API key"):
        save_recording(tmp_path, "leak", "checks", ["task-1"], {}, [], command=["cli", "--key", shaped["an API key"]])
    assert list(tmp_path.iterdir()) == []


def test_save_then_load_round_trips_and_never_overwrites(tmp_path):
    src = load_recordings(FIXTURES / "examplecli")[0]
    produced = ExampleCliConnector(ReplayRunner([src])).checks("task-1")
    path = save_recording(tmp_path, "checks-task-1", "checks", ["task-1"], src.raw, produced, command=src.command,
                          note="recorded by the test")
    again = load_recordings(tmp_path)[0]
    assert (again.capability, again.args, again.command, again.expect) == (src.capability, src.args, src.command,
                                                                          src.expect)
    with pytest.raises(RecordingError, match="exists"):
        save_recording(tmp_path, "checks-task-1", "checks", ["task-1"], src.raw, produced)
    assert save_recording(tmp_path, "checks-task-1", "checks", ["task-1"], src.raw, produced, overwrite=True) == path
    with pytest.raises(RecordingError, match="recording name"):
        save_recording(tmp_path, "Bad Name", "checks", ["task-1"], {}, [])
