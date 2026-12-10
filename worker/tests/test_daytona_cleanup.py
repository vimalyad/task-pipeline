"""Daytona sandbox labels, lifetime and cleanup (harbor_runs). Every HTTP call goes to an in-memory fake of the Daytona API;
job folders, the sweeper ledger and events live in tmp_path."""
import asyncio
import json
import re
from types import SimpleNamespace

import httpx
import pytest
from temporalio.exceptions import ApplicationError

from pipeline_worker import harbor_runs as H

FID = "backport-to-a-diverged-fork-6a60a752"
LONG_FID = "agent-resume-orphan-ledger-resume-partia-d3b6bab4"
LABEL_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,61}[A-Za-z0-9])?$")


class FakeDaytona:
    """GET/DELETE /sandbox and /snapshots with label filtering, cursors and includeErroredDeleted like the real API."""

    def __init__(self):
        self.sandboxes: list[dict] = []
        self.snapshots: list[dict] = []
        self.calls: list[tuple[str, str, dict]] = []
        self.list_status: int | None = None
        self.snapshot_list_status: int | None = None
        self.delete_status: dict[str, int] = {}
        self.delete_raises: set[str] = set()
        self.ignore_filter = False
        self.page_size = 200
        self.events: list[tuple[str, str | None, dict]] = []

    def add(self, sid: str, labels: dict, state: str = "started", desired: str | None = None) -> dict:
        s = {"id": sid, "name": sid, "state": state, "desiredState": desired or state, "labels": dict(labels)}
        self.sandboxes.append(s)
        return s

    def ids(self) -> set[str]:
        return {s["id"] for s in self.sandboxes}

    def lists(self) -> list[dict]:
        return [p for m, path, p in self.calls if m == "GET" and path == "/sandbox"]

    def deletes(self) -> list[str]:
        return [path.rsplit("/", 1)[1] for m, path, _ in self.calls if m == "DELETE" and path.startswith("/sandbox/")]

    def request(self, method, url, headers=None, timeout=None, params=None, **kw):
        assert url.startswith(H.DAYTONA + "/"), url
        assert (headers or {}).get("Authorization") == "Bearer test-key"
        path = url[len(H.DAYTONA):]
        params = dict(params or {})
        self.calls.append((method, path, params))
        req = httpx.Request(method, url)

        def resp(status, body):
            return httpx.Response(status, json=body, request=req)

        if method == "GET" and path == "/sandbox":
            if self.list_status:
                return resp(self.list_status, {"message": "listing refused", "statusCode": self.list_status})
            assert "labels" in params, "the whole organisation must never be listed"
            want = json.loads(params["labels"])
            items = [s for s in self.sandboxes
                     if self.ignore_filter or all(s["labels"].get(k) == v for k, v in want.items())]
            if params.get("includeErroredDeleted") != "true":
                items = [s for s in items if not (s["state"] == "error" and s["desiredState"] == "destroyed")]
            start = int(params.get("cursor") or 0)
            end = start + self.page_size
            return resp(200, {"items": items[start:end], "nextCursor": str(end) if end < len(items) else None})
        if method == "DELETE" and path.startswith("/sandbox/"):
            sid = path.rsplit("/", 1)[1]
            if sid in self.delete_raises:
                raise httpx.ConnectError("connection reset", request=req)
            if sid in self.delete_status:
                return resp(self.delete_status[sid], {"message": "delete refused"})
            if sid not in self.ids():
                return resp(404, {"message": "not found"})
            self.sandboxes = [s for s in self.sandboxes if s["id"] != sid]
            return resp(200, {})
        if method == "GET" and path == "/snapshots":
            if self.snapshot_list_status:
                return resp(self.snapshot_list_status, {"message": "listing refused"})
            return resp(200, {"items": self.snapshots, "totalPages": 1})
        if method == "DELETE" and path.startswith("/snapshots/"):
            sid = path.rsplit("/", 1)[1]
            self.snapshots = [s for s in self.snapshots if s["id"] != sid]
            return resp(200, {})
        raise AssertionError(f"unexpected Daytona call: {method} {path}")


@pytest.fixture(autouse=True)
def api(monkeypatch, tmp_path):
    fake = FakeDaytona()
    monkeypatch.setattr(H.httpx, "request", fake.request)
    monkeypatch.setitem(H.SECRETS, "DAYTONA_API_KEY", "test-key")
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.setattr(H, "JOBS", jobs)
    monkeypatch.setattr(H, "SWEPT", tmp_path / "swept.json")
    monkeypatch.setattr(H, "_hcfg", lambda: {})
    monkeypatch.setattr(H.proc, "live_jobs", lambda: set())
    monkeypatch.setattr(H.proc, "kill_registered", lambda **kw: [])
    monkeypatch.setattr(H, "subprocess", SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(stdout="")))
    monkeypatch.setattr(H.db, "family_row", lambda fid: None)
    monkeypatch.setattr(H, "emit", lambda type_, fid=None, version=None, **p: fake.events.append((type_, fid, p)))
    return fake


