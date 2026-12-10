package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;
import pipeline.queue.QueueService;
import pipeline.settings.StageConfigService;
import pipeline.workflow.TaskFamilyWorkflowImpl;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.OffsetDateTime;
import java.util.*;
import java.util.concurrent.TimeUnit;

/**
 * Micro1 (Realm) submission lifecycle per family: submissions (attempts), Realm results, review points, outcome, a parse
 * helper for pasted Realm text (a suggestion only, nothing saved) and the rework queue item. Every change is an event
 * (micro1.submitted, micro1.results, micro1.point, micro1.outcome, micro1.rework_queued), projected into
 * micro1_submissions and micro1_review_points.
 *
 * Human-only text: run_verdicts[].rationale and point replies are stored exactly as given; nothing here generates,
 * rewrites or suggests them (the parse helper always leaves rationale empty).
 */
@RestController
@RequestMapping("/api")
public class Micro1Controller {
    private static final Logger log = LoggerFactory.getLogger(Micro1Controller.class);
    static final List<String> MODELS = List.of("luna", "haiku", "sol", "opus");
    static final List<String> VERDICTS = List.of("TRUE_PASS", "FALSE_PASS", "TRUE_FAIL", "FALSE_FAIL");
    static final List<String> SOURCES = List.of("reviewer", "qc_prompt", "qc_realism", "qc_scope");
    static final List<String> POINT_STATUS = List.of("open", "addressed", "replied");
    static final List<String> OUTCOMES = List.of("under_review", "rework_requested", "accepted", "rejected");
    static final Set<String> RESULT_KEYS = Set.of("oracle", "runs", "run_verdicts", "qc", "notes");
    static final Map<String, Set<String>> QC_FIELDS = Map.of(
            "prompt_quality", Set.of("verdict", "findings"),
            "realism", Set.of("tier", "findings", "override_reason", "verdict"),
            "scope", Set.of("verdict", "findings"));

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final ObjectMapper om;
    private final FamilyService families;
    private final QueueService queue;
    private final StageConfigService stages;
    private final Path dataDir;

