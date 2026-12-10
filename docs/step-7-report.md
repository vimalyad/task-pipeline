# Step 7 report: ready for the next platform (10 Dec 2026)

This covers the platform-independent part of Step 7 in `PIPELINE_PLAN.md`. It was done on branch `platform-playbook`
in the worktree `~/pipeline-wt/playbook`, and nothing is merged. The live pipeline, `~/pipeline`, `~/publisher` and
the other worktrees were not touched.

## In short

- **Playbook:** `docs/ADDING_A_PLATFORM.md`, an eight-step guide built on the real code, with the rules on human-only
  fields and on acting under someone's account.
- **Conformance kit:** `worker/pipeline_worker/platforms/conformance.py`, a reusable pytest helper. It is applied to
  `FakeConnector` under every profile, and to a small example CLI connector that replays recordings.
- **Six draft profiles, all `mode = "off"`:** `helix-cyber-swe`, `helix-gpu-bench`, `helix-cloud-dev`,
  `helix-code-translate-build`, `helix-frontier-code` and `helix-tb-tasks`. Each is built from its rv realm, marks
  every guess with `# GUESS:`, and has a `SOURCES.md`.
- **rv drift check:** `bin/rv_drift.py`, with a baseline taken from rv 0.0.155 in `profiles/_rv_baseline.json`. It
  reports no drift today.
- **Schema:** no change was needed. All eight profiles load with today's `profile.py`.
- **Tests:** 118 passed and 1 skipped (119 in all). Before: 56 passed and 1 skipped (57). All 57 old tests still pass,
  and 62 are new.

## 1. Commits

| Commit | Message |
|---|---|
| `ee37d2e` | Add a connector conformance kit with recorded-call replay |
| `7832837` | Add an rv drift check with a baseline taken from rv 0.0.155 |
| `0d6fccc` | Add a draft Cyber SWE profile from its rv realm, switched off |
| `38e590e` | Add a draft GPU Bench profile from its rv realm, switched off |
| `3c96d5d` | Add a draft Cloud Dev profile from its rv realm, switched off |
| `3d87003` | Add a draft Code Translate Build profile from its rv realm, switched off |
| `3295fd3` | Add a draft Frontier Code profile from its rv realm, switched off |
| `b53fef2` | Add a draft TB Tasks profile from its rv realm, switched off |
| `b03b3ff` | Test that every profile loads and the drafts match their rv templates |
| `117059b` | Add the guide for adding a platform |
| (this report) | Add the step 7 report |

## 2. Files added

```
docs/ADDING_A_PLATFORM.md
docs/step-7-report.md
bin/rv_drift.py
profiles/_rv_baseline.json
profiles/helix-{cyber-swe,gpu-bench,cloud-dev,code-translate-build,frontier-code,tb-tasks}/{profile.toml,SOURCES.md}
worker/pipeline_worker/platforms/conformance.py
worker/tests/test_conformance.py
worker/tests/test_draft_profiles.py
worker/tests/test_rv_drift.py
worker/tests/fixtures/connectors/fake/*.json          (4 recordings)
worker/tests/fixtures/connectors/examplecli/*.json    (2 recordings)
```

No existing file was changed. `platforms/__init__.py` was left alone, so the kit is imported as
`pipeline_worker.platforms.conformance`. That keeps the merge clean with the other branches.

## 3. The playbook

`docs/ADDING_A_PLATFORM.md` has eight steps:

1. Collect the docs into a context folder.
2. Find the matching rv realm.
3. Write the profile.
4. Write a connector that starts with no capabilities.
5. Record fixtures from read-only calls.
6. Run the conformance tests.
7. Use golden tasks as positive fixtures.
8. Go through dry run, then assist on one task, then automation.

Step 3 has a field-by-field reference of everything `validate()` checks, plus the expression language of the tier
rules. The opening section has six rules:

- a missing capability is a desk item;
- human-only fields stay human;
- on someone else's account, every platform write is `approve` or `human`, and `dispute` and `message_agent` are always
  `human`;
