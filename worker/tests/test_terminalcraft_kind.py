"""TerminalCraftKind delegates to validation.py. Its checks are run from validation.py's own source, because importing
the module connects it to the live data folders and Kafka."""
import ast
import asyncio
import re
import shutil
import types
from pathlib import Path

import pytest

from pipeline_worker.kinds import TerminalCraftKind, load_kind
from pipeline_worker.platforms import Kind, load_profile

ROOT = Path(__file__).resolve().parents[2]
VALIDATION = ROOT / "worker" / "pipeline_worker" / "validation.py"
TEMPLATE = ROOT / "config" / "template"


def validation_from_source() -> types.ModuleType:
    """REQUIRED, TEMPLATE_IDENTITY and structural_problems() exactly as validation.py defines them."""
    tree = ast.parse(VALIDATION.read_text())
    keep = [n for n in tree.body
            if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("REQUIRED", "TEMPLATE_IDENTITY")
                                                  for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name == "structural_problems")]
    mod = types.ModuleType("validation_from_source")
    mod.re, mod.Path = re, Path
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(VALIDATION), "exec"), mod.__dict__)
    assert callable(mod.structural_problems) and mod.REQUIRED
    return mod


class Recorder(types.ModuleType):
    """A stand-in for validation that records what the kind asks of it."""

    def __init__(self, problems=(), validated=None):
        super().__init__("recorder")
        self.REQUIRED = ["a.txt"]
        self.calls = []
        self._problems, self._validated = list(problems), validated

    def structural_problems(self, vdir):
        self.calls.append(("structural_problems", vdir))
        return list(self._problems)

    async def validate_version(self, inp):
        self.calls.append(("validate_version", inp))
        return self._validated


@pytest.fixture
def real():
    return TerminalCraftKind(validation=validation_from_source())


@pytest.fixture
def task(tmp_path):
    d = tmp_path / "task"
    shutil.copytree(TEMPLATE, d)
    (d / "dev" / "validate.py").write_text("print('{}')\n")
    return d


def test_it_is_a_kind_named_by_the_realm_profile(real):
    p = load_profile("realm-terminalcraft")
    assert isinstance(real, Kind)
    assert (real.kind, real.rv_realm) == (p.kind, p.rv_realm) == ("terminalcraft", "terminalcraft")
    assert isinstance(load_kind(p, validation=validation_from_source()), TerminalCraftKind)
    with pytest.raises(ValueError):
        TerminalCraftKind(load_profile("helix-swe-multimodal"))


def test_required_files_and_template_are_todays(real):
    assert real.required_files() == validation_from_source().REQUIRED == list(load_profile("realm-terminalcraft").required_files)
    assert real.template == TEMPLATE
    config = (ROOT / "worker" / "pipeline_worker" / "config.py").read_text()
    assert 'PIPELINE_TEMPLATE = CONFIG / "template"' in config and "TEMPLATE_TASK = PIPELINE_TEMPLATE" in config
    assert real.protected_paths() == ["instruction.md"]


def test_a_complete_task_passes_and_nothing_is_written(real, task):
    before = sorted((p.relative_to(task), p.read_bytes()) for p in task.rglob("*") if p.is_file())
    res = real.check(task)
    assert [(r.name, r.status, r.blocking, r.blocks) for r in res] == [("terminalcraft/structure", "passed", True, False)]
    assert sorted((p.relative_to(task), p.read_bytes()) for p in task.rglob("*") if p.is_file()) == before


@pytest.mark.parametrize("damage, name", [
    (lambda d: (d / "dev" / "validate.py").unlink(), "terminalcraft/required-files"),
    (lambda d: (d / "environment" / "Dockerfile").write_text("FROM python:3.12\nCOPY tests /tests\n"), "terminalcraft/agent-image"),
    (lambda d: (d / "task.toml").write_text((d / "task.toml").read_text().replace('environment_mode = "separate"', "")),
     "terminalcraft/task-toml"),
    (lambda d: (d / "environment" / "data_contract.md").write_text("rules\n"), "terminalcraft/no-contract-files"),
    (lambda d: (d / "dev" / "INSTRUCTION_FACTS.md").unlink(), "terminalcraft/facts-list"),
])
def test_each_problem_becomes_one_blocking_result(real, task, damage, name):
    damage(task)
    problems = validation_from_source().structural_problems(task)
    res = real.check(task)
    assert problems and [r.message for r in res] == problems
    assert all(r.status == "failed" and r.blocks and r.source == "native" for r in res)
    assert name in {r.name for r in res}


def test_it_delegates_and_changes_nothing_it_is_given(tmp_path):
    rec = Recorder(problems=["missing tests/test.sh"],
                   validated={"ok": False, "problems": ["shortcut passes every hidden case"], "table": {}})
    kind = TerminalCraftKind(validation=rec)
    assert kind.required_files() == ["a.txt"]
    assert [r.name for r in kind.check(tmp_path)] == ["terminalcraft/required-files"]
    inp = {"family_id": "f", "version": 2}
    out = asyncio.run(kind.validate(inp))
    assert out is rec._validated
    assert rec.calls == [("structural_problems", tmp_path), ("validate_version", inp)]
    assert [(r.name, r.message) for r in kind.results(out)] == [("terminalcraft/solvers", "shortcut passes every hidden case")]
    assert [(r.name, r.status) for r in kind.results({"ok": True, "problems": []})] == [("terminalcraft/validation", "passed")]
    assert kind.results({"ok": False, "problems": []})[0].blocks


def test_there_are_no_variants(real, task, tmp_path):
    assert real.prepare_variant(task, "", tmp_path / "out") == task
    assert not (tmp_path / "out").exists()
    with pytest.raises(ValueError):
        real.prepare_variant(task, "strip_media", tmp_path / "out")


def test_running_code_is_not_rewired():
    pkg = ROOT / "worker" / "pipeline_worker"
    assert "return await validation.validate_version(inp)" in (pkg / "activities.py").read_text()
    for f in pkg.glob("*.py"):
        text = f.read_text()
        if f.name == "desk.py":  # the desk is built on the platform contracts; the TerminalCraft path never imports it
            continue
        assert not re.search(r"^\s*(from \.(kinds|platforms)\b|import pipeline_worker\.(kinds|platforms))", text, re.M), f
        assert not re.search(r"^\s*(from \.desk\b|from \. import (.*\b)?desk\b|import pipeline_worker\.desk\b)", text, re.M), f
