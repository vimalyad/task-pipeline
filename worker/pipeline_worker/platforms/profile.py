"""Profiles: one folder per platform x task kind, profiles/<id>/profile.toml plus any files beside it.

A profile is pure data. load_profile() validates it and returns a Profile with its content hash, so a family can pin the
exact profile it started with.
"""
from __future__ import annotations

import fnmatch
import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .contracts import ACTION_MODES, Capability
from .tiers import MissingStage, RuleError, TierRules, compile_expr

PROFILES_DIR = Path(__file__).resolve().parents[3] / "profiles"
SCHEMA_VERSION = 1
MODES = ("off", "dryrun", "assist", "auto")
AUTHORING = ("rv-opencode", "helix-author", "plain")
_IDENT = re.compile(r"^[a-z][a-z0-9_]*$")
_PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class ProfileError(ValueError):
    def __init__(self, where: str, problems: list[str]):
        super().__init__(f"{where}: " + "; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Stage:
    name: str
    models: tuple[str, ...]
    attempts: int
    stop_when_passes_exceed: int | None = None
    variant: str = ""
    group: str = ""
    run_if: str = ""


@dataclass(frozen=True)
class Profile:
    id: str
    platform: str
    kind: str
    connector: str
    mode: str
    rv_realm: str
    required_files: tuple[str, ...]
    stages: tuple[Stage, ...]
    tier_rules: TierRules
    target: str
    human_only: tuple[str, ...]
    ai_drafts: bool
    study_drafts: bool
    study_dir: str
    actions: Mapping[str, str]
    path: Path
    sha256: str
    data: Mapping = field(repr=False)

    def stage(self, name: str) -> Stage:
        for s in self.stages:
            if s.name == name:
                return s
        raise KeyError(name)

    def decide(self, ladder: dict) -> str | None:
        """The tier of a ladder ({stage: counts}); None when a stage the rules need never ran."""
        return self.tier_rules.decide(ladder)

    def should_run(self, stage: str, ladder: dict) -> bool:
        """Whether a stage runs, given the stages before it (its run_if; no run_if = always). A run_if that names a stage
        which never ran is false: the workflow (pipeline.profile.LadderSpec.runnable) skips that stage too."""
        s = self.stage(stage)
        if not s.run_if:
            return True
        fn, _ = compile_expr(s.run_if)
        try:
            return bool(fn(ladder))
        except MissingStage:
            return False

    def action(self, capability: Capability | str) -> str:
        return self.actions.get(Capability(capability).value, "auto")

    def is_protected(self, name: str) -> bool:
        """True for a human-only file or field (patterns from [human] only)."""
        return any(fnmatch.fnmatchcase(name, p) for p in self.human_only)

    def study_path(self, task: str) -> Path | None:
        """Where study drafts for a task go (outside the task folder); None when the profile has none."""
        if not self.study_drafts:
            return None
        return Path(self.study_dir.format(task=task)).expanduser()


def _safe_rel(p: object) -> bool:
    return isinstance(p, str) and bool(p) and not p.startswith("/") and ".." not in Path(p).parts


def _str_list(v: object) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def validate(data: dict, folder: str) -> list[str]:
    """Every problem in one profile (empty = valid)."""
    out: list[str] = []
    p = data.get("profile")
    if not isinstance(p, dict):
        return ["[profile] is missing"]
    if p.get("schema_version") != SCHEMA_VERSION:
        out.append(f"[profile] schema_version must be {SCHEMA_VERSION}")
    if p.get("id") != folder or not _PROFILE_ID.match(str(p.get("id", ""))):
        out.append(f"[profile] id must equal its folder name {folder!r}")
    for k in ("platform", "kind", "connector"):
        if not isinstance(p.get(k), str) or not p.get(k):
            out.append(f"[profile] {k} must be a non-empty string")
    if p.get("mode") not in MODES:
        out.append(f"[profile] mode must be one of {MODES}")

    b = data.get("build") or {}
    if b.get("authoring") not in AUTHORING:
        out.append(f"[build] authoring must be one of {AUTHORING}")
    if not _str_list(b.get("required_files")) or not all(_safe_rel(x) for x in b.get("required_files") or []):
        out.append("[build] required_files must be a non-empty list of relative paths")

    c = data.get("checks") or {}
    if not isinstance(c.get("rv_realm"), str) or not c.get("rv_realm"):
        out.append("[checks] rv_realm must be a non-empty string")
    if not isinstance(c.get("blocking_probes", []), list) or not all(isinstance(x, str) for x in c.get("blocking_probes", [])):
        out.append("[checks] blocking_probes must be a list of strings")
    waivers = c.get("waivers", [])
    if not isinstance(waivers, list):
        out.append("[[checks.waivers]] must be a list of tables")
        waivers = []
    seen_waivers = set()
    for i, w in enumerate(waivers):
        if not isinstance(w, dict) or not isinstance(w.get("check"), str) or not w.get("check") \
                or not isinstance(w.get("reason"), str) or not w.get("reason").strip():
            out.append(f"[[checks.waivers]] #{i + 1} needs a check id and a reason")
        elif w["check"] in seen_waivers:
            out.append(f"[[checks.waivers]] {w['check']} is waived twice")
        else:
            seen_waivers.add(w["check"])
    ph = c.get("pending_human", {})
    if not isinstance(ph, dict) or not all(isinstance(v, str) and v for v in ph.values()):
        out.append("[checks.pending_human] must map check ids to the person's part")

    ev = data.get("evaluate") or {}
    models = ev.get("models") or {}
    if not isinstance(models, dict) or not models:
        out.append("[evaluate.models] must name each model key with its harness and model")
        models = {}
    for k, m in models.items():
        if not isinstance(m, dict) or not isinstance(m.get("harness"), str) or not isinstance(m.get("model"), str):
            out.append(f"[evaluate.models] {k} needs harness and model strings")
    stages = ev.get("stages")
    names: list[str] = []
    if not isinstance(stages, list) or not stages:
        out.append("[[evaluate.stages]] must list at least one stage")
        stages = []
    for i, s in enumerate(stages):
        where = f"[[evaluate.stages]] #{i + 1}"
        if not isinstance(s, dict):
            out.append(f"{where} must be a table")
            continue
        n = s.get("name")
        if not isinstance(n, str) or not _IDENT.match(n):
            out.append(f"{where} name must be a lower-case identifier")
        elif n in names:
            out.append(f"{where} name {n!r} is used twice")
        if not _str_list(s.get("models")):
            out.append(f"{where} models must be a non-empty list")
        else:
            for m in s["models"]:
                if m not in models:
                    out.append(f"{where} model {m!r} is not in [evaluate.models]")
        a = s.get("attempts")
        if isinstance(a, bool) or not isinstance(a, int) or a < 1:
            out.append(f"{where} attempts must be a positive integer")
        st = s.get("stop_when_passes_exceed")
        if st is not None and (isinstance(st, bool) or not isinstance(st, int) or st < 0 or (isinstance(a, int) and st > a)):
            out.append(f"{where} stop_when_passes_exceed must be an integer from 0 to attempts")
        for k in ("variant", "group", "run_if"):
            if k in s and not isinstance(s[k], str):
                out.append(f"{where} {k} must be a string")
        if s.get("run_if"):
            try:
                compile_expr(s["run_if"], names)
            except RuleError as e:
                out.append(f"{where} run_if: {e}")
        if isinstance(n, str):
            names.append(n)

    ps = data.get("prescreen")
    if ps is not None:
        if not isinstance(ps, dict):
            out.append("[prescreen] must be a table")
        else:
            for k, v in (ps.get("models") or {}).items():
                if k not in models:
                    out.append(f"[prescreen.models] {k!r} is not in [evaluate.models]")
                if not isinstance(v, str) or "/" not in v:
                    out.append(f"[prescreen.models] {k} must be a provider/model string")
            b = ps.get("budget_usd")
            if b is not None and (isinstance(b, bool) or not isinstance(b, (int, float)) or b <= 0):
                out.append("[prescreen] budget_usd must be a positive number")
            cap = ps.get("agent_timeout_cap_sec")
            if cap is not None and (isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap <= 7200):
                out.append("[prescreen] agent_timeout_cap_sec must be between 1 and 7200")
            for k in (ps.get("skip") or {}):
                if k not in models:
                    out.append(f"[prescreen.skip] {k!r} is not in [evaluate.models]")

    d = data.get("decide") or {}
    tiers = d.get("tiers")
    if not _str_list(tiers) or len(set(tiers)) != len(tiers):
        out.append("[decide] tiers must be a list of distinct names")
        tiers = []
    if d.get("target") not in tiers:
        out.append("[decide] target must be one of the tiers")
    try:
        TierRules(d.get("rules") or [], tiers, names)
    except RuleError as e:
        out.append(f"[decide] rules: {e}")

    h = data.get("human") or {}
    if not isinstance(h.get("only", []), list) or not all(isinstance(x, str) and x for x in h.get("only", [])):
        out.append("[human] only must be a list of file or field patterns")
    if not isinstance(h.get("ai_drafts"), bool):
        out.append("[human] ai_drafts must be true or false")
    if not isinstance(h.get("study_drafts", False), bool):
        out.append("[human] study_drafts must be true or false")
    if h.get("study_drafts") or "study_dir" in h:
        sd = h.get("study_dir")
        if not isinstance(sd, str) or "{task}" not in sd:
            out.append("[human] study_dir must be a path containing {task}")
        elif not (sd.startswith("~/") or sd.startswith("/")):
            out.append("[human] study_dir must be absolute or start with ~/ (outside every task folder)")
    if not _str_list(h.get("submit_requires", [])) and h.get("submit_requires", []) != []:
        out.append("[human] submit_requires must be a list of human-only files or fields")
    captured = (data.get("media") or {}).get("captured_by", "human")
    if captured not in ("human", "pipeline"):
        out.append("[media] captured_by must be human or pipeline")
    acts = h.get("actions") or {}
    if not isinstance(acts, dict):
        out.append("[human] actions must be a table")
        acts = {}
    known = {c.value for c in Capability}
    for k, v in acts.items():
        if k not in known:
            out.append(f"[human] actions: {k!r} is not a connector capability ({', '.join(sorted(known))})")
        if v not in ACTION_MODES:
            out.append(f"[human] actions: {k} must be one of {ACTION_MODES}")
    return out


def profile_hash(folder: Path) -> str:
    """sha256 over every file of the profile folder (path and bytes), so any edit gives a new hash."""
    h = hashlib.sha256()
    for f in sorted(x for x in folder.rglob("*") if x.is_file()):
        rel = f.relative_to(folder)
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        h.update(str(rel).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def list_profiles(root: Path = PROFILES_DIR) -> list[str]:
    return sorted(d.name for d in Path(root).iterdir() if (d / "profile.toml").is_file()) if Path(root).is_dir() else []


def load_profile(profile: str | Path, root: Path = PROFILES_DIR) -> Profile:
    """Loads and validates profiles/<id>/profile.toml (or a profile folder given as a path)."""
    folder = Path(profile) if isinstance(profile, Path) or "/" in str(profile) else Path(root) / str(profile)
    f = folder / "profile.toml"
    if not f.is_file():
        raise ProfileError(str(folder), ["profile.toml not found"])
    try:
        data = tomllib.loads(f.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ProfileError(str(f), [f"not valid TOML: {e}"]) from None
    problems = validate(data, folder.name)
    if problems:
        raise ProfileError(str(f), problems)
    p, ev, d, h = data["profile"], data["evaluate"], data["decide"], data["human"]
    stages = tuple(Stage(name=s["name"], models=tuple(s["models"]), attempts=s["attempts"],
                         stop_when_passes_exceed=s.get("stop_when_passes_exceed"), variant=s.get("variant", ""),
                         group=s.get("group", ""), run_if=s.get("run_if", "")) for s in ev["stages"])
    return Profile(id=p["id"], platform=p["platform"], kind=p["kind"], connector=p["connector"], mode=p["mode"],
                   rv_realm=data["checks"]["rv_realm"], required_files=tuple(data["build"]["required_files"]),
                   stages=stages, tier_rules=TierRules(d["rules"], d["tiers"], [s.name for s in stages]),
                   target=d["target"], human_only=tuple(h.get("only", [])), ai_drafts=h["ai_drafts"],
                   study_drafts=h.get("study_drafts", False), study_dir=h.get("study_dir", ""),
                   actions=MappingProxyType(dict(h.get("actions") or {})), path=folder, sha256=profile_hash(folder),
                   data=MappingProxyType(data))
