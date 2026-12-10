"""The five deterministic media checks from the Helix Multimodal-quality gate (docs/swe-qc-gates.md).

These are the platform's deterministic media sub-checks — Media present, Media limits, Media
filenames, Media references, Media safety — reproduced locally from the swe profile's [media] spec,
so a task fails them before `helix task upload`, not on the platform. The AI-judge sub-checks (Task
clarity, Media necessity, Test quality) and Realism / Media-ablation stay server-side.
"""
from __future__ import annotations

from pathlib import Path

# Defaults mirror profiles/helix-swe-multimodal [media]; overridden from the profile when given.
DEFAULT_MAX_FILE_MIB = 25
DEFAULT_MAX_TOTAL_MIB = 100
DEFAULT_FORBIDDEN = [" ", "'", '"', "(", ")", "[", "]"]
# Platform-reviewable formats (docs/swe-qc-gates "Media safety" + the pages media rules).
ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm", ".mp3", ".wav"}
BLOCKED_EXT = {".avif", ".heic", ".heif", ".m4a", ".mov", ".bmp", ".tiff", ".svg"}


def _media_cfg(profile):
    if profile is None:
        return DEFAULT_MAX_FILE_MIB, DEFAULT_MAX_TOTAL_MIB, DEFAULT_FORBIDDEN
    m = (getattr(profile, "data", {}) or {}).get("media", {})
    return (m.get("max_file_mib", DEFAULT_MAX_FILE_MIB),
            m.get("max_total_mib", DEFAULT_MAX_TOTAL_MIB),
            m.get("forbidden_in_names", DEFAULT_FORBIDDEN))


def media_problems(task_dir: str | Path, profile=None) -> list[str]:
    """Return problems across the five deterministic media checks. Empty == all pass.
    Each problem is prefixed with the sub-check name so the QC report can group them."""
    task_dir = Path(task_dir)
    max_file_mib, max_total_mib, forbidden = _media_cfg(profile)
    media_dir = task_dir / "environment" / "media"
    problems: list[str] = []

    # 1. Media present
    files = sorted(p for p in media_dir.iterdir() if p.is_file()) if media_dir.is_dir() else []
    if not files:
        return ["Media present: no files in environment/media (swe_multimodal needs essential media)"]

    total = 0
    instruction = task_dir / "instruction.md"
    instr_text = instruction.read_text(errors="replace") if instruction.is_file() else ""

    for f in files:
        size = f.stat().st_size
        total += size
        # 2. Media limits (per file)
        if size > max_file_mib * 1024 * 1024:
            problems.append(f"Media limits: {f.name} is {size/1048576:.1f} MiB (> {max_file_mib} MiB)")
        # 3. Media filenames (forbidden characters)
        bad = [c for c in forbidden if c in f.name]
        if bad:
            problems.append(f"Media filenames: {f.name!r} contains forbidden {bad!r}")
        # 5. Media safety (format + non-empty)
        ext = f.suffix.lower()
        if size == 0:
            problems.append(f"Media safety: {f.name} is empty")
        elif ext in BLOCKED_EXT:
            problems.append(f"Media safety: {f.name} is a non-reviewable format ({ext}); use PNG/JPG/GIF/WebP/MP4/WebM/MP3/WAV")
        elif ext not in ALLOWED_EXT:
            problems.append(f"Media safety: {f.name} has an unrecognised extension ({ext or 'none'})")
        # 4. Media references (instruction.md points at it) — only when instruction.md exists
        if instr_text and f.name not in instr_text and f"/media/{f.name}" not in instr_text:
            problems.append(f"Media references: instruction.md does not reference /media/{f.name}")

    # 2. Media limits (total)
    if total > max_total_mib * 1024 * 1024:
        problems.append(f"Media limits: total {total/1048576:.1f} MiB (> {max_total_mib} MiB)")
    return problems
