---
id: mycelium-notes
title: Notes on the MYCELIUM paper (Pravah, arXiv 2609.33120)
category: external
tier: n/a
domain: Power distribution networks
status: external reference only - never copy
data_sourcing_step: n/a
source: ~/evals/approaches/pravah-ieee-sim-2026-11-28.md, section 2
---

# MYCELIUM paper notes (external)

**REFERENCE ONLY - NEVER COPY. Learn the pattern; never copy questions, data, cases, verifiers, solvers or wording.**

*MYCELIUM: A Generalizable Cross-Grid Multi-Task Model for Electrical Distribution Systems*, Zhengyang Wei (Stanford and Pravah),
Shourya Bose, Helgi Hilmarsson, Elena Carnio, Dhruv Suri (Pravah). arXiv 2609.33120. The PDF lives on the taskgen machine
(`~/pravah-grid-tasks/docs/research/mycelium_paper/`), not here.

## What it is
One heterogeneous graph transformer for state estimation, phase attribution, switch state and fault diagnosis (normal or
LG/LL/LLG/LLL/LLLG with conditional localisation), from a typed equipment graph plus 24 hourly masked measurements; faults injected
only at the last step. Data: public feeders (SMART-DS, EPRI ckt5/7/24, the IEEE test feeders, D-Suite, Iowa 240/296, European LV)
plus procedurally generated feeders, all simulated in OpenDSS (98,799 cases, 479k sensor-policy samples); 7 sensor policies.

## Results that matter for task design
- Exact fault localisation 0.196 pooled (0.50 clean to 0.10 sparse); type accuracy 0.72.
- Phase attribution 0.40 on the benchmark, tying a simple correlation matcher (0.40-0.42), near chance (0.33).
- Detection F1 of 1.0 is not a hardness signal: about 72 % of benchmark windows are faults, so "always fault" scores well.

## Ideas we use (patterns only)
- Identifiability first: record whether each answer is identifiable; allow `unresolved` only where it is not.
- Check trivial baselines (always-fault, correlation matcher) against every hidden-case family before shipping; balance classes.
- Our own feasibility work: with unknown fault resistance, the head fault-current magnitude matches 89 of about 130 buses within
  3 % on the IEEE 123-bus feeder, so location must come from topology plus event evidence; a naive AMI-voltage correlation
  phase matcher gets 0.92/0.86 on the 13-bus but 0.36/0.40 (chance) on the 123-bus feeder.
