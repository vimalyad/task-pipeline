"""`pipeline helix capture <dir>`: run the task's capture script and file the real media it records.

The script lives in ~/helix-work/<task>/capture/capture.sh, never in the task. It runs the real software at the base
commit (the task image, or a sibling container next to it) and writes the buggy behaviour as PNG, MP4/WebM or PDF into
$OUT, which starts empty. The toolkit then checks Helix's limits (25 MiB a file, 100 MiB in all, no spaces, quotes or
brackets in names), copies the files into environment/media/, and writes ~/helix-work/<task>/capture.json with the
commands, image digests, commit and time, for the person's own "how the media was made" note.

Nothing here generates, draws, edits or downloads media; the only inputs are what the script's containers render.
"""
from __future__ import annotations

import os
import re
import shutil
import time
import tomllib
from pathlib import Path

from .common import docker_argv, now, read_json, run, sha256_file, task_work_dir, write_json

MIB = 1024 * 1024
MAX_FILE = 25 * MIB
MAX_TOTAL = 100 * MIB
FORBIDDEN_NAME = re.compile(r"[\s'\"()\[\]{}<>]")
MEDIA_EXTS = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "video", ".mp4": "video",
              ".webm": "video", ".pdf": "document"}
SCRIPT_HEADER = """#!/bin/bash
# Capture script for {task}: records the bug in the real software at the base commit.
# Run by `pipeline helix capture`, which sets:
#   TASK_IMAGE  the task image (environment/ built at the base commit)
#   OUT         an empty folder: write the media files here, nothing else
#   DOCKER      the docker command to use (sudo -n docker)
#   WORK        a scratch folder for intermediate files
# Print a line "IMAGE <ref>" for every other image you run, so its digest is recorded.
set -euxo pipefail
"""


class CaptureError(RuntimeError):
    pass


def name_problems(name: str) -> list[str]:
    out = []
    if FORBIDDEN_NAME.search(name):
        out.append(f"{name}: spaces, quotes or brackets in the name")
    if Path(name).suffix.lower() not in MEDIA_EXTS:
        out.append(f"{name}: not a PNG/JPEG/WebP/GIF/MP4/WebM/PDF file")
    if name.startswith("."):
        out.append(f"{name}: hidden file")
    return out


def limit_problems(files: list[Path], existing_bytes: int = 0) -> list[str]:
    out = []
    total = existing_bytes
    for f in files:
        size = f.stat().st_size
        total += size
        if size > MAX_FILE:
            out.append(f"{f.name}: {size / MIB:.1f} MiB is over the 25 MiB limit")
        if size == 0:
            out.append(f"{f.name}: empty file")
        out += name_problems(f.name)
    if total > MAX_TOTAL:
        out.append(f"media total {total / MIB:.1f} MiB is over the 100 MiB limit")
    return out


def sniff(path: Path) -> str:
    head = path.read_bytes()[:16]
    if head.startswith(b"\x89PNG"):
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head.startswith(b"%PDF"):
        return "pdf"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if head.startswith(b"GIF8"):
        return "gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    return "unknown"


def script_path(task: str) -> Path:
    return task_work_dir(task) / "capture" / "capture.sh"


