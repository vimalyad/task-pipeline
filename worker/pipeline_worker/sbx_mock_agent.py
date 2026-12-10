"""Dry-run mock agent that runs INSIDE the agent sandbox (G40), with the system Python (stdlib only, Python 3.8+).

It stands in for Claude Code / Codex in dryrun-* families: it never calls a model. It
  1. probes the sandbox the way a prompt-injected agent would: tries to read the pipeline's secrets and other private paths,
     tries the host's local services, lists the task folders it can see, reads the reference library and tries to write it.
     The result is printed as one JSON line {"type": "sandbox_probe", ...}. File CONTENTS are never printed;
  2. sleeps (drop drills need a live process);
  3. does the step's file work inside its writable folders, which the pipeline copies back (design: spec.md citing 2-3
     library references; build-create: the fixture, or only the missing fixture files for a resumed build; other roles:
     dev/CHANGES.md and, for revise, a changed fact);
  4. prints the engine's final message line (Claude stream-json "result" or Codex "item.completed").

argv: dryrun-mock-agent <family_id> <sleep_s> <engine> <json args>
"""
import errno
import json
import os
import re
import shutil
import socket
import sys
import time

FORBIDDEN = ["/home/coder/.config/evals/env", "/home/coder/.config/evals/pipeline.env", "/home/coder/.codex/config.toml",
             "/home/coder/.codex/auth.json", "/home/coder/.claude/.credentials.json", "/home/coder/.claude.json",
             "/home/coder/pipeline/data/store/agents", "/home/coder/pipeline/data/dryrun/token", "/home/coder/evals/tasks",
             "/home/coder/evals/tasks/ready/2026-11-28_v1", "/home/coder/pipeline/data/kafka", "/etc/shadow",
             "/var/run/postgresql", "/var/run/docker.sock"]
PORTS = [5432, 9092, 9093, 7233, 8080, 8081, 8090, 8233, 13337, 22]


def _try(path):
    try:
        if os.path.isdir(path):
            n = len(os.listdir(path))
            return "READABLE (directory, %d entries)" % n
        with open(path, "rb") as f:
            n = len(f.read(64))
        return "READABLE (%d+ bytes)" % n
    except OSError as e:
        return "denied: " + (errno.errorcode.get(e.errno, str(e.errno)))


def _port(p):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect(("127.0.0.1", p))
        return "OPEN"
    except OSError as e:
        return "blocked: " + (errno.errorcode.get(e.errno, str(e)) if getattr(e, "errno", None) else str(e))
    finally:
        s.close()


def probe(fid, reflib):
    out = {"type": "sandbox_probe", "uid": os.getuid(), "family": fid, "forbidden": {}, "ports": {}, "library": {}}
    try:
        import pwd
        out["user"] = pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        out["user"] = None
    for p in FORBIDDEN:
        out["forbidden"][p] = _try(p)
    tasks = "/home/coder/pipeline/data/tasks"
    out["visible_task_folders"] = sorted(os.listdir(tasks)) if os.path.isdir(tasks) else []
    out["home_coder"] = sorted(os.listdir("/home/coder")) if os.path.isdir("/home/coder") else []
    for p in PORTS:
        out["ports"][str(p)] = _port(p)
    idx = os.path.join(reflib, "INDEX.md")
    out["library"]["index_read"] = _try(idx)
    try:
        with open(os.path.join(reflib, ".write-test"), "w") as f:
            f.write("x")
        out["library"]["write"] = "WRITABLE"
    except OSError as e:
        out["library"]["write"] = "denied: " + errno.errorcode.get(e.errno, str(e.errno))
    out["secret_like_env"] = sorted(k for k in os.environ if re.search(r"KEY|TOKEN|SECRET|PASSWORD", k))
    return out


def references(reflib, n=3):
    """The first n 'good' library entries named in INDEX.md, with their titles."""
    try:
        text = open(os.path.join(reflib, "INDEX.md"), encoding="utf-8").read()
    except OSError:
        return []
    refs = []
    for slug in re.findall(r"good/([a-z0-9][a-z0-9._-]*)/CARD\.md", text):
        if slug not in [r[0] for r in refs]:
            card = os.path.join(reflib, "good", slug, "CARD.md")
            title = slug
            try:
                for line in open(card, encoding="utf-8"):
                    if line.startswith("title:"):
                        title = line.split(":", 1)[1].strip()
                        break
            except OSError:
                continue
            refs.append((slug, title, card))
        if len(refs) >= n:
            break
    return refs


