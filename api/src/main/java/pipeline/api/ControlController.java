package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.client.WorkflowClient;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;
import pipeline.queue.QueueService;
import pipeline.settings.StageConfigService;
import pipeline.workflow.TaskFamilyWorkflow;

import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.security.MessageDigest;
import java.time.OffsetDateTime;
import java.util.*;

/**
 * Wave 1 controls: per-kind hold release, the human instruction gate, author fields, notifications, stage settings,
 * and the token-protected internal dry-run API. Everything is behind AuthFilter (like all of /api).
 */
@RestController
@RequestMapping("/api")
public class ControlController {
    static final List<String> HOLD_KINDS = List.of("user", "error", "budget", "qc", "instruction", "usage_limit", "design_rethink");
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final WorkflowClient temporal;
    private final ObjectMapper om;
    private final FamilyService families;
    private final QueueService queue;
    private final StageConfigService stages;
    private final Path dataDir;
    private final ApiController apiController;

    public ControlController(JdbcTemplate jdbc, EventBus bus, WorkflowClient temporal, ObjectMapper om, FamilyService families,
                             QueueService queue, StageConfigService stages, ApiController apiController,
                             @Value("${pipeline.data-dir}") String dataDir) {
        this.apiController = apiController;
        this.jdbc = jdbc;
        this.bus = bus;
        this.temporal = temporal;
        this.om = om;
        this.families = families;
        this.queue = queue;
        this.stages = stages;
        this.dataDir = Path.of(dataDir);
    }

    private TaskFamilyWorkflow wf(String id) {
        return temporal.newWorkflowStub(TaskFamilyWorkflow.class, "family-" + id);
    }

    private boolean exists(String id) {
        return jdbc.queryForObject("select count(*) from families where id=?", Integer.class, id) > 0;
    }

    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> currentHolds(String id) {
        try {
            Object h = wf(id).state().get("holds");
            if (h instanceof List<?> l) {
                List<Map<String, Object>> out = new ArrayList<>();
                for (Object o : l) if (o instanceof Map<?, ?> m) out.add((Map<String, Object>) m);
                return out;
            }
        } catch (Exception ignored) { }
        try {
            String s = jdbc.queryForObject("select holds::text from families where id=?", String.class, id);
            return om.readValue(s, List.class);
        } catch (Exception e) {
            return new ArrayList<>();
        }
    }

    private static ResponseEntity<?> err(int status, String msg) {
        return ResponseEntity.status(status).body(Map.of("error", msg));
    }

    // ------------------------------------------------------------------ holds
    /** Releases one hold kind of one family. 409 when that hold is not present. */
    @PostMapping("/families/{id}/release")
    public ResponseEntity<?> release(@PathVariable String id, @RequestBody Map<String, Object> body) {
        String kind = String.valueOf(body.get("hold"));
        if (!HOLD_KINDS.contains(kind)) return err(400, "hold must be one of " + HOLD_KINDS);
        if (!exists(id)) return err(404, "no family " + id);
        List<Map<String, Object>> holds = currentHolds(id);
        boolean present = holds.stream().anyMatch(h -> kind.equals(String.valueOf(h.get("kind"))));
        if (!present) return ResponseEntity.status(409).body(Map.of("error", "family " + id + " has no " + kind + " hold", "holds", holds));
        if (kind.equals("instruction"))
            return ResponseEntity.status(409).body(Map.of("error", "the instruction hold is released by submitting the text (PUT /api/families/" + id + "/instruction)", "holds", holds));
        bus.publish("command.received", id, null, Map.of("kind", "release", "hold", kind));
        try {
            wf(id).release(kind);
        } catch (Exception e) {
            return err(409, "workflow not running: " + e.getMessage());
        }
        List<Map<String, Object>> left = new ArrayList<>(holds.stream().filter(h -> !kind.equals(String.valueOf(h.get("kind")))).toList());
        return ResponseEntity.ok(Map.of("holds", left));
    }

    // ------------------------------------------------------------------ instruction gate (K1)
    private Map<String, Object> latestInstruction(String id) {
        return jdbc.queryForList("select * from instructions where family_id=? order by version desc limit 1", id).stream().findFirst().orElse(null);
    }

    private String readSpec(String id) {
        try { return Files.readString(dataDir.resolve("tasks").resolve(id).resolve("spec.md")); } catch (Exception e) { return ""; }
    }

