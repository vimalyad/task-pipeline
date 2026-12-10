"""Writes the reference library's cards and INDEX.md into <out>/ (the packages are copied on the workspace by build_reflib.py)."""
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
NEVER = "REFERENCE ONLY - NEVER COPY. Learn the pattern; never copy questions, data, cases, verifiers, solvers or wording."


def card(rel, fm, body):
    p = OUT / rel / "CARD.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    head = "---\n" + "\n".join(f"{k}: {v}" for k, v in fm.items()) + "\n---\n\n"
    p.write_text(head + body.strip() + "\n", encoding="utf-8", newline="\n")


# ----------------------------------------------------------------------------------------------------------------- good
card("good/catalogue-r4", dict(id="catalogue-r4", title="Catalogue recovery from an etcd fault drill (revision r4 of Realm task 11605)",
     category="good", tier="HARD", domain="Software / Backend & Distributed Systems", status="current",
     data_sourcing_step=2, source="~/evals/tasks/active/catalogue-r4 (pipeline family catalogue-r4, imported)"), """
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
""")

card("good/flyby", dict(id="flyby", title="NEO flyby astrometry recovery with wrong station clocks", category="good", tier="MEDIUM",
     domain="Science / Physics", status="submittable (2026-11-28_v1)", data_sourcing_step=3,
     source="~/evals/tasks/ready/2026-11-28_v1/medium__phys-flyby-astrometry-recovery (legacy-flyby v1)"), """
# NEO flyby astrometry recovery (MEDIUM)

**What it asks.** From multi-station optical astrometry of a small asteroid over the nights before a close Earth pass, produce
the recovery pointings, the close-approach distance and time, and the list of stations whose clocks were wrong (with offsets).
`python solve.py INPUT.json OUTPUT.json`, six hidden campaigns.

## Tier results (Daytona pre-screen)
Luna 1/4, Haiku 3/4, Sol 0/8, Opus 4/4 (jobs `phys-flyby-astrometry-recovery-l1-{luna,haiku,sol,opus}-1`).
**Final tier: MEDIUM.** Easy met (4/8 combined, each at most 3/4); Sol 0/8; Opus 4/4 exceeds the Hard limit of 2/4.

## Why it landed there
Weak models and Sol fail on the coupling between the orbit and the clock question (a clock error shows only along the sky
motion; a common clock shift is almost absorbed by the orbit; a constant catalogue shift on the fast final night looks like a
clock error). Opus solved all four: once the physics (three-body field, light time, topocentric parallax) is modelled
correctly, a penalised stepwise search over per-station terms is a standard estimation route. Closest call: one Luna attempt
missed the clock tolerance by 0.007 s; counted as a pass the tier would be unchanged.

## QC findings
No pipeline QC review recorded (built before the QC stage).

## Micro1 feedback
None recorded in the pipeline (task.toml carried task_id 11525, the template's id).

## What made it hard
Non-separable estimation (orbit and clocks), a decoy (catalogue offset) that mimics the target fault, tight but fair
tolerances (5 arcsec, 0.3 %, 30 s, 0.3 s), and truth from an independent forward model (joint four-body integration).

## What to avoid (learned here)
- A closed synthetic "model world" that a strong model can reproduce exactly: Opus 4/4.
- Fully synthetic data without a recorded reason (today's data sourcing rule requires real astrometry first, e.g. a real
  archive with a commercial licence, or a stated reason why none fits).

## Data source and licence (data sourcing rule: step 3, no justification recorded - written before the rule)
Fully synthetic, seeded generator `dev/generate.py` with determinacy gates; invented station codes. Design reference only:
Farnocchia et al. (open access) for the realism of clock and catalogue effects. No external data shipped.
""")

