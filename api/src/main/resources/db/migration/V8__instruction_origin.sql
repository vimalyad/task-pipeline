-- AI pre-screen instruction drafts (2026-11-29). Micro1 requires a human-written instruction.md; when [pipeline]
-- instruction_mode = "ai_draft" the drafter submits a labelled AI draft so the ladder can pre-screen without waiting.
-- origin: who wrote the stored text (existing rows were human). draft_run_id: the agent run (<family>~<transcript stem>).
-- origin_note: why the origin was corrected after the fact (instruction.origin_corrected).
alter table instructions add column origin text not null default 'human' check (origin in ('human', 'ai_draft'));
alter table instructions add column draft_run_id text;
alter table instructions add column origin_note text;
