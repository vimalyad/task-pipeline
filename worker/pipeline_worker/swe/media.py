"""The deterministic media checks from the Helix Multimodal-quality gate (docs/swe-qc-gates.md).

The platform's deterministic media sub-checks -- Media present, Media limits, Media filenames, Media references, Media
safety -- reproduced locally from the profile's [media] spec, so a task fails them before `helix task upload`, not on
the platform. capture.py runs the same file checks on a capture's outputs before they may enter the task. The judge
sub-checks (Task clarity, Media necessity, Test quality) and Realism / Media ablation stay server-side.
"""
from __future__ import annotations

import re
from pathlib import Path

# Defaults mirror profiles/helix-swe-multimodal [media]; overridden from the profile when given.
DEFAULT_MAX_FILE_MIB = 25
DEFAULT_MAX_TOTAL_MIB = 100
DEFAULT_FORBIDDEN = [" ", "'", '"', "(", ")", "[", "]"]
MIB = 1024 * 1024
# Formats a reviewer and the agent's skills can open, and the task.toml media_types value each one counts as.
MEDIA_TYPES = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "video", ".mp4": "video",
               ".webm": "video", ".pdf": "document", ".mp3": "audio", ".wav": "audio"}
ALLOWED_EXT = set(MEDIA_TYPES)
BLOCKED_EXT = {".avif", ".heic", ".heif", ".m4a", ".mov", ".bmp", ".tiff", ".svg"}
PLACEHOLDERS = {".template-placeholder", ".rv-placeholder", ".gitkeep"}
_SNIFF_EXT = {"png": {".png"}, "jpeg": {".jpg", ".jpeg"}, "gif": {".gif"}, "webp": {".webp"}, "mp4": {".mp4"},
              "webm": {".webm"}, "pdf": {".pdf"}, "mp3": {".mp3"}, "wav": {".wav"}}


def media_cfg(profile) -> tuple[float, float, list[str]]:
    if profile is None:
        return DEFAULT_MAX_FILE_MIB, DEFAULT_MAX_TOTAL_MIB, DEFAULT_FORBIDDEN
    m = (getattr(profile, "data", {}) or {}).get("media", {})
    return (m.get("max_file_mib", DEFAULT_MAX_FILE_MIB),
            m.get("max_total_mib", DEFAULT_MAX_TOTAL_MIB),
            m.get("forbidden_in_names", DEFAULT_FORBIDDEN))


_media_cfg = media_cfg


def sniff(path: Path) -> str:
    """The file's real format from its first bytes, whatever its name says."""
    head = Path(path).read_bytes()[:16]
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
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "wav"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    return "unknown"


def media_type(name: str) -> str | None:
    return MEDIA_TYPES.get(Path(name).suffix.lower())


def media_files(task_dir: str | Path) -> list[Path]:
    d = Path(task_dir) / "environment" / "media"
    return sorted(p for p in d.iterdir() if p.is_file() and p.name not in PLACEHOLDERS) if d.is_dir() else []


def file_problems(files: list[Path], profile=None, existing_bytes: int = 0) -> list[str]:
    """Limits, filenames and safety for a set of media files. Empty == all pass."""
    max_file_mib, max_total_mib, forbidden = media_cfg(profile)
    problems: list[str] = []
    total = existing_bytes
    for f in files:
        size = f.stat().st_size
        total += size
        if size > max_file_mib * MIB:
            problems.append(f"Media limits: {f.name} is {size / MIB:.1f} MiB (> {max_file_mib} MiB)")
        bad = [c for c in forbidden if c in f.name]
        if bad or re.search(r"\s", f.name):
            problems.append(f"Media filenames: {f.name!r} contains forbidden {bad or ['whitespace']!r}")
        if f.name.startswith("."):
            problems.append(f"Media filenames: {f.name!r} is a hidden file")
        ext = f.suffix.lower()
        if size == 0:
            problems.append(f"Media safety: {f.name} is empty")
        elif ext in BLOCKED_EXT:
            problems.append(f"Media safety: {f.name} is a non-reviewable format ({ext}); "
                            f"use PNG/JPG/WebP/GIF/MP4/WebM/PDF/MP3/WAV")
        elif ext not in ALLOWED_EXT:
            problems.append(f"Media safety: {f.name} has an unrecognised extension ({ext or 'none'})")
        else:
            kind = sniff(f)
            if ext not in _SNIFF_EXT.get(kind, set()):
                problems.append(f"Media safety: {f.name} holds {kind} data, but its name says {ext}")
    if total > max_total_mib * MIB:
        problems.append(f"Media limits: total {total / MIB:.1f} MiB (> {max_total_mib} MiB)")
    return problems


def media_problems(task_dir: str | Path, profile=None) -> list[str]:
    """Problems across the five deterministic media checks. Empty == all pass.
    Each problem is prefixed with the sub-check name so the QC report can group them."""
    task_dir = Path(task_dir)
    files = media_files(task_dir)
    if not files:
        return ["Media present: no files in environment/media (swe_multimodal needs essential media)"]
    problems = file_problems(files, profile)
    for name in sorted(PLACEHOLDERS):
        if (task_dir / "environment" / "media" / name).exists():
            problems.append(f"Media limits: remove the template's empty {name} now that the media is in")
    instruction = task_dir / "instruction.md"
    text = instruction.read_text(errors="replace") if instruction.is_file() else ""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    if text.strip():
        for f in files:
            if f"/media/{f.name}" not in text:
                problems.append(f"Media references: instruction.md does not reference /media/{f.name}")
    return problems