@pytest.fixture
def events(api):
    return api.events


def job_dir(job: str, done: bool = True, mock: bool = False, trials: tuple = ()):
    d = H.JOBS / job
    d.mkdir()
    (d / (".mock" if mock else ".daytona")).write_text("")
    if done:
        (d / ".pipeline-done.json").write_text("{}")
    for t in trials:
        (d / t).mkdir()
    return job


def ours(fake: FakeDaytona, sid: str, job: str, fid: str = FID, **kw) -> dict:
    return fake.add(sid, {**H.sandbox_labels(job, fid), "harbor.managed": "true", "harbor.session_id": f"{sid}__env"}, **kw)


def swept() -> dict:
    return json.loads(H.SWEPT.read_text()) if H.SWEPT.exists() else {}


# ------------------------------------------------------------------------------------------ labels and Harbor arguments
def test_label_value_keeps_short_values_and_hashes_the_rest():
    assert H.label_value(FID) == FID
    long_job = f"{LONG_FID}-v1-haiku-1-r1-nosnap"
    assert len(long_job) > 63
    v = H.label_value(long_job)
    assert len(v) <= 63 and LABEL_RE.match(v) and v == H.label_value(long_job)
    assert v.startswith(LONG_FID[:40])
    assert H.label_value(long_job) != H.label_value(long_job.replace("-r1-", "-r2-"))
    for odd in ("a b", "-x-", "café", "", "a" * 200, "/"):
        assert LABEL_RE.match(H.label_value(odd)), odd
    assert H.label_value("a b") != H.label_value("a-b")


def test_harbor_command_labels_every_sandbox_with_explicit_lifetime():
    job = f"{LONG_FID}-v2-luna-1-r1-nosnap"
    cmd = H._cmd("/tasks/t", job, "luna", 4, 4, False, None, family_id=LONG_FID)
    ek = dict(cmd[i + 1].split("=", 1) for i, a in enumerate(cmd) if a == "--ek")
    parsed = {k: json.loads(v) for k, v in ek.items()}   # Harbor parses each --ek value as JSON
    assert parsed["auto_snapshot"] is False
    assert parsed["labels"] == {"task-pipeline.managed": "true", "task-pipeline.source": "harbor-run",
                                "task-pipeline.family": LONG_FID, "task-pipeline.job": H.label_value(job)}
    assert all(isinstance(v, str) and LABEL_RE.match(v) for v in parsed["labels"].values())
    assert not any(k.startswith("harbor.") for k in parsed["labels"])   # Harbor reserves its own keys
    assert parsed["auto_stop_interval_mins"] == 30 and parsed["ttl_minutes"] == 360
    assert parsed["auto_delete_interval_mins"] == 0
    assert cmd[cmd.index("--job-name") + 1] == job and cmd[cmd.index("-e") + 1] == "daytona"


def test_lifetime_comes_from_settings_and_ignores_bad_values(monkeypatch):
    monkeypatch.setattr(H, "_hcfg", lambda: {"sandbox_auto_stop_min": 20, "sandbox_ttl_min": 120})
    assert H.sandbox_lifecycle() == {"auto_stop_interval_mins": 20, "auto_delete_interval_mins": 0, "ttl_minutes": 120}
    for bad in (0, -5, "30", True, 1.5, None):
        monkeypatch.setattr(H, "_hcfg", lambda bad=bad: {"sandbox_auto_stop_min": bad, "sandbox_ttl_min": bad})
        assert H.sandbox_lifecycle() == {"auto_stop_interval_mins": 30, "auto_delete_interval_mins": 0, "ttl_minutes": 360}


# ------------------------------------------------------------------------------------------ listing
@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_listing_raises_on_any_non_2xx(api, status):
    api.list_status = status
    with pytest.raises(H.DaytonaError) as e:
        H.list_sandboxes(H.owned_labels())
    assert e.value.status == status and f"HTTP {status}" in str(e.value)
    assert "test-key" not in str(e.value)


def test_listing_refuses_a_filter_without_our_labels(api):
    for labels in ({}, {"harbor.managed": "true"}, {H.LABEL_MANAGED: "true"}, {H.LABEL_SOURCE: "harbor-run"}):
        with pytest.raises(ValueError):
            H.list_sandboxes(labels)
    assert api.calls == []


