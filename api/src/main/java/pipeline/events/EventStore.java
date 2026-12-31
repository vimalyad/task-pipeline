package pipeline.events;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.Timestamp;
import java.time.OffsetDateTime;
import java.util.*;
import java.util.regex.Pattern;

/** Single writer for Postgres: appends every event, then updates the projections it affects. */
@Service
public class EventStore {
    /** Transaction-scoped advisory lock that serialises approach_queue projections (positions stay contiguous). */
    private static final long QUEUE_PROJECTION_LOCK = 727_001L;
    /** Desk item sources: a family, a swe build or a platform. */
    public static final Pattern DESK_SOURCE = Pattern.compile("^(family|swe|platform):\\S{1,200}$");
    public static final List<String> DESK_STATUSES = List.of("open", "approved", "done", "dismissed");
    private final JdbcTemplate jdbc;
    private final ObjectMapper om;

    public EventStore(JdbcTemplate jdbc, ObjectMapper om) {
        this.jdbc = jdbc;
        this.om = om;
    }

    private String json(Object o) {
        try { return om.writeValueAsString(o); } catch (Exception e) { return "null"; }
    }

    private static Timestamp ts(Object iso) {
        try { return Timestamp.from(OffsetDateTime.parse(String.valueOf(iso)).toInstant()); }
        catch (Exception e) { return new Timestamp(System.currentTimeMillis()); }
    }

    private static Integer intOrNull(Object o) {
        if (o == null) return null;
        if (o instanceof Number n) return n.intValue();
        try { return Integer.parseInt(String.valueOf(o)); } catch (Exception e) { return null; }
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }

    private static double dbl(Object o) {
        if (o instanceof Number n) return n.doubleValue();
        try { return Double.parseDouble(String.valueOf(o)); } catch (Exception e) { return 0; }
    }

