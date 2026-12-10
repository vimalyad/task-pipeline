# helix-code-translate-build: where the values come from

`rv/...` paths are inside rv 0.0.155's site-packages on the workspace
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`).
`template/` is `rv/realms/repotranslate/template/`.

## From rv

| Profile value | Source |
|---|---|
| `environment_id`, `task_name_prefix` | `rv/realms/repotranslate/__init__.py` (`backend_id = "sycamore"`), `template/task.toml` |
| `required_files` | `rv/realms/repotranslate/__init__.py` `task_files` |
| `managed_files = []` | `rv/realms/repotranslate/__init__.py` (no pinned harness; `template/tests/test.sh` is a stub) |
| `agent_timeout_sec`, `resources`, `allow_internet` | `template/task.toml` |
| `[metadata]` | `rv/realms/repotranslate/checks.py` (`pipeline-task-type`, `source-target-metadata-present`), `template/task.toml`, `template/AGENTS.md` |
| `[tests]` | `template/tests/config.json`, `template/AGENTS.md`, `checks.py` (`_OFFLINE_FLAGS`, `source-target-paths-absolute`) |
| `[instruction]` | `template/instruction.md` and `template/AGENTS.md` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES` and `RL_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/repotranslate/checks.py` `CHECKS`, listed by importing rv (no check was run) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |

## Copied from helix-swe-multimodal

`[evaluate]`, `[decide]`, `[human]` and `[human.actions]`: every platform write waits for approval, and
`dispute` and `message_agent` stay with a person.

## Guesses (each marked `# GUESS:` in profile.toml)

- That this kind uses rv's repotranslate realm. This is the weakest mapping of the six: it rests on the name alone.
- That Helix ships rv's template unchanged, how ideas are sourced, and authoring through `helix task author`.
- The evaluation models, stages and READY rule, copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items beyond `instruction.md`, and `submit_requires`.

## Unknown until we get access

- Helix's own template, checks and probes for this kind, and which rv checks lag them.
- The models, attempts, pass thresholds and limits.
- Whether this kind is repository translation at all, and which language pairs it wants.

Run rv judges and probes only with an explicit `--llm-backend`.
