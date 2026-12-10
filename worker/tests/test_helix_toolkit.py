"""The Helix toolkit's pure parts: diff splitting, Dockerfile composition, idea scoring, checks, capture limits."""
import json
from pathlib import Path

import pytest

from pipeline_worker.helix import dockerfile as dfile
from pipeline_worker.helix.capture import limit_problems, name_problems, sniff
from pipeline_worker.helix.checks import normalise, pending_human_from_profile, waivers_from_profile
from pipeline_worker.helix.github import GitHub, cache_key
from pipeline_worker.helix.ideas import license_class, load_idea, score_idea
from pipeline_worker.helix.patches import is_test_path, split_pr_diff
from pipeline_worker.helix.testrun import HarnessRun, split_ids
from pipeline_worker.platforms import load_profile

TEMPLATE = Path(__file__).resolve().parents[2] / "profiles" / "helix-swe-multimodal" / "template"

DIFF = """diff --git a/pkg/lexer.py b/pkg/lexer.py
index 1..2 100644
--- a/pkg/lexer.py
+++ b/pkg/lexer.py
@@ -1 +1 @@
-a
+b
diff --git a/tests/snippets/c/test_x.txt b/tests/snippets/c/test_x.txt
new file mode 100644
--- /dev/null
+++ b/tests/snippets/c/test_x.txt
@@ -0,0 +1 @@
+tokens
diff --git a/CHANGES b/CHANGES
--- a/CHANGES
+++ b/CHANGES
@@ -1 +1,2 @@
+- fixed the lexer
diff --git a/src/app.test.ts b/src/app.test.ts
--- a/src/app.test.ts
+++ b/src/app.test.ts
@@ -1 +1 @@
-x
+y
"""


def test_split_puts_tests_and_fix_apart_and_drops_changelog():
    sp = split_pr_diff(DIFF)
    assert [f.path for f in sp.gold] == ["pkg/lexer.py"]
    assert [f.path for f in sp.tests] == ["tests/snippets/c/test_x.txt", "src/app.test.ts"]
    assert [f.path for f in sp.dropped] == ["CHANGES"]
    assert sp.gold_diff.startswith("diff --git a/pkg/lexer.py") and "tokens" not in sp.gold_diff
    assert "+tokens" in sp.test_diff and "lexer" not in sp.test_diff.split("diff --git")[1].split("\n")[0]


@pytest.mark.parametrize("path,expected", [
    ("tests/test_basic_api.py", True), ("pkg/foo_test.go", True), ("src/__tests__/a.tsx", True),
    ("src/a.spec.ts", True), ("conftest.py", True), ("src/testing_utils.py", False), ("pkg/lexer.py", False),
    ("packages/x/src/index.ts", False), ("crates/a/tests/render.rs", True), ("src/latest.py", False),
])
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected


def test_split_flags_inline_rust_tests_and_missing_tests():
    d = "diff --git a/src/lib.rs b/src/lib.rs\n--- a/src/lib.rs\n+++ b/src/lib.rs\n@@ -1 +1,2 @@\n+#[cfg(test)]\n+mod t {}\n"
    sp = split_pr_diff(d)
    assert any("cfg(test)" in n for n in sp.notes) and any("no test file" in n for n in sp.notes)


def test_dockerfile_keeps_every_realm_block():
    tmpl = (TEMPLATE / "environment" / "Dockerfile").read_text()
    out = dfile.compose(tmpl, "RUN uv pip install --system --break-system-packages pytest", "RUN cargo fetch")
    assert dfile.realm_blocks_match(tmpl, out) == []
    assert out.index(dfile.DEPS_START) < out.index("pytest") < out.index("BEGIN realm repo setup")
    assert out.index("END realm repo setup") < out.index(dfile.POST_START) < out.index("cargo fetch") < out.index("COPY media/")
    broken = out.replace("git clean -Xfd", "git clean -xfd")
    assert dfile.realm_blocks_match(tmpl, broken) == ["realm repo setup"]


def test_test_cmd_runs_whole_files():
    cmd = dfile.test_cmd("pytest", ["tests/test_a.py", "tests/snippets/c"])
    assert "::" not in cmd and cmd.startswith("python -m pytest -v")


def test_split_ids_needs_every_gold_run():
    base = HarnessRun("base", {"a": "PASSED", "b": "FAILED", "c": "PASSED"})
    g1 = HarnessRun("gold1", {"a": "PASSED", "b": "PASSED", "c": "PASSED", "d": "PASSED"})
    g2 = HarnessRun("gold2", {"a": "PASSED", "b": "PASSED", "c": "FAILED", "d": "PASSED"})
    ids = split_ids(base, [g1, g2])
    assert ids["fail_to_pass"] == ["b", "d"] and ids["pass_to_pass"] == ["a"]
    assert ids["flaky"] == ["c"] and ids["broken_by_gold"] == ["c"]


IDEA = {
    "title": "acme-widget-pr12: Chart legend overlaps the axis labels",
    "description": "acme/widget — fix legend\n\nMedia: chart.png. The archive contains the exact files used for screening.\n\n"
                   "Root cause: the legend ignores padding.\n\nScreening: Claude Opus 5.5 passed 1/4 valid runs with media and 0/2 without media.",
    "brief": {"reference_links": [{"label": "Issue", "url": "https://github.com/acme/widget/issues/11"},
                                  {"label": "Reference fix", "url": "https://github.com/acme/widget/pull/12"}]},
}


