"""End-to-end driver for one swe_multimodal task: PR -> verified folder with study facts, at the media hold.

The one build path: the SweBuild activity (POST /api/swe/build) and `pipeline helix build` both call run(). It chains
the swe modules in order and stops at the first human hold:

    pick -> resolve -> dedup -> download -> assemble -> oracle -> qc -> draft -> HOLD: media

  pick      mark the PR as picked by this person (swe.picks); someone else's pick stops the run before any work

  resolve   the PR's metadata (gh api, cached); it must be merged
  dedup     the PR-identity ledger (one PR -> one task)
  download  create the task folder from the platform's template (the name is kept for the event contract; a task
            claimed on the platform is downloaded by the person, see docs/helix-swe.md)
  assemble  swe.build.assemble: vendor, split, configs, F2P/P2P from the grading harness, growth, docstrings
  oracle    one Harbor oracle trial on local Docker
  qc        swe.qc.preflight without media (the media does not exist yet)
  draft     study facts outside the task (swe.study); prose drafts only when a drafting agent is injected

Every step that needs an external tool (gh, docker, rv, harbor, a model) is a callable on ``Driver`` with a real
default, so the orchestration -- sequencing, cached stages, and stopping at human holds -- is testable with fakes. The
run state lives outside the task, in ~/helix-work/<task>/build.json: a re-run for the same PR skips the stages already
done, and ``resume=True`` re-runs QC with the accepted media and reports the remaining human holds.

Assist mode: the driver never writes instruction.md or any human-only field; study drafts stay outside the task; the
media comes from a reviewed capture; upload, claim and submit go through the connector, approve-gated.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import build, dedup, picks, qc, study
from .common import read_json, task_name, task_work_dir, write_json

# Auto stages the driver runs, in order; everything after `media` is a human/connector hold.
AUTO_STAGES = ("resolve", "dedup", "download", "assemble", "oracle", "qc", "draft")
HUMAN_HOLDS = ("media", "instruction", "reasoning", "upload")


@dataclass
class RunResult:
    pr: str
    task_dir: str = ""
    done: list[str] = field(default_factory=list)
    hold: Optional[str] = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    pick: dict = field(default_factory=dict)      # this run's pick: {action, key, picked_by, picked_at}

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_json(self) -> str:
        return json.dumps(self.__dict__, indent=2, default=str)


def _notify(d: "Driver", stage: str, res: "RunResult") -> None:
    """Fire the per-stage hook (used by the Temporal activity to emit events). Never fails the run."""
    if d.on_stage:
        try:
            d.on_stage(stage, res)
        except Exception:  # noqa: BLE001 - telemetry must never break the build
            pass


def state_path(task_dir: Path) -> Path:
    """The run state, outside the task folder: ~/helix-work/<task>/build.json."""
    return task_work_dir(task_name(Path(task_dir))) / "build.json"


def _save(res: RunResult) -> None:
    if res.task_dir:
        write_json(state_path(Path(res.task_dir)), json.loads(res.to_json()))


def _load(task_dir: Path) -> Optional[RunResult]:
    d = read_json(state_path(Path(task_dir)), None)
    if not isinstance(d, dict) or "pr" not in d:
        return None
    return RunResult(**{k: d.get(k) for k in RunResult.__dataclass_fields__ if k in d})


# --- real default implementations (shell out; overridden in tests) -----------------------------
def _resolve_pr(pr: str) -> dict:
    """Resolve a PR ref to {source, base_commit, head, num, repo, description, language} through gh / the REST API."""
    from .github import GitHub
    ident = dedup.pr_identity(pr)
    if not ident:
        raise RuntimeError(f"could not parse a PR identity from {pr!r}")
    repo, num = ident.split("#")
    owner, name = repo.split("/")
    data = GitHub().pull(owner, name, int(num))
    if not data:
        raise RuntimeError(f"no metadata for {ident} (not found, or the GitHub API refused)")
    if not data.get("merged"):
        raise RuntimeError(f"{ident} is not merged")
    return {"source": f"https://github.com/{repo}.git", "base_commit": data["base"]["sha"], "head": data["head"]["sha"],
            "num": int(num), "repo": repo, "description": (data.get("title") or "").strip(),
            "language": str(((data.get("base") or {}).get("repo") or {}).get("language") or "").lower()}


def _create_task(pr: str, dest: Path, profile=None, task: str | None = None) -> Path:
    """The task folder, from the platform's template (an existing scaffold for the same task is kept). ``task`` names
    it in task.toml and so picks its work dir, ~/helix-work/<task>, which must not be inside the folder."""
    dest = Path(dest)
    if (dest / "task.toml").is_file():
        return dest
    from .common import template_dir
    task = task or dest.name
    work = task_work_dir(task).resolve()
    if work == dest.resolve() or dest.resolve() in work.parents:
        raise RuntimeError(f"the work dir {work} would be inside the task folder {dest}; pick another --out or --task")
    return build.scaffold(dest, task, template_dir(profile))


def _plain_engine():
    from .engines import PlainEngine
    return PlainEngine()


@dataclass
class Driver:
    """Injectable external-tool steps. Each defaults to the real implementation; tests pass fakes."""
    resolve_pr: Callable[[str], dict] = _resolve_pr
    download: Callable[..., Path] = _create_task
    dedup_check: Callable = dedup.check_candidate
    assemble: Callable = build.assemble
    make_test_runner: Optional[Callable] = None   # (meta, task_dir) -> run_tests(apply_gold) -> statuses or log
    oracle: Optional[Callable[[Path], dict]] = None   # (task_dir) -> {"ok": bool, "detail": str}
    qc: Callable = qc.preflight
    qc_runner: Optional[Callable] = None
    draft_instruction: Callable = study.draft_instruction
    draft_reasoning: Callable = study.draft_reasoning
    agent: Optional[Callable[[str], str]] = None
    make_engine: Optional[Callable] = None        # () -> authoring engine for fix rounds and docstrings
    ledger_path: Optional[Path] = None
    run_probe: bool = False
    fix_rounds: int = 4
    gold_repeats: int = 2
    growth_rounds: int = 4
    aim_p2p: int = 100
    docstrings: bool = True
    on_stage: Optional[Callable[[str, "RunResult"], None]] = None   # called after each stage (events)
    # who starts this build: picks.pick() keyword arguments {by, source, identity?, context?, force?}; None = no mark
    pick: Optional[dict] = None


def _call_download(d: Driver, pr: str, dest: Path, profile, task: str | None = None) -> Path:
    import inspect
    try:
        params = inspect.signature(d.download).parameters
    except (TypeError, ValueError):
        params = {}
    if "task" in params:
        return d.download(pr, dest, profile, task=task)
    return d.download(pr, dest, profile) if len(params) >= 3 else d.download(pr, dest)


def run(pr: str, *, workdir, driver: Optional[Driver] = None, profile=None,
        task_dir: Optional[Path] = None, resume: bool = False, task: Optional[str] = None) -> RunResult:
    """Build one swe task from ``pr``, stopping at the first human hold. Idempotent per stage: a stage already in the
    saved state for this PR is skipped. ``resume`` re-runs QC with the accepted media and advances the human holds."""
    d = driver or Driver()
    workdir = Path(workdir)

    if resume and task_dir:
        res = _load(Path(task_dir)) or RunResult(pr=pr, task_dir=str(task_dir))
        res.task_dir = res.task_dir or str(task_dir)
        return _resume(res, d, profile)

    dest = Path(task_dir) if task_dir else workdir / _slug(pr)
    saved = _load(dest) if (dest / "task.toml").is_file() or dest.is_dir() else None
    if saved and dedup.pr_identity(saved.pr) == dedup.pr_identity(pr) and not saved.hold:
        res = saved
        res.problems = []
    else:
        res = RunResult(pr=pr)

    if d.pick and pr:
        # Every build start is a pick (not a cached stage): a PR someone else picked is refused before any work.
        try:
            got = picks.pick(pr, **d.pick)
            res.pick = {"action": got["action"], "key": got["key"], "picked_by": got["mark"]["picked_by"],
                        "picked_at": got["mark"]["picked_at"]}
        except picks.PickConflict as e:
            res.problems.append(f"pick refused: {e}")
            _save(res)
            return res
        except Exception as e:  # noqa: BLE001 - the mark is bookkeeping; a broken store must not stop the build
            res.warnings.append(f"could not record the pick: {e}")

    def step(name: str, fn) -> bool:
        """Run one stage; record + persist. Return True to continue, False to stop (problem/hold)."""
        if name in res.done:
            return True
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            res.problems.append(f"{name} failed: {e}")
            _save(res)
            _notify(d, name, res)
            return False
        res.done.append(name)
        _save(res)
        _notify(d, name, res)
        return True

    def _resolve():
        res.meta = d.resolve_pr(pr)
    if not step("resolve", _resolve):
        return res

    def _dedup():
        verdict = d.dedup_check(pr, ledger_path=d.ledger_path)
        res.warnings.extend(verdict.get("warnings") or [])
        if not verdict.get("ok"):
            raise RuntimeError("; ".join(verdict.get("reasons") or ["duplicate PR"]))
    if not step("dedup", _dedup):
        return res

    def _download():
        res.task_dir = str(_call_download(d, pr, dest, profile, task))
    if not step("download", _download):
        return res

    def _assemble():
        m = res.meta
        tdir = Path(res.task_dir)
        work = task_work_dir(task_name(tdir))
        compute_tests = d.make_test_runner({**m, "work_dir": work}, tdir) if d.make_test_runner else None
        engine = d.make_engine() if d.make_engine else None
        min_p2p = int(((getattr(profile, "data", {}) or {}).get("build") or {}).get("min_pass_to_pass", 0)) \
            if compute_tests else 0
        br = d.assemble(tdir, source=m["source"], base_commit=m["base_commit"], head=m["head"],
                        test_cmd=m.get("test_cmd"),  # the PR title stays out of task.toml: it can name the fix
                        compute_tests=compute_tests, pr=m.get("num"), work_dir=work, engine=engine,
                        fix_rounds=d.fix_rounds if engine else 0, gold_repeats=d.gold_repeats,
                        growth_rounds=d.growth_rounds if compute_tests else 0, aim_p2p=d.aim_p2p,
                        min_p2p=min_p2p, docstrings=d.docstrings and engine is not None)
        res.meta["manifest"] = getattr(br, "manifest", {})
        res.warnings.extend(getattr(br, "warnings", None) or [])
        if getattr(br, "problems", None):
            raise RuntimeError("; ".join(br.problems))
    if not step("assemble", _assemble):
        return res

    def _oracle():
        if not d.oracle:
            res.warnings.append("oracle skipped (no runner injected); run `pipeline helix check --oracle` before upload")
            return
        o = d.oracle(Path(res.task_dir))
        if not o.get("ok"):
            raise RuntimeError(f"oracle did not pass: {o.get('detail', '')}")
    if not step("oracle", _oracle):
        return res

    def _qc():
        rep = d.qc(Path(res.task_dir), require_media=False, run_probe=d.run_probe,
                   run_oracle=False, runner=d.qc_runner, profile=profile,
                   out_dir=task_work_dir(task_name(Path(res.task_dir))) / "checks")
        res.meta["qc"] = {"ready": rep.get("ready"), "server_only": rep.get("server_only"),
                          "human_pending": rep.get("human_pending")}
        if rep.get("rv_check", {}).get("ran") and not rep.get("ready"):
            raise RuntimeError("QC not clean (see rv check / grading-ID linter): " + ", ".join(rep.get("blocking") or []))
    if not step("qc", _qc):
        return res

    def _draft():
        d.draft_instruction(Path(res.task_dir), agent=d.agent, profile=profile)
        d.draft_reasoning(Path(res.task_dir), agent=d.agent, profile=profile)
        try:
            dedup.record_pr(pr, task=Path(res.task_dir).name, path=d.ledger_path)
        except Exception as e:  # noqa: BLE001 - ledger is advisory; don't fail the build on it
            res.warnings.append(f"could not record PR in the ledger: {e}")
    if not step("draft", _draft):
        return res

    res.hold = "media"
    _save(res)
    return res


def _resume(res: RunResult, d: Driver, profile) -> RunResult:
    """After the person accepted a capture: re-run QC with media and advance to the next human hold."""
    if not res.task_dir:
        res.problems.append("no task_dir in saved state; cannot resume")
        return res
    rep = d.qc(Path(res.task_dir), require_media=True, run_probe=d.run_probe, run_oracle=False,
               runner=d.qc_runner, profile=profile)
    res.meta["qc_with_media"] = {"ready": rep.get("ready"), "media": rep.get("media"),
                                 "server_only": rep.get("server_only"), "human_pending": rep.get("human_pending")}
    if not rep.get("ready"):
        res.hold = "media"
        res.problems = [p for p in (rep.get("media", {}) or {}).get("problems", [])] or \
            [f"QC not clean: {', '.join(rep.get('blocking') or [])}"]
        _save(res)
        return res
    if "media" not in res.done:
        res.done.append("media")
    res.problems = []
    res.hold = "instruction"   # next: the person writes instruction.md (ai_drafts=false), then reasoning, then upload
    _save(res)
    return res


def _slug(pr: str) -> str:
    ident = dedup.pr_identity(pr) or pr
    return ident.replace("/", "__").replace("#", "-")


def _format(res: RunResult) -> str:
    lines = [f"swe build -- {res.pr}", f"task_dir: {res.task_dir or '(none)'}", ""]
    for s in AUTO_STAGES:
        mark = "ok" if s in res.done else ("FAIL" if res.problems and s not in res.done else "..")
        lines.append(f"  [{mark:>4}] {s}")
    for w in res.warnings:
        lines.append(f"  ! {w}")
    for p in res.problems:
        lines.append(f"  x {p}")
    if res.pick:
        lines.append(f"  picked by {res.pick.get('picked_by')} since {res.pick.get('picked_at')} ({res.pick.get('action')})")
    lines.append("")
    if res.hold:
        rest = HUMAN_HOLDS[HUMAN_HOLDS.index(res.hold):] if res.hold in HUMAN_HOLDS else [res.hold]
        lines.append(f"HOLD: {res.hold} (person) -- remaining: {', '.join(rest)}")
        lines.append(f"   after the capture is accepted:  pipeline helix resume {res.task_dir}")
    elif res.problems:
        lines.append("stopped on a problem above; fix and re-run (completed stages are cached).")
    return "\n".join(lines)
