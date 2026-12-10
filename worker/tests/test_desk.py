"""The desk: publish() events, call() around contracts.call(), and the swe build's human-only work (fakes, no Kafka/DB)."""
import asyncio

import pytest

from pipeline_worker import desk
from pipeline_worker.platforms import Capability, DeskItem, FakeConnector, load_profile
from pipeline_worker.swe import activity as swe_activity
from pipeline_worker.swe import run as swe_run

SRC = "family:fam-1"


@pytest.fixture
def sent():
    out = []
    return out


def emitter(sent):
    return lambda type_, fam=None, ver=None, **p: sent.append((type_, fam, p))


# ------------------------------------------------------------------ publish
def test_publish_emits_created_with_the_item(sent):
    item = DeskItem("approve:upload", "/tmp/task", "approve this upload", details={"args": ["/tmp/task"], "n": 1})
    p = desk.publish(item, source=SRC, family_id="fam-1", emit=emitter(sent))
    assert sent == [("desk.item.created", "fam-1", p)]
    assert p == {"source": SRC, "kind": "approve:upload", "target": "/tmp/task", "evidence": "approve this upload",
                 "details": {"args": ["/tmp/task"], "n": 1}, "reopen": False, "actor": "pipeline"}


def test_publish_uses_the_event_log_by_default(monkeypatch):
    seen = []
    import pipeline_worker.events as events
    monkeypatch.setattr(events, "emit_payload", lambda t, fam, ver, _id, payload: seen.append((t, fam, ver, _id, payload)))
    desk.publish(DeskItem("action:dispute", "ref-9"), source="platform:helix")
    assert seen and seen[0][:4] == ("desk.item.created", None, None, None) and seen[0][4]["target"] == "ref-9"


def test_publish_makes_details_plain_json(sent, tmp_path):
    desk.publish(DeskItem("capability:checks", "t", details={"path": tmp_path, "nested": {"x": tmp_path}}),
                 source=SRC, emit=emitter(sent))
    d = sent[0][2]["details"]
    assert d == {"path": str(tmp_path), "nested": {"x": str(tmp_path)}}


@pytest.mark.parametrize("source", ["", "fam-1", "family:", "family:has space", "run:x", None])
def test_publish_refuses_a_bad_source(sent, source):
    with pytest.raises(ValueError):
        desk.publish(DeskItem("action:submit", "t"), source=source, emit=emitter(sent))
    assert sent == []


def test_publish_refuses_resolved_items_and_empty_targets(sent):
    with pytest.raises(ValueError):
        desk.publish(DeskItem("action:submit", "t", status="done"), source=SRC, emit=emitter(sent))
    with pytest.raises(ValueError):
        desk.publish(DeskItem("action:submit", "   "), source=SRC, emit=emitter(sent))
    with pytest.raises(TypeError):
        desk.publish({"kind": "action:submit"}, source=SRC, emit=emitter(sent))
    assert sent == []


def test_publish_clips_long_values(sent):
    desk.publish(DeskItem("k" * 500, "t" * 5000, "e" * 9000), source=SRC, emit=emitter(sent))
    p = sent[0][2]
    assert len(p["kind"]) == desk.MAX_KIND and len(p["target"]) == desk.MAX_TARGET and len(p["evidence"]) == desk.MAX_EVIDENCE


def test_desk_item_knows_the_approved_status():
    assert DeskItem("approve:upload", "t", status="approved").status == "approved"


def test_resolve_never_approves(sent):
    with pytest.raises(ValueError):
        desk.resolve("0e7c4f9e-0000-4000-8000-000000000001", "approved", emit=emitter(sent))
    p = desk.resolve("0e7c4f9e-0000-4000-8000-000000000001", "done", "ran", emit=emitter(sent))
    assert sent == [("desk.item.resolved", None, p)] and p["actor"] == "pipeline" and p["status"] == "done"


# ------------------------------------------------------------------ call
HELIX_LIKE = {"upload": "approve", "submit": "approve", "dispute": "human", "checks": "auto"}


def test_call_auto_runs_and_publishes_nothing(sent, tmp_path):
    fc = FakeConnector()
    out = desk.call(fc, "checks", "ref-1", source=SRC, actions=HELIX_LIKE, emit=emitter(sent),
                    lookup=lambda *a: pytest.fail("auto actions need no approval"))
    assert out.done and fc.calls == [("checks", ("ref-1",))] and sent == []


def test_call_human_action_goes_on_the_desk(sent):
    fc = FakeConnector()
    out = desk.call(fc, "dispute", "ref-1", "oracle", "flaky", source=SRC, actions=HELIX_LIKE, family_id="fam-1",
                    emit=emitter(sent))
    assert not out.done and fc.calls == []
    assert [(t, f, p["kind"], p["target"], p["reopen"]) for t, f, p in sent] == [
        ("desk.item.created", "fam-1", "action:dispute", "ref-1", False)]


def test_call_missing_capability_goes_on_the_desk(sent):
    fc = FakeConnector(capabilities=[Capability.CHECKS])
    out = desk.call(fc, "submit", "ref-1", source=SRC, actions={"submit": "auto"}, emit=emitter(sent))
    assert not out.done and fc.submitted == []
    assert sent[0][2]["kind"] == "capability:submit" and sent[0][2]["reopen"] is False


