# helix-cyber-swe: where the values come from

`rv/...` paths are inside rv 0.0.155's site-packages on the workspace
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`).
`template/` is `rv/realms/cyberswe/template/`.

## From rv

| Profile value | Source |
|---|---|
| `environment_id`, `task_name_prefix` | `rv/realms/cyberswe/__init__.py` (`backend_id = "shield"`), `rv/realms/cyberswe/template/task.toml` |
| `required_files` | `rv/realms/cyberswe/__init__.py` `task_files` (without the legacy `tests/base_tests/`) |
| `managed_files` | `rv/realms/cyberswe/pipeline.py` `PINNED_HARNESS`, less `tests/helpers/restore_tests.py`, which the template does not ship |
| `managed_blocks` | `rv/realms/cyberswe/template/environment/Dockerfile` |
| `min_pass_to_pass`, `pass_to_pass_target`, `pass_to_pass_thin` | `rv/realms/swe/seaworthy_checks/metadata.py` (15, 100, 50), used by `rv/realms/cyberswe/seaworthy_checks/metadata.py` |
| `agent_timeout_sec` | `rv/realms/swe/seaworthy_checks/metadata.py` `AgentTimeoutInRange` (3600–7200) |
| `repo` | `rv/realms/cyberswe/seaworthy_checks/repo.py` (50 files), `rv/realms/swe/seaworthy_checks/repo.py` (10 commits), `template/AGENTS.md` (permissive licences) |
| `resources`, `[tests] verifier`, `agent_network` | `rv/realms/cyberswe/template/task.toml` |
| `[tests]` config, parsers, rules | `template/tests/config.json` and `template/AGENTS.md` |
| `[instruction]` | `rv/realms/cyberswe/seaworthy_checks/structure.py` (100 and 300 words), `template/AGENTS.md` (what it must not name) |
| `[reasoning]` | `template/reasoning.txt` (sections) and `template/AGENTS.md` |
| `[checks]` stages, `advisory`, `probe_agent` | `rv/realms/cyberswe/pipeline.py` (`pipeline()`, `ADVISORY`, `PROBE_AGENT`, `PROBE_MODEL`) |
| `[checks.rv]` ids | the pipeline `rv/realms/cyberswe/pipeline.py` builds, listed by importing it with rv's own Python (no check was run) |
| `advisory_probes` | `rv/realms/cyberswe/seaworthy_checks/probes.py` (all three are `blocking=False` in `pipeline.py`) |

## Copied from helix-swe-multimodal

`[evaluate]`, `[decide]`, `[human]` and `[human.actions]`: every platform write waits for approval, and
`dispute` and `message_agent` stay with a person.

## Guesses (each marked `# GUESS:` in profile.toml)

- That this kind uses rv's cyberswe realm (by name).
- That Helix ships rv's template unchanged, how ideas are sourced, and authoring through `helix task author`.
- The evaluation models, stages and READY rule, copied from SWE Multimodal without its no-media stage.
- No blocking probe; the human-only items beyond `instruction.md`, and `submit_requires`.

## Unknown until we get access

- Helix's own template, checks and probes for this kind, and which rv checks lag them.
- The models, attempts, pass thresholds and limits.

Run rv judges and probes only with an explicit `--llm-backend`.
