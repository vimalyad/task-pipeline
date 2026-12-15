"""HelixConnector: the Helix (micro1) platform through its `helix` CLI (0.4.0), always with `--output json`.

The one Helix connector: the swe build, `pipeline helix` and the desk all go through it, and only through
platforms.call(). It declares only what the CLI can do. Claiming an idea and clicking Submit exist only on the Helix
website, so CLAIM and SUBMIT are not capabilities, and `helix task list` lists the account's own tasks rather than
seeded ideas, so LIST_IDEAS is not one either: call() turns each into a desk item for the person. Every CLI call is
logged (argv, folder, exit code, envelope code and message) with emails and account IDs masked.

Which calls may run is the profile's decision, enforced by call(): download, checks, feedback and status are "auto";
upload, author and run_eval are "approve" and run only when a person-facing command passes approved=True.

The JSON shapes are the CLI's real answers, recorded read-only in worker/tests/fixtures/helix/ with the account's
email, user and installation IDs redacted.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from .contracts import Capability
from .results import CheckResult, EvalResult, ReviewPoint

DEFAULT_BINARY = Path.home() / ".local" / "bin" / "helix"
DEFAULT_LOG = None  # resolved at construction: <swe data dir>/connector-calls.jsonl
STATE_TO_STATUS = {"passed": "passed", "failed": "failed", "blocked": "blocked", "skipped": "skipped",
                   "error": "error", "errored": "error"}
ADVISORY_CHECKS = {"Probes/Gameability", "Probes/Altsolve", "Probes/Leakage"}
PASS_OUTCOMES = {"scored_success"}
FAIL_OUTCOMES = {"scored_failure", "scored_fail", "failed"}
_UUIDISH = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_ACCOUNT_KEYS = ("email", "user_id", "installation_id", "user_label", "creator_user_id")

Runner = Callable[[Sequence[str], Path | None, float], subprocess.CompletedProcess]


class HelixCLIError(RuntimeError):
    def __init__(self, argv: Sequence[str], code: str, message: str, rc: int):
        super().__init__(f"helix {' '.join(argv[1:3])}: {code}: {message} (exit {rc})")
        self.code, self.message, self.rc = code, message, rc


def redact_account(obj):
    """Masks the account's email, user and installation IDs anywhere in a CLI answer (for logs and fixtures)."""
    if isinstance(obj, dict):
        return {k: ("<redacted>" if k in _ACCOUNT_KEYS and v else redact_account(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_account(v) for v in obj]
    if isinstance(obj, str):
        return _EMAIL.sub("<email>", obj)
    return obj


def _default_runner(argv: Sequence[str], cwd: Path | None, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, timeout=timeout, env=_cli_env())


def _cli_env() -> dict:
    """The CLI needs HOME (its pairing and task root) and PATH (uv, docker, claude). Model-routing variables are left
    out so an author or run session gets only what the caller passes in explicitly."""
    keep = ("HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PATH"] = f"{Path.home() / '.local' / 'bin'}:/usr/local/bin:/usr/bin:/bin"
    return env


class HelixConnector:
    platform = "helix"
    LOCAL_STAGE = "local"

    def __init__(self, binary: Path | str = DEFAULT_BINARY, runner: Runner | None = None, log_path: Path | None | bool = True,
                 pipeline: str = "swe_multimodal", timeout: float = 600.0, author_env: Callable[[], dict] | None = None):
        """author_env builds the model sign-in for an author session at the moment it runs (never stored or logged).
        log_path: True for the default log in the swe data dir, None or False for no log."""
        self.binary = str(binary)
        self.author_env = author_env
        self.runner = runner or _default_runner
        if log_path is True:
            from ..swe.common import data_dir
            log_path = data_dir() / "connector-calls.jsonl"
        self.log_path = Path(log_path) if log_path else None
        self.pipeline = pipeline
        self.timeout = timeout

    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.DOWNLOAD, Capability.REFERENCES, Capability.UPLOAD, Capability.CHECKS,
                          Capability.EVAL_RESULTS, Capability.FEEDBACK, Capability.RUN_EVAL, Capability.AUTHOR,
                          Capability.STATUS})

    # one CLI call -----------------------------------------------------------------------------------------------------
    def _call(self, args: Sequence[str], cwd: Path | None = None, timeout: float | None = None,
              runner: Runner | None = None) -> dict:
        argv = [self.binary, *args, "--output", "json"]
        t0 = time.time()
        p = (runner or self.runner)(argv, cwd, timeout or self.timeout)
        envelope = None
        for chunk in (p.stdout or "").strip().splitlines()[::-1] or [""]:
            try:
                envelope = json.loads(chunk)
                break
            except ValueError:
                continue
        if envelope is None:
            try:
                envelope = json.loads(p.stdout or "")
            except ValueError:
                envelope = {"ok": False, "code": "UNPARSED", "message": (p.stderr or p.stdout or "").strip()[-300:]}
        self._log(argv, cwd, p.returncode, envelope, time.time() - t0)
        if not envelope.get("ok") or p.returncode != 0:
            raise HelixCLIError(argv, str(envelope.get("code")), str(envelope.get("message")), p.returncode)
        return envelope.get("data") or {}

    def _log(self, argv, cwd, rc, envelope, seconds) -> None:
        if not self.log_path:
            return
        shown = [a if len(a) <= 200 else a[:200] + f"...({len(a)} chars)" for a in argv]
        rec = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "argv": shown, "cwd": str(cwd or ""),
               "rc": rc, "ok": bool(envelope.get("ok")), "code": envelope.get("code"),
               "message": _EMAIL.sub("<email>", str(envelope.get("message") or ""))[:300], "seconds": round(seconds, 2)}
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")

    @staticmethod
    def _where(task_ref) -> tuple[list[str], Path | None]:
        """A task folder runs the command inside it (the CLI's current task); anything else is a REFERENCE."""
        if isinstance(task_ref, Path) or (isinstance(task_ref, str) and task_ref.startswith("/") and Path(task_ref).is_dir()):
            return [], Path(task_ref)
        return ([str(task_ref)] if task_ref else []), None

    # read-only ----------------------------------------------------------------------------------------------------------
    def status(self, task_ref=None) -> dict:
        if task_ref is None:
            return self._call(["status"])
        ref, cwd = self._where(task_ref)
        return self._call(["task", "status"], cwd=cwd or Path.home())

    def list_tasks(self) -> list[dict]:
        return list(self._call(["task", "list", "--pipeline", self.pipeline]).get("tasks") or [])

    def raw_checks(self, task_ref, stage: str = "all") -> dict:
        ref, cwd = self._where(task_ref)
        return self._call(["task", "checks", "list", *ref, "--stage", stage], cwd=cwd)

    def checks(self, task_ref) -> list[CheckResult]:
        return checks_from_cli(self.raw_checks(task_ref, "all"))

    def eval_results(self, task_ref) -> list[EvalResult]:
        return evals_from_cli(self.raw_checks(task_ref, "rollouts"))

    def feedback(self, task_ref) -> list[ReviewPoint]:
        """The latest check run's diagnostics for every check that did not pass; a person acts on each."""
        return feedback_from_cli(self.raw_checks(task_ref, "all"))

    # writes on the platform or in the task folder (approve in the Helix profile, except download) ----------------------
    def download(self, task_ref: str, dest: Path | None = None) -> Path:
        args = ["task", "download", str(task_ref)]
        if dest is not None:
            args += ["--directory", str(dest)]
        data = self._call(args, timeout=1800)
        return Path(data.get("path") or data.get("directory") or dest or "")

    def references(self, task_ref: str, dest: Path) -> Path:
        data = self._call(["task", "references", "download", str(task_ref), "--destination", str(dest)], timeout=1800)
        return Path(data.get("path") or data.get("destination") or dest)

    def upload(self, task_dir: Path) -> dict:
        from ..swe.study import assert_no_study_drafts
        assert_no_study_drafts(Path(task_dir))
        return self._call(["task", "upload"], cwd=Path(task_dir), timeout=3600)

    def run_eval(self, task_ref, stage: str = LOCAL_STAGE) -> dict:
        """`helix task run` runs only the Evaluation stage that runs on this computer; Cheap and Frontier run on Helix."""
        if stage.lower() != self.LOCAL_STAGE:
            raise ValueError(f"helix task run can only run the Local stage, not {stage!r}")
        ref, cwd = self._where(task_ref)
        if cwd is None:
            raise ValueError("run_eval needs the task folder")
        return self._call(["task", "run"], cwd=cwd, timeout=4 * 3600)

    def author(self, task_dir: Path, prompt: str, harness: str = "claude") -> dict:
        """One scripted, recorded `helix task author` turn, signed in with author_env() for this call only."""
        args = ["task", "author", str(task_dir), "--harness", harness, "--new", "--prompt", prompt]
        runner = None
        if self.runner is _default_runner:
            run_env = {**_cli_env(), **(self.author_env() if self.author_env else {})}

            def runner(argv, cwd, timeout):
                return subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, timeout=timeout, env=run_env)
        return self._call(args, cwd=Path(task_dir), timeout=3600, runner=runner)


