"""K2: a clean copy of the final version without the Daytona-only shims, at data/packages/<fid>/v<N>-clean/.

Stripped (see AGENT_GUIDE.md, "local-run shims"):
- environment/Dockerfile: the block between "# === BEGIN local-run shim" and "# === END local-run shim ===", and in
  older packages each "# local-run shim" comment with the instruction after it (USER root; the /etc/environment and
  /etc/login.defs PATH copy);
- task.toml: any line marked "# local-run shim" (for example an [agent] user line added only for local runs). The
  template's [agent] user = "taskagent" is a real setting and is kept.
The human author fields (name, email, task_id) are written into task.toml when they are set. instruction.md must be the
stored human text (checked by sha256). The workflow then runs the oracle on this copy through the same RunStage path.
"""
import json
import re
import shutil
from pathlib import Path

from .config import PACKAGES, version_dir
from .events import emit
from . import db, instruction

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "jobs", ".rv-build-*", ".pipeline", ".git", ".rv",
                                ".rv-evidence-backup")


def strip_dockerfile(text: str) -> tuple[str, list[str]]:
    lines = text.splitlines()
    out, removed, i = [], [], 0
    while i < len(lines):
        l = lines[i]
        if re.match(r"\s*#\s*===\s*BEGIN local-run shim", l, re.I):
            j = i
            while j < len(lines) and not re.match(r"\s*#\s*===\s*END local-run shim", lines[j], re.I):
                j += 1
            removed += lines[i:j + 1]
            i = j + 1
            continue
        if re.match(r"\s*#\s*local-run shim", l, re.I):
            removed.append(l)
            i += 1
            # the next instruction, with its continuation lines
            while i < len(lines) and not lines[i].strip():
                i += 1
            while i < len(lines):
                removed.append(lines[i])
                cont = lines[i].rstrip().endswith("\\")
                i += 1
                if not cont:
                    break
            continue
        out.append(l)
        i += 1
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n", removed


def strip_toml(text: str) -> tuple[str, list[str]]:
    out, removed = [], []
    for l in text.splitlines():
        if re.search(r"#\s*local-run shim", l, re.I):
            removed.append(l)
            if re.match(r"\s*allowed_hosts\s*=", l):   # build hosts are pre-screen only; the shipped list is empty
                out.append("allowed_hosts = []")
            continue
        out.append(l)
    return "\n".join(out) + "\n", removed


def set_author(text: str, author: dict) -> tuple[str, list[str]]:
    done = []
    name, email, tid = (author or {}).get("name", ""), (author or {}).get("email", ""), (author or {}).get("task_id", "")
    def sub(pat, val, label):
        nonlocal text
        if val:
            new, n = re.subn(pat, lambda m: m.group(1) + json.dumps(val), text, flags=re.M)
            if n:
                text = new
                done.append(label)
    sub(r'^(\s*author_name\s*=\s*)"[^"\n]*"', name, "author_name")
    sub(r'^(\s*author_email\s*=\s*)"[^"\n]*"', email, "author_email")
    sub(r'^(\s*task_id\s*=\s*)"[^"\n]*"', tid, "task_id")
    m = re.search(r"(?ms)^\[\[task\.authors\]\]\s*$(.*?)(?=^\[|\Z)", text)
    if m and (name or email):
        block = m.group(1)
        if name:
            block = re.sub(r'(?m)^(\s*name\s*=\s*)"[^"\n]*"', lambda x: x.group(1) + json.dumps(name), block)
        if email:
            block = re.sub(r'(?m)^(\s*email\s*=\s*)"[^"\n]*"', lambda x: x.group(1) + json.dumps(email), block)
        text = text[:m.start(1)] + block + text[m.end(1):]
        done.append("task.authors")
    return text, done


async def package_clean(inp: dict) -> dict:
    fid, v = inp["family_id"], int(inp["version"])
    src = version_dir(fid, v)
    dst = PACKAGES / fid / f"v{v}-clean"
    if dst.exists():
        shutil.rmtree(dst)   # a derived copy: rebuilt on retry
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=IGNORE, symlinks=True)
    stripped = []
    df = dst / "environment" / "Dockerfile"
    if df.exists():
        t, rm = strip_dockerfile(df.read_text(errors="replace"))
        df.write_text(t)
        stripped += [f"environment/Dockerfile: {x.strip()}" for x in rm if x.strip()]
    tt = dst / "task.toml"
    author_done = []
    if tt.exists():
        t, rm = strip_toml(tt.read_text(errors="replace"))
        stripped += [f"task.toml: {x.strip()}" for x in rm]
        row = db.family_row(fid) or {}
        t, author_done = set_author(t, row.get("author") or {})
        tt.write_text(t)
    ins = instruction.enforce(fid, v, dst, "packaging")
    remaining = []
    if df.exists():
        dtext = df.read_text()
        if re.search(r"local-run shim|/etc/login\.defs|> /etc/environment", dtext):
            remaining.append("a shim pattern is still present in environment/Dockerfile")
    res = {"path": str(dst), "stripped": stripped, "author_fields_set": author_done, "instruction_human": ins.get("human"),
           "instruction_sha256": ins.get("sha256"), "remaining": remaining}
    emit("package.prepared", fid, v, **res)
    return res
