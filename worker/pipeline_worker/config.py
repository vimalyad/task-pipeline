"""Paths, secrets and settings shared by every worker module."""
import json
import os
import re
import tomllib
from pathlib import Path

HOME = Path("/home/coder")
ROOT = HOME / "pipeline"
DATA = ROOT / "data"
STORE = DATA / "store"            # write-once artefacts (never overwritten)
TASKS = DATA / "tasks"            # working copies of task versions
JOBS = DATA / "jobs"              # Harbor job folders
LOGS = DATA / "logs"
CONFIG = ROOT / "config"
TOOLS = Path("/opt/pipeline-tools")
TEMPLATE_TASK = HOME / "runs" / "tasks" / "software__receipts"
AGENT_GUIDE = CONFIG / "AGENT_GUIDE.md"
REFLIB = HOME / "evals" / "reference"            # curated reference library (read only for agents): INDEX.md, <category>/<task>/CARD.md
UV = HOME / ".local" / "bin" / "uv"
HARBOR = HOME / ".local" / "bin" / "harbor"

for p in (STORE, TASKS, JOBS, LOGS):
    p.mkdir(parents=True, exist_ok=True)


def _load_env_file(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^export\s+", "", line)
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


SECRETS = {}
SECRETS.update(_load_env_file(HOME / ".config" / "evals" / "env"))
SECRETS.update(_load_env_file(HOME / ".config" / "evals" / "pipeline.env"))


def settings() -> dict:
    """Re-read on every call so edits apply without a restart."""
    p = CONFIG / "pipeline.toml"
    return tomllib.loads(p.read_text()) if p.exists() else {}


def pg_dsn() -> str:
    return f"host=127.0.0.1 dbname=pipeline user=pipeline password={SECRETS.get('PG_PASSWORD', '')}"


KAFKA_BOOTSTRAP = "127.0.0.1:9092"
EVENTS_TOPIC = "pipeline.events"
TEMPORAL_ADDRESS = "127.0.0.1:7233"
TASK_QUEUE = "pipeline-py"


def family_dir(family_id: str) -> Path:
    d = TASKS / family_id
    d.mkdir(parents=True, exist_ok=True)
    return d


RV_TASKS = HOME / "authoring"   # version folders of families built inside rv (the session records its folder path)


def version_dir(family_id: str, version: int) -> Path:
    """data/tasks/<family>/v<N>. For a family built inside rv the folder itself is ~/authoring/<family>/v<N> and the usual
    place holds a symlink to it, so every reader of the usual path (the API, the publisher) still finds it."""
    link = family_dir(family_id) / f"v{version}"
    if (family_dir(family_id) / ".pipeline" / "rv-build.json").exists() and not (link.is_dir() and not link.is_symlink()):
        real = RV_TASKS / family_id / f"v{version}"
        real.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            link.symlink_to(real)
        return real
    return link


def jdump(o) -> str:
    return json.dumps(o, default=str)


# ------------------------------------------------------------------------------------------ wave 1 additions
RUN = DATA / "run"                          # live-process registry and sweeper ledger
PACKAGES = DATA / "packages"                # clean packages: packages/<fid>/v<N>-clean/
INSTRUCTIONS = STORE / "instructions"       # human instruction.md, write-once: instructions/<fid>/v<N>/instruction.md
DRYRUN_DIR = CONFIG / "dryrun"              # dry-run fixture task and spec
for p in (RUN, PACKAGES):
    p.mkdir(parents=True, exist_ok=True)

PIPELINE_TEMPLATE = CONFIG / "template"     # scrubbed template (no other expert's author or task_id)
if PIPELINE_TEMPLATE.exists():
    TEMPLATE_TASK = PIPELINE_TEMPLATE

STAGES = ["design", "build", "revise", "repair", "qc", "scout", "analyze", "parse", "instruction"]
# Codex model used for a Claude stage that has no Codex fallback while Claude is limited (claude_limit.failover)
FAILOVER_MODEL = {"build": "gpt-6.2-sol", "revise": "gpt-6.2-sol", "repair": "gpt-6.2-sol"}
FAILOVER_DEFAULT = "gpt-6.1-sol"
ENGINES = ["claude", "codex", "api", "none"]
# Never on the subscription: `codex` on BetterRate, or the claude engine with provider "gateway" (gateway.py).
BETTERRATE_ONLY = {"revise", "repair", "qc"}
GATEWAY = "gateway"
GATEWAY_ENGINES = ("claude", "api")
ROLE_STAGE = {"design": "design", "build-create": "build", "build-repair": "repair", "build-revise": "revise",
              "build-rework": "revise", "scout": "scout", "qc": "qc", "analyze": "analyze", "parse": "parse",
              "instruction": "instruction"}


def _db_setting(key: str):
    try:
        import psycopg
        with psycopg.connect(pg_dsn(), connect_timeout=5) as c:
            r = c.execute("select value from settings where key=%s", (key,)).fetchone()
            return r[0] if r else None
    except Exception:
        return None


def effective_stages() -> dict:
    """Same rules as the API's StageConfigService: code defaults < pipeline.toml < the latest saved settings version."""
    s = settings()
    ag = s.get("agents", {})
    claude_model, codex_model = ag.get("claude_model", "opus"), ag.get("codex_model", "gpt-6.1-sol")
    order = list(ag.get("engine_order", ["claude", "codex"])) or ["claude"]
    first = order[0]
    fb = [f"codex:{codex_model}" if e == "codex" else e for e in order[1:]]
    first_model = codex_model if first == "codex" else claude_model

    def st(engine, model, fallback, tmin):
        return {"engine": engine, "model": model, "fallback": list(fallback), "timeout_min": tmin, "effort": None,
                "provider": ""}

    out = {
        "design": st(first, first_model, fb, 240), "build": st(first, first_model, fb, 240),
        "revise": st("codex", codex_model, [], 240), "repair": st("codex", codex_model, [], 240),
        "qc": st("codex", s.get("qc", {}).get("model", codex_model), [], int(s.get("qc", {}).get("timeout_min", 45))),
        "scout": st(first, first_model, fb, int(s.get("research", {}).get("timeout_min", 40))),
        "analyze": st("api", s.get("analyzer", {}).get("model", "gpt-5.4-mini"), [], 10),
        "parse": st("api", "gpt-5.4-mini", [], 2),
        "instruction": st(first, first_model, fb, 30),   # AI pre-screen draft of instruction.md (drafter.py)
    }
    for name, t in (s.get("stages") or {}).items():
        if name in out and isinstance(t, dict):
            out[name].update(bind_provider(t))
    raw = _db_setting("stages_config")
    if raw:
        try:
            saved = json.loads(raw)
            for name, t in (saved.get("stages") or {}).items():
                if name in out and isinstance(t, dict):
                    out[name].update(bind_provider(t))
        except Exception:
            pass
    return out


def bind_provider(layer: dict, key: str = "engine") -> dict:
    """A settings layer that sets the engine (or, for [health], the model) without a provider means the usual provider:
    the provider never carries over from a lower layer onto an engine it was not chosen for. Same rule in the API."""
    if key in layer and "provider" not in layer:
        return {**layer, "provider": ""}
    return layer


def is_gateway(provider) -> bool:
    return str(provider or "").strip().lower() == GATEWAY


def stage_cfg(name: str, ctx: dict | None = None) -> dict:
    """The stage config a family started with (ctx.stages, snapshotted in its workflow input), else the effective config."""
    snap = ((ctx or {}).get("stages") or {}).get(name)
    cfg = dict(snap) if isinstance(snap, dict) else dict(effective_stages().get(name) or {})
    if not (cfg.get("engine") in GATEWAY_ENGINES and is_gateway(cfg.get("provider"))):
        cfg["provider"] = ""
    if name in BETTERRATE_ONLY:   # never the subscription: `codex` on BetterRate, or `claude` through the gateway
        if not (cfg.get("engine") == "claude" and is_gateway(cfg.get("provider"))):
            cfg["engine"] = "codex"
        cfg["fallback"] = [f for f in (cfg.get("fallback") or [])
                           if not (str(f).startswith("claude") and not _entry_gateway(f))]
    return cfg


def _entry_gateway(entry) -> bool:
    head = str(entry).partition(":")[0]
    return is_gateway(head.partition("@")[2])


def engine_chain(cfg: dict) -> list[tuple[str, str, str]]:
    """[(engine, model, provider)] in order: the stage engine, then its fallbacks ("codex", "codex:model", "claude",
    "claude:model", "claude@gateway", "claude@gateway:model"). provider is "gateway" or "" (the engine's usual one:
    the subscription for claude, BetterRate for codex and api)."""
    ag = settings().get("agents", {})
    dflt = {"claude": ag.get("claude_model", "opus"), "codex": ag.get("codex_model", "gpt-6.1-sol")}
    chain = []
    eng = cfg.get("engine")
    if eng and eng != "none":
        prov = GATEWAY if eng in GATEWAY_ENGINES and is_gateway(cfg.get("provider")) else ""
        chain.append((eng, cfg.get("model") or dflt.get(eng, ""), prov))
    for f in cfg.get("fallback") or []:
        head, _, m = str(f).partition(":")
        e, _, p = head.partition("@")
        if e in ("claude", "codex", "api"):
            chain.append((e, m or dflt.get(e, ""), GATEWAY if e in GATEWAY_ENGINES and is_gateway(p) else ""))
    return chain


def dryrun_cfg(family_id: str | None, ctx: dict | None) -> dict | None:
    """The mock script, only for dryrun-* families that the internal API created with one."""
    d = (ctx or {}).get("dryrun")
    if family_id and str(family_id).startswith("dryrun-") and isinstance(d, dict):
        return d
    return None


# ------------------------------------------------------------------------------------------ limitfb: Claude-limit mode, health, ladder effort
# Same overlay rules as the API's StageConfigService: code defaults < pipeline.toml < the latest saved stages_config version.
EXTRA_DEFAULTS = {
    "claude_limit": {"enabled": True, "probe_every_min": 15, "failover": True},
    "health": {"enabled": True, "every_min": 30, "run_cap_usd": 0.5, "day_cap_usd": 8.0, "model": "gpt-6.1-sol", "provider": ""},
    "ladder_effort": {"luna": "", "haiku": "", "sol": "", "opus": ""},
}
LADDER_EFFORTS = {"claude": ("low", "medium", "high", "xhigh", "max"),
                  "codex": ("none", "minimal", "low", "medium", "high", "xhigh", "max")}


def extra_setting(name: str) -> dict:
    """[claude_limit], [health] or [harbor] ladder_effort, overlaid by the saved settings version."""
    out = dict(EXTRA_DEFAULTS.get(name) or {})
    s = settings()
    t = (s.get("harbor") or {}).get("ladder_effort") if name == "ladder_effort" else s.get(name)
    if isinstance(t, dict):
        out.update(bind_provider(t, "model") if name == "health" else t)
    raw = _db_setting("stages_config")
    if raw:
        try:
            sv = json.loads(raw).get(name)
            if isinstance(sv, dict):
                out.update(bind_provider(sv, "model") if name == "health" else sv)
        except Exception:
            pass
    return out


INSTRUCTION_MODES = ("ai_draft", "human")


def instruction_mode() -> str:
    """[pipeline] instruction_mode (code default "human"), overlaid by the latest saved stages_config (same rules as the API)."""
    m = str((settings().get("pipeline") or {}).get("instruction_mode", "human"))
    raw = _db_setting("stages_config")
    if raw:
        try:
            sv = json.loads(raw).get("instruction_mode")
            if sv in INSTRUCTION_MODES:
                m = sv
        except Exception:
            pass
    return m if m in INSTRUCTION_MODES else "human"
