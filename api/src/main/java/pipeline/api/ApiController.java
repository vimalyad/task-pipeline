package pipeline.api;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.client.WorkflowClient;
import jakarta.servlet.http.Cookie;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;
import pipeline.queue.QueueService;
import pipeline.workflow.TaskFamilyWorkflow;

import java.nio.file.*;
import java.util.*;

@RestController
@RequestMapping("/api")
public class ApiController {
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final WorkflowClient temporal;
    private final AuthFilter auth;
    private final ObjectMapper om;
    private final Path dataDir;
    private final FamilyService familyService;
    private final QueueService queue;

    private final pipeline.ops.OpsService ops;

    public ApiController(JdbcTemplate jdbc, EventBus bus, WorkflowClient temporal, AuthFilter auth, ObjectMapper om,
                         FamilyService familyService, QueueService queue, @Value("${pipeline.data-dir}") String dataDir,
                         pipeline.ops.OpsService ops) {
        this.ops = ops;
        this.jdbc = jdbc;
        this.bus = bus;
        this.temporal = temporal;
        this.auth = auth;
        this.om = om;
        this.familyService = familyService;
        this.queue = queue;
        this.dataDir = Path.of(dataDir);
    }

    // ------------------------------------------------------------------ auth
    @PostMapping("/login")
    public ResponseEntity<?> login(@RequestBody Map<String, String> body, HttpServletResponse res) {
        if (!auth.checkCredentials(body.get("username"), body.get("password")))
            return ResponseEntity.status(401).body(Map.of("error", "wrong username or password"));
        Cookie c = new Cookie(AuthFilter.COOKIE, auth.issue());
        c.setHttpOnly(true);
        c.setSecure(true);
        c.setPath("/");
        c.setMaxAge(30 * 24 * 3600);
        c.setAttribute("SameSite", "Strict");
        res.addCookie(c);
        return ResponseEntity.ok(Map.of("ok", true));
    }

    // ------------------------------------------------------------------ overview
    @GetMapping("/meta")
    public Map<String, Object> meta() throws Exception {
        Map<String, Object> m = new LinkedHashMap<>();
        double spent = jdbc.queryForObject("select coalesce(sum(usd),0) from costs where billed", Double.class);
        double unbilled = jdbc.queryForObject("select coalesce(sum(usd),0) from costs where not billed", Double.class);
        m.put("spent_usd", spent);
        m.put("subscription_usd_equivalent", unbilled);
        m.put("cap_usd", tomlNumber("cap_usd", 500));
        m.put("warn_fraction", tomlNumber("warn_fraction", 0.8));
        m.put("pause_fraction", tomlNumber("pause_fraction", 0.95));
        m.put("family_cap_usd", tomlNumber("family_cap_usd", 60));
        m.put("global_paused", "true".equals(setting("global_paused")));
        m.put("max_active_families", queue.maxActive());
        // limitfb: Claude-limit flag (real scope) and the manual intake pause, for the banners
        m.put("intake_paused", ops.intakePaused());
        m.put("claude_limit", ops.claude("real"));
        Path tunnel = dataDir.resolve("tunnel_url.txt");
        m.put("tunnel_url", Files.exists(tunnel) ? Files.readString(tunnel).trim() : null);
        m.put("families", jdbc.queryForList("select status, count(*) n from families group by status"));
        m.put("tiers", jdbc.queryForList("select coalesce(tier,'-') tier, count(*) n from families where status='final' group by tier"));
        // Claude usage-limit waits still in force: the latest limit.wait per unfinished family with nothing after it.
        m.put("limit_waits", jdbc.queryForList("""
                select distinct on (e.family_id) e.family_id, e.ts, e.payload->>'until' as until, e.payload->>'reason' as reason
                from events e join families f on f.id = e.family_id
                where e.type = 'limit.wait' and e.ts > now() - interval '3 days'
                  and f.status not in ('final','failed','dropped')
                  and not exists (select 1 from events x where x.family_id = e.family_id and x.ts > e.ts
                                  and x.type in ('family.stage','family.final','run.finished','tier.decided','agent.finished','family.resumed'))
                order by e.family_id, e.ts desc"""));
        return m;
    }

