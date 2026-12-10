"""Every profile folder loads, and the draft Helix profiles agree with the rv 0.0.155 realm they were built from.

The template checks read profiles/_rv_baseline.json, so they need no rv. The check-id test reads rv's source and runs
only where rv 0.0.155 itself is installed.
"""
import fnmatch
import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from pipeline_worker.platforms import PROFILES_DIR, load_profile, list_profiles

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("rv_drift", ROOT / "bin" / "rv_drift.py")
rv_drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rv_drift)

BASELINE = json.loads((PROFILES_DIR / "_rv_baseline.json").read_text())
FOLDERS = sorted(d.name for d in PROFILES_DIR.iterdir() if d.is_dir() and not d.name.startswith((".", "_")))
DRAFTS = [p for p in list_profiles() if load_profile(p).data.get("template", {}).get("source") == "rv"]
HELIX_DRAFTS = ["helix-cloud-dev", "helix-code-translate-build", "helix-cyber-swe", "helix-frontier-code",
                "helix-gpu-bench", "helix-tb-tasks"]


@pytest.mark.parametrize("folder", FOLDERS)
def test_every_profile_folder_loads(folder):
    assert (PROFILES_DIR / folder / "profile.toml").is_file(), f"profiles/{folder} has no profile.toml"
    p = load_profile(folder)
    assert p.id == folder and len(p.sha256) == 64


def test_the_draft_profiles_are_all_there():
    assert set(HELIX_DRAFTS) <= set(DRAFTS)
    assert set(FOLDERS) == set(list_profiles())


def test_every_profile_names_a_realm_in_the_baseline():
    for pid in list_profiles():
        assert load_profile(pid).rv_realm in BASELINE["realms"], pid


def in_template(path: str, files: list[str]) -> bool:
    return any(f == path or f.startswith(path.rstrip("/") + "/") or fnmatch.fnmatchcase(f, path) for f in files)


@pytest.mark.parametrize("profile_id", DRAFTS)
def test_a_draft_profile_matches_its_rv_template(profile_id):
    p = load_profile(profile_id)
    assert p.kind == p.rv_realm == p.data["template"]["rv_realm"]
    files = [f.removeprefix("template/") for f in BASELINE["realms"][p.rv_realm]["template"]["files"]]
    build = p.data["build"]
    named = list(p.required_files) + list(build.get("managed_files", []))
    named += [f for group in build.get("backend_files", {}).values() for f in group]
    for f in named:
        assert in_template(f, files), f"{profile_id}: {f} is not in rv's {p.rv_realm} template"
    for f in build.get("managed_files", []):
        assert f in p.required_files or any(f.startswith(r + "/") for r in p.required_files), \
            f"{profile_id}: managed {f} is not required"


@pytest.mark.parametrize("profile_id", HELIX_DRAFTS)
def test_a_helix_draft_is_off_marks_its_guesses_and_cites_its_sources(profile_id):
    p = load_profile(profile_id)
    assert p.mode == "off" and p.platform == "helix" and p.connector == "helix"
    assert p.ai_drafts is False and p.is_protected("instruction.md")
    assert p.action("dispute") == "human" and p.action("message_agent") == "human"
    text = (p.path / "profile.toml").read_text()
    assert text.count("# GUESS:") >= 5
    sources = (p.path / "SOURCES.md").read_text()
    assert f"rv/realms/{p.rv_realm}/" in sources and "## Unknown until" in sources


@pytest.mark.parametrize("profile_id", HELIX_DRAFTS)
def test_a_helix_draft_uses_the_swe_multimodal_screening_target(profile_id):
    p = load_profile(profile_id)
    assert [(s.name, s.attempts) for s in p.stages] == [("frontier", 4), ("cheap", 4)]
    for f in range(5):
        tier = p.decide({"frontier": {"passes": f}, "cheap": {"passes": 0}})
        assert (tier == "READY") == (1 <= f <= 2), (f, tier)


def installed_rv():
    site = rv_drift.find_site_packages(rv_drift.DEFAULT_RV)
    if site is None or rv_drift.package_version(site, "realm-verifier") != BASELINE["packages"]["realm-verifier"]:
        return None
    return site


@pytest.mark.skipif(installed_rv() is None, reason="rv 0.0.155 is not installed here")
@pytest.mark.parametrize("profile_id", DRAFTS)
def test_a_draft_profile_names_only_real_rv_checks(profile_id):
    site = installed_rv()
    p = load_profile(profile_id)
    task = tomllib.loads((site / "rv" / "realms" / p.rv_realm / "template" / "task.toml").read_text())
    assert task["task"]["name"].startswith(p.data["template"]["task_name_prefix"])
    assert task["metadata"]["environment_id"] == p.data["template"]["environment_id"]
    every = source(site / "rv") + source(site / "seaworthy")
    for group, ids in p.data["checks"]["rv"].items():
        for check_id in ids:
            assert defined(check_id, every), f"{profile_id}: {group} {check_id} is not defined in rv"


def source(folder: Path) -> str:
    return "\n".join(f.read_text(errors="replace") for f in sorted(folder.rglob("*.py")))


def defined(check_id: str, every: str) -> bool:
    """A check id as a literal or a rule function, or as <realm>/<name> that rv builds from a literal "<name>"."""
    if f'"{check_id}"' in every or f"def {check_id}(" in every:
        return True
    realm, _, name = check_id.partition("/")
    return bool(name) and f'"{name}"' in every
