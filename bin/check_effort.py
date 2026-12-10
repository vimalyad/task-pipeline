#!/usr/bin/env python3
"""Checks which reasoning-effort levels the ladder models accept, with tiny, nearly free calls (limitfb).

usage: cd ~/pipeline/worker && .venv/bin/python ../bin/check_effort.py
Claude (subscription): `claude -p --model <m> --effort <level> "Reply OK"` for claude-haiku-5-5 and claude-opus-5-5.
Codex (BetterRate, billed: a few hundred tokens): `codex exec --sandbox read-only -m <m> -c model_reasoning_effort=<level>` for
gpt-6-luna and gpt-6.1-sol. Tries max, then xhigh, then high, and prints the highest accepted level per model.
"""
import json
import os
import subprocess
import sys
import tempfile
import tomllib

sys.path.insert(0, "/home/coder/pipeline/worker")
from pipeline_worker.config import SECRETS  # noqa: E402

LEVELS = ["max", "xhigh", "high"]


def claude(model, level):
    env = dict(os.environ, HOME="/home/coder", CLAUDE_CODE_OAUTH_TOKEN=SECRETS.get("CLAUDE_CODE_OAUTH_TOKEN", ""))
    env["PATH"] = "/home/coder/.local/bin:/opt/pipeline-tools/node/bin:/home/coder/.npm-global/bin:" + env.get("PATH", "")
    env.pop("ANTHROPIC_API_KEY", None)
    r = subprocess.run(["claude", "-p", "--model", model, "--effort", level, "--output-format", "json"], input="Reply OK",
                       capture_output=True, text=True, env=env, timeout=180, cwd=tempfile.gettempdir())
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
        return not o.get("is_error"), str(o.get("result"))[:120]
    except Exception:
        return False, (r.stdout + r.stderr)[-200:]


def codex(model, level):
    host = tomllib.loads(open("/home/coder/.codex/config.toml").read())
    prov = host.get("model_provider")
    ek = ((host.get("model_providers") or {}).get(prov) or {}).get("env_key") or "OPENAI_API_KEY"
    env = dict(os.environ, HOME="/home/coder")
    env["PATH"] = "/opt/pipeline-tools/node/bin:/home/coder/.npm-global/bin:" + env.get("PATH", "")
    env[ek] = SECRETS.get(ek) or SECRETS.get("OPENAI_API_KEY", "")
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(["codex", "exec", "--json", "--skip-git-repo-check", "--sandbox", "read-only", "-C", d, "-m", model,
                            "-c", f"model_reasoning_effort={level}", "-"], input="Reply OK", capture_output=True, text=True,
                           env=env, timeout=300)
    fail = [l for l in r.stdout.splitlines() if '"turn.failed"' in l]
    ok = r.returncode == 0 and not fail and '"agent_message"' in r.stdout
    return ok, (fail[-1] if fail else "OK")[:200]


def main():
    out = {}
    for kind, model, fn in (("haiku", "claude-haiku-5-5", claude), ("opus", "claude-opus-5-5", claude),
                            ("luna", "gpt-6-luna", codex), ("sol", "gpt-6.1-sol", codex)):
        out[kind] = None
        for lv in LEVELS:
            ok, msg = fn(model, lv)
            print(f"{kind:6} {model:18} {lv:6} {'accepted' if ok else 'REJECTED'}  {msg}")
            if ok:
                out[kind] = lv
                break
    print("\nhighest accepted level per ladder model:", json.dumps(out))
    print("set it on Settings -> Model test effort (or [harbor] ladder_effort); None = keep the harness default")


if __name__ == "__main__":
    main()
