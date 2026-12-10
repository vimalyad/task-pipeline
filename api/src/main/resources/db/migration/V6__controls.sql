-- Controls phase (2026-11-28): Micro1 submission lifecycle, rework queue items, per-family stage overrides, tier
-- overrides and human file edits. All tables are projections of events (EventStore).

-- One row per Realm submission attempt of a family (micro1.submitted / micro1.results / micro1.outcome / micro1.rework_queued).
create table micro1_submissions (
  family_id text not null,
  attempt int not null,
  realm_task_id text,
  realm_url text,
  version int,                       -- the family version that was submitted (null: a package from outside the pipeline)
  package_path text,
  package_sha256 text,               -- tree digest of the clean package (sha256 over "sha256  relpath" lines, sorted)
  submitted_at timestamptz,
  outcome text check (outcome is null or outcome in ('under_review', 'rework_requested', 'accepted', 'rejected')),
  -- {oracle {passed, score?}, runs {luna|haiku|sol|opus: {passes, total}}, run_verdicts [{model, run_ref, verdict, rationale}],
  --  qc {prompt_quality {verdict, findings}, realism {tier, findings, override_reason}, scope {verdict, findings}}, notes}
  -- run_verdicts[].rationale is human text only, stored exactly as given.
  results jsonb not null default '{}'::jsonb,
  note text,
  rework_queue_item_id uuid,
  created_at timestamptz,
  updated_at timestamptz,
  primary key (family_id, attempt)
);

-- Review points from the Realm reviewer and from Micro1's QC panel (micro1.point).
create table micro1_review_points (
  id uuid primary key,
  family_id text not null,
  attempt int not null,
  text text not null,
  source text not null check (source in ('reviewer', 'qc_prompt', 'qc_realism', 'qc_scope')),
  status text not null default 'open' check (status in ('open', 'addressed', 'replied')),
  reply text,
  ts timestamptz,
  updated_at timestamptz
);
create index micro1_review_points_family on micro1_review_points (family_id, attempt, ts);

-- Queue items are "new" approaches or "rework" of an existing family (continues the same family, never a new one).
alter table approach_queue add column kind text not null default 'new' check (kind in ('new', 'rework'));
alter table approach_queue add column version int;           -- rework: the family version the rework starts from
alter table approach_queue add column rework jsonb;          -- rework: {attempt, points, qc_findings, notes, ...}

-- Human tier override (tier.overridden): shown next to the computed tier; the raw ladder data never changes.
alter table families add column tier_override jsonb;
-- Per-family stage-setting overrides (family.stage_settings) for the family's future steps.
alter table families add column stage_overrides jsonb not null default '{}'::jsonb;

-- Human file edits (file.edited); old and new contents are stored write-once under data/store/edits/<fid>/<sha256>.
create table file_edits (
  id uuid primary key,
  ts timestamptz not null,
  family_id text not null,
  version int not null,             -- the version that holds the edited file
  from_version int,                 -- the version that was edited (differs when the edit created a new version)
  path text not null,
  old_sha256 text,
  new_sha256 text not null,
  note text,
  actor text,
  created_version boolean not null default false,
  warning text,
  diff jsonb
);
create index file_edits_family_path on file_edits (family_id, path, ts);
