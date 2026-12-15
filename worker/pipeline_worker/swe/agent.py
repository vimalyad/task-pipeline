"""Adapter: turn ``agents.run_agent`` into the ``agent(prompt) -> text`` callable swe.study's drafts take.

swe.study takes an injectable ``agent`` so that, with none injected, NO model runs and only the
deterministic facts are written. This adapter supplies the real one, mirroring the terminalcraft
drafter's sandboxed mount pattern (``drafter._agent``): a read-write work dir is mounted at
/work/out, the agent writes its answer to ``out/DRAFT.md`` there, and we read it back.

What it does NOT do: submit anything. The returned text goes only into labelled study drafts outside
the task (instruction.draft.md / reasoning.draft.md), never into instruction.md or any human-only
field -- the swe profile keeps ``ai_drafts = false`` and that stays true.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

OUT_NAME = "DRAFT.md"
_SUFFIX = (f"\n\n---\nWrite ONLY your answer, as Markdown, to a file named {OUT_NAME} in the current "
           f"directory. Do not write any other file and do not print the answer.")


def drafting_agent(family_id: str, version: int | None = None, *, work_dir, ro=None,
                   run_ctx: dict | None = None, runner=None):
    """Return a synchronous ``agent(prompt) -> str``.

    Each call runs one sandboxed authoring agent that must write its answer to out/DRAFT.md; the
    returned string is that file's contents ('' if the agent wrote nothing). ``runner`` overrides
    ``agents.run_agent`` for tests. Raises if the sandbox is disabled or the agent fails with no text.
    """
    work_dir = Path(work_dir)
    ro = list(ro or [])

    def agent(prompt: str) -> str:
        run = runner
        if run is None:
            from .. import agents, sandbox  # lazy: these pull heavy worker deps
            if not sandbox.required():
                raise RuntimeError("the agent sandbox is disabled ([sandbox] enabled = false); "
                                   "swe drafts run sandboxed only")
            run = agents.run_agent
        out = work_dir / "out"
        out.mkdir(parents=True, exist_ok=True)
        mounts = {"rw": [(out, "/work/out", {})], "ro": ro, "cwd": "/work/out",
                  "mock": {"out": "/work/out"}}
        res = asyncio.run(run("instruction", family_id, version, prompt + _SUFFIX, out,
                              ctx=run_ctx, mounts=mounts)) or {}
        f = out / OUT_NAME
        text = f.read_text(errors="replace") if f.is_file() else ""
        if not res.get("ok") and not text.strip():
            raise RuntimeError(f"swe draft agent failed ({res.get('engine')}/{res.get('model')}): "
                               f"{str(res.get('result') or '')[-300:]}")
        return text

    return agent