card("good/tomography", dict(id="tomography", title="Three-camera particle tomography with a late-armed and a moved camera",
     category="good", tier="MEDIUM", domain="Science / Physics", status="submittable (2026-11-28_v1)", data_sourcing_step=1,
     source="~/evals/tasks/ready/2026-11-28_v1/medium__tomography (legacy-tomography v2 = tomography-r2)"), """
# Multi-view particle tomography (MEDIUM)

**What it asks.** Reconstruct 3-D tracer positions per exposure from real three-camera blob lists and calibration-target points
of a flow rig, for sessions where one camera may be armed late (frame numbers lag) and/or moved after calibration.

## Tier results (Daytona pre-screen)
Luna 2/4, Haiku 0/4, Sol 2/8, Opus 4/4 (jobs `tomography-r2-{luna-2,haiku-2,sol-1,opus-1}`). **Final tier: MEDIUM.**
Easy met (2/8); Sol 2/8; Opus 4/4 exceeds the Hard limit.
Earlier version v1 (`engineering__particle-tomography`, synthetic four-relay bead coupons): Luna 0/4, Haiku 4/4 (fails Easy).

## Why it landed there
The solver must notice from match statistics and the rig notes that same-numbered frames are not simultaneous, find the camera
pair that still agrees with the calibration, and re-register the third camera from the tracers themselves without letting the
lab frame drift, for any camera. Opus found that route every time; the weaker models trusted calibration or frame numbers.

## QC findings
No pipeline QC review recorded. Builder's own audit: an earlier scenario let `wrong.py` (constant image offset) pass 6/6, so
it did not separate a real re-registration from a shift; fixed before the ladder.

## Micro1 feedback
None recorded in the pipeline (task.toml task_id 11522).

## What made it hard
Real measurement data with a realistic acquisition fault the assignment never names, two interacting faults (timing and
geometry), and truth from the dataset authors' published camera model by exhaustive triple enumeration (independent route).

## What to avoid (learned here)
- A wrong approach that passes every hidden case means the cases do not separate the mechanism: check it before the ladder.
- Synthetic stand-in data (the v1 bead coupons) was too easy for Haiku and less realistic.

## Data source and licence (data sourcing rule: step 1, with a seeded scenario layer)
MyPTV example experiment, https://github.com/ronshnapp/MyPTV (commit c234db7a), MIT (Copyright (c) 2022 Ron Shnapp), licence
text kept in `dev/source/LICENSE_MyPTV`. Real and untouched: calibration rows, blob rows, motion. Seeded per case
(`dev/generate.py`): calibration subset, late arming, lost tail, moved camera.
""")

card("good/worldmodel", dict(id="worldmodel", title="Battery pack world model: forecast alternative load plans per stand",
     category="good", tier="MEDIUM", domain="ML / Training & Fine-tuning", status="submittable (2026-11-28_v1)",
     data_sourcing_step=1, source="~/evals/tasks/ready/2026-11-28_v1/medium__battery-world-model (legacy-worldmodel v2 = worldmodel-r2)"), """
# Battery world model (MEDIUM)

**What it asks.** Learn each cycling stand's pack dynamics from its logged missions (30 s slots: one voltage check, one
temperature, one energy total), forecast voltage, temperature and energy under alternative mission plans, and choose an
admissible plan, within 120 s per stand.

## Tier results (Daytona pre-screen)
Luna 0/4, Haiku 1/4, Sol 1/8, Opus 3/3 (fourth attempt cancelled, unscored). Jobs `worldmodel-r2-{luna,haiku,sol,opus}-1`.
**Final tier: MEDIUM** (Opus above 2/4).
Earlier version v1 (`ml__filtration-world-model`, a water-filtration framing): 6 provider-block findings; reframed to batteries.

## Why it landed there
Hidden states (charge, two relaxation branches, temperature-dependent resistance) and drift with age defeat "last reading is the
state" and stationary fits; Opus fitted a grey-box model per stand and estimated the start state, which is the intended route.

## QC findings
No pipeline QC review recorded.

## Micro1 feedback
None recorded in the pipeline (task.toml task_id 11523).

## What made it hard
Counterfactual forecasting from logs with hidden state, matched-history pairs that need different forecasts, archive drift,
cropped histories, and a run-time limit.

## What to avoid (learned here)
- Life-science or water-treatment framing: Claude Haiku's safety filter blocked the filtration version (6 provider blocks).
- Truth from a simulator calibrated on real data is weaker evidence than held-out real measurements; say so plainly.

## Data source and licence (data sourcing rule: step 1 for calibration, seeded twin for the truth)
NASA / UCF Randomized and Recommissioned Battery Dataset, https://data.nasa.gov/dataset/randomized-and-recommissioned-battery-dataset,
archive `LICENSE.txt` = MIT (c) 2019 PML @ UCF; catalogue entry lists U.S. Government works. A 12.7 MB real slice is in
`dev/real/`. Truth comes from a seeded twin (`dev/twin.py`, RK4) whose parameters are the real fits aged with the real fade
rates; the HOLD setting and the 30 s slot are synthetic. The gap (no real data can give alternative plans from one state) is
stated in `dev/NOTES.md`.
""")