    /** G05: global pause/resume touches only the global pause. Family holds (user, error, budget, qc, instruction,
     *  usage_limit) stay until each is released on its own (POST /api/families/{id}/release). */
    @PostMapping("/global/{action}")
    public ResponseEntity<?> global(@PathVariable String action) {
        if (!action.equals("pause") && !action.equals("resume")) return ResponseEntity.badRequest().body(Map.of("error", "action must be pause or resume"));
        boolean pause = action.equals("pause");
        bus.publish("settings.changed", null, null, Map.of("key", "global_paused", "value", String.valueOf(pause)));
        return ResponseEntity.ok(Map.of("global_paused", pause, "signalled", signalGlobal(pause, false)));
    }

    /** The signal half of global pause/resume (also used, scoped to dry-run families, by the internal dry-run drill). */
    public int signalGlobal(boolean pause, boolean dryrunOnly) {
        int n = 0;
        for (String id : jdbc.queryForList("select id from families where status not in ('final','failed','dropped') and not legacy"
                + (dryrunOnly ? " and dryrun" : ""), String.class)) {
            try {
                TaskFamilyWorkflow wf = temporal.newWorkflowStub(TaskFamilyWorkflow.class, "family-" + id);
                wf.setGlobalPaused(pause);
                n++;
            } catch (Exception ignored) { }
        }
        return n;
    }

    // ------------------------------------------------------------------ families
    @GetMapping("/families")
    public List<Map<String, Object>> families() {
        List<Map<String, Object>> rows = jdbc.queryForList("""
                select f.id, f.name, f.domain, f.status, f.stage, f.tier, f.best_version, f.paused, f.legacy, f.created_at, f.updated_at,
                  f.holds::text as holds, f.tags::text as tags, f.dryrun, f.author::text as author, f.tier_override::text as tier_override, f.profile_id, f.profile_sha256,
                  (select max(version) from versions v where v.family_id=f.id) as latest_version,
                  (select count(*) from findings x where x.family_id=f.id) as findings,
                  (select coalesce(sum(usd),0) from costs c where c.family_id=f.id and c.billed) as spent_usd,
                  (select q.recommendation from qc_reviews q where q.family_id=f.id order by q.ts desc limit 1) as qc_recommendation,
                  (select q.phase from qc_reviews q where q.family_id=f.id order by q.ts desc limit 1) as qc_phase,
                  (select max(e.ts) from events e where e.family_id=f.id) as last_event_at,
                  (select count(*) from events e where e.family_id=f.id and e.type='family.revision') as revisions,
                  p.pick_id, p.picked_by, p.picked_at,
                  exists(select 1 from instructions i where i.family_id=f.id and i.origin='ai_draft') as instruction_ai_drafted
                from families f left join completed_task_picks p on p.family_id=f.id order by f.legacy, f.updated_at desc nulls last""");
        for (Map<String, Object> r : rows) shapeFamily(r);
        return rows;
    }

    /** holds/tags/author as JSON; attention = any hold present (or an error status). */
    private void shapeFamily(Map<String, Object> r) {
        if (r == null) return;
        List<Object> holds = jsonList(r.get("holds"));
        r.put("holds", holds);
        r.put("tags", jsonList(r.get("tags")));
        if (r.containsKey("tier_override")) r.put("tier_override", jsonValue(r.get("tier_override")));
        Object a = jsonValue(r.get("author"));
        r.put("author", a instanceof Map<?, ?> ? a : Map.of("name", "", "email", "", "task_id", ""));
        boolean active = !Set.of("final", "failed", "dropped", "rejected").contains(String.valueOf(r.get("status")));
        r.put("attention", active && (!holds.isEmpty() || "error".equals(r.get("status"))));
    }

