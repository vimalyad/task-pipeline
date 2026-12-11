# Adding a platform

This is the step-by-step guide for bringing a new platform (or a new task kind on a platform we already use) into the
pipeline. It follows sections 4 and 5 of the platform plan (`PIPELINE_PLAN.md` in the Helix context folder,
`~/helix-context/`). Everything it names exists in this repo today, in `worker/pipeline_worker/platforms/`,
`profiles/` and `bin/`.

Changes reach the pipeline the usual way (`CONTRIBUTING.md`): a worktree in `/home/coder/pipeline-wt/<name>`, a pull
request, a merge, then `bin/deploy`. The commands below run from your worktree. The live release at
`/home/coder/pipeline` is read-only.

A platform needs two things:

- a **profile**: one folder, `profiles/<platform>-<kind>/`, with a `profile.toml` that describes the platform and the
  task kind as data;
- a **connector**: a class that talks to the platform. It declares what it can do, and anything it can't do becomes a
  job for a person (a *desk item*).

Sometimes it also needs a **kind** (the `Kind` protocol in `contracts.py`), when the task format is new. Most kinds
already exist as `rv` realms, so look there first (step 2).

**Where things stand.** Profiles, connectors and the conformance kit are contracts with tests. The SWE Multimodal
build reads its profile, but no workflow is driven by `mode` yet; that arrives with the generic workflow (plan
Step 5). Until then, `mode` documents intent, and a "dry run" means running the profile against `FakeConnector`, as
`worker/tests/test_fake_connector.py` does.

## The rules that apply on every platform

Read these first. They come from plan sections 4.2 and 6, and the code enforces most of them.

1. **A missing capability is a desk item, never a crash.** The core never calls a connector method directly. It goes
   through `call()` in `contracts.py`, which turns a missing capability into `DeskItem("capability:<name>", ...)`. A new
   platform therefore works by hand on day one.
2. **Human-only fields stay human.** Some files and fields must be written by a person: `instruction.md`, reasoning
   answers, rollout analyses, review replies, and whatever the platform's rules add. List them in `[human] only`. Set
   `ai_drafts = false` whenever the platform wants human-written text. For those fields, the pipeline provides facts
   and evidence, never prose. Today the running pipeline guards `instruction.md` this way. The generic workflow will
   guard every `[human] only` pattern (`Profile.is_protected()`).
3. **Acting under someone's platform account needs their approval, call by call.** If the pipeline uses a person's
   login, every platform write is `approve` (the pipeline acts only after that person okays that exact call) or
   `human` (only the person does it). The writes are `upload`, `run_eval`, `author`, `submit`, `claim`, `dispute` and
   `message_agent` (`PLATFORM_WRITES` in `conformance.py`). Disputing a check and messaging the platform's own agent
   always stay `human`. `unguarded_writes(profile.actions)` must return `[]` for such a profile, and the tests check
   this for every `helix-*` profile.
4. **Study drafts live outside the task.** The pipeline may write first versions of the human-only texts so the person
   can understand the task. These *study drafts* go in `[human] study_dir`. That path must contain `{task}` and be
   absolute or start with `~/`, so it can never be inside a task folder (`Profile.study_path()`). Each draft is
   labelled with `study_label` ("Study draft, not for submission"). It is never uploaded and never copied into the task.
5. **No secrets in the repo.** Never commit or print tokens, cookies, `~/.config/*` or `~/.rv`. Recordings refuse
   anything that looks like a key (step 5).
6. **Spending money is a decision.** Evaluations, probes, LLM judges and cloud sandboxes cost money. Dry runs use the
   fake connector and cost nothing.

## Step 1. Collect the platform's docs into a context folder

Do this before writing any code. Use `~/helix-context/` as the model:

| Path | What goes in it |
|---|---|
| `<PLATFORM>_CONTEXT.md` | your summary: what the platform wants, the task format, the lifecycle, the human-only rules, the CLI or API, checks, evaluation, limits, money, open questions |
| `pages/` | the text of every docs page you read |
| `data/` | the raw JSON the pages loaded (pipeline lists, contracts, review forms, check names) |
| `template/` | the platform's official task template |
| `golden/` | accepted example tasks (these become positive fixtures in step 7) |
| `docs/` | any docs copies the platform hands out |
| `raw/` | untouched downloads |

Rules while collecting:

