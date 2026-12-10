---
id: delayed
title: Settled quarterly charge-offs from a ledger whose outcomes are still arriving
category: good
tier: EASY
domain: ML / Evaluation (loan servicing statistics)
status: submittable (2026-11-28_v1)
data_sourcing_step: 1
source: ~/evals/tasks/ready/2026-11-28_v1/easy__delayed-outcomes (legacy-delayed v2 = delayed-r2)
---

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