    private Object jsonValue(Object o) {
        if (o == null) return null;
        String s = o instanceof org.postgresql.util.PGobject pg ? pg.getValue() : String.valueOf(o);
        try { return om.readValue(s, Object.class); } catch (Exception e) { return null; }
    }

    @SuppressWarnings("unchecked")
    private List<Object> jsonList(Object o) {
        Object v = jsonValue(o);
        return v instanceof List<?> l ? (List<Object>) l : new ArrayList<>();
    }

    @GetMapping("/families/{id}")
    public Map<String, Object> family(@PathVariable String id) {
        Map<String, Object> out = new LinkedHashMap<>();
        Map<String, Object> fam = jdbc.queryForList("select f.*, p.pick_id, p.picked_by, p.picked_at from families f left join completed_task_picks p on p.family_id=f.id where f.id=?", id).stream().findFirst().orElse(null);
        out.put("family", fam);
        Map<String, Object> shaped = fam == null ? null : new LinkedHashMap<>(Map.of(
                "status", String.valueOf(fam.get("status")), "holds", fam.get("holds") == null ? "[]" : fam.get("holds"),
                "tags", fam.get("tags") == null ? "[]" : fam.get("tags"), "author", fam.get("author") == null ? "{}" : fam.get("author")));
        shapeFamily(shaped);
        if (shaped != null) {
            out.put("holds", shaped.get("holds"));
            out.put("attention", shaped.get("attention"));
            out.put("author", shaped.get("author"));
            out.put("tags", shaped.get("tags"));
            out.put("tier_override", jsonValue(fam.get("tier_override")));
            out.put("stage_overrides", jsonValue(fam.get("stage_overrides")));
            fam.put("tier_override", out.get("tier_override"));
            fam.put("stage_overrides", out.get("stage_overrides"));
            fam.put("holds", shaped.get("holds")); fam.put("attention", shaped.get("attention"));
            fam.put("author", shaped.get("author")); fam.put("tags", shaped.get("tags"));
        } else {
            out.put("holds", List.of()); out.put("attention", false); out.put("author", Map.of("name", "", "email", "", "task_id", ""));
        }
        List<Map<String, Object>> pk = new ArrayList<>();
        for (Map<String, Object> r : jdbc.queryForList("select version, path, oracle_runs, oracle_passes, stripped::text as stripped, created_at from packages where family_id=? order by version", id)) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("version", r.get("version")); m.put("path", r.get("path"));
            m.put("oracle", Map.of("runs", r.get("oracle_runs") == null ? 0 : r.get("oracle_runs"), "passes", r.get("oracle_passes") == null ? 0 : r.get("oracle_passes")));
            m.put("stripped", jsonList(r.get("stripped"))); m.put("created_at", r.get("created_at"));
            // K2/K3 (deferred): the clean-package oracle on Daytona hangs without the USER root shim, so it is advisory only
            m.put("oracle_advisory", true);
            m.put("oracle_note", "verify with rv oracle on a Docker host");
            pk.add(m);
        }
        out.put("packages", pk);
        out.put("instructions", jdbc.queryForList("select version, status, sha256, submitted_at, requested_at, case when status='submitted' then origin end as origin, draft_run_id from instructions where family_id=? order by version", id));
        // any version's instruction is an AI pre-screen draft: Micro1 needs the human to rewrite it before rv submit
        boolean aiDrafted = Boolean.TRUE.equals(jdbc.queryForObject("select exists(select 1 from instructions where family_id=? and origin='ai_draft')", Boolean.class, id));
        out.put("instruction_ai_drafted", aiDrafted);
        if (fam != null) fam.put("instruction_ai_drafted", aiDrafted);
        out.put("versions", jdbc.queryForList("select * from versions where family_id=? order by version", id));
        out.put("runs", jdbc.queryForList("select * from runs where family_id=? order by ts", id));
        // the reasoning effort each ladder stage ran at ({"v2": {"sol": "max"}}); "default" = the harness default (runs before
        // the ladder_effort setting have none recorded)
        Map<String, Map<String, Object>> eff = new TreeMap<>();
        for (Map<String, Object> r : jdbc.queryForList("""
                select version, payload->>'model' as model, payload->>'effort' as effort from events
                where family_id=? and type='run.finished' and payload->>'model' <> 'oracle' and payload->>'effort' is not null order by ts""", id))
            eff.computeIfAbsent("v" + r.get("version"), k -> new LinkedHashMap<>()).put(String.valueOf(r.get("model")), r.get("effort"));
        out.put("ladder_effort", eff);
        out.put("trials", jdbc.queryForList("select * from trials where family_id=? order by version, model, job, trial", id));
        out.put("findings", jdbc.queryForList("select * from findings where family_id=? order by ts desc limit 400", id));
        out.put("feedback", jdbc.queryForList("select * from feedback where family_id=? order by ts", id));
        out.put("costs", jdbc.queryForList("select provider, model, kind, sum(usd) usd, bool_or(billed) billed from costs where family_id=? group by 1,2,3 order by 4 desc", id));
        try {
            out.put("live", temporal.newWorkflowStub(TaskFamilyWorkflow.class, "family-" + id).state());
        } catch (Exception e) {
            out.put("live", null);
        }
        return out;
    }

    @GetMapping("/families/{id}/qc")
    public List<Map<String, Object>> qc(@PathVariable String id) {
        return jdbc.queryForList("select id, family_id, version, phase, recommendation, report, report_path, counts, ts from qc_reviews where family_id=? order by ts desc", id);
    }

    @PostMapping(value = "/families", consumes = "multipart/form-data")
    public Map<String, Object> createFamily(@RequestParam String name, @RequestParam String domain, @RequestParam String brief,
                                            @RequestParam(required = false, defaultValue = "HARD") String targetTier,
                                            @RequestParam(required = false, defaultValue = "") String datasetUrls,
                                            @RequestParam(required = false, defaultValue = "") String licence,
                                            @RequestParam(required = false, defaultValue = "") String notes,
                                            @RequestParam(required = false) List<MultipartFile> files) throws Exception {
        FamilyService.Created c = familyService.create(name, domain, brief, targetTier, Arrays.asList(datasetUrls.split("\\s+")),
                licence, notes, files, null);
        return Map.of("id", c.id(), "paused", c.paused());
    }

    @PostMapping("/families/{id}/command")
    public Map<String, Object> command(@PathVariable String id, @RequestBody Map<String, String> body) {
        String kind = body.getOrDefault("kind", "feedback");
        String text = body.getOrDefault("text", "");
        bus.publish("command.received", id, null, Map.of("kind", kind, "text", text));
        if (!text.isBlank()) bus.publish("feedback.received", id, null, Map.of("text", kind.equals("feedback") ? text : kind + ": " + text));
        TaskFamilyWorkflow wf = temporal.newWorkflowStub(TaskFamilyWorkflow.class, "family-" + id);
        try {
            switch (kind) {
                case "pause" -> wf.pause();      // sets the "user" hold
                case "resume" -> wf.resume();    // releases the "user" hold only
                case "feedback" -> wf.feedback(text);
                default -> wf.command(kind, text);
            }
        } catch (Exception e) {
            return Map.of("ok", false, "error", "workflow not running: " + e.getMessage());
        }
        return Map.of("ok", true);
    }

    // ------------------------------------------------------------------ findings, costs, events
    @GetMapping("/findings")
    public List<Map<String, Object>> findings(@RequestParam(required = false) String category, @RequestParam(required = false) String family,
                                              @RequestParam(defaultValue = "300") int limit) {
        StringBuilder q = new StringBuilder("select * from findings where 1=1");
        List<Object> args = new ArrayList<>();
        if (category != null && !category.isBlank()) { q.append(" and category=?"); args.add(category); }
        if (family != null && !family.isBlank()) { q.append(" and family_id=?"); args.add(family); }
        q.append(" order by ts desc limit ?"); args.add(Math.min(limit, 2000));
        return jdbc.queryForList(q.toString(), args.toArray());
    }

    @GetMapping("/costs")
    public Map<String, Object> costs() {
        return Map.of(
                "by_model", jdbc.queryForList("select provider, model, billed, sum(usd) usd, sum(tokens_in) tokens_in, sum(tokens_out) tokens_out, count(*) calls from costs group by 1,2,3 order by 4 desc"),
                "by_family", jdbc.queryForList("select family_id, sum(usd) filter (where billed) billed_usd, sum(usd) filter (where not billed) subscription_usd from costs group by 1 order by 2 desc nulls last"),
                "by_day", jdbc.queryForList("select date_trunc('day', ts) as day, sum(usd) filter (where billed) as billed_usd from costs group by 1 order by 1"));
    }

    @GetMapping("/events")
    public List<Map<String, Object>> events(@RequestParam(required = false) String family, @RequestParam(defaultValue = "200") int limit) {
        if (family != null && !family.isBlank())
            return jdbc.queryForList("select * from events where family_id=? order by ts desc limit ?", family, Math.min(limit, 5000));
        return jdbc.queryForList("select * from events order by ts desc limit ?", Math.min(limit, 5000));
    }

    @GetMapping(value = "/stream", produces = "text/event-stream")
    public SseEmitter stream() {
        SseEmitter e = bus.subscribe();
        // An initial comment flushes the response headers so clients see the stream as open before the first event.
        try { e.send(SseEmitter.event().comment("connected")); } catch (Exception ignored) { }
        return e;
    }

    // ------------------------------------------------------------------ artefact browser (read-only)
    private Path allowed(String p) {
        Path path = Path.of(p).toAbsolutePath().normalize();
        if (!(path.startsWith(dataDir) || path.startsWith(Path.of("/home/coder/runs")))) throw new IllegalArgumentException("path not allowed");
        return path;
    }

    @GetMapping("/dir")
    public List<Map<String, Object>> dir(@RequestParam String path) throws Exception {
        Path d = allowed(path);
        List<Map<String, Object>> out = new ArrayList<>();
        try (DirectoryStream<Path> s = Files.newDirectoryStream(d)) {
            for (Path p : s) out.add(Map.of("name", p.getFileName().toString(), "path", p.toString(), "dir", Files.isDirectory(p),
                    "size", Files.isDirectory(p) ? 0 : Files.size(p)));
        }
        out.sort(Comparator.comparing(m -> String.valueOf(m.get("name"))));
        return out;
    }

    @GetMapping(value = "/file", produces = "text/plain;charset=UTF-8")
    public String file(@RequestParam String path) throws Exception {
        Path f = allowed(path);
        long size = Files.size(f);
        long max = 1_500_000;
        try (var ch = Files.newByteChannel(f)) {
            if (size > max) ch.position(size - max);
            var buf = java.nio.ByteBuffer.allocate((int) Math.min(size, max));
            ch.read(buf);
            String s = new String(buf.array(), 0, buf.position(), java.nio.charset.StandardCharsets.UTF_8);
            return size > max ? "[showing last 1.5 MB of " + size + " bytes]\n" + s : s;
        }
    }

    // ------------------------------------------------------------------ helpers
    private String setting(String key) {
        return familyService.setting(key);
    }

    private double tomlNumber(String key, double dflt) {
        return familyService.tomlNumber(key, dflt);
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<?> bad(IllegalArgumentException e) {
        return ResponseEntity.badRequest().body(Map.of("error", e.getMessage()));
    }
}
