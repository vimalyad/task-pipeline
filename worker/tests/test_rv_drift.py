"""bin/rv_drift.py against a fake rv install, and the committed baseline. Nothing here runs rv or needs it."""
import importlib.util
import json
from pathlib import Path

from pipeline_worker.platforms import PROFILES_DIR

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("rv_drift", ROOT / "bin" / "rv_drift.py")
rv_drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rv_drift)

BASELINE = PROFILES_DIR / "_rv_baseline.json"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def fake_rv(tmp_path: Path, version: str = "0.0.155") -> Path:
    """A uv tool folder shaped like the real one, with two realms and a little shared code."""
    tool = tmp_path / "realm-verifier"
    sp = tool / "lib" / "python3.13" / "site-packages"
    write(sp / "rv" / "__init__.py", f'__version__ = "{version}"\n')
    write(sp / f"realm_verifier-{version}.dist-info" / "METADATA", f"Name: realm-verifier\nVersion: {version}\n")
    write(sp / "m1_seaworthy-0.3.14.dist-info" / "METADATA", "Name: m1-seaworthy\nVersion: 0.3.14\n")
    write(sp / "rv" / "checks" / "base.py", "class Check: ...\n")
    write(sp / "rv" / "rules.py", "BASE_RULES = []\n")
    write(sp / "rv" / "realms" / "__init__.py", "")
    write(sp / "rv" / "realms" / "alpha" / "template" / "task.toml", 'name = "alpha/__ID__"\n')
    write(sp / "rv" / "realms" / "alpha" / "template" / ".agents" / "SKILL.md", "skill\n")
    write(sp / "rv" / "realms" / "alpha" / "checks.py", 'ID = "alpha/one"\n')
    write(sp / "rv" / "realms" / "alpha" / "TUTORIAL.md", "how to\n")
    write(sp / "rv" / "realms" / "alpha" / "__pycache__" / "checks.cpython-313.pyc", "bytecode")
    write(sp / "rv" / "realms" / "beta" / "template" / "instruction.md", "<!-- write me -->\n")
    write(sp / "rv" / "realms" / "beta" / "checks" / "__init__.py", "CHECKS = []\n")
    write(sp / "rv" / "realms" / "beta" / "examples" / "one" / "task.toml", "x = 1\n")
    return tool


def fake_profiles(tmp_path: Path) -> Path:
    root = tmp_path / "profiles"
    write(root / "p-alpha" / "profile.toml", '[checks]\nrv_realm = "alpha"\n')
    write(root / "p-alpha-too" / "profile.toml", '[checks]\nrv_realm = "alpha"\n')
    write(root / "p-beta" / "profile.toml", '[checks]\nrv_realm = "beta"\n')
    write(root / "broken" / "profile.toml", "[checks\n")
    return root


def run(tool, base, profiles, *extra, capsys):
    code = rv_drift.main(["--rv", str(tool), "--baseline", str(base), "--profiles", str(profiles), *extra])
    return code, capsys.readouterr()


def test_no_drift_right_after_writing_the_baseline(tmp_path, capsys):
    tool, profiles, base = fake_rv(tmp_path), fake_profiles(tmp_path), tmp_path / "baseline.json"
    code, out = run(tool, base, profiles, "--write-baseline", capsys=capsys)
    assert code == 0 and "rv 0.0.155, 2 realms" in out.out
    data = json.loads(base.read_text())
    assert data["packages"] == {"realm-verifier": "0.0.155", "m1-seaworthy": "0.3.14", "harbor": None}
    alpha = data["realms"]["alpha"]
    assert sorted(alpha["template"]["files"]) == ["template/.agents/SKILL.md", "template/task.toml"]
    assert list(alpha["checks"]["files"]) == ["checks.py"] and list(alpha["other"]["files"]) == ["TUTORIAL.md"]
    assert list(data["realms"]["beta"]["other"]["files"]) == ["examples/one/task.toml"]
    assert sorted(data["shared"]["files"]) == ["checks/base.py", "rules.py"]
    code, out = run(tool, base, profiles, capsys=capsys)
    assert code == 0 and out.out.rstrip().endswith("no drift")
    code, out = run(tool, base, profiles, "--json", capsys=capsys)
    assert code == 0 and json.loads(out.out)["drift"] is False


