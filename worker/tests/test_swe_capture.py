"""The capture flow with docker faked: the recipe's rules, the isolated container, the media checks, and the person's
review before anything enters the task."""
import json
import subprocess
from pathlib import Path

import pytest

from pipeline_worker.platforms import load_profile
from pipeline_worker.swe import capture as cap
from pipeline_worker.swe.common import task_work_dir

PROFILE = load_profile("helix-swe-multimodal")
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _task(tmp_path):
    t = tmp_path / "task"
    (t / "environment" / "media").mkdir(parents=True)
    (t / "environment" / "media" / ".template-placeholder").touch()
    (t / "task.toml").write_text('[metadata]\ninstance_id = "demo-cap"\nbase_commit = "abc123"\n'
                                 'category = "bug_fix"\nsubcategory = "logic"\n')
    return t


def _recipe(task="demo-cap", dockerfile=True):
    r = cap.recipe_dir(task, PROFILE)
    r.mkdir(parents=True, exist_ok=True)
    (r / "inside.sh").write_text("#!/bin/bash\nset -eu\nrun-the-app --screenshot /output/bug.png\n")
    if dockerfile:
        (r / "Dockerfile").write_text("ARG TASK_IMAGE\nFROM ${TASK_IMAGE}\nRUN apt-get install -y xvfb\n")
    return r