- study drafts stay outside the task;
- no secrets;
- spending is a decision.

The guide says plainly that no running workflow reads profiles yet (that comes in Step 5). It also covers the drift
check and how to schedule it. I ran the code examples in the guide against the real code.

## 4. The conformance kit

`assert_conformance(connector, actions=..., exercise=..., recordings=..., replay=..., require_recordings=...)` fails
with every problem `conformance_report()` finds:

- **Shape:** `conformance_problems()`, plus each declared method accepts its documented arguments (`SIGNATURES`).
- **Missing capabilities:** each one becomes a `capability:<name>` desk item, even when "approved".
- **Gating:**
  - every declared capability in `human` mode gives an `action:` desk item, also with `approved=True`;
  - in `approve` mode without approval, it gives an `approve:` desk item;
  - with a profile's `actions`, every `human` or `approve` entry is tried as the profile would run it.
  These checks run against a stand-in whose methods refuse to run, so the real connector is never reached.
- **Results:** with `exercise=`, each listed call returns the documented type, made of `CheckResult`, `EvalResult` and
  `ReviewPoint` (`RETURNS`).
- **Replay:** with `recordings=` and `replay=`, each recording replays to its recorded normalised result.
  `require_recordings=True` demands a recording for every declared read-only capability.

Other helpers:

- `Recording`, `load_recordings()` and `save_recording()`. These accept only read-only calls (`list_ideas`, `checks`,
  `eval_results`, `feedback`). They refuse anything shaped like a key, JWT, bearer token, GitHub, Slack or AWS key, or
  private key, and they name the kind of secret, never the value. They never overwrite unless asked.
- `ReplayRunner`: a `subprocess.run` stand-in that answers only recorded argv and raises `UnrecordedCall` otherwise.
- `unguarded_writes(actions)`: the platform writes a profile leaves `auto`.

Applied:

- `FakeConnector` conforms under each of the 8 profiles, with all 12 capabilities exercised and 4 recordings replayed.
- Partial and empty fakes conform.
- An example CLI connector replays 2 recordings.
- Further tests prove the kit catches each fault: a missing method, a wrong signature, non-normalised results, a gate
  that leaks (fully, or only for `approve`), a replay mismatch, a missing recording, writes offered for recording, and
  secret-looking recordings.

## 5. Draft profiles: what is known and what is a guess

The same choices for all six:

- **Known:**
  - Helix slug and state, from the scraped pipelines list (`data/pipelines-page-size-100.json`).
  - Everything about the task format, from the installed rv 0.0.155 realm: required and managed files, check ids by
    stage or group, probes, resources, the test format and the instruction rules. The check ids came from importing
    rv's own modules with rv's Python; no check was run.
  - Platform writes are `approve`, while `dispute` and `message_agent` are `human` (plan section 6 and rule 3).
  - Study drafts in `~/helix-work/{task}/study`, `ai_drafts = false`.
- **Guess:**
  - Every evaluation value: SWE Multimodal's models (opus; haiku and luna), `frontier` ×4 and `cheap` ×4 without its
    no-media stage, and the READY rule "frontier passes 1–2 of 4".
  - `blocking_probes = []`.
  - Sourcing from seeded ideas, and authoring through `helix task author`.
  - That Helix ships rv's template unchanged.
  - The Helix-side human-only items (Metadata answers, rollout analyses, review feedback), `submit_requires`, and the
    limits (3 claims, 5 hours).
- **Unknown until access:** Helix's own template and check list per pipeline, which checks and probes block, the
  Cheap and Frontier models and thresholds, the Metadata and review questions, and the limits.

Per profile:

