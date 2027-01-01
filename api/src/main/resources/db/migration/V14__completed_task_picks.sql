-- Operator pickup is independent of the build workflow and its event projections.
create table completed_task_picks (
    family_id text primary key,
    pick_id uuid not null,
    picked_by text not null check (char_length(picked_by) between 1 and 80),
    picked_at timestamptz not null default now()
);
