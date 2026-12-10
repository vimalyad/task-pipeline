# Helix swe_multimodal quality gates — reference & failure catalogue

What the Helix platform runs on a submitted `swe_multimodal` task version, in order, with
pass/block semantics, the known failure modes, and the pre-submit checklist future tasks must
clear. Goal: **pass every gate locally before `helix task upload`, so the platform run is a
formality, not a discovery.**

Source: the live Quality Gates panel for the first shipped task (Pygments PR #3051, version 5,
2026-12-10) + the `[checks]`/`[review]`/`[media]` contract in
`profiles/helix-swe-multimodal/profile.toml`. Where a criterion is inferred rather than quoted, it
is marked *(interpretation — confirm against the rubric)*.

## Gate order and blocking semantics

Gates run top-to-bottom. A **blocking** fail stops everything below it; **advisory** findings never
block Submit. The dependency that bit us: **Multimodal quality → Test quality** is blocking, so its
failure cascades into Realism, Probes, and Evaluation.

| # | Gate | Kind | Blocks on fail? | Local mirror |
|---|------|------|-----------------|--------------|
| 1 | Oracle | deterministic | yes | `rv oracle` / `helix task oracle` (executor=docker) |
| 2 | Prompt wording | deterministic | yes | `rv check` (no solver-conduct boilerplate in instruction.md) |
| 3 | Task & configuration | deterministic | yes | `rv check` metadata/structure stages |
| 4 | Environment & Docker | deterministic | yes | `rv check` repo/harness stages |
| 5 | Tests & grading | deterministic | yes | `rv check` dynamic stage **+ `swe_checks.grading_id_problems`** |
| 6 | Leakage & hygiene | deterministic | yes | `rv check` + leakage probe |
| 7 | Multimodal quality | mixed (5 deterministic media + 3 AI judges) | **yes** | `rv check` media stages + judges |
| 8 | Realism | AI judge, scored /20 | tiered (see below) | `rv check` judgment stage (advisory locally) |
| 9 | Probes | AI agents | media-ablation blocks; rest advisory | `rv probe` |
| 10 | Evaluation | model rollouts | human-gated | `helix task run` (human) |
| — | Duplicate check | server-side | needs staff review | **PR-link: server-only** (`rv check --similarity` is text-only, insufficient) |

### Realism tiers
Scored /20 (world 12, request 4, problem-solving value 4).
- **Tier 1 (≥14):** passes.
- **Tier 2 (10–13.9):** warning — expert must give a reason to continue.
- **Tier 3 (<10) or unscorable:** blocks until staff clear it.

### Multimodal quality — the 8 sub-checks (21 rubrics total)
Deterministic (encoded in profile `[media]`): **Media present, Media limits** (≤25 MiB/file,
≤100 MiB total), **Media filenames** (no space `'` `"` `(` `)` `[` `]`), **Media references**
(instruction.md points at `/media/...`), **Media safety**.
AI judges: **Task clarity and fairness, Media necessity, Test quality.**

## Failure catalogue (things that have actually failed — avoid these)

