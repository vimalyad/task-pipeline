---
id: tomography
title: Three-camera particle tomography with a late-armed and a moved camera
category: good
tier: MEDIUM
domain: Science / Physics
status: submittable (2026-11-28_v1)
data_sourcing_step: 1
source: ~/evals/tasks/ready/2026-11-28_v1/medium__tomography (legacy-tomography v2 = tomography-r2)
---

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
