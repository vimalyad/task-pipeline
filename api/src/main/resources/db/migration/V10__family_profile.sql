-- The profile a family started with (profiles/<id>/, pinned by content hash). Families from before profiles keep NULL:
-- their tiers come from the Java rules in TaskFamilyWorkflowImpl only.
alter table families add column profile_id text;
alter table families add column profile_sha256 text;
