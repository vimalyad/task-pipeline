---
id: catalogue-recovery-r3
title: Catalogue recovery from generated replicated-journal archives (original 11605 package)
category: superseded
tier: EASY
domain: Software / Backend & Distributed Systems
status: superseded by good/catalogue-r4 (Realm Realism Tier 3)
data_sourcing_step: 1
source: ~/evals/tasks/ready/2026-11-28_v1/easy__catalogue-recovery (legacy-catalogue v3 = catalogue-r3)
---

# Catalogue recovery, original package (EASY, SUPERSEDED by catalogue-r4)

**Superseded.** Submitted to Realm as task 11605 (attempt 1): hosted oracle 1.00, Scope PASS, **Realism Tier 3** with two
findings (the evidence must be captured from an actual replicated system during a documented fault drill; the verifier must
allow an unresolved close when the surviving records are insufficient), outcome `rework_requested`. `good/catalogue-r4`
answers both. Read this card for what Realm rejected; use r4 as the positive example.

**What it asks.** Rebuild a library index's official month-end holdings from an online export and the archived journals of its
three `indexd` nodes after all state volumes were lost.

## Tier results (Daytona pre-screen)
Luna 0/4, Haiku 3/4, Sol 7/8 (jobs `catalogue-r3-{luna,haiku,sol}-1`); Opus not run. **Final tier: EASY.**
History: v1 `software__catalogue-recovery`; v2 `catalogue-r2` Luna 2/4, Haiku 2/4, Sol 8/8 ("too direct: the notes state the
protocol facts plainly"); v3 `catalogue-r3` added a short-lived leader that was behind and a block read mid-change: Sol 7/8.

## Why it landed there
Both r3 mechanisms fall to the same move: reconcile against the shelf-audit and month-close figures in the acknowledged history
and try both readings. Strong models do exactly that.

## QC findings
No pipeline QC review recorded. Micro1 Realism Tier 3 (above).

## What to avoid (learned here)
- A custom, invented journal format with generated failure layouts: realism reviewers want a real system's own records.
- An exact digest required for every close, even where the surviving records cannot determine it.
- Operating notes that state the protocol facts plainly (r2: Sol 8/8).
- Control totals in the data that let a solver reconcile every ambiguity by trial (r3: Sol 7/8).

## Data source and licence (data sourcing rule: step 1 data, seeded failure layer)
Seattle Public Library Library Collection Inventory (https://data.seattle.gov/d/6vkj-f5xf) and ILS Data Dictionary
(https://data.seattle.gov/d/pbt3-ytbc), Public Domain. Every graded number is real; the journals, export blocks and failure
artefacts are a seeded transformation (`dev/generate.py`). Under today's rule step 2 (capture a real system) was possible, which
is what r4 did.
