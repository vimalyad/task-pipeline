"""Tests for the merged-PR discovery scout (swe_scout). gh is faked via injectable runners."""
import json

from pipeline_worker.swe import scout as swe_scout, dedup as swe_dedup


class Proc:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode, self.stderr = stdout, returncode, ""


def test_score_visual_outside_canon_small_with_tests(tmp_path):
    cand = {"title": "Fix lexer highlight after include", "url": "https://github.com/pygments/pygments/pull/3051",
            "repository": {"nameWithOwner": "pygments/pygments"}}
    detail = {"body": "comment colour is wrong", "files": [{"path": "pygments/lexers/c_cpp.py"},
              {"path": "tests/test_c_preproc.py"}], "additions": 20, "deletions": 4}
    s = swe_scout.score_candidate(cand, detail, ledger_path=tmp_path / "l.json")
    assert s["pr_id"] == "pygments/pygments#3051"
    assert s["score"] >= 70
    assert s["blocked"] is False
    assert any("visual" in r for r in s["reasons"])
    assert any("touches tests" in r for r in s["reasons"])


def test_canon_repo_is_downranked(tmp_path):
    cand = {"title": "render fix", "url": "https://github.com/matplotlib/matplotlib/pull/1",
            "repository": {"nameWithOwner": "matplotlib/matplotlib"}}
    s = swe_scout.score_candidate(cand, {"files": [], "additions": 10, "deletions": 1},
                                  ledger_path=tmp_path / "l.json")
    assert any("canon" in r for r in s["reasons"])
    # canon penalty should pull it below a comparable outside-canon candidate
    assert s["score"] < 40


def test_no_visual_keywords_scored_low(tmp_path):
    cand = {"title": "Fix off-by-one in parser", "url": "https://github.com/foo/bar/pull/9",
            "repository": {"nameWithOwner": "foo/bar"}}
    s = swe_scout.score_candidate(cand, {"body": "", "files": [], "additions": 5, "deletions": 0},
                                  ledger_path=tmp_path / "l.json")
    assert any("no visual keywords" in r for r in s["reasons"])


def test_ledger_blocks_candidate(tmp_path):
    led = tmp_path / "l.json"
    swe_dedup.record_pr("foo/bar#9", task="old", path=led)
    cand = {"title": "colour render fix", "url": "https://github.com/foo/bar/pull/9",
            "repository": {"nameWithOwner": "foo/bar"}}
    s = swe_scout.score_candidate(cand, {}, ledger_path=led)
    assert s["blocked"] is True
    assert any("ALREADY BUILT" in r for r in s["reasons"])


def test_search_prs_parses_json():
    rows = [{"number": 1, "title": "x", "url": "u", "repository": {"nameWithOwner": "a/b"}}]
    out = swe_scout.search_prs("q", runner=lambda cmd: Proc(json.dumps(rows)))
    assert out == rows


def test_search_prs_handles_bad_json():
    assert swe_scout.search_prs("q", runner=lambda cmd: Proc("not json")) == []


def test_discover_ranks_and_filters(tmp_path):
    led = tmp_path / "l.json"
    swe_dedup.record_pr("foo/dup#1", task="old", path=led)
    search_rows = [
        {"title": "highlight colour render bug", "url": "https://github.com/foo/good/pull/5",
         "repository": {"nameWithOwner": "foo/good"}},
        {"title": "render fix", "url": "https://github.com/foo/dup/pull/1",  # ledger-blocked
         "repository": {"nameWithOwner": "foo/dup"}},
        {"title": "refactor internal util", "url": "https://github.com/foo/boring/pull/2",  # low score
         "repository": {"nameWithOwner": "foo/boring"}},
    ]

    def runner(cmd):
        if cmd[:3] == ["gh", "search", "prs"]:
            return Proc(json.dumps(search_rows))
        # gh pr view enrichment
        url = cmd[cmd.index("view") + 1]
        if "good" in url:
            return Proc(json.dumps({"body": "colour", "files": [{"path": "tests/t.py"}],
                                    "additions": 15, "deletions": 2, "url": url}))
        return Proc(json.dumps({"files": [], "additions": 3, "deletions": 0, "url": url}))

    out = swe_scout.discover("q", runner=runner, ledger_path=led, min_score=30)
    urls = [c["url"] for c in out]
    assert "https://github.com/foo/good/pull/5" in urls
    assert "https://github.com/foo/dup/pull/1" not in urls      # ledger-blocked
    assert "https://github.com/foo/boring/pull/2" not in urls   # below min_score
    # ranked high-first
    assert out == sorted(out, key=lambda s: s["score"], reverse=True)
