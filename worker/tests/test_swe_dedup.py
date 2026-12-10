"""Tests for the swe_multimodal pre-build duplicate gate (swe_dedup)."""
import json

import pytest

from pipeline_worker.swe import dedup as swe_dedup


@pytest.mark.parametrize("ref,expected", [
    ("https://github.com/pygments/pygments/pull/3051", "pygments/pygments#3051"),
    ("https://github.com/pygments/pygments/issues/3051", "pygments/pygments#3051"),
    ("github.com/pygments/pygments/pull/3051", "pygments/pygments#3051"),
    ("pygments/pygments#3051", "pygments/pygments#3051"),
    ("Pygments/Pygments#3051", "pygments/pygments#3051"),  # case-folded
    ("  pygments/pygments#3051  ", "pygments/pygments#3051"),  # trimmed
    ("https://github.com/psf/requests/pull/42", "psf/requests#42"),
])
def test_pr_identity(ref, expected):
    assert swe_dedup.pr_identity(ref) == expected


@pytest.mark.parametrize("bad", ["", "not a url", "pygments/pygments", "https://example.com/x/y/pull/1"])
def test_pr_identity_rejects_junk(bad):
    assert swe_dedup.pr_identity(bad) is None


def test_ledger_round_trip(tmp_path):
    led = tmp_path / "pr_ledger.json"
    pid = swe_dedup.record_pr("https://github.com/pygments/pygments/pull/3051", task="pyg-task", slug="abc", path=led)
    assert pid == "pygments/pygments#3051"
    data = json.loads(led.read_text())
    assert "pygments/pygments#3051" in data
    assert data["pygments/pygments#3051"]["task"] == "pyg-task"


def test_record_is_idempotent(tmp_path):
    led = tmp_path / "pr_ledger.json"
    swe_dedup.record_pr("pygments/pygments#3051", task="first", path=led)
    swe_dedup.record_pr("pygments/pygments#3051", task="second", path=led)  # same id
    data = json.loads(led.read_text())
    assert data["pygments/pygments#3051"]["task"] == "first"  # not overwritten


def test_record_rejects_bad_ref(tmp_path):
    with pytest.raises(ValueError):
        swe_dedup.record_pr("not-a-pr", task="x", path=tmp_path / "l.json")


def test_check_candidate_blocks_known_pr(tmp_path):
    led = tmp_path / "pr_ledger.json"
    swe_dedup.record_pr("pygments/pygments#3051", task="already-built", path=led)
    v = swe_dedup.check_candidate("https://github.com/pygments/pygments/pull/3051",
                                  ledger_path=led, run_similarity=False)
    assert v["ok"] is False
    assert v["pr_id"] == "pygments/pygments#3051"
    assert any("already in the ledger" in r for r in v["reasons"])


def test_check_candidate_allows_new_pr(tmp_path):
    led = tmp_path / "pr_ledger.json"  # empty
    v = swe_dedup.check_candidate("psf/requests#42", ledger_path=led, run_similarity=False)
    assert v["ok"] is True
    assert v["pr_id"] == "psf/requests#42"
    assert v["reasons"] == []
    # the seeded-ideas reminder is always present as a warning
    assert any("seeded ideas" in w for w in v["warnings"])


def test_check_candidate_unparseable_ref(tmp_path):
    v = swe_dedup.check_candidate("garbage", ledger_path=tmp_path / "l.json", run_similarity=False)
    assert v["ok"] is False
    assert v["pr_id"] is None


def test_similarity_is_advisory_and_injectable(tmp_path):
    led = tmp_path / "pr_ledger.json"

    class FakeProc:
        stdout = "Similar problems:\n 87%  some/other-task  built last week\n 42%  unrelated\n"
        stderr = ""

    v = swe_dedup.check_candidate("psf/requests#42", task_dir=tmp_path, ledger_path=led,
                                  run_similarity=True, runner=lambda cmd: FakeProc())
    # text near-dups never block (ok stays True), but they surface as a warning
    assert v["ok"] is True
    assert v["similarity"]["ran"] is True
    assert len(v["similarity"]["rows"]) == 2
    assert any("near-dup" in w for w in v["warnings"])


def test_similarity_missing_rv_is_non_fatal(tmp_path):
    def boom(cmd):
        raise FileNotFoundError("rv")
    out = swe_dedup.similarity_candidates(tmp_path, runner=boom)
    assert out["ran"] is False and "not found" in out["error"]
