"""RealmConnector against the publisher's own dry-run stubs. Nothing here reaches Realm, rv or the browser agent: the
client is always a stub, and the publisher modules that could (realm, realm_agent, rv_stage, verdicts, pipeline_client,
author_items, preflight) are replaced by stand-ins that fail the test if anything touches them."""
import sys
import types

import pytest

from pipeline_worker.platforms import Capability, CheckResult, EvalResult, ReviewPoint, call, ladder_from_results, load_profile
from pipeline_worker.platforms import realm as realm_mod
from pipeline_worker.platforms.realm import RealmConnector, publisher_module
from test_fake_connector import assert_connector_contract

if not (realm_mod.PUBLISHER_ROOT / "publisher" / "orchestrator.py").is_file():
    pytest.skip(f"no publisher checkout at {realm_mod.PUBLISHER_ROOT}", allow_module_level=True)

orch = publisher_module("orchestrator")
scan = publisher_module("rework_scan")
REALM = load_profile("realm-terminalcraft")
OWNER = "Task Author"
TID = "12345"
LIVE = ("realm", "realm_agent", "rv_stage", "verdicts", "pipeline_client", "author_items", "preflight", "instruction_page")


class Forbidden(types.ModuleType):
    def __getattr__(self, name):
        raise AssertionError(f"the test reached {self.__name__}.{name}")


@pytest.fixture(autouse=True)
def no_live_publisher(monkeypatch):
    for name in LIVE:
        monkeypatch.setitem(sys.modules, f"publisher.{name}", Forbidden(f"publisher.{name}"))

    def refuse(*a, **k):
        raise AssertionError("the real Realm client was asked for")
    monkeypatch.setattr(realm_mod, "publisher_client", refuse)


class StubRealm(orch.StubRealm):
    """The publisher's dry-run Realm, plus the verdict entry that its real client has."""

    def __init__(self, scenario=None, verdicts=None):
        super().__init__(scenario or {}, log=lambda m: None)
        self.verdicts = verdicts or {"runs": [], "problems": [], "final": {"ok": True},
                                     "submit": {"ok": True, "blocked": False, "blockers": None}}

    def enter_verdicts(self, task_id, log=print):
        self._c("enter_verdicts", task_id)
        return dict(self.verdicts)


def connector(stub=None, **kw):
    return RealmConnector(client=stub if stub is not None else StubRealm(), owner=OWNER, log=lambda m: None, **kw)


def test_contract_and_capabilities():
    made = []
    c = RealmConnector(client_factory=lambda: made.append(1), owner=OWNER)
    assert_connector_contract(c)
    assert c.capabilities() == {Capability.CHECKS, Capability.RUN_EVAL, Capability.EVAL_RESULTS, Capability.FEEDBACK,
                                Capability.SUBMIT}
    assert made == []                      # declaring and refusing never makes a client
    with pytest.raises(ValueError):
        RealmConnector(load_profile("helix-swe-multimodal"))


def test_the_client_is_made_on_first_use_only():
    stub = StubRealm()
    made = []
    c = RealmConnector(client_factory=lambda: made.append(stub) or stub, owner=OWNER)
    c.capabilities()
    assert made == []
    c.eval_results(TID)
    c.eval_results(TID)
    assert made == [stub]


def test_upload_and_other_undeclared_actions_go_to_a_person(tmp_path):
    c = connector()
    out = call(c, "upload", tmp_path / "task.zip", actions=REALM.actions, approved=True)
    assert out.desk_item.kind == "capability:upload" and out.value is None
    for cap in ("download", "author", "list_ideas", "claim", "dispute", "message_agent"):
        assert call(c, cap, TID).desk_item.kind == f"capability:{cap}"
    assert c.client.calls == []


