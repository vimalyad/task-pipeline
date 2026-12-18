"""Tests for swe.picks: marking a Helix idea / PR as picked, the append-only pick log, conflicts, release, and the
pick paths (CLI claim/build/release/picks, swe.run.run, the SweBuild activity input, the API's stdin entry point)."""
import io
import json
from pathlib import Path

import pytest

from pipeline_worker.swe import cli, ideas, picks
from pipeline_worker.swe import run as swe_run
from pipeline_worker.swe.common import data_dir


def _idea(dirpath: Path, stem: str, slug: str, pr_url: str) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / f"{stem}.json"
    p.write_text(json.dumps({"title": f"{slug}: Legend overlaps the chart", "description": "Media: a.png. The archive",
                             "brief": {"reference_links": [{"label": "Reference fix", "url": pr_url}]}}))
    return p


def _log():
    return [json.loads(line) for line in picks.log_path().read_text().splitlines()]


def test_pick_marks_and_logs_with_utc_time():
    out = picks.pick("o/r#5", by="alice", source="cli:claim", identity={"user": "coder", "host": "ws"})
    assert out["action"] == "pick" and out["key"] == "o/r#5"
    (mark,) = picks.current()
    assert mark["picked_by"] == "alice" and mark["source"] == "cli:claim"
    assert mark["picked_at"].endswith("Z") and "T" in mark["picked_at"]
    (rec,) = _log()
    assert rec["action"] == "pick" and rec["picker"] == "alice" and rec["key"] == "o/r#5"
    assert rec["identity"] == {"user": "coder", "host": "ws"} and rec["ts"] == mark["picked_at"]
    # the store lives in the swe data dir, next to the other ledgers
    assert picks.marks_path() == data_dir() / "picks" / "marks.json"


def test_same_picker_repicks_and_keeps_the_first_time():
    first = picks.pick("o/r#5", by="alice", source="cli:claim")["mark"]["picked_at"]
    again = picks.pick("https://github.com/O/R/pull/5", by="alice", source="cli:build")
    assert again["action"] == "repick" and again["mark"]["picked_at"] == first
    assert again["mark"]["last_source"] == "cli:build"
    assert [r["action"] for r in _log()] == ["pick", "repick"]


def test_someone_elses_pick_is_refused_and_the_refusal_logged():
    picks.pick("o/r#5", by="alice", source="cli:claim")
    with pytest.raises(picks.PickConflict) as e:
        picks.pick("o/r#5", by="bob", source="dashboard:swe-build")
    assert "already picked by alice" in str(e.value) and e.value.mark["picked_by"] == "alice"
    assert picks.current()[0]["picked_by"] == "alice"
    refused = _log()[-1]
    assert refused["action"] == "refused" and refused["picker"] == "bob" and refused["held_by"]["picked_by"] == "alice"


def test_force_is_a_logged_takeover():
    picks.pick("o/r#5", by="alice", source="cli:claim")
    out = picks.pick("o/r#5", by="bob", source="cli:claim", force=True)
    assert out["action"] == "takeover" and out["mark"]["picked_by"] == "bob"
    assert out["mark"]["previous"]["picked_by"] == "alice"
    assert _log()[-1]["previous"]["picked_by"] == "alice"


def test_release_only_by_the_picker_unless_forced():
    picks.pick("o/r#5", by="alice", source="cli:claim")
    with pytest.raises(picks.PickConflict):
        picks.release("o/r#5", by="bob", source="cli:release")
    assert _log()[-1]["action"] == "release_refused" and picks.current()
    out = picks.release("o/r#5", by="alice", source="cli:release", note="not for me")
    assert out["action"] == "release" and picks.current() == []
    rec = _log()[-1]
    assert rec["action"] == "release" and rec["note"] == "not for me" and rec["forced"] is False
    assert picks.release("o/r#5", by="alice", source="cli:release")["action"] == "not_picked"
    # bob may pick it now; a forced release of his pick is recorded as forced
    picks.pick("o/r#5", by="bob", source="cli:claim")
    assert picks.release("o/r#5", by="alice", source="cli:release", force=True)["action"] == "release"
    assert _log()[-1]["forced"] is True
    assert [r["action"] for r in _log()] == ["pick", "release_refused", "release", "pick", "release"]


def test_idea_file_slug_and_pr_url_name_the_same_task():
    _idea(data_dir() / "ideas", "o-r-pr5-legend-overlaps", "o-r-pr5", "https://github.com/o/r/pull/5")
    k1, info = picks.task_key("o-r-pr5-legend-overlaps")
    k2, _ = picks.task_key("o-r-pr5")
    k3, _ = picks.task_key("https://github.com/o/r/pull/5")
    assert k1 == k2 == k3 == "o/r#5"
    assert info["idea"] == "o-r-pr5" and info["idea_file"] == "o-r-pr5-legend-overlaps.json"
    picks.pick("o-r-pr5", by="alice", source="cli:claim")
    with pytest.raises(picks.PickConflict):
        picks.pick("o/r#5", by="bob", source="cli:build")


def test_unknown_ref_is_an_idea_key_and_empty_ref_is_refused():
    assert picks.task_key("helix idea 42")[0] == "idea:helix-idea-42"
    with pytest.raises(ValueError):
        picks.pick("  ", by="alice", source="cli:claim")
    with pytest.raises(ValueError):
        picks.pick("o/r#5", by="  ", source="cli:claim")


def test_tokens_never_reach_the_log():
    tok = "sk-" + "a" * 30
    with pytest.raises(ValueError):
        picks.pick("o/r#5", by=tok, source="cli:claim")
    picks.pick("o/r#5", by="alice", source="cli:claim", identity={"user": "coder", "note": f"key {tok}"},
               context={"x": [tok]})
    text = picks.log_path().read_text() + picks.marks_path().read_text()
    assert tok not in text and "<token>" in text


