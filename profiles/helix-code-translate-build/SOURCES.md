# helix-code-translate-build: where the values come from

Written 2026-12-10. `rv/...` paths are inside rv 0.0.155's site-packages on evals-task
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`); the same files are copied to
`~/helix-context/rv-realms/` on the Mac. "Helix scrape" means `~/helix-context/` on the Mac.

## Known

| Profile value | Source |
|---|---|
| `project = "code_translate_build"`, `helix_state = "active"` | Helix scrape, `data/pipelines-page-size-100.json` |
| `environment_id`, `task_name_prefix` | `rv/realms/repotranslate/__init__.py` (`backend_id = "sycamore"`), `template/task.toml` |
| `required_files` | `rv/realms/repotranslate/__init__.py` `task_files` |
| `managed_files = []` | `rv/realms/repotranslate/__init__.py` (no pinned harness; `template/tests/test.sh` is a stub) |
| `agent_timeout_sec`, `resources`, `allow_internet` | `template/task.toml` |
| `[metadata]` | `rv/realms/repotranslate/checks.py` (`pipeline-task-type`, `source-target-metadata-present`), `template/task.toml`, `template/AGENTS.md` |
| `[tests]` | `template/tests/config.json`, `template/AGENTS.md`, `checks.py` (`_OFFLINE_FLAGS`, `source-target-paths-absolute`) |
| `[instruction]` | `template/instruction.md` and `template/AGENTS.md` |
| `[checks.rv]` ids | `rv/rules.py` `BASE_RULES` and `RL_RULES`, `rv/checks/common.py` `BASE_CHECKS`, `rv/realms/repotranslate/checks.py` `CHECKS`, listed by importing rv (no check was run) |
| `[checks.rv] probes`, `advisory_probes` | `rv/realm.py` `BaseRealm.build_probes` |
| `[human.actions]` | `PIPELINE_PLAN.md` section 6 and `docs/ADDING_A_PLATFORM.md` |

## Guesses (each marked `# GUESS:` in profile.toml)

- That Code Translate Build uses the repotranslate realm. This is the weakest mapping of the six: it rests on the name
  alone ("translate", and a `build_cmd` in rv's config).
- That Helix ships rv's template as is (and keeps `AGENTS.md`); sourcing; authoring through `helix task author`.
- That the person writes `instruction.md`, and the other Helix-side human-only items.
- The evaluation models, stages and READY rule: copied from SWE Multimodal without its no-media stage.
- No blocking probe; `submit_requires` and the limits.

## Unknown until we get access

- Whether this pipeline is repository translation at all, and which language pairs it wants.
- Helix's template, checks and probes, and which rv checks lag it.
- The Cheap and Frontier models, attempts and thresholds.
- The Metadata questions, the review questions, the limits, and whether seeded ideas exist.

## Safety note

`~/.rv` on evals-task holds another person's OpenRouter key and rv's global mode is `openrouter`: run rv judges and
probes only with an explicit `--llm-backend`.