def checks_from_cli(data: dict, advisory: set[str] = ADVISORY_CHECKS) -> list[CheckResult]:
    """The latest check run as normalised CheckResults named "<group>/<check>"."""
    runs = data.get("runs") or []
    if not runs:
        return []
    out = []
    for c in runs[-1].get("checks") or []:
        name = f"{c.get('group_name', '')}/{c.get('check_name', '')}"
        status = STATE_TO_STATUS.get(str(c.get("state")), "blocked")
        msg = str(c.get("diagnostic") or "")
        if status == "blocked" and c.get("state") not in ("blocked",):
            msg = f"state {c.get('state')}: {msg}"
        out.append(CheckResult(name=name, status=status, blocking=name not in advisory, message=msg, source="helix"))
    return out


def feedback_from_cli(data: dict, advisory: set[str] = ADVISORY_CHECKS) -> list[ReviewPoint]:
    """One ReviewPoint per check of the latest run that is not passed or skipped, with Helix's diagnostic."""
    out = []
    for r in checks_from_cli(data, advisory):
        if r.status in ("passed", "skipped"):
            continue
        text = f"{r.name}: {r.status}" + (f": {r.message}" if r.message else "")
        out.append(ReviewPoint(source=f"helix:{r.name}", text=text[:2000], who_can_act="human"))
    return out


def evals_from_cli(data: dict) -> list[EvalResult]:
    """Rollout attempts grouped by evaluation stage. Helix hides model identities, so the stage is the model class."""
    groups: dict[str, dict] = {}
    for run in data.get("runs") or []:
        for c in run.get("checks") or []:
            for a in c.get("attempts") or []:
                stage = str(a.get("evaluation_stage") or "").lower()
                if not stage:
                    continue
                g = groups.setdefault(stage, {"attempts": 0, "passes": 0, "fails": 0, "errors": 0})
                g["attempts"] += 1
                outcome = str(a.get("outcome") or "")
                if outcome in PASS_OUTCOMES:
                    g["passes"] += 1
                elif outcome in FAIL_OUTCOMES:
                    g["fails"] += 1
                else:
                    g["errors"] += 1
    return [EvalResult(stage=s, model_class=s, attempts=g["attempts"], passes=g["passes"], fails=g["fails"],
                       errors=g["errors"]) for s, g in sorted(groups.items())]
