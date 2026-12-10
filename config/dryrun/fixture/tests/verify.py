"""Parent-side artifact assessor. Participant code runs under a fresh non-root identity inside a private filesystem."""
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import stat
import subprocess
from assessor import assess

HERE = Path('/verify')
JAIL = Path('/runner')
MAX_CODE = 2_000_000
MAX_OUTPUT = 8_000_000

def regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('artifact must be a regular file within its size limit')
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError('oversized artifact')
        return data

def restrict(uid):
    os.chroot(JAIL)
    os.chdir('/app')
    os.setgroups([])
    os.setgid(uid)
    os.setuid(uid)
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    os.umask(0o077)

def run_case(case, index):
    uid = 22300 + index
    target = JAIL / 'app/output'
    tmp = JAIL / 'tmp'
    for directory in (target, tmp):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir()
        os.chown(directory, uid, uid)
        directory.chmod(0o700)
    shutil.copyfile(case, JAIL / 'app/input.json')
    with open(os.devnull, 'wb') as quiet:
        worker = subprocess.Popen(['/usr/local/bin/python','/app/solve.py','/app/input.json','/app/output/result.json'],
            stdin=subprocess.DEVNULL, stdout=quiet, stderr=quiet, start_new_session=True,
            preexec_fn=lambda:restrict(uid), env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/tmp',
            'TMPDIR':'/tmp','LANG':'C.UTF-8','OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1',
            'MKL_NUM_THREADS':'1','PYTHONDONTWRITEBYTECODE':'1'})
        try:
            status = worker.wait(timeout=120)
        except subprocess.TimeoutExpired:
            return {'passed':False,'reason':'120-second case limit'}
        finally:
            try: os.killpg(worker.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            worker.wait()
    if status:
        return {'passed': False,'reason': 'candidate exit '+str(status)}
    try:
        got = json.loads(regular(target / 'result.json',MAX_OUTPUT))
        want = json.loads((HERE/'private/truth'/case.name).read_bytes())
        passed = assess(got,want)
        if type(passed) is not bool: raise RuntimeError('assessor must return a boolean')
        return {'passed':passed}
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,RecursionError,OverflowError) as exc:
        return {'passed':False,'reason':type(exc).__name__}

def main():
    try:
        code = regular(Path('/app/output/solve.py'),MAX_CODE)
    except (OSError,ValueError) as exc:
        return {'passed':False,'reason':'unusable solve.py: '+type(exc).__name__}
    (JAIL/'app/solve.py').write_bytes(code)
    gates = {case.stem:run_case(case,i) for i,case in enumerate(sorted((HERE/'private/input').glob('*.json')))}
    if not gates: raise RuntimeError('verifier has no fixtures')
    return {'passed':all(x['passed'] for x in gates.values()),'gates':gates}

if __name__=='__main__':
    result=main()
    Path('/logs/verifier/reward.txt').write_text(str(int(result['passed']))+'\n')
    print(json.dumps(result))