card("good/delayed", dict(id="delayed", title="Settled quarterly charge-offs from a ledger whose outcomes are still arriving",
     category="good", tier="EASY", domain="ML / Evaluation (loan servicing statistics)", status="submittable (2026-11-28_v1)",
     data_sourcing_step=1, source="~/evals/tasks/ready/2026-11-28_v1/easy__delayed-outcomes (legacy-delayed v2 = delayed-r2)"), """
# Delayed outcomes on SBA loans (EASY)

**What it asks.** Book a quarter's settled charge-off count and gross amount per reporting line and for the portfolio from a
servicing-ledger extract taken on an as-of date, while postings still arrive and some will be withdrawn.

## Tier results (Daytona pre-screen)
Luna 1/4, Haiku 3/4, Sol 8/8 (job `delayed-r2-sol-1`: 7 passes and 1 infrastructure error "NVM failed to load", replaced by 1
pass in `delayed-r2-sol-2`). Opus not run. **Final tier: EASY** (Sol above 6/8, so not Medium).
Earlier version v1 (`statistics__delayed-outcomes`) was framed on patients/triage and moved to loan servicing.

## Why it landed there
The mechanisms (de-duplication, posting-day clock, right-truncated delay law per channel and counsel tier, censored withdrawal
times) are standard survival-analysis moves that Sol assembles reliably once the data dictionary describes the ledger.

## QC findings
No pipeline QC review recorded. Gate audit: the auditor removed one data-dictionary sentence that named the duplicate-row fault.

## Micro1 feedback
None recorded in the pipeline (task.toml task_id 11526-r2).

## What made it hard (for Luna and Haiku)
Several estimators needed at once, channels that only exist for the last months, and a portfolio mix that shifts between
closes so pooled or calendar-day shortcuts fail on some cases.

## What to avoid (learned here)
- Statistical answers within tolerance: seeds had to be selected so that the reference landed inside tolerance (it exceeded it
  in some candidate seeds before the tolerances were widened). A valid solver can disagree with the truth.
- Documentation that names the fault to look for.
- Textbook estimator pipelines: strong models know product-limit and Kaplan-Meier well.

## Data source and licence (data sourcing rule: step 1, with a seeded posting layer)
U.S. Small Business Administration 7(a)/504 FOIA data, https://data.sba.gov/en/dataset/7-a-504-foia: dataset page "U.S.
Government Works", resource pages "Other (Public Domain)". The truth is computed from the real rows only (real ChargeOffDate and
GrossChargeOffAmount). The posting layer (delays, withdrawals, re-sent files) is a documented seeded transformation
(`dev/generate.py`, numpy 2.2.6); NOTES states no public dataset carries posting timestamps.
""")

card("good/receipts", dict(id="receipts", title="Triage of real Jepsen etcd client histories", category="good", tier="EASY",
     domain="Software / Backend & Distributed Systems", status="submittable (2026-11-28_v1)", data_sourcing_step=1,
     source="~/evals/tasks/ready/2026-11-28_v1/easy__receipts (legacy-receipts v2 = receipts-r2); also the pipeline template's origin"), """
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
""")

