"""The swe_multimodal pipeline: Helix SWE-bench-style tasks (assist mode).

One implementation, two front ends: the SweBuild activity behind POST /api/swe/build (the dashboard) and the
`pipeline helix` command (swe.cli) run the same driver and modules. Separate from the terminalcraft (auto-mode) path,
but on the shared infra -- one Temporal, Kafka, Postgres, API, MCP and worker process serve both.

    run        the driver: resolve -> dedup -> task folder -> assemble -> oracle -> qc -> study facts -> media hold
    activity   the Temporal activity around run (events, heartbeats)
    build      template scaffold, vendor, PR split, configs, F2P/P2P with fix rounds, P2P growth, docstrings
    patches    split a PR diff into gold, test and dropped (changelog) patches
    dockerfile the task Dockerfile: the template's realm blocks byte for byte plus the task's own steps
    harness    build the task image and run the realm grading harness (tests/test.sh) in Docker, no network
    runner     production test runner (harness) and the Harbor oracle for the driver
    ids        FAIL_TO_PASS / PASS_TO_PASS from base and gold runs (flaky tests drop out)
    checks     grading-ID linter + parse_log over the task's own tests/log_parsers.py
    qc         rv check stage by stage with waivers, media checks, opt-in judges/probes, the oracle
    media      the deterministic media checks (present/limits/filenames/references/safety)
    capture    scripted media capture in a network-less container, accepted only after a person's review
    prescreen  Harbor on Daytona with Bedrock models only, under the profile's budget
    study      study facts and drafts outside the task, never uploaded
    desk       what is left for the person, with evidence
    dedup      pre-build duplicate gate (PR-identity ledger + rv --similarity)
    scout      merged-PR discovery (gh CLI); ideas ranks the platform's seeded ideas
    engines    authoring engines (gateway Claude Code, or a recorded helix author session, approve-gated)
    agent      adapter: agents.run_agent -> the agent(prompt) callable the study drafts take
    github     read-only GitHub metadata with a cache
    cli        `pipeline helix ...`

The Helix connector lives in ``pipeline_worker.platforms.helix`` (the shared connector contract), and the profile in
``profiles/helix-swe-multimodal/``. Submodules are not eagerly imported here; import what you need.
"""

__all__ = ["activity", "agent", "build", "capture", "checks", "cli", "common", "dedup", "desk", "dockerfile", "engines",
           "github", "harness", "ideas", "ids", "media", "patches", "prescreen", "qc", "run", "runner", "scout",
           "study"]
