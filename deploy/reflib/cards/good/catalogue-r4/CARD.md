---
id: catalogue-r4
title: Catalogue recovery from an etcd fault drill (revision r4 of Realm task 11605)
category: good
tier: HARD
domain: Software / Backend & Distributed Systems
status: current
data_sourcing_step: 2
source: ~/evals/tasks/active/catalogue-r4 (pipeline family catalogue-r4, imported)
---

# Catalogue recovery from an etcd fault drill (r4)

**What it asks.** A program that recovers a library consortium's official month-end holdings (rows, copies, copies per location,
SHA-256 digest per close) from what a three-member etcd 3.6.17 cluster left behind after a scripted fault drill: each member's
WAL volume, the server logs, an online holdings export and the month-close job log. Closes that the surviving evidence cannot
determine must be reported as `unresolved`. Deliverable: `/app/output/solve.py BUNDLE_DIR OUTPUT.json`, judged on six bundles.

## Tier results (Daytona pre-screen, reward == 1)
| Model | Passes | Job |
|---|---|---|
| oracle | 1/1 | cat-r4-oracle |
| GPT-6 Luna | 0/4 | cat-r4-luna |
| Claude Haiku 5.5 | 2/4 | cat-r4-haiku |
| GPT-6.1 Sol | 1/8 | cat-r4-sol |
| Claude Opus 5.5 | 1/4 | cat-r4-opus |

**Final tier: HARD.** Easy holds at 2/8 combined (each model at most 3/4); Sol 1/8 (at most 4) unlocks Opus; Opus 1/4 (at most 2).
Built outside the pipeline; imported as family `catalogue-r4` (v1).

## Why it landed there
Several real mechanisms interact and none is named in the assignment: the solver must read etcd WAL segments without etcd (frame
layout, chained CRC-32C, raft entries and HardStates, protobuf requests); a deposed leader's segment still holds requests it
appended while cut off, later replaced at the same indexes; the old leader of the last partition holds the unacknowledged month
close past its commit index; after a rolling disk swap no member has the start of the history, so the first surviving revision
must be anchored through the close job's acknowledgements or the export's mod_revisions; re-sent transactions whose compares no
longer hold are committed entries that take no revision (counting entries gives wrong revisions); export blocks were read at
different revisions, some from a cut-off member. Closes before the surviving history are `unresolved`. Ground truth comes from
etcd's own MVCC history (a watch from revision 1 taken before the loss), independent of any solver.

## QC findings (pipeline QC, v1 pre-ladder: HOLD, 1 FAIL area, 4 required fixes)
- verifier: `tests/assessor.py` accepted an unresolved close without inspecting its other fields (fabricated figures passed).
- prompt_quality: "acknowledged history" and "determined" were ambiguous; the verifier rejected integral floats for counts.
- verifier: the determinacy of each unresolved close rested on a lost-write threshold, not a proof.
- scope_fairness: the reference relies on a received snapshot superseding an uncommitted suffix; the docs did not explain it.

## Micro1 feedback (Realm task 11605, history in `GET /api/families/catalogue-r4/micro1`)
Attempt 1 was the ORIGINAL package (`superseded/catalogue-recovery-r3`): hosted oracle 1.00, Scope PASS, **Realism Tier 3**
(blocks stage 1), outcome `rework_requested`. Realism findings, both answered by r4:
1. "Evidence must be captured from an actual replicated system during a documented fault drill, including the system's own
   records of committed/applied updates." r4: every byte of evidence was written by a real etcd cluster during a recorded drill.
2. "Verifier requires an exact month-end digest in every case; solver should be able to report an unresolved close when
   surviving records are insufficient." r4: closes the history does not determine are graded as `unresolved`.
r4 is not resubmitted yet: it still needs the human-written instruction.md and docs, and an rv package.

## What made it hard
Real system artefacts with real failure behaviour (not a generator's idea of it), mechanisms that only show in combination,
an anchoring problem with no direct field to read, and an honest `unresolved` answer that a confident wrong solver cannot fake.

## What to avoid (learned here)
- Generated "failure artefacts" when a real system can be run and captured (Realism Tier 3 on the original).
- Requiring an exact answer where the evidence may not determine it; give an `unresolved` option and grade it strictly
  (reject any figures attached to an unresolved close).
- Undefined terms in the assignment ("acknowledged", "determined") and unstated type rules (integers vs integral floats).
- Recovery semantics the tests depend on but the documents never state.

## Data source and licence (data sourcing rule: step 2 on top of step 1)
- Holdings: Seattle Public Library, Library Collection Inventory, monthly snapshots, https://data.seattle.gov/d/6vkj-f5xf,
  Public Domain. Code list: SPL ILS Data Dictionary, https://data.seattle.gov/d/pbt3-ytbc, Public Domain.
- Protocol definitions: `.proto` files of etcd v3.6.17 and go.etcd.io/raft v3.6.0, Apache-2.0 (licence shipped with them).
- Evidence: captured from a real etcd 3.6.17 cluster in a scripted fault drill (partitions, SIGKILL, SIGSTOP, disk swaps;
  harness in `~/evals/research/etcd-drill`); the sync job writes the real SPL month-to-month changes as guarded transactions.

## Package
`task/` is the full package (task.toml author fields and task_id blanked in this copy; large drill captures replaced by
`*.POINTER.md` if over the size cap). `dev/` holds the drill tooling, truth builder and the alternative/wrong/shortcut solvers.