def test_listing_filters_on_the_server_and_includes_errored_deletes(api):
    job = f"{FID}-v1-oracle-1"
    ours(api, "errored", job, state="error", desired="destroyed")
    ours(api, "other-job", f"{FID}-v1-oracle-2")
    api.add("other-project", {"app": "x", "trapdoor": "cu"})
    got = H.list_sandboxes(H.owned_labels(job=job))
    assert [s["id"] for s in got] == ["errored"]
    (params,) = api.lists()
    assert json.loads(params["labels"]) == H.owned_labels(job=job)
    assert params["includeErroredDeleted"] == "true"


def test_listing_follows_the_cursor(api):
    api.page_size = 2
    for i in range(5):
        ours(api, f"s{i}", f"{FID}-v1-oracle-1")
    assert len(H.list_sandboxes(H.owned_labels(family=FID))) == 5
    assert [p.get("cursor") for p in api.lists()] == [None, "2", "4"]


def test_a_server_that_ignores_the_filter_cannot_widen_a_delete(api):
    """The audit's look-alikes: another project's Harbor sandboxes with our vN__xxxxxxx trial naming."""
    job = job_dir(f"{FID}-v1-oracle-1", trials=("v1__VrqqiR8", "v1__pMpwMJC"))
    api.ignore_filter = True
    api.add("lookalike-1", {"harbor.environment_name": "FEND1", "harbor.session_id": "v1__VrqqiR8__env", "harbor.managed": "true"})
    api.add("lookalike-2", {"harbor.environment_name": "FEND1", "harbor.session_id": "v1__pMpwMJC__env", "harbor.managed": "true",
                            H.LABEL_JOB: H.label_value(job)})   # even with our job label, without managed/source it is not ours
    ours(api, "mine", job)
    r = H.delete_job_sandboxes(job)
    assert r["deleted"] == ["mine"] and api.deletes() == ["mine"]
    assert {"lookalike-1", "lookalike-2"} <= api.ids()


# ------------------------------------------------------------------------------------------ deletes
def test_delete_outcomes_are_recorded_not_raised(api):
    job = f"{FID}-v1-oracle-1"
    items = [ours(api, "ok", job), ours(api, "boom", job), ours(api, "reset", job), ours(api, "busy", job, state="destroying"),
             ours(api, "gone", job)]
    api.sandboxes = [s for s in api.sandboxes if s["id"] != "gone"]   # deleted meanwhile: 404
    api.delete_status["boom"] = 500
    api.delete_raises.add("reset")
    r = H.delete_sandboxes(items)
    assert r["found"] == 5 and r["deleted"] == ["ok"] and r["gone"] == ["gone"] and r["pending"] == ["busy"]
    assert [(f["id"], f["status"]) for f in r["failed"]] == [("boom", 500), ("reset", None)]
    assert r["failed"][0]["job"] == H.label_value(job) and r["failed"][0]["error"] == "delete refused"
    assert "busy" not in api.deletes()
    assert not H.cleanup_ok(r)


def test_delete_refuses_a_sandbox_without_our_label(api):
    with pytest.raises(ValueError):
        H.delete_sandboxes([{"id": "x", "labels": {"harbor.managed": "true"}}])
    assert api.calls == []


def test_mock_jobs_make_no_daytona_call(api):
    job = job_dir(f"dryrun-{FID}-v1-oracle-1", mock=True)
    assert H.delete_job_sandboxes(job)["found"] == 0
    assert api.calls == []


def test_end_of_job_cleanup_records_a_listing_error(api, events):
    job = job_dir(f"{FID}-v1-oracle-1")
    api.list_status = 429
    assert H._cleanup_job(job, FID) is None
    ((t, fid, p),) = events
    assert t == "sandboxes.cleanup_failed" and fid == FID and "HTTP 429" in p["error"]


def test_end_of_job_cleanup_records_failed_deletes(api, events):
    job = job_dir(f"{FID}-v1-oracle-1")
    ours(api, "a", job)
    ours(api, "b", job)
    api.delete_status["b"] = 409
    r = H._cleanup_job(job, FID)
    assert r["deleted"] == ["a"]
    assert [e[0] for e in events] == ["sandboxes.deleted", "sandboxes.cleanup_failed"]
    assert events[1][2]["failed"][0]["status"] == 409


# ------------------------------------------------------------------------------------------ sweeper
def test_sweep_marks_a_job_only_when_every_delete_succeeded_or_404(api, events):
    a = job_dir(f"{FID}-v1-oracle-1")
    b = job_dir(f"{FID}-v1-oracle-2")
    c = job_dir(f"{FID}-v1-oracle-3")   # no sandboxes left at all
    ours(api, "a1", a)
    ours(api, "a2", a)
    ours(api, "b1", b)
    api.delete_status["a2"] = 500
    api.delete_status["b1"] = 404
    r = H.sweep_once()
    assert r["jobs_checked"] == 3 and r["jobs_swept"] == 2 and r["sandboxes_deleted"] == 1 and r["sandboxes_gone"] == 1
    assert [f["id"] for f in r["sandbox_failures"]] == ["a2"] and r["ok"] is False
    assert set(swept()) == {"sbx:" + b, "sbx:" + c}
    assert len(api.lists()) == 1   # one filtered listing per sweep, whatever the number of jobs
    assert events[-1][0] == "sweeper.cleaned" and events[-1][2]["ok"] is False

    del api.delete_status["a2"]   # the failed delete is retried on the next sweep
    r = H.sweep_once()
    assert r["jobs_checked"] == 1 and r["sandboxes_deleted"] == 1 and r["ok"] is True
    assert "sbx:" + a in swept() and "a2" not in api.ids()


