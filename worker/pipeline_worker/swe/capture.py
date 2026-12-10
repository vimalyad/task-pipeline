"""`pipeline helix capture <dir>`: record the bug in the real software at the base commit, then file the media.

The recipe lives outside the task, in the profile's capture dir (~/helix-work/<task>/capture/):
  inside.sh   required. Runs inside the container as `bash /capture/inside.sh` and writes the media into /output.
  Dockerfile  optional. Capture tools (Xvfb, a terminal, ffmpeg, a browser) layered on the task image. It must start
              `ARG TASK_IMAGE` / `FROM ${TASK_IMAGE}` and may not COPY or ADD anything, so /app stays the repository at
              the base commit exactly as the task image holds it.

The toolkit, not the recipe, starts the container: `--network none`, a read-only root with tmpfs scratch space, the
host's unprivileged user, every capability dropped, no new privileges, a process limit and the profile's CPU and
memory caps. Only /output is writable on the host side. A capture never enters the task by itself: `capture` stores the run's outputs and provenance and
checks the media limits; a person looks at the files and accepts the run with `--accept "<what the media shows>"`,
which copies them into environment/media/ and sets task.toml media_types. The provenance (base commit, image IDs,
recipe hashes, the container command, the log, the output hashes and the review note) stays in
~/helix-work/<task>/capture.json, outside the task, for the person's own "how the media was made" note.

Nothing here generates, draws, edits or downloads media; the only inputs are what the app renders in that container.
"""
from __future__ import annotations

import os
import re
import shutil
import time
import tomllib
from pathlib import Path

from . import media as swe_media
from .common import docker_argv, now, read_json, run, safe_slug, sha256_file, task_work_dir, write_json

ERROR_MARKERS = re.compile(r"(Traceback \(most recent call last\)|ModuleNotFoundError|ImportError|command not found|"
                           r"No such file or directory|Segmentation fault|cannot open display|Permission denied)")
ARG_FROM = re.compile(r"\A(?:\s*#[^\n]*\n|\s*\n)*\s*ARG\s+TASK_IMAGE\s*\n(?:\s*#[^\n]*\n|\s*\n)*\s*FROM\s+\$\{?TASK_IMAGE\}?\s*(?:\n|\Z)")


class CaptureError(RuntimeError):
    pass


def looks_blank(path: Path) -> bool:
    """A PNG that compresses to almost nothing is almost one colour: an empty screen, not an app."""
    data = Path(path).read_bytes()
    if not data.startswith(b"\x89PNG") or len(data) < 24:
        return False
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return w * h > 0 and len(data) < 0.004 * w * h


def recipe_dir(task: str, profile=None) -> Path:
    tmpl = ((getattr(profile, "data", {}) or {}).get("capture") or {}).get("dir") if profile is not None else None
    if tmpl:
        return Path(tmpl.format(task=task)).expanduser()
    return task_work_dir(task) / "capture"


def recipe_problems(recipe: Path) -> list[str]:
    """What keeps a recipe folder from running as a base-commit capture."""
    out = []
    if not (recipe / "inside.sh").is_file():
        out.append(f"no {recipe / 'inside.sh'}: write the steps that run the app inside the container and save the "
                   f"media to /output")
    df = recipe / "Dockerfile"
    if df.is_file():
        text = df.read_text()
        if not ARG_FROM.match(text):
            out.append("capture/Dockerfile must start with `ARG TASK_IMAGE` and `FROM ${TASK_IMAGE}`")
        if len(re.findall(r"(?im)^\s*FROM\s", text)) != 1:
            out.append("capture/Dockerfile must have exactly one FROM (the task image)")
        if re.search(r"(?im)^\s*(COPY|ADD)\s", text):
            out.append("capture/Dockerfile may not COPY or ADD files: install tools only, so /app stays the base commit")
    return out


def run_argv(image: str, recipe: Path, out: Path, name: str, cpus: str = "2", memory: str = "4g",
             user: str | None = None) -> list[str]:
    """The one way a capture container starts: no network, read-only root, no capabilities, an unprivileged user (the
    host user, so the outputs are ours), and only /output writable."""
    user = user or f"{os.getuid()}:{os.getgid()}"
    return docker_argv(
        "run", "--rm", "--name", name, "--platform", "linux/amd64", "--network", "none", "--read-only",
        "--tmpfs", "/tmp:rw,exec,size=1g,mode=1777", "--tmpfs", "/run:rw,size=64m",
        "--tmpfs", "/var/tmp:rw,size=256m,mode=1777", "--user", user, "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "512", f"--cpus={cpus}", f"--memory={memory}",
        "-e", "HOME=/tmp", "-e", "LANG=C.UTF-8", "-v", f"{recipe}:/capture:ro", "-v", f"{out}:/output",
        "--workdir", "/app", "--entrypoint", "bash", image, "/capture/inside.sh")


