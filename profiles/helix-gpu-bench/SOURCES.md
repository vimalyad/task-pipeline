# helix-gpu-bench: where the values come from

Written 2026-12-10. `rv/...` paths are inside rv 0.0.155's site-packages on evals-task
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`); the same files are copied to
`~/helix-context/rv-realms/` on the Mac. "Helix scrape" means `~/helix-context/` on the Mac.

## Known

| Profile value | Source |
|---|---|
| `project = "gpu_bench"`, `helix_state = "paused"` | Helix scrape, `data/pipelines-page-size-100.json` (slug, state; `icon_key` is `"gpu"`) |
| `environment_id`, `task_name_prefix` | `rv/realms/gpubench/__init__.py` (`backend_id = "gpu-bench"`), `template/task.toml` |
| `required_files`, `[build.backend_files]` | `rv/realms/gpubench/__init__.py` `task_files`, split by backend as in `rv/realms/gpubench/rules.py` (`_BACKEND_SOLUTION_NAMES`, `_BACKEND_HARNESS_NAMES`) |
| `managed_files` | `template/tests/bench/grader.py` docstring: every task is scored the same way, "nothing to misconfigure" |
| `generated_files` | `rv/realms/gpubench/__init__.py` `normalize_task_dir` (rewrites `tests/reference/` read-only) |
| `backends` | `template/task.toml` comment and `TUTORIAL.md` step 2 |
| `agent_timeout_sec`, `resources` | `template/task.toml`; the "You have N seconds" line is in `template/instruction.md` |
| `[gpu]` | `rv/realms/gpubench/rules.py` (`_GPU_TYPES`, `_GPU_DRIVER_ENV`, `_GPU_ARCH`, `_MIN_CUDA_FOR_ARCH`, `_SLOW_BASE_IMAGES`, `_CPU_DEVICE_ENUM`, `task_is_single_container`) |
| `[tests]` | `template/tests/test.sh`, `template/tests/bench/grader.py`, `TUTORIAL.md` steps 5 and 7, `__init__.py` `oracle_reward_round_decimals = 2` |
| `[instruction]` | `template/instruction.md` (what to state and what to hide; the "Ground rules" footer) |
| `[checks.rv] rules` | `rv/rules.py` (`BASE_RULES`) plus `rv/realms/gpubench/rules.py` (`GPUBENCH_RULES`); ids equal the function names (checked) |
| `[checks.rv] checks` | `rv/checks/common.py` `BASE_CHECKS` (this realm adds none) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` (the four default probes `rv probe` runs) |
| `[human.actions]` | `PIPELINE_PLAN.md` section 6 and `docs/ADDING_A_PLATFORM.md` (writes under someone's account wait for approval) |
| `study_*`, `ai_drafts = false` | `PIPELINE_PLAN.md` section 6, same as `helix-swe-multimodal` |

## Guesses (each marked `# GUESS:` in profile.toml)

- That GPU Bench uses the gpubench realm (name and icon only).
- That Helix ships rv's template as is.
- Sourcing (seeded ideas) and authoring through `helix task author`.
- How the oracle runs (a Daytona GPU sandbox), and what counts as a pass when the reward is a speed score.
- The evaluation models, stages and READY rule: copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items, `submit_requires` and the limits.

## Unknown until we get access

- Helix's template, its checks, and which of rv's checks lag it.
- How Helix scores a speed reward as a pass or a fail in its Cheap and Frontier stages, and the thresholds.
- Which GPU types Helix provides, and whether its local "Local" stage can run without a GPU (evals-task has none).
- The Metadata questions, the review questions, the limits, and whether seeded ideas exist.

## Safety note

`~/.rv` on evals-task holds another person's OpenRouter key and rv's global mode is `openrouter`: run rv judges and
probes only with an explicit `--llm-backend`. Every oracle or evaluation here needs a GPU sandbox, which costs money.