def capture(task_dir: Path, *, task: str | None = None, image: str | None = None, replace: bool = False,
            timeout: float = 1800) -> dict:
    task_dir = Path(task_dir).resolve()
    task = task or task_dir.name
    script = script_path(task)
    if not script.is_file():
        script.parent.mkdir(parents=True, exist_ok=True)
        raise CaptureError(f"no capture script at {script}; write one (see the header the toolkit expects)")
    toml = tomllib.loads((task_dir / "task.toml").read_text())
    commit = str((toml.get("metadata") or {}).get("base_commit") or "")
    work = task_work_dir(task) / "capture" / f"run-{time.strftime('%Y%m%dT%H%M%S')}"
    out = work / "out"
    scratch = work / "scratch"
    out.mkdir(parents=True)
    scratch.mkdir(parents=True)
    if image is None:
        from .testrun import build_image
        image = build_image(task_dir, task_work_dir(task) / "logs")["tag"]
    image_id = run(docker_argv("image", "inspect", "--format", "{{.Id}}", image)).stdout.strip()
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"), "TASK_IMAGE": image,
           "OUT": str(out), "WORK": str(scratch), "DOCKER": "sudo -n docker", "TASK_DIR": str(task_dir), "LANG": "C.UTF-8"}
    started = now()
    t0 = time.time()
    p = run(["bash", str(script)], cwd=scratch, env=env, timeout=timeout, check=False)
    (work / "capture.log").write_text((p.stdout or "") + "\n--- stderr (command trace) ---\n" + (p.stderr or ""))
    if p.returncode != 0:
        raise CaptureError(f"capture script exited {p.returncode}; see {work / 'capture.log'}")
    files = sorted(f for f in out.rglob("*") if f.is_file())
    if not files:
        raise CaptureError("the capture script wrote nothing to $OUT")
    if any(f.parent != out for f in files):
        raise CaptureError("write media files directly into $OUT, not into subfolders")
    media_dir = task_dir / "environment" / "media"
    existing = [f for f in media_dir.iterdir() if f.is_file() and f.name != ".template-placeholder"]
    if existing and not replace:
        raise CaptureError(f"{media_dir} already has {[f.name for f in existing]}; pass --replace to swap them")
    problems = limit_problems(files)
    kinds = {f.name: sniff(f) for f in files}
    for n, k in kinds.items():
        ext = Path(n).suffix.lower().lstrip(".").replace("jpg", "jpeg")
        if k == "unknown" or (k != ext and not (k == "mp4" and ext in ("mp4", "mov"))):
            problems.append(f"{n}: content is {k}, name says {ext}")
    if problems:
        raise CaptureError("media rejected: " + "; ".join(problems))
    others = sorted(set(re.findall(r"(?m)^IMAGE\s+(\S+)\s*$", p.stdout or "")))
    digests = {image: image_id}
    for ref in others:
        d = run(docker_argv("image", "inspect", "--format", "{{.Id}} {{join .RepoDigests \",\"}}", ref), check=False)
        digests[ref] = (d.stdout or "").strip() or "unknown"
    if replace:
        for f in existing:
            f.unlink()
    for f in files:
        shutil.copy2(f, media_dir / f.name)
    media_types = sorted({MEDIA_EXTS[Path(f.name).suffix.lower()] for f in files})
    _set_media_types(task_dir / "task.toml", media_types)
    traced = [l[2:] for l in (p.stderr or "").splitlines() if l.startswith("+ ")]
    record = {
        "task": task, "task_dir": str(task_dir), "base_commit": commit, "captured_at": started,
        "seconds": round(time.time() - t0, 1), "script": str(script), "script_sha256": sha256_file(script),
        "script_text": script.read_text(), "commands": traced[:400], "images": digests,
        "outputs": [{"name": f.name, "bytes": f.stat().st_size, "sha256": sha256_file(f), "kind": kinds[f.name]}
                    for f in files],
        "media_types": media_types, "log": str(work / "capture.log"),
        "rules": "real software at the base commit, recorded by script; nothing generated, drawn, edited or downloaded",
    }
    write_json(task_work_dir(task) / "capture.json", record)
    return record


def _set_media_types(toml_path: Path, kinds: list[str]) -> None:
    text = toml_path.read_text()
    line = "media_types = [" + ", ".join(f'"{k}"' for k in kinds) + "]"
    if re.search(r"(?m)^media_types\s*=", text):
        text = re.sub(r"(?m)^media_types\s*=.*$", line, text)
    else:
        text = re.sub(r"(?m)^(subcategory\s*=.*)$", r"\1\n" + line, text, count=1)
    toml_path.write_text(text)


def status(task_dir: Path, task: str | None = None) -> dict:
    task = task or Path(task_dir).name
    rec = read_json(task_work_dir(task) / "capture.json", None)
    media = [f.name for f in (Path(task_dir) / "environment" / "media").iterdir()
             if f.is_file() and f.name != ".template-placeholder"]
    return {"script": str(script_path(task)), "script_exists": script_path(task).is_file(), "media": media,
            "provenance": rec is not None, "outputs_match": bool(rec) and sorted(o["name"] for o in rec["outputs"]) == sorted(media)}
