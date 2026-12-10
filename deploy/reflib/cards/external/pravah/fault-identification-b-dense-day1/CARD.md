---
id: pravah-fault-identification-b-dense-day1
title: Pravah sample: fault-identification-b-dense-day1
category: external
tier: NONE_ZERO_PASS
domain: Power distribution networks
status: external reference only - never copy
data_sourcing_step: n/a (vendor data)
source: ~/evals/research/external/pravah-samples/fault-identification-b-dense-day1 (family ext-pravah-fault-identification-b-dense-day1, tested only)
---

# Pravah sample `fault-identification-b-dense-day1` (external)

**REFERENCE ONLY - NEVER COPY. Learn the pattern; never copy questions, data, cases, verifiers, solvers or wording.** This is another vendor's task. Nothing from it (network, data, questions, answers, grading) may appear in our tasks.

**What it asks.** Decide whether a fault happened in network B in the last hour of the day, using dense metering.

## Results (Daytona, oracle + Luna + Haiku only; continuous reward, counted as a pass when reward >= 0.8)
Luna 0/4, Haiku 0/4. Recorded tier: NONE_ZERO_PASS. Imported as family `ext-pravah-fault-identification-b-dense-day1` (tested outside the pipeline).

## Why
The score is the mean of four parts (final answer plus pathway questions) on a GIS network of 10k-21k nodes with hourly data; with pass = reward >= 0.8 no attempt passed. Our approach review notes labels that are partly not identifiable (split-phase LL vs LLG, balanced LLL vs LLLG; phase attribution near chance) and, for fault identification, that the final yes/no answer alone was solved 4/4 by Luna and Haiku while the composite score failed.

## Not TerminalCraft-compatible as is
Fractional reward (not binary), vendor data with no stated redistribution licence, answer files instead of a program over hidden
cases. Our own power-distribution approaches (queue items 1-4, `~/evals/approaches/pravah-ieee-sim-2026-11-28.md`) use the public
IEEE test feeders in OpenDSS instead (data sourcing step 1) and borrow only the kind of problem.

## Data source and licence
Pravah's simulated networks and readings. No licence stated in the package: treat as not redistributable.
