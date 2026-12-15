"""RealmConnector: Realm through the publisher (~/publisher), behind the Connector contract.

Declared, because each maps one to one onto something the publisher already does:
  checks        Realm's Realism and Scope checks: orchestrator.Realm.checks, read through orchestrator.norm_checks
  run_eval      the Runs tab buttons for one profile stage: orchestrator.Realm.run_eval for each of its models
  eval_results  the runs on the task: orchestrator.Realm.list_runs, read through orchestrator.norm_runs
  feedback      reviewer comments: rework_scan.norm_thread and split_points, then orchestrator.classify_point
  submit        the author's saved verdicts word for word, then Submit for Review: orchestrator.Realm.enter_verdicts
                (publisher.verdicts.enter_all)

Not declared:
  upload        Realm takes the zip that `rv submit` built, on a task that must be created first, and only once the
                author approved that zip's sha256. upload(task_dir) carries none of that.
  download, author, list_ideas, claim, dispute, message_agent: Realm has no such action, or the pipeline does it
                locally (authoring happens in rv sessions during the build).

The Realm client (the browser) is made only when a declared method first needs it, so creating a connector, listing
its capabilities or importing this module never opens Realm.
"""
from __future__ import annotations

import importlib
import os
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from types import ModuleType
from typing import Any

from .contracts import Capability
from .profile import Profile, load_profile
from .results import CheckResult, EvalResult, ReviewPoint

PUBLISHER_ROOT = Path(os.environ.get("PUBLISHER_ROOT", Path.home() / "publisher"))
CHECK_STATUS = {"pass": "passed", "fail": "failed", "pending": "blocked"}
RUN_STATE = {"pass": "passes", "fail": "fails", "error": "errors", "running": "running"}
AGENT_CLASSES = {"package", "rerun"}          # the pipeline rebuilds or reruns
HUMAN_CLASSES = {"instruction", "author"}     # only the author may write it


class PublisherUnavailable(RuntimeError):
    pass


def publisher_module(name: str, root: Path | None = None) -> ModuleType:
    """publisher.<name> from the publisher checkout, imported without writing bytecode into it."""
    full = f"publisher.{name}"
    if full in sys.modules:
        return sys.modules[full]
    root = Path(root or PUBLISHER_ROOT)
    if not (root / "publisher" / f"{name}.py").is_file():
        raise PublisherUnavailable(f"no {full} under {root}")
    if str(root) not in sys.path:
        sys.path.append(str(root))
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        return importlib.import_module(full)
    finally:
        sys.dont_write_bytecode = old


def publisher_client(log: Callable[[str], Any] = print, root: Path | None = None):
    """The client the publisher's orchestrator uses: the browser agent, or the fixed script (realm_driver)."""
    orch = publisher_module("orchestrator", root)
    cfg = orch.config()
    if cfg.get("realm_driver", "agent") == "agent":
        return orch.AgentRealm(cfg["model_labels"], cfg, log)
    return orch.Realm(cfg["model_labels"])


def task_id(task_ref: str | int) -> str:
    s = str(task_ref).strip()
    if not re.fullmatch(r"[0-9]{1,12}", s):
        raise ValueError(f"a Realm task ref is the numeric task id, got {task_ref!r}")
    return s