    /** @return true if the event was new. */
    @Transactional
    @SuppressWarnings("unchecked")
    public boolean apply(Map<String, Object> ev) {
        String id = String.valueOf(ev.get("id"));
        String type = String.valueOf(ev.get("type"));
        String fam = ev.get("family_id") == null ? null : String.valueOf(ev.get("family_id"));
        Integer ver = intOrNull(ev.get("version"));
        Map<String, Object> p = ev.get("payload") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
        Timestamp t = ts(ev.get("ts"));
        int n = jdbc.update("insert into events(id, ts, type, family_id, version, payload) values (?::uuid, ?, ?, ?, ?, ?::jsonb) on conflict do nothing",
                id, t, type, fam, ver, json(p));
        if (n == 0) return false;

        switch (type) {
            case "family.created" -> {
                boolean dry = fam != null && fam.startsWith("dryrun-") && p.get("dryrun") != null;
                Object author = p.get("author") instanceof Map<?, ?> a ? a : Map.of("name", "", "email", "", "task_id", "");
                jdbc.update("""
                    insert into families(id, name, domain, approach, status, stage, paused, legacy, created_at, updated_at, author, tags, dryrun)
                    values (?, ?, ?, ?::jsonb, 'created', 'queued', ?, ?, ?, ?, ?::jsonb, ?::jsonb, ?) on conflict (id) do nothing""",
                    fam, p.get("name"), p.get("domain"), json(p), Boolean.TRUE.equals(p.get("start_paused")),
                    Boolean.TRUE.equals(p.get("legacy")), t, t, json(author), json(dry ? List.of("dryrun") : List.of()), dry);
            }
            case "family.hold" -> {
                Map<String, Object> h = new LinkedHashMap<>();
                h.put("kind", String.valueOf(p.get("kind"))); h.put("note", String.valueOf(p.getOrDefault("note", "")));
                h.put("since", p.get("since") == null ? t.toInstant().toString() : String.valueOf(p.get("since")));
                jdbc.update("""
                        update families set holds = coalesce((select jsonb_agg(x) from jsonb_array_elements(holds) x where x->>'kind' <> ?), '[]'::jsonb)
                          || jsonb_build_array(?::jsonb), paused = true, updated_at=? where id=?""",
                        h.get("kind"), json(h), t, fam);
            }
            case "family.released" -> jdbc.update("""
                    update families set holds = coalesce((select jsonb_agg(x) from jsonb_array_elements(holds) x where x->>'kind' <> ?), '[]'::jsonb),
                      updated_at=? where id=?""", String.valueOf(p.get("kind")), t, fam);
            // the pin is written once; a later event never moves a family to another profile
            case "family.profile" -> {
                if (p.get("profile_id") != null)
                    jdbc.update("update families set profile_id=?, profile_sha256=? where id=? and profile_id is null",
                            str(p.get("profile_id")), p.get("profile_sha256") == null ? null : str(p.get("profile_sha256")), fam);
            }
            case "family.author" -> jdbc.update("update families set author=?::jsonb, updated_at=? where id=?",
                    json(Map.of("name", str(p.get("name")), "email", str(p.get("email")), "task_id", str(p.get("task_id")))), t, fam);
            case "family.tagged" -> jdbc.update("update families set tags=?::jsonb where id=?", jsonList(p.get("tags")), fam);
            case "instruction.requested" -> jdbc.update("""
                    insert into instructions(family_id, version, status, facts_md, spec_md, prefill, requested_at)
                    values (?, ?, 'waiting', ?, ?, ?, ?)
                    on conflict (family_id, version) do update set facts_md=excluded.facts_md, spec_md=excluded.spec_md,
                      prefill=excluded.prefill, requested_at=excluded.requested_at where instructions.status='waiting'""",
                    fam, ver, p.get("facts_md"), p.get("spec_md"), p.get("prefill"), t);
            case "instruction.submitted" -> jdbc.update("""
                    insert into instructions(family_id, version, status, text, sha256, path, submitted_at, requested_at, origin, draft_run_id)
                    values (?, ?, 'submitted', ?, ?, ?, ?, ?, ?, ?)
                    on conflict (family_id, version) do update set status='submitted', text=excluded.text, sha256=excluded.sha256,
                      path=excluded.path, submitted_at=excluded.submitted_at, origin=excluded.origin, draft_run_id=excluded.draft_run_id
                      where instructions.status='waiting'""",
                    fam, ver, p.get("text"), p.get("sha256"), p.get("path"), t, t,
                    "ai_draft".equals(str(p.get("origin"))) ? "ai_draft" : "human", p.get("run_id") == null ? null : str(p.get("run_id")));
            // one-off, recorded relabelling of a stored text's author (the text itself never changes)
            case "instruction.origin_corrected" -> jdbc.update("""
                    update instructions set origin=?, origin_note=?, draft_run_id=coalesce(?, draft_run_id) where family_id=? and version=?""",
                    "ai_draft".equals(str(p.get("origin"))) ? "ai_draft" : "human", str(p.get("reason")),
                    p.get("run_id") == null ? null : str(p.get("run_id")), fam, ver);
            case "package.created" -> {
                Map<String, Object> o = p.get("oracle") instanceof Map<?, ?> m2 ? (Map<String, Object>) m2 : Map.of();
                jdbc.update("""
                        insert into packages(family_id, version, path, stripped, oracle_runs, oracle_passes, created_at)
                        values (?, ?, ?, ?::jsonb, ?, ?, ?) on conflict (family_id, version) do update set path=excluded.path,
                          stripped=excluded.stripped, oracle_runs=excluded.oracle_runs, oracle_passes=excluded.oracle_passes, created_at=excluded.created_at""",
                        fam, ver, p.get("path"), jsonList(p.get("stripped")), intOrNull(o.get("runs")), intOrNull(o.get("passes")), t);
            }
            case "notification.created" -> jdbc.update("""
                    insert into notifications(id, ts, level, kind, family_id, text, dedupe_key) values (?::uuid, ?, ?, ?, ?, ?, ?)
                    on conflict do nothing""",
                    id, t, String.valueOf(p.getOrDefault("level", "info")), String.valueOf(p.getOrDefault("kind", "other")), fam, str(p.get("text")),
                    p.get("dedupe_key") == null ? null : String.valueOf(p.get("dedupe_key")));
            case "notification.read" -> {
                if (Boolean.TRUE.equals(p.get("all"))) jdbc.update("update notifications set read=true where not read");
                else for (Object nid : p.get("ids") instanceof List<?> l ? l : List.of())
                    jdbc.update("update notifications set read=true where id=?::uuid", String.valueOf(nid));
            }
            case "budget.reserved" -> jdbc.update("""
                    insert into budget_reservations(id, ts, family_id, kind, usd) values (?, ?, ?, ?, ?) on conflict (id) do nothing""",
                    str(p.get("reservation_id")), t, fam, p.get("kind"), dbl(p.get("usd")));
            case "budget.settled" -> jdbc.update("""
                    insert into budget_reservations(id, ts, family_id, kind, usd, settled, actual_usd, settled_at) values (?, ?, ?, ?, 0, true, ?, ?)
                    on conflict (id) do update set settled=true, actual_usd=excluded.actual_usd, settled_at=excluded.settled_at""",
                    str(p.get("reservation_id")), t, fam, p.get("kind"), dbl(p.get("actual_usd")), t);
            case "queue.licence" -> jdbc.update("update approach_queue set licence_confirmed=? where id=?::uuid",
                    Boolean.TRUE.equals(p.get("confirmed")), p.get("id"));
            case "family.stage" -> jdbc.update("update families set stage=?, status=coalesce(?, status), updated_at=? where id=?",
                    p.get("stage"), p.get("status"), t, fam);
            case "family.paused" -> jdbc.update("update families set paused=true, updated_at=? where id=?", t, fam);
            case "family.resumed" -> jdbc.update("update families set paused=(jsonb_array_length(holds) > 0), status='running', updated_at=? where id=?", t, fam);
            case "family.error" -> jdbc.update("update families set status='error', updated_at=? where id=?", t, fam);
            case "family.final" -> jdbc.update("update families set status=?, stage='done', tier=?, best_version=?, final=?::jsonb, paused=false, holds='[]'::jsonb, updated_at=? where id=?",
                    p.get("status"), p.get("best_tier"), intOrNull(p.get("best_version")), json(p), t, fam);
            case "tier.decided" -> {
                jdbc.update("update versions set tier=?, counts=?::jsonb where family_id=? and version=?", p.get("tier"), json(p), fam, ver);
                jdbc.update("update families set updated_at=? where id=?", t, fam);
            }
            case "version.created" -> jdbc.update("""
                    insert into versions(family_id, version, path, mode, parent, summary, created_at) values (?, ?, ?, ?, ?, ?, ?)
                    on conflict (family_id, version) do update set summary=excluded.summary, path=excluded.path""",
                    fam, ver, p.get("path"), p.get("mode"), intOrNull(p.get("parent")), p.get("summary"), t);
            case "version.validated" -> jdbc.update("""
                    insert into versions(family_id, version, validated, problems, validation, archive, sha256, created_at)
                    values (?, ?, ?, ?::jsonb, ?::jsonb, ?, ?, ?)
                    on conflict (family_id, version) do update set validated=excluded.validated, problems=excluded.problems,
                    validation=excluded.validation, archive=excluded.archive, sha256=excluded.sha256""",
                    fam, ver, Boolean.TRUE.equals(p.get("ok")), json(p.get("problems")), json(p.get("table")), p.get("archive"), p.get("sha256"), t);
            case "run.finished" -> {
                jdbc.update("""
                        insert into runs(event_id, family_id, version, model, jobs, passes, fails, unscored, blocked, cancelled, early_stopped, snapshots, ts)
                        values (?::uuid, ?, ?, ?, ?::jsonb, ?, ?, ?, ?, ?, ?, ?::jsonb, ?) on conflict (event_id) do nothing""",
                        id, fam, ver, p.get("model"), json(p.get("jobs")), intOrNull(p.get("passes")), intOrNull(p.get("fails")),
                        intOrNull(p.get("unscored")), intOrNull(p.get("blocked")), intOrNull(p.get("cancelled")),
                        Boolean.TRUE.equals(p.get("early_stopped")), json(p.get("snapshots")), t);
                for (Object o : (List<Object>) p.getOrDefault("trials", List.of())) {
                    Map<String, Object> tr = (Map<String, Object>) o;
                    jdbc.update("""
                            insert into trials(run_event_id, family_id, version, model, job, trial, reward, status, blocked, duration_s, cost_usd, gates, error)
                            values (?::uuid, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?::jsonb, ?) on conflict (job, trial) do update set reward=excluded.reward,
                            status=excluded.status, blocked=excluded.blocked, gates=excluded.gates, error=excluded.error""",
                            id, fam, ver, p.get("model"), tr.get("job"), tr.get("trial"), intOrNull(tr.get("reward")), tr.get("status"),
                            Boolean.TRUE.equals(tr.get("blocked")), intOrNull(tr.get("duration_s")), dbl(tr.get("cost_usd")),
                            json(tr.get("gates")), tr.get("error"));
                }
            }
            case "finding.created" -> jdbc.update("insert into findings(id, ts, family_id, version, category, summary, source, evidence) values (?::uuid, ?, ?, ?, ?, ?, ?, ?::jsonb) on conflict do nothing",
                    id, t, fam, ver, p.get("category"), p.get("summary"), p.get("source"), json(p.get("evidence")));
            case "qc.completed" -> jdbc.update("""
                    insert into qc_reviews(id, family_id, version, phase, recommendation, report, report_path, counts, ts)
                    values (?::uuid, ?, ?, ?, ?, ?::jsonb, ?, ?::jsonb, ?) on conflict do nothing""",
                    id, fam, ver, p.get("phase"), p.get("recommendation"), json(p.get("report")), p.get("report_path"),
                    json(p.get("counts")), t);
            case "feedback.received" -> jdbc.update("insert into feedback(id, ts, family_id, text) values (?::uuid, ?, ?, ?) on conflict do nothing",
                    id, t, fam, p.get("text"));
            case "cost.recorded" -> jdbc.update("""
                    insert into costs(id, ts, family_id, version, provider, model, kind, usd, tokens_in, tokens_out, billed)
                    values (?::uuid, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict do nothing""",
                    id, t, fam, ver, p.get("provider"), p.get("model"), p.get("kind"), dbl(p.get("usd")),
                    (long) dbl(p.get("tokens_in")), (long) dbl(p.get("tokens_out")), Boolean.TRUE.equals(p.get("billed")));
            case "dataset.stored" -> jdbc.update("""
                    insert into datasets(id, name, path, sha256, size, licence, source_url, notes, created_at)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict (id) do nothing""",
                    p.get("id"), p.get("name"), p.get("path"), p.get("sha256"), (long) dbl(p.get("size")), p.get("licence"),
                    p.get("source_url"), p.get("notes"), t);
            case "settings.changed" -> jdbc.update("insert into settings(key, value) values (?, ?) on conflict (key) do update set value=excluded.value",
                    p.get("key"), String.valueOf(p.get("value")));
            // limitfb: the Claude-limit flag (settings claude_limit / claude_limit:dryrun); an older event never overwrites a newer state
            case "claude.limited", "claude.restored" -> {
                String k = "dryrun".equals(String.valueOf(p.get("scope"))) ? "claude_limit:dryrun" : "claude_limit";
                List<String> cur = jdbc.queryForList("select value from settings where key=?", String.class, k);
                String curUpd = "";
                if (!cur.isEmpty() && cur.get(0) != null) {
                    try { curUpd = String.valueOf(((Map<String, Object>) om.readValue(cur.get(0), Map.class)).getOrDefault("updated_at", "")); }
                    catch (Exception ignored) { }
                }
                String upd = String.valueOf(p.getOrDefault("updated_at", t.toInstant().toString()));
                boolean newer = true;
                try { newer = curUpd.isEmpty() || OffsetDateTime.parse(upd).toInstant().compareTo(OffsetDateTime.parse(curUpd).toInstant()) >= 0; }
                catch (Exception ignored) { }
                if (newer) {
                    Map<String, Object> v = new LinkedHashMap<>(p);
                    v.put("updated_at", upd);
                    jdbc.update("insert into settings(key, value) values (?, ?) on conflict (key) do update set value=excluded.value", k, json(v));
                }
            }
            case "claude.probe" -> {
                String k = "dryrun".equals(String.valueOf(p.get("scope"))) ? "claude_limit:dryrun" : "claude_limit";
                List<String> cur = jdbc.queryForList("select value from settings where key=?", String.class, k);
                if (!cur.isEmpty() && cur.get(0) != null) {
                    try {
                        Map<String, Object> v = new LinkedHashMap<>((Map<String, Object>) om.readValue(cur.get(0), Map.class));
                        v.put("last_probe_at", p.get("at"));
                        v.put("last_probe_ok", p.get("ok"));
                        v.put("last_probe_detail", p.get("detail"));
                        jdbc.update("update settings set value=? where key=?", json(v), k);
                    } catch (Exception ignored) { }
                }
            }
            // ---------------------------------------------------------- approach queue
            case "queue.added" -> {
                queueLock();
                jdbc.update("""
                        insert into approach_queue(id, position, title, domain, target_tier, brief, notes, dataset_urls, licence, source, status, created_at,
                                                   licence_confirmed, dryrun, kind, family_id, version, rework, resume_from)
                        values (?::uuid, (select coalesce(max(position), 0) + 1 from approach_queue where status='queued'),
                                ?, ?, coalesce(?, 'HARD'), ?, ?, ?::jsonb, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?::jsonb, ?)
                        on conflict (id) do nothing""",
                        p.get("id"), p.get("title"), p.get("domain"), p.get("target_tier"), p.get("brief"), p.get("notes"),
                        json(p.get("dataset_urls") == null ? List.of() : p.get("dataset_urls")), p.get("licence"), p.get("source"), t,
                        Boolean.TRUE.equals(p.get("licence_confirmed")), Boolean.TRUE.equals(p.get("dryrun")),
                        "rework".equals(p.get("kind")) ? "rework" : "new", p.get("family_id"), intOrNull(p.get("version")),
                        p.get("rework") == null ? null : json(p.get("rework")), p.get("resume_from"));
                renumberQueue();
            }
            case "queue.resume_from" -> jdbc.update("update approach_queue set resume_from=? where id=?::uuid", p.get("path"), p.get("id"));
            // ---------------------------------------------------------- reference library (proposed cards)
            case "reference.drafted" -> jdbc.update("""
                    insert into reference_cards(id, family_id, trigger, attempt, status, category, tier, title, path, card_md,
                                                data_sourcing_step, dryrun, created_at)
                    values (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?) on conflict (id) do nothing""",
                    p.get("card_id"), fam, p.get("trigger"), intOrNull(p.get("attempt")), p.get("category"), p.get("tier"),
                    p.get("title"), p.get("path"), p.get("card_md"), intOrNull(p.get("data_sourcing_step")),
                    Boolean.TRUE.equals(p.get("dryrun")), t);
            case "reference.approved" -> jdbc.update("""
                    update reference_cards set status='approved', library_path=?, decided_by=?, reason=?, decided_at=?
                    where id=? and status='pending'""", p.get("library_path"), p.get("actor"), p.get("note"), t, p.get("card_id"));
            case "reference.rejected" -> jdbc.update("""
                    update reference_cards set status='rejected', decided_by=?, reason=?, decided_at=? where id=? and status='pending'""",
                    p.get("actor"), p.get("reason"), t, p.get("card_id"));
            case "queue.moved" -> {
                queueLock();
                moveQueueItem(String.valueOf(p.get("id")), intOrNull(p.get("position")));
                renumberQueue();
            }
            case "queue.removed" -> {
                queueLock();
                jdbc.update("update approach_queue set status='removed', position=null where id=?::uuid and status='queued'", p.get("id"));
                renumberQueue();
            }
            case "queue.started" -> {
                queueLock();
                jdbc.update("update approach_queue set status='started', position=null, family_id=?, started_at=? where id=?::uuid and status='queued'",
                        p.get("family_id"), t, p.get("id"));
                renumberQueue();
            }
            // ---------------------------------------------------------- research intake
            case "research.submitted" -> jdbc.update("""
                    insert into research_requests(id, title, notes, sources, status, created_at, updated_at)
                    values (?::uuid, ?, ?, ?::jsonb, ?, ?, ?) on conflict (id) do nothing""",
                    p.get("id"), p.get("title"), p.get("notes"), jsonList(p.get("sources")),
                    Boolean.TRUE.equals(p.get("queued")) ? "queued" : "scouting", t, t);
            case "research.started" -> jdbc.update("""
                    update research_requests set status='scouting', updated_at=? where id=?::uuid and status='queued'""",
                    t, p.get("request_id"));
            case "research.scouted" -> projectScouted(p, t);
            case "research.failed" -> {
                Object pid = p.get("proposal_id");
                String err = String.valueOf(p.get("error"));
                if (pid != null && !String.valueOf(pid).isBlank() && !"null".equals(String.valueOf(pid))) {
                    // A failed revision hands the proposal back to the operator with the error.
                    jdbc.update("update research_proposals set status='proposed', error=? where id=?::uuid and status='commented'",
                            "revision failed: " + err, String.valueOf(pid));
                    jdbc.update("update research_requests set updated_at=? where id=?::uuid", t, p.get("request_id"));
                } else {
                    jdbc.update("update research_requests set status='error', error=?, scout_runs=scout_runs+1, updated_at=? where id=?::uuid",
                            err, t, p.get("request_id"));
                }
            }
            case "proposal.approved" -> jdbc.update(
                    "update research_proposals set status='approved', queue_item_id=?::uuid, decided_at=? where id=?::uuid",
                    p.get("queue_item_id"), t, p.get("id"));
            case "proposal.commented" -> jdbc.update(
                    "update research_proposals set status='commented', comment=?, error=null where id=?::uuid",
                    p.get("comment"), p.get("id"));
            case "proposal.rejected" -> jdbc.update(
                    "update research_proposals set status='rejected', reject_reason=?, decided_at=? where id=?::uuid",
                    p.get("reason"), t, p.get("id"));
            // ---------------------------------------------------------- controls phase: Micro1 lifecycle, overrides, edits
            case "micro1.submitted" -> jdbc.update("""
                    insert into micro1_submissions(family_id, attempt, realm_task_id, realm_url, version, package_path, package_sha256,
                      submitted_at, outcome, results, note, created_at, updated_at, platform, external_id)
                    values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?::jsonb, ?, ?, ?, coalesce(?, 'realm'), coalesce(?, ?)) on conflict (family_id, attempt) do nothing""",
                    fam, intOrNull(p.get("attempt")), p.get("realm_task_id"), p.get("realm_url"), intOrNull(p.get("version")),
                    p.get("package_path"), p.get("package_sha256"), p.get("submitted_at") == null ? t : ts(p.get("submitted_at")),
                    p.get("outcome"), json(p.get("results") == null ? Map.of() : p.get("results")), p.get("note"), t, t,
                    p.get("platform") == null ? null : str(p.get("platform")),
                    p.get("external_id") == null ? null : str(p.get("external_id")),
                    p.get("realm_task_id") == null ? null : str(p.get("realm_task_id")));
            case "micro1.results" -> jdbc.update("update micro1_submissions set results=?::jsonb, note=coalesce(?, note), updated_at=? where family_id=? and attempt=?",
                    json(p.get("results") == null ? Map.of() : p.get("results")), p.get("note"), t, fam, intOrNull(p.get("attempt")));
            case "micro1.outcome" -> jdbc.update("update micro1_submissions set outcome=?, updated_at=? where family_id=? and attempt=?",
                    p.get("outcome"), t, fam, intOrNull(p.get("attempt")));
            case "micro1.rework_queued" -> jdbc.update("""
                    update micro1_submissions set rework_queue_item_id=?::uuid, outcome='rework_requested', updated_at=?
                    where family_id=? and attempt=?""", p.get("queue_item_id"), t, fam, intOrNull(p.get("attempt")));
            case "micro1.point" -> jdbc.update("""
                    insert into micro1_review_points(id, family_id, attempt, text, source, status, reply, ts, updated_at)
                    values (?::uuid, ?, ?, ?, ?, coalesce(?, 'open'), ?, ?, ?)
                    on conflict (id) do update set status=excluded.status, reply=excluded.reply, updated_at=excluded.updated_at""",
                    p.get("id"), fam, intOrNull(p.get("attempt")), str(p.get("text")), str(p.get("source")), p.get("status"),
                    p.get("reply"), t, t);
            case "tier.overridden" -> jdbc.update("update families set tier_override=?::jsonb, updated_at=? where id=?",
                    p.get("tier") == null ? null : json(p), t, fam);
            case "family.stage_settings" -> jdbc.update("update families set stage_overrides=?::jsonb, updated_at=? where id=?",
                    json(p.get("overrides") == null ? Map.of() : p.get("overrides")), t, fam);
            case "family.continued" -> jdbc.update("update families set status='running', stage=?, paused=false, holds='[]'::jsonb, updated_at=? where id=?",
                    String.valueOf(p.getOrDefault("stage", "continued")), t, fam);
            // ---------------------------------------------------------- lessons build (2026-12-01)
            case "lesson.proposed" -> jdbc.update("""
                    insert into lessons(id, status, taxonomy, rule, example, sources, origin, dryrun, created_at, updated_at)
                    values (?, 'proposed', ?, ?, ?, ?::jsonb, ?, ?, ?, ?) on conflict (id) do nothing""",
                    str(p.get("id")), str(p.getOrDefault("taxonomy", "other")), str(p.get("rule")), str(p.get("example")),
                    jsonList(p.get("sources")), str(p.get("origin")), Boolean.TRUE.equals(p.get("dryrun")), t, t);
            case "lesson.merged" -> jdbc.update("""
                    update lessons set sources = sources || ?::jsonb, merged_count = merged_count + 1, updated_at = ?,
                      rule = case when status = 'proposed' and cast(? as text) is not null then cast(? as text) else rule end where id = ?""",
                    jsonList(p.get("sources")), t, p.get("rule"), p.get("rule"), str(p.get("id")));
            case "lesson.edited" -> jdbc.update("""
                    update lessons set rule = coalesce(?, rule), example = coalesce(?, example), taxonomy = coalesce(?, taxonomy),
                      history = history || jsonb_build_array(?::jsonb), updated_at = ? where id = ? and status <> 'rejected'""",
                    p.get("rule"), p.get("example"), p.get("taxonomy"),
                    json(Map.of("at", t.toInstant().toString(), "by", str(p.get("actor")), "old", p.getOrDefault("old", Map.of()))),
                    t, str(p.get("id")));
            case "lesson.approved" -> jdbc.update("""
                    update lessons set status = 'approved', rule = coalesce(?, rule), example = coalesce(?, example),
                      taxonomy = coalesce(?, taxonomy), decided_by = ?, decided_at = ?, reason = ?, updated_at = ?
                    where id = ? and status = 'proposed'""",
                    p.get("rule"), p.get("example"), p.get("taxonomy"), str(p.get("actor")), t, p.get("note"), t, str(p.get("id")));
            case "lesson.rejected" -> jdbc.update("""
                    update lessons set status = 'rejected', decided_by = ?, decided_at = ?, reason = ?, updated_at = ?
                    where id = ? and status <> 'rejected'""", str(p.get("actor")), t, p.get("reason"), t, str(p.get("id")));
            case "lesson.repeated" -> {
                int ins = jdbc.update("""
                        insert into lesson_repeats(event_id, lesson_id, family_id, version, source, phase, evidence, link, ts)
                        values (?::uuid, ?, ?, ?, ?, ?, ?, ?, ?) on conflict do nothing""",
                        id, str(p.get("lesson_id")), fam, ver, p.get("source"), p.get("phase"), p.get("evidence"), p.get("link"), t);
                if (ins > 0) jdbc.update("update lessons set repeat_count = repeat_count + 1, last_repeat_at = ? where id = ?",
                        t, str(p.get("lesson_id")));
            }
            case "version.hard_candidate" -> jdbc.update("update versions set hard_candidate = true where family_id = ? and version = ?", fam, ver);
            case "version.zero_pass_analysis" -> jdbc.update("""
                    update versions set hard_candidate = true, zero_pass_analysis = ?::jsonb where family_id = ? and version = ?""",
                    json(Map.of("analysis", p.getOrDefault("analysis", Map.of()), "path", str(p.get("path")),
                            "transcript", str(p.get("transcript")), "mock", Boolean.TRUE.equals(p.get("mock")), "at", t.toInstant().toString())),
                    fam, ver);
            case "file.edited" -> {
                Map<String, Object> d = p.get("diff") instanceof Map<?, ?> dm ? (Map<String, Object>) dm : Map.of();
                jdbc.update("""
                        insert into file_edits(id, ts, family_id, version, from_version, path, old_sha256, new_sha256, note, actor,
                          created_version, warning, diff) values (?::uuid, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?::jsonb) on conflict do nothing""",
                        id, t, fam, ver, intOrNull(p.get("from_version")), p.get("path"), p.get("old_sha256"), p.get("new_sha256"),
                        p.get("note"), p.get("actor"), Boolean.TRUE.equals(p.get("created_version")), p.get("warning"), json(d));
            }
            // ---------------------------------------------------------- desk (what a person must do)
            case "desk.item.created" -> projectDeskCreated(id, fam, p, t);
            case "desk.item.resolved" -> projectDeskResolved(p, t);
            default -> { }
        }
        return true;
    }

