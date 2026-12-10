---
id: ranker
title: Legacy lexical ranker parity (BM25 configuration recovery)
category: too-easy
tier: NONE_TOO_EASY
domain: ML / Information Retrieval & Ranking
status: negative example
data_sourcing_step: 3
source: ~/evals/tasks/archive/iterations/ml-legacy-ranker-parity-l1-v1 (legacy-ranker v1); rebuild ml-legacy-ranker-parity-l1 never laddered
---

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
