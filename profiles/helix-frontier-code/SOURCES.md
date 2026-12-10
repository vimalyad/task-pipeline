# helix-frontier-code: where the values come from

Written 2026-12-10. `rv/...` paths are inside rv 0.0.155's site-packages on evals-task
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`); the same files are copied to
`~/helix-context/rv-realms/` on the Mac. "Helix scrape" means `~/helix-context/` on the Mac.

## Known

| Profile value | Source |
|---|---|
| `project = "frontier_code"`, `helix_subtype = "patch_review"`, `helix_state = "paused"` | Helix scrape, `data/pipelines-page-size-100.json` (`pipeline_subtype_key`; every other pipeline is `harbor_task`) |
| `environment_id`, `task_name_prefix` | `rv/realms/prreview/__init__.py` (`backend_id = "hornbeam"`), `template/task.toml` |
| `required_files`, `optional_files` | `rv/realms/prreview/__init__.py` `task_files`; `template/AGENTS.md` (fixtures other than `pr.diff` are optional) |
| `managed_files = []` | `rv/realms/prreview/__init__.py` (no pinned harness; `template/tests/test.sh` is a stub) |
| `agent_timeout_sec`, `resources`, `allow_internet` | `template/task.toml` |
| `[metadata]` | `template/task.toml`, `rv/realms/prreview/checks.py` (`task-toml-pr-metadata-complete`) |
| `[tests]` | `template/tests/review/agent_judge.toml`, `template/tests/review/prompt.md`, `template/AGENTS.md`, `__init__.py` `trial_files` (`artifacts/review.md`) |
| `[instruction]` | `template/instruction.md` and `template/AGENTS.md` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/prreview/checks.py` `CHECKS`, listed by importing rv (no check was run) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |
| `[human.actions]` | `PIPELINE_PLAN.md` section 6 and `docs/ADDING_A_PLATFORM.md` |

## Guesses (each marked `# GUESS:` in profile.toml)

- That Frontier Code uses the prreview realm: Helix's subtype `patch_review` fits rv's PR-review realm, but a
  "patch review" could also mean reviewing a candidate patch rather than a whole PR.
- That Helix ships rv's template as is (and keeps `AGENTS.md`); sourcing; authoring through `helix task author`.
- That the person writes `instruction.md`, and the other Helix-side human-only items.
- What counts as a pass when the reward is a weighted judge score.
- The evaluation models, stages and READY rule: copied from SWE Multimodal without its no-media stage.
- No blocking probe; `submit_requires` and the limits.

## Unknown until we get access

- What a Frontier Code task is on Helix, and its template, checks and probes.
- Whether the planted issues (the `[[criterion]]` entries) and the reference review must be the author's own words.
- Which judge model Helix uses, how a judge score becomes a pass, and the thresholds.
- The Metadata questions, the review questions, the limits, and whether seeded ideas exist.

## Safety note

`~/.rv` on evals-task holds another person's OpenRouter key and rv's global mode is `openrouter`: run rv judges and
probes only with an explicit `--llm-backend`. Even `rv oracle` calls a model here, because the grader is an LLM judge.
