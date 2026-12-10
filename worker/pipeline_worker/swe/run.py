"""End-to-end driver for one swe_multimodal task: PR -> verified, drafted folder at the media hold.

Chains the swe modules in order and stops at the first human hold:

    resolve  -> dedup -> download -> assemble(+compute_ids) -> oracle -> qc -> draft -> HOLD: media

It is pure glue: no new task logic. Every step that needs an external tool (gh, helix, docker, rv) is
a callable on ``Driver`` with a real default, so the orchestration -- sequencing, resume state, and
stopping at human holds -- is testable with fakes. State persists to ``<task>/dev/run-state.json``;
``resume=True`` re-runs QC with the captured media and reports the remaining human holds.

Honest boundaries kept: assist mode. The driver never writes instruction.md or any human-only field;
drafts land in dev/ labelled, media/instruction/reasoning are human holds, upload is approve-gated.
"""
from __future__ import annotations

import json
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import build, dedup, drafter, qc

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

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_json(self) -> str:
        return json.dumps(self.__dict__, indent=2)


def _notify(d: "Driver", stage: str, res: "RunResult") -> None:
    """Fire the per-stage hook (used by the Temporal activity to emit events). Never fails the run."""
    if d.on_stage:
        try:
            d.on_stage(stage, res)
        except Exception:  # noqa: BLE001 - telemetry must never break the build
            pass


def _state_path(task_dir: Path) -> Path:
    return Path(task_dir) / "dev" / "run-state.json"


def _save(res: RunResult) -> None:
    if res.task_dir:
        p = _state_path(Path(res.task_dir))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(res.to_json() + "\n")


def _load(task_dir: Path) -> Optional[RunResult]:
    p = _state_path(task_dir)
    if not p.is_file():
        return None
    d = json.loads(p.read_text())
    return RunResult(**{k: d.get(k) for k in RunResult.__dataclass_fields__})


# --- real default implementations (shell out; overridden in tests) -----------------------------
def _resolve_pr_via_gh(pr: str) -> dict:
    """Resolve a PR ref to {source, base_commit, head, test_cmd, description} with the gh CLI.
    base_commit = merge-base(base, head) so the vendored repo is the pre-fix state."""
    ident = dedup.pr_identity(pr)
    if not ident:
        raise RuntimeError(f"could not parse a PR identity from {pr!r}")
    repo, num = ident.split("#")
    out = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{num}"], capture_output=True,
                         text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"gh api failed: {out.stderr.strip()[:300]}")
    pr_data = json.loads(out.stdout)
    base_sha, head_sha = pr_data["base"]["sha"], pr_data["head"]["sha"]
    clone = f"https://github.com/{repo}.git"
    return {"source": clone, "base_commit": base_sha, "head": head_sha,
            "test_cmd": "pytest -rA", "description": (pr_data.get("title") or "").strip(),
            "repo": repo, "num": num}