    @GetMapping("/families/{id}/instruction")
    public ResponseEntity<?> instruction(@PathVariable String id) {
        if (!exists(id)) return err(404, "no family " + id);
        Map<String, Object> r = latestInstruction(id);
        Map<String, Object> out = new LinkedHashMap<>();
        if (r == null) {
            Integer v = jdbc.queryForObject("select max(version) from versions where family_id=?", Integer.class, id);
            out.put("version", v == null ? 0 : v);
            out.put("status", "not_needed");
            out.put("text", null); out.put("prefill", null); out.put("sha256", null); out.put("submitted_at", null);
            out.put("spec_md", readSpec(id)); out.put("requirements_md", "");
            out.put("origin", null); out.put("draft_run_id", null); out.put("origin_note", null);
            out.put("instruction_ai_drafted", false); out.put("drafter", null);
            return ResponseEntity.ok(out);
        }
        out.put("version", r.get("version"));
        out.put("status", r.get("status"));
        out.put("text", r.get("text"));
        out.put("prefill", r.get("prefill"));
        out.put("sha256", r.get("sha256"));
        out.put("submitted_at", r.get("submitted_at") == null ? null : r.get("submitted_at").toString());
        out.put("spec_md", r.get("spec_md") != null ? r.get("spec_md") : readSpec(id));
        out.put("requirements_md", r.get("facts_md") == null ? "" : r.get("facts_md"));
        // who wrote the stored text: human, or ai_draft (an AI pre-screen draft that the human must rewrite before Micro1)
        out.put("origin", "submitted".equals(r.get("status")) ? (r.get("origin") == null ? "human" : r.get("origin")) : null);
        out.put("draft_run_id", r.get("draft_run_id"));
        out.put("origin_note", r.get("origin_note"));
        out.put("instruction_ai_drafted", aiDrafted(id));
        out.put("drafter", drafterState(id, ((Number) r.get("version")).intValue()));
        return ResponseEntity.ok(out);
    }

    /** True when any version's stored instruction is an AI draft. */
    public boolean aiDrafted(String id) {
        Integer n = jdbc.queryForObject("select count(*) from instructions where family_id=? and origin='ai_draft'", Integer.class, id);
        return n != null && n > 0;
    }

    /** The latest drafter event for this version: {state drafting|drafted|failed, ts, run_id, reason, gaps, attempt}, or null. */
    private Map<String, Object> drafterState(String id, int v) {
        List<Map<String, Object>> ev = jdbc.queryForList("""
                select type, ts, payload::text as p from events where family_id=? and version=?
                  and type in ('instruction.drafting', 'instruction.drafted', 'instruction.draft_failed') order by ts desc limit 1""", id, v);
        if (ev.isEmpty()) return null;
        Map<String, Object> e = ev.get(0);
        Map<String, Object> p;
        try { p = om.readValue(String.valueOf(e.get("p")), Map.class); } catch (Exception x) { p = Map.of(); }
        Map<String, Object> d = new LinkedHashMap<>();
        String t = String.valueOf(e.get("type"));
        d.put("state", t.equals("instruction.drafting") ? "drafting" : t.equals("instruction.drafted") ? "drafted" : "failed");
        d.put("ts", e.get("ts") == null ? null : e.get("ts").toString());
        for (String k : List.of("run_id", "reason", "gaps", "attempt", "engine", "model", "words", "superseded")) d.put(k, p.get(k));
        return d;
    }

