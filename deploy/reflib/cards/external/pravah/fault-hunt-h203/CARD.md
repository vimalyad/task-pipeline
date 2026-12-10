---
id: pravah-fault-hunt-h203
title: Pravah sample: fault-hunt-h203
category: external
tier: NONE_TOO_EASY
domain: Power distribution networks
status: external reference only - never copy
data_sourcing_step: n/a (vendor data)
source: ~/evals/research/external/pravah-samples/fault-hunt-h203 (family ext-pravah-fault-hunt-h203, tested only)
---

# Pravah sample `fault-hunt-h203` (external)

**REFERENCE ONLY - NEVER COPY. Learn the pattern; never copy questions, data, cases, verifiers, solvers or wording.** This is another vendor's task. Nothing from it (network, data, questions, answers, grading) may appear in our tasks.

**What it asks.** Locate a distribution feeder fault from real-device evidence and flag untrustworthy records

## Results (Daytona, oracle + Luna + Haiku only; continuous reward, counted as a pass when reward >= 0.8)
Luna 4/4, Haiku 4/4. Recorded tier: NONE_TOO_EASY. Imported as family `ext-pravah-fault-hunt-h203` (tested outside the pipeline).

## Why
One feeder, one answer file (tripped device, fault type, phases, patrol order, suspect records); the evidence points at the answer once the device register and event exports are cross-checked, so weak models solve it.

## Not TerminalCraft-compatible as is
Fractional reward (not binary), vendor data with no stated redistribution licence, answer files instead of a program over hidden
cases. Our own power-distribution approaches (queue items 1-4, `~/evals/approaches/pravah-ieee-sim-2026-11-28.md`) use the public
IEEE test feeders in OpenDSS instead (data sourcing step 1) and borrow only the kind of problem.

## Data source and licence
Pravah's simulated networks and readings. No licence stated in the package: treat as not redistributable.
