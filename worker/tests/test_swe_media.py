"""Tests for the five deterministic media checks (swe.media) and their wiring into preflight."""
import json

from pipeline_worker.swe import media, qc
from pipeline_worker.platforms import load_profile


def _media(task, name, data=b"\x89PNG\r\n\x1a\n"):
    d = task / "environment" / "media"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(data)


def test_media_present_required(tmp_path):
    (tmp_path / "environment").mkdir()
    probs = media.media_problems(tmp_path)
    assert len(probs) == 1 and probs[0].startswith("Media present")


def test_clean_media_passes(tmp_path):
    _media(tmp_path, "bug.png")
    assert media.media_problems(tmp_path) == []


def test_forbidden_filename_chars(tmp_path):
    _media(tmp_path, "bug shot(1).png")
    probs = media.media_problems(tmp_path)
    assert any("Media filenames" in p for p in probs)


def test_blocked_format(tmp_path):
    _media(tmp_path, "bug.avif")
    probs = media.media_problems(tmp_path)
    assert any("Media safety" in p and "avif" in p for p in probs)


def test_empty_file_flagged(tmp_path):
    _media(tmp_path, "bug.png", data=b"")
    probs = media.media_problems(tmp_path)
    assert any("Media safety" in p and "empty" in p for p in probs)


def test_oversize_file_flagged(tmp_path):
    big = b"\x89PNG" + b"0" * (26 * 1024 * 1024)
    _media(tmp_path, "huge.png", data=big)
    probs = media.media_problems(tmp_path)
    assert any("Media limits" in p for p in probs)


def test_reference_check_against_instruction(tmp_path):
    _media(tmp_path, "bug.png")
    (tmp_path / "instruction.md").write_text("The screen looks wrong. No link here.")
    probs = media.media_problems(tmp_path)
    assert any("Media references" in p and "bug.png" in p for p in probs)
    # now reference it -> clean
    (tmp_path / "instruction.md").write_text("See /media/bug.png for the wrong colours.")
    assert media.media_problems(tmp_path) == []


def test_uses_profile_limits():
    p = load_profile("helix-swe-multimodal")
    maxf, maxt, forbidden = media._media_cfg(p)
    assert maxf == 25 and maxt == 100 and " " in forbidden


def test_preflight_requires_media_by_default(tmp_path):
    # task with clean ids + passing rv check, but NO media -> not ready
    tests = tmp_path / "tests"; tests.mkdir()
    from tests.test_swe_checks import STUB_LOG_PARSERS  # noqa
    (tests / "log_parsers.py").write_text(STUB_LOG_PARSERS)
    (tests / "config.json").write_text(json.dumps(
        {"log_parser": "parse_log_pytest", "fail_to_pass": ["tests/t.py::test_a"], "pass_to_pass": []}))
    rep = qc.preflight(tmp_path, runner=lambda cmd: type("P", (), {"returncode": 0, "stdout": "{}", "stderr": ""})())
    assert "media" in rep and rep["media"]["ok"] is False
    assert rep["ready"] is False


def test_the_template_placeholder_must_go_once_media_is_in(tmp_path):
    _media(tmp_path, "bug.png")
    (tmp_path / "environment" / "media" / ".template-placeholder").touch()
    assert any(".template-placeholder" in p for p in media.media_problems(tmp_path))
