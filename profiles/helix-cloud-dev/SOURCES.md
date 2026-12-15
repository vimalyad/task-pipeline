# helix-cloud-dev: where the values come from

`rv/...` paths are inside rv 0.0.155's site-packages on the workspace
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`).
`template/` is `rv/realms/devcloud/template/`.

## From rv

| Profile value | Source |
|---|---|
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
| `[human]` `only` (instruction.md, reasoning.md) | `checks/judges.py` `devcloud/human-authorship-review` |

## Copied from helix-swe-multimodal

`[evaluate]`, `[decide]`, `[human]` and `[human.actions]`: every platform write waits for approval, and
`dispute` and `message_agent` stay with a person.

## Guesses (each marked `# GUESS:` in profile.toml)

- That this kind uses rv's devcloud realm (by name only).
- The oracle executor, and what counts as a pass when the reward is a weighted score.
- That Helix ships rv's template unchanged, how ideas are sourced, and authoring through `helix task author`.
- The evaluation models, stages and READY rule, copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items beyond `instruction.md`, and `submit_requires`.

## Unknown until we get access

- Helix's own template, checks and probes for this kind, and which rv checks lag them.
- The models, attempts, pass thresholds and limits.
- Which cloud endpoint the tasks use, and who pays for it.
- Whether rv's long agent timeout is kept (it makes every evaluation long and costly).

Run rv judges and probes only with an explicit `--llm-backend`.