@pytest.mark.parametrize("states, expect", [
    ({"Realism": "Passed", "Scope": "Passed"}, {"realm/realism": "passed", "realm/scope": "passed"}),
    ({"Realism": "Tier 2", "Scope": "Passed"}, {"realm/realism": "failed", "realm/scope": "passed"}),
    ({"Realism": "Not run", "Scope": "Running"}, {"realm/realism": "blocked", "realm/scope": "blocked"}),
    ({"Realism": "Tier 4"}, {"realm/realism": "passed", "realm/scope": "blocked"}),
])
def test_checks(states, expect):
    stub = StubRealm({"checks": {"states": states, "text": "Realm says: the data looks synthetic."}})
    res = call(connector(stub), "checks", TID, actions=REALM.actions).value
    assert all(isinstance(r, CheckResult) and r.blocking and r.source == "realm" for r in res)
    assert {r.name: r.status for r in res} == expect
    failed = [r for r in res if r.status == "failed"]
    assert all("the data looks synthetic" in r.message and r.blocks for r in failed)
    assert all(r.blocks for r in res if r.status == "blocked")
    assert stub.calls == [["checks", TID]]


def test_an_unknown_check_label_raises_instead_of_guessing():
    stub = StubRealm({"checks": {"states": {"Realism": "Purple"}, "text": ""}})
    with pytest.raises(RuntimeError, match="does not know"):
        connector(stub).checks(TID)


def test_run_eval_queues_a_profile_stage():
    stub = StubRealm()
    c = connector(stub)
    assert call(c, "run_eval", TID, "luna", actions=REALM.actions).value == f"realm:{TID}:luna:lunax4"
    assert c.run_eval(TID, "sol") == f"realm:{TID}:sol:solx8"
    assert c.run_eval(TID, "opus", attempts=2) == f"realm:{TID}:opus:opusx2"
    assert stub.calls == [["run_eval", TID, "luna", 4], ["run_eval", TID, "sol", 8], ["run_eval", TID, "opus", 2]]
    for bad in [("luna_haiku",), ("frontier",)]:
        with pytest.raises(ValueError):
            c.run_eval(TID, *bad)
    with pytest.raises(ValueError):
        c.run_eval(TID, "luna", attempts=0)
    with pytest.raises(ValueError):
        c.run_eval("https://realm.example/task/12345", "luna")
    assert len(stub.calls) == 3


def test_eval_results_count_runs_like_the_publisher():
    rewards = {"luna": [1, 0, 0, 0], "haiku": [0, 0, 1, 0], "sol": [1, 1, 0, 0, 0, 0, 0, 0], "opus": [1, 0, 0, 0]}
    stub = StubRealm({"rewards": rewards})
    c = connector(stub)
    old = [r["ref"] for r in orch.norm_runs(stub.list_runs(TID))]
    for stage in ("luna", "haiku", "sol", "opus"):
        c.run_eval(TID, stage)
    stub.runs.append({"id": "err-1", "model": "sol-stub", "status": "error", "reward": None})
    stub.runs.append({"id": "run-1", "model": "opus-stub", "status": "running", "reward": None})
    res = call(c, "eval_results", TID, baseline=old).value
    assert all(isinstance(r, EvalResult) for r in res)
    got = {r.model_class: (r.stage, r.attempts, r.passes, r.fails, r.errors) for r in res}
    assert got == {"luna": ("luna", 4, 1, 3, 0), "haiku": ("haiku", 4, 1, 3, 0), "sol": ("sol", 9, 2, 6, 1),
                   "opus": ("opus", 5, 1, 3, 0)}
    # the publisher's own count of the same runs (step_record)
    cnt = {m: {"passes": 0, "fails": 0, "errors": 0, "running": 0} for m in ("luna", "haiku", "sol", "opus")}
    for r in orch.norm_runs(stub.list_runs(TID)):
        cnt[r["model"]][{"pass": "passes", "fail": "fails", "error": "errors", "running": "running"}[r["state"]]] += 1
    assert {m: (c_["passes"], c_["fails"], c_["errors"]) for m, c_ in cnt.items()} == \
           {m: (v[2], v[3], v[4]) for m, v in got.items()}
    assert REALM.decide(ladder_from_results(res)) == "HARD"


