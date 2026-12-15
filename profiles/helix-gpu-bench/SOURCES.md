# helix-gpu-bench: where the values come from

`rv/...` paths are inside rv 0.0.155's site-packages on the workspace
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`).
`template/` is `rv/realms/gpubench/template/`.

## From rv

| Profile value | Source |
|---|---|
| `environment_id`, `task_name_prefix` | `rv/realms/gpubench/__init__.py` (`backend_id = "gpu-bench"`), `template/task.toml` |
| `required_files`, `[build.backend_files]` | `rv/realms/gpubench/__init__.py` `task_files`, split by backend as in `rv/realms/gpubench/rules.py` (`_BACKEND_SOLUTION_NAMES`, `_BACKEND_HARNESS_NAMES`) |
| `managed_files` | `template/tests/bench/grader.py` docstring (every task is scored the same way) |
| `generated_files` | `rv/realms/gpubench/__init__.py` `normalize_task_dir` (rewrites `tests/reference/` read-only) |
| `backends` | `template/task.toml` comment and `TUTORIAL.md` step 2 |
| `agent_timeout_sec`, `resources` | `template/task.toml`; the time-limit line is in `template/instruction.md` |
| `[gpu]` | `rv/realms/gpubench/rules.py` (`_GPU_TYPES`, `_GPU_DRIVER_ENV`, `_GPU_ARCH`, `_MIN_CUDA_FOR_ARCH`, `_SLOW_BASE_IMAGES`, `_CPU_DEVICE_ENUM`, `task_is_single_container`) |
| `[tests]` | `template/tests/test.sh`, `template/tests/bench/grader.py`, `TUTORIAL.md` steps 5 and 7, `__init__.py` `oracle_reward_round_decimals = 2` |
| `[instruction]` | `template/instruction.md` (what to state and what to hide; the footer) |
| `[checks.rv] rules` | `rv/rules.py` (`BASE_RULES`) plus `rv/realms/gpubench/rules.py` (`GPUBENCH_RULES`); ids equal the function names (checked) |
| `[checks.rv] checks` | `rv/checks/common.py` `BASE_CHECKS` (this realm adds none) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` (the four default probes `rv probe` runs) |

## Copied from helix-swe-multimodal

`[evaluate]`, `[decide]`, `[human]` and `[human.actions]`: every platform write waits for approval, and
`dispute` and `message_agent` stay with a person.

## Guesses (each marked `# GUESS:` in profile.toml)

- That this kind uses rv's gpubench realm (by name).
- How the oracle runs (a GPU sandbox), and what counts as a pass when the reward is a speed score.
- That Helix ships rv's template unchanged, how ideas are sourced, and authoring through `helix task author`.
- The evaluation models, stages and READY rule, copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items beyond `instruction.md`, and `submit_requires`.

## Unknown until we get access

- Helix's own template, checks and probes for this kind, and which rv checks lag them.
- The models, attempts, pass thresholds and limits.
- Which GPU types are available. evals-task has none, so every oracle or evaluation here needs a paid GPU sandbox.

Run rv judges and probes only with an explicit `--llm-backend`.