class RealmConnector:
    platform = "realm"

    def __init__(self, profile: Profile | None = None, *, client: Any = None, client_factory: Callable[[], Any] | None = None,
                 publisher_root: Path | None = None, owner: str | None = None, log: Callable[[str], Any] = print):
        """client: an object with the publisher orchestrator's Realm calls (tests pass a fake). Without one, the
        publisher's own client is made on first use."""
        self.profile = profile or load_profile("realm-terminalcraft")
        if self.profile.connector != self.platform:
            raise ValueError(f"profile {self.profile.id} uses the {self.profile.connector!r} connector, not realm")
        self._client = client
        self._factory = client_factory
        self._root = publisher_root
        self._owner = owner
        self.log = log

    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.CHECKS, Capability.RUN_EVAL, Capability.EVAL_RESULTS, Capability.FEEDBACK,
                          Capability.SUBMIT})

    # ------------------------------------------------------------------ plumbing
    def _pub(self, name: str) -> ModuleType:
        return publisher_module(name, self._root)

    @property
    def client(self):
        if self._client is None:
            self._client = self._factory() if self._factory else publisher_client(self.log, self._root)
        return self._client

    @property
    def owner(self) -> str:
        return self._owner if self._owner is not None else self._pub("rework_scan").OWNER

    def _stage_of(self, model: str) -> str | None:
        return next((s.name for s in self.profile.stages if model in s.models), None)

    # ------------------------------------------------------------------ capabilities
    def checks(self, task_ref: str) -> list[CheckResult]:
        """Runs any of Realism and Scope that Realm has not run yet, then reads both. An unknown label raises."""
        norm = self._pub("orchestrator").norm_checks(self.client.checks(task_id(task_ref)))
        out = []
        for name, c in norm.items():
            status = CHECK_STATUS[c["state"]]
            msg = {"passed": c["label"], "failed": "\n".join(c["findings"]) or c["label"],
                   "blocked": f"not finished on Realm: {c['label']}"}[status]
            out.append(CheckResult(f"realm/{name.lower()}", status, True, msg, source="realm"))
        return out

    def run_eval(self, task_ref: str, stage: str, attempts: int | None = None) -> str:
        """Queues one profile stage on Realm: each of its models, `attempts` times (default: the stage's attempts)."""
        tid = task_id(task_ref)
        try:
            st = self.profile.stage(stage)
        except KeyError:
            raise ValueError(f"profile {self.profile.id} has no stage {stage!r}") from None
        n = st.attempts if attempts is None else attempts
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ValueError(f"attempts must be a positive integer, got {n!r}")
        for model in st.models:
            self.client.run_eval(tid, model, n)
        return f"realm:{tid}:{stage}:" + ",".join(f"{m}x{n}" for m in st.models)

    def eval_results(self, task_ref: str, baseline: Iterable[str] = ()) -> list[EvalResult]:
        """One result per model that has runs on the task. baseline: run refs to leave out (earlier versions).
        attempts counts every run seen, including ones still running; errors are infrastructure failures."""
        skip = set(baseline)
        runs = [r for r in self._pub("orchestrator").norm_runs(self.client.list_runs(task_id(task_ref))) if r["ref"] not in skip]
        counts: dict[str, dict[str, int]] = {}
        for r in runs:
            c = counts.setdefault(r["model"], {"passes": 0, "fails": 0, "errors": 0, "running": 0})
            c[RUN_STATE[r["state"]]] += 1
        out = []
        for st in self.profile.stages:
            for model in st.models:
                c = counts.get(model)
                if c and self._stage_of(model) == st.name:
                    out.append(EvalResult(st.name, model, attempts=sum(c.values()), passes=c["passes"], fails=c["fails"],
                                          errors=c["errors"]))
        return out

    def feedback(self, task_ref: str, seen: Iterable[str] = ()) -> list[ReviewPoint]:
        """Reviewer points, each a verbatim piece of a comment. A point the pipeline can fix (package, rerun) is for the
        agent; one only the author may write (instruction wording, rationales, replies) is for a person. A point that is
        both comes back twice, as the rework scan routes it both ways. seen: comment hashes already handled."""
        scan, orch = self._pub("rework_scan"), self._pub("orchestrator")
        skip, owner = set(seen), self.owner.strip().lower()
        out = []
        for c in scan.norm_thread(self.client.get_review_thread(task_id(task_ref))):
            if c["author"].strip().lower() == owner or re.search(r"trainer|expert", c["author_role"], re.I):
                continue
            if re.search(r"approv", c["role"], re.I) and not re.search(r"rework", c["role"], re.I):
                continue
            if (c.get("hash") or scan.chash(c["author"], c["text"])) in skip:
                continue
            for p in scan.split_points(c["text"]):
                classes = set(orch.classify_point(p))
                if classes & AGENT_CLASSES:
                    out.append(ReviewPoint("reviewer", p, "agent"))
                if classes & HUMAN_CLASSES:
                    out.append(ReviewPoint("reviewer", p, "human"))
        return out

    def submit(self, task_ref: str) -> dict:
        """Enters the author's saved verdicts and rationales on Realm byte for byte, then presses Submit for Review.
        Nothing is written for the author: an unwritten item comes back under problems and nothing is submitted."""
        res = self.client.enter_verdicts(task_id(task_ref), log=self.log)
        sub = res.get("submit") or {}
        return {**res, "submitted": bool(sub.get("ok")) and not sub.get("blocked")}