    public Micro1Controller(JdbcTemplate jdbc, EventBus bus, ObjectMapper om, FamilyService families, QueueService queue,
                            StageConfigService stages, @Value("${pipeline.data-dir}") String dataDir) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.om = om;
        this.families = families;
        this.queue = queue;
        this.stages = stages;
        this.dataDir = Path.of(dataDir);
    }

    @ExceptionHandler(Ctl.Http.class)
    public ResponseEntity<?> failed(Ctl.Http e) {
        return Ctl.err(e);
    }

    private Map<String, Object> family(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("""
                select id, name, domain, status, stage, tier, best_version, legacy, dryrun, approach::text as approach,
                  tier_override::text as tier_override, author::text as author from families where id=?""", id);
        if (r.isEmpty()) throw new Ctl.Http(404, "no family " + id);
        return r.get(0);
    }

    private List<Map<String, Object>> submissions(String id) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> r : jdbc.queryForList("""
                select attempt, realm_task_id, realm_url, version, package_path, package_sha256, submitted_at, outcome,
                  results::text as results, note, rework_queue_item_id::text as rework_queue_item_id, created_at, updated_at,
                  platform, coalesce(external_id, realm_task_id) as external_id
                from micro1_submissions where family_id=? order by attempt""", id)) {
            Map<String, Object> m = new LinkedHashMap<>(r);
            m.put("results", Ctl.jsonMap(om, r.get("results")));
            for (String k : List.of("submitted_at", "created_at", "updated_at"))
                if (r.get(k) instanceof java.sql.Timestamp ts) m.put(k, ts.toInstant().toString());
            out.add(m);
        }
        return out;
    }

    private Map<String, Object> submission(String id, int attempt) {
        return submissions(id).stream().filter(s -> Objects.equals(Ctl.intOrNull(s.get("attempt")), attempt)).findFirst()
                .orElseThrow(() -> new Ctl.Http(404, "family " + id + " has no submission attempt " + attempt));
    }

    private List<Map<String, Object>> points(String id) {
        return jdbc.queryForList("""
                select id::text as id, attempt, text, source, status, reply, ts, updated_at from micro1_review_points
                where family_id=? order by attempt, ts, id""", id);
    }

    private List<Map<String, Object>> packages(String id) {
        return jdbc.queryForList("select version, path, oracle_runs, oracle_passes, created_at from packages where family_id=? order by version", id);
    }

    // ------------------------------------------------------------------ status
    @GetMapping("/families/{id}/micro1")
    public Map<String, Object> status(@PathVariable String id) {
        Map<String, Object> fam = family(id);
        List<Map<String, Object>> subs = submissions(id);
        List<Map<String, Object>> pk = packages(id);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("family_id", id);
        Map<String, Object> latest = subs.isEmpty() ? null : subs.get(subs.size() - 1);
        Integer readyVersion = readyVersion(latest, pk);
        out.put("status", status(latest, pk, readyVersion));
        out.put("submissions", subs);
        out.put("points", points(id));
        out.put("prescreen_vs_realm", compare(fam, subs));
        // additions
        out.put("next_attempt", latest == null ? 1 : Ctl.intOrNull(latest.get("attempt")) + 1);
        out.put("ready_version", readyVersion);
        List<Map<String, Object>> pkl = new ArrayList<>();
        for (Map<String, Object> p : pk) {
            Map<String, Object> m = new LinkedHashMap<>(p);
            m.put("oracle_advisory", true);
            m.put("oracle_note", "advisory: verify with rv oracle on a Docker host");
            pkl.add(m);
        }
        out.put("packages", pkl);
        out.put("rework", reworkState(id));
        out.put("family_status", fam.get("status"));
        out.put("open_points", points(id).stream().filter(p -> "open".equals(p.get("status"))).count());
        // Pre-submit checklist. An AI pre-screen draft of instruction.md (instruction_mode ai_draft) blocks submission:
        // Micro1 requires the author to write the instruction, so it must be rewritten in rv first.
        List<Integer> aiVersions = jdbc.queryForList("select version from instructions where family_id=? and origin='ai_draft' order by version", Integer.class, id);
        boolean ai = !aiVersions.isEmpty();
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", "instruction_human_written");
        item.put("text", ai ? "Instruction is an AI draft — rewrite it yourself in rv before submitting"
                : "Instruction was written by a person");
        item.put("blocking", ai);
        item.put("done", !ai);
        item.put("versions", aiVersions);
        List<Map<String, Object>> checklist = new ArrayList<>(List.of(item));
        out.put("checklist", checklist);
        out.put("blocking", checklist.stream().filter(c -> Boolean.TRUE.equals(c.get("blocking")) && !Boolean.TRUE.equals(c.get("done")))
                .map(c -> c.get("text")).toList());
        out.put("instruction_ai_drafted", ai);
        return out;
    }

    /** A clean package newer than the latest submission (or any package when nothing was submitted). */
    private Integer readyVersion(Map<String, Object> latest, List<Map<String, Object>> pk) {
        Integer best = null;
        for (Map<String, Object> p : pk) {
            int v = Ctl.intOrNull(p.get("version"));
            boolean newer;
            if (latest == null) newer = true;
            else if (latest.get("version") != null) newer = v > Ctl.intOrNull(latest.get("version"));
            else {
                Object c = p.get("created_at"), s = latest.get("submitted_at");
                newer = c instanceof java.sql.Timestamp ct && s != null && java.time.Instant.parse(String.valueOf(s)).isBefore(ct.toInstant());
            }
            if (newer && (best == null || v > best)) best = v;
        }
        return best;
    }

    private static String status(Map<String, Object> latest, List<Map<String, Object>> pk, Integer readyVersion) {
        if (latest == null) return pk.isEmpty() ? "not_submitted" : "ready";
        Object o = latest.get("outcome");
        if (o == null) return "submitted";
        String oc = String.valueOf(o);
        if (oc.equals("rework_requested") && readyVersion != null) return "ready";
        return oc;
    }

    private Map<String, Object> reworkState(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("""
                select id::text as queue_item_id, status, position, created_at, started_at, version, rework::text as rework
                from approach_queue where kind='rework' and family_id=? order by created_at desc limit 1""", id);
        if (r.isEmpty()) return null;
        Map<String, Object> m = new LinkedHashMap<>(r.get(0));
        m.put("rework", Ctl.jsonMap(om, r.get(0).get("rework")));
        return m;
    }

    /** Our pre-screen ladder (versions.counts of the submitted version) against Realm's runs, per model, and the tiers. */
    @SuppressWarnings("unchecked")
    private Map<String, Object> compare(Map<String, Object> fam, List<Map<String, Object>> subs) {
        Map<String, Object> out = new LinkedHashMap<>();
        Map<String, Object> sub = null;
        for (int i = subs.size() - 1; i >= 0; i--) {
            Map<String, Object> r = (Map<String, Object>) subs.get(i).get("results");
            if (r != null && r.get("runs") instanceof Map<?, ?> m && !m.isEmpty()) { sub = subs.get(i); break; }
        }
        if (sub == null && !subs.isEmpty()) sub = subs.get(subs.size() - 1);
        Integer v = sub == null ? null : Ctl.intOrNull(sub.get("version"));
        Integer cv = v != null ? v : Ctl.intOrNull(fam.get("best_version"));
        out.put("attempt", sub == null ? null : sub.get("attempt"));
        out.put("version", v);
        out.put("compared_version", cv);
        Map<String, Object> ours = new LinkedHashMap<>();
        if (cv != null) {
            List<String> c = jdbc.queryForList("select counts::text from versions where family_id=? and version=?", String.class, fam.get("id"), cv);
            Object cj = c.isEmpty() ? null : Ctl.jsonValue(om, c.get(0));
            if (cj instanceof Map<?, ?> m) ours = (Map<String, Object>) m;
        }
        Map<String, Object> realmRuns = sub != null && ((Map<String, Object>) sub.get("results")).get("runs") instanceof Map<?, ?> rm
                ? (Map<String, Object>) rm : Map.of();
        Map<String, Object> models = new LinkedHashMap<>();
        boolean any = false;
        Map<String, Object> ourRuns = new LinkedHashMap<>(), realm = new LinkedHashMap<>();
        for (String m : MODELS) {
            Map<String, Object> o = ours.get(m) instanceof Map<?, ?> om2 ? (Map<String, Object>) om2 : null;
            Map<String, Object> r = realmRuns.get(m) instanceof Map<?, ?> rm2 ? (Map<String, Object>) rm2 : null;
            Map<String, Object> e = new LinkedHashMap<>();
            Map<String, Object> os = o == null ? null : new LinkedHashMap<>(Map.of("passes", num(o.get("passes")), "total",
                    num(o.get("attempts")) > 0 ? num(o.get("attempts")) : num(o.get("passes")) + num(o.get("fails")) + num(o.get("blocked"))));
            if (o != null && Boolean.TRUE.equals(o.get("early_stopped"))) os.put("early_stopped", true);
            Map<String, Object> rs = r == null ? null : Map.of("passes", num(r.get("passes")), "total", num(r.get("total")));
            e.put("ours", os);
            e.put("realm", rs);
            boolean mm = os != null && rs != null && (!Objects.equals(os.get("passes"), rs.get("passes")) || !Objects.equals(os.get("total"), rs.get("total")));
            e.put("mismatch", mm);
            any |= mm;
            models.put(m, e);
            if (os != null) ourRuns.put(m, Map.of("passes", os.get("passes"), "attempts", os.get("total")));
            if (rs != null) realm.put(m, Map.of("passes", rs.get("passes"), "attempts", rs.get("total")));
        }
        String ourTier = ours.get("tier") == null ? (cv == null ? null : String.valueOf(fam.get("tier"))) : String.valueOf(ours.get("tier"));
        String realmTier = realm.isEmpty() ? null : TaskFamilyWorkflowImpl.computeTier(realm);
        if (!realm.isEmpty() && realmTier == null) realmTier = "INCOMPLETE";
        out.put("ours", Map.of("tier", ourTier == null ? "" : ourTier, "tier_override", Ctl.jsonMap(om, fam.get("tier_override"))));
        out.put("realm", Map.of("tier", realmTier == null ? "" : realmTier));
        out.put("models", models);
        boolean tm = ourTier != null && realmTier != null && !ourTier.equals(realmTier);
        out.put("tier_mismatch", tm);
        out.put("any_mismatch", any || tm);
        return out;
    }

    private static int num(Object o) {
        Integer i = Ctl.intOrNull(o instanceof Number n ? n.intValue() : o);
        return i == null ? 0 : i;
    }

    // ------------------------------------------------------------------ submissions
    @PostMapping("/families/{id}/micro1/submissions")
    public synchronized ResponseEntity<?> addSubmission(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) throws Exception {
        Map<String, Object> fam = family(id);
        String tid = Ctl.str(body.get("realm_task_id")).trim();
        if (!tid.matches("[0-9]{1,12}")) throw new Ctl.Http(400, "realm_task_id must be the numeric id from the Realm task URL");
        String url = Ctl.str(body.get("realm_url")).trim();
        if (!url.isEmpty() && !url.matches("https://[^\\s]{1,500}")) throw new Ctl.Http(400, "realm_url must be an https URL");
        Integer v = body.get("version") == null ? null : Ctl.intOrNull(body.get("version"));
        if (body.get("version") != null && v == null) throw new Ctl.Http(400, "version must be an integer (or null for a package from outside the pipeline)");
        String pkgPath = null, sha = null;
        String note = Ctl.str(body.get("note"));
        if (v != null) {
            if (jdbc.queryForObject("select count(*) from versions where family_id=? and version=?", Integer.class, id, v) == 0
                    && !Files.isDirectory(dataDir.resolve("tasks").resolve(id).resolve("v" + v)))
                throw new Ctl.Http(400, "family " + id + " has no version " + v);
            List<String> p = jdbc.queryForList("select path from packages where family_id=? and version=?", String.class, id, v);
            if (!p.isEmpty() && Files.isDirectory(Path.of(p.get(0)))) {
                pkgPath = p.get(0);
                sha = Ctl.treeDigest(Path.of(pkgPath));
            }
        }
        if (body.get("package_path") != null && !Ctl.str(body.get("package_path")).isBlank()) {
            // a package from outside the pipeline (e.g. a legacy submission): only under the task archives or data/packages
            Path pp = Path.of(Ctl.str(body.get("package_path")).trim()).toAbsolutePath().normalize();
            if (!(pp.startsWith(Path.of("/home/coder/evals/tasks")) || pp.startsWith(dataDir.resolve("packages")) || pp.startsWith(Path.of("/home/coder/runs/tasks"))))
                throw new Ctl.Http(400, "package_path must be under ~/evals/tasks, ~/runs/tasks or data/packages");
            if (!Files.isDirectory(pp)) throw new Ctl.Http(400, "package_path does not exist: " + pp);
            if (pkgPath != null && !pkgPath.equals(pp.toString())) throw new Ctl.Http(400, "give version or package_path, not both");
            pkgPath = pp.toString();
            sha = Ctl.treeDigest(pp);
        }
        String submittedAt = null;
        if (body.get("submitted_at") != null && !Ctl.str(body.get("submitted_at")).isBlank()) {
            try { submittedAt = OffsetDateTime.parse(Ctl.str(body.get("submitted_at")).trim()).toString(); }
            catch (Exception e) { throw new Ctl.Http(400, "submitted_at must be an ISO-8601 time with offset, e.g. 2026-11-28T10:00:00Z"); }
        }
        Integer max = jdbc.queryForObject("select max(attempt) from micro1_submissions where family_id=?", Integer.class, id);
        int attempt = (max == null ? 0 : max) + 1;
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("attempt", attempt); p.put("realm_task_id", tid); p.put("realm_url", url.isEmpty() ? null : url); p.put("version", v);
        p.put("package_path", pkgPath); p.put("package_sha256", sha); p.put("submitted_at", submittedAt);
        p.put("note", note.isBlank() ? (v != null && pkgPath == null ? "no clean package recorded for v" + v : null) : note);
        p.put("results", Map.of());
        p.put("actor", Ctl.actor(req));
        bus.publish("micro1.submitted", id, v, p);
        Ctl.await(() -> jdbc.queryForObject("select count(*) from micro1_submissions where family_id=? and attempt=?", Integer.class, id, attempt) > 0, 10_000);
        // the Realm task number is also the package's task_id (author fields): fill it when it is still empty
        Map<String, Object> author = Ctl.jsonMap(om, fam.get("author"));
        if (Ctl.str(author.get("task_id")).isBlank()) {
            Map<String, Object> a = new LinkedHashMap<>(Map.of("name", Ctl.str(author.get("name")), "email", Ctl.str(author.get("email")), "task_id", tid));
            bus.publish("family.author", id, null, a);
        }
        return ResponseEntity.status(201).body(submission(id, attempt));
    }

    @PutMapping("/families/{id}/micro1/submissions/{attempt}/results")
    @SuppressWarnings("unchecked")
    public synchronized ResponseEntity<?> results(@PathVariable String id, @PathVariable int attempt, @RequestBody Map<String, Object> patch,
                                                  HttpServletRequest req) throws Exception {
        family(id);
        Map<String, Object> sub = submission(id, attempt);
        validateResults(patch);
        Map<String, Object> merged = mergeResults((Map<String, Object>) sub.get("results"), patch);
        String s = om.writeValueAsString(merged);
        if (s.length() > 500_000) throw new Ctl.Http(400, "results are too large");
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("attempt", attempt); p.put("patch", patch); p.put("results", merged); p.put("actor", Ctl.actor(req));
        bus.publish("micro1.results", id, Ctl.intOrNull(sub.get("version")), p);
        Ctl.await(() -> {
            try { return om.readTree(s).equals(om.readTree(jdbc.queryForObject("select results::text from micro1_submissions where family_id=? and attempt=?", String.class, id, attempt))); }
            catch (Exception e) { return false; }
        }, 10_000);
        return ResponseEntity.ok(submission(id, attempt));
    }

    @SuppressWarnings("unchecked")
    static void validateResults(Map<String, Object> r) {
        if (r == null) throw new Ctl.Http(400, "body must be a results object");
        for (String k : r.keySet()) if (!RESULT_KEYS.contains(k)) throw new Ctl.Http(400, "unknown results field '" + k + "' (allowed: " + new TreeSet<>(RESULT_KEYS) + ")");
        if (r.get("oracle") != null) {
            if (!(r.get("oracle") instanceof Map<?, ?> o)) throw new Ctl.Http(400, "oracle must be an object {passed, score?}");
            for (Object k : o.keySet()) if (!Set.of("passed", "score", "note").contains(String.valueOf(k))) throw new Ctl.Http(400, "oracle: unknown field '" + k + "'");
            if (o.get("passed") != null && !(o.get("passed") instanceof Boolean)) throw new Ctl.Http(400, "oracle.passed must be true or false");
            if (o.get("score") != null && !(o.get("score") instanceof Number)) throw new Ctl.Http(400, "oracle.score must be a number");
        }
        if (r.get("runs") != null) {
            if (!(r.get("runs") instanceof Map<?, ?> runs)) throw new Ctl.Http(400, "runs must be an object keyed by luna|haiku|sol|opus");
            for (var e : ((Map<String, Object>) runs).entrySet()) {
                if (!MODELS.contains(e.getKey())) throw new Ctl.Http(400, "runs: unknown model '" + e.getKey() + "' (allowed: " + MODELS + ")");
                if (e.getValue() == null) continue;
                if (!(e.getValue() instanceof Map<?, ?> m)) throw new Ctl.Http(400, "runs." + e.getKey() + " must be {passes, total}");
                Integer ps = Ctl.intOrNull(m.get("passes")), tt = Ctl.intOrNull(m.get("total"));
                if (ps == null || tt == null || ps < 0 || tt < 1 || ps > tt || tt > 100)
                    throw new Ctl.Http(400, "runs." + e.getKey() + " needs integers passes >= 0 and total >= passes (total 1-100)");
            }
        }
        if (r.get("run_verdicts") != null) {
            if (!(r.get("run_verdicts") instanceof List<?> l)) throw new Ctl.Http(400, "run_verdicts must be a list");
            if (l.size() > 64) throw new Ctl.Http(400, "at most 64 run verdicts");
            for (Object o : l) {
                if (!(o instanceof Map<?, ?> m)) throw new Ctl.Http(400, "each run verdict must be {model, run_ref, verdict, rationale}");
                for (Object k : m.keySet()) if (!Set.of("model", "run_ref", "verdict", "rationale").contains(String.valueOf(k)))
                    throw new Ctl.Http(400, "run_verdicts: unknown field '" + k + "'");
                if (!MODELS.contains(Ctl.str(m.get("model")))) throw new Ctl.Http(400, "run_verdicts[].model must be one of " + MODELS);
                String ref = Ctl.str(m.get("run_ref"));
                if (ref.isBlank() || ref.length() > 200) throw new Ctl.Http(400, "run_verdicts[].run_ref is required (the Realm run id or number)");
                if (m.get("verdict") != null && !VERDICTS.contains(Ctl.str(m.get("verdict"))))
                    throw new Ctl.Http(400, "run_verdicts[].verdict must be one of " + VERDICTS);
                if (m.get("rationale") != null && !(m.get("rationale") instanceof String)) throw new Ctl.Http(400, "run_verdicts[].rationale must be text");
                if (Ctl.str(m.get("rationale")).length() > 20_000) throw new Ctl.Http(400, "a rationale is at most 20000 characters");
            }
        }
        if (r.get("qc") != null) {
            if (!(r.get("qc") instanceof Map<?, ?> q)) throw new Ctl.Http(400, "qc must be an object {prompt_quality, realism, scope}");
            for (var e : ((Map<String, Object>) q).entrySet()) {
                Set<String> allowed = QC_FIELDS.get(e.getKey());
                if (allowed == null) throw new Ctl.Http(400, "qc: unknown area '" + e.getKey() + "' (allowed: prompt_quality, realism, scope)");
                if (e.getValue() == null) continue;
                if (!(e.getValue() instanceof Map<?, ?> a)) throw new Ctl.Http(400, "qc." + e.getKey() + " must be an object");
                for (Object k : a.keySet()) if (!allowed.contains(String.valueOf(k))) throw new Ctl.Http(400, "qc." + e.getKey() + ": unknown field '" + k + "'");
                if (a.get("findings") != null) {
                    if (!(a.get("findings") instanceof List<?> fl)) throw new Ctl.Http(400, "qc." + e.getKey() + ".findings must be a list of text");
                    for (Object f : fl) if (!(f instanceof String s) || s.length() > 10_000) throw new Ctl.Http(400, "qc." + e.getKey() + ".findings must be a list of text");
                }
                if (a.get("verdict") != null && (!(a.get("verdict") instanceof String vs) || vs.length() > 40))
                    throw new Ctl.Http(400, "qc." + e.getKey() + ".verdict must be a short label such as PASS or FAIL");
                if (a.get("tier") != null) {
                    Integer t = Ctl.intOrNull(a.get("tier"));
                    if (t == null || t < 1 || t > 5) throw new Ctl.Http(400, "qc.realism.tier must be an integer 1-5");
                }
                if (a.get("override_reason") != null && !(a.get("override_reason") instanceof String)) throw new Ctl.Http(400, "qc.realism.override_reason must be text");
            }
        }
        if (r.get("notes") != null && !(r.get("notes") instanceof String)) throw new Ctl.Http(400, "notes must be text");
    }

    /** Deep merge: objects merge, other values (lists included) replace, null deletes; run_verdicts merge by (model, run_ref). */
    @SuppressWarnings("unchecked")
    static Map<String, Object> mergeResults(Map<String, Object> cur, Map<String, Object> patch) {
        Map<String, Object> out = new LinkedHashMap<>(cur == null ? Map.of() : cur);
        for (var e : patch.entrySet()) {
            String k = e.getKey();
            Object v = e.getValue();
            if (v == null) { out.remove(k); continue; }
            if (k.equals("run_verdicts") && v instanceof List<?> l) {
                List<Map<String, Object>> list = new ArrayList<>();
                if (out.get(k) instanceof List<?> old) for (Object o : old) if (o instanceof Map<?, ?> m) list.add(new LinkedHashMap<>((Map<String, Object>) m));
                for (Object o : l) {
                    Map<String, Object> n = (Map<String, Object>) o;
                    Map<String, Object> hit = null;
                    for (Map<String, Object> x : list)
                        if (Objects.equals(x.get("model"), n.get("model")) && Objects.equals(Ctl.str(x.get("run_ref")), Ctl.str(n.get("run_ref")))) hit = x;
                    if (hit == null) {
                        hit = new LinkedHashMap<>(Map.of("model", n.get("model"), "run_ref", Ctl.str(n.get("run_ref"))));
                        hit.put("verdict", null);
                        hit.put("rationale", "");
                        list.add(hit);
                    }
                    if (n.containsKey("verdict")) hit.put("verdict", n.get("verdict"));
                    if (n.containsKey("rationale")) hit.put("rationale", n.get("rationale") == null ? "" : n.get("rationale"));   // exactly as given
                }
                out.put(k, list);
            } else if (v instanceof Map<?, ?> m && out.get(k) instanceof Map<?, ?> old) {
                out.put(k, mergeResults((Map<String, Object>) old, (Map<String, Object>) m));
            } else {
                out.put(k, v);
            }
        }
        return out;
    }

    // ------------------------------------------------------------------ review points
    @PostMapping("/families/{id}/micro1/points")
    public synchronized ResponseEntity<?> addPoint(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
        family(id);
        Integer attempt = Ctl.intOrNull(body.get("attempt"));
        if (attempt == null) throw new Ctl.Http(400, "attempt is required");
        submission(id, attempt);
        String text = Ctl.str(body.get("text"));
        if (text.isBlank()) throw new Ctl.Http(400, "text must not be empty");
        if (text.length() > 10_000) throw new Ctl.Http(400, "text is at most 10000 characters");
        String source = Ctl.str(body.get("source"));
        if (!SOURCES.contains(source)) throw new Ctl.Http(400, "source must be one of " + SOURCES);
        String pid = UUID.randomUUID().toString();
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("op", "add"); p.put("id", pid); p.put("attempt", attempt); p.put("text", text); p.put("source", source);
        p.put("status", "open"); p.put("reply", null); p.put("actor", Ctl.actor(req));
        bus.publish("micro1.point", id, null, p);
        Ctl.await(() -> point(id, pid) != null, 10_000);
        return ResponseEntity.status(201).body(point(id, pid));
    }

    private Map<String, Object> point(String id, String pid) {
        try { UUID.fromString(pid); } catch (Exception e) { throw new Ctl.Http(400, "bad point id"); }
        return jdbc.queryForList("select id::text as id, attempt, text, source, status, reply, ts, updated_at from micro1_review_points where family_id=? and id=?::uuid",
                id, pid).stream().findFirst().orElse(null);
    }

    @PutMapping("/families/{id}/micro1/points/{pid}")
    public synchronized ResponseEntity<?> updatePoint(@PathVariable String id, @PathVariable String pid, @RequestBody Map<String, Object> body,
                                                      HttpServletRequest req) {
        family(id);
        Map<String, Object> cur = point(id, pid);
        if (cur == null) throw new Ctl.Http(404, "no point " + pid + " on family " + id);
        String status = body.containsKey("status") ? Ctl.str(body.get("status")) : Ctl.str(cur.get("status"));
        if (!POINT_STATUS.contains(status)) throw new Ctl.Http(400, "status must be one of " + POINT_STATUS);
        Object reply = body.containsKey("reply") ? body.get("reply") : cur.get("reply");
        if (reply != null && !(reply instanceof String)) throw new Ctl.Http(400, "reply must be text");
        if (reply != null && ((String) reply).length() > 20_000) throw new Ctl.Http(400, "reply is at most 20000 characters");
        if (!body.containsKey("status") && !body.containsKey("reply")) throw new Ctl.Http(400, "give status and/or reply");
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("op", "update"); p.put("id", pid); p.put("attempt", cur.get("attempt")); p.put("text", cur.get("text")); p.put("source", cur.get("source"));
        p.put("status", status); p.put("reply", reply); p.put("actor", Ctl.actor(req));
        bus.publish("micro1.point", id, null, p);
        Ctl.await(() -> { Map<String, Object> x = point(id, pid); return x != null && status.equals(x.get("status")) && Objects.equals(reply, x.get("reply")); }, 10_000);
        return ResponseEntity.ok(point(id, pid));
    }

    // ------------------------------------------------------------------ outcome
    @PutMapping("/families/{id}/micro1/outcome")
    public synchronized ResponseEntity<?> outcome(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
        family(id);
        Integer attempt = Ctl.intOrNull(body.get("attempt"));
        if (attempt == null) throw new Ctl.Http(400, "attempt is required");
        submission(id, attempt);
        String oc = Ctl.str(body.get("outcome"));
        if (!OUTCOMES.contains(oc)) throw new Ctl.Http(400, "outcome must be one of " + OUTCOMES);
        bus.publish("micro1.outcome", id, null, new LinkedHashMap<>(Map.of("attempt", attempt, "outcome", oc, "actor", Ctl.actor(req))));
        Ctl.await(() -> oc.equals(submission(id, attempt).get("outcome")), 10_000);
        return ResponseEntity.ok(status(id));
    }

    // ------------------------------------------------------------------ parse (suggestion only)
    /**
     * Pasted Realm text (runs table, QC panel, reviewer thread) -> a structured SUGGESTION in the same shapes (runs, qc,
     * points, run_verdicts), saving nothing. The worker module pipeline_worker.realm_parse does the work: a small BetterRate
     * model ([stages.parse], default api gpt-5.4-mini, with a budget reservation) whose output is kept only where it quotes
     * the text; verdict labels only when they appear verbatim; rationale always empty. Dry-run families use rules only (mock).
     */
    @PostMapping("/families/{id}/micro1/parse")
    @SuppressWarnings("unchecked")
    public ResponseEntity<?> parse(@PathVariable String id, @RequestBody Map<String, Object> body) throws Exception {
        Map<String, Object> fam = family(id);
        String text = Ctl.str(body.get("text"));
        if (text.isBlank()) throw new Ctl.Http(400, "text must not be empty");
        if (text.length() > 100_000) throw new Ctl.Http(400, "text is at most 100000 characters");
        boolean mock = Boolean.TRUE.equals(fam.get("dryrun")) && id.startsWith("dryrun-");
        // the parse stage: global effective < the family's snapshot (if it has one) < per-family overrides
        Map<String, Object> cfg = new LinkedHashMap<>((Map<String, Object>) ((Map<String, Object>) stages.effective().get("stages")).get("parse"));
        Map<String, Object> approach = Ctl.jsonMap(om, fam.get("approach"));
        if (approach.get("stages") instanceof Map<?, ?> st && st.get("parse") instanceof Map<?, ?> ps) cfg.putAll((Map<String, Object>) ps);
        List<String> ov = jdbc.queryForList("select stage_overrides::text from families where id=?", String.class, id);
        Map<String, Object> ovm = ov.isEmpty() ? Map.of() : Ctl.jsonMap(om, ov.get(0));
        if (ovm.get("parse") instanceof Map<?, ?> po) cfg.putAll((Map<String, Object>) po);
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("family_id", id); in.put("text", text); in.put("mock", mock); in.put("stage", cfg);
        Map<String, Object> res = runWorker("pipeline_worker.realm_parse", in, 150);
        if (res.get("error") != null) {
            int st = "budget".equals(res.get("kind")) ? 409 : 502;
            return ResponseEntity.status(st).body(Map.of("error", res.get("error"), "saved", false));
        }
        res.put("saved", false);
        return ResponseEntity.ok(res);
    }

    /** Runs a worker module with JSON on stdin, JSON on stdout (the worker's code, venv and budget ledger). */
    @SuppressWarnings("unchecked")
    private Map<String, Object> runWorker(String module, Map<String, Object> in, int timeoutS) throws Exception {
        Path wd = Path.of("/home/coder/pipeline/worker");
        ProcessBuilder pb = new ProcessBuilder(wd.resolve(".venv/bin/python").toString(), "-m", module).directory(wd.toFile());
        pb.redirectError(ProcessBuilder.Redirect.appendTo(dataDir.resolve("logs").resolve("realm-parse.err").toFile()));
        Process pr = pb.start();
        try (var os = pr.getOutputStream()) {
            os.write(om.writeValueAsBytes(in));
        }
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        Thread reader = new Thread(() -> {
            try (InputStream is = pr.getInputStream()) { is.transferTo(buf); } catch (Exception ignored) { }
        }, "worker-stdout");
        reader.setDaemon(true);
        reader.start();
        if (!pr.waitFor(timeoutS, TimeUnit.SECONDS)) {
            pr.descendants().forEach(ProcessHandle::destroyForcibly);
            pr.destroyForcibly();
            return Map.of("error", module + " timed out after " + timeoutS + " s");
        }
        reader.join(5_000);
        String out = buf.toString(StandardCharsets.UTF_8).trim();
        String last = out.contains("\n") ? out.substring(out.lastIndexOf('\n') + 1) : out;
        try {
            return new LinkedHashMap<>(om.readValue(last, Map.class));
        } catch (Exception e) {
            log.warn("{} returned no JSON (rc {}): {}", module, pr.exitValue(), out.length() > 500 ? out.substring(out.length() - 500) : out);
            return Map.of("error", module + " failed (rc " + pr.exitValue() + "); see data/logs/realm-parse.err");
        }
    }

    // ------------------------------------------------------------------ rework
    /**
     * Queues a rework of the SAME family (kind rework, source rework:<family>:<attempt>), licence-confirmed by inheritance,
     * at {@code position} (default 1). Its brief lists every open review point and the QC findings as required fixes, plus
     * the notes. When the scheduler starts it, the family continues (no new family).
     */
    @PostMapping("/families/{id}/micro1/rework")
    @SuppressWarnings("unchecked")
    public synchronized ResponseEntity<?> rework(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) throws Exception {
        Map<String, Object> fam = family(id);
        if (Boolean.TRUE.equals(fam.get("legacy")) || id.startsWith("legacy-"))
            throw new Ctl.Http(409, "family " + id + " is imported (legacy): its versions live outside the pipeline, so a rework cannot continue it here");
        String fst = Ctl.str(fam.get("status"));
        if (!Set.of("final", "failed").contains(fst))
            throw new Ctl.Http(409, "family " + id + " is " + fst + "; a rework continues only a final (or failed) family");
        Integer attempt = Ctl.intOrNull(body.get("attempt"));
        if (attempt == null) throw new Ctl.Http(400, "attempt is required");
        Map<String, Object> sub = submission(id, attempt);
        if (jdbc.queryForObject("select count(*) from approach_queue where kind='rework' and family_id=? and status='queued'", Integer.class, id) > 0)
            throw new Ctl.Http(409, "a rework of " + id + " is already queued");
        Integer pos = body.get("position") == null ? 1 : Ctl.intOrNull(body.get("position"));
        if (pos == null || pos < 1) throw new Ctl.Http(400, "position must be an integer >= 1");
        String notes = Ctl.str(body.get("notes"));
        if (notes.length() > 20_000) throw new Ctl.Http(400, "notes are at most 20000 characters");
        int version = families.maxVersion(id);
        if (version <= 0) throw new Ctl.Http(409, "family " + id + " has no version to rework");

        List<Map<String, Object>> open = new ArrayList<>();
        for (Map<String, Object> p : points(id))
            if ("open".equals(p.get("status"))) open.add(new LinkedHashMap<>(Map.of("id", p.get("id"), "attempt", p.get("attempt"),
                    "source", p.get("source"), "text", p.get("text"))));
        List<Map<String, Object>> qcf = new ArrayList<>();
        Map<String, Object> results = (Map<String, Object>) sub.get("results");
        if (results.get("qc") instanceof Map<?, ?> qc) {
            for (String area : List.of("prompt_quality", "realism", "scope")) {
                if (!(((Map<String, Object>) qc).get(area) instanceof Map<?, ?> a)) continue;
                for (Object f : a.get("findings") instanceof List<?> l ? l : List.of()) {
                    String t = Ctl.str(f);
                    if (t.isBlank() || open.stream().anyMatch(p -> t.equals(p.get("text")))) continue;
                    qcf.add(new LinkedHashMap<>(Map.of("area", area, "text", t)));
                }
            }
        }
        if (open.isEmpty() && qcf.isEmpty() && notes.isBlank())
            throw new Ctl.Http(409, "nothing to rework: no open review point, no QC finding and no notes");

        StringBuilder brief = new StringBuilder();
        brief.append("Rework of task family ").append(id).append(" (").append(fam.get("name")).append(") after Micro1 review of attempt ")
                .append(attempt).append(" (Realm task ").append(sub.get("realm_task_id")).append(", submitted version ")
                .append(sub.get("version") == null ? "outside the pipeline" : "v" + sub.get("version")).append("). Continue from v")
                .append(version).append(". Every item below is a REQUIRED fix; address each one and say how in dev/CHANGES.md.\n");
        int n = 1;
        if (!open.isEmpty()) {
            brief.append("\nOpen review points:\n");
            for (Map<String, Object> p : open) brief.append(n++).append(". [").append(p.get("source")).append("] ").append(p.get("text")).append('\n');
        }
        if (!qcf.isEmpty()) {
            brief.append("\nRealm QC findings:\n");
            for (Map<String, Object> f : qcf) brief.append(n++).append(". [qc ").append(f.get("area")).append("] ").append(f.get("text")).append('\n');
        }
        if (!notes.isBlank()) brief.append("\nOperator notes:\n").append(notes).append('\n');
        brief.append("\nIf a point concerns the instruction, do not edit instruction.md: update dev/INSTRUCTION_FACTS.md and write the proposed change "
                + "to dev/INSTRUCTION_NOTES.md for the human, who edits the instruction at the gate.");

        Map<String, Object> approach = Ctl.jsonMap(om, fam.get("approach"));
        Map<String, Object> rw = new LinkedHashMap<>();
        rw.put("attempt", attempt); rw.put("realm_task_id", sub.get("realm_task_id")); rw.put("submitted_version", sub.get("version"));
        rw.put("version", version); rw.put("points", open); rw.put("qc_findings", qcf); rw.put("notes", notes);
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("title", "Rework: " + fam.get("name") + " (Micro1 attempt " + attempt + ")");
        b.put("domain", Ctl.str(fam.get("domain")).isBlank() ? "Software" : fam.get("domain"));
        b.put("target_tier", Ctl.str(approach.get("target_tier")).isBlank() ? "HARD" : approach.get("target_tier"));
        b.put("brief", brief.toString());
        b.put("notes", "REWORK of " + id + " for Micro1 attempt " + attempt + (notes.isBlank() ? "" : ": " + notes));
        b.put("licence", approach.get("licence"));
        b.put("source", "rework:" + id + ":" + attempt);
        b.put("dataset_urls", approach.get("dataset_urls") instanceof List<?> l ? l : List.of());
        Map<String, Object> internal = new LinkedHashMap<>();
        internal.put("kind", "rework"); internal.put("family_id", id); internal.put("version", version); internal.put("rework", rw);
        internal.put("licence_confirmed", true);   // inherited: the family already ran on this approach's licence
        internal.put("dryrun", Boolean.TRUE.equals(fam.get("dryrun")));
        internal.put("position", pos);
        Map<String, Object> item = queue.add(b, internal);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("attempt", attempt); ev.put("queue_item_id", item.get("id")); ev.put("position", item.get("position")); ev.put("version", version);
        ev.put("points", open.size()); ev.put("qc_findings", qcf.size()); ev.put("actor", Ctl.actor(req));
        bus.publish("micro1.rework_queued", id, version, ev);
        Ctl.await(() -> Objects.equals(String.valueOf(item.get("id")), Ctl.str(submission(id, attempt).get("rework_queue_item_id"))), 10_000);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("queue_item", queue.item(String.valueOf(item.get("id"))));
        out.put("micro1", status(id));
        return ResponseEntity.status(201).body(out);
    }
}