def _image_id(ref: str) -> str:
    return run(docker_argv("image", "inspect", "--format", "{{.Id}}", ref)).stdout.strip()


def _settings(profile) -> dict:
    return ((getattr(profile, "data", {}) or {}).get("capture") or {}) if profile is not None else {}


def capture(task_dir: Path, profile=None, *, task: str | None = None, image: str | None = None,
            timeout: float | None = None) -> dict:
    """Runs the recipe once and records the run; the media stays out of the task until accept()."""
    task_dir = Path(task_dir).resolve()
    task = task or task_dir.name
    recipe = recipe_dir(task, profile)
    probs = recipe_problems(recipe)
    if probs:
        recipe.mkdir(parents=True, exist_ok=True)
        raise CaptureError("; ".join(probs))
    cfg = _settings(profile)
    toml = tomllib.loads((task_dir / "task.toml").read_text())
    commit = str((toml.get("metadata") or {}).get("base_commit") or "")
    stamp = time.strftime("%Y%m%dT%H%M%S")
    work = task_work_dir(task) / "capture-runs" / stamp
    out = work / "out"
    out.mkdir(parents=True)
    if image is None:
        from .harness import build_image
        image = build_image(task_dir, task_work_dir(task) / "logs")["tag"]
    if image.startswith("sha256:") or re.fullmatch(r"[0-9a-f]{12,64}", image):
        raise CaptureError("pass the task image by tag, not by raw ID")
    images = {image: _image_id(image)}
    run_image = image
    if (recipe / "Dockerfile").is_file():
        run_image = f"helix-local/{safe_slug(task, 60)}-capture:latest"
        b = run(docker_argv("build", "--platform", "linux/amd64", "--build-arg", f"TASK_IMAGE={image}", "-t", run_image,
                            "-f", str(recipe / "Dockerfile"), str(recipe)), check=False, timeout=3600)
        (work / "image-build.log").write_text((b.stdout or "") + "\n" + (b.stderr or ""))
        if b.returncode != 0:
            raise CaptureError(f"the capture image did not build; see {work / 'image-build.log'}")
        images[run_image] = _image_id(run_image)
    name = f"helix-capture-{safe_slug(task, 30)}-{os.getpid()}-{int(time.time())}"
    argv = run_argv(run_image, recipe, out, name, str(cfg.get("cpus", "2")), str(cfg.get("memory", "4g")))
    started, t0 = now(), time.time()
    try:
        p = run(argv, timeout=timeout or float(cfg.get("timeout_sec", 900)), check=False)
        rc, log = p.returncode, (p.stdout or "") + "\n--- stderr ---\n" + (p.stderr or "")
    except Exception as e:  # a timeout: the container is removed so nothing keeps running
        run(docker_argv("rm", "-f", name), check=False)
        rc, log = -1, f"{type(e).__name__}: {e}"
    (work / "container.log").write_text(log)
    files = sorted(f for f in out.rglob("*") if f.is_file())
    record = {
        "task": task, "task_dir": str(task_dir), "run": stamp, "base_commit": commit, "captured_at": started,
        "seconds": round(time.time() - t0, 1), "rc": rc, "images": images,
        "recipe": {f.name: {"sha256": sha256_file(f), "text": f.read_text(errors="replace")[:20000]}
                   for f in sorted(recipe.iterdir()) if f.is_file() and f.name in ("Dockerfile", "inside.sh")},
        "container_argv": argv, "isolation": {"network": "none", "read_only_root": True, "cap_drop": "ALL",
                                              "user": argv[argv.index("--user") + 1]},
        "log": str(work / "container.log"), "log_errors": sorted(set(ERROR_MARKERS.findall(log)))[:20],
        "outputs": [{"name": f.name, "bytes": f.stat().st_size, "sha256": sha256_file(f), "kind": swe_media.sniff(f)}
                    for f in files],
        "out_dir": str(out),
        "rules": "real software at the base commit, recorded by script in a network-less container; nothing generated, "
                 "drawn, edited or downloaded",
        "review": {"status": "pending"},
    }
    problems = []
    if rc != 0:
        problems.append(f"the capture exited {rc}; see {work / 'container.log'}")
    if not files:
        problems.append("the capture wrote nothing to /output")
    if any(f.parent != out for f in files):
        problems.append("write media files directly into /output, not into subfolders")
    problems += swe_media.file_problems(files, profile)
    record["problems"] = problems
    record["warnings"] = [f"{f.name} is almost one colour: an empty screen?" for f in files if looks_blank(f)]
    if problems:
        record["review"] = {"status": "rejected", "by": "checks", "note": "; ".join(problems)}
    write_json(work / "capture-run.json", record)
    return record