def test_every_kind_of_change_is_reported(tmp_path, capsys):
    tool, profiles, base = fake_rv(tmp_path), fake_profiles(tmp_path), tmp_path / "baseline.json"
    run(tool, base, profiles, "--write-baseline", capsys=capsys)
    sp = tool / "lib" / "python3.13" / "site-packages"
    realms = sp / "rv" / "realms"
    (realms / "alpha" / "checks.py").write_text('ID = "alpha/two"\n')
    write(realms / "alpha" / "template" / "tests" / "test.sh", "#!/bin/bash\n")
    (realms / "beta" / "template" / "instruction.md").unlink()
    write(realms / "gamma" / "template" / "task.toml", "y = 2\n")
    (realms / "alpha" / "__pycache__" / "checks.cpython-313.pyc").write_text("other bytecode")
    (sp / "rv" / "rules.py").write_text("BASE_RULES = [1]\n")
    (sp / "realm_verifier-0.0.155.dist-info").rename(sp / "realm_verifier-0.0.156.dist-info")
    (sp / "realm_verifier-0.0.156.dist-info" / "METADATA").write_text("Version: 0.0.156\n")

    code, out = run(tool, base, profiles, "--json", capsys=capsys)
    report = json.loads(out.out)
    assert code == 1 and report["drift"] is True
    assert report["packages"]["realm-verifier"] == {"baseline": "0.0.155", "installed": "0.0.156", "changed": True}
    assert report["packages"]["m1-seaworthy"]["changed"] is False
    alpha = report["realms"]["alpha"]
    assert alpha["status"] == "changed" and alpha["profiles"] == ["p-alpha", "p-alpha-too"]
    assert alpha["groups"]["checks"] == {"changed": ["checks.py"], "added": [], "removed": []}
    assert alpha["groups"]["template"]["added"] == ["template/tests/test.sh"]
    assert "other" not in alpha["groups"]                       # the .pyc change is ignored
    assert report["realms"]["beta"]["groups"]["template"]["removed"] == ["template/instruction.md"]
    assert report["realms"]["gamma"] == {"status": "added", "profiles": []}
    assert report["shared"] == {"changed": ["rules.py"], "added": [], "removed": []}

    code, out = run(tool, base, profiles, capsys=capsys)
    text = out.out
    assert code == 1 and "realm-verifier 0.0.156: CHANGED from 0.0.155" in text
    assert "realm alpha: checks changed (1 file: ~ checks.py) -> profiles: p-alpha, p-alpha-too" in text
    assert "realm beta: template changed (1 file: - template/instruction.md) -> profiles: p-beta" in text
    assert "realm gamma: ADDED" in text and "shared rv code: changed (1 file: ~ rules.py)" in text
    assert "latest rv on the registry: not checked" in text and text.rstrip().splitlines()[-1].startswith("DRIFT")


def test_a_removed_realm_is_drift(tmp_path, capsys):
    tool, profiles, base = fake_rv(tmp_path), fake_profiles(tmp_path), tmp_path / "baseline.json"
    run(tool, base, profiles, "--write-baseline", capsys=capsys)
    for f in sorted((tool / "lib" / "python3.13" / "site-packages" / "rv" / "realms" / "beta").rglob("*"), reverse=True):
        f.unlink() if f.is_file() else f.rmdir()
    (tool / "lib" / "python3.13" / "site-packages" / "rv" / "realms" / "beta").rmdir()
    code, out = run(tool, base, profiles, capsys=capsys)
    assert code == 1 and "realm beta: REMOVED -> profiles: p-beta" in out.out


def test_cannot_compare_without_rv_or_a_baseline(tmp_path, capsys):
    profiles = fake_profiles(tmp_path)
    code, out = run(tmp_path / "nowhere", tmp_path / "b.json", profiles, capsys=capsys)
    assert code == 2 and "no rv install found" in out.err
    code, out = run(fake_rv(tmp_path), tmp_path / "b.json", profiles, capsys=capsys)
    assert code == 2 and "--write-baseline" in out.err
    assert rv_drift.find_site_packages(tmp_path / "realm-verifier" / "lib" / "python3.13" / "site-packages")


def test_the_committed_baseline_is_rv_0_0_155():
    data = json.loads(BASELINE.read_text())
    assert data["packages"]["realm-verifier"] == "0.0.155"
    assert len(data["realms"]) == 16 and {"cyberswe", "gpubench", "devcloud", "repotranslate", "prreview",
                                           "terminalcraft", "swemultimodal"} <= set(data["realms"])
    for name, realm in data["realms"].items():
        assert set(realm) == set(rv_drift.GROUPS), name
        assert realm["template"]["files"], name
        assert all(not k.endswith(".pyc") for g in realm.values() for k in g["files"]), name
    assert data["shared"]["files"]
