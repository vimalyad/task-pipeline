"""Run /app/output/solve.py on every hidden case and assess each result.

Works from any directory and as any user. The graded program never runs as the
verifier's own user: each case is started through the small setuid helper that
tests/Dockerfile installs (task-drop), under the unprivileged "candidate" account.
That account cannot read the private cases, cannot write the verifier's logs and
cannot signal the verifier. Before the first case the harness proves both points
(the account switch works, the private cases are closed to it) and refuses to grade
otherwise.

Per case the program gets a fresh directory, a copy of that one input, and an output
path whose name changes from case to case:

    python solve.py INPUT.json OUTPUT.json

The last stdout line is machine readable:
  {"passed": bool, "gates": {case: {"passed": bool, "reason": str (failures only)}}}
Exit status 0 whenever the candidate was assessed, whatever the verdict; non-zero
means the harness itself could not operate.
"""
import json
import os
import pwd
import resource
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import assessor  # noqa: E402

SOLVE = Path("/app/output/solve.py")
LOGS = Path("/logs/verifier")
REWARD_FILES = ("reward.txt", "reward.json")
PRIVATE = HERE / "private"
DROP = "/usr/local/libexec/task-drop"
ACCOUNT = "candidate"
PYTHON = "/usr/local/bin/python" if os.path.exists("/usr/local/bin/python") else sys.executable
MAX_CODE = 2_000_000
MAX_OUTPUT = 8_000_000
TIMEOUT = 120
THREAD_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")

# Run as the candidate account: make its own leftovers removable, then remove them.
CLEANER = r"""
import os, shutil, sys
for root in sys.argv[1:]:
    if os.path.islink(root) or not os.path.isdir(root):
        try: os.chmod(root, 0o600, follow_symlinks=False)
        except (OSError, NotImplementedError): pass
        try: os.unlink(root)
        except OSError: pass
        continue
    for top, dirs, files in os.walk(root):
        for name in dirs:
            path = os.path.join(top, name)
            if not os.path.islink(path):
                try: os.chmod(path, 0o700)
                except OSError: pass
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if os.path.isdir(path) and not os.path.islink(path): shutil.rmtree(path, ignore_errors=True)
        else:
            try: os.unlink(path)
            except OSError: pass
    try: os.rmdir(root)
    except OSError: pass
"""
KILLER = "import os,signal\ntry: os.kill(-1, signal.SIGKILL)\nexcept ProcessLookupError: pass\n"
READER = "import sys\nopen(sys.argv[1],'rb').read(1)\n"


class Failure(Exception):
    """The candidate failed a gate (a verdict, reported as data)."""


class HarnessError(Exception):
    """The harness cannot operate; no verdict is possible."""


def account():
    try:
        return pwd.getpwnam(ACCOUNT)
    except KeyError:
        raise HarnessError(f"no '{ACCOUNT}' account: run inside the image built from tests/Dockerfile") from None


def as_candidate(argv, cwd="/", env=None, stdout=subprocess.DEVNULL, fsize=None):
    """Start argv under the candidate account. The verifier itself changes no identity."""
    def limits():
        os.umask(0o022)
        if fsize is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
    return subprocess.Popen([DROP, *argv], cwd=cwd, env=env or {"PATH": os.defpath}, stdin=subprocess.DEVNULL,
                            stdout=stdout, stderr=subprocess.DEVNULL, preexec_fn=limits)


def candidate_runs(argv, timeout=60):
    """Exit status of a short trusted command run as the candidate account."""
    proc = as_candidate(argv)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HarnessError("a helper command did not finish") from None


def candidate_processes(uid):
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                if os.stat(f"/proc/{entry}").st_uid == uid:
                    found.append(int(entry))
            except OSError:  # exited while scanning
                pass
    return found


def purge(uid):
    """Kill every process of the candidate account, however it detached itself."""
    deadline = time.monotonic() + 60
    while candidate_processes(uid):
        if time.monotonic() > deadline:
            raise HarnessError("candidate processes survived SIGKILL")
        candidate_runs([PYTHON, "-I", "-c", KILLER])
        time.sleep(0.02)


def prepare():
    """Prove the account switch works and that the private cases are closed to that account."""
    who = account()
    if os.geteuid() == who.pw_uid:
        raise HarnessError(f"the verifier must not run as the '{ACCOUNT}' account")
    if not os.access(DROP, os.X_OK):
        raise HarnessError(f"{DROP} is missing: run inside the image built from tests/Dockerfile")
    probe = as_candidate(["/usr/bin/id", "-u"], stdout=subprocess.PIPE)
    out, _ = probe.communicate(timeout=60)
    if probe.returncode != 0 or out.decode().strip() != str(who.pw_uid):
        raise HarnessError("cannot switch to the candidate account (setuid programs are disabled here)")
    secret = sorted((PRIVATE / "truth").glob("*.json")) + sorted((PRIVATE / "input").glob("*.json"))
    if not secret:
        raise HarnessError("verifier has no fixtures")

    def exposed():
        return any(candidate_runs([PYTHON, "-I", "-c", READER, str(p)]) == 0 for p in (secret[0], secret[-1]))

    if exposed():  # for example a copy of tests/ that lost the image's ownership
        try:
            os.chmod(PRIVATE, 0o700)
        except OSError:
            pass
        if exposed():
            raise HarnessError("the private cases are readable by the candidate account and cannot be closed")
    purge(who.pw_uid)
    return who


