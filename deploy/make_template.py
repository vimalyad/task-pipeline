"""Builds the pipeline-owned, scrubbed template at ~/pipeline/config/template from the receipts task (read only).
G30: no other expert's author, email or task_id. G33: curl and xz-utils. G34: allowlist in all three phases, build hosts in
task.toml. K1: instruction.md is the placeholder. K2: the local-run shims sit between BEGIN/END markers."""
import re
import shutil
import sys
from pathlib import Path

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
if dst.exists():
    shutil.rmtree(dst)
shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "jobs", ".rv*"))

(dst / "instruction.md").write_text("""# instruction.md

To be written by the author (a human). Agents must not write or edit this file.
The facts it has to state are in dev/INSTRUCTION_FACTS.md.
""")

t = (dst / "task.toml").read_text()
t = re.sub(r'(?m)^(\s*name\s*=\s*)"Dibyo Chakraborty"', r'\1""', t)
t = re.sub(r'(?m)^(\s*email\s*=\s*)"[^"]*@expert\.micro1\.ai"', r'\1""', t)
t = re.sub(r'(?m)^author_name\s*=.*$', 'author_name = ""      # human input (filled from the family author fields when packaging)', t)
t = re.sub(r'(?m)^author_email\s*=.*$', 'author_email = ""     # human input', t)
t = re.sub(r'(?m)^task_id\s*=.*$', 'task_id = ""          # human input: the number in the Realm task URL; never invent one', t)
t = re.sub(r'(?m)^expert_time_estimate_hours\s*=.*$', 'expert_time_estimate_hours = 0.0   # set a real estimate (the agent timeout must be consistent)', t)
t = t.replace('[verifier]\ntimeout_sec = 3600.0\nenvironment_mode = "separate"\n',
              '[verifier]\ntimeout_sec = 3600.0\nenvironment_mode = "separate"\nnetwork_mode = "allowlist"\nallowed_hosts = []\n')
t = t.replace('[agent]\nuser = "taskagent"\ntimeout_sec = 7200.0\n',
              '[agent]\nuser = "taskagent"\ntimeout_sec = 7200.0\nnetwork_mode = "allowlist"\nallowed_hosts = []\n')
t = t.replace('network_mode = "allowlist"\nallowed_hosts = []\nmcp_servers = []',
              'network_mode = "allowlist"\n# hosts the image build needs (apt and pip); a build host is not opened for the agent phase\n'
              'allowed_hosts = ["archive.ubuntu.com", "security.ubuntu.com", "pypi.org", "files.pythonhosted.org"]\nmcp_servers = []')
assert "Dibyo" not in t and "11525" not in t and "expert.micro1.ai" not in t, "identity left in template"
assert t.count('network_mode = "allowlist"') == 3, t
(dst / "task.toml").write_text(t)

d = (dst / "environment" / "Dockerfile").read_text()
d = d.replace("ca-certificates curl git", "ca-certificates curl xz-utils git")
lines = d.splitlines()
i = next(k for k, l in enumerate(lines) if l.startswith("# local-run shim"))
block = lines[i:]
d = "\n".join(lines[:i] + ["# === BEGIN local-run shim (Daytona pre-screen only; the pipeline strips this block when packaging) ==="]
              + block + ["# === END local-run shim ==="]) + "\n"
assert "xz-utils" in d
(dst / "environment" / "Dockerfile").write_text(d)
(dst / "dev").mkdir(exist_ok=True)
(dst / "dev" / "INSTRUCTION_FACTS.md").write_text("- (example) one fact the human-written instruction.md must state, per bullet\n")
print("template written to", dst)