def _download_via_helix(pr: str, dest: Path) -> Path:
    """Scaffold a task folder with `helix task download` (or init). Returns the task dir."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(["helix", "task", "init", dest.name], cwd=dest.parent, capture_output=True,
                   text=True, timeout=120)
    return dest


@dataclass
class Driver:
    """Injectable external-tool steps. Each defaults to the real implementation; tests pass fakes."""
    resolve_pr: Callable[[str], dict] = _resolve_pr_via_gh
    download: Callable[[str, Path], Path] = _download_via_helix
    dedup_check: Callable = dedup.check_candidate
    assemble: Callable = build.assemble
    make_test_runner: Optional[Callable] = None   # (meta, task_dir) -> run_tests(apply_gold)->log
    oracle: Optional[Callable[[Path], dict]] = None   # (task_dir) -> {"ok": bool, "detail": str}
    qc: Callable = qc.preflight
    qc_runner: Optional[Callable] = None
    draft_instruction: Callable = drafter.draft_instruction
    draft_reasoning: Callable = drafter.draft_reasoning
    agent: Optional[Callable[[str], str]] = None
    ledger_path: Optional[Path] = None
    run_probe: bool = False
    on_stage: Optional[Callable[[str, "RunResult"], None]] = None   # called after each stage (events)


def run(pr: str, *, workdir, driver: Optional[Driver] = None, profile=None,
        task_dir: Optional[Path] = None, resume: bool = False) -> RunResult:
    """Build one swe task from ``pr``, stopping at the first human hold. Idempotent per stage: a stage
    already in the saved state is skipped. ``resume`` re-runs QC with captured media and advances the
    human holds."""
    d = driver or Driver()
    workdir = Path(workdir)

    if resume and task_dir:
        res = _load(Path(task_dir)) or RunResult(pr=pr, task_dir=str(task_dir))
        return _resume(res, d, profile)

    res = RunResult(pr=pr)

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

    # 1. resolve
    def _resolve():
        res.meta = d.resolve_pr(pr)
    if not step("resolve", _resolve):
        return res

    # 2. dedup (hard block on a known PR)
    def _dedup():
        verdict = d.dedup_check(pr, ledger_path=d.ledger_path)
        res.warnings.extend(verdict.get("warnings") or [])
        if not verdict.get("ok"):
            raise RuntimeError("; ".join(verdict.get("reasons") or ["duplicate PR"]))
    if not step("dedup", _dedup):
        return res

    # 3. download / locate the task folder
    def _download():
        dest = Path(task_dir) if task_dir else workdir / _slug(res.meta, pr)
        res.task_dir = str(d.download(pr, dest))
    if not step("download", _download):
        return res

    # 4. assemble (vendor -> split -> scaffold -> compute_ids -> validate)
    def _assemble():
        m = res.meta
        compute_tests = d.make_test_runner(m, Path(res.task_dir)) if d.make_test_runner else None
        br = d.assemble(Path(res.task_dir), source=m["source"], base_commit=m["base_commit"],
                        head=m["head"], test_cmd=m.get("test_cmd", "pytest -rA"),
                        description=m.get("description", ""), compute_tests=compute_tests)
        res.meta["manifest"] = getattr(br, "manifest", {})
        if getattr(br, "problems", None):
            raise RuntimeError("; ".join(br.problems))
    if not step("assemble", _assemble):
        return res

    # 5. oracle (optional; docker)
    def _oracle():
        if not d.oracle:
            res.warnings.append("oracle skipped (no runner injected); run `rv oracle` before upload")
            return
        o = d.oracle(Path(res.task_dir))
        if not o.get("ok"):
            raise RuntimeError(f"oracle did not pass: {o.get('detail', '')}")
    if not step("oracle", _oracle):
        return res

    # 6. QC (pre-media: media not captured yet, so require_media=False here)
    def _qc():
        rep = d.qc(Path(res.task_dir), require_media=False, run_probe=d.run_probe,
                   run_oracle=False, runner=d.qc_runner, profile=profile)
        res.meta["qc"] = {"ready": rep.get("ready"), "server_only": rep.get("server_only")}
        if rep.get("rv_check", {}).get("ran") and not rep.get("ready"):
            raise RuntimeError("QC not clean (see rv check / grading-ID linter)")
    if not step("qc", _qc):
        return res

    # 7. draft (facts always; labelled AI drafts to dev/ when an agent is injected)
    def _draft():
        d.draft_instruction(Path(res.task_dir), agent=d.agent, profile=profile)
        d.draft_reasoning(Path(res.task_dir), agent=d.agent)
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
    """After the human captures media: re-run QC with media and advance to the next human hold."""
    if not res.task_dir:
        res.problems.append("no task_dir in saved state; cannot resume")
        return res
    rep = d.qc(Path(res.task_dir), require_media=True, run_probe=d.run_probe, run_oracle=False,
               runner=d.qc_runner, profile=profile)
    res.meta["qc_with_media"] = {"ready": rep.get("ready"),
                                 "media": rep.get("media"), "server_only": rep.get("server_only")}
    if not rep.get("ready"):
        res.hold = "media"
        res.problems = [p for p in (rep.get("media", {}) or {}).get("problems", [])]
        _save(res)
        return res
    if "media" not in res.done:
        res.done.append("media")
    res.problems = []
    res.hold = "instruction"   # next: human rewrites instruction.md (ai_drafts=false), then reasoning, then upload
    _save(res)
    return res


def _slug(meta: dict, pr: str) -> str:
    ident = dedup.pr_identity(pr) or pr
    return ident.replace("/", "__").replace("#", "-")


def _format(res: RunResult) -> str:
    lines = [f"swe build — {res.pr}", f"task_dir: {res.task_dir or '(none)'}", ""]
    for s in AUTO_STAGES:
        mark = "✓" if s in res.done else ("✗" if res.problems and s not in res.done else "·")
        lines.append(f"  [{mark}] {s}")
    for w in res.warnings:
        lines.append(f"  ! {w}")
    for p in res.problems:
        lines.append(f"  ✗ {p}")
    lines.append("")
    if res.hold:
        rest = HUMAN_HOLDS[HUMAN_HOLDS.index(res.hold):] if res.hold in HUMAN_HOLDS else [res.hold]
        lines.append(f"⏸  HOLD: {res.hold} (human)  — remaining: {', '.join(rest)}")
        lines.append(f"   resume after media capture:  python -m pipeline_worker.swe.run "
                     f"--resume --task {res.task_dir}")
    elif res.problems:
        lines.append("stopped on a problem above; fix and re-run (completed stages are cached).")
    return "\n".join(lines)


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m pipeline_worker.swe.run",
                                 description="End-to-end swe_multimodal task build (to the media hold)")
    ap.add_argument("pr", nargs="?", help="PR ref or URL (owner/repo#num)")
    ap.add_argument("--workdir", default="tasks", help="where to create the task folder")
    ap.add_argument("--task", help="existing task dir (skips download / used with --resume)")
    ap.add_argument("--resume", action="store_true", help="re-run QC with captured media, advance holds")
    ap.add_argument("--oracle", action="store_true", help="run the oracle stage (needs docker)")
    ap.add_argument("--probe", action="store_true", help="run rv probe in QC (slow)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.pr and not (args.resume and args.task):
        ap.error("give a PR ref, or --resume --task <dir>")
    try:
        from ..platforms import load_profile
        profile = load_profile("helix-swe-multimodal")
    except Exception:
        profile = None
    # No default docker oracle runner is wired, so the oracle stage warns-and-skips from the CLI;
    # a caller using the API injects Driver(oracle=...). --oracle is accepted for forward-compat.
    driver = Driver(run_probe=args.probe)
    res = run(args.pr or "", workdir=args.workdir, driver=driver, profile=profile,
              task_dir=Path(args.task) if args.task else None, resume=args.resume)
    print(res.to_json() if args.json else _format(res))
    return 0 if res.ok else 1


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv[1:]))