- **Read only.** Never claim, start, upload, submit, dispute or send anything while scraping.
- Write down the date, and whose account you were signed in as.
- Save no cookies or tokens into the folder.
- Note anything that looks like a recent change. Platforms change their rules without notice, so keep the dated copy
  you started from.

Answer these questions in the summary. Each one becomes a profile field:

- Which **task kinds** (the platform's "pipelines" or "projects") exist, and which can we open?
- What does a task folder contain, and which files does the platform manage itself?
- What must a **person** write or do? What may a model write, and only where?
- Which **checks** run, which block, and which probes or reviews come after them?
- How is a task **evaluated**: which model classes, how many attempts, and what pass rule?
- What are the **limits**: claims, hours, budgets?
- Is there a **CLI or API** with machine-readable output (Helix: `--output json`)? Which commands only read?

## Step 2. Find the matching rv realm

`rv` (micro1's realm-verifier, installed on evals-task as a uv tool) has 16 realms. Each has a template, checks and
often probes. Reusing a realm saves rebuilding all of that.

- **List them.** `profiles/_rv_baseline.json` has every realm with every file of its template. The installed modules
  are in `~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/rv/realms/`.
- **Read a realm without running rv:**
  - `__init__.py`: `task_files` (the authored files), `backend_id` (the task-name prefix and
    `metadata.environment_id`), and `seaworthy_pipeline`;
  - `template/`: the task as the author starts it, often with an `AGENTS.md` that states the realm's rules;
  - `checks.py`, `checks/` or `seaworthy_checks/`: the checks and their thresholds;
  - `pipeline.py` (seaworthy realms only): the stages, which checks are advisory (`ADVISORY`), the pinned harness
    files (`PINNED_HARNESS`), and the probes.
  You don't need `rv init`. The template folder is the same thing, and `rv init` may try to check for an upgrade.
- **Judge the match by evidence, strongest first:**
  1. the platform's task names or `environment_id` equal the realm's `backend_id`;
  2. the same file set as the realm's template;
  3. the platform's check names match the realm's check ids;
  4. the names are similar. This is weak; mark it `# GUESS:`.
- **Two kinds of realm.** In a *seaworthy* realm (`seaworthy_pipeline` is set, like swemultimodal and cyberswe),
  checks run in stages: pick them with `rv check --stage <stage>`. A blocking failure in one stage skips every later
  stage. Probes run as `rv check --stage probes`, and `rv probe` refuses such a realm. In a classic realm, `rv check`
  runs static rules and checks, and `rv probe` runs the four default probes.
- **Running rv.** Its global mode on evals-task is `openrouter`, so any judge or probe run needs an explicit
  `--llm-backend`. Never run `rv update`, `rv upgrade`, `rv auth` or
  `rv submit` for this work.
- **No realm fits?** The schema still needs `[checks] rv_realm`. Name the closest realm,
  mark it `# GUESS:`, and plan a hand-written kind. If that happens for real, making `rv_realm` optional is a small,
  backwards-compatible schema change.

## Step 3. Write the profile

Copy the closest existing profile and edit it. `profiles/helix-swe-multimodal/` is a full, in-use example. The six
`helix-*` drafts show a profile built from an rv realm before we could see the platform.

Then validate it:

```bash
cd /home/coder/pipeline-wt/<name>/worker
UV_PROJECT_ENVIRONMENT=/home/coder/pipeline/worker/.venv ~/.local/bin/uv run --no-sync \
  python -c "from pipeline_worker.platforms import load_profile; print(load_profile('<id>').sha256)"
```

`load_profile()` raises `ProfileError` with every problem at once (`.problems` is the list). It returns a `Profile`
with a `sha256` over every file in the folder. A family pins that hash when it starts, so any edit makes a new version.
That includes `SOURCES.md`.

### Field reference

This covers everything `profile.py`'s `validate()` checks. Other sections and keys are free-form data: they are loaded
into `Profile.data` and not checked. The existing profiles use free-form sections like `[template]`, `[source]`,
`[oracle]`, `[review]`, `[instruction]`, `[tests]` and `[limits]`.

**`[profile]`**

| Key | Rule | Meaning |
|---|---|---|
| `schema_version` | must be `1` | the schema this file follows |
| `id` | equals the folder name; `[a-z0-9][a-z0-9-]*` | `<platform>-<kind>`, e.g. `helix-cyber-swe` |
| `platform` | non-empty string | where tasks are submitted: `realm`, `helix`, ... |
| `kind` | non-empty string | the task kind; usually the rv realm's name |
| `connector` | non-empty string | which connector talks to the platform |
| `mode` | `off`, `dryrun`, `assist` or `auto` | see step 8. New profiles start at `off`. |
| `project` (free-form) | | the platform's own name for the task kind |

**`[build]`**

| Key | Rule | Meaning |
|---|---|---|
| `authoring` | `rv-opencode`, `helix-author` or `plain` | how task files get edited: rv's opencode sessions, recorded `helix task author` sessions, or plain edits |
| `required_files` | non-empty list of relative paths (no leading `/`, no `..`) | files or folders every task must have |
| `managed_files` (free-form) | | platform-owned files that are never edited |

**`[checks]`**

| Key | Rule | Meaning |
|---|---|---|
| `rv_realm` | non-empty string | the rv realm whose checks we reuse |
| `blocking_probes` | list of strings (may be empty) | probes whose failure stops the task |
| `[checks.rv]` (free-form) | | the realm's check ids, as `rv check --json` reports them |

**`[evaluate.models]`**: one entry per model key, each `{ harness = "...", model = "..." }`, both strings. There must
be at least one. Stages refer to these keys.

**`[[evaluate.stages]]`**: one table per stage, in run order. There must be at least one.

| Key | Rule | Meaning |
|---|---|---|
| `name` | lower-case identifier `[a-z][a-z0-9_]*`, unique | used in rules as `name.field` |
| `models` | non-empty list of `[evaluate.models]` keys | who runs in this stage |
| `attempts` | integer ≥ 1 | attempts per model |
| `stop_when_passes_exceed` | optional, integer from 0 to `attempts` | stop early once passes exceed this |
| `variant` | optional string | run a changed copy of the task, e.g. `strip_media` |
| `group` | optional string | stages in one group run in parallel |
| `run_if` | optional expression over **earlier** stages | skip the stage unless this holds (`Profile.should_run()`) |

**`[decide]`**

| Key | Rule | Meaning |
|---|---|---|
| `tiers` | list of distinct names | every result a ladder can get |
| `target` | one of `tiers` | the result we aim for |
| `rules` | list of `{ when = "...", tier = "...", requires = [...] }` | tried top to bottom; the first `when` that holds gives the tier (`Profile.decide()`) |

Expressions (`tiers.py`) allow only `stage.field`, integers, `true`/`false`, `+ -`, comparisons, `and or not` and
brackets. The fields are `attempts`, `passes`, `fails`, `unscored`, `blocked`, `cancelled`, `errors_replaced` and
`errors`. They are parsed without `eval`. A stage that never ran makes the decision "undecided" (`None`).
`requires` names the stages that must have run before the rule is even read.

**`[human]`**

| Key | Rule | Meaning |
|---|---|---|
| `only` | list of file or field patterns (`fnmatch`) | human-only items, e.g. `instruction.md`, `metadata.reasoning.*` |
| `ai_drafts` | `true` or `false` (required) | may the pipeline write a labelled draft of a human-only item? `false` for Helix. |
| `study_drafts` | optional `true`/`false` | keep study drafts outside the task (rule 4) |
| `study_dir` | must contain `{task}` and be absolute or `~/`-based; required when `study_drafts` is true | where study drafts go |
| `submit_requires` | optional list of strings | human-only items the person must confirm before submit |
| `[human.actions]` | keys are capability names; values `auto`, `approve` or `human` | who does each platform action. A capability not listed is `auto`. |

**`[media]`**: `captured_by` is `human` (the default) or `pipeline`. Only profiles with media need this section.

### Marking what you don't know

If a value is a guess, put `# GUESS: <why>` on it or just above it. Add a `SOURCES.md` beside `profile.toml` with:

- a table of where each known value came from (a file path, a page, a data file);
- the list of guesses;
- a section `## Unknown until ...` listing what you will only learn with access.

`worker/tests/test_draft_profiles.py` checks this for the Helix drafts: `mode = "off"`, at least five `# GUESS:`
marks, a `SOURCES.md` that cites `rv/realms/<realm>/`, and an "Unknown until" section.

## Step 4. Write the connector, starting with no capabilities

Connectors live beside the contracts, in `worker/pipeline_worker/platforms/<platform>.py` (`helix.py` is a CLI
connector), and `platforms/__init__.py` exports them. Start with the smallest connector that can exist:

```python
from pipeline_worker.platforms import Capability


class AcmeConnector:
    platform = "acme"

    def capabilities(self) -> frozenset[Capability]:
        return frozenset()
```

It already conforms. Every action through `call()` returns a desk item that tells a person what to do by hand:

```python
from pipeline_worker.platforms import call, load_profile

profile = load_profile("acme-widgets")
out = call(AcmeConnector(), "upload", task_dir, actions=profile.actions)
out.done        # False
out.desk_item   # DeskItem(kind="capability:upload", file_or_field=str(task_dir), evidence="... do it by hand")
```

Then add one capability at a time: declare it in `capabilities()` and add a method with the documented signature.
`conformance.SIGNATURES` and `conformance.RETURNS` hold these, matching the comments in `contracts.py`:

| Capability | Method | Returns |
|---|---|---|
| `checks` | `checks(task_ref)` | `list[CheckResult]` |
| `eval_results` | `eval_results(task_ref)` | `list[EvalResult]` |
| `feedback` | `feedback(task_ref)` | `list[ReviewPoint]` |
| `list_ideas` | `list_ideas(limit)` | `list[dict]` |
| `download` | `download(task_ref, dest)` | `Path` of the task folder |
| `upload` | `upload(task_dir)` | `dict` |
| `run_eval` | `run_eval(task_ref, stage)` | `str` (a run id) |
| `author` | `author(task_dir, prompt)` | `dict` (a recorded edit session) |
| `claim` | `claim(idea_ref)` | `dict` |
| `submit` | `submit(task_ref)` | `dict` |
| `dispute` | `dispute(task_ref, check, reason)` | `dict` |
| `message_agent` | `message_agent(task_ref, text)` | `dict` |

Advice:

- **Reads first:** `checks`, `eval_results`, `feedback`, `list_ideas`, then `download`. Writes come later, and on
  someone's account they are always `approve` or `human` (rule 3).
- **Return the normalised types** from `results.py`, never the platform's format. Map the platform's states onto
  `CheckResult.status` (`passed`, `failed`, `blocked`, `skipped`, `error`) and `blocking`. Fill `EvalResult` counts
  so that passes + fails + blocked never exceeds attempts. Mark each `ReviewPoint` with `who_can_act` (`agent` or
  `human`).
- **Give a CLI connector one runner seam**, `runner=subprocess.run`. Call it as
  `runner(argv, capture_output=True, text=True, check=False)` with a list of arguments (no shell), and ask for
  machine output (`--output json`). Tests swap in `ReplayRunner` (step 5).
- **Don't hide failures.** A declared capability that fails should raise. `call()` lets the exception through, and
  only a missing capability or a person-only action becomes a desk item.
- **Never call a connector method directly** from pipeline code. Always use
  `call(connector, capability, *args, actions=profile.actions, approved=...)`, and pass `approved=True` only after a
  person okayed that exact call.

## Step 5. Record fixtures from read-only calls

A fixture is one real read-only call: what the platform returned, and what the connector must make of it. Fixtures let
the connector be tested forever without touching the platform.

- Record only `list_ideas`, `checks`, `eval_results` and `feedback` (`conformance.READ_ONLY`). `save_recording()` and
  `load_recordings()` refuse anything else.
- Never record a write, not even "just once". If you need a write's response format, take it from the docs and test it
  with a hand-written fake runner.

How to record one:

1. Run the read-only command once, by hand, on a task you may read. Example:
   `helix task checks list --output json` in the task folder.
2. Read the output. Remove personal data you don't need. Tokens must not be there. `save_recording()` refuses strings
   shaped like API keys, JWTs, bearer tokens, GitHub/Slack/AWS keys and private keys, and it names the kind of secret,
   never the value.
3. Save it with what the connector made of it:

   ```python
   from pipeline_worker.platforms import Capability
   from pipeline_worker.platforms.conformance import Recording, ReplayRunner, save_recording

   raw = Path("checks.json").read_text()                       # the CLI's stdout, as it was
   argv = ["helix", "task", "checks", "list", "--output", "json"]
   draft = Recording("draft", Capability.CHECKS, ("task-1",), raw, expect=None, command=tuple(argv))
   produced = HelixConnector(runner=ReplayRunner([draft])).checks("task-1")
   save_recording(FIXTURES / "helix", "checks-task-1", "checks", ["task-1"], raw, produced, command=argv,
                  note="<task>, <date>, <run id>")
   ```

4. **Review `expect`** against the platform's own page before committing. A recording pins whatever it holds,
   mistakes included.
5. Commit it under `worker/tests/fixtures/connectors/<platform>/`.

The file format is plain JSON: `capability`, `args`, `kwargs`, `raw`, `expect`, `command`, `returncode` and `note`.
`worker/tests/fixtures/connectors/examplecli/` shows it. `ReplayRunner` answers only commands whose argv matches a
recording exactly, and raises `UnrecordedCall` for anything else. So a test can never reach the real CLI.

## Step 6. Run the conformance tests

Give the connector a test module that calls the kit. Here is the whole of it for a CLI connector:

```python
from pathlib import Path

from pipeline_worker.platforms import load_profile
from pipeline_worker.platforms.conformance import ReplayRunner, assert_conformance, load_recordings

FIXTURES = Path(__file__).parent / "fixtures" / "connectors" / "acme"


def test_acme_connector_conforms():
    recs = load_recordings(FIXTURES)
    assert_conformance(AcmeConnector(runner=ReplayRunner(recs)),
                       actions=load_profile("acme-widgets").actions,
                       recordings=recs, replay=lambda rec: AcmeConnector(runner=ReplayRunner([rec])),
                       require_recordings=True)
```

`assert_conformance()` fails with every problem `conformance_report()` finds:

| Check | What it means |
|---|---|
| shape | `conformance_problems()`: `platform` is set, `capabilities()` returns a frozenset of `Capability`, each declared capability has a method |
| signatures | each declared method accepts its documented arguments |
| missing capabilities | each undeclared capability becomes a `capability:<name>` desk item, even when "approved" |
| gating | for each declared capability, `human` mode gives an `action:` desk item (even with `approved=True`), and `approve` mode without approval gives an `approve:` desk item; with `actions=`, every action the profile marks `human` or `approve` is tried as the profile would run it |
| results (`exercise=`) | listed calls return the documented type, built from the normalised classes |
| replay (`recordings=`, `replay=`) | every recording replays to its recorded `expect` |
| coverage (`require_recordings=True`) | every declared read-only capability has at least one recording |

The gating checks never reach your connector. They run against a stand-in that has your connector's capabilities, and
whose every method refuses to run. Only `exercise=` and `replay=` call real methods. List in `exercise=` only calls
that are safe in a test, such as calls to a fake or to a connector wired to recordings.

Run everything:

```bash
cd /home/coder/pipeline-wt/<name>/worker
UV_PROJECT_ENVIRONMENT=/home/coder/pipeline/worker/.venv ~/.local/bin/uv run --no-sync --with pytest python -m pytest tests -q
```

`worker/tests/test_conformance.py` applies the kit to:

- `FakeConnector` under every profile;
- `HelixConnector` under every profile whose `connector` is `helix`, the drafts included. It replays the answers in
  `worker/tests/fixtures/connectors/helix/` and checks the return types of `download`, `upload` and `author` against a
  scripted runner. Those answers are hand-written in the shapes the connector parses, so replace them with real
  read-only recordings when the connector's commands change;
- every connector `platforms/__init__.py` exports, built with no arguments: the shape and gating checks under each
  profile that names it. A new connector gets these checks as soon as it is exported, so its constructor must not
  reach the platform;
- a small CLI-style connector (`ExampleCliConnector`).

Read it when you write your own.

## Step 7. Use golden tasks as positive fixtures

Accepted tasks are the best test we have. The platform already said yes to them, so our checks must say yes too.

- Copy each golden task into its own new folder. Check that it unpacks safely: no absolute paths, no `..`, no links.
  Keep large or licensed repos out of git, and keep them in the context folder or on the workspace instead.
- Run each deterministic stage on its own, so that one failure doesn't hide the rest. Example:
  `rv check <task> --json --stage metadata`, then `files`, `structure` and so on, up to `dynamic`.
- Every failure on a golden task is one of two things:
  - **our bug**: fix it;
  - **rv lagging the platform's template**: write a waiver with the reason and the check id (for example, a
    platform that ships repos without `.git` fails rv's commit-count check on every accepted task).
  Never drop a check quietly.
- The dynamic stage (build, then grade at base and at gold) must pass. It runs locally on Docker and costs nothing.
- Judges and probes call models. Run them only when you mean to spend, and always with an explicit `--llm-backend`.
- Turn the results into tests:
  - the kind's `check()` gives no blocking failure on any golden task (skip when the goldens are absent);
  - the profile's `decide()` agrees with the platform's verdict, wherever we know it.

## Step 8. Dry run, then assist on one task, then automate

Promote a profile one mode at a time. Each change of `mode` is a profile edit, so it gets a new hash.

1. **`off`.** The profile exists, loads and is tested. Nothing runs it. All six `helix-*` drafts are here.
2. **`dryrun`.** Run the profile against `FakeConnector`. Script its checks, evaluation results and feedback, then
   check that `decide()` gives the tier you expect for each outcome. Check too that every human item and every missing
   capability lands on the desk. `test_full_fake_round_trip` in `test_fake_connector.py` is the pattern. Costs nothing.
3. **`assist` on one task.** Use the real connector with its read capabilities. Writes stay `approve`, so a person okays
   each one, and every human-only item goes to that person. Measure the human minutes and the wall time. Compare our
   pre-screen with the platform's verdict. Fix the profile's guesses as real values arrive, and delete their
   `# GUESS:` marks.
4. **Automate one capability at a time.** Move one desk item into the connector, with recordings and a passing
   conformance test, and then run assist again. Only on a platform where the pipeline uses the user's own account,
   and only after several clean assisted runs, may a write move from `approve` to `auto`. On someone else's account,
   writes stay `approve` for good, and `dispute` and `message_agent` stay `human`.

## Keeping up: drift

Platforms change without notice, and so does rv.

- **rv drift:** `bin/rv_drift.py` compares the installed rv with `profiles/_rv_baseline.json`. It checks the versions
  of realm-verifier, m1-seaworthy and harbor; the hash of every file in each realm's `template`, `checks` and `other`
  groups; and rv's shared check code. For each changed realm it names the profiles that use it. Exit 0 means no
  drift, 1 means drift, 2 means it could not compare. It never runs rv. It can't ask rv's registry for the latest
  version, because rv has no read-only command for that: `rv update` takes only `--help` and reinstalls rv.

  ```bash
  cd /home/coder/pipeline && worker/.venv/bin/python bin/rv_drift.py            # human report, live release
  cd /home/coder/pipeline && worker/.venv/bin/python bin/rv_drift.py --json     # for a notifier
  ```

  When it reports drift, fix it in a worktree, like any other change:
  1. read the changed files;
  2. update the affected profiles and their `SOURCES.md`;
  3. run the tests (`test_draft_profiles.py` re-reads rv's template and check ids when the installed rv matches the
     baseline);
  4. record the new baseline in the same commit. Run this from the root of your worktree: the script writes the
     `profiles/_rv_baseline.json` beside it, so never run it in the live release.
     `/home/coder/pipeline/worker/.venv/bin/python bin/rv_drift.py --write-baseline`

- **Scheduling (not installed).** Run it once a day and alert on exit code 1. A user crontab line would be:

  ```
  17 6 * * *  cd /home/coder/pipeline && worker/.venv/bin/python bin/rv_drift.py --json > data/rv_drift.json || <notify>
  ```

  A systemd user timer works the same way: a `oneshot` service running that command, and a timer with
  `OnCalendar=daily` and `Persistent=true`. Use the pipeline's existing notifier for `<notify>`. Nothing is installed
  yet: turning it on is a decision for whoever runs the services.
- **Platform drift** (plan Step 7) is a separate job. Compare the platform's template and pipeline-contract digests
  daily through its CLI, and re-read the docs weekly. That job needs the CLI or the site, so it is not part of this
  script.

## Checklist

- [ ] Context folder written, read-only, dated, no secrets.
- [ ] Matching rv realm found, with the evidence written down. Name-only matches are marked `# GUESS:`.
- [ ] `profiles/<id>/profile.toml` loads; `mode = "off"`; guesses marked; `SOURCES.md` beside it.
- [ ] `[human] only` lists every human-only item; `ai_drafts = false` where the platform wants human text.
- [ ] On someone else's account: `unguarded_writes(profile.actions) == []`, and `dispute` and `message_agent` are
      `human`.
- [ ] The connector starts with `frozenset()`, then grows one capability at a time.
- [ ] Recordings come from read-only calls only, are checked for secrets, and have `expect` reviewed by a person.
- [ ] `assert_conformance(..., require_recordings=True)` passes.
- [ ] Golden tasks pass our checks, with every exception a written waiver.
- [ ] Dry run passes, then assist on one task, then automation one capability at a time.
- [ ] `bin/rv_drift.py` is clean, or the baseline has been updated along with the profiles.
