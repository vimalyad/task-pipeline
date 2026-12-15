# helix-frontier-code: where the values come from

`rv/...` paths are inside rv 0.0.155's site-packages on the workspace
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`).
`template/` is `rv/realms/prreview/template/`.

## From rv

| Profile value | Source |
|---|---|
| `environment_id`, `task_name_prefix` | `rv/realms/prreview/__init__.py` (`backend_id = "hornbeam"`), `template/task.toml` |
| `required_files`, `optional_files` | `rv/realms/prreview/__init__.py` `task_files`; `template/AGENTS.md` (fixtures other than `pr.diff` are optional) |
| `managed_files = []` | `rv/realms/prreview/__init__.py` (no pinned harness; `template/tests/test.sh` is a stub) |
| `agent_timeout_sec`, `resources`, `allow_internet` | `template/task.toml` |
| `[metadata]` | `template/task.toml`, `rv/realms/prreview/checks.py` (`task-toml-pr-metadata-complete`) |
| `[tests]` | `template/tests/review/agent_judge.toml`, `template/tests/review/prompt.md`, `template/AGENTS.md`, `__init__.py` `trial_files` (`artifacts/review.md`) |
| `[instruction]` | `template/instruction.md` and `template/AGENTS.md` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/prreview/checks.py` `CHECKS`, listed by importing rv (no check was run) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |

## Copied from helix-swe-multimodal

`[evaluate]`, `[decide]`, `[human]` and `[human.actions]`: every platform write waits for approval, and
`dispute` and `message_agent` stay with a person.

## Guesses (each marked `# GUESS:` in profile.toml)

- That this kind uses rv's prreview realm (by name: code review).
- What counts as a pass when the reward is a weighted judge score.
- That Helix ships rv's template unchanged, how ideas are sourced, and authoring through `helix task author`.
- The evaluation models, stages and READY rule, copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items beyond `instruction.md`, and `submit_requires`.

## Unknown until we get access

- Helix's own template, checks and probes for this kind, and which rv checks lag them.
- The models, attempts, pass thresholds and limits.
- Whether the planted issues and the reference review must be the author's own words.
- Which judge model grades the review.

Run rv judges and probes only with an explicit `--llm-backend`.
Even `rv oracle` calls a model for this realm, because the grader is a judge.
