# Reference library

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
