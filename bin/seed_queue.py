"""Seed the approach queue from ~/runs/approaches/vcb-inspired-2026-11-28.md (idempotent: skips existing titles)."""
import json, os, re, subprocess, sys, tempfile

SRC = "/home/coder/runs/approaches/vcb-inspired-2026-11-28.md"
SOURCE = "vcb-inspired-2026-11-28"
GENERAL = ("General rules (from the source file): this is an ORIGINAL problem. Borrow only the kind of problem from the "
           "source task, never its invented rules, workflows, test cases or answers. Deterministic, binary, offline verifier "
           "with several hidden cases from the same family; real data with a commercial-redistribution licence. "
           "instruction.md and any authored docs are written by the user, not by agents.")

# (file section number, title, domain, licence, extra note) in "Combined priority" order.
PLAN = [
    (4, "USAspending obligations roll-up", "science", "US Government work, public domain (USAspending.gov / Treasury)", ""),
    (5, "HTTP cache decision audit", "software", "UNCONFIRMED - licence check pending",
     "LICENCE CHECK PENDING: confirm the data licence (HTTP Archive?) or capture our own headers from a permissively "
     "licensed site before this starts."),
    (1, "Customs duty from the USITC HTS", "science", "US Government work, public domain (USITC HTS)", ""),
    (6, "Trace-context break finder", "software", "Apache-2.0 (OpenTelemetry Demo)", ""),
    (2, "NARA records retention", "science", "US Government work, public domain (NARA GRS)", ""),
    (7, "Backport to a diverged fork", "software", "BSD/Apache/MIT (Werkzeug, Flask, requests or urllib3)", ""),
    (3, "CLDR translation-catalog lint", "software", "MIT or Apache app catalogs + Unicode licence (CLDR)", ""),
    (8, "Share-link permissions", "software", "BSD-3 (Saleor) or Apache-2.0 (Zulip)", ""),
]


def sections(text):
    out, cur, buf = {}, None, []
    for line in text.splitlines():
        m = re.match(r"^## (\d+)\. ", line)
        if m or line.startswith("## ") or line.startswith("# ") or line.strip() == "---":
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur, buf = (int(m.group(1)), [line]) if m else (None, [])
            continue
        if cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def env(key):
    for line in open("/home/coder/.config/evals/pipeline.env"):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("missing " + key)


def main():
    base = subprocess.check_output(["/home/coder/pipeline/bin/pipeline", "url"], text=True).strip().rstrip("/")
    if not base.startswith("https://"):
        raise SystemExit("tunnel URL is not https: " + base)
    jar = tempfile.NamedTemporaryFile(prefix="seed-cookies-", delete=False).name
    os.chmod(jar, 0o600)

    def call(method, path, body=None):
        # Body goes on stdin so nothing (credentials included) appears on the command line.
        cmd = ["curl", "-sS", "-w", "\n%{http_code}", "-b", jar, "-c", jar, "-X", method, "-H", "Content-Type: application/json",
               "--max-time", "60", base + path]
        if body is not None:
            cmd[1:1] = ["--data-binary", "@-"]
        r = subprocess.run(cmd, input=None if body is None else json.dumps(body), capture_output=True, text=True)
        out, _, code = r.stdout.rpartition("\n")
        if r.returncode != 0 or not code.startswith("2"):
            raise SystemExit(f"{method} {path} failed (HTTP {code}): {out[:300]} {r.stderr[:300]}")
        return json.loads(out or "null")

    call("POST", "/api/login", {"username": env("DASHBOARD_USER"), "password": env("DASHBOARD_PASSWORD")})
    print("logged in via", base)
    secs = sections(open(SRC).read())
    existing = {i["title"] for i in call("GET", "/api/queue?all=1")["items"]}
    for num, title, domain, licence, extra in PLAN:
        if title in existing:
            print(f"skip (exists): {title}")
            continue
        brief = secs[num]
        notes = (extra + "\n\n" if extra else "") + GENERAL
        it = call("POST", "/api/queue", {"title": title, "domain": domain, "target_tier": "HARD", "brief": brief,
                                         "notes": notes, "dataset_urls": [], "licence": licence, "source": SOURCE})
        print(f"added #{it.get('position')}: {title} [{domain}] brief={len(brief)} chars id={it.get('id')}")
    os.unlink(jar)


if __name__ == "__main__":
    sys.exit(main())
