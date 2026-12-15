"""The swe package's pure parts: diff splitting, Dockerfile composition, F2P/P2P from status maps, idea scoring,
rv record normalisation with waivers, media limits, and the authoring engines' guards."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.platforms import load_profile
from pipeline_worker.platforms.helix import HelixConnector
from pipeline_worker.swe import dockerfile as dfile
from pipeline_worker.swe import ids, media
from pipeline_worker.swe.engines import HelixAuthorEngine, PlainEngine, gateway_env
from pipeline_worker.swe.github import GitHub, cache_key
from pipeline_worker.swe.ideas import license_class, load_idea, score_idea
from pipeline_worker.swe.patches import is_test_path, split_diff
from pipeline_worker.swe.qc import normalise, pending_human_from_profile, waivers_from_profile

TEMPLATE = Path(__file__).parent / "fixtures" / "swe-template"
PROFILE = load_profile("helix-swe-multimodal")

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
    sp = split_diff(DIFF)
    assert [f.path for f in sp.gold] == ["pkg/lexer.py"]
    assert [f.path for f in sp.tests] == ["tests/snippets/c/test_x.txt", "src/app.test.ts"]
    assert [f.path for f in sp.dropped] == ["CHANGES"]
    assert sp.gold_diff.startswith("diff --git a/pkg/lexer.py") and "tokens" not in sp.gold_diff
    assert "+tokens" in sp.test_diff


@pytest.mark.parametrize("path,expected", [
    ("tests/test_basic_api.py", True), ("pkg/foo_test.go", True), ("src/__tests__/a.tsx", True),
    ("src/a.spec.ts", True), ("conftest.py", True), ("src/testing_utils.py", False), ("pkg/lexer.py", False),
    ("packages/x/src/index.ts", False), ("crates/a/tests/render.rs", True), ("src/latest.py", False),
])
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected


def test_split_flags_inline_rust_tests_and_missing_tests():
    d = "diff --git a/src/lib.rs b/src/lib.rs\n--- a/src/lib.rs\n+++ b/src/lib.rs\n@@ -1 +1,2 @@\n+#[cfg(test)]\n+mod t {}\n"
    sp = split_diff(d)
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


def test_ids_need_every_gold_run():
    base = {"a": "PASSED", "b": "FAILED", "c": "PASSED", "e": "PASSED"}
    g1 = {"a": "PASSED", "b": "PASSED", "c": "PASSED", "d": "PASSED", "e": "FAILED"}
    g2 = {"a": "PASSED", "b": "PASSED", "c": "FAILED", "d": "PASSED", "e": "FAILED"}
    out = ids.compute_from_statuses(base, [g1, g2])
    assert out["fail_to_pass"] == ["b", "d"] and out["pass_to_pass"] == ["a"]
    assert out["flaky"] == ["c"] and out["regressions"] == ["e"]


def test_compute_ids_accepts_status_maps_and_repeats_gold(tmp_path):
    calls = []

    def run_tests(gold):
        calls.append(gold)
        return {"t.py::a": "PASSED" if gold else "FAILED", "t.py::b": "PASSED"}
    out = ids.compute_ids(tmp_path, run_tests, gold_repeats=3)
    assert calls == [False, True, True, True]
    assert out["fail_to_pass"] == ["t.py::a"] and out["pass_to_pass"] == ["t.py::b"] and out["gold_total"] == 2


IDEA = {
    "title": "acme-widget-pr12: Chart legend overlaps the axis labels",
    "description": "acme/widget - fix legend\n\nMedia: chart.png. The archive contains the exact files used for screening.\n\n"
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
    p.write_text(json.dumps(dict(IDEA, brief={"reference_links": []})))
    assert score_idea(load_idea(p), _cache(tmp_path / "c3")).reasons[0].startswith("excluded")
    assert license_class("Apache-2.0") == "permissive" and license_class("MPL-2.0") == "restricted"


def test_github_cache_is_the_only_source_offline(tmp_path):
    gh = GitHub(cache_dir=tmp_path, offline=True)
    assert gh.pull("acme", "widget", 99) is None and gh.requests_made == 0


def test_profile_waivers_have_reasons_and_evidence():
    w = waivers_from_profile(PROFILE)
    assert set(w) == {"swemultimodal/repo-has-enough-commits", "task-id-is-realm-id", "swemultimodal/reasoning-filled-out",
                      "swemultimodal/skills-match-template", "swemultimodal/vendored-harness-matches-template"}
    assert all(x.reason and x.evidence for x in w.values())
    assert "swemultimodal/instruction-filled-out" in pending_human_from_profile(PROFILE)


def test_normalise_applies_waivers_and_pending():
    report = {"records": [
        {"check_id": "swemultimodal/repo-has-enough-commits", "status": "completed", "blocking": True,
         "output": {"outcome": "failed", "message": "no git"}},
        {"check_id": "swemultimodal/instruction-filled-out", "status": "completed", "blocking": True,
         "output": {"outcome": "failed", "message": "template"}},
        {"check_id": "swemultimodal/gold-patch-excludes-test-files", "status": "completed", "blocking": True,
         "output": {"outcome": "failed", "message": "tests in gold"}},
        {"check_id": "dockerfile-has-from", "status": "completed", "blocking": True, "output": {"outcome": "passed"}},
    ]}
    res = {r.name: r for r in normalise(report, waivers_from_profile(PROFILE), pending_human_from_profile(PROFILE))}
    assert res["swemultimodal/repo-has-enough-commits"].status == "skipped"
    assert not res["swemultimodal/repo-has-enough-commits"].blocks
    assert res["swemultimodal/instruction-filled-out"].status == "blocked"
    assert res["swemultimodal/gold-patch-excludes-test-files"].blocks
    assert res["dockerfile-has-from"].status == "passed"


def test_media_limits_names_and_content(tmp_path):
    ok = tmp_path / "bug-1.png"
    ok.write_bytes(b"\x89PNG" + b"0" * 100)
    big = tmp_path / "big.mp4"
    with big.open("wb") as f:
        f.write(b"\0\0\0\x18ftypmp42")
        f.seek(26 * 1024 * 1024)
        f.write(b"\0")
    assert media.file_problems([ok]) == []
    assert any("25 MiB" in p for p in media.file_problems([big]))
    assert any("100 MiB" in p for p in media.file_problems([ok], existing_bytes=101 * 1024 * 1024))
    for bad in ("my shot.png", "a'b.png", "x(1).png", "y[2].png", "z.bmp", ".hidden.png"):
        f = tmp_path / bad
        f.write_bytes(b"\x89PNG0")
        assert media.file_problems([f]), bad
    fake = tmp_path / "fake.png"
    fake.write_bytes(b"%PDF-1.7 not an image")
    assert any("holds pdf data" in p for p in media.file_problems([fake]))
    assert media.sniff(ok) == "png" and media.media_type("a.webm") == "video" and media.media_type("a.pdf") == "document"


# authoring engines -------------------------------------------------------------------------------------------------
def make_task(root: Path) -> Path:
    t = root / "task"
    (t / "environment" / "media").mkdir(parents=True)
    (t / "tests").mkdir()
    (t / "task.toml").write_text('schema_version = "1.1"\n[metadata]\ninstance_id = "demo"\n')
    (t / "instruction.md").write_text("<!--\ntemplate\n-->\n")
    (t / "environment" / "Dockerfile").write_text("FROM x\n")
    (t / "tests" / "config.json").write_text("{}")
    return t


def test_plain_engine_reverts_edits_outside_the_allowed_files(tmp_path):
    t = make_task(tmp_path)

    def fake_claude(argv, cwd):
        assert "--disallowedTools" in argv and "Bash" in argv[argv.index("--disallowedTools") + 1]
        (cwd / "environment" / "Dockerfile").write_text("FROM x\nRUN pip install y\n")
        (cwd / "instruction.md").write_text("the model wrote this")
        (cwd / "extra.txt").write_text("stray")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"result": "done", "usage": {"output_tokens": 5}}), "")

    res = PlainEngine(runner=fake_claude).edit(t, "fix it", ["environment/Dockerfile", "tests/config.json"])
    assert res.ok and res.changed == ["environment/Dockerfile"]
    assert sorted(res.reverted) == ["extra.txt", "instruction.md"]
    assert (t / "instruction.md").read_text() == "<!--\ntemplate\n-->\n" and not (t / "extra.txt").exists()


def test_helix_author_engine_needs_approval_and_runs_nothing_without_it(tmp_path):
    t = make_task(tmp_path)
    calls = []

    def runner(argv, cwd, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "code": "OK", "data": {"session": "s"}}), "")

    conn = HelixConnector(binary="/bin/helix", runner=runner, log_path=tmp_path / "log.jsonl")
    res = HelixAuthorEngine(conn, PROFILE.actions).edit(t, "add deps", ["environment/Dockerfile"])
    assert not res.ok and res.desk_item.kind == "approve:author" and calls == []
    res = HelixAuthorEngine(conn, PROFILE.actions, approved=True).edit(t, "add deps", ["environment/Dockerfile"])
    assert res.ok and calls[0][1:3] == ["task", "author"] and calls[0][-2:] == ["--output", "json"]


def test_gateway_env_is_built_per_command(tmp_path, monkeypatch):
    f = tmp_path / "gateway.env"
    f.write_text("GATEWAY_ANTHROPIC_BASE_URL=https://gw.example/v1\nGATEWAY_TOKEN=tok-123456789\n")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    env = gateway_env(tmp_path / "cfg", f)
    assert env["ANTHROPIC_BASE_URL"] == "https://gw.example/v1" and env["ANTHROPIC_AUTH_TOKEN"] == "tok-123456789"
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "cfg") and oct((tmp_path / "cfg").stat().st_mode)[-3:] == "700"
    assert "ANTHROPIC_BASE_URL" not in os.environ
