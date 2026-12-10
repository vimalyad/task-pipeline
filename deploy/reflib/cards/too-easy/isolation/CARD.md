---
id: isolation
title: Isolation-level audit of list-append traces
category: too-easy
tier: NONE_TOO_EASY
domain: Software / Databases
status: negative example
data_sourcing_step: 3
source: ~/evals/tasks/archive/iterations/sw-isolation-level-audit-l1-v1 (legacy-isolation v1)
---

# Isolation-level audit (TOO EASY)

**What it asked.** Decide which of read committed, snapshot isolation and serializability each recorded list-append trace from
a failover drill is consistent with.

## Tier results (Daytona pre-screen)
Luna 2/4, Haiku 4/4 (6/8 combined). **Failed Easy** (above 5/8 and Haiku above 3/4). The two Luna fails were a MILP timeout
(120 s case limit) and a syntax error; no task defect.

## Why it was too easy (manager review)
The trace collector's property makes the took-effect set and every key's version order directly readable, so the textbook
dependency-graph checker (the Elle pipeline: recover orders from list prefixes, build ww/wr/rw edges, classify cycles) passes in
4 to 9 minutes. The design critic had warned that strong models know this pipeline and that hiding the words "dependency graph"
does not hide it. More decoys or larger traces would not help.

## What to avoid
- A problem whose standard published algorithm solves it once the data is parsed.
- Supplying the property that removes the inference (here: readable version orders).

## Data source
Synthetic seeded traces (`dev/generate.py`, z3 for truth). Step 3, no justification.

Files here: `instruction.md` and `task.toml` of the laddered version only.
