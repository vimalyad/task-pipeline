"""Native, model-free checks of a built task version, and write-once snapshots of each version."""
import asyncio
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from temporalio import activity

from .config import STORE, UV, dryrun_cfg, version_dir
from .events import emit
from . import proc

REQUIRED = ["instruction.md", "task.toml", "environment/Dockerfile", "solution/solve.sh", "tests/test.sh",
            "tests/Dockerfile", "tests/test_outputs.py", "dev/validate.py"]


def structural_problems(vdir: Path) -> list[str]:
    probs = [f"missing {p}" for p in REQUIRED if not (vdir / p).exists()]
    df = vdir / "environment" / "Dockerfile"
    if df.exists():
        for line in df.read_text(errors="replace").splitlines():
            if re.match(r"\s*(COPY|ADD)\b", line, re.I) and re.search(r"\b(solution|tests|dev|private)\b", line):
                probs.append(f"agent image copies a private folder: {line.strip()}")
        dtext = df.read_text(errors="replace")
        # G33: the Realm agent installer needs curl and xz-utils in the agent image
        for pkg in ("curl", "xz-utils"):
            if not re.search(rf"\b{re.escape(pkg)}\b", dtext):
                probs.append(f"environment/Dockerfile does not install {pkg} (the agent installer needs curl and xz-utils)")
    tt = vdir / "task.toml"
    if tt.exists():
        t = tt.read_text(errors="replace")
        if 'environment_mode = "separate"' not in t:
            probs.append('task.toml lacks [verifier] environment_mode = "separate"')
        if "artifacts" not in t:
            probs.append("task.toml lacks top-level artifacts")
        # G30: never another expert's author or task_id; these are human inputs filled at packaging
        for bad in TEMPLATE_IDENTITY:
            if bad in t:
                probs.append(f"task.toml still carries the template's identity value {bad!r}; leave author and task_id empty")
        # G34: one network setting per phase, all allowlists
        for phase in ("environment", "agent", "verifier"):
            m = re.search(rf"(?ms)^\[{phase}\]\s*$(.*?)(?=^\[|\Z)", t)
            if not m or not re.search(r'(?m)^\s*network_mode\s*=\s*"allowlist"', m.group(1)):
                probs.append(f'task.toml [{phase}] must set network_mode = "allowlist" (one setting per phase)')
    # G31: no "data contract" / constraint files that move the assignment out of instruction.md
    env = vdir / "environment"
    if env.exists():
        for f in env.rglob("*"):
            if f.is_file() and re.search(r"contract", f.name, re.I) and f.suffix.lower() in (".md", ".txt", ".json", ".yaml", ".yml"):
                probs.append(f"{f.relative_to(vdir)} looks like a contract or constraint file; all requirements belong in instruction.md")
    if not (vdir / "dev" / "INSTRUCTION_FACTS.md").exists():
        probs.append("dev/INSTRUCTION_FACTS.md is missing (the bullet list of facts the human-written instruction.md must state)")
    return probs


TEMPLATE_IDENTITY = ["Dibyo Chakraborty", "dich6457@expert.micro1.ai", 'task_id = "11525"']


def snapshot_version(family_id: str, version: int) -> dict:
    vdir = version_dir(family_id, version)
    dst = STORE / "versions" / family_id / f"v{version}-{time.strftime('%Y%m%dT%H%M%S')}.tar.gz"
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["tar", "-C", str(vdir.parent), "--exclude", "__pycache__", "-czf", str(dst), vdir.name], check=False)
    sha = hashlib.sha256(dst.read_bytes()).hexdigest()
    return {"archive": str(dst), "sha256": sha}


async def validate_version(inp: dict) -> dict:
    family_id, version = inp["family_id"], int(inp["version"])
    vdir = version_dir(family_id, version)
    from . import instruction
    instruction.guard(family_id, version, vdir, inp.get("ctx"))
    probs = structural_problems(vdir)
    table, log_tail, ok, sandboxed = None, "", False, False
    if not probs:
        cmd = [str(UV), "run", "--python", "3.12", "--with", "numpy", "--with", "scipy", "--with", "pandas",
               "python", "-I", "dev/validate.py", "--json"]
        logf = STORE.parent / "logs" / f"validate-{family_id}-v{version}-{time.strftime('%Y%m%dT%H%M%S')}.out"
        from . import sandbox, qc
        if sandbox.required() and sandbox.sbx_settings()["validate"]:
            # G40: agent-written code never runs as coder. A throwaway copy of the version, no network, no copy-back;
            # Python 3.12 with numpy, scipy and pandas (the same packages the uv command below provides).
            qc.ensure_python()
            sandboxed = True
            run = sandbox.Run("validate", family_id, f"v{version}")
            try:
                run.add_rw(vdir, str(vdir), sync=False)
                run.add_tools()
                py = str(sandbox.QC_VENV / "bin" / "python")
                rc, timed_out = await run.run([py, "-I", "dev/validate.py", "--json"], cwd=str(vdir), out_path=logf, timeout_s=3600,
                                              kind="validate", family_id=family_id, net=False,
                                              path=f"{sandbox.QC_VENV}/bin:" + sandbox.AGENT_PATH)
            finally:
                await proc.in_thread(run.cleanup, kind="cleanup")
        else:
            rc, timed_out = await proc.run_logged(cmd, cwd=vdir, env=None, out_path=logf, timeout_s=3600, kind="validate",
                                                  family_id=family_id)
        if timed_out:
            probs.append("dev/validate.py took over an hour")
        text = logf.read_text(errors="replace")
        log_tail = text[-4000:]
        last = next((l for l in reversed(text.strip().splitlines()) if l.strip().startswith("{")), None)
        try:
            table = json.loads(last) if last else None
        except Exception:
            table = None
        if not table or "results" not in table:
            probs.append("dev/validate.py did not print the JSON results line")
        else:
            res = table["results"]
            def all_pass(k): return bool(res.get(k)) and all(res[k].values())
            def any_fail(k): return bool(res.get(k)) and not all(res[k].values())
            if not all_pass("reference"):
                probs.append("reference solver fails a hidden case")
            if not all_pass("alternative"):
                probs.append("alternative solver fails a hidden case")
            if not any_fail("wrong"):
                probs.append("wrong approach passes every hidden case")
            if not any_fail("shortcut"):
                probs.append("shortcut passes every hidden case")
    ok = not probs
    snap = await proc.in_thread(snapshot_version, family_id, version, kind="snapshot")
    out = {"family_id": family_id, "version": version, "ok": ok, "problems": probs, "table": table, "log_tail": log_tail,
           "sandboxed": sandboxed, **snap}
    emit("version.validated", family_id, version, **{k: v for k, v in out.items() if k not in ("family_id", "version")})
    return out
