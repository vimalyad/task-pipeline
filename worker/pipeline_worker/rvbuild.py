"""Build inside an rv task folder from the first file ([rv_build] in pipeline.toml).

For a family started while [rv_build] enabled = true:
  - v1 is scaffolded by `rv init` (git repo with rv's initial commit), then the shared template is laid over it and
    committed as a second, plainly named commit. Nothing else is pre-made: every other file is written by the build agent.
  - build, repair, revise and rework steps run as opencode sessions (engine "opencode", in the same bubblewrap sandbox), in
    the version folder at its real path, with the family's own opencode data folder (<family>/.pipeline/xdg/opencode).
  - after each such step rv's own exporter (rv.submission.write_traces) materialises the sessions and the file snapshots into
    <version>/.rv/, so the record travels with the folder when it is copied to the next version or handed to the rv stage.
The marker <family>/.pipeline/rv-build.json decides, so older families keep their engines whatever the setting says later.
Session records are never edited or removed here.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .config import HOME, PIPELINE_TEMPLATE, family_dir, settings

RV = HOME / ".local" / "bin" / "rv"
RV_PY = HOME / ".local" / "share" / "uv" / "tools" / "realm-verifier" / "bin" / "python"
OPENCODE = HOME / ".opencode" / "bin" / "opencode"
ENV_FILE = HOME / ".config" / "publisher" / "bedrock.env"
SBX_HOME = "/home/dev"                      # sandbox home for these sessions (pipeline-sbx "plain" runs)
DATA_IN_SBX = SBX_HOME + "/.local/share/opencode"
DATASETS_IN_SBX = "/home/coder/datasets"     # where supplied datasets appear inside the session
STAGES = ("build", "repair", "revise")
_PATH = f"{HOME}/.local/bin:{HOME}/.opencode/bin:/usr/local/bin:/usr/bin:/bin"


def cfg() -> dict:
    s = settings().get("rv_build", {}) or {}
    return {"enabled": bool(s.get("enabled", False)),
            "model": str(s.get("model") or "amazon-bedrock/global.anthropic.claude-sonnet-5-5"),
            "realm": str(s.get("realm") or "terminalcraft"),
            "design_model": str(s.get("design_model") or "")}


def _marker(fid: str) -> Path:
    return family_dir(fid) / ".pipeline" / "rv-build.json"


def claim(fid: str) -> None:
    """Decide, before the first folder exists, that this family is built inside rv (its version folders then live under
    ~/authoring). scaffold() replaces this stub with the full marker."""
    m = _marker(fid)
    if not m.exists():
        m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text(json.dumps({"family": fid, "pending": True, "model": cfg()["model"],
                                 "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1))


def scaffolded(fid: str) -> bool:
    return bool(marker(fid).get("template_commit"))


def dataset_path(p) -> str:
    """The path a supplied dataset has inside the session."""
    s = str(p)
    root = str(HOME / "pipeline" / "data" / "store" / "datasets")
    return DATASETS_IN_SBX + s[len(root):] if s.startswith(root) else s


def is_rv_family(fid: str | None) -> bool:
    return bool(fid) and _marker(fid).exists()


def marker(fid: str) -> dict:
    try:
        return json.loads(_marker(fid).read_text())
    except Exception:
        return {}


def xdg_dir(fid: str) -> Path:
    """XDG_DATA_HOME for this family's opencode (rv reads $XDG_DATA_HOME/opencode/opencode.db)."""
    return family_dir(fid) / ".pipeline" / "xdg"


def data_dir(fid: str) -> Path:
    d = xdg_dir(fid) / "opencode"
    d.mkdir(parents=True, exist_ok=True)
    return d


def credentials() -> dict:
    out = {}
    try:
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.replace("export ", "").strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _slug(fid: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", fid.lower()).strip("-")[:48].strip("-")
    return "software__" + (s or "task")


def _run(cmd, cwd, env=None, timeout=600):
    r = subprocess.run(cmd, cwd=str(cwd), env={**os.environ, "PATH": _PATH, "HOME": str(HOME), "NO_COLOR": "1", **(env or {})},
                       capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd))[:120]}: rc {r.returncode}: {(r.stderr or r.stdout)[-600:]}")
    return r.stdout


GUIDE = Path(__file__).resolve().parents[2] / "config" / "AUTHORING_GUIDE.md"
AUTHOR_FILE = HOME / ".config" / "publisher" / "author.json"