card("superseded/catalogue-recovery-r3", dict(id="catalogue-recovery-r3", title="Catalogue recovery from generated replicated-journal archives (original 11605 package)",
     category="superseded", tier="EASY", domain="Software / Backend & Distributed Systems",
     status="superseded by good/catalogue-r4 (Realm Realism Tier 3)", data_sourcing_step=1,
     source="~/evals/tasks/ready/2026-11-28_v1/easy__catalogue-recovery (legacy-catalogue v3 = catalogue-r3)"), """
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
""")

# ------------------------------------------------------------------------------------------------------------- too easy
card("too-easy/ranker", dict(id="ranker", title="Legacy lexical ranker parity (BM25 configuration recovery)", category="too-easy",
     tier="NONE_TOO_EASY", domain="ML / Information Retrieval & Ranking", status="negative example", data_sourcing_step=3,
     source="~/evals/tasks/archive/iterations/ml-legacy-ranker-parity-l1-v1 (legacy-ranker v1); rebuild ml-legacy-ranker-parity-l1 never laddered"), """
# Legacy ranker parity (TOO EASY)

**What it asked.** Reproduce the exact top-ten rankings of a retired sharded lexical search cluster whose similarity
configuration was lost, from its ingest archive, write history, stored norms and a scored query log.

## Tier results (Daytona pre-screen)
Luna 4/4, Haiku 4/4 (8/8 combined). **Failed Easy (too easy).** All passes genuine: none of the submitted programs touched
private or verifier paths; each finished in about 5 to 12 minutes.

## Why it was too easy (manager review)
About 16 hidden readings (deleted-but-unmerged documents in N, quantised norms, average length source, per-shard vs cluster
statistics, k1, b), and each one is confirmable at once against the 6-digit logged scores. A solver tries a reading, checks the
log, keeps it. Adding more binary switches does not change that structure.

## What to avoid
- Exact logged outputs that act as an oracle for every hidden convention independently.
- Difficulty as a pile of conventions of a well-known formula (Lucene BM25).
- Fully synthetic data with no reason recorded.

## Data source
Fully synthetic seeded data (`dev/generate.py`); conventions follow Lucene `BM25Similarity` from the builder's knowledge.
Data sourcing step 3, no justification.

Files here: `instruction.md` and `task.toml` of the laddered version only.
""")

card("too-easy/isolation", dict(id="isolation", title="Isolation-level audit of list-append traces", category="too-easy",
     tier="NONE_TOO_EASY", domain="Software / Databases", status="negative example", data_sourcing_step=3,
     source="~/evals/tasks/archive/iterations/sw-isolation-level-audit-l1-v1 (legacy-isolation v1)"), """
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
""")

card("too-easy/aiserve", dict(id="aiserve", title="Replay-stable schema-masked decoding", category="too-easy", tier="NONE_TOO_EASY",
     domain="ML / Model Serving", status="negative example", data_sourcing_step=3,
     source="~/evals/tasks/archive/iterations/aiserve-replay-stable-decode-l1 (legacy-aiserve v1)"), """
# Replay-stable decode (TOO EASY)

**What it asked.** For logged schema-masked decoding requests, find the highest-scoring response whose token ids survive
whole-transcript re-tokenisation, within the token budget, with an exact tie rule.

## Tier results (Daytona pre-screen)
Luna 3/4, Haiku 4/4 (7/8). **Failed Easy.** The one Luna fail was a careless `NameError` in code it never ran.

## Why it was too easy
The legality condition sounds global but, for a properly trained BPE, reduces to one local predicate on adjacent tokens
(`encode(bytes(a)+bytes(b)) == [a, b]`), applied also at the prompt boundary; the passing models derived that condition directly.
The design critic had flagged exactly this ("the lazy local guess is exactly right").

## What to avoid
- A "non-local" constraint that collapses to a local check: verify the claimed difficulty with a naive baseline first.
- Ignoring a critic's shortcut warning at build time.

## Data source
Synthetic tools, schemas, corpus and BPE training (`dev/world.py`). Step 3, no justification.

Files here: `instruction.md` and `task.toml` only.
""")

