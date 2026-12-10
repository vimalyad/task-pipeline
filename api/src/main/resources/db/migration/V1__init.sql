-- Append-only event log: every event ever received, exactly as received.
create table events (
  id uuid primary key,
  ts timestamptz not null,
  type text not null,
  family_id text,
  version int,
  payload jsonb not null,
  received_at timestamptz not null default now()
);
create index events_family_ts on events (family_id, ts);
create index events_type on events (type);

-- Projections, rebuilt from events by the consumer.
create table families (
  id text primary key,
  name text,
  domain text,
  approach jsonb,
  status text,
  stage text,
  tier text,
  best_version int,
  paused boolean not null default false,
  legacy boolean not null default false,
  final jsonb,
  created_at timestamptz,
  updated_at timestamptz
);

create table versions (
  family_id text not null,
  version int not null,
  path text,
  mode text,
  parent int,
  summary text,
  validated boolean,
  problems jsonb,
  validation jsonb,
  archive text,
  sha256 text,
  tier text,
  counts jsonb,
  created_at timestamptz,
  primary key (family_id, version)
);

create table runs (
  id bigserial primary key,
  event_id uuid unique,
  family_id text,
  version int,
  model text,
  jobs jsonb,
  passes int,
  fails int,
  unscored int,
  blocked int,
  cancelled int,
  early_stopped boolean,
  snapshots jsonb,
  ts timestamptz
);
create index runs_family on runs (family_id, version);

create table trials (
  id bigserial primary key,
  run_event_id uuid,
  family_id text,
  version int,
  model text,
  job text,
  trial text,
  reward int,
  status text,
  blocked boolean,
  duration_s int,
  cost_usd double precision,
  gates jsonb,
  error text,
  unique (job, trial)
);

create table findings (
  id uuid primary key,
  ts timestamptz,
  family_id text,
  version int,
  category text,
  summary text,
  source text,
  evidence jsonb
);
create index findings_family on findings (family_id, ts);

create table feedback (
  id uuid primary key,
  ts timestamptz,
  family_id text,
  text text
);

create table costs (
  id uuid primary key,
  ts timestamptz,
  family_id text,
  version int,
  provider text,
  model text,
  kind text,
  usd double precision,
  tokens_in bigint,
  tokens_out bigint,
  billed boolean
);

create table datasets (
  id text primary key,
  name text,
  path text,
  sha256 text,
  size bigint,
  licence text,
  source_url text,
  notes text,
  created_at timestamptz
);

create table settings (
  key text primary key,
  value text
);
insert into settings values ('global_paused', 'true');
