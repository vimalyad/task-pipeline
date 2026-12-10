# helix-tb-tasks: where the values come from

Written 2026-12-10. `rv/...` paths are inside rv 0.0.155's site-packages on evals-task
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`); the same files are copied to
`~/helix-context/rv-realms/` on the Mac. "Helix scrape" means `~/helix-context/` on the Mac.

TB Tasks was **archived** on 2026-12-10. This draft exists so every Helix pipeline has a profile; it is the least
likely to be used.

## Known

| Profile value | Source |
|---|---|
| `project = "tb_tasks"`, `helix_state = "archived"` | Helix scrape, `data/pipelines-page-size-100.json` |
| `environment_id`, `task_name_prefix`, `accepted_environment_ids` | `rv/realms/terminalcraft/__init__.py` (`backend_id = "terminal"`, `aliases`, `accepted_environment_ids`), `template/task.toml` |
| `required_files`, `executable` | `rv/realms/terminalcraft/__init__.py` (`task_files`, `_EXECUTABLE`, `normalize_task_dir`) |
| `managed_blocks` | `template/tests/test.sh` ("keep the reward tail below byte identical"), `terminalcraft/dockerfile-base-block-intact` in `rv/realms/terminalcraft/checks/environment.py` |
| `agent_timeout_sec`, `resources` | `template/task.toml` (900 s, "up to 18000") |
| `[metadata]` | `template/task.toml` comments, `rv/realms/terminalcraft/taxonomy.json` |
| `[tests]` | `template/tests/test.sh`, `template/tests/test_outputs.py`, `rv/realms/terminalcraft/checks/dynamic.py` (`terminalcraft_oracle_solves`, `terminalcraft_noop_fails`) |
| `[instruction]` | `template/instruction.md`; `anti_cheat_footer = false` from `rv/checks/common.py` `_ANTI_CHEAT_EXEMPT` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/terminalcraft/checks/__init__.py` `CHECKS` and `DYNAMIC_REALM_RULES`, listed by importing rv (no check was run). `warnings` are the checks with severity WARNING. |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |
| `[human.actions]` | `PIPELINE_PLAN.md` section 6 and `docs/ADDING_A_PLATFORM.md` |

## Guesses (each marked `# GUESS:` in profile.toml)

- That TB Tasks uses the terminalcraft realm (name only; rv's terminalcraft also reads Terminal-Bench task files).
- That Helix ships rv's template as is; sourcing; authoring through `helix task author`.
- That the three task.toml explanations (difficulty, solution, verification) are human-only, like Reasoning answers.
- The evaluation models, stages and READY rule: copied from SWE Multimodal without its no-media stage. Our Realm
  ladder (`realm-terminalcraft`) is Realm's, not Helix's, so it was not used.
- No blocking probe; `submit_requires` and the limits.

## Unknown until we get access

- Everything Helix-specific: the pipeline is archived, so access may never come.
- Whether Helix's TB tasks are TerminalCraft tasks or Terminal-Bench 3 tasks (rv accepts both file conventions).

## Safety note

`~/.rv` on evals-task holds another person's OpenRouter key and rv's global mode is `openrouter`: run rv judges and
probes only with an explicit `--llm-backend`.
