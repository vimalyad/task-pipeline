---
id: aiserve
title: Replay-stable schema-masked decoding
category: too-easy
tier: NONE_TOO_EASY
domain: ML / Model Serving
status: negative example
data_sourcing_step: 3
source: ~/evals/tasks/archive/iterations/aiserve-replay-stable-decode-l1 (legacy-aiserve v1)
---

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
