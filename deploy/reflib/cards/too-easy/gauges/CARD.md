---
id: gauges
title: Reading dual-range pressure gauges from remounted cameras
category: too-easy
tier: NONE_TOO_EASY
domain: Science / Engineering Sciences
status: negative example
data_sourcing_step: unknown (v1)
source: ~/runs/tasks/engineering__dual-range-gauges (legacy-gauges v1, laddered); rebuild ~/evals/tasks/archive/iterations/gauges-r2 never laddered
---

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