    private static String clip(String s, int n) {
        return s.length() > n ? s.substring(0, n) : s;
    }

    /** The key that makes one desk item per (source, kind, target), whatever their length. */
    public static String deskKey(String source, String kind, String target) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest((source + "\0" + kind + "\0" + target).getBytes(StandardCharsets.UTF_8)));
        } catch (Exception e) { throw new IllegalStateException(e); }
    }

    private static Map<String, Object> deskStep(String status, Timestamp t, String actor, String note) {
        Map<String, Object> h = new LinkedHashMap<>();
        h.put("status", status); h.put("at", t.toInstant().toString()); h.put("actor", actor); h.put("note", note);
        return h;
    }

    /**
     * One item per (source, kind, target). A repeat changes nothing, except that reopen=true opens a done item again
     * (an approved action that already ran is asked for again). A malformed payload is skipped, never thrown, so one bad
     * event cannot stall the consumer.
     */
    @SuppressWarnings("unchecked")
    private void projectDeskCreated(String eventId, String fam, Map<String, Object> p, Timestamp t) {
        String source = clip(str(p.get("source")).trim(), 300);
        String kind = clip(str(p.get("kind")).trim(), 200);
        String target = clip(str(p.get("target")).trim(), 2000);
        if (!DESK_SOURCE.matcher(source).matches() || kind.isEmpty() || target.isEmpty()) return;
        String family = fam != null && !fam.isBlank() ? fam : source.startsWith("family:") ? source.substring(7) : null;
        Map<String, Object> details = p.get("details") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
        boolean reopen = Boolean.TRUE.equals(p.get("reopen"));
        String by = clip(p.get("actor") == null ? "pipeline" : str(p.get("actor")), 200);
        jdbc.update("""
                insert into desk_items(id, dkey, source, kind, target, family_id, evidence, details, status, created_at, created_by,
                  history, updated_at)
                values (?::uuid, ?, ?, ?, ?, ?, ?, ?::jsonb, 'open', ?, ?, jsonb_build_array(?::jsonb), ?)
                on conflict (dkey) do update set status='open', evidence=excluded.evidence, details=excluded.details,
                  family_id=coalesce(excluded.family_id, desk_items.family_id), created_at=excluded.created_at,
                  created_by=excluded.created_by, resolved_at=null, actor=null, note=null,
                  history=desk_items.history || excluded.history, updated_at=excluded.updated_at
                where desk_items.status='done' and cast(? as boolean)""",
                eventId, deskKey(source, kind, target), source, kind, target, family, clip(str(p.get("evidence")), 4000),
                json(details), t, by, json(deskStep("open", t, by, reopen ? "asked for again" : "asked for")), t, reopen);
    }

    /**
     * A person, or the pipeline once an approved action ran, resolves an item. Allowed: open to approved (approval
     * requests only), done or dismissed; approved to done or dismissed; done or dismissed back to open. Anything else is
     * ignored.
     */
    private void projectDeskResolved(Map<String, Object> p, Timestamp t) {
        String did = str(p.get("id")).trim();
        String to = str(p.get("status")).trim();
        if (!DESK_STATUSES.contains(to)) return;
        try { UUID.fromString(did); } catch (Exception e) { return; }
        String actor = clip(p.get("actor") == null ? "pipeline" : str(p.get("actor")), 200);
        String note = clip(str(p.get("note")), 2000);
        boolean reopen = "open".equals(to);
        jdbc.update("""
                update desk_items set status=?, note=?, actor=?, resolved_at=?, updated_at=?,
                  history = history || jsonb_build_array(?::jsonb)
                where id=?::uuid and (
                  (status='open' and ? in ('approved', 'done', 'dismissed') and (? <> 'approved' or kind like 'approve:%'))
                  or (status='approved' and ? in ('done', 'dismissed'))
                  or (status in ('done', 'dismissed') and ? = 'open'))""",
                to, note.isEmpty() ? null : note, reopen ? null : actor, reopen ? null : t, t,
                json(deskStep(to, t, actor, note)), did, to, to, to, to);
    }

    private String jsonList(Object o) {
        if (o == null) return "[]";
        if (o instanceof Collection<?>) return json(o);
        return json(List.of(o));
    }

    /** One scout run: inserts its proposals; a revision supersedes the commented proposal (if it produced any). */
    @SuppressWarnings("unchecked")
    private void projectScouted(Map<String, Object> p, Timestamp t) {
        String rid = String.valueOf(p.get("request_id"));
        Object parent = p.get("proposal_id");
        boolean revise = "revise".equals(String.valueOf(p.get("mode"))) && parent != null && !"null".equals(String.valueOf(parent));
        List<Object> props = p.get("proposals") instanceof List<?> l ? (List<Object>) l : List.of();
        int inserted = 0;
        for (Object o : props) {
            if (!(o instanceof Map<?, ?> mm)) continue;
            Map<String, Object> x = (Map<String, Object>) mm;
            Integer rev = intOrNull(x.get("revision"));
            inserted += jdbc.update("""
                    insert into research_proposals(id, request_id, parent_id, revision, run_id, source_ref, verdict, title, domain, target_tier,
                      tier_guess, brief, licence, licence_confirmed, dataset_urls, rules_met, rules_broken, risks, status, created_at)
                    values (?::uuid, ?::uuid, ?::uuid, ?, ?, ?, ?, ?, ?, coalesce(?, 'HARD'), ?, ?, ?, ?, ?::jsonb, ?::jsonb, ?::jsonb, ?::jsonb, 'proposed', ?)
                    on conflict (id) do nothing""",
                    x.get("id"), rid, x.get("parent_id"), rev == null ? 1 : rev, p.get("run_id"), x.get("source_ref"), x.get("verdict"),
                    x.get("title"), x.get("domain"), x.get("target_tier"), x.get("tier_guess"), x.get("brief"), x.get("licence"),
                    Boolean.TRUE.equals(x.get("licence_confirmed")), jsonList(x.get("dataset_urls")), jsonList(x.get("rules_met")),
                    jsonList(x.get("rules_broken")), jsonList(x.get("risks")), t);
        }
        if (revise) {
            if (inserted > 0)
                jdbc.update("update research_proposals set status='superseded', decided_at=? where id=?::uuid and status in ('commented', 'proposed')",
                        t, String.valueOf(parent));
            else
                jdbc.update("update research_proposals set status='proposed', error='the revision returned no proposals' where id=?::uuid and status='commented'",
                        String.valueOf(parent));
        }
        jdbc.update("""
                update research_requests set status='ready', error=case when ? then error else null end, scout_runs=scout_runs+1, updated_at=?,
                  source_verdicts = case when ? and jsonb_array_length(source_verdicts) > 0 then source_verdicts else ?::jsonb end,
                  injection_notes = injection_notes || ?::jsonb
                where id=?::uuid""",
                revise, t, revise, jsonList(p.get("sources")), jsonList(p.get("injection_notes")), rid);
    }

    private void queueLock() {
        jdbc.execute("select pg_advisory_xact_lock(" + QUEUE_PROJECTION_LOCK + ")");
    }

    /** Moves a queued item to position {@code target} (clamped to 1..n), shifting the items in between. */
    private void moveQueueItem(String id, Integer target) {
        if (target == null) return;
        List<Integer> cur = jdbc.queryForList("select position from approach_queue where id=?::uuid and status='queued'", Integer.class, id);
        if (cur.isEmpty() || cur.get(0) == null) return;
        int from = cur.get(0);
        int n = jdbc.queryForObject("select count(*) from approach_queue where status='queued'", Integer.class);
        int to = Math.max(1, Math.min(n, target));
        if (to < from) jdbc.update("update approach_queue set position=position+1 where status='queued' and position>=? and position<?", to, from);
        else if (to > from) jdbc.update("update approach_queue set position=position-1 where status='queued' and position>? and position<=?", from, to);
        jdbc.update("update approach_queue set position=? where id=?::uuid", to, id);
    }

    /** Keeps queued positions contiguous (1..n); non-queued items have no position. */
    private void renumberQueue() {
        jdbc.update("""
                update approach_queue q set position = r.rn
                from (select id, row_number() over (order by position nulls last, created_at, id) as rn
                      from approach_queue where status='queued') r
                where q.id = r.id and q.position is distinct from r.rn""");
    }
}
