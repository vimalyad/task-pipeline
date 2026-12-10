-- Approach queue (projection of queue.added / queue.moved / queue.removed / queue.started events).
-- Queued items have contiguous positions 1..n; started and removed items have position null.
create table approach_queue (
  id uuid primary key,
  position int,
  title text not null,
  domain text,
  target_tier text not null default 'HARD',
  brief text not null,
  notes text,
  dataset_urls jsonb not null default '[]'::jsonb,
  licence text,
  source text,
  status text not null default 'queued' check (status in ('queued', 'started', 'removed')),
  family_id text,
  created_at timestamptz not null default now(),
  started_at timestamptz
);
create index approach_queue_status_position on approach_queue (status, position);
