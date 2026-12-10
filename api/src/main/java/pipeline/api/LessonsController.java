package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.events.EventBus;
import pipeline.workflow.TaskFamilyWorkflowImpl;

import java.util.*;

/**
 * Lessons (lessons build, 2026-12-01). Behind the dashboard login like everything under /api.
 * The worker's extractor (pipeline_worker.lessons) PROPOSES lessons from review findings; only a human approves, edits or
 * rejects them here. Approved lessons go into the agents' prompts and the QC checklist.
 * <ul>
 *   <li>GET /api/lessons?status=proposed|approved|rejected|all&dryrun=1 -> {lessons, counts, taxonomy}</li>
 *   <li>GET /api/lessons/{id} -> the lesson with its repeats</li>
 *   <li>POST /api/lessons/{id}/approve {rule?, example?, taxonomy?, note?} (edit-and-approve; 409 unless proposed)</li>
 *   <li>PUT /api/lessons/{id} {rule?, example?, taxonomy?} (409 when rejected)</li>
 *   <li>POST /api/lessons/{id}/reject {reason?} (a proposed lesson, or retire an approved one; 409 when already rejected)</li>
 *   <li>GET /api/lessons/repeats?limit=50 -> repeated mistakes (a new finding matched an approved lesson)</li>
 *   <li>GET /api/lessons/calibration -> our tier against Micro1's tier per submitted task, with the over/under-rating rate</li>
 *   <li>GET /api/families/{id}/hard-candidates -> zero-pass versions kept as Hard candidates, with their analysis</li>
 * </ul>
 */
@RestController
@RequestMapping("/api")
public class LessonsController {
    static final List<String> TAXONOMY = List.of("realism", "data_licence", "instruction_clarity", "leakage", "verifier",
            "scope_fairness", "difficulty_calibration", "packaging", "other");
    static final Map<String, Integer> RANK = Map.of("NONE", 0, "NONE_ZERO_PASS", 0, "NONE_TOO_EASY", 0, "NONE_BLOCKED", 0,
            "EASY", 1, "MEDIUM", 2, "HARD", 3);
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final ObjectMapper om;

