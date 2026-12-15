-- The desk (V12; V10 and V11 belong to the family-profile change): what a person must do that the pipeline recorded
-- itself, projected from desk.item.created / desk.item.resolved. Human work that already lives in other tables
-- (instruction gates, family holds, open Micro1 review points, held swe builds) is not copied here: GET /api/desk reads
-- it live from those tables.
create table desk_items (
  id uuid primary key,                  -- the id of the event that first created the item
  dkey text not null unique,            -- sha256 of source, kind and target: one item per (source, kind, target)
  source text not null,                 -- family:<id> | swe:<run> | platform:<name>
  kind text not null,                   -- approve:<capability> | action:<capability> | capability:<capability> | human_only:<field> | ...
  target text not null,                 -- the file, field, task folder or reference the item is about
  family_id text,
  evidence text not null default '',
  details jsonb not null default '{}'::jsonb,
  status text not null default 'open' check (status in ('open', 'approved', 'done', 'dismissed')),
  created_at timestamptz not null,
  created_by text,
  resolved_at timestamptz,
  actor text,                           -- who approved, finished or dismissed it
  note text,
  history jsonb not null default '[]'::jsonb,   -- [{status, at, actor, note}]
  updated_at timestamptz
);
create index desk_items_status on desk_items (status, created_at);
create index desk_items_family on desk_items (family_id);
create index desk_items_lookup on desk_items (source, kind, target);
