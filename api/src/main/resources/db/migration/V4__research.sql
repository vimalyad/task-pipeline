-- Research intake (projections of research.* and proposal.* events).
-- A request holds the operator's sources; each scout run adds proposals. Commenting on a proposal re-scouts it:
-- the new proposals get revision + 1 and parent_id = the commented proposal, which becomes 'superseded'.
create table research_requests (
  id uuid primary key,
  title text not null,
  notes text,
  -- [{kind: "url"|"upload", url?, file_path?, name?, sha256?, size?}]
  sources jsonb not null default '[]'::jsonb,
  status text not null default 'scouting' check (status in ('scouting', 'ready', 'error')),
  -- per-source verdicts from the latest initial scout run: [{source, what_it_is, verdict, reasons}]
  source_verdicts jsonb not null default '[]'::jsonb,
  -- text addressed to an AI that the scout found in the sources, accumulated over runs
  injection_notes jsonb not null default '[]'::jsonb,
  error text,
  scout_runs int not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz
);
create index research_requests_created on research_requests (created_at desc);

create table research_proposals (
  id uuid primary key,
  request_id uuid not null references research_requests (id),
  parent_id uuid,
  revision int not null default 1,
  run_id text,
  source_ref text,
  verdict text,
  title text,
  domain text,
  target_tier text not null default 'HARD',
  tier_guess text,
  brief text,
  licence text,
  licence_confirmed boolean not null default false,
  dataset_urls jsonb not null default '[]'::jsonb,
  rules_met jsonb not null default '[]'::jsonb,
  rules_broken jsonb not null default '[]'::jsonb,
  risks jsonb not null default '[]'::jsonb,
  status text not null default 'proposed'
    check (status in ('proposed', 'approved', 'commented', 'rejected', 'superseded')),
  comment text,
  reject_reason text,
  error text,
  queue_item_id uuid,
  created_at timestamptz not null default now(),
  decided_at timestamptz
);
create index research_proposals_request on research_proposals (request_id, created_at);
