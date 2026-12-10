import ast
import copy
import re
import shutil
import tomllib
from pathlib import Path

import pytest

from pipeline_worker.platforms import PROFILES_DIR, ProfileError, list_profiles, load_profile
from pipeline_worker.platforms.profile import validate

ROOT = Path(__file__).resolve().parents[2]
WORKER_PKG = ROOT / "worker" / "pipeline_worker"
JAVA = ROOT / "api" / "src" / "main" / "java" / "pipeline" / "workflow" / "TaskFamilyWorkflowImpl.java"


def const(module: str, name: str):
    """A module-level constant read from source, without importing the module (imports connect to services)."""
    tree = ast.parse((WORKER_PKG / module).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise KeyError(f"{module}:{name}")


def java_body(start: str, end: str) -> str:
    src = JAVA.read_text()
    return src[src.index(start):src.index(end)]


def test_both_profiles_load():
    assert PROFILES_DIR == ROOT / "profiles"
    assert {"realm-terminalcraft", "helix-swe-multimodal"} <= set(list_profiles())
    for pid in ("realm-terminalcraft", "helix-swe-multimodal"):
        p = load_profile(pid)
        assert p.id == pid
        assert re.fullmatch(r"[0-9a-f]{64}", p.sha256)


def test_hash_pins_the_exact_profile(tmp_path):
    src = PROFILES_DIR / "realm-terminalcraft"
    dst = tmp_path / "realm-terminalcraft"
    shutil.copytree(src, dst)
    before = load_profile(dst).sha256
    assert before == load_profile("realm-terminalcraft").sha256
    (dst / "profile.toml").write_text((dst / "profile.toml").read_text() + "\n# edited\n")
    assert load_profile(dst).sha256 != before


def test_realm_profile_matches_todays_code():
    p = load_profile("realm-terminalcraft")
    assert (p.platform, p.kind, p.connector, p.mode) == ("realm", "terminalcraft", "realm", "auto")
    assert list(p.required_files) == const("validation.py", "REQUIRED")
    assert p.data["review"]["areas"] == const("qc.py", "AREAS")
    assert p.data["instruction"]["placeholder"] == const("drafter.py", "PLACEHOLDER_MARK")
    assert len(p.data["instruction"]["banned"]) == len(const("drafter.py", "BANNED"))
    models = p.data["evaluate"]["models"]
    for key, (harness, model, _) in const("harbor_runs.py", "MODELS").items():
        if key != "oracle":
            assert models[key] == {"harness": harness, "model": model}, key

    ladder = java_body("private Map<String, Object> runLadder(", "public static String computeTier(")
    calls = re.findall(r'callStage\(v, path, "(\w+)", (\d+), (\d+), null, true\)', ladder)
    assert [(s.name, s.attempts, s.stop_when_passes_exceed) for s in p.stages] == [(n, int(a), int(x)) for n, a, x in calls]
    assert [s.group for s in p.stages if s.group] == ["luna_haiku", "luna_haiku"]

    decide = java_body("private String decide(String tier, String target)", "private void instructionGate(")
    revise = dict(re.findall(r'tier\.equals\("(\w+)"\)\) return "(\w+)"', decide))
    assert revise == {k: v for k, v in p.data["decide"]["revise"].items() if k != "below_target"}
    assert re.search(r'if \(rank\(tier\) >= rank\(target\)\) return null;\s*return "harden";', decide)
    assert p.data["decide"]["revise"]["below_target"] == "harden"
    tiers = re.search(r"List<String> TIERS = List\.of\(([^)]*)\)", JAVA.read_text()).group(1)
    assert re.findall(r'"(\w+)"', tiers) == p.data["decide"]["rank"]

    cfg = tomllib.loads((ROOT / "config" / "pipeline.toml").read_text())
    assert p.target == cfg["pipeline"]["target_tier"]
    assert p.data["oracle"]["runs"] == cfg["pipeline"]["oracle_runs"]
    assert p.data["build"]["max_repairs"] == cfg["pipeline"]["max_build_repairs"]
    assert p.data["decide"]["hardening_rounds"] == cfg["pipeline"]["hardening_rounds"]
    assert p.data["decide"]["hardening_mode"] == cfg["pipeline"]["hardening_mode"]
    assert p.rv_realm == p.data["template"]["rv_realm"] == cfg["rv_build"]["realm"]
    assert p.data["build"]["model"] == cfg["rv_build"]["model"]
    assert p.ai_drafts == (cfg["pipeline"]["instruction_mode"] == "ai_draft")
    assert (ROOT / p.data["template"]["path"] / "task.toml").is_file()
    assert p.is_protected("instruction.md")


def test_helix_profile_follows_the_users_split():
    p = load_profile("helix-swe-multimodal")
    assert (p.platform, p.kind, p.connector, p.mode, p.rv_realm) == ("helix", "swemultimodal", "helix", "assist", "swemultimodal")
    assert p.ai_drafts is False
    for a in ("claim", "upload", "submit", "author", "run_eval"):
        assert p.action(a) == "approve", a
    for a in ("dispute", "message_agent"):
        assert p.action(a) == "human", a
    assert p.action("checks") == "auto" and p.action("download") == "auto"
    for name in ("instruction.md", "metadata.reasoning.why_media", "metadata.media_origin", "rollout_analysis",
                 "review_feedback"):
        assert p.is_protected(name), name
    for name in ("environment/media/bug.png", "solution/gold_patch.diff", "tests/config.json", "environment/Dockerfile"):
        assert not p.is_protected(name), name
    assert p.data["media"]["captured_by"] == "pipeline" and p.data["media"]["origin_note_by"] == "human"
    study = p.study_path("pygments-c-lexer")
    assert study is not None and study.is_absolute() and study.parts[-2:] == ("pygments-c-lexer", "study")
    assert "helix-tasks" not in study.parts
    assert p.data["human"]["submit_requires"] == ["instruction.md", "metadata.reasoning"]
    assert p.data["checks"]["blocking_probes"] == ["media-ablation"]
    assert [(s.name, s.models, s.attempts, s.variant) for s in p.stages] == [
        ("frontier", ("opus",), 4, ""), ("no_media", ("opus",), 2, "strip_media"), ("cheap", ("haiku", "luna"), 4, "")]
    assert p.data["limits"]["unfinished_claims"] == 3
    assert len(p.data["review"]["questions"]) == 7
    assert len(p.data["human"]["reasoning"]["questions"]) == 6


def test_helix_ready_rule_is_the_screening_target():
    p = load_profile("helix-swe-multimodal")
    for f in range(5):
        for n in range(3):
            tier = p.decide({"frontier": {"passes": f}, "no_media": {"passes": n}, "cheap": {"passes": 0}})
            assert (tier == "READY") == (1 <= f <= 2 and n == 0), (f, n, tier)


def realm_data() -> dict:
    return tomllib.loads((PROFILES_DIR / "realm-terminalcraft" / "profile.toml").read_text())


def broken(edit) -> list[str]:
    d = copy.deepcopy(realm_data())
    edit(d)
    return validate(d, "realm-terminalcraft")


@pytest.mark.parametrize("edit,expect", [
    (lambda d: d["profile"].update(mode="yolo"), "mode must be one of"),
    (lambda d: d["profile"].update(id="other"), "must equal its folder name"),
    (lambda d: d["profile"].update(schema_version=2), "schema_version"),
    (lambda d: d["build"].update(authoring="by-hand"), "authoring must be one of"),
    (lambda d: d["build"].update(required_files=["../../etc/passwd"]), "required_files"),
    (lambda d: d["human"]["actions"].update(submit="sometimes"), "submit must be one of"),
    (lambda d: d["human"]["actions"].update(teleport="auto"), "not a connector capability"),
    (lambda d: d["human"].update(ai_drafts="yes"), "ai_drafts"),
    (lambda d: d["human"].update(study_dir="study"), "study_dir"),
    (lambda d: d["human"].update(study_drafts="yes"), "study_drafts"),
    (lambda d: d.setdefault("media", {}).update(captured_by="ai"), "captured_by"),
    (lambda d: d["decide"]["rules"].insert(0, {"when": "__import__('os').system('id')", "tier": "HARD"}), "rules:"),
    (lambda d: d["decide"]["rules"].insert(0, {"when": "gpt.passes > 1", "tier": "HARD"}), "not declared"),
    (lambda d: d["decide"]["rules"].insert(0, {"when": "true", "tier": "LEGENDARY"}), "is not one of"),
    (lambda d: d["decide"].update(target="LEGENDARY"), "target must be one of"),
    (lambda d: d["evaluate"]["stages"][0].update(models=["gpt-9"]), "is not in [evaluate.models]"),
    (lambda d: d["evaluate"]["stages"][0].update(attempts=0), "attempts must be a positive integer"),
    (lambda d: d["evaluate"]["stages"][0].update(stop_when_passes_exceed=9), "stop_when_passes_exceed"),
    (lambda d: d["evaluate"]["stages"][2].update(run_if="opus.passes > 1"), "not declared before it"),
    (lambda d: d["evaluate"]["stages"].append(dict(d["evaluate"]["stages"][0])), "is used twice"),
])
def test_validation_names_each_problem(edit, expect):
    problems = broken(edit)
    assert any(expect in x for x in problems), problems


def test_load_refuses_an_invalid_profile(tmp_path):
    d = tmp_path / "bad-profile"
    d.mkdir()
    (d / "profile.toml").write_text('[profile]\nschema_version = 1\nid = "bad-profile"\nmode = "auto"\n')
    with pytest.raises(ProfileError) as e:
        load_profile(d)
    assert len(e.value.problems) > 3
    with pytest.raises(ProfileError):
        load_profile(tmp_path / "missing")