class FakeDocker:
    def __init__(self, outputs=None, rc=0, log=""):
        self.outputs = {"bug.png": PNG} if outputs is None else outputs
        self.rc, self.log, self.calls = rc, log, []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        args = argv[argv.index("docker") + 1:]
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "sha256:" + "a" * 64 + "\n", "")
        if args[0] == "build":
            return subprocess.CompletedProcess(argv, 0, "built", "")
        if args[0] == "run":
            out = Path([a for a in args if a.endswith(":/output")][0].rsplit(":", 1)[0])
            for name, data in self.outputs.items():
                (out / name).write_bytes(data)
            return subprocess.CompletedProcess(argv, self.rc, self.log, "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_recipe_rules(tmp_path):
    r = tmp_path / "recipe"
    r.mkdir()
    assert any("inside.sh" in p for p in cap.recipe_problems(r))
    (r / "inside.sh").write_text("true\n")
    assert cap.recipe_problems(r) == []
    (r / "Dockerfile").write_text("FROM ubuntu:24.04\nRUN true\n")
    assert any("ARG TASK_IMAGE" in p for p in cap.recipe_problems(r))
    (r / "Dockerfile").write_text("ARG TASK_IMAGE\nFROM ${TASK_IMAGE}\nCOPY fix.py /app/fix.py\n")
    assert any("COPY or ADD" in p for p in cap.recipe_problems(r))
    (r / "Dockerfile").write_text("ARG TASK_IMAGE\nFROM ${TASK_IMAGE}\nFROM alpine\n")
    assert any("exactly one FROM" in p for p in cap.recipe_problems(r))
    (r / "Dockerfile").write_text("# tools for the capture\nARG TASK_IMAGE\nFROM ${TASK_IMAGE}\nRUN apt-get install -y xterm\n")
    assert cap.recipe_problems(r) == []


def test_the_container_is_isolated(tmp_path):
    argv = cap.run_argv("img:1", tmp_path / "recipe", tmp_path / "out", "n1")
    args = argv[argv.index("docker") + 1:]
    assert args[args.index("--network") + 1] == "none" and "--read-only" in args
    assert args[args.index("--cap-drop") + 1] == "ALL" and "no-new-privileges" in args
    assert f"{tmp_path / 'recipe'}:/capture:ro" in args and f"{tmp_path / 'out'}:/output" in args
    assert args[-2:] == ["img:1", "/capture/inside.sh"] and "--pids-limit" in args
    assert not args[args.index("--user") + 1].startswith("0:")


def test_capture_records_provenance_and_waits_for_review(tmp_path, monkeypatch):
    t = _task(tmp_path)
    _recipe()
    docker = FakeDocker()
    monkeypatch.setattr(cap, "run", docker)
    rec = cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    assert rec["problems"] == [] and rec["review"] == {"status": "pending"}
    assert rec["base_commit"] == "abc123" and set(rec["images"]) == {"helix-local/demo:latest",
                                                                      "helix-local/demo-cap-capture:latest"}
    assert rec["outputs"][0]["name"] == "bug.png" and rec["outputs"][0]["kind"] == "png"
    assert set(rec["recipe"]) == {"Dockerfile", "inside.sh"} and rec["isolation"]["network"] == "none"
    assert [f.name for f in (t / "environment" / "media").iterdir()] == [".template-placeholder"]
    run_call = [c for c in docker.calls if "run" in c][0]
    assert run_call[run_call.index("--network") + 1] == "none"
    assert not any(str(t) in a for a in run_call)
    assert cap.status(t, "demo-cap", PROFILE)["latest_review"]["status"] == "pending"


def test_accept_needs_a_note_then_files_the_media_outside_provenance(tmp_path, monkeypatch):
    t = _task(tmp_path)
    _recipe()
    monkeypatch.setattr(cap, "run", FakeDocker())
    cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    with pytest.raises(cap.CaptureError, match="what the media shows"):
        cap.accept(t, "ok", PROFILE, task="demo-cap")
    rec = cap.accept(t, "the command bar text is unreadable on the light theme", PROFILE, task="demo-cap")
    assert (t / "environment" / "media" / "bug.png").read_bytes() == PNG
    assert not (t / "environment" / "media" / ".template-placeholder").exists()
    assert 'media_types = ["image"]' in (t / "task.toml").read_text()
    prov = json.loads((task_work_dir("demo-cap") / "capture.json").read_text())
    assert prov["review"]["status"] == "accepted" and prov == rec
    assert not any(p.name == "capture.json" for p in t.rglob("*"))
    st = cap.status(t, "demo-cap", PROFILE)
    assert st["accepted"] and st["outputs_match"]


def test_files_changed_after_the_capture_are_refused(tmp_path, monkeypatch):
    t = _task(tmp_path)
    _recipe()
    monkeypatch.setattr(cap, "run", FakeDocker())
    rec = cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    (Path(rec["out_dir"]) / "bug.png").write_bytes(PNG + b"edited")
    with pytest.raises(cap.CaptureError, match="changed after the capture"):
        cap.accept(t, "the command bar text is unreadable on the light theme", PROFILE, task="demo-cap")


def test_bad_outputs_are_rejected_and_cannot_be_accepted(tmp_path, monkeypatch):
    t = _task(tmp_path)
    _recipe(dockerfile=False)
    monkeypatch.setattr(cap, "run", FakeDocker(outputs={"bug shot.png": b"%PDF-1.4"}, log="Traceback (most recent call last)"))
    rec = cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    assert rec["review"]["status"] == "rejected" and rec["log_errors"] == ["Traceback (most recent call last)"]
    assert any("Media filenames" in p for p in rec["problems"]) and any("holds pdf data" in p for p in rec["problems"])
    with pytest.raises(cap.CaptureError, match="failed its checks"):
        cap.accept(t, "the command bar text is unreadable on the light theme", PROFILE, task="demo-cap")


def test_an_empty_or_failed_run_is_rejected(tmp_path, monkeypatch):
    t = _task(tmp_path)
    _recipe(dockerfile=False)
    monkeypatch.setattr(cap, "run", FakeDocker(outputs={}, rc=3))
    rec = cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    assert any("exited 3" in p for p in rec["problems"]) and any("nothing" in p for p in rec["problems"])


def test_raw_image_ids_and_missing_recipes_are_refused(tmp_path, monkeypatch):
    t = _task(tmp_path)
    monkeypatch.setattr(cap, "run", FakeDocker())
    with pytest.raises(cap.CaptureError, match="inside.sh"):
        cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    _recipe()
    with pytest.raises(cap.CaptureError, match="by tag"):
        cap.capture(t, PROFILE, task="demo-cap", image="sha256:" + "b" * 64)


def test_an_almost_blank_png_is_flagged(tmp_path, monkeypatch):
    import struct
    import zlib
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * 400 for _ in range(300))
    ihdr = struct.pack(">IIBBBBB", 400, 300, 8, 2, 0, 0, 0)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    black = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    t = _task(tmp_path)
    _recipe(dockerfile=False)
    monkeypatch.setattr(cap, "run", FakeDocker(outputs={"bug.png": black}))
    rec = cap.capture(t, PROFILE, task="demo-cap", image="helix-local/demo:latest")
    assert rec["problems"] == [] and rec["warnings"] == ["bug.png is almost one colour: an empty screen?"]