def _author_env() -> dict:
    """Commits in a task folder carry the task author's name and email (the account the task is submitted under)."""
    try:
        a = json.loads(AUTHOR_FILE.read_text())
        name, email = a["name"].strip(), a["email"].strip()
    except Exception as e:
        raise RuntimeError(f"{AUTHOR_FILE} must hold the author's name and email for the task folder's commits ({e})") from None
    if not name or not email:
        raise RuntimeError(f"{AUTHOR_FILE}: name or email is empty")
    return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}


def _plain_template(vdir: Path) -> None:
    """Comments and the placeholder in the copied template, in plain words. Markers the packaging step looks for are kept."""
    from .rvprompts import PLACEHOLDER
    subs = {
        "environment/Dockerfile": [
            (r"(?m)^# === BEGIN local-run shim \(.*?\) ===$", "# === BEGIN local-run shim (local runs only; removed when the task is packaged) ==="),
            (r"(?m)^# local-run shim: Harbor on Daytona needs a root default user; the agent still runs as taskagent$",
             "# local-run shim: local runs need a root default user; the solver still runs as taskagent"),
            (r"(?m)^# local-run shim: keep the image environment for the agent user when Harbor switches user with su$",
             "# local-run shim: keep the image environment for taskagent when the runner switches user with su"),
        ],
        "task.toml": [
            (r"# human input: the number in the Realm task URL; never invent one", "# author input: the number in the Realm task URL; never invent one"),
            (r"# human input \(filled from the family author fields when packaging\)", "# author input"),
            (r"# human input", "# author input"),
            (r"(?m)^# Build hosts for the Daytona pre-screen only\. The pipeline replaces this line with\n# allowed_hosts = \[\] when it packages the final version \(reviewers require an empty list in all three phases\)\.$",
             "# Build hosts for local image builds only. The packaged task ships allowed_hosts = [] in all three phases."),
        ],
        "dev/INSTRUCTION_FACTS.md": [(r"the human-written instruction\.md", "instruction.md")],
    }
    for rel, pairs in subs.items():
        p = vdir / rel
        if not p.is_file():
            continue
        t = p.read_text()
        for pat, new in pairs:
            t = re.sub(pat, new, t)
        p.write_text(t)
    ins = vdir / "instruction.md"
    if ins.exists():
        os.chmod(ins, 0o644)
    ins.write_text(PLACEHOLDER)


def _copy_work_file(src, dst):
    dst = Path(dst)
    if dst.is_symlink() or (dst.exists() and not dst.stat().st_mode & stat.S_IWUSR):
        dst.unlink()
    shutil.copyfile(src, dst)
    # Keep scripts executable while giving the working copy its own write permissions.
    execute = Path(src).stat().st_mode & 0o111
    dst.chmod((stat.S_IMODE(dst.stat().st_mode) & ~0o111) | execute | stat.S_IWUSR)
    return dst


def _copy_template(vdir: Path) -> None:
    for p in PIPELINE_TEMPLATE.iterdir():
        if p.name in (".git", ".gitignore", "__pycache__"):
            continue
        dst = vdir / p.name
        if p.is_dir():
            shutil.copytree(p, dst, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"),
                            copy_function=_copy_work_file)
            # copytree applies directory modes independently of copy_function.
            for root, _, _ in os.walk(dst):
                os.chmod(root, os.stat(root).st_mode | stat.S_IWUSR)
        else:
            _copy_work_file(p, dst)


def prepare_dev(fid: str, vdir: Path, spec: Path | None = None, prev_instruction: Path | None = None, jobs=()) -> dict:
    """Working material for the next session, inside the folder's dev/ (never shipped, not in git): the guide, the
    specification, the author's previous instruction and, for a revision, the earlier solution attempts (the program that
    was submitted and the verifier's assessment of it, nothing else)."""
    dev = vdir / "dev"
    dev.mkdir(exist_ok=True)
    _copy_work_file(GUIDE, dev / "AUTHORING_GUIDE.md")
    if spec and Path(spec).is_file():
        _copy_work_file(spec, dev / "SPEC.md")
    if prev_instruction and Path(prev_instruction).is_file():
        dst = dev / "previous-instruction.md"
        if dst.exists():
            os.chmod(dst, 0o644)
        shutil.copyfile(prev_instruction, dst)
    n = 0
    if jobs:
        att = dev / "attempts"
        if att.exists():
            shutil.rmtree(att)
        for job in jobs:
            for a in sorted(Path(job).glob("**/verifier/assessment.json")):
                trial = a.parent.parent
                prog = trial / "artifacts" / "app" / "output" / "solve.py"
                n += 1
                d = att / f"{n:02d}"
                d.mkdir(parents=True)
                shutil.copyfile(a, d / "assessment.json")
                if prog.is_file():
                    shutil.copyfile(prog, d / "solve.py")
    return {"attempts": n, "spec": (dev / "SPEC.md").is_file(), "previous_instruction": (dev / "previous-instruction.md").is_file()}


