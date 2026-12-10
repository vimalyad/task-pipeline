# helix-cyber-swe: where the values come from

Written 2026-12-10. `rv/...` paths are inside rv 0.0.155's site-packages on evals-task
(`~/.local/share/uv/tools/realm-verifier/lib/python3.13/site-packages/`); the same files are copied to
`~/helix-context/rv-realms/` on the Mac. "Helix scrape" means `~/helix-context/` on the Mac.

## Known

| Profile value | Source |
|---|---|
| `project = "cyber_swe"`, `helix_state = "paused"` | Helix scrape, `data/pipelines-page-size-100.json` (slug, state; `icon_key` is `"shield"`) |
| realm mapping | the same file: `icon_key = "shield"` equals rv's `backend_id` for cyberswe |
| `environment_id`, `task_name_prefix` | `rv/realms/cyberswe/__init__.py` (`backend_id = "shield"`), `rv/realms/cyberswe/template/task.toml` |
| `required_files` | `rv/realms/cyberswe/__init__.py` `task_files` (without the legacy `tests/base_tests/`) |
| `managed_files` | `rv/realms/cyberswe/pipeline.py` `PINNED_HARNESS`, less `tests/helpers/restore_tests.py`, which the template does not ship |
| `managed_blocks` | `rv/realms/cyberswe/template/environment/Dockerfile` ("BEGIN realm base (do not edit)") |
| `min_pass_to_pass`, `pass_to_pass_target`, `pass_to_pass_thin` | `rv/realms/swe/seaworthy_checks/metadata.py` (15, 100, 50), used by `rv/realms/cyberswe/seaworthy_checks/metadata.py` |
| `agent_timeout_sec` | `rv/realms/swe/seaworthy_checks/metadata.py` `AgentTimeoutInRange` (3600–7200) |
| `repo` | `rv/realms/cyberswe/seaworthy_checks/repo.py` (50 files), `rv/realms/swe/seaworthy_checks/repo.py` (10 commits), `template/AGENTS.md` (permissive licences) |
| `resources`, `[tests] verifier`, `agent_network` | `rv/realms/cyberswe/template/task.toml` |
| `[tests]` config, parsers, rules | `template/tests/config.json` and `template/AGENTS.md` |
| `[instruction]` | `rv/realms/cyberswe/seaworthy_checks/structure.py` (100 and 300 words), `template/AGENTS.md` (what it must not name) |
| `[reasoning]` | `template/reasoning.txt` (sections) and `template/AGENTS.md` ("the human author writes this by hand") |
| `[checks]` stages, `advisory`, `probe_agent` | `rv/realms/cyberswe/pipeline.py` (`pipeline()`, `ADVISORY`, `PROBE_AGENT`, `PROBE_MODEL`) |
| `[checks.rv]` ids | the pipeline `rv/realms/cyberswe/pipeline.py` builds, listed by importing it with rv's own Python (no check was run) |
| `advisory_probes` | `rv/realms/cyberswe/seaworthy_checks/probes.py` (all three are `blocking=False` in `pipeline.py`) |
| `[difficulty] rv_guidance` | `template/AGENTS.md` (Realm's bar, kept for reference only) |
| `[human.actions]` | `PIPELINE_PLAN.md` section 6 and `docs/ADDING_A_PLATFORM.md` (writes under someone's account wait for approval) |
| `study_*`, `ai_drafts = false` | `PIPELINE_PLAN.md` section 6, same as `helix-swe-multimodal` |

## Guesses (each marked `# GUESS:` in profile.toml)

- That Cyber SWE uses the cyberswe realm at all (strong evidence, but not confirmed).
- That Helix ships rv's template as is. For SWE Multimodal it ships a newer one without `AGENTS.md` and the reasoning file.
- Sourcing (seeded ideas), duplicate checks, authoring through `helix task author`.
- The evaluation models, stages and READY rule: copied from SWE Multimodal without its no-media stage.
- No blocking probe.
- The Helix-side human-only items, `submit_requires`, and the limits.

## Unknown until we get access

- Helix's own template for this pipeline, and which rv 0.0.155 checks lag it. For SWE Multimodal, rv fails accepted
  tasks on `repo-has-enough-commits`, `task-id-is-realm-id` and `reasoning-filled-out`; the same checks exist here.
- Helix's check list for this pipeline, which checks block, and which probes block.
- The Cheap and Frontier models, their attempts and the pass thresholds.
- The Metadata (Reasoning) questions, whether `reasoning.txt` survives, and the peer-review questions.
- Claim limits, trainer hours, budgets, and whether seeded ideas exist.

## Safety note

`~/.rv` on evals-task holds another person's OpenRouter key and rv's global mode is `openrouter`. This realm's probes
default to an OpenRouter model, so run rv judges and probes only with an explicit `--llm-backend`.