def test_sweep_marks_nothing_when_the_listing_fails(api, events):
    job_dir(f"{FID}-v1-oracle-1")
    api.list_status = 401
    r = H.sweep_once()
    assert r["ok"] is False and "HTTP 401" in r["errors"][0]
    assert not any(k.startswith("sbx:") for k in swept())
    assert events[-1][0] == "sweeper.cleaned"


def test_sweep_leaves_running_and_unfinished_jobs_alone(api, monkeypatch, events):
    live = job_dir(f"{FID}-v1-oracle-1")
    unfinished = job_dir(f"{FID}-v1-oracle-2", done=False)
    finished = job_dir(f"{FID}-v1-oracle-3")
    monkeypatch.setattr(H.proc, "live_jobs", lambda: {live})
    for sid, job in (("live", live), ("unfinished", unfinished), ("finished", finished)):
        ours(api, sid, job)
    api.add("not-ours", {"harbor.session_id": "v1__abcdefg__env"})
    r = H.sweep_once()
    assert r["sandboxes_deleted"] == 1 and api.deletes() == ["finished"]
    assert {"live", "unfinished", "not-ours"} <= api.ids()
    (params,) = api.lists()
    assert json.loads(params["labels"]) == H.owned_labels()


def test_sweep_waits_for_a_sandbox_that_is_still_being_destroyed(api, events):
    job = job_dir(f"{FID}-v1-oracle-1")
    ours(api, "busy", job, state="destroying")
    r = H.sweep_once()
    assert r["sandboxes_pending"] == ["busy"] and r["ok"] is True and "sbx:" + job not in swept()


# ------------------------------------------------------------------------------------------ CleanupFamily
def test_family_cleanup_records_failures_and_fails_the_activity(api, events):
    j1 = job_dir(f"{FID}-v1-oracle-1")
    j2 = job_dir(f"{FID}-v2-luna-1")
    ours(api, "ok", j1)
    ours(api, "stuck", j2)
    ours(api, "other-family", "other-fam-v1-oracle-1", fid="other-fam")
    api.delete_status["stuck"] = 500
    with pytest.raises(ApplicationError) as e:
        asyncio.run(H.cleanup_family({"family_id": FID, "keep_version": 0}))
    assert e.value.type == "DaytonaCleanupIncomplete" and not e.value.non_retryable
    ((t, fid, p),) = events
    assert t == "family.cleaned" and fid == FID
    assert p["ok"] is False and p["sandboxes_found"] == 2 and p["sandboxes_deleted"] == 1
    assert [(f["id"], f["status"]) for f in p["sandbox_failures"]] == [("stuck", 500)]
    assert "other-family" in api.ids()
    (params,) = api.lists()
    assert json.loads(params["labels"]) == H.owned_labels(family=FID) and params["includeErroredDeleted"] == "true"


def test_family_cleanup_records_a_listing_error(api, events):
    job_dir(f"{FID}-v1-oracle-1")
    api.list_status = 429
    res = H.cleanup_family_sync(FID)
    assert res["ok"] is False and "HTTP 429" in res["errors"][0]
    assert events[0][0] == "family.cleaned" and events[0][2]["errors"] == res["errors"]


def test_family_cleanup_succeeds_and_finds_errored_deletes(api, events):
    j = job_dir(f"{FID}-v1-oracle-1")
    ours(api, "hidden", j, state="error", desired="destroyed")
    ours(api, "gone", j)
    api.delete_status["gone"] = 404
    res = asyncio.run(H.cleanup_family({"family_id": FID}))
    assert res["ok"] is True and res["sandboxes_deleted"] == 1 and res["sandboxes_gone"] == 1
    assert "hidden" not in api.ids()


def test_family_cleanup_of_a_dry_run_makes_no_daytona_call(api, events):
    job_dir("dryrun-x-v1-oracle-1", mock=True)
    res = H.cleanup_family_sync("dryrun-x")
    assert res["ok"] is True and api.calls == []


# ------------------------------------------------------------------------------------------ snapshots
def test_snapshot_listing_raises_on_non_2xx(api):
    api.snapshot_list_status = 401
    with pytest.raises(H.DaytonaError):
        H.delete_snapshots({"harbor__0123456789ab__snapshot"})
