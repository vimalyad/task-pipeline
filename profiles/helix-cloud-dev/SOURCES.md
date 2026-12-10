# helix-cloud-dev: where the values come from

Written 2026-12-10. `rv/...` paths are inside rv 0.0.155's site-packages on evals-task
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`); the same files are copied to
`~/helix-context/rv-realms/` on the Mac. "Helix scrape" means `~/helix-context/` on the Mac.

## Known

| Profile value | Source |
|---|---|
| `project = "cloud_dev"`, `helix_state = "active"` | Helix scrape, `data/pipelines-page-size-100.json` |
| `environment_id`, `task_name_prefix` | `rv/realms/devcloud/__init__.py` (no `backend_id`, so `devcloud`), `template/task.toml` |
| `example` | `rv/realms/devcloud/examples/cinderrouter-dispatch/`, named as the baseline in `rv/realms/devcloud/checks/judges.py` |
| `required_files` | `rv/realms/devcloud/checks/package.py` `_REQUIRED_FILES` |
| `template_files` | `rv/realms/devcloud/template/environment/docker-compose.yaml` |
| `managed_files = []` | `rv/realms/devcloud/__init__.py` (no pinned harness; `template/tests/test.sh` is a stub to replace) |
| `agent`, `verifier`, `resources` | `template/task.toml` |
| `daytona_caps` | `rv/checks/common.py` (`_DAYTONA_MAX_CPUS`, `_DAYTONA_MAX_MEMORY_MB`, `_DAYTONA_MAX_STORAGE_MB`) |
| `[metadata]` | `rv/realms/devcloud/checks/metadata.py` (`CATEGORIES`, `difficulty-is-hard`, the version pattern), `template/task.toml` |
| `[environment] rules` | `rv/realms/devcloud/checks/environment.py` (`compose-main-is-isolated`, `compose-main-can-collect-artifacts`, `environment-images-are-pinned`) |
| `[tests]` | `template/tests/test.sh`, `rv/realms/devcloud/checks/package.py` (`verifier-writes-harbor-reward`), the judges in `checks/judges.py`, the example's `tests/test.sh` |
| `[instruction]`, `[reasoning]` | `template/instruction.md`, `template/reasoning.md`, `checks/package.py` `_REASONING_SECTIONS`, `checks/judges.py` (`human-authorship-review`) |
| `anti_cheat_footer = false` | `rv/checks/common.py` `_ANTI_CHEAT_EXEMPT` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/devcloud/checks/__init__.py` `CHECKS`, listed by importing rv (no check was run) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |
| `[human]` `only` (instruction.md, reasoning.md) | `checks/judges.py` `devcloud/human-authorship-review`: "the author must write instruction.md and reasoning.md in their own words" |
| `[human.actions]` | `PIPELINE_PLAN.md` section 6 and `docs/ADDING_A_PLATFORM.md` |

## Guesses (each marked `# GUESS:` in profile.toml)

- That Cloud Dev uses the devcloud realm (name only, words swapped).
- That Helix ships rv's template as is; sourcing; authoring through `helix task author`.
- The oracle executor, and what counts as a pass when the reward is a weighted score.
- The evaluation models, stages and READY rule: copied from SWE Multimodal without its no-media stage.
- No blocking probe; the Helix-side human-only items, `submit_requires` and the limits.

## Unknown until we get access

- Helix's template, checks and probes for this pipeline, and which rv checks lag it.
- Which live cloud endpoint the tasks use and who pays for it.
- How a weighted score becomes a pass in Cheap and Frontier, and the thresholds.
- The Metadata questions, the review questions, the limits, and whether seeded ideas exist.
- Whether a 12-hour agent timeout is kept on Helix (it makes every evaluation long and costly).

## Safety note

`~/.rv` on evals-task holds another person's OpenRouter key and rv's global mode is `openrouter`: run rv judges and
probes only with an explicit `--llm-backend`.