def test_eval_results_leave_out_earlier_runs():
    stub = StubRealm({"rewards": {"luna": [1]}})
    c = connector(stub)
    c.run_eval(TID, "luna")
    before = [r["ref"] for r in orch.norm_runs(stub.list_runs(TID))]
    assert c.eval_results(TID, baseline=before) == []
    assert c.eval_results(TID)[0].passes == 4


THREAD = {"comments": [
    {"author": "Rev One", "label": "Rework requested", "text":
        "Thanks for the task.\n\n1. The verifier in tests/test_outputs.py accepts an empty output file. "
        "2. Please rewrite the instruction.md wording so the units are stated. "
        "3. Explain why the Sol run failed in your own words as a rationale."},
    {"author": OWNER, "text": "Fixed the verifier and updated the wording as requested."},
    {"author": "Someone Else", "author_role": "Expert trainer", "text": "The Dockerfile base image should be pinned by digest."},
    {"author": "Rev Two", "label": "Approved", "text": "The task.toml timeout looks fine to me now."},
    {"author": "Rev Two", "label": "Rework requested", "text": "The dataset under environment/data is not documented anywhere."},
]}


def test_feedback_routes_points_as_the_rework_scan_does(tmp_path):
    stub = StubRealm({"threads": {TID: THREAD}})
    points = call(connector(stub), "feedback", TID, actions=REALM.actions).value
    assert points and all(isinstance(p, ReviewPoint) and p.source == "reviewer" for p in points)

    # the publisher's own scanner on the same thread (its stub pipeline and desk, in a temporary folder)
    scanner = scan.Scanner(StubRealm({"threads": {TID: THREAD}}), orch.StubPipeline({}, lambda m: None),
                           orch.StubDesk(tmp_path), tmp_path, lambda *a, **k: None, log=lambda m: None, owner=OWNER, mapping={})
    expected = scanner.handle_task(TID)["points"]
    want = []
    for p in expected:
        if set(p["classes"]) & {"package", "rerun"}:
            want.append((p["text"], "agent"))
        if set(p["classes"]) & {"instruction", "author"}:
            want.append((p["text"], "human"))
    assert [(p.text, p.who_can_act) for p in points] == want
    texts = {p.text for p in points}
    assert any("empty output file" in t for t in texts) and any("instruction.md" in t for t in texts)
    assert not any("pinned by digest" in t or "looks fine" in t or "Fixed the verifier" in t for t in texts)
    assert {"agent", "human"} == {p.who_can_act for p in points}


def test_feedback_skips_comments_already_handled():
    stub = StubRealm({"threads": {TID: THREAD}})
    c = connector(stub)
    every = c.feedback(TID)
    seen = [scan.chash(x["author"], x["text"]) for x in THREAD["comments"] if x["author"] == "Rev Two"]
    fewer = c.feedback(TID, seen=seen)
    assert len(fewer) < len(every) and not any("dataset" in p.text for p in fewer)


def test_submit_enters_the_authors_verdicts_then_submits():
    stub = StubRealm()
    out = call(connector(stub), "submit", TID, actions=REALM.actions)
    assert out.done and out.value["submitted"] is True
    assert stub.calls == [["enter_verdicts", TID]]
    blocked = StubRealm(verdicts={"runs": [], "problems": [], "final": {"ok": True},
                                  "submit": {"ok": True, "blocked": True, "blockers": ["expert checklist"]}})
    assert connector(blocked).submit(TID)["submitted"] is False
    unwritten = StubRealm(verdicts={"runs": [], "problems": ["final verdict not written yet (x)"], "final": None, "submit": None})
    res = connector(unwritten).submit(TID)
    assert res["submitted"] is False and res["problems"]


def test_imports_leave_the_publisher_checkout_unwritten():
    cache = realm_mod.PUBLISHER_ROOT / "publisher" / "__pycache__"
    tag = sys.implementation.cache_tag
    assert not any(cache.glob(f"*.{tag}.pyc")), f"{cache} got {tag} bytecode"
