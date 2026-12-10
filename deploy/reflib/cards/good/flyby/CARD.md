---
id: flyby
title: NEO flyby astrometry recovery with wrong station clocks
category: good
tier: MEDIUM
domain: Science / Physics
status: submittable (2026-11-28_v1)
data_sourcing_step: 3
source: ~/evals/tasks/ready/2026-11-28_v1/medium__phys-flyby-astrometry-recovery (legacy-flyby v1)
---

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
