#!/usr/bin/env python3
"""rv drift check: has the installed rv (realm-verifier) changed since the profiles were written? Read only.

Run from the repo root with the worker venv (Python 3.11 or newer):
    worker/.venv/bin/python bin/rv_drift.py                   report; exit 1 on drift
    worker/.venv/bin/python bin/rv_drift.py --json            the same report as JSON
    worker/.venv/bin/python bin/rv_drift.py --write-baseline  record the installed rv as the new baseline

What it compares with profiles/_rv_baseline.json:
  - the installed versions of realm-verifier, m1-seaworthy and harbor, read from their dist-info (rv is never run);
  - for each realm in rv/realms/, the sha256 of every file in three groups:
      template  everything under <realm>/template/
      checks    the rest of the realm module (checks, rules, probes, pipeline.py, taxonomy, ...)
      other     its docs (*.md outside template/) and examples/
  - shared: rv's own check, rule and probe code that every realm builds on.
For each changed realm it names the profiles that use it ([checks] rv_realm in profiles/*/profile.toml).

The latest version on rv's registry is not checked. rv has no read-only command for it: `rv update` (and its alias
`rv upgrade`) takes no option but --help and reinstalls rv when run, and the version check inside other commands
prompts to upgrade.

Exit codes: 0 no drift, 1 drift, 2 cannot compare (rv or the baseline not found).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
try:
    import tomllib
except ModuleNotFoundError:
    sys.exit("rv_drift needs Python 3.11+: run it with worker/.venv/bin/python bin/rv_drift.py")
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RV = Path("~/.local/share/uv/tools/realm-verifier").expanduser()
DEFAULT_BASELINE = ROOT / "profiles" / "_rv_baseline.json"
DEFAULT_PROFILES = ROOT / "profiles"
PACKAGES = ("realm-verifier", "m1-seaworthy", "harbor")
SHARED = ("checks", "seaworthy_checks", "probe", "rules.py", "realm.py")
GROUPS = ("template", "checks", "other")


def find_site_packages(rv: Path) -> Path | None:
    """The site-packages folder holding rv/, given that folder itself or a uv tool folder."""
    rv = Path(rv).expanduser()
    if (rv / "rv" / "realms").is_dir():
        return rv
    for sp in sorted(rv.glob("lib/python3*/site-packages")):
        if (sp / "rv" / "realms").is_dir():
            return sp
    return None


def package_version(site: Path, dist: str) -> str | None:
    for meta in sorted(site.glob(f"{dist.replace('-', '_')}-*.dist-info/METADATA")):
        m = re.search(r"^Version:\s*(\S+)", meta.read_text(errors="replace"), re.M)
        if m:
            return m.group(1)
    if dist == "realm-verifier" and (site / "rv" / "__init__.py").is_file():
        m = re.search(r"__version__\s*=\s*[\"']([^\"']+)", (site / "rv" / "__init__.py").read_text())
        if m:
            return m.group(1)
    return None


def _files(folder: Path) -> dict[str, str]:
    out = {}
    for f in sorted(folder.rglob("*")):
        rel = f.relative_to(folder)
        if f.is_file() and "__pycache__" not in rel.parts and f.suffix != ".pyc":
            out[rel.as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def _digest(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for rel, sha in sorted(files.items()):
        h.update(f"{rel}\0{sha}\n".encode())
    return h.hexdigest()


def _group(rel: str) -> str:
    parts = rel.split("/")
    if parts[0] == "template":
        return "template"
    if parts[0] == "examples" or rel.endswith(".md"):
        return "other"
    return "checks"


def snapshot(site: Path) -> dict:
    """The installed rv as a baseline: package versions, and per-file hashes of every realm and the shared code."""
    realms = {}
    for d in sorted(p for p in (site / "rv" / "realms").iterdir() if p.is_dir() and p.name != "__pycache__"):
        groups: dict[str, dict[str, str]] = {g: {} for g in GROUPS}
        for rel, sha in _files(d).items():
            groups[_group(rel)][rel] = sha
        realms[d.name] = {g: {"sha256": _digest(files), "files": files} for g, files in groups.items()}
    shared: dict[str, str] = {}
    for name in SHARED:
        p = site / "rv" / name
        if p.is_dir():
            shared.update({f"{name}/{rel}": sha for rel, sha in _files(p).items()})
        elif p.is_file():
            shared[name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return {"packages": {d: package_version(site, d) for d in PACKAGES}, "realms": realms,
            "shared": {"sha256": _digest(shared), "files": shared}}


def _diff(old: dict[str, str], new: dict[str, str]) -> dict[str, list[str]]:
    return {"changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
            "added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys())}


def realm_users(profiles: Path) -> dict[str, list[str]]:
    """rv realm -> the profiles whose [checks] rv_realm names it."""
    users: dict[str, list[str]] = {}
    for f in sorted(Path(profiles).glob("*/profile.toml")):
        try:
            realm = tomllib.loads(f.read_text()).get("checks", {}).get("rv_realm")
        except tomllib.TOMLDecodeError:
            continue
        if isinstance(realm, str):
            users.setdefault(realm, []).append(f.parent.name)
    return users


def compare(baseline: dict, current: dict, users: dict[str, list[str]]) -> dict:
    report = {"packages": {}, "realms": {}, "shared": None, "drift": False}
    for dist in PACKAGES:
        was, now = baseline["packages"].get(dist), current["packages"].get(dist)
        report["packages"][dist] = {"baseline": was, "installed": now, "changed": was != now}
    old_realms, new_realms = baseline["realms"], current["realms"]
    for name in sorted(old_realms.keys() | new_realms.keys()):
        if name not in new_realms:
            entry = {"status": "removed"}
        elif name not in old_realms:
            entry = {"status": "added"}
        else:
            groups = {}
            for g in GROUPS:
                old_g, new_g = old_realms[name].get(g, {}), new_realms[name][g]
                if old_g.get("sha256") != new_g["sha256"]:
                    groups[g] = _diff(old_g.get("files", {}), new_g["files"])
            entry = {"status": "changed" if groups else "same", "groups": groups}
        entry["profiles"] = users.get(name, [])
        report["realms"][name] = entry
    shared = None
    if baseline["shared"]["sha256"] != current["shared"]["sha256"]:
        shared = _diff(baseline["shared"]["files"], current["shared"]["files"])
    report["shared"] = shared
    report["drift"] = (any(p["changed"] for p in report["packages"].values()) or shared is not None
                       or any(r["status"] != "same" for r in report["realms"].values()))
    return report


def _files_line(d: dict[str, list[str]], limit: int = 6) -> str:
    marks = [("~", f) for f in d["changed"]] + [("+", f) for f in d["added"]] + [("-", f) for f in d["removed"]]
    shown = ", ".join(f"{m} {f}" for m, f in marks[:limit])
    more = f", and {len(marks) - limit} more" if len(marks) > limit else ""
    return f"{len(marks)} file{'s' if len(marks) != 1 else ''}: {shown}{more}"


def render(report: dict, baseline: dict, baseline_path: Path) -> str:
    rv_was = baseline["packages"].get("realm-verifier")
    lines = [f"rv drift check against {baseline_path} (rv {rv_was}, recorded {baseline.get('generated_at', '?')})"]
    for dist, p in report["packages"].items():
        state = f"CHANGED from {p['baseline']}" if p["changed"] else "same"
        lines.append(f"  {dist} {p['installed']}: {state}")
    for name, r in report["realms"].items():
        if r["status"] == "same":
            continue
        used = f" -> profiles: {', '.join(r['profiles'])}" if r["profiles"] else ""
        if r["status"] != "changed":
            lines.append(f"  realm {name}: {r['status'].upper()}{used}")
            continue
        for g, d in r["groups"].items():
            lines.append(f"  realm {name}: {g} changed ({_files_line(d)}){used}")
    same = [n for n, r in report["realms"].items() if r["status"] == "same"]
    lines.append(f"  realms unchanged: {len(same)} of {len(report['realms'])}")
    lines.append("  shared rv code: " + ("unchanged" if report["shared"] is None
                                         else f"changed ({_files_line(report['shared'])})"))
    lines.append("  latest rv on the registry: not checked (rv has no read-only command for it)")
    if report["drift"]:
        lines.append("DRIFT: read the changed files, update the profiles named above and their SOURCES.md, "
                     "then record the new baseline with --write-baseline")
    else:
        lines.append("no drift")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rv", type=Path, default=DEFAULT_RV, help="rv's uv tool folder, or the site-packages holding rv/")
    ap.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    ap.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES)
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--write-baseline", action="store_true", help="record the installed rv as the baseline")
    args = ap.parse_args(argv)

    site = find_site_packages(args.rv)
    if site is None:
        print(f"rv_drift: no rv install found under {args.rv}", file=sys.stderr)
        return 2
    current = snapshot(site)
    if args.write_baseline:
        home = str(Path.home())
        source = str(args.rv.expanduser())
        current = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "generated_from": source.replace(home, "~", 1) if source.startswith(home) else source, **current}
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
        print(f"rv_drift: wrote {args.baseline} (rv {current['packages']['realm-verifier']}, "
              f"{len(current['realms'])} realms)")
        return 0
    if not args.baseline.is_file():
        print(f"rv_drift: no baseline at {args.baseline}; create one with --write-baseline", file=sys.stderr)
        return 2
    baseline = json.loads(args.baseline.read_text())
    report = compare(baseline, current, realm_users(args.profiles))
    print(json.dumps(report, indent=1, sort_keys=True) if args.json else render(report, baseline, args.baseline))
    return 1 if report["drift"] else 0


if __name__ == "__main__":
    sys.exit(main())
