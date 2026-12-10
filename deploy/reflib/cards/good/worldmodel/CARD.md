---
id: worldmodel
title: Battery pack world model: forecast alternative load plans per stand
category: good
tier: MEDIUM
domain: ML / Training & Fine-tuning
status: submittable (2026-11-28_v1)
data_sourcing_step: 1
source: ~/evals/tasks/ready/2026-11-28_v1/medium__battery-world-model (legacy-worldmodel v2 = worldmodel-r2)
---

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
