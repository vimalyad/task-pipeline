"""K1: instruction.md is written by a human, never by an agent.

- Agents write dev/INSTRUCTION_FACTS.md (a bullet list of the facts instruction.md must state) and leave instruction.md as
  the placeholder below. After every agent step the pipeline resets an agent-written instruction.md to the placeholder
  (before the gate) or to the human text (after it), and records a finding.
- PrepareInstruction (before the version's first ladder) emits instruction.requested with the facts checklist, the spec and,
  for a revision, the previous version's human text as the prefill.
- The human submits the text through PUT /api/families/{id}/instruction; the API stores it write-once under
  data/store/instructions/<fid>/v<N>/instruction.md with its sha256.
- ApplyInstruction, and guard() before every test (validation, oracle, ladder, QC), copy the stored text into the version
  read-only and flag any difference by sha256.
"""
import hashlib
import json
import os
import re
import stat
from pathlib import Path

from .config import INSTRUCTIONS, family_dir, version_dir
from .events import emit

PLACEHOLDER = """# instruction.md

To be written by the author (a human). Agents must not write or edit this file.
The facts it has to state are in dev/INSTRUCTION_FACTS.md.
"""


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def stored(fid: str, v: int) -> Path:
    return INSTRUCTIONS / fid / f"v{v}" / "instruction.md"


def _write_ro(path: Path, data: bytes):
    if path.exists():
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        except Exception:
            pass
        path.unlink()
    path.write_bytes(data)
    os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)


def placeholder_for(fid: str) -> str:
    """The placeholder text of a family: rv-built families carry the plain one (it is read in their recorded sessions)."""
    from . import rvbuild, rvprompts
    return rvprompts.PLACEHOLDER if rvbuild.is_rv_family(fid) else PLACEHOLDER


def enforce(fid: str, v: int, tdir: Path, when: str) -> dict:
    """Puts the right instruction.md into tdir: the stored human text if one exists for v, else the placeholder."""
    tdir = Path(tdir)
    f = tdir / "instruction.md"
    src = stored(fid, v)
    want = src.read_bytes() if src.exists() else placeholder_for(fid).encode()
    have = f.read_bytes() if f.exists() else b""
    out = {"human": src.exists(), "sha256": sha256(want), "changed": False}
    if have != want:
        if have and have not in (PLACEHOLDER.encode(), placeholder_for(fid).encode()):
            who = "an agent changed the human instruction.md" if src.exists() else "an agent wrote instruction.md"
            emit("finding.created", fid, v, source="pipeline", category="authorship:instruction",
                 summary=f"{who} ({when}); restored the {'human text' if src.exists() else 'placeholder'} (sha {sha256(have)[:12]} -> {sha256(want)[:12]})",
                 evidence={"when": when, "agent_sha256": sha256(have), "restored_sha256": sha256(want), "path": str(f),
                           "agent_text_head": have[:2000].decode(errors="replace")})
        tdir.mkdir(parents=True, exist_ok=True)
        _write_ro(f, want)
        out["changed"] = True
    else:
        try:
            os.chmod(f, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        except Exception:
            pass
    return out


def guard(fid: str, v: int, tdir: Path, ctx: dict | None = None) -> dict:
    """Before tests: the task folder must carry exactly the stored human text (or the placeholder before the gate)."""
    try:
        return enforce(fid, v, tdir, "before tests")
    except Exception as e:
        return {"error": str(e)}


def facts_for(fid: str, v: int) -> str:
    vd = version_dir(fid, v)
    f = vd / "dev" / "INSTRUCTION_FACTS.md"
    if f.exists() and f.read_text(errors="replace").strip():
        return f.read_text(errors="replace")[:50000]
    # fallback: bullet the deliverable / output-contract lines of the spec
    spec = family_dir(fid) / "spec.md"
    lines = []
    if spec.exists():
        take = False
        for line in spec.read_text(errors="replace").splitlines():
            if re.match(r"#+\s*(deliverable|output|contract|inputs?)\b", line, re.I):
                take = True
                continue
            if re.match(r"#+\s", line):
                take = False
            if take and line.strip():
                lines.append("- " + line.strip().lstrip("-* "))
    return "\n".join(lines[:60]) or "- (the builder did not write dev/INSTRUCTION_FACTS.md; derive the facts from spec.md)"


async def prepare_instruction(inp: dict) -> dict:
    fid, v = inp["family_id"], int(inp["version"])
    parent = inp.get("parent_version")
    prefill = None
    for pv in ([int(parent)] if parent else []) + list(range(v - 1, 0, -1)):
        if stored(fid, pv).exists():
            prefill = stored(fid, pv).read_text(errors="replace")
            break
    spec = family_dir(fid) / "spec.md"
    spec_md = spec.read_text(errors="replace")[:100000] if spec.exists() else ""
    facts = facts_for(fid, v)
    enforce(fid, v, version_dir(fid, v), "before the instruction gate")
    emit("instruction.requested", fid, v, facts_md=facts, spec_md=spec_md, prefill=prefill, parent_version=parent)
    return {"version": v, "has_prefill": prefill is not None, "facts_chars": len(facts)}


async def apply_instruction(inp: dict) -> dict:
    from temporalio.exceptions import ApplicationError
    fid, v, want = inp["family_id"], int(inp["version"]), inp.get("sha256")
    src = stored(fid, v)
    if not src.exists():
        raise ApplicationError(f"no stored instruction for {fid} v{v}", type="InstructionMissing")
    data = src.read_bytes()
    if want and sha256(data) != want:
        raise ApplicationError(f"stored instruction sha256 {sha256(data)} does not match the submitted {want}", type="InstructionMismatch",
                               non_retryable=True)
    r = enforce(fid, v, version_dir(fid, v), "apply")
    emit("instruction.applied", fid, v, sha256=sha256(data), path=str(version_dir(fid, v) / "instruction.md"))
    return {"version": v, "sha256": sha256(data), **r}