### F-1 · Duplicate check — same upstream PR  *(BLOCKING, needs staff review)*
**Seen on:** v5. Match: `pygments-pygments-pr3051` (created Dec 3, *before* this task; marked "drop,
too easy"). **`0 of 151 distinct word sequences shared`** — i.e. the texts do not overlap at all.
**Root cause:** the detector keys on **upstream PR/issue identity** (`pygments/pygments#3051`), not
wording. Two independently written tasks from the same PR still collide.
**Why local dedup can't catch it:** `rv check --similarity` compares problem *text*. A same-PR
collision has 0 shared text, so similarity passes and the collision only surfaces server-side, at
submit.
**Prevention (hard rule):**
1. **Prefer `helix task list` seeded ideas** over bring-your-own PRs — Helix won't seed a taken PR.
2. For any BYO PR, **check the PR URL against our own ledger of every PR we've ever built** before
   starting. One PR → at most one task, ever, across all our accounts.
3. If flagged anyway: use **"Ask SPL / staff to review."** If the colliding task is being dropped
   (e.g. "too easy"), a distinct, harder task from the same PR may clear — but it is staff's call,
   not guaranteed.

### F-2 · Test quality — "Hidden tests obscurely named"  *(BLOCKING; cascades to Realism, Probes, Evaluation)*
**Seen on:** v5 (1 fail / 9 pass). Finding: *"The fail_to_pass tests are all in
`tests/test_c_preproc_comments.py`, which is a plain, conventional name an agent might organically
choose when fixing C preprocessor comment handling."*
**Root cause:** the hidden F2P tests live in **one new file whose name an agent would plausibly
create itself** while fixing this bug. That risks a collision between the agent's own work and the
grader's applied test_patch, and makes the hidden surface predictable/gameable.
*(interpretation — confirm against the rubric)*
**Fix options (pick one):**
- **Distinctive grader-owned filename** the agent is unlikely to pick — e.g. a task-specific token
  like `tests/test_issue3051_include_comment_grading.py` — kept in `protected_paths`.
- **Fold F2P into an existing repo test module** (e.g. add cases to `tests/test_basic_api.py`
  rather than a brand-new on-the-nose file), so there is no new "here is the bug" file.
- **Dispute** only if you can argue the name is genuinely non-leaking and collision-safe; don't
  dispute to avoid the work.
**Prevention (rule for future tasks):** never name the hidden-test module after the bug domain in a
way an agent would organically choose. Use a distinctive, protected filename, or extend existing
test files.

## Pre-submit checklist (run before `helix task upload`)

Deterministic — automate these:
- [ ] The oracle passes (reward 1.0) and starter fails the F2P (gold→all pass, base→F2P fail):
      `pipeline helix check <task_dir> --oracle`.
- [ ] `pipeline helix check <task_dir>` → every F2P/P2P ID round-trips (gate 5).
- [ ] `rv check` passes metadata / files / structure / repo / harness / dynamic, stage by stage, after the
      profile's waivers (`pipeline helix check`).
- [ ] Media: all files ≤25 MiB, total ≤100 MiB, no forbidden chars in names, referenced from
      instruction.md as `/media/...`, real capture (never generated/edited/downloaded).
- [ ] instruction.md has **no solver-conduct boilerplate** and does not mention hidden tests / the
      PR / the commit / the fix.
- [ ] Hidden-test filename is distinctive & protected (see **F-2**), not an agent-guessable name.
- [ ] `rv probe` run; media-ablation passes (media is essential); gameability/altsolve/leakage
      reviewed.

Human-only (the pipeline prepares facts; the person writes/decides) — cannot be auto-passed:
- [ ] instruction.md, the six reasoning answers, media capture, media-origin note — all written by
      the author (`ai_drafts = false`).
- [ ] **Duplicate:** PR not previously used (ledger) and ideally a seeded idea (see **F-1**).
- [ ] Realism self-estimate ≥14 (Tier 1); if 10–13.9, prepare the continue-reason.
- [ ] Evaluation rollouts read and analysed; `run_eval` is human.

## How this becomes a pipeline stage

Done: the build's `qc` stage and `pipeline helix check` run this (see `docs/helix-swe.md`). The original plan:

The Helix web gates are the **`rv check` swemultimodal realm** (deterministic + judge stages) plus
**`rv probe`** — already named in the profile's `[checks]`. The plan: a **`pre_submit_qc` stage**
that runs `rv check` (all `deterministic_stages` + `judge_stage`) and `rv probe`
(`blocking_probes` + `advisory_probes`) on the built version and **holds for the human** with the
full gate report, so every deterministic gate above is green before the person captures media,
writes the human-only text, and submits — the whole gate panel cleared in one local pass. Slots in
after build/verify, before the human submit gate. Gate 5's ID linter (`swe_checks`) runs earlier,
at validation, so an invisible-ID task never even reaches `pre_submit_qc`.
