---
id: receipts
title: Triage of real Jepsen etcd client histories
category: good
tier: EASY
domain: Software / Backend & Distributed Systems
status: submittable (2026-11-28_v1)
data_sourcing_step: 1
source: ~/evals/tasks/ready/2026-11-28_v1/easy__receipts (legacy-receipts v2 = receipts-r2); also the pipeline template's origin
---

# Receipts: Jepsen history triage (EASY)

**What it asks.** For real etcd client histories: a consistency verdict, the first impossible line, all minimal sets of
out-of-contact members that explain the record, and the fate of every unanswered request under each set; exact, 40 held-out
records in ten inputs.

## Tier results (Daytona pre-screen)
Luna 1/4 (job `receipts-r2-luna-4`), Haiku 3/4 (`receipts-r2-haiku-2`), Sol 8/8 (`receipts-r2-sol-1`). Opus not run.
**Final tier: EASY.**

## Why it landed there
The consistency model is specified in two prose documents ("treat those two as the contract"); once read correctly, a forward
search with dominance pruning is a well-known construction, and Sol built it every time. The one consequence that changes about
one run in ten (an out-of-contact member answers only after applying its own last write) is discoverable from the triage log.

## QC findings
No pipeline QC review recorded.

## Micro1 feedback
None recorded in the pipeline. task.toml task_id 11525 (the identity the pipeline template had to scrub, G30).

## What made it hard (for Luna and Haiku)
State explosion from unanswered requests, the need for every minimal group (not one), and exact output.

## What to avoid (learned here)
- A fully specified model handed over as "the contract": strong models implement it directly.
- A worked triage log that demonstrates the subtle consequence (a deliberate backstop that also lowers difficulty).
- Prose technical documents written by an AI (Micro1 authorship rule): `docs/rig.md` and `docs/store.md` need a human author.

## Data source and licence (data sourcing rule: step 1)
Porcupine `test_data/jepsen/`, https://github.com/anishathalye/porcupine (commit 97cd067d), MIT. The histories originate from
the linearizability-checker work (Horn & Kroening), whose repository has no licence file GitHub recognises; the copy used is
Porcupine's MIT-licensed redistribution. Prefixes of a fourth run are cut by a seeded generator (`dev/generate.py`, seed 20261128).
