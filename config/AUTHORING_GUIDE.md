# Task authoring guide

This folder is one task package under construction. Work only inside it. Do not build container images or run the packaged
task here; make `dev/validate.py` pass instead (contract below). The specification of the task is `dev/SPEC.md`.

## Originality
The problem must be original. Earlier tasks and published material may show what kind of problem is worth posing; never copy
their questions, data, cases, verifiers, solvers or wording, and never reuse a scenario with changed values.

## Who writes what
- `instruction.md` is written by the task author, not in a working session. Leave the placeholder as it is. Do not create,
  edit or delete it.
- Write `dev/INSTRUCTION_FACTS.md` instead: a short bullet list of the facts instruction.md must state (input paths, the output
  path and exact format, units, tolerances, judging rules, every limit the verifier enforces). One fact per bullet. No prose,
  no draft wording.
- In a revision, put proposed instruction changes as notes in `dev/INSTRUCTION_NOTES.md`, and update `dev/INSTRUCTION_FACTS.md`.
- Leave `task.toml` `author_name`, `author_email`, `[[task.authors]]` and `task_id` empty: the author fills them.
- Do not write prose documentation for the solver's image (no README, contract, rules or constraint files). Every requirement
  belongs in instruction.md. Real upstream documentation that ships with real data is fine.

## Tools on this machine
- Python 3.12 with numpy and scipy: `~/.local/bin/uv run --python 3.12 --with numpy --with scipy python x.py`
  (add `--with pandas` etc. as needed; `uv` is also on PATH). There is no Docker here.
- Internet access for research and downloads. A local test server of yours must listen on 127.0.0.1 with a port from 20000 to
  29999. 8 CPUs, 30 GB RAM.
- `dev/validate.py` is run again after you finish, WITHOUT network, with Python 3.12 (numpy, scipy, pandas), on a copy of the
  folder: it must not download anything or need `uv`.
- Supplied datasets, when the prompt names any, are read only.

## Task package layout (Harbor format)
The template files are already in this folder. Read every one of them first, then adapt them in place.
```
instruction.md            the placeholder; the task author writes the assignment the solver sees
task.toml                 keep [verifier] environment_mode="separate", artifacts=["/app/output/solve.py"],
                          [agent] user="taskagent", timeout_sec 7200, cpus 1, memory_mb 1024-2048,
                          network_mode="allowlist" in [environment], [agent] AND [verifier] (one setting per phase);
                          [environment] allowed_hosts keeps the template's build-host line with its `# local-run shim` mark
                          (the packaged task ships `[]`); [agent]/[verifier] stay empty; agent + verifier timeout_sec <= 14400
environment/Dockerfile    solver image: curl and xz-utils, a python venv at /opt/task-python with pinned numpy/scipy
                          (+ what the task needs), data copied to /app/data