def test_build_picks_before_any_work_and_refuses_someone_elses_pick(tmp_path):
    calls = []
    d = swe_run.Driver(resolve_pr=lambda pr: calls.append("resolve") or {},
                       pick={"by": "bob", "source": "cli:build"})
    picks.pick("o/r#5", by="alice", source="cli:claim")
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert not res.ok and calls == []
    assert res.problems[0].startswith("pick refused:") and "alice" in res.problems[0]


def test_build_records_the_pick_and_continues(tmp_path):
    d = swe_run.Driver(resolve_pr=lambda pr: (_ for _ in ()).throw(RuntimeError("stop here")),
                       pick={"by": "alice", "source": "cli:build", "context": {"command": "build"}})
    res = swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert res.pick["action"] == "pick" and res.pick["picked_by"] == "alice"
    assert any("resolve failed" in p for p in res.problems)      # the build went on past the pick
    assert picks.current()[0]["source"] == "cli:build"


def test_build_without_a_picker_leaves_no_mark(tmp_path):
    d = swe_run.Driver(resolve_pr=lambda pr: (_ for _ in ()).throw(RuntimeError("stop")))
    swe_run.run("o/r#5", workdir=tmp_path, driver=d)
    assert picks.current() == [] and not picks.log_path().exists()


def test_cli_claim_refused_by_someone_elses_pick(capsys, monkeypatch):
    picks.pick("o/r#5", by="alice", source="cli:claim")
    monkeypatch.setattr(cli, "_connector", lambda: pytest.fail("a refused claim must not reach the connector"))
    assert cli.main(["claim", "o/r#5", "--by", "bob"]) == 3
    assert "already picked by alice" in capsys.readouterr().err


def test_cli_claim_picks_with_the_cli_identity(monkeypatch):
    monkeypatch.setenv("PIPELINE_PICKER", "carol")
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.7 5000 10.0.0.1 22")
    monkeypatch.setattr(cli, "call", lambda *a, **k: type("Out", (), {"done": True, "value": {"ok": 1}})())
    monkeypatch.setattr(cli, "_connector", lambda: None)
    assert cli.main(["claim", "o/r#5"]) == 0
    (mark,) = picks.current()
    assert mark["picked_by"] == "carol" and mark["source"] == "cli:claim"
    assert mark["identity"]["ssh_client"] == "10.0.0.7" and "user" in mark["identity"]


def test_cli_release_and_picks(capsys):
    picks.pick("o/r#5", by="alice", source="cli:claim")
    assert cli.main(["release", "o/r#5", "--by", "bob"]) == 3
    assert cli.main(["picks", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["marks"][0]["picked_by"] == "alice" and out["log"][-1]["action"] == "release_refused"
    assert cli.main(["release", "o/r#5", "--by", "alice", "--note", "done"]) == 0
    assert cli.main(["release", "o/r#5", "--by", "alice"]) == 1
    assert cli.main(["picks", "--log", "0"]) == 0
    assert "nothing is picked" in capsys.readouterr().out


def test_ideas_listing_shows_who_picked_what():
    scores = [ideas.Score(slug="o-r-pr5", title="o-r-pr5: Legend", score=50, eligible=True,
                          pr_url="https://github.com/o/r/pull/5"),
              ideas.Score(slug="x-y-pr1", title="x-y-pr1: Other", score=40, eligible=True,
                          pr_url="https://github.com/x/y/pull/1")]
    picks.pick("o-r-pr5", by="alice", source="cli:claim")
    marks = {m["key"]: m for m in picks.current()}
    rows = ideas.table(scores, marks=marks).splitlines()
    assert "PICKED by alice" in rows[2] and "PICKED" not in rows[3]
    js = ideas.to_json(scores, marks)
    assert js[0]["picked"]["picked_by"] == "alice" and js[1]["picked"] is None
    assert "Picked" not in ideas.table(scores).splitlines()[2]   # still renders without marks


def test_stdin_entry_point_for_the_api(monkeypatch, capsys):
    def ask(req):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(req)))
        assert picks.main() == 0
        return json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    ok = ask({"op": "pick", "ref": "o/r#5", "by": "dana", "source": "dashboard:swe-build",
              "identity": {"actor": "human (dashboard)"}})
    assert ok["ok"] and ok["action"] == "pick"
    clash = ask({"op": "pick", "ref": "o/r#5", "by": "erin", "source": "dashboard:swe-build"})
    assert clash["status"] == 409 and clash["mark"]["picked_by"] == "dana"
    assert ask({"op": "release", "ref": "o/r#5", "by": "dana", "source": "dashboard:release"})["action"] == "release"
    listed = ask({"op": "list", "limit": 10})
    assert listed["marks"] == [] and [r["action"] for r in listed["log"]] == ["pick", "refused", "release"]
    assert ask({"op": "nope"})["status"] == 400
    assert ask({"op": "pick", "ref": "", "by": "x"})["status"] == 400


def test_activity_pick_input():
    pytest.importorskip("temporalio")
    if not Path("/home/coder/pipeline/data").is_dir():
        pytest.skip("the activity module needs the pipeline host")
    from pipeline_worker.swe import activity
    p = activity._pick({"picked_by": "dana", "actor": "human (dashboard)", "force_pick": True}, "o/r#5", "r1", False)
    assert p["by"] == "dana" and p["source"] == "worker:swe-build" and p["force"] is True
    assert p["identity"] == {"actor": "human (dashboard)", "request_id": "r1"}
    assert activity._pick({}, "o/r#5", "r1", False)["by"] == "human (dashboard)"
    assert activity._pick({}, "o/r#5", "r1", True) is None and activity._pick({}, "", "r1", False) is None
