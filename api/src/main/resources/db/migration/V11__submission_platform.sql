-- Submissions are not Realm-only any more. platform names where the task went; external_id is that platform's own task
-- id. realm_task_id and every other column stay as they are.
alter table micro1_submissions add column platform text not null default 'realm';
alter table micro1_submissions add column external_id text;
update micro1_submissions set external_id = realm_task_id where external_id is null and realm_task_id is not null;