def _cache(tmp_path, license_id="MIT", merged=True, files=("src/legend.py", "tests/test_legend.py")):
    tmp_path.mkdir(parents=True, exist_ok=True)
    gh = GitHub(cache_dir=tmp_path, offline=True)
    pr = {"merged": merged, "base": {"sha": "abc", "repo": {"size": 4096, "language": "Python",
                                                             "license": {"spdx_id": license_id}}}}
    (tmp_path / cache_key("repos/acme/widget/pulls/12")).write_text(json.dumps(pr))
    (tmp_path / cache_key("repos/acme/widget/pulls/12/files?per_page=100&page=1")).write_text(
        json.dumps([{"filename": f} for f in files]))
    return gh


def test_idea_scoring_gives_reasons(tmp_path):
    p = tmp_path / "idea.json"
    p.write_text(json.dumps(IDEA))
    idea = load_idea(p)
    assert (idea.owner, idea.repo, idea.pr, idea.media) == ("acme", "widget", 12, ["chart.png"])
    assert (idea.screen_with, idea.screen_without) == ("1/4", "0/2")
    sc = score_idea(idea, _cache(tmp_path / "c1"))
    assert sc.eligible and sc.runner == "pytest" and sc.log_parser == "parse_log_pytest"
    assert sc.score == 15 + 15 + 15 + 20 + 20 + 15
    assert any(r.startswith("+15 the PR changes 1 test") for r in sc.reasons)


def test_idea_without_merged_pr_or_with_copyleft_is_not_eligible(tmp_path):
    p = tmp_path / "idea.json"
    p.write_text(json.dumps(IDEA))
    assert not score_idea(load_idea(p), _cache(tmp_path / "c1", merged=False)).eligible
    gpl = score_idea(load_idea(p), _cache(tmp_path / "c2", license_id="GPL-3.0"))
    assert not gpl.eligible and any("not permissive" in r for r in gpl.reasons)
    noref = dict(IDEA, brief={"reference_links": []})
    p.write_text(json.dumps(noref))
    assert score_idea(load_idea(p), _cache(tmp_path / "c3")).reasons[0].startswith("excluded")
    assert license_class("Apache-2.0") == "permissive" and license_class("MPL-2.0") == "restricted"


def test_profile_waivers_name_template_lag_with_evidence():
    prof = load_profile("helix-swe-multimodal")
    w = waivers_from_profile(prof)
    assert set(w) == {"swemultimodal/repo-has-enough-commits", "task-id-is-realm-id", "swemultimodal/reasoning-filled-out",
                      "swemultimodal/skills-match-template", "swemultimodal/vendored-harness-matches-template"}
    assert all(x.reason and x.evidence for x in w.values())
    assert "swemultimodal/instruction-filled-out" in pending_human_from_profile(prof)


def test_template_facts_behind_the_waivers():
    toml = (TEMPLATE / "task.toml").read_text()
    assert 'skills_dir = "/opt/helix-skills"' in toml and 'task_id = ""' in toml
    assert not (TEMPLATE / "reasoning.md").exists()
    assert "COPY skills/ /opt/helix-skills/" in (TEMPLATE / "environment" / "Dockerfile").read_text()


def test_normalise_applies_waivers_and_pending():
    prof = load_profile("helix-swe-multimodal")
    report = {"records": [
        {"check_id": "swemultimodal/repo-has-enough-commits", "status": "completed", "blocking": True,
         "output": {"outcome": "failed", "message": "no git"}},
        {"check_id": "swemultimodal/instruction-filled-out", "status": "completed", "blocking": True,
         "output": {"outcome": "failed", "message": "template"}},
        {"check_id": "swemultimodal/gold-patch-excludes-test-files", "status": "completed", "blocking": True,
         "output": {"outcome": "failed", "message": "tests in gold"}},
        {"check_id": "dockerfile-has-from", "status": "completed", "blocking": True, "output": {"outcome": "passed"}},
    ]}
    res = {r.name: r for r in normalise(report, waivers_from_profile(prof), pending_human_from_profile(prof))}
    assert res["swemultimodal/repo-has-enough-commits"].status == "skipped" and not res["swemultimodal/repo-has-enough-commits"].blocks
    assert res["swemultimodal/instruction-filled-out"].status == "blocked"
    assert res["swemultimodal/gold-patch-excludes-test-files"].blocks
    assert res["dockerfile-has-from"].status == "passed"


def test_media_limits_and_names(tmp_path):
    ok = tmp_path / "bug-1.png"
    ok.write_bytes(b"\x89PNG" + b"0" * 100)
    big = tmp_path / "big.mp4"
    with big.open("wb") as f:
        f.seek(26 * 1024 * 1024)
        f.write(b"\0")
    assert limit_problems([ok]) == []
    assert any("25 MiB" in p for p in limit_problems([big]))
    assert any("100 MiB" in p for p in limit_problems([ok], existing_bytes=101 * 1024 * 1024))
    for bad in ("my shot.png", "a'b.png", "x(1).png", "y[2].png", "z.bmp"):
        assert name_problems(bad), bad
    assert sniff(ok) == "png"
