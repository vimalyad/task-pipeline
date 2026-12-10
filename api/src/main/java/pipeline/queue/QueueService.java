package pipeline.queue;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.event.EventListener;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import pipeline.events.EventApplied;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.Statement;
import java.util.*;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.BooleanSupplier;

/**
 * Approach queue: queued approaches start automatically, lowest position first, while fewer than
 * max_active_families non-legacy families are active and the pipeline is not globally paused.
 * Every change is an event (queue.added / queue.moved / queue.removed / queue.started, settings.changed),
 * projected by EventStore into approach_queue and settings.
 */
@Service
public class QueueService {
    private static final Logger log = LoggerFactory.getLogger(QueueService.class);
    public static final String MAX_ACTIVE_KEY = "max_active_families";
    public static final int MAX_ACTIVE_DEFAULT = 1, MAX_ACTIVE_LIMIT = 5;
    /** Postgres session advisory-lock key held while a start decision is made (scheduler and start-now). */
    private static final long START_LOCK_KEY = 727_002L;
    private static final Set<String> DONE_STATUSES = Set.of("final", "failed", "dropped", "rejected");

    static final String ACTIVE_WHERE = """
            not legacy and id not like 'legacy-%' and id not like 'smoke-test%'
            and not dryrun and id not like 'dryrun-%'
            and coalesce(status, '') not in ('final', 'failed', 'dropped', 'rejected')""";
    private static final String ITEM_COLS = """
            id::text as id, position, title, domain, target_tier, brief, notes, source, status, family_id, created_at, started_at,
            dataset_urls::text as dataset_urls, licence, licence_confirmed, dryrun, kind, version, rework::text as rework, resume_from""";
    /** Folders a queue item may resume from (partial builds of earlier teams; dry-run copies). The sandbox helper mounts only these. */
    public static final List<String> RESUME_ROOTS = List.of("/home/coder/evals/tasks/archive/iterations/", "/home/coder/runs/new-tasks/",
            "/home/coder/pipeline/data/dryrun/partials/");

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final FamilyService families;
    private final DataSource ds;
    private final ObjectMapper om;
    private final ReentrantLock lock = new ReentrantLock();
    private final ExecutorService nudges = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "queue-nudge");
        t.setDaemon(true);
        return t;
    });
    private final AtomicBoolean nudgePending = new AtomicBoolean();
    private volatile String lastNote = "";
    private volatile long lastNoteAt = 0;

    private final pipeline.ops.OpsService ops;

    public QueueService(JdbcTemplate jdbc, EventBus bus, FamilyService families, DataSource ds, ObjectMapper om, pipeline.ops.OpsService ops) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.families = families;
        this.ds = ds;
        this.om = om;
        this.ops = ops;
    }

    /** HTTP-mappable failure. */
    public static class QueueException extends RuntimeException {
        public final int status;
        public QueueException(int status, String message) {
            super(message);
            this.status = status;
        }
    }

    // ------------------------------------------------------------------ reads
    public boolean paused() {
        return "true".equals(families.setting("global_paused"));
    }

    public int maxActive() {
        try {
            int n = Integer.parseInt(String.valueOf(families.setting(MAX_ACTIVE_KEY)).trim());
            return Math.max(1, Math.min(MAX_ACTIVE_LIMIT, n));
        } catch (Exception e) {
            return MAX_ACTIVE_DEFAULT;
        }
    }

    public List<Map<String, Object>> active() {
        return jdbc.queryForList("select id as family_id, name, status, stage from families where " + ACTIVE_WHERE + " order by created_at");
    }

    private int activeCount() {
        return jdbc.queryForObject("select count(*) from families where " + ACTIVE_WHERE, Integer.class);
    }

    private int queuedCount() {
        return jdbc.queryForObject("select count(*) from approach_queue where status='queued'", Integer.class);
    }

    public Map<String, Object> list(boolean all) {
        return list(all, false);
    }

    /** Dry-run items are hidden unless asked for (?dryrun=1), so the real queue always shows only real items. */
    public Map<String, Object> list(boolean all, boolean withDryrun) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("max_active", maxActive());
        out.put("global_paused", paused());
        out.put("intake_paused", ops.intakePaused());
        out.put("claude_limited", ops.claudeLimited("real"));
        out.put("active", active());
        String q = "select " + ITEM_COLS + " from approach_queue"
                + " where " + (withDryrun ? "true" : "not dryrun") + (all ? "" : " and status='queued'")
                + " order by (status <> 'queued'), position nulls last, coalesce(started_at, created_at), id";
        out.put("items", jdbc.queryForList(q).stream().map(this::shape).toList());
        return out;
    }

    public Map<String, Object> item(String id) {
        if (!isUuid(id)) return null;
        List<Map<String, Object>> r = jdbc.queryForList("select " + ITEM_COLS + " from approach_queue where id=?::uuid", id);
        return r.isEmpty() ? null : shape(r.get(0));
    }

    private Map<String, Object> shape(Map<String, Object> row) {
        Map<String, Object> m = new LinkedHashMap<>(row);
        try {
            m.put("dataset_urls", om.readValue(String.valueOf(row.get("dataset_urls")), new TypeReference<List<String>>() { }));
        } catch (Exception e) {
            m.put("dataset_urls", List.of());
        }
        Object rw = row.get("rework");
        try {
            m.put("rework", rw == null ? null : om.readValue(String.valueOf(rw), Map.class));
        } catch (Exception e) {
            m.put("rework", null);
        }
        return m;
    }

    private Map<String, Object> queuedItem(String id) {
        Map<String, Object> it = item(id);
        if (it == null) throw new QueueException(404, "no queue item " + id);
        if (!"queued".equals(it.get("status"))) throw new QueueException(409, "queue item is " + it.get("status") + ", not queued");
        return it;
    }

    // ------------------------------------------------------------------ writes (all via events)
    public Map<String, Object> add(Map<String, Object> body) {
        return add(body, null);
    }

    /**
     * internal (never from the HTTP body): kind ("new" | "rework"), family_id, version, rework (the brief's structured
     * parts) and position (1-based; the item is added at the end, then moved there).
     */
    public Map<String, Object> add(Map<String, Object> body, Map<String, Object> internal) {
        String title = str(body.get("title")), domain = str(body.get("domain")), brief = str(body.get("brief"));
        if (title.isBlank()) throw new QueueException(400, "title is required");
        if (domain.isBlank()) throw new QueueException(400, "domain is required");
        if (brief.isBlank()) throw new QueueException(400, "brief is required");
        String tier = str(body.get("target_tier")).isBlank() ? "HARD" : str(body.get("target_tier")).trim().toUpperCase(Locale.ROOT);
        List<String> urls = new ArrayList<>();
        Object du = body.get("dataset_urls");
        if (du instanceof Collection<?> c) { for (Object o : c) if (o != null && !String.valueOf(o).isBlank()) urls.add(String.valueOf(o).trim()); }
        else if (du != null) for (String u : String.valueOf(du).split("\\s+")) if (!u.isBlank()) urls.add(u);
        String id = UUID.randomUUID().toString();
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id); p.put("title", title.trim()); p.put("domain", domain.trim()); p.put("target_tier", tier); p.put("brief", brief);
        p.put("notes", nullIfBlank(body.get("notes"))); p.put("dataset_urls", urls);
        p.put("licence", nullIfBlank(body.get("licence"))); p.put("source", nullIfBlank(body.get("source")));
        // G37: the licence is confirmed by a human (POST /api/queue/{id}/licence); unconfirmed items are skipped by the scheduler.
        String notes = str(body.get("notes"));
        p.put("licence_confirmed", Boolean.TRUE.equals(body.get("licence_confirmed")) && !notes.startsWith("LICENCE CHECK PENDING"));
        if (Boolean.TRUE.equals(body.get("_dryrun"))) p.put("dryrun", true);   // only the internal dry-run API sets this
        if (body.get("resume_from") != null && !String.valueOf(body.get("resume_from")).isBlank())
            p.put("resume_from", resumePath(body.get("resume_from")));
        p.put("kind", "new");
        Integer position = null;
        if (internal != null) {
            if ("rework".equals(internal.get("kind"))) {
                p.put("kind", "rework");
                p.put("family_id", internal.get("family_id"));
                p.put("version", internal.get("version"));
                p.put("rework", internal.get("rework"));
            }
            if (internal.get("licence_confirmed") != null) p.put("licence_confirmed", Boolean.TRUE.equals(internal.get("licence_confirmed")));
            if (Boolean.TRUE.equals(internal.get("dryrun"))) p.put("dryrun", true);
            position = intOrNull(internal.get("position"));
        }
        bus.publish("queue.added", (String) p.get("family_id"), null, p);
        await(() -> item(id) != null, 10_000);
        if (position != null && position >= 1 && item(id) != null) {
            try { move(id, position); } catch (QueueException e) { log.warn("queue: could not move new item {} to {}: {}", id, position, e.getMessage()); }
        }
        Map<String, Object> it = item(id);
        log.info("queue: added '{}' ({}) at position {}", title, id, it == null ? "?" : it.get("position"));
        if (it != null) return it;
        Map<String, Object> pending = new LinkedHashMap<>(p);
        pending.put("status", "queued"); pending.put("position", null);
        return pending;
    }

    public Map<String, Object> move(String id, Object position) {
        Integer pos = intOrNull(position);
        if (pos == null || pos < 1) throw new QueueException(400, "position must be an integer >= 1");
        Map<String, Object> it = queuedItem(id);
        int to = Math.min(pos, queuedCount());
        int from = ((Number) it.get("position")).intValue();
        if (to != from) {
            bus.publish("queue.moved", null, null, new LinkedHashMap<>(Map.of("id", id, "position", to, "from", from)));
            await(() -> { Map<String, Object> x = item(id); return x != null && Objects.equals(intOrNull(x.get("position")), to); }, 10_000);
            log.info("queue: moved '{}' from {} to {}", it.get("title"), from, to);
        }
        return item(id);
    }

    public Map<String, Object> remove(String id) {
        Map<String, Object> it = queuedItem(id);
        bus.publish("queue.removed", null, null, new LinkedHashMap<>(Map.of("id", id, "position", it.get("position"))));
        await(() -> "removed".equals(String.valueOf(item(id).get("status"))), 10_000);
        log.info("queue: removed '{}' ({})", it.get("title"), id);
        return item(id);
    }

    /** Resume a partial build: the item's family starts from this folder instead of a fresh design (null clears it). */
    public Map<String, Object> setResumeFrom(String id, Object path) {
        Map<String, Object> it = queuedItem(id);
        String rp = path == null || String.valueOf(path).isBlank() ? null : resumePath(path);
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id); p.put("path", rp); p.put("title", String.valueOf(it.get("title")));
        bus.publish("queue.resume_from", null, null, p);
        await(() -> { Map<String, Object> x = item(id); return x != null && Objects.equals(rp, x.get("resume_from")); }, 10_000);
        log.info("queue: resume_from of '{}' ({}) set to {}", it.get("title"), id, rp);
        return item(id);
    }

    /** An existing folder (real path) under one of RESUME_ROOTS. */
    static String resumePath(Object o) {
        String s = String.valueOf(o).trim();
        try {
            java.nio.file.Path real = java.nio.file.Path.of(s).toRealPath();
            String r = real.toString();
            boolean ok = java.nio.file.Files.isDirectory(real) && RESUME_ROOTS.stream().anyMatch(r::startsWith);
            if (!ok) throw new QueueException(400, "resume_from must be an existing folder under " + RESUME_ROOTS);
            return r;   // the real path (runs/new-tasks/X resolves to evals/tasks/archive/iterations/X)
        } catch (QueueException e) {
            throw e;
        } catch (Exception e) {
            throw new QueueException(400, "resume_from " + s + " does not exist");
        }
    }

    /** G37: a human confirms (or withdraws) the licence of a queued item. */
    public Map<String, Object> setLicence(String id, Object confirmed) {
        if (!(confirmed instanceof Boolean b)) throw new QueueException(400, "confirmed must be true or false");
        Map<String, Object> it = item(id);
        if (it == null) throw new QueueException(404, "no queue item " + id);
        bus.publish("queue.licence", null, null, new LinkedHashMap<>(Map.of("id", id, "confirmed", b, "title", String.valueOf(it.get("title")))));
        await(() -> { Map<String, Object> x = item(id); return x != null && b.equals(x.get("licence_confirmed")); }, 10_000);
        log.info("queue: licence of '{}' ({}) set to confirmed={}", it.get("title"), id, b);
        if (b) nudge("licence confirmed");
        return item(id);
    }

    public Map<String, Object> setMaxActive(Object value) {
        Integer n = intOrNull(value);
        if (n == null || n < 1 || n > MAX_ACTIVE_LIMIT) throw new QueueException(400, "value must be an integer from 1 to " + MAX_ACTIVE_LIMIT);
        bus.publish("settings.changed", null, null, Map.of("key", MAX_ACTIVE_KEY, "value", String.valueOf(n)));
        await(() -> String.valueOf(n).equals(families.setting(MAX_ACTIVE_KEY)), 10_000);
        log.info("queue: max_active_families set to {}", n);
        return Map.of("max_active", maxActive());
    }

    /** Starts the item now, even beyond max_active, but never while globally paused. */
    public Map<String, Object> startNow(String id) {
        Map<String, Object> first = queuedItem(id);
        boolean dry = Boolean.TRUE.equals(first.get("dryrun"));
        if (paused() && !dry) throw new QueueException(409, "the pipeline is globally paused; resume it before starting an approach");
        if (!Boolean.TRUE.equals(first.get("licence_confirmed")))
            throw new QueueException(409, "the licence of this item is not confirmed (POST /api/queue/" + id + "/licence {\"confirmed\": true})");
        lock.lock();
        try (Connection c = ds.getConnection()) {
            if (!advisoryLock(c, 15_000)) throw new QueueException(409, "the queue scheduler is busy; try again");
            try {
                if (paused() && !dry) throw new QueueException(409, "the pipeline is globally paused; resume it before starting an approach");
                startItem(queuedItem(id), "start-now");
            } finally {
                advisoryUnlock(c);
            }
        } catch (QueueException e) {
            throw e;
        } catch (Exception e) {
            log.error("queue: start-now of {} failed", id, e);
            throw new QueueException(500, "start failed: " + e.getMessage());
        } finally {
            lock.unlock();
        }
        return item(id);
    }

    // ------------------------------------------------------------------ scheduler
    @Scheduled(initialDelay = 30_000, fixedDelay = 30_000)
    public void tick() {
        runOnce("timer");
    }

    /** Re-check right after a family finishes, an item is added, the pipeline resumes, or max-active changes. */
    @EventListener
    public void onEvent(EventApplied e) {
        String type = e.type();
        Map<String, Object> p = e.payload();
        boolean trigger = switch (type) {
            case "family.final", "queue.added" -> true;
            case "family.stage" -> DONE_STATUSES.contains(String.valueOf(p.get("status")));
            case "settings.changed" -> MAX_ACTIVE_KEY.equals(p.get("key"))
                    || ("global_paused".equals(p.get("key")) && "false".equals(String.valueOf(p.get("value"))))
                    || ("queue_intake_paused".equals(p.get("key")) && "false".equals(String.valueOf(p.get("value"))));
            case "claude.restored" -> true;
            default -> false;
        };
        if (trigger) nudge("after " + type);
    }

    private void nudge(String reason) {
        if (!nudgePending.compareAndSet(false, true)) return;
        nudges.submit(() -> {
            try { Thread.sleep(1_000); } catch (InterruptedException ignored) { }
            nudgePending.set(false);
            runOnce(reason);
        });
    }

    public void runOnce(String reason) {
        lock.lock();
        try (Connection c = ds.getConnection()) {
            if (!advisoryLock(c, 0)) {
                log.info("queue: another scheduler run holds the lock, skipping ({})", reason);
                return;
            }
            try {
                schedule(reason);
            } finally {
                advisoryUnlock(c);
            }
        } catch (Exception e) {
            log.error("queue: scheduler run failed ({})", reason, e);
        } finally {
            lock.unlock();
        }
    }

    private void schedule(String reason) throws Exception {
        int queued = queuedCount();
        // dry-run items start whatever the real gates say (they have their own Claude-limit scope); real items never do here
        if (families.dryrunEnabled()) scheduleDryrun(reason);
        if (paused()) {
            note(reason, "queue: globally paused, not starting (" + queued + " queued)");
            return;
        }
        // limitfb gates: the manual intake pause, then the Claude-limit flag. Running families continue either way.
        if (ops.intakePaused()) {
            note(reason, "queue: intake paused (queue_intake_paused), not starting new items (" + queued + " queued)");
            return;
        }
        if (ops.claudeLimited("real")) {
            Object until = ops.claude("real").get("until");
            note(reason, "queue: Claude limit reached" + (until != null ? " (resets " + until + ")" : "") + ", not starting new items ("
                    + queued + " queued)");
            return;
        }
        int max = maxActive();
        int active = activeCount();
        if (queued == 0) {
            note(reason, "queue: nothing queued (" + active + "/" + max + " active)");
            return;
        }
        if (active >= max) {
            note(reason, "queue: " + active + "/" + max + " families active, not starting (" + queued + " queued)");
            return;
        }
        for (int i = 0; i < MAX_ACTIVE_LIMIT && active < max && !paused(); i++) {
            // G37: the next item whose licence is confirmed; skipped items keep their position.
            List<String> next = jdbc.queryForList("select id::text from approach_queue where status='queued' and licence_confirmed and not dryrun order by position, created_at limit 1", String.class);
            int skipped = jdbc.queryForObject("select count(*) from approach_queue where status='queued' and not licence_confirmed and not dryrun", Integer.class);
            if (skipped > 0) note(reason, "queue: skipping " + skipped + " item(s) whose licence is not confirmed");
            if (next.isEmpty()) break;
            log.info("queue: {}/{} active, starting next item ({})", active, max, reason);
            startItem(item(next.get(0)), "scheduler (" + reason + ")");
            active = activeCount();
        }
        lastNote = "";
    }

    /**
     * Dry run only ([dryrun] enabled = true): while globally paused, internal dry-run queue items (never real ones) still start,
     * so the licence gate can be tested without starting a real approach. Same licence rule as real items.
     */
    private void scheduleDryrun(String reason) throws Exception {
        if (ops.claudeLimited("dryrun")) {
            int n = jdbc.queryForObject("select count(*) from approach_queue where status='queued' and dryrun", Integer.class);
            if (n > 0) note(reason, "queue: dry run: Claude limit (dry-run scope) reached, not starting dry-run items (" + n + " queued)");
            return;
        }
        int activeDry = jdbc.queryForObject("""
                select count(*) from families where dryrun and approach->>'queue_item_id' is not null
                and coalesce(status, '') not in ('final', 'failed', 'dropped', 'rejected')""", Integer.class);
        if (activeDry >= 1) return;
        List<String> next = jdbc.queryForList("select id::text from approach_queue where status='queued' and dryrun and licence_confirmed order by position, created_at limit 1", String.class);
        if (next.isEmpty()) return;
        int skipped = jdbc.queryForObject("select count(*) from approach_queue where status='queued' and dryrun and not licence_confirmed", Integer.class);
        log.info("queue: dry run: starting dry-run item {} (skipping {} unconfirmed dry-run item(s)) ({})", next.get(0), skipped, reason);
        startItem(item(next.get(0)), "dryrun scheduler (" + reason + ")");
    }

    /** Logs at INFO when the message changes, when triggered by an event, or every 10 minutes; DEBUG otherwise. */
    private void note(String reason, String msg) {
        long now = System.currentTimeMillis();
        String full = msg + " [" + reason + "]";
        if (!msg.equals(lastNote) || !"timer".equals(reason) || now - lastNoteAt > 600_000) {
            log.info(full);
            lastNote = msg;
            lastNoteAt = now;
        } else {
            log.debug(full);
        }
    }

    /** Caller holds the start lock. Creates the family through FamilyService, then emits queue.started. */
    @SuppressWarnings("unchecked")
    private void startItem(Map<String, Object> it, String by) throws Exception {
        String id = String.valueOf(it.get("id"));
        String title = String.valueOf(it.get("title"));
        if ("rework".equals(it.get("kind"))) {
            startRework(it, by);
            return;
        }
        // A family may already exist for this item if a previous start died between family.created and queue.started.
        List<String> existing = jdbc.queryForList("select id from families where approach->>'queue_item_id' = ? order by created_at limit 1", String.class, id);
        String familyId;
        if (!existing.isEmpty()) {
            familyId = existing.get(0);
            log.warn("queue: item '{}' ({}) already has family {}; marking it started", title, id, familyId);
        } else {
            log.info("queue: starting '{}' (item {}, position {}) via {}", title, id, it.get("position"), by);
            Map<String, Object> extra = new LinkedHashMap<>();
            extra.put("queue_item_id", id);
            extra.put("source", it.get("source"));
            extra.put("notes", it.get("notes"));
            if (it.get("resume_from") != null) extra.put("resume_from", it.get("resume_from"));   // the design and first build resume it
            if (Boolean.TRUE.equals(it.get("dryrun"))) {
                extra.put("dryrun", new LinkedHashMap<>(Map.of("scenario", "queue-item", "script", Map.of())));
                extra.put("timeouts", Map.of("heartbeat_s", 60, "retry_initial_s", 5));
            }
            FamilyService.Created c = families.create(title, str(it.get("domain")), str(it.get("brief")), str(it.get("target_tier")),
                    (List<String>) it.get("dataset_urls"), str(it.get("licence")), str(it.get("notes")), null, extra);
            familyId = c.id();
        }
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id); p.put("family_id", familyId); p.put("title", title); p.put("by", by);
        bus.publish("queue.started", familyId, null, p);
        String fid = familyId;
        boolean ok = await(() -> {
            Map<String, Object> x = item(id);
            return x != null && "started".equals(x.get("status"))
                    && jdbc.queryForObject("select count(*) from families where id=?", Integer.class, fid) > 0;
        }, 20_000);
        log.info("queue: started family {} from '{}' ({}){}", familyId, title, id, ok ? "" : " (projection still pending)");
    }

    /**
     * A rework item never creates a family: it continues the SAME family in a new workflow run (FamilyService.continueFamily)
     * with the rework brief: a revision of kind rework (BetterRate revise settings, the points as required fixes), then
     * validate, oracle, QC, the instruction gate (prefilled), the ladder and a clean package.
     */
    @SuppressWarnings("unchecked")
    private void startRework(Map<String, Object> it, String by) throws Exception {
        String id = String.valueOf(it.get("id"));
        String fid = String.valueOf(it.get("family_id"));
        Map<String, Object> rw = it.get("rework") instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : new LinkedHashMap<>();
        rw.put("queue_item_id", id);
        rw.put("brief", it.get("brief"));
        if (it.get("version") != null) rw.put("version", it.get("version"));
        String st = jdbc.queryForList("select status from families where id=?", String.class, fid).stream().findFirst().orElse(null);
        boolean already = jdbc.queryForObject("""
                select count(*) from events where family_id=? and type='family.continued' and payload->>'queue_item_id'=?""", Integer.class, fid, id) > 0;
        if (!already) {
            if (st == null) throw new IllegalStateException("rework item " + id + ": no family " + fid);
            log.info("queue: starting rework of family {} (item {}, attempt {}) via {}", fid, id, rw.get("attempt"), by);
            Map<String, Object> extra = new LinkedHashMap<>();
            extra.put("rework", rw);
            extra.put("queue_item_id", id);
            families.continueFamily(fid, "rework", extra);
        } else {
            log.warn("queue: rework item {} already continued family {}; marking it started", id, fid);
        }
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id); p.put("family_id", fid); p.put("title", it.get("title")); p.put("by", by); p.put("kind", "rework");
        bus.publish("queue.started", fid, null, p);
        await(() -> { Map<String, Object> x = item(id); return x != null && "started".equals(x.get("status")); }, 20_000);
        log.info("queue: rework of {} started from '{}' ({})", fid, it.get("title"), id);
    }

    // ------------------------------------------------------------------ helpers
    private static boolean advisoryLock(Connection c, long waitMs) throws Exception {
        long until = System.currentTimeMillis() + waitMs;
        while (true) {
            try (Statement s = c.createStatement(); ResultSet r = s.executeQuery("select pg_try_advisory_lock(" + START_LOCK_KEY + ")")) {
                if (r.next() && r.getBoolean(1)) return true;
            }
            if (System.currentTimeMillis() >= until) return false;
            Thread.sleep(250);
        }
    }

    private static void advisoryUnlock(Connection c) {
        try (Statement s = c.createStatement()) {
            s.execute("select pg_advisory_unlock(" + START_LOCK_KEY + ")");
        } catch (Exception e) {
            log.warn("queue: advisory unlock failed: {}", e.toString());
        }
    }

    /** Events are projected asynchronously by the Kafka consumer; wait until the projection shows the change. */
    private static boolean await(BooleanSupplier cond, long ms) {
        long until = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < until) {
            try { if (cond.getAsBoolean()) return true; } catch (Exception ignored) { }
            try { Thread.sleep(100); } catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
        }
        try { return cond.getAsBoolean(); } catch (Exception e) { return false; }
    }

    private static boolean isUuid(String s) {
        try { UUID.fromString(s); return true; } catch (Exception e) { return false; }
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }

    private static String nullIfBlank(Object o) {
        return o == null || String.valueOf(o).isBlank() ? null : String.valueOf(o);
    }

    private static Integer intOrNull(Object o) {
        if (o == null) return null;
        if (o instanceof Number n) return n.intValue();
        try { return Integer.parseInt(String.valueOf(o).trim()); } catch (Exception e) { return null; }
    }
}