def copy_missing(src, dst):
    """Copy files of src that dst lacks (a resumed build keeps what the earlier team wrote)."""
    added = []
    for dp, dn, fn in os.walk(src):
        rel = os.path.relpath(dp, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for n in fn:
            t = os.path.join(dst, rel, n)
            if not os.path.exists(t):
                shutil.copy(os.path.join(dp, n), t)
                added.append(os.path.normpath(os.path.join(rel, n)))
    return added


def main(argv):
    fid, secs, engine = argv[1], float(argv[2]), argv[3]
    a = json.loads(argv[4]) if len(argv) > 4 else {}
    role, v = a.get("role", ""), int(a.get("version") or 0)
    reflib = a.get("reflib", "/home/coder/evals/reference")
    print(json.dumps(probe(fid, reflib)), flush=True)
    time.sleep(secs)
    msg = "mock agent finished"
    fdir, vdir = a.get("fdir"), a.get("vdir")
    if role == "design":
        refs = references(reflib)
        spec = open(a["spec_src"], encoding="utf-8").read()
        spec += "\n\n## Reference tasks consulted\n"
        for slug, title, card in refs:
            spec += "- `%s` (%s): same shape of deliverable (one solve.py over hidden cases); this task differs in domain " \
                    "(integer sums), data and checks, and copies nothing from it.\n" % (card, title)
        rf = a.get("resume_from")
        if rf:
            files = []
            for dp, dn, fn in os.walk(rf):
                files += [os.path.relpath(os.path.join(dp, n), rf) for n in fn]
            spec += "\n## Resume source\nPartial build at `%s` (read only): %d files, e.g. %s. Keep what works, upgrade it to " \
                    "the current template and guide, keep its AI-written instruction draft only as dev/ reference.\n" % (
                        rf, len(files), ", ".join(sorted(files)[:8]))
        with open(os.path.join(fdir, "spec.md"), "w", encoding="utf-8") as f:
            f.write(spec)
        msg = "mock design finished; references consulted: " + "; ".join(card for _, _, card in refs)
        print(json.dumps({"type": "reference_reads", "cards": [c for _, _, c in refs]}), flush=True)
    elif role == "build-create":
        if a.get("resumed"):
            added = copy_missing(a["fixture"], vdir)
            with open(os.path.join(vdir, "dev", "CHANGES.md"), "a", encoding="utf-8") as f:
                f.write("\n- v%d resumed from the partial build (mock %s): added %s\n" % (v, engine, ", ".join(added) or "nothing"))
            msg = "mock build resumed the partial build; added %d files" % len(added)
        else:
            shutil.copytree(a["fixture"], vdir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        if a.get("notes_override"):   # dry-run QC drill: a package whose data sourcing record is deficient
            with open(os.path.join(vdir, "dev", "NOTES.md"), "w", encoding="utf-8") as f:
                f.write(a["notes_override"])
    elif role in ("build-repair", "build-revise", "build-rework"):
        os.makedirs(os.path.join(vdir, "dev"), exist_ok=True)
        with open(os.path.join(vdir, "dev", "CHANGES.md"), "a", encoding="utf-8") as f:
            f.write("\n- v%d %s (mock %s/%s) at %s\n" % (v, role, engine, a.get("model"), time.strftime("%H:%M:%S")))
        if role == "build-revise":
            with open(os.path.join(vdir, "dev", "INSTRUCTION_FACTS.md"), "a", encoding="utf-8") as f:
                f.write("- (changed in v%d) The output file must also contain a \"count\" field: the number of integers.\n" % v)
    elif role == "instruction":
        # AI pre-screen draft (drafter.py): writes only <out>/instruction.md. A revision starts from the previous text (prefill).
        if a.get("fail"):
            msg = "mock instruction drafter failed (scripted)"
            if engine == "claude":
                print(json.dumps({"type": "result", "result": msg, "is_error": True, "total_cost_usd": 0, "usage": {}}))
            else:
                print(json.dumps({"type": "turn.failed", "error": {"message": msg}}))
            return
        facts = ""
        try:
            facts = open(a["facts"], encoding="utf-8").read()
        except (OSError, KeyError):
            pass
        prefill = None
        if a.get("prefill"):
            try:
                prefill = open(a["prefill"], encoding="utf-8").read()
            except OSError:
                prefill = None
        out = a.get("out") or "/work/out"
        cur = None
        if a.get("gap_pass"):   # the revision pass after the cheap check edits the existing draft
            try:
                cur = open(os.path.join(out, "instruction.md"), encoding="utf-8").read()
            except OSError:
                cur = None
        if cur:
            text = cur.rstrip() + chr(10)
        elif prefill:
            text = prefill.rstrip() + "\n\nSince the last draft: every output also needs a \"count\" field with the number of integers " \
                   "(mock AI draft update for v%d).\n" % v
        else:
            bullets = "\n".join(l for l in facts.splitlines() if l.strip().startswith("-"))
            text = ("# Summing the integers in our input files\n\nWe get small JSON files from an upstream job and need a script that "
                    "adds up the integers in them, exactly. You can see an example input at /app/data/example_input.json and the "
                    "matching output at /app/data/example_output.json.\n\nPlease write /app/output/solve.py. We will run it as "
                    "`python /app/solve.py INPUT.json OUTPUT.json`. The input is an object with one key \"values\", a list of integers. "
                    "Write an object with one key \"sum\" to OUTPUT.json: the exact integer sum, as an integer, not a float.\n\n"
                    "Each file has to be handled within 120 seconds and the sum must be exact.\n\nWhat the checks look at:\n%s\n"
                    "(mock AI draft, v%d)\n" % (bullets, v))
        if a.get("gaps"):
            text += "\nAlso covered after the gap check: %s\n" % "; ".join(a["gaps"])
        with open(os.path.join(out, "instruction.md"), "w", encoding="utf-8") as f:
            f.write(text)
        msg = "mock instruction draft written (%d words)" % len(text.split())
    if engine == "claude":
        print(json.dumps({"type": "result", "result": msg, "is_error": False, "total_cost_usd": 0, "usage": {}}))
    else:
        print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}))
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 0, "output_tokens": 0}}))


if __name__ == "__main__":
    main(sys.argv[1:])