def log_snapshot(root=LOGS):
    try:
        with os.scandir(root) as entries:
            return {e.name: (e.stat(follow_symlinks=False).st_dev, e.inode()) for e in entries}
    except FileNotFoundError:
        return {}


def scrub_logs(before, root=LOGS):
    """Remove whatever appeared in the log directory while candidates ran; reward files always go."""
    def stale():
        now = log_snapshot(root)
        return [str(root / n) for n, ident in now.items() if before.get(n) != ident or n in REWARD_FILES]
    left = stale()
    if left:
        candidate_runs([PYTHON, "-I", "-c", CLEANER, *left])
    for path in stale():
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass
    if stale():
        raise HarnessError("entries in the log directory could not be removed")


def read_regular(path, limit, what, owner=None):
    """Bytes of a regular file of at most `limit` bytes; a final symlink is never followed."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise Failure(f"{what}: cannot open ({exc.strerror})") from None
    if not stat.S_ISREG(info.st_mode):
        raise Failure(f"{what}: not a regular file")
    if owner is not None and info.st_uid != owner:
        raise Failure(f"{what}: not a file the program created")
    if info.st_size > limit:
        raise Failure(f"{what}: larger than {limit} bytes")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except PermissionError:
        if owner is None:
            raise Failure(f"{what}: not readable") from None
        proc = as_candidate(["/bin/cat", str(path)], stdout=subprocess.PIPE)  # its own file, mode without read for others
        data = proc.stdout.read(limit + 1)
        proc.stdout.close()  # ends cat if it had more to write
        proc.wait()
    except OSError as exc:
        raise Failure(f"{what}: cannot open ({exc.strerror})") from None
    else:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Failure(f"{what}: not a regular file")
            data = stream.read(limit + 1)
    if len(data) > limit:
        raise Failure(f"{what}: larger than {limit} bytes")
    return data


def run_case(code, case, who):
    """Run the candidate code on one input in a fresh directory; raise Failure on any problem."""
    base = Path(tempfile.mkdtemp(prefix="case-")).resolve()
    out_dir, scratch = base / "out", base / "tmp"
    try:
        os.chmod(base, 0o711)  # reachable by the candidate, not listable or writable
        for directory in (out_dir, scratch):
            directory.mkdir()
            os.chmod(directory, 0o777)
        (base / "solve.py").write_bytes(code)
        shutil.copyfile(case, base / "input.json")
        for name in ("solve.py", "input.json"):
            os.chmod(base / name, 0o644)
        result = out_dir / f"result-{secrets.token_hex(6)}.json"
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", **{v: "1" for v in THREAD_VARS}}
        worker = as_candidate([PYTHON, str(base / "solve.py"), str(base / "input.json"), str(result)],
                              cwd=str(out_dir), env=env, fsize=MAX_OUTPUT)
        try:
            status = worker.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            status = None
        finally:
            purge(who.pw_uid)  # nothing of the candidate survives, so nothing can still write
            worker.wait()
        if status is None:
            raise Failure(f"{TIMEOUT}-second case limit")
        if status:
            raise Failure(f"candidate exit {status}")
        raw = read_regular(result, MAX_OUTPUT, "output", owner=who.pw_uid)
    finally:
        candidate_runs([PYTHON, "-I", "-c", CLEANER, str(out_dir), str(scratch)])
        shutil.rmtree(base, ignore_errors=True)
    try:
        got = json.loads(raw)
        want = json.loads((PRIVATE / "truth" / case.name).read_bytes())
        passed = assessor.assess(got, want)
        if type(passed) is not bool:
            raise HarnessError("assessor must return a boolean")
        if not passed:
            explain = getattr(assessor, "explain", None)
            raise Failure(str(explain(got, want)) if explain else "result differs from the expected answer")
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError) as exc:
        raise Failure(f"invalid result ({type(exc).__name__})") from None


def main():
    cases = sorted((PRIVATE / "input").glob("*.json"))
    if not cases:
        raise HarnessError("verifier has no fixtures")
    who = prepare()
    before = log_snapshot()
    try:
        try:
            code = read_regular(SOLVE, MAX_CODE, "solve.py")
        except Failure as exc:
            gates = {case.stem: {"passed": False, "reason": f"unusable solve.py: {exc}"} for case in cases}
        else:
            gates = {}
            for case in cases:
                try:
                    run_case(code, case, who)
                    gates[case.stem] = {"passed": True}
                except Failure as exc:
                    gates[case.stem] = {"passed": False, "reason": str(exc)}
    finally:
        purge(who.pw_uid)
        scrub_logs(before)
    return {"passed": all(g["passed"] for g in gates.values()), "gates": gates}


if __name__ == "__main__":
    try:
        report = main()
    except HarnessError as exc:
        print(f"harness error: {exc}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(report))
