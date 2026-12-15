"""Building a task image and running its grading harness in local Docker, the way Helix's verifier does.

The harness (tests/test.sh) runs as-is inside the task image with no network: it applies a "model patch" (empty for
the base run, the gold patch for the gold run), applies the hidden test patch, runs test_cmd and parses the output
with the task's own log_parsers.py. We read the parsed per-test statuses, so the IDs are exactly what Helix's Oracle
logs will contain.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .common import CommandError, append_jsonl, docker_argv, now, run

PASSED, FAILED = "PASSED", "FAILED"


@dataclass
class HarnessRun:
    label: str
    statuses: dict[str, str] = field(default_factory=dict)
    test_rc: int | None = None
    seconds: float = 0.0
    out_dir: str = ""
    error: str = ""

    @property
    def passed(self) -> set[str]:
        return {t for t, s in self.statuses.items() if s == PASSED}


def image_tag(task_dir: Path) -> str:
    from .common import safe_slug, task_name
    return f"helix-local/{safe_slug(task_name(task_dir), 60)}:latest"


def build_image(task_dir: Path, log_dir: Path, tag: str | None = None, timeout: float = 3600, no_cache: bool = False) -> dict:
    """docker build of environment/ for linux/amd64. Returns tag, image id and seconds; raises with the log tail."""
    tag = tag or image_tag(task_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"docker-build-{int(time.time())}.log"
    argv = docker_argv("build", "--platform", "linux/amd64", "--progress", "plain", "-t", tag,
                       *(["--no-cache"] if no_cache else []), str(Path(task_dir) / "environment"))
    t0 = time.time()
    p = run(argv, timeout=timeout, check=False, env={**os.environ, "DOCKER_BUILDKIT": "1"})
    log.write_text((p.stdout or "") + "\n" + (p.stderr or ""))
    secs = round(time.time() - t0, 1)
    if p.returncode != 0:
        raise CommandError(argv, p.returncode, "", _tail(log.read_text(), 6000))
    iid = run(docker_argv("image", "inspect", "--format", "{{.Id}}", tag)).stdout.strip()
    return {"tag": tag, "image_id": iid, "seconds": secs, "log": str(log)}


def _tail(text: str, n: int) -> str:
    return text[-n:]


def run_harness(task_dir: Path, image: str, model_patch: str, config: dict, out_dir: Path, label: str,
                timeout: float = 3600, cpus: str = "1", memory: str = "12g") -> HarnessRun:
    """Runs tests/test.sh once in the image with the given model patch and config. 1 CPU / 12 GB like Helix."""
    out = Path(out_dir) / label
    if out.exists():
        shutil.rmtree(out, ignore_errors=True)
    tests = out / "tests"
    shutil.copytree(Path(task_dir) / "tests", tests)
    (tests / "config.json").write_text(json.dumps(config, indent=2))
    logs = out / "logs"
    (logs / "artifacts").mkdir(parents=True)
    (logs / "verifier").mkdir(parents=True)
    (logs / "artifacts" / "model.patch").write_text(model_patch)
    uid, gid = os.getuid(), os.getgid()
    script = f"bash /tests/test.sh > /logs/harness.out 2>&1; echo $? > /logs/harness.rc; chown -R {uid}:{gid} /logs"
    name = f"helix-harness-{label}-{os.getpid()}-{int(time.time())}"
    argv = docker_argv("run", "--rm", "--name", name, "--platform", "linux/amd64", "--network", "none", f"--cpus={cpus}",
                       f"--memory={memory}", "-v", f"{tests}:/tests:ro", "-v", f"{logs}:/logs", image, "bash", "-c", script)
    t0 = time.time()
    hr = HarnessRun(label=label, out_dir=str(out))
    try:
        p = run(argv, timeout=timeout, check=False)
        if p.returncode not in (0, 1):
            hr.error = f"docker run exited {p.returncode}: {(p.stderr or '')[-1000:]}"
    except Exception as e:  # timeout and the like
        hr.error = f"{type(e).__name__}: {e}"
        run(docker_argv("rm", "-f", name), check=False)
    hr.seconds = round(time.time() - t0, 1)
    res = logs / "verifier" / "results.json"
    if res.is_file():
        try:
            hr.statuses = {t["name"]: t["status"] for t in json.loads(res.read_text()).get("tests", [])}
        except (ValueError, KeyError, TypeError) as e:
            hr.error = hr.error or f"results.json unreadable: {e}"
    elif not hr.error:
        hr.error = "the harness wrote no results.json: " + _tail((logs / "harness.out").read_text(errors="replace")
                                                                 if (logs / "harness.out").exists() else "", 3000)
    rcf = logs / "harness.rc"
    if rcf.exists() and rcf.read_text().strip().isdigit():
        hr.test_rc = int(rcf.read_text().strip())
    return hr


def harness_rc_file(hr: HarnessRun) -> Path:
    return Path(hr.out_dir) / "logs" / "harness.out"


def split_ids(base: HarnessRun, gold_runs: list[HarnessRun]) -> dict:
    """F2P: passes at gold every time, does fails at base. P2P: passes at base and at gold every time.
    Tests that flip between gold runs are reported as flaky and left out of both."""
    gold_pass = set.intersection(*(g.passed for g in gold_runs)) if gold_runs else set()
    gold_any = set.union(*(g.passed for g in gold_runs)) if gold_runs else set()
    flaky = sorted(gold_any - gold_pass)
    f2p = sorted(t for t in gold_pass if base.statuses.get(t) == FAILED)
    p2p = sorted(t for t in gold_pass if base.statuses.get(t) == PASSED)
    broken_by_gold = sorted(t for t in base.passed if any(g.statuses.get(t) not in (PASSED, None) for g in gold_runs))
    return {"fail_to_pass": f2p, "pass_to_pass": p2p, "flaky": flaky, "broken_by_gold": broken_by_gold,
            "base_total": len(base.statuses), "gold_total": max((len(g.statuses) for g in gold_runs), default=0)}


def image_git_clean(image: str) -> list[str]:
    """Files in /app that git sees as changed after the image build: a post-repo build step that leaks into the agent
    patch shows up here."""
    p = run(docker_argv("run", "--rm", "--platform", "linux/amd64", "--network", "none", image, "git", "-C", "/app",
                        "status", "--porcelain"), check=False, timeout=600)
    return [l for l in (p.stdout or "").splitlines() if l.strip()]


def log_event(log: Path, **kw) -> None:
    append_jsonl(log, {"ts": now(), **kw})