    /** Saves the human text write-once as the version's instruction.md, records its sha256 and releases the instruction hold. */
    @PutMapping("/families/{id}/instruction")
    public synchronized ResponseEntity<?> submitInstruction(@PathVariable String id, @RequestBody Map<String, Object> body) throws Exception {
        if (!exists(id)) return err(404, "no family " + id);
        Object t = body.get("text");
        String text = t == null ? "" : String.valueOf(t);
        if (text.isBlank()) return err(400, "text must not be empty");
        if (text.length() > 200_000) return err(400, "text is too long (max 200000 characters)");
        Map<String, Object> r = latestInstruction(id);
        String origin = body.get("origin") == null ? "human" : String.valueOf(body.get("origin"));
        if (!List.of("human", "ai_draft").contains(origin)) return err(400, "origin must be human or ai_draft");
        String runId = body.get("run_id") == null ? null : String.valueOf(body.get("run_id"));
        if (runId != null && !runId.matches("[A-Za-z0-9._~-]{1,300}")) return err(400, "run_id is not an agent run id");
        if (r == null || !"waiting".equals(r.get("status"))) return err(409, "no instruction is waiting for family " + id);
        int v = ((Number) r.get("version")).intValue();
        // the drafter names the version it drafted for, so a draft never lands on a later gate
        if (body.get("version") != null && Ctl.intOrNull(body.get("version")) != null && Ctl.intOrNull(body.get("version")) != v)
            return err(409, "the waiting instruction is for v" + v + ", not v" + body.get("version"));
        // a gate the workflow abandoned (use_version moved on to another version) no longer takes a text
        try {
            Map<String, Object> live = wf(id).state();
            String fst = jdbc.queryForObject("select coalesce(status,'') from families where id=?", String.class, id);
            if (live != null && !Set.of("final", "failed", "dropped", "rejected").contains(fst) && live.get("version") instanceof Number lv
                    && lv.intValue() != v)
                return err(409, "the workflow is on v" + lv.intValue() + "; the v" + v + " instruction gate was abandoned");
        } catch (Exception ignored) { }
        if (!text.endsWith("\n")) text = text + "\n";
        byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
        String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        Path dst = dataDir.resolve("store").resolve("instructions").resolve(id).resolve("v" + v).resolve("instruction.md");
        Files.createDirectories(dst.getParent());
        try {
            Files.write(dst, bytes, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
        } catch (FileAlreadyExistsException e) {
            return err(409, "the instruction for v" + v + " was already submitted (write-once)");
        }
        try { Files.setPosixFilePermissions(dst, PosixFilePermissions.fromString("r--r--r--")); } catch (Exception ignored) { }
        String now = OffsetDateTime.now().toString();
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("version", v); p.put("sha256", sha); p.put("path", dst.toString()); p.put("text", text); p.put("bytes", bytes.length);
        p.put("origin", origin);
        if (runId != null) p.put("run_id", runId);
        p.put("author", origin.equals("ai_draft") ? "AI draft for pre-screen (instruction drafter)" : "human (dashboard)");
        bus.publish("instruction.submitted", id, v, p);
        try {
            wf(id).instructionSubmitted(v, sha);
        } catch (Exception e) {
            return err(409, "stored, but the workflow is not running: " + e.getMessage());
        }
        return ResponseEntity.ok(Map.of("version", v, "sha256", sha, "submitted_at", now, "origin", origin));
    }

    // ------------------------------------------------------------------ author (G30)
    @PutMapping("/families/{id}/author")
    public ResponseEntity<?> author(@PathVariable String id, @RequestBody Map<String, Object> body) {
        if (!exists(id)) return err(404, "no family " + id);
        Map<String, Object> cur;
        try {
            cur = om.readValue(jdbc.queryForObject("select author::text from families where id=?", String.class, id), Map.class);
        } catch (Exception e) {
            cur = new LinkedHashMap<>();
        }
        Map<String, Object> a = new LinkedHashMap<>();
        for (String k : List.of("name", "email", "task_id")) {
            Object v = body.containsKey(k) ? body.get(k) : cur.get(k);
            String s = v == null ? "" : String.valueOf(v).trim();
            if (s.length() > 200) return err(400, k + " is too long");
            a.put(k, s);
        }
        String email = String.valueOf(a.get("email"));
        if (!email.isEmpty() && !email.matches("[^@\\s]+@[^@\\s]+\\.[^@\\s]+")) return err(400, "email is not an email address");
        String tid = String.valueOf(a.get("task_id"));
        if (!tid.isEmpty() && !tid.matches("[0-9]{1,12}")) return err(400, "task_id must be the numeric id from the Realm URL");
        bus.publish("family.author", id, null, a);
        return ResponseEntity.ok(a);
    }

    // ------------------------------------------------------------------ notifications (G50)
    @GetMapping("/notifications")
    public List<Map<String, Object>> notifications(@RequestParam(required = false) String unread, @RequestParam(defaultValue = "50") int limit) {
        boolean u = unread != null && (unread.equals("1") || unread.equalsIgnoreCase("true"));
        return jdbc.queryForList("select id::text as id, ts, level, kind, family_id, text, read from notifications"
                + (u ? " where not read" : "") + " order by ts desc limit ?", Math.max(1, Math.min(limit, 1000)));
    }

    @PostMapping("/notifications/{nid}/read")
    public ResponseEntity<?> read(@PathVariable String nid) {
        try { UUID.fromString(nid); } catch (Exception e) { return err(400, "bad id"); }
        bus.publish("notification.read", null, null, Map.of("ids", List.of(nid)));
        return ResponseEntity.ok(Map.of("ok", true));
    }

    @PostMapping("/notifications/read-all")
    public Map<String, Object> readAll() {
        bus.publish("notification.read", null, null, Map.of("all", true));
        return Map.of("ok", true);
    }

    // ------------------------------------------------------------------ stage settings
    @GetMapping("/settings/stages")
    public Map<String, Object> stageSettings() {
        return stages.effective();
    }

    @PutMapping("/settings/stages")
    public ResponseEntity<?> saveStages(@RequestBody Map<String, Object> body) throws Exception {
        try {
            return ResponseEntity.ok(stages.save(body));
        } catch (StageConfigService.Invalid e) {
            return err(400, e.getMessage());
        }
    }

    // ------------------------------------------------------------------ internal dry run (token-protected, never the normal UI)
    private boolean dryrunAllowed(HttpServletRequest req) {
        if (!families.dryrunEnabled()) return false;
        String given = req.getHeader("X-Dryrun-Token");
        try {
            String token = Files.readString(dataDir.resolve("dryrun").resolve("token")).trim();
            return given != null && token.length() >= 32 && MessageDigest.isEqual(token.getBytes(), given.trim().getBytes());
        } catch (Exception e) {
            return false;
        }
    }

    @PostMapping("/internal/dryrun/families")
    public ResponseEntity<?> dryrunFamily(HttpServletRequest req, @RequestBody Map<String, Object> body) throws Exception {
        if (!dryrunAllowed(req)) return err(403, "dry run is disabled or the token is wrong");
        String scenario = String.valueOf(body.getOrDefault("scenario", "happy"));
        Map<String, Object> extra = new LinkedHashMap<>();
        Map<String, Object> dr = new LinkedHashMap<>();
        dr.put("scenario", scenario);
        dr.put("script", body.get("script") instanceof Map<?, ?> m ? m : Map.of());
        extra.put("dryrun", dr);
        extra.put("timeouts", body.get("timeouts") instanceof Map<?, ?> t ? t : Map.of("heartbeat_s", 60, "retry_initial_s", 5));
        if (body.get("hardening_rounds") != null) extra.put("hardening_rounds", body.get("hardening_rounds"));
        if (body.get("hardening_mode") != null) extra.put("hardening_mode", body.get("hardening_mode"));
        for (String k : List.of("max_build_repairs", "oracle_runs")) if (body.get(k) != null) extra.put(k, body.get(k));
        // the dry-run overrides replace the snapshot values (putIfAbsent in create would keep the real ones)
        FamilyService.Created c = families.create("dryrun " + scenario, "Software", "Dry-run toy approach: sum the integers in input.json.",
                String.valueOf(body.getOrDefault("target_tier", "HARD")), List.of(), "CC0-1.0 (pipeline-authored fixture)",
                "DRY RUN: mock engines, no model spend", null, extra);
        return ResponseEntity.ok(Map.of("id", c.id(), "paused", c.paused()));
    }

    @PostMapping("/internal/dryrun/queue")
    public ResponseEntity<?> dryrunQueue(HttpServletRequest req, @RequestBody Map<String, Object> body) {
        if (!dryrunAllowed(req)) return err(403, "dry run is disabled or the token is wrong");
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("title", "dryrun " + body.getOrDefault("title", "queue item"));
        b.put("domain", "Software");
        b.put("target_tier", "HARD");
        b.put("brief", "Dry-run toy approach: sum the integers in input.json.");
        b.put("notes", body.getOrDefault("notes", "DRY RUN item"));
        b.put("licence", "CC0-1.0 (pipeline-authored fixture)");
        b.put("source", "dryrun");
        b.put("licence_confirmed", Boolean.TRUE.equals(body.get("licence_confirmed")));
        if (body.get("resume_from") != null) b.put("resume_from", body.get("resume_from"));
        b.put("_dryrun", true);
        try {
            return ResponseEntity.ok(queue.add(b));
        } catch (pipeline.queue.QueueService.QueueException e) {
            return err(e.status, e.getMessage());
        }
    }

    /** Dry-run drill: the global pause/resume signal path, sent only to dry-run families. The real global_paused setting is
     *  never written, so the scheduler can never start a real item during the drill. */
    @PostMapping("/internal/dryrun/global/{action}")
    public ResponseEntity<?> dryrunGlobal(HttpServletRequest req, @PathVariable String action) {
        if (!dryrunAllowed(req)) return err(403, "dry run is disabled or the token is wrong");
        if (!action.equals("pause") && !action.equals("resume")) return err(400, "action must be pause or resume");
        boolean pause = action.equals("pause");
        return ResponseEntity.ok(Map.of("scoped_to", "dryrun families", "global_paused_signal", pause, "signalled", apiController.signalGlobal(pause, true)));
    }

    @PostMapping("/internal/dryrun/tag")
    public ResponseEntity<?> dryrunTag(HttpServletRequest req, @RequestBody Map<String, Object> body) {
        if (!dryrunAllowed(req)) return err(403, "dry run is disabled or the token is wrong");
        int n = 0;
        for (String id : jdbc.queryForList("select id from families where id like 'dryrun-%'", String.class)) {
            bus.publish("family.tagged", id, null, Map.of("tags", List.of("dryrun")));
            n++;
        }
        return ResponseEntity.ok(Map.of("tagged", n));
    }
}
