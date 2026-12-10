-- Reference library and resume (2026-11-28).
-- resume_from: a queue item that resumes a partial build (folder of the earlier team's work); the design reads it and the
-- first build starts from a copy of it. Set by queue.added or queue.resume_from.
alter table approach_queue add column resume_from text;

-- Proposed reference cards (projection of reference.drafted / reference.approved / reference.rejected). A card is drafted by
-- the pipeline when a family finishes or gets a Micro1 outcome; a human approves it into ~/evals/reference or rejects it.
create table reference_cards (
  id text primary key,
  family_id text,
  trigger text,                 -- final | micro1
  attempt int,                  -- micro1 attempt for trigger micro1
  status text not null default 'pending' check (status in ('pending', 'approved', 'rejected')),
  category text,                -- good | too-easy | failed (where it goes on approval)
  tier text,
  title text,
  path text,                    -- the draft: data/reference/pending/<id>/CARD.md
  card_md text,
  data_sourcing_step int,
  dryrun boolean not null default false,
  library_path text,
  decided_by text,
  reason text,
  created_at timestamptz not null default now(),
  decided_at timestamptz
);
create index reference_cards_status on reference_cards (status, created_at);