card("too-easy/gauges", dict(id="gauges", title="Reading dual-range pressure gauges from remounted cameras", category="too-easy",
     tier="NONE_TOO_EASY", domain="Science / Engineering Sciences", status="negative example", data_sourcing_step="unknown (v1)",
     source="~/runs/tasks/engineering__dual-range-gauges (legacy-gauges v1, laddered); rebuild ~/evals/tasks/archive/iterations/gauges-r2 never laddered"), """
# Dual-range gauges (TOO EASY)

**What it asked.** Recover pressure readings and alarm decisions from photographs of gauges taken by remounted inspection
cameras (mirrored perspective, active range, pointer eye vs counterweight).

## Tier results (Daytona pre-screen)
Luna 4/4, Haiku 4/4 (8/8). **Failed Easy.** Its own difficulty note said "intended challenges, not a measured model failure rate".

## Why it was too easy
A standard computer-vision route (register to a reference view, rectify, find the pointer, interpolate the scale) solved every
case; the "hard" parts were geometric conventions, not interacting mechanisms or competing explanations.
The rebuild `gauges-r2` (real Aalborg pump-station video frames, CC BY 4.0, re-photographed through a seeded camera model, plus a
stale register vs work-order exchange) was never laddered.

## What to avoid
- Perception tasks a textbook pipeline solves; difficulty from image conventions.
- A field-by-field `contract.md` in the agent image (Micro1 rejects contract files; G31).

## Data source
v1: not recorded (no dev/ folder). gauges-r2: real frames under CC BY 4.0 plus a seeded camera model.

Files here: `instruction.md` and `task.toml` of the laddered v1 only.
""")

# ------------------------------------------------------------------------------------------------------------- external
PRAVAH = {
    "fault-hunt-h203": ("Locate a distribution feeder fault from real-device evidence and flag untrustworthy records", "Luna 4/4, Haiku 4/4", "NONE_TOO_EASY"),
    "fault-hunt-s53": ("Locate a distribution feeder fault from real-device evidence and flag untrustworthy records", "Luna 4/4, Haiku 3/4", "NONE_TOO_EASY"),
    "fault-hunt-s7": ("Locate a distribution feeder fault from real-device evidence and flag untrustworthy records", "Luna 3/4, Haiku 4/4", "NONE_TOO_EASY"),
    "fault-hunt-s89": ("Locate a distribution feeder fault from real-device evidence and flag untrustworthy records", "Luna 4/4, Haiku 4/4", "NONE_TOO_EASY"),
    "fault-identification-b-dense-day1": ("Decide whether a fault happened in network B in the last hour of the day, using dense metering.", "Luna 0/4, Haiku 0/4", "NONE_ZERO_PASS"),
    "fault-localization-b-medium-day2": ("A fault happened in network B in the last hour of the day. Name the node, line or transformer where it happened, using medium metering.", "Luna 0/4, Haiku 0/4", "NONE_ZERO_PASS"),
    "fault-type-b-dense-day2": ("A fault happened in network B in the last hour of the day. Name its type (which conductors touched each other or the ground), using dense metering.", "Luna 0/4, Haiku 0/4", "NONE_ZERO_PASS"),
    "phase-attribution-b-dense": ("Find which phase each listed customer of network B is connected to, using dense metering.", "Luna 0/4, Haiku 0/4", "NONE_ZERO_PASS"),
    "state-estimation-b-dense": ("Estimate the voltage at every node of network B and the current in every line, for each hour of one day, using dense metering.", "Luna 0/4, Haiku 0/4", "NONE_ZERO_PASS"),
}
for slug, (desc, res, tier) in PRAVAH.items():
    hunt = slug.startswith("fault-hunt")
    why = ("One feeder, one answer file (tripped device, fault type, phases, patrol order, suspect records); the evidence points "
           "at the answer once the device register and event exports are cross-checked, so weak models solve it."
           if hunt else
           "The score is the mean of four parts (final answer plus pathway questions) on a GIS network of 10k-21k nodes with hourly "
           "data; with pass = reward >= 0.8 no attempt passed. Our approach review notes labels that are partly not identifiable "
           "(split-phase LL vs LLG, balanced LLL vs LLLG; phase attribution near chance) and, for fault identification, that the "
           "final yes/no answer alone was solved 4/4 by Luna and Haiku while the composite score failed.")
    card(f"external/pravah/{slug}", dict(id=f"pravah-{slug}", title=f"Pravah sample: {slug}", category="external", tier=tier,
         domain="Power distribution networks", status="external reference only - never copy", data_sourcing_step="n/a (vendor data)",
         source=f"~/evals/research/external/pravah-samples/{slug} (family ext-pravah-{slug}, tested only)"), f"""
# Pravah sample `{slug}` (external)

**{NEVER}** This is another vendor's task. Nothing from it (network, data, questions, answers, grading) may appear in our tasks.

**What it asks.** {desc}

## Results (Daytona, oracle + Luna + Haiku only; continuous reward, counted as a pass when reward >= 0.8)
{res}. Recorded tier: {tier}. Imported as family `ext-pravah-{slug}` (tested outside the pipeline).

## Why
{why}

## Not TerminalCraft-compatible as is
Fractional reward (not binary), vendor data with no stated redistribution licence, answer files instead of a program over hidden
cases. Our own power-distribution approaches (queue items 1-4, `~/evals/approaches/pravah-ieee-sim-2026-11-28.md`) use the public
IEEE test feeders in OpenDSS instead (data sourcing step 1) and borrow only the kind of problem.

## Data source and licence
Pravah's simulated networks and readings. No licence stated in the package: treat as not redistributable.
""")
for slug in ("fault-hunt-s7", "fault-identification-b-dense-day1"):
    (OUT / f"external/pravah/{slug}").mkdir(parents=True, exist_ok=True)

