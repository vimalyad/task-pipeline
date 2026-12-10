-- Wave 1 (pipeline gap audit 2026-11-28): holds by kind, human instruction gate, notifications, licence gate,
-- author fields, clean packages, budget reservations, dry-run marking. All tables are projections of events.

-- Family holds: [{"kind": "user|error|budget|qc|instruction|usage_limit", "note": str, "since": iso}]
alter table families add column holds jsonb not null default '[]'::jsonb;
-- Human-entered author fields (never copied from another expert or the template): {"name", "email", "task_id"}
alter table families add column author jsonb not null default '{"name": "", "email": "", "task_id": ""}'::jsonb;
-- Free tags, e.g. ["dryrun"], so the UI can hide test families.
alter table families add column tags jsonb not null default '[]'::jsonb;
alter table families add column dryrun boolean not null default false;
update families set dryrun = true where id like 'dryrun-%';

-- Licence gate: the scheduler skips items whose licence a human has not confirmed.
alter table approach_queue add column licence_confirmed boolean not null default false;
-- Internal dry-run queue items (only the token-protected internal API can set this).
alter table approach_queue add column dryrun boolean not null default false;

-- Human instruction gate: one row per family version that reached the gate.
create table instructions (
  family_id text not null,
  version int not null,
  status text not null default 'waiting' check (status in ('waiting', 'submitted')),
  facts_md text,              -- the facts checklist instruction.md must state (requirements_md)
  spec_md text,
  prefill text,               -- the previous version's human text, for a revision
  text text,                  -- the submitted human text
  sha256 text,
  path text,                  -- write-once store copy
  requested_at timestamptz,
  submitted_at timestamptz,
  primary key (family_id, version)
);

-- Clean packages (Daytona-only shims stripped) and their oracle result.
create table packages (
  family_id text not null,
  version int not null,
  path text not null,
  stripped jsonb not null default '[]'::jsonb,
  oracle_runs int,
  oracle_passes int,
  created_at timestamptz,
  primary key (family_id, version)
);

-- Notifications feed.
create table notifications (
  id uuid primary key,
  ts timestamptz not null,
  level text not null check (level in ('info', 'warn', 'error')),
  kind text not null,
  family_id text,
  text text not null,
  dedupe_key text,
  read boolean not null default false
);
create index notifications_ts on notifications (ts desc);
create unique index notifications_dedupe on notifications (dedupe_key) where dedupe_key is not null;

-- Budget pre-authorisations: reserved before billed work, settled after.
create table budget_reservations (
  id text primary key,
  ts timestamptz not null,
  family_id text,
  kind text,
  usd double precision not null,
  settled boolean not null default false,
  actual_usd double precision,
  settled_at timestamptz
);
create index budget_reservations_open on budget_reservations (settled, family_id);