def scaffold(fid: str, vdir: Path) -> dict:
    """`rv init` into the (empty) version folder, lay the pipeline template over it, commit, write the family marker."""
    c = cfg()
    vdir.mkdir(parents=True, exist_ok=True)
    if any(vdir.iterdir()):
        raise RuntimeError(f"{vdir} is not empty; rv scaffolding only starts a new version folder")
    slug = _slug(fid)
    (family_dir(fid) / ".pipeline").mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="rv-init-", dir=family_dir(fid) / ".pipeline"))
    try:
        _run([str(RV), "init", slug, "--realm", c["realm"]], tmp)
        made = tmp / slug
        if not (made / "task.toml").is_file():
            raise RuntimeError("rv init made no task folder")
        if not (made / ".git").is_dir():
            # rv init runs `git init -b main`, which this machine's git (2.25) does not know, so it skips the repository.
            # Make the same initial commit rv would have made (opencode keys its snapshots by it).
            rv_env = _author_env()
            _run(["git", "init", "-q"], made)
            _run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], made)
            _run(["git", "add", "-A"], made, rv_env)
            _run(["git", "commit", "-q", "-m", "Initial files from rv init"], made, rv_env)
        for p in list(made.iterdir()):
            shutil.move(str(p), str(vdir / p.name))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    git_env = _author_env()
    first = _run(["git", "rev-parse", "HEAD"], vdir).strip()
    # the pipeline's shared template replaces rv's realm template (same layout; our verifier runner and placeholders)
    for p in list(vdir.iterdir()):
        if p.name not in (".git", ".gitignore"):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    _copy_template(vdir)
    _plain_template(vdir)
    (vdir / "dev").mkdir(exist_ok=True)
    _copy_work_file(GUIDE, vdir / "dev" / "AUTHORING_GUIDE.md")
    # dev/ is builder tooling that never ships: it stays out of the task's git history
    _run(["git", "add", "-A", "--", ".", ":(exclude)dev"], vdir, git_env)
    _run(["git", "commit", "-q", "-m", "Verifier runner and placeholders added (no task content yet)"], vdir, git_env)
    info = {"family": fid, "realm": c["realm"], "model": c["model"], "rv_init_name": slug, "rv_scaffold_commit": first,
            "template_commit": _run(["git", "rev-parse", "HEAD"], vdir).strip(), "version_dir": str(vdir),
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _marker(fid).write_text(json.dumps(info, indent=1))
    return info


_EXPORT = ("import sys\nfrom pathlib import Path\nfrom rv.submission import write_traces\n"
           "p = write_traces(Path(sys.argv[1]))\n"
           "d = Path(sys.argv[1]) / '.rv' / 'sessions'\n"
           "print('RV_TRACES', p, len(list(d.glob('*.json'))) if d.is_dir() else 0)\n")


def write_traces(fid: str, vdir: Path) -> dict:
    """rv's own export of this folder's opencode sessions and snapshots into <vdir>/.rv/ (earlier records are kept by rv)."""
    try:
        out = _run([str(RV_PY), "-c", _EXPORT, str(vdir)], vdir, {"XDG_DATA_HOME": str(xdg_dir(fid))}, timeout=2700)
        m = re.search(r"RV_TRACES (\S+) (\d+)", out)
        return {"ok": bool(m) and int(m.group(2)) > 0, "sessions": int(m.group(2)) if m else 0, "path": m.group(1) if m else None}
    except Exception as e:   # reported, never hidden: the caller marks the step failed
        return {"ok": False, "sessions": 0, "error": str(e)[-600:]}


PROMPT_NOTE = ""   # rv-built families get their whole prompt from rvprompts.render(); nothing is appended to the other one
