"""The swe_multimodal pipeline: Helix SWE-bench-style tasks (assist mode).

Separate from the terminalcraft (auto-mode) path on purpose, but on the *shared* infra — one
Temporal, Kafka, Postgres, API, MCP and worker process serve both. This subpackage holds only the
swe-specific business logic:

    checks   grading-ID linter + parse_log (F2P/P2P IDs the grader can see)
    ids      auto-compute FAIL_TO_PASS / PASS_TO_PASS from a base-state and gold-state test log
    dedup    pre-build duplicate gate (PR-identity ledger + rv --similarity)
    media    the five deterministic media checks (present/limits/filenames/references/safety)
    qc       local pre-submit QC (rv check + rv probe + media, names server-only gates)
    scout    merged-PR discovery (gh CLI) for the approach queue
    build    automated build (vendor repo, split PR diff, scaffold configs) to the media hold
    drafter  deterministic facts + labelled AI drafts to dev/ (never into submitted fields)
    agent    adapter: agents.run_agent -> the agent(prompt) callable the drafter takes
    run      end-to-end driver: PR -> resolve/dedup/download/assemble/oracle/qc/draft -> media hold
    runner   production docker test runner (compute_ids) + rv oracle runner for the driver

The Helix connector lives in ``pipeline_worker.platforms.helix`` (the shared connector contract),
and the swe profile in ``profiles/helix-swe-multimodal/``.

Submodules are not eagerly imported here, so ``python -m pipeline_worker.swe.checks`` runs cleanly;
import what you need, e.g. ``from pipeline_worker.swe import checks``.
"""

__all__ = ["agent", "build", "checks", "dedup", "drafter", "ids", "media", "qc", "run", "runner", "scout"]
