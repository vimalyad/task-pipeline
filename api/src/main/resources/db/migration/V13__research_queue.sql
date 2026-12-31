alter table research_requests drop constraint research_requests_status_check,
    add constraint research_requests_status_check check (status in ('queued','scouting','ready','error'));