environment/data/...      public inputs and one public example (format only); real upstream docs only if they ship with the data
solution/solve.sh, solve.py   reference; solve.sh copies solve.py to /app/output/solve.py
tests/Dockerfile, test.sh, test_outputs.py, verify.py, assessor.py, task-drop.c, private/input/*.json, private/truth/*.json
dev/                      never copied into any image: INSTRUCTION_FACTS.md, alt.py (independent second solver), wrong.py
                          (plausible wrong approach), shortcut.py (low-effort bypass), validate.py, NOTES.md (sources, licences per
                          file, design), CHANGES.md; generate.py (seeded) only when synthetic data is unavoidable
```
Keep as they are unless the task truly needs otherwise: `tests/test.sh`, `tests/task-drop.c`, the runner in `tests/verify.py`
and the image layout in `tests/Dockerfile` (base images pinned by digest: never change a FROM line to a bare tag). The runner works
from any directory and as any user: it never uses a fixed tests path, and it starts each hidden case through the setuid helper
under the unprivileged `candidate` account, which cannot read `private/`, write the logs or signal the verifier. Per case it runs
`/usr/local/bin/python solve.py INPUT.json OUTPUT.json` in a fresh working directory, 120 s per case; the OUTPUT file name is
different for every case, so a solver must write to the path it is given. The output must be a regular file created by the program
(no symlink), at most 8,000,000 bytes; solve.py at most 2,000,000 bytes; TMPDIR is a per-case scratch directory. Every one of these
limits, and every other condition `assessor.py` can reject (exact key sets, types, ranges), is a fact for dev/INSTRUCTION_FACTS.md.
`assessor.py` must provide `assess(got, expected) -> bool` and `explain(got, expected) -> str`; `explain` names the check that failed
for the verifier log and must never reveal expected values. Do not write `/tests`, `/verify` or `/runner` paths anywhere in tests/;
use `Path(__file__)` and `dirname "$0"`. Also keep the "local-run shim" block at the end of `environment/Dockerfile`, between
`# === BEGIN local-run shim` and `# === END local-run shim ===`, exactly as it is: it is needed for local runs and is removed when
the task is packaged. Never put a shim outside the markers. `[agent] user = "taskagent"` is a real setting, not a shim.
`tests/test_outputs.py` must list your hidden case names. `tests/Dockerfile` must install whatever `assessor.py` and a submitted solve.py
may import. Reward is binary: every hidden case must pass.

## dev/validate.py contract (checked exactly)
`python dev/validate.py --json`, run from the task folder, must run reference (solution/solve.py), dev/alt.py, dev/wrong.py and
dev/shortcut.py on every hidden case through the same `assess()` the verifier uses, and print as its LAST stdout line one JSON object:
`{"cases": ["case_a", ...], "results": {"reference": {"case_a": true, ...}, "alternative": {...}, "wrong": {...}, "shortcut": {...}}}`
(true = that solver passes that case). Required: reference and alternative pass every case; wrong and shortcut each fail at least one
case. Extra rows (for example "previous_reference") are allowed.

## Data
- Use real published data from the approach's sources, downloaded from the source, with a redistribution-friendly licence (no NC
  terms). Record every file's source URL, licence and licence URL in dev/NOTES.md.
- Synthetic data only when real data is impossible: the specification must say why. Then keep the generator, its parameters and
  its seeds in dev/.

## Design bar
- Hard but fair for a strong practitioner: it takes real insight, and nothing is a trick or an undiscoverable convention.
- The facts list states exact output names, format, units and tolerances. Never name the method, algorithm, model family or the fault
  to look for. No "ground rules", nothing about internet or cheating.
- Everything needed must be discoverable in the supplied data and documents, stated as ordinary facts and spread across them, not flagged.
- Difficulty comes from the problem (interacting mechanisms, competing explanations that hidden cases separate, real-data messiness that
  matters), never from hidden rules, giant inputs or tight timing.
- Ground truth by a method different from the reference (exact enumeration, a simulator, a high-resolution integrator, held-out real data).
- Hidden cases generalise (different seeds, sizes, conditions) so memorising the public case fails.
- Deterministic, CPU only, 1 CPU, at most 2 GiB, each hidden case solvable well under 120 s by the reference.

## Subject areas to avoid entirely
Life science, biology, medicine, patients, pathogens, cell culture, assays, enzymes, fermentation, pharma, water or membrane filtration,
dairy, chemistry process, toxins, lab protocols; weapons, explosives, exploits, malware, jailbreaks, surveillance of people.

## Data sourcing rule (mandatory, applies to every task and every revision)
When an approach was derived from a reference task, paper or dataset, source the task's data in this order and
record which step was used, with links, in dev/NOTES.md and in the Environment source draft (how to record it is at the end of
this section):

1. **Real resource from the internet first.** Search for real data or a real artefact that fits the problem and whose
   own licence page allows commercial redistribution (CC0, CC BY, CC BY-SA, ODbL, PDDL, MIT, Apache-2.0, BSD,
   public domain, U.S. Government work). Check the licence per file on the source's own page, not the hosting repo.
   Never use NC, research-only, registration-locked or unlicensed data. Remove personal or confidential data.
2. **Otherwise capture it from a real system.** If no suitable licensed data exists but the behaviour can be
   produced by real open-source software, run that software and record what it actually does. Examples: an etcd
   fault drill for catalogue recovery; a real HTTP cache (Varnish or Apache Traffic Server) in front of our own origin.
   The system's own logs and records are the evidence, and its observed behaviour is the ground truth, cross-checked
   against an independent model.
3. **Only then generate synthetic data**, modelled on the reference material. Reference data that cannot be shipped
   (unclear licence, private, someone else's benchmark) may be used ONLY to learn shapes and distributions, such as
   which fields, combinations and frequencies are realistic. Never ship it, copy its questions or answers, or
   re-derive its answers. Keep the generator, parameters and seeds in the package, and justify in Environment
   source why steps 1 and 2 were not possible.

In all cases the problem must be original. Reference tasks supply the kind of problem, never its rules, cases, data,
verifier or wording.

**How to record it (this record is checked; a package without it, or with synthetic data and no justification, is sent back).**
In `dev/NOTES.md` write a section `## Data sourcing` containing:
- the line `Data sourcing step: 1`, `2` or `3` (the step the shipped data comes from; if real data carries a seeded layer, give
  the step of the real data and say which parts are seeded);
- for every shipped data file: source URL, licence, and the URL of the licence statement on the source's own page;
- for step 2: the software and version you ran and how its own records became the evidence;
- for step 3: a paragraph starting `Why not steps 1 and 2:` (what you searched, why no licensed real data or real system fits),
  and the generator with its parameters and seeds in `dev/` (for example `dev/generate.py`).