card("external/mycelium-notes", dict(id="mycelium-notes", title="Notes on the MYCELIUM paper (Pravah, arXiv 2609.33120)",
     category="external", tier="n/a", domain="Power distribution networks", status="external reference only - never copy",
     data_sourcing_step="n/a", source="~/evals/approaches/pravah-ieee-sim-2026-11-28.md, section 2"), f"""
# MYCELIUM paper notes (external)

**{NEVER}**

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
""")

card("external/approaches", dict(id="approach-writeups", title="Approach write-ups (our reviews of external task batches)",
     category="external", tier="n/a", domain="various", status="external reference only - never copy",
     data_sourcing_step="n/a", source="~/evals/approaches/"), f"""
# Approach write-ups (external material reviewed by us)

**{NEVER}** These files summarise other vendors' tasks (Scaler AI Labs VCB and Drive batch 3, Pravah) and the original approaches
we derived from them. The approaches in the queue were written to borrow only the kind of problem; the vendors' rules,
workflows, cases and answers must never appear in a task.

| File | What it covers |
|---|---|
| `vcb-inspired-2026-11-28.md` | Queued approaches inspired by Scaler "VCB" web-app tasks (USAspending, HTTP cache audit, HTS duty, trace-context, NARA retention, backport, CLDR lint, share-link permissions). |
| `drive-batch3-2026-11-28.md` | Review of five Scaler AI Labs packages (fractional rewards, fictional systems, sealed oracles: all break TerminalCraft rules) and the approaches kept (X11 forensics, DHCP lease attribution, RISC-V relaxation, PostgreSQL isolation). |
| `pravah-ieee-sim-2026-11-28.md` | Pravah problem types, the MYCELIUM notes, OpenDSS feasibility on the IEEE feeders, and our power-distribution approaches. |

Recurring verdicts in these reviews: fractional or AI-judged rewards break the binary-verifier rule; fictional systems with no
licensed real data break realism; a sealed vendor oracle is their code, not our problem.
""")

