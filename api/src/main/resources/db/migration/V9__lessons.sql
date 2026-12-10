-- Lessons build (2026-12-01).
-- Lessons: projection of lesson.proposed / lesson.merged / lesson.edited / lesson.approved / lesson.rejected / lesson.repeated.
-- The worker's extractor proposes; only a human approves (dashboard Lessons page, POST /api/lessons/{id}/approve, MCP).
create table lessons (
  id text primary key,
  status text not null default 'proposed' check (status in ('proposed', 'approved', 'rejected')),
  taxonomy text not null default 'other',
  rule text not null,
  example text,
  sources jsonb not null default '[]'::jsonb,
  origin text,                          -- seed | auto | manual
  dryrun boolean not null default false,
  merged_count int not null default 0,
  repeat_count int not null default 0,
  last_repeat_at timestamptz,
  history jsonb not null default '[]'::jsonb,   -- earlier wordings (edits)
  created_at timestamptz not null default now(),
  updated_at timestamptz,
  decided_by text,
  decided_at timestamptz,
  reason text
);
create index lessons_status on lessons (status, created_at);

-- Repeated mistakes: a QC "fail" on an approved lesson, or a new finding merged into an approved lesson.
create table lesson_repeats (
  event_id uuid primary key,
  lesson_id text not null,
  family_id text,
  version int,
  source text,                          -- qc | extractor
  phase text,
  evidence text,
  link text,
  ts timestamptz not null
);
create index lesson_repeats_lesson on lesson_repeats (lesson_id, ts);

-- Zero-pass versions are Hard candidates (kept forever) with an automatic analysis of why every model failed.
alter table versions add column hard_candidate boolean not null default false;
alter table versions add column zero_pass_analysis jsonb;