| Profile | rv realm | Mapping evidence | Known from rv (highlights) | Extra guesses |
|---|---|---|---|---|
| `helix-cyber-swe` (paused) | cyberswe | **strong:** Helix icon `shield` = rv `backend_id` `shield` | SWE-style patch tests (F2P/P2P, `protected_paths`, 9 log parsers); 6 managed harness files; P2P floor 15, advisory targets 50 and 100; agent timeout 1–2 h; repo ≥ 50 files, ≥ 10 commits, permissive licence; symptoms-only prompt, 100/300-word bars; human-written `reasoning.txt` (attack vector, root cause with CWE/OWASP, fix, alternatives); 87 check ids in 8 stages; 3 advisory probes on mini-swe-agent | whether `AGENTS.md` and `reasoning.txt` survive on Helix |
| `helix-gpu-bench` (paused) | gpubench | name and icon `gpu` | 4 backends (keep one); golden and naive solutions; managed `grader.py` and `benchkit.h`; generated `tests/reference/`; GPU rules (5 GPU types, driver env, CUDA arch per GPU, single container, reject CPU adapters); speed-scored reward, oracle rounded to 2 decimals; 30 rules and 7 checks | `pass_reward = 1.0` (the reward is a speed score); oracle on a Daytona GPU sandbox |
| `helix-cloud-dev` (active) | devcloud | name only | 6 required files, compose `main` rules, 12 h agent timeout, separate 4 CPU / 8 GB verifier, 7 categories, difficulty `hard`, weighted `reward.json`; human-written `instruction.md` and `reasoning.md` (4 sections), judged by `devcloud/human-authorship-review`; 18 rules, 20 checks, 5 judges | `pass_reward` (the reward is a weighted score) |
| `helix-code-translate-build` (active) | repotranslate | **weakest:** name only | `/source` to `/target` translation, `build_cmd` and `test_cmd`, `parse_log_cargo`, F2P/P2P via `test_patch.diff`, required metadata, forbidden offline build flags; 23 rules, 12 checks, 4 judges | that the pipeline is repository translation at all |
| `helix-frontier-code` (paused) | prreview | Helix subtype `patch_review` | PR metadata (owner, repo, PR number, head and base SHAs); an LLM judge scores `artifacts/review.md` against weighted `[[criterion]]` entries (weighted mean); 18 rules, 13 checks, 12 judges | `pass_reward`; whether the planted issues must be the author's own |
| `helix-tb-tasks` (archived) | terminalcraft | name; rv also reads Terminal-Bench files | `tests/test_outputs.py` with a binary reward; oracle-solves and no-op-fails dynamic rules; 7 categories; three explanation fields; 900 s agent timeout, up to 18,000 s; 18 rules, 27 checks, 12 warnings, 7 judges | that the three explanation fields are human-only |

App Clone has no draft: no rv realm fits, and the schema requires `rv_realm`. The playbook explains what to do then.

**Found while building:** cyberswe's `PINNED_HARNESS` names `tests/helpers/restore_tests.py`, but rv's template does
not ship it (it belongs to the legacy shared mode). The test that matches each profile against its rv template caught
this, and the profile lists only the six harness files the template does ship.

**Schema:** unchanged. The profiles use free-form sections (`[template]`, `[tests]`, `[gpu]`, `[metadata]`,
`[checks.rv]` and so on) that `validate()` loads into `Profile.data` without checking them. GPU Bench's continuous
reward and Frontier Code's judge score are the nearest thing to a real need: they need a pass threshold. That stays as
a free-form `[evaluate] pass_reward` guess until we know how Helix scores them.

New profile tests (`test_draft_profiles.py`):

- every folder in `profiles/` has a `profile.toml` that loads;
- every profile names a realm in the baseline;
- each draft's required, managed and backend files exist in its rv template (from the baseline, so rv need not be
  installed);
- each Helix draft is off, keeps `dispute` and `message_agent` human, has at least five `# GUESS:` marks and a
  `SOURCES.md`, and decides READY exactly at "frontier 1–2 of 4";
- where rv 0.0.155 is installed, every check id in `[checks.rv]` exists in rv's or seaworthy's source, and the
  template's task name and `environment_id` match.

## 6. The rv drift check

`bin/rv_drift.py` never runs rv. It reads three things:

- the dist-info versions of `realm-verifier` (0.0.155), `m1-seaworthy` (0.3.14) and `harbor` (0.24.0);
- the sha256 of every file of each of the 16 realms, in three groups: `template/`; `checks` (the rest of the module);
  and `other` (docs and `examples/`);