# ------------------------------------------------------------------------------------------------------------- INDEX
(OUT / "INDEX.md").write_text("""# Reference library

Curated past tasks for the pipeline's design, build, QC and scout agents. **Read only**: agents see it mounted read-only in their
sandbox at `/home/coder/evals/reference`; only a human changes it (directly, or by approving a pipeline-drafted card through
`POST /api/reference/{id}/approve`).

## How to use it
1. Read this index, then the `CARD.md` of the 2-3 entries closest to your task. A card is factual: domain, tier results per
   model, why it landed there, QC and Micro1 feedback, what made it hard, what to avoid, data source, licence and the data
   sourcing step.
2. Good examples (`good/<task>/task/`) are full packages: study how hidden cases, exact ground truth, the alternative / wrong /
   shortcut solvers and `dev/validate.py` were built. Too-easy examples (`too-easy/<task>/`) have only `instruction.md` and
   `task.toml`: study why the weak models solved them. `superseded/` holds a version Realm rejected (and why).
3. Design: name 2-3 entries in the spec's "Reference tasks consulted" section and say how your task differs (mechanism,
   data, checks) and which failure pattern it avoids. Hardening: compare with entries at or above the target tier.
   QC: check the package against the failure patterns below. Scout: reject proposals that duplicate an entry or a queued approach.

## Originality rule
Learn patterns, never copy. Never copy a reference task's questions, data, cases, verifiers, solvers or wording, and never reuse
its scenario with changed values. Everything under `external/` is another vendor's material: reference only, never copy.

## Data sourcing rule (mandatory; full text in `~/pipeline/config/AGENT_GUIDE.md`)
1. **Real resource from the internet first**, with a licence stated on the source's own page that allows commercial
   redistribution (CC0, CC BY, CC BY-SA, ODbL, PDDL, MIT, Apache-2.0, BSD, public domain, U.S. Government work). No NC,
   research-only, registration-locked or unlicensed data.
2. **Otherwise capture it from a real system**: run real open-source software and record what it actually does
   (catalogue-r4's etcd drill is the model).
3. **Only then synthetic data**, with the generator, parameters and seeds kept and a stated reason why steps 1 and 2 were impossible.
Record it in `dev/NOTES.md` under `## Data sourcing` as `Data sourcing step: <1|2|3>` with the links; QC checks this record.

## Entries
| Entry | Category | Tier | Luna | Haiku | Sol | Opus | Domain | Data step |
|---|---|---|---|---|---|---|---|---|
| [catalogue-r4](good/catalogue-r4/CARD.md) | good | **HARD** | 0/4 | 2/4 | 1/8 | 1/4 | etcd WAL recovery | 2 |
| [flyby](good/flyby/CARD.md) | good | MEDIUM | 1/4 | 3/4 | 0/8 | 4/4 | orbit + clock estimation | 3 |
| [tomography](good/tomography/CARD.md) | good | MEDIUM | 2/4 | 0/4 | 2/8 | 4/4 | multi-camera reconstruction | 1 |
| [worldmodel](good/worldmodel/CARD.md) | good | MEDIUM | 0/4 | 1/4 | 1/8 | 3/3 | battery dynamics forecasting | 1 |
| [delayed](good/delayed/CARD.md) | good | EASY | 1/4 | 3/4 | 8/8 | - | delayed outcomes, loan ledger | 1 |
| [receipts](good/receipts/CARD.md) | good | EASY | 1/4 | 3/4 | 8/8 | - | Jepsen history triage | 1 |
| [catalogue-recovery-r3](superseded/catalogue-recovery-r3/CARD.md) | superseded by catalogue-r4 | EASY | 0/4 | 3/4 | 7/8 | - | generated journal recovery | 1 (+ seeded failures) |
| [ranker](too-easy/ranker/CARD.md) | too easy | - | 4/4 | 4/4 | - | - | BM25 parity | 3 |
| [isolation](too-easy/isolation/CARD.md) | too easy | - | 2/4 | 4/4 | - | - | isolation-level audit | 3 |
| [aiserve](too-easy/aiserve/CARD.md) | too easy | - | 3/4 | 4/4 | - | - | constrained decoding | 3 |
| [gauges](too-easy/gauges/CARD.md) | too easy | - | 4/4 | 4/4 | - | - | gauge reading (vision) | ? |
| [pravah/*](external/pravah/) | external, never copy | - | see cards | | | | power distribution | n/a |
| [mycelium-notes](external/mycelium-notes/CARD.md) | external, never copy | - | | | | | power distribution | n/a |
| [approaches](external/approaches/CARD.md) | external, never copy | - | | | | | various | n/a |

## What we learned (moved here from the pipeline's LEARNED prompt text)
- One clear mechanism with a fully specified output gets solved by GPT-6 Luna and Claude Haiku nearly every time (ranker, gauges,
  isolation, aiserve, the Pravah fault hunts).
- Tasks needing several interacting mechanisms, with competing explanations that hidden cases separate, are the ones weaker models
  fail (catalogue-r4, flyby, tomography, worldmodel).
- One model can have a route another lacks (Haiku solved a reconstruction 4/4 that Luna failed 4/4: tomography v1).
- Claude Haiku is blocked by a safety filter on anything that reads as life science, medicine, water treatment, chemistry
  process, weapons or exploits (worldmodel v1 "filtration": 6 provider blocks; delayed v1 was framed on patients).
- Concepts fail review when: it is one routine repeated or a forward pipeline where each "competing explanation" is settled by
  one field; a generic search (hill-climb) solves it; difficulty is a pile of conventions; the answer is not identifiable at the
  tolerance or truth rests on an unproven bounded check; the answer is statistical so a valid solver can disagree; it does not fit
  1 CPU and 120 s per case; supplied monitoring or examples hint at the method.
- Concepts survive when several mechanisms combine, the answer space is clean, and exact truth comes from independent routes.
- GPT-6.1 Sol and Claude Opus 5.5 readily solve tasks whose operating notes state the protocol facts plainly (catalogue-r2:
  Sol 8/8); strong models also write their own synthetic test cases, so evidence must be genuinely ambiguous until reconciled
  across sources.
- Opus 4/4 is what stops MEDIUM tasks from reaching HARD (flyby, tomography, worldmodel): a closed model world or a single
  intended estimation route is within Opus's reach; catalogue-r4 reached HARD with real system artefacts and an honest
  `unresolved` answer.

## Failure patterns (QC checks packages against these)
1. **Protocol stated plainly** in the notes or "contract" documents: strong models implement it directly (catalogue-r2, receipts).
2. **Exact outputs that confirm each hidden convention independently** (logged scores, control totals): solvers fit one reading
   at a time (ranker, catalogue-r3).
3. **Textbook algorithm after parsing** (dependency-graph checker, survival estimators, SIFT registration): isolation, delayed, gauges.
4. **A "global" constraint that collapses to a local check**: aiserve.
5. **No `unresolved` option** where the evidence can be insufficient, or exact answers the data cannot determine: Realm Realism
   finding on 11605.
6. **Staged or generated evidence** where a real system could have been run and captured: Realm Realism Tier 3 on 11605.
7. **Statistical answers within tolerance** that needed seed selection: a valid solver can disagree (delayed).
8. **A wrong approach that passes every hidden case**: the cases do not separate the mechanism (tomography, caught pre-ladder).
9. **Unstated recovery semantics or ambiguous terms** the tests rely on (catalogue-r4 QC), and verifiers that accept figures on
   an unresolved answer.
10. **Refusal-prone framing** (life science, water treatment, patients): Haiku provider blocks (worldmodel v1, delayed v1).
11. **AI-written technical documents or instruction.md** in the package: Micro1 authorship rule (human-required, never shipped as is).
12. **Fractional or AI-judged scores, vendor data without a licence** (Pravah, Scaler batches): not TerminalCraft-compatible.
13. **Fully synthetic data without a reason** (flyby, ranker, isolation, aiserve): breaks the data sourcing rule today.

<!-- BEGIN pipeline-approved (managed by POST /api/reference/{id}/approve) -->
| Entry | Category | Tier | Domain | Data step |
|---|---|---|---|---|
<!-- END pipeline-approved -->
""", encoding="utf-8", newline="\n")
print("cards written to", OUT)
