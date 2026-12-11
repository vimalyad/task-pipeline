# helix-tb-tasks: where the values come from

`rv/...` paths are inside rv 0.0.155's site-packages on the workspace
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`).
`template/` is `rv/realms/terminalcraft/template/`.

## From rv

| Profile value | Source |
|---|---|
| `environment_id`, `task_name_prefix`, `accepted_environment_ids` | `rv/realms/terminalcraft/__init__.py` (`backend_id = "terminal"`, `aliases`, `accepted_environment_ids`), `template/task.toml` |
| `required_files`, `executable` | `rv/realms/terminalcraft/__init__.py` (`task_files`, `_EXECUTABLE`, `normalize_task_dir`) |
| `managed_blocks` | `template/tests/test.sh`, `terminalcraft/dockerfile-base-block-intact` in `rv/realms/terminalcraft/checks/environment.py` |
| `agent_timeout_sec`, `resources` | `template/task.toml` (900 s, at most 18000) |
| `[metadata]` | `template/task.toml` comments, `rv/realms/terminalcraft/taxonomy.json` |
| `[tests]` | `template/tests/test.sh`, `template/tests/test_outputs.py`, `rv/realms/terminalcraft/checks/dynamic.py` (`terminalcraft_oracle_solves`, `terminalcraft_noop_fails`) |
| `[instruction]` | `template/instruction.md`; `anti_cheat_footer = false` from `rv/checks/common.py` `_ANTI_CHEAT_EXEMPT` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/terminalcraft/checks/__init__.py` `CHECKS` and `DYNAMIC_REALM_RULES`, listed by importing rv (no check was run). `warnings` are the checks with severity WARNING. |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |

## Copied from helix-swe-multimodal

`[evaluate]`, `[decide]`, `[human]` and `[human.actions]`: every platform write waits for approval, and
`dispute` and `message_agent` stay with a person.

## Guesses (each marked `# GUESS:` in profile.toml)

- That this kind uses rv's terminalcraft realm (by name; rv's terminalcraft also reads Terminal-Bench task files).
- That the three task.toml explanations (difficulty, solution, verification) are human-only.
- That Helix ships rv's template unchanged, how ideas are sourced, and authoring through `helix task author`.
- The evaluation models, stages and READY rule, copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items beyond `instruction.md`, and `submit_requires`.

## Unknown until we get access

- Helix's own template, checks and probes for this kind, and which rv checks lag them.
- The models, attempts, pass thresholds and limits.
- Whether these are TerminalCraft tasks or Terminal-Bench tasks (rv accepts both file conventions).

Run rv judges and probes only with an explicit `--llm-backend`.