def test_call_approve_without_a_record_asks_and_runs_nothing(sent, tmp_path):
    fc = FakeConnector()
    asked = []
    out = desk.call(fc, "upload", tmp_path, source=SRC, actions=HELIX_LIKE, emit=emitter(sent),
                    lookup=lambda *k: asked.append(k))
    assert not out.done and fc.uploads == {}
    assert asked == [(SRC, "approve:upload", str(tmp_path))]
    p = sent[0][2]
    assert sent[0][0] == "desk.item.created" and p["kind"] == "approve:upload" and p["target"] == str(tmp_path)
    assert p["reopen"] is True   # a new request after an earlier approved upload ran asks again


def test_call_approve_with_a_record_runs_once_and_marks_it_done(sent, tmp_path):
    (tmp_path / "f.txt").write_text("x")
    fc = FakeConnector()
    rec = {"id": "0e7c4f9e-0000-4000-8000-0000000000aa", "status": "approved"}
    out = desk.call(fc, "upload", tmp_path, source=SRC, actions=HELIX_LIKE, family_id="fam-1", emit=emitter(sent),
                    lookup=lambda *k: rec)
    assert out.done and out.value["files"] == 1 and list(fc.uploads) == [tmp_path.name]
    assert [(t, f, p["id"], p["status"]) for t, f, p in sent] == [("desk.item.resolved", "fam-1", rec["id"], "done")]


def test_call_approve_fails_closed_when_the_lookup_breaks(sent, tmp_path):
    def broken(*k):
        raise RuntimeError("database down")
    fc = FakeConnector()
    out = desk.call(fc, "submit", "ref-1", source=SRC, actions=HELIX_LIKE, emit=emitter(sent), lookup=broken)
    assert not out.done and fc.submitted == [] and sent[0][2]["kind"] == "approve:submit"


def test_call_keeps_an_approval_when_the_action_raises(sent):
    class Boom(FakeConnector):
        def submit(self, task_ref):
            raise RuntimeError("platform said no")
    with pytest.raises(RuntimeError):
        desk.call(Boom(), "submit", "ref-1", source=SRC, actions=HELIX_LIKE, emit=emitter(sent),
                  lookup=lambda *k: {"id": "x", "status": "approved"})
    assert sent == []


def test_call_uses_the_explicit_target_for_the_lookup(sent):
    asked = []
    desk.call(FakeConnector(), "submit", "ref-1", source=SRC, actions=HELIX_LIKE, target="task 12 / v3",
              emit=emitter(sent), lookup=lambda *k: asked.append(k))
    assert asked == [(SRC, "approve:submit", "task 12 / v3")] and sent[0][2]["target"] == "task 12 / v3"


def test_call_refuses_a_bad_source_before_acting(sent):
    fc = FakeConnector()
    with pytest.raises(ValueError):
        desk.call(fc, "checks", "ref-1", source="nope", emit=emitter(sent))
    assert fc.calls == [] and sent == []


# ------------------------------------------------------------------ human-only work of a held swe build
def test_human_work_lists_the_profile_fields():
    items = desk.human_work(load_profile("helix-swe-multimodal"), "/tmp/task")
    kinds = [i.kind for i in items]
    assert "human_only:instruction.md" in kinds and "human_only:metadata.reasoning" in kinds
    assert "human_only:review_feedback" not in kinds and len(kinds) == len(set(kinds))
    req = {i.kind: i.details["required_for_submit"] for i in items}
    assert req["human_only:instruction.md"] and req["human_only:metadata.reasoning"]
    assert all(i.file_or_field == "/tmp/task" and i.status == "open" for i in items)


def test_human_work_needs_a_profile_and_a_target():
    assert desk.human_work(None, "/tmp/task") == []
    assert desk.human_work(load_profile("helix-swe-multimodal"), "") == []


def test_held_swe_build_puts_human_work_on_the_desk_before_the_held_event(monkeypatch):
    seen = []
    monkeypatch.setattr(swe_activity, "emit", lambda type_, fam=None, ver=None, **p: seen.append((type_, fam, p)))

    def fake_run(pr, *, workdir, driver, profile=None, task_dir=None, resume=False):
        res = swe_run.RunResult(pr=pr, task_dir="/tmp/task", done=["resolve"], hold="media")
        return res
    monkeypatch.setattr(swe_run, "run", fake_run)
    out = asyncio.run(swe_activity.swe_build({"pr": "o/r#7", "request_id": "req9"}))
    assert out["ok"]
    types = [t for t, _, _ in seen]
    assert types[-1] == "swe.build.held"
    created = [p for t, _, p in seen if t == "desk.item.created"]
    assert created and {p["source"] for p in created} == {"swe:swe-o__r-7"}
    assert {f for t, f, _ in seen if t == "desk.item.created"} == {"swe-o__r-7"}
    assert "human_only:instruction.md" in {p["kind"] for p in created}


def test_desk_trouble_never_fails_a_build(monkeypatch):
    seen = []
    monkeypatch.setattr(swe_activity, "emit", lambda type_, fam=None, ver=None, **p: seen.append(type_))

    def broken(*a, **k):
        raise RuntimeError("no desk today")
    monkeypatch.setattr(swe_activity.desk, "human_work", broken)
    monkeypatch.setattr(swe_run, "run", lambda pr, **k: swe_run.RunResult(pr=pr, task_dir="/tmp/task", hold="media"))
    out = asyncio.run(swe_activity.swe_build({"pr": "o/r#8", "request_id": "req10"}))
    assert out["ok"] and seen[-1] == "swe.build.held"