- rv's shared check, rule and probe code (35 files).

It prints what changed, file by file, and names the profiles that use each changed realm. `--json` gives the same
report as JSON. Exit codes: 0 no drift, 1 drift, 2 could not compare. `--write-baseline` records a new baseline. Today
the result is "no drift".

**Latest version: not checked, and it can't be.** `rv update --help` shows that `rv update` and `rv upgrade` have no
options but `--help`. Run without it, the command reinstalls rv. The only other version check
(`prompt_upgrade_if_outdated`, used by `rv init` and `rv submit`) prompts to upgrade and needs a gcloud token for
micro1's registry. There is no read-only rv command for this, so the script says "not checked".

**Scheduling** is documented in the playbook (a daily cron line or a systemd user timer, alerting on exit code 1).
Nothing was installed.

Tests (`test_rv_drift.py`) use a temporary fake rv install. They cover:

- no drift right after writing a baseline;
- a version bump, a changed check file, an added template file, a removed template file, a new realm, a removed
  realm and a shared-code change, all reported, with the affected profiles named;
- `.pyc` changes ignored;
- exit code 2 without rv or without a baseline;
- the committed baseline holds rv 0.0.155 with all 16 realms.

## 7. Keeping to the rules

- **micro1 account:** no `helix` command was run at all (not even `--help`), and no website was opened. The only rv
  commands run were `rv update --help` and `rv --help`, from `/tmp` with `RV_NO_UPDATE=1`. To list check ids and
  realm attributes, I imported rv's modules with rv's own Python, which reads local files only. A pipeline object was
  built but not run.
- **Live pipeline:** `~/pipeline`, `~/publisher` and the other worktrees were not touched. The tests used
  `~/pipeline/worker/.venv` read-only through `uv run --no-sync`, as instructed.
- **Secrets:** I did not open or print anything from `~/.config`, `~/.rv` or any token. Importing rv lets it load
  its own settings; none of them were printed.
- **Spend:** no model calls, no Daytona, no Docker builds.
- **Commits:** imperative, without attribution, author `Vimal Kumar Yadav` (set repo-locally). The final attribution
  grep is clean.
- Scratch files (the extraction scripts and their JSON output) were in `/tmp/step7-rvx` on the workspace, and I
  removed them.

## 8. Things worth knowing

- **`realm-terminalcraft` leaves writes unguarded.** `unguarded_writes()` returns `author`, `claim`, `dispute`,
  `message_agent`, `run_eval` and `submit`. `run_eval` and `submit` are today's deliberate behaviour (the user's own
  Realm account). The other four are only unlisted. The Realm connector won't declare them, but listing `dispute` and
  `message_agent` as `human` there would be safer. I didn't change it, because the Realm profile belongs to the
  `realm-profile` branch.
- **cyberswe's probes default to an OpenRouter model** (`openrouter/z-ai/glm-5.2` on mini-swe-agent). With rv's
  global mode `openrouter`, they would bill the other person's key in `~/.rv`. Every draft's `SOURCES.md` repeats the
  "always pass `--llm-backend`" warning.
- **rv lag will hit these pipelines too.** The same `repo-has-enough-commits`, `task-id-is-realm-id` and
  `reasoning-filled-out` checks that fail accepted SWE Multimodal tasks also exist in cyberswe. Expect waivers.
- **GPU Bench can't be pre-screened on evals-task,** which has no GPU. It would need Daytona GPU sandboxes, which cost
  money.

## 9. Blocked or left open

| Item | Status | Why |
|---|---|---|
| Checking the latest rv version | not possible read-only | rv has no read-only command for it (section 6) |
| Drift timer | documented, not installed | the brief said not to install timers or services |
| Helix-side values of the six drafts | guesses | the pipelines are paused, archived or closed to this account |
| App Clone profile | not drafted | no rv realm fits; the schema requires `rv_realm` |
| Platform drift (Helix digests, weekly re-scrape) | not built | it needs the Helix CLI or site; out of scope here |