    public LessonsController(JdbcTemplate jdbc, EventBus bus, ObjectMapper om) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.om = om;
    }

    private static boolean flag(String v) {
        return v != null && (v.equals("1") || v.equalsIgnoreCase("true"));
    }

    private Map<String, Object> row(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("select * from lessons where id=?", id);
        if (r.isEmpty()) throw new Ctl.Http(404, "no lesson " + id);
        Map<String, Object> m = new LinkedHashMap<>(r.get(0));
        for (String k : List.of("sources", "history")) m.put(k, Ctl.jsonValue(om, m.get(k)));
        return m;
    }

    private List<Map<String, Object>> rows(String sql, Object... args) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> r : jdbc.queryForList(sql, args)) {
            Map<String, Object> m = new LinkedHashMap<>(r);
            for (String k : List.of("sources", "history", "results", "zero_pass_analysis", "counts"))
                if (m.containsKey(k)) m.put(k, Ctl.jsonValue(om, m.get(k)));
            out.add(m);
        }
        return out;
    }

    @GetMapping("/lessons")
    public Map<String, Object> list(@RequestParam(defaultValue = "all") String status, @RequestParam(required = false) String dryrun) {
        if (!List.of("all", "proposed", "approved", "rejected").contains(status))
            throw new Ctl.Http(400, "status must be all, proposed, approved or rejected");
        String dry = flag(dryrun) ? "" : " and not dryrun";
        List<Map<String, Object>> ls = rows("select * from lessons where (? = 'all' or status = ?)" + dry
                + " order by case status when 'proposed' then 0 when 'approved' then 1 else 2 end, repeat_count desc, created_at desc",
                status, status);
        Map<String, Object> counts = new LinkedHashMap<>();
        for (String s : List.of("proposed", "approved", "rejected"))
            counts.put(s, jdbc.queryForObject("select count(*) from lessons where status=?" + dry, Integer.class, s));
        counts.put("repeats", jdbc.queryForObject("select count(*) from lesson_repeats r join lessons l on l.id=r.lesson_id where true" + dry.replace("dryrun", "l.dryrun"), Integer.class));
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("lessons", ls);
        out.put("counts", counts);
        out.put("taxonomy", TAXONOMY);
        return out;
    }

    @GetMapping("/lessons/repeats")
    public Map<String, Object> repeats(@RequestParam(defaultValue = "50") int limit, @RequestParam(required = false) String dryrun) {
        String dry = flag(dryrun) ? "" : " where not l.dryrun";
        List<Map<String, Object>> r = rows("""
                select r.event_id, r.lesson_id, l.rule, l.taxonomy, r.family_id, f.name as family_name, r.version, r.source, r.phase,
                       r.evidence, r.link, r.ts
                from lesson_repeats r join lessons l on l.id = r.lesson_id left join families f on f.id = r.family_id""" + dry
                + " order by r.ts desc limit ?", Math.max(1, Math.min(500, limit)));
        return Map.of("repeats", r, "count", r.size());
    }

    @GetMapping("/lessons/calibration")
    @SuppressWarnings("unchecked")
    public Map<String, Object> calibration(@RequestParam(required = false) String dryrun) {
        String dry = flag(dryrun) ? "" : " where not coalesce(f.dryrun, false)";
        List<Map<String, Object>> subs = rows("""
                select s.family_id, f.name, s.attempt, s.version, s.outcome, s.realm_task_id, s.platform,
                       coalesce(s.external_id, s.realm_task_id) as external_id, s.results,
                       coalesce(v.tier, f.tier) as our_tier, f.tier_override::text as tier_override, v.counts
                from micro1_submissions s join families f on f.id = s.family_id
                left join versions v on v.family_id = s.family_id and v.version = s.version""" + dry
                + " order by s.family_id, s.attempt");
        List<Map<String, Object>> out = new ArrayList<>();
        int compared = 0, over = 0, under = 0, match = 0;
        for (Map<String, Object> s : subs) {
            Map<String, Object> res = s.get("results") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
            Map<String, Object> runs = res.get("runs") instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : new LinkedHashMap<>();
            String realm = runs.isEmpty() ? null : TaskFamilyWorkflowImpl.computeTier(runs);
            String ours = s.get("our_tier") == null ? null : String.valueOf(s.get("our_tier"));
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("family_id", s.get("family_id")); o.put("name", s.get("name")); o.put("attempt", s.get("attempt"));
            o.put("version", s.get("version")); o.put("realm_task_id", s.get("realm_task_id")); o.put("outcome", s.get("outcome"));
            o.put("platform", s.get("platform")); o.put("external_id", s.get("external_id"));
            o.put("our_tier", ours); o.put("realm_tier", realm); o.put("realm_runs", runs);
            Object rq = res.get("qc");
            if (rq instanceof Map<?, ?> q && q.get("realism") instanceof Map<?, ?> r) o.put("realm_realism_tier", r.get("tier"));
            String cmp = "incomplete";
            if (ours != null && realm != null && RANK.containsKey(ours) && RANK.containsKey(realm)) {
                compared++;
                int d = RANK.get(ours) - RANK.get(realm);
                cmp = d > 0 ? "over" : d < 0 ? "under" : "match";
                if (d > 0) over++; else if (d < 0) under++; else match++;
            }
            o.put("comparison", cmp);
            out.add(o);
        }
        Map<String, Object> sum = new LinkedHashMap<>();
        sum.put("submissions", subs.size()); sum.put("compared", compared); sum.put("over", over); sum.put("under", under);
        sum.put("match", match);
        sum.put("over_rate", compared == 0 ? null : Math.round(1000.0 * over / compared) / 1000.0);
        sum.put("under_rate", compared == 0 ? null : Math.round(1000.0 * under / compared) / 1000.0);
        return Map.of("rows", out, "summary", sum,
                "note", "over = our pre-screen tier is higher than Micro1's (we over-rated); Micro1's tier is computed from its runs with the same rules");
    }

    @GetMapping("/lessons/{id}")
    public Map<String, Object> one(@PathVariable String id) {
        Map<String, Object> l = row(id);
        l.put("repeats", rows("select * from lesson_repeats where lesson_id=? order by ts desc limit 100", id));
        return l;
    }

    private Map<String, Object> edits(Map<String, Object> body) {
        Map<String, Object> p = new LinkedHashMap<>();
        if (body == null) return p;
        String rule = Ctl.str(body.get("rule")).trim();
        String ex = body.containsKey("example") ? Ctl.str(body.get("example")).trim() : null;
        String tax = Ctl.str(body.get("taxonomy")).trim();
        if (body.containsKey("rule")) {
            if (rule.isEmpty()) throw new Ctl.Http(400, "rule must not be empty");
            if (rule.length() > 600) throw new Ctl.Http(400, "rule is at most 600 characters");
            p.put("rule", rule);
        }
        if (ex != null) {
            if (ex.length() > 1000) throw new Ctl.Http(400, "example is at most 1000 characters");
            p.put("example", ex);
        }
        if (!tax.isEmpty()) {
            if (!TAXONOMY.contains(tax)) throw new Ctl.Http(400, "taxonomy must be one of " + TAXONOMY);
            p.put("taxonomy", tax);
        }
        return p;
    }

    @PostMapping("/lessons/{id}/approve")
    public ResponseEntity<?> approve(@PathVariable String id, @RequestBody(required = false) Map<String, Object> body, HttpServletRequest req) {
        Map<String, Object> l = row(id);
        if (!"proposed".equals(l.get("status"))) throw new Ctl.Http(409, "lesson " + id + " is " + l.get("status") + ", not proposed");
        Map<String, Object> p = edits(body);
        p.put("id", id);
        p.put("actor", Ctl.actor(req));
        String note = body == null ? "" : Ctl.str(body.get("note")).trim();
        if (!note.isEmpty()) p.put("note", note.length() > 2000 ? note.substring(0, 2000) : note);
        bus.publish("lesson.approved", null, null, p);
        Ctl.await(() -> "approved".equals(row(id).get("status")), 10_000);
        return ResponseEntity.ok(row(id));
    }

    @PutMapping("/lessons/{id}")
    public ResponseEntity<?> edit(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
        Map<String, Object> l = row(id);
        if ("rejected".equals(l.get("status"))) throw new Ctl.Http(409, "lesson " + id + " is rejected; it cannot be edited");
        Map<String, Object> p = edits(body);
        if (p.isEmpty()) throw new Ctl.Http(400, "nothing to change: give rule, example or taxonomy");
        p.put("id", id);
        p.put("actor", Ctl.actor(req));
        p.put("old", Map.of("rule", Ctl.str(l.get("rule")), "example", Ctl.str(l.get("example")), "taxonomy", Ctl.str(l.get("taxonomy"))));
        bus.publish("lesson.edited", null, null, p);
        Object want = p.getOrDefault("rule", l.get("rule"));
        Ctl.await(() -> Objects.equals(Ctl.str(row(id).get("rule")), Ctl.str(want)), 10_000);
        return ResponseEntity.ok(row(id));
    }

    @PostMapping("/lessons/{id}/reject")
    public ResponseEntity<?> reject(@PathVariable String id, @RequestBody(required = false) Map<String, Object> body, HttpServletRequest req) {
        Map<String, Object> l = row(id);
        if ("rejected".equals(l.get("status"))) throw new Ctl.Http(409, "lesson " + id + " is already rejected");
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id);
        p.put("actor", Ctl.actor(req));
        p.put("was", l.get("status"));
        String reason = body == null ? "" : Ctl.str(body.get("reason")).trim();
        if (!reason.isEmpty()) p.put("reason", reason.length() > 2000 ? reason.substring(0, 2000) : reason);
        bus.publish("lesson.rejected", null, null, p);
        Ctl.await(() -> "rejected".equals(row(id).get("status")), 10_000);
        return ResponseEntity.ok(row(id));
    }

    @GetMapping("/families/{id}/hard-candidates")
    public Map<String, Object> hardCandidates(@PathVariable String id) {
        List<Map<String, Object>> r = rows("""
                select version, tier, counts, hard_candidate, zero_pass_analysis, path from versions
                where family_id=? and (hard_candidate or tier='NONE_ZERO_PASS') order by version""", id);
        return Map.of("family_id", id, "versions", r);
    }

    @ExceptionHandler(Ctl.Http.class)
    public ResponseEntity<?> failed(Ctl.Http e) {
        return Ctl.err(e);
    }
}