def latest_run(task: str) -> Path | None:
    runs = sorted((task_work_dir(task) / "capture-runs").glob("*/capture-run.json"))
    return runs[-1] if runs else None


def accept(task_dir: Path, note: str, profile=None, *, task: str | None = None, run_id: str | None = None,
           replace: bool = False) -> dict:
    """A person looked at the run's media and says what it shows: file it into environment/media/."""
    task_dir = Path(task_dir).resolve()
    task = task or task_dir.name
    if len(note.split()) < 4:
        raise CaptureError("say in a few words what the media shows (the bug, not an error screen)")
    path = task_work_dir(task) / "capture-runs" / run_id / "capture-run.json" if run_id else latest_run(task)
    rec = read_json(path, None) if path else None
    if not rec:
        raise CaptureError("no capture run to accept; run `pipeline helix capture` first")
    if rec.get("problems"):
        raise CaptureError("this run failed its checks: " + "; ".join(rec["problems"]))
    out = Path(rec["out_dir"])
    files = sorted(f for f in out.iterdir() if f.is_file())
    for f, o in zip(files, sorted(rec["outputs"], key=lambda o: o["name"])):
        if f.name != o["name"] or sha256_file(f) != o["sha256"]:
            raise CaptureError(f"{f.name} changed after the capture; capture again")
    media_dir = task_dir / "environment" / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    existing = swe_media.media_files(task_dir)
    if existing and not replace:
        raise CaptureError(f"{media_dir} already has {[f.name for f in existing]}; pass --replace to swap them")
    problems = swe_media.file_problems(files, profile)
    if problems:
        raise CaptureError("media rejected: " + "; ".join(problems))
    for f in existing:
        f.unlink()
    for name in swe_media.PLACEHOLDERS:  # the template's empty marker counts as an empty media file once media exists
        (media_dir / name).unlink(missing_ok=True)
    for f in files:
        shutil.copy2(f, media_dir / f.name)
    kinds = sorted({swe_media.media_type(f.name) for f in files})
    set_media_types(task_dir / "task.toml", kinds)
    rec["review"] = {"status": "accepted", "note": note.strip(), "at": now()}
    rec["media_types"] = kinds
    write_json(path, rec)
    write_json(task_work_dir(task) / "capture.json", rec)
    return rec


def set_media_types(toml_path: Path, kinds: list[str]) -> None:
    text = toml_path.read_text()
    line = "media_types = [" + ", ".join(f'"{k}"' for k in kinds) + "]"
    if re.search(r"(?m)^media_types\s*=", text):
        text = re.sub(r"(?m)^media_types\s*=.*$", line, text)
    else:
        text = re.sub(r"(?m)^(subcategory\s*=.*)$", lambda m: m.group(1) + "\n" + line, text, count=1)
    toml_path.write_text(text)


def status(task_dir: Path, task: str | None = None, profile=None) -> dict:
    task = task or Path(task_dir).name
    rec = read_json(task_work_dir(task) / "capture.json", None)
    last = latest_run(task)
    last_rec = read_json(last, {}) if last else {}
    media = [f.name for f in swe_media.media_files(task_dir)]
    return {"recipe": str(recipe_dir(task, profile)), "recipe_problems": recipe_problems(recipe_dir(task, profile)),
            "media": media, "accepted": bool(rec and (rec.get("review") or {}).get("status") == "accepted"),
            "latest_run": (last_rec or {}).get("run"), "latest_review": (last_rec or {}).get("review"),
            "outputs_match": bool(rec) and sorted(o["name"] for o in rec["outputs"]) == sorted(media)}
