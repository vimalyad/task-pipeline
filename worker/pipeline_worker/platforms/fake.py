"""FakeConnector: an in-memory platform for dry runs and tests. No network, and no files outside the paths it is given."""
from __future__ import annotations

import hashlib
import itertools
from pathlib import Path

from .contracts import Capability
from .results import CheckResult, EvalResult, ReviewPoint


class FakeConnector:
    platform = "fake"

    def __init__(self, capabilities=None, *, ideas=None, checks=None, eval_results=None, feedback=None):
        """capabilities: what this fake claims it can do (default: everything). The other arguments script its answers;
        checks / eval_results / feedback map a task_ref to the list to return."""
        self._caps = frozenset(Capability(c) for c in (Capability if capabilities is None else capabilities))
        self._ideas = list(ideas or [{"idea_ref": "fake-idea-1", "title": "fake idea"}])
        self._checks = dict(checks or {})
        self._evals = dict(eval_results or {})
        self._feedback = dict(feedback or {})
        self._ids = itertools.count(1)
        self.calls: list[tuple[str, tuple]] = []
        self.uploads: dict[str, dict] = {}
        self.runs: dict[str, tuple[str, str]] = {}
        self.sessions: list[dict] = []
        self.submitted: list[str] = []
        self.claimed: list[str] = []
        self.disputes: list[tuple[str, str, str]] = []
        self.messages: list[tuple[str, str]] = []

    def capabilities(self) -> frozenset[Capability]:
        return self._caps

    def _record(self, name: str, *args) -> None:
        self.calls.append((name, args))

    def list_ideas(self, limit: int = 20) -> list[dict]:
        self._record("list_ideas", limit)
        return [dict(i) for i in self._ideas[:limit]]

    def download(self, task_ref: str, dest: Path) -> Path:
        self._record("download", task_ref, str(dest))
        d = Path(dest) / task_ref
        d.mkdir(parents=True, exist_ok=False)
        (d / "task.toml").write_text(f'schema_version = "1.1"\n\n[task]\nname = "fake/{task_ref}"\n')
        (d / "instruction.md").write_text("To be written by the author.\n")
        return d

    def upload(self, task_dir: Path) -> dict:
        self._record("upload", str(task_dir))
        root = Path(task_dir)
        files = sorted(p for p in root.rglob("*") if p.is_file())
        digest = hashlib.sha256()
        for p in files:
            digest.update(str(p.relative_to(root)).encode() + b"\0" + p.read_bytes())
        ref = root.name
        self.uploads[ref] = {"task_ref": ref, "files": len(files), "sha256": digest.hexdigest()}
        return dict(self.uploads[ref])

    def checks(self, task_ref: str) -> list[CheckResult]:
        self._record("checks", task_ref)
        if task_ref in self._checks:
            return list(self._checks[task_ref])
        if task_ref in self.uploads:
            return [CheckResult("fake/upload-received", "passed", True, source="fake")]
        return [CheckResult("fake/upload-received", "failed", True, "nothing uploaded for this task", source="fake")]

    def run_eval(self, task_ref: str, stage: str) -> str:
        self._record("run_eval", task_ref, stage)
        run_id = f"fake-run-{next(self._ids)}"
        self.runs[run_id] = (task_ref, stage)
        return run_id

    def eval_results(self, task_ref: str) -> list[EvalResult]:
        self._record("eval_results", task_ref)
        return list(self._evals.get(task_ref, []))

    def feedback(self, task_ref: str) -> list[ReviewPoint]:
        self._record("feedback", task_ref)
        return list(self._feedback.get(task_ref, []))

    def author(self, task_dir: Path, prompt: str) -> dict:
        """Records the session the way a recorded authoring tool would; edits nothing."""
        self._record("author", str(task_dir), prompt)
        session = {"session_id": f"fake-session-{next(self._ids)}", "task_dir": str(task_dir), "prompt": prompt,
                   "uploaded": True}
        self.sessions.append(session)
        return dict(session)

    def submit(self, task_ref: str) -> dict:
        self._record("submit", task_ref)
        self.submitted.append(task_ref)
        return {"task_ref": task_ref, "submitted": True}

    def claim(self, idea_ref: str) -> dict:
        self._record("claim", idea_ref)
        self.claimed.append(idea_ref)
        return {"idea_ref": idea_ref, "claimed": True}

    def dispute(self, task_ref: str, check: str, reason: str) -> dict:
        self._record("dispute", task_ref, check, reason)
        self.disputes.append((task_ref, check, reason))
        return {"task_ref": task_ref, "check": check, "disputed": True}

    def references(self, task_ref: str, dest: Path) -> Path:
        self._record("references", task_ref, str(dest))
        d = Path(dest) / f"{task_ref}-references"
        d.mkdir(parents=True, exist_ok=False)
        (d / "README.md").write_text("fake idea brief\n")
        return d

    def status(self, task_ref=None) -> dict:
        self._record("status", str(task_ref or ""))
        return {"task_ref": str(task_ref or ""), "local_changes": 0, "uploaded": task_ref in self.uploads}

    def message_agent(self, task_ref: str, text: str) -> dict:
        self._record("message_agent", task_ref, text)
        self.messages.append((task_ref, text))
        return {"task_ref": task_ref, "sent": True}
