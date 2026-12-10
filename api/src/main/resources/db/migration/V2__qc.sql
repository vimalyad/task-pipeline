-- QC reviews (projection of qc.completed events).
create table qc_reviews (
  id uuid primary key,
  family_id text,
  version int,
  phase text,
  recommendation text,
  report jsonb,
  report_path text,
  counts jsonb,
  ts timestamptz
);
create index qc_reviews_family on qc_reviews (family_id, ts);
