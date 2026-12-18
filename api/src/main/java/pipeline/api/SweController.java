package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowOptions;
import jakarta.servlet.http.HttpServletRequest;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.TemporalConfig;
import pipeline.events.EventBus;
import pipeline.workflow.SweBuildWorkflow;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.function.UnaryOperator;

/**
 * swe_multimodal builds. POST /api/swe/build {pr} starts a SweBuildWorkflow that drives the Python SweBuild
 * activity from a PR to the media human hold; POST /api/swe/resume {task_dir} re-runs QC with the captured media
 * and advances the holds. GET /api/swe/runs lists recent swe builds from the generic events table. The workflow
 * and activity emit swe.build.* themselves; this controller only emits swe.requested and starts the workflow.
 *
 * Picks (worker module pipeline_worker.swe.picks, shared with `pipeline helix claim|build|release`): a new build first
 * picks the PR for {picked_by} (the name the person typed; else the actor), so a PR someone else picked gets 409 with
 * who and since when ({force: true} takes it over, logged). POST /api/swe/picks/release {ref, picked_by?, force?, note?}
 * drops a pick; GET /api/swe/picks lists the marks and the end of the append-only log, read from
 * data/helix/picks/{marks.json, picks.jsonl}. The API never writes those files itself.
 */
@RestController
@RequestMapping("/api/swe")
public class SweController {
    private static final Logger log = LoggerFactory.getLogger(SweController.class);
    private final WorkflowClient temporal;
    private final EventBus bus;
    private final JdbcTemplate jdbc;
    private final ObjectMapper om;
    private final Path picksDir;
    private final Path workerDir;
    /** The worker venv's python (a field so tests can use another venv with this checkout's worker code). */
    Path python;
    /** Runs one picks request (JSON in, JSON out); the worker module by default, a stand-in in tests. */
    UnaryOperator<Map<String, Object>> picksWorker = this::runPicksModule;

    public SweController(WorkflowClient temporal, EventBus bus, JdbcTemplate jdbc, ObjectMapper om,
                         @Value("${pipeline.data-dir}") String dataDir,
                         @Value("${pipeline.worker-dir:/home/coder/pipeline/worker}") String workerDir) {
        this.temporal = temporal;
        this.bus = bus;
        this.jdbc = jdbc;
        this.om = om;
        this.picksDir = Path.of(dataDir).resolve("helix").resolve("picks");
        this.workerDir = Path.of(workerDir);
        this.python = this.workerDir.resolve(".venv/bin/python");
    }

    @ExceptionHandler(Ctl.Http.class)
    ResponseEntity<?> http(Ctl.Http e) {
        return Ctl.err(e);
    }

    @PostMapping("/build")
    public ResponseEntity<?> build(@RequestBody Map<String, Object> body, HttpServletRequest req) {
        String pr = Ctl.str(body.get("pr")).trim();
        if (pr.isEmpty()) throw new Ctl.Http(400, "pr is required (owner/repo#num or a PR URL)");
        return start(pr, Ctl.str(body.get("request_id")), body, req, false);
    }

    @PostMapping("/resume")
    public ResponseEntity<?> resume(@RequestBody Map<String, Object> body, HttpServletRequest req) {
        String taskDir = Ctl.str(body.get("task_dir")).trim();
        if (taskDir.isEmpty()) throw new Ctl.Http(400, "task_dir is required to resume");
        return start(Ctl.str(body.get("pr")), Ctl.str(body.get("request_id")), body, req, true);
    }

    private ResponseEntity<?> start(String pr, String requestId, Map<String, Object> body,
                                    HttpServletRequest req, boolean resume) {
        if (requestId == null || requestId.isEmpty()) requestId = UUID.randomUUID().toString();
        String actor = Ctl.actor(req);
        String picker = picker(body, actor);
        boolean force = Boolean.TRUE.equals(body.get("force"));
        Map<String, Object> picked = null;
        if (!resume) {
            // Starting a build is picking the PR: refuse it here when someone else holds it, before any work starts.
            Map<String, Object> in = pickRequest("pick", pr, picker, "dashboard:swe-build", actor, req);
            in.put("force", force);
            in.put("context", Map.of("request_id", requestId));
            picked = picksWorker.apply(in);
            Object status = picked.get("status");
            if (status instanceof Number n && (n.intValue() == 409 || n.intValue() == 400)) {
                Map<String, Object> extra = new LinkedHashMap<>();
                if (picked.get("mark") != null) extra.put("mark", picked.get("mark"));
                throw new Ctl.Http(n.intValue(), Ctl.str(picked.get("error")), extra);
            }
        }
        Map<String, Object> input = new LinkedHashMap<>();
        input.put("pr", pr);
        input.put("request_id", requestId);
        input.put("resume", resume);
        if (body.get("task_dir") != null) input.put("task_dir", body.get("task_dir"));
        input.put("picked_by", picker);
        input.put("actor", actor);
        if (force) input.put("force_pick", true);

        String wid = "swe-" + requestId + "-" + System.currentTimeMillis();
        startWorkflow(wid, input);

        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("workflow_id", wid); ev.put("pr", pr); ev.put("request_id", requestId);
        ev.put("resume", resume); ev.put("actor", actor);
        if (!resume) ev.put("picked_by", picker);
        bus.publish("swe.requested", null, null, ev);

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true); out.put("workflow_id", wid); out.put("request_id", requestId);
        if (picked != null) {
            if (picked.get("error") != null) out.put("pick_warning", "the pick was not recorded: " + picked.get("error"));
            else { out.put("pick", picked.get("action")); out.put("picked_by", picker); }
        }
        return ResponseEntity.accepted().body(out);
    }

    /** Starts the SweBuildWorkflow (overridden in tests). */
    void startWorkflow(String wid, Map<String, Object> input) {
        SweBuildWorkflow wf = temporal.newWorkflowStub(SweBuildWorkflow.class, WorkflowOptions.newBuilder()
                .setTaskQueue(TemporalConfig.JAVA_QUEUE).setWorkflowId(wid)
                .setWorkflowExecutionTimeout(Duration.ofHours(4)).build());
        WorkflowClient.start(wf::run, input);
    }

    @GetMapping("/runs")
    public List<Map<String, Object>> runs(@RequestParam(defaultValue = "50") int limit) {
        int n = Math.max(1, Math.min(limit, 200));
        return jdbc.queryForList("""
                select family_id, type, ts, payload
                from events
                where type like 'swe.%'
                order by ts desc
                limit ?""", n);
    }

    // ------------------------------------------------------------------ picks
    /** {marks: [...] oldest first, log: the last {limit} log lines, newest last}. */
    @GetMapping("/picks")
    @SuppressWarnings("unchecked")
    public Map<String, Object> picks(@RequestParam(defaultValue = "50") int limit) throws Exception {
        List<Map<String, Object>> marks = new ArrayList<>();
        Path mp = picksDir.resolve("marks.json");
        if (Files.isRegularFile(mp)) {
            Map<String, Object> d = om.readValue(mp.toFile(), Map.class);
            if (d.get("marks") instanceof Map<?, ?> m)
                for (Object v : m.values()) if (v instanceof Map<?, ?> mv) marks.add((Map<String, Object>) mv);
        }
        marks.sort(Comparator.comparing((Map<String, Object> m) -> Ctl.str(m.get("picked_at"))).thenComparing(m -> Ctl.str(m.get("key"))));
        List<Map<String, Object>> entries = new ArrayList<>();
        Path lp = picksDir.resolve("picks.jsonl");
        int n = Math.max(0, Math.min(limit, 1000));
        if (n > 0 && Files.isRegularFile(lp)) {
            List<String> lines = Files.readAllLines(lp, StandardCharsets.UTF_8);
            for (String line : lines.subList(Math.max(0, lines.size() - n), lines.size())) {
                try { entries.add(om.readValue(line, Map.class)); } catch (Exception ignored) { }
            }
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("marks", marks);
        out.put("log", entries);
        return out;
    }

    @PostMapping("/picks/release")
    public ResponseEntity<?> release(@RequestBody Map<String, Object> body, HttpServletRequest req) {
        String ref = Ctl.str(body.get("ref")).trim();
        if (ref.isEmpty()) throw new Ctl.Http(400, "ref is required (the picked PR or idea)");
        String actor = Ctl.actor(req);
        Map<String, Object> in = pickRequest("release", ref, picker(body, actor), "dashboard:release", actor, req);
        in.put("force", Boolean.TRUE.equals(body.get("force")));
        in.put("note", Ctl.str(body.get("note")));
        Map<String, Object> res = picksWorker.apply(in);
        if (res.get("status") instanceof Number n) {
            Map<String, Object> extra = new LinkedHashMap<>();
            if (res.get("mark") != null) extra.put("mark", res.get("mark"));
            throw new Ctl.Http(n.intValue(), Ctl.str(res.get("error")), extra);
        }
        if (res.get("error") != null) throw new Ctl.Http(502, Ctl.str(res.get("error")));
        return ResponseEntity.ok(res);
    }

    /** The picker's name: what the person typed (dashboard login is shared), else the actor (mcp:<client> or the human). */
    static String picker(Map<String, Object> body, String actor) {
        String s = Ctl.str(body.get("picked_by")).replaceAll("\\s+", " ").strip();
        if (s.length() > 80) s = s.substring(0, 80);
        return s.isEmpty() ? actor : s;
    }

    /** One request for the picks module; identity carries names and ids only (never the session or a token). */
    private static Map<String, Object> pickRequest(String op, String ref, String picker, String source, String actor,
                                                   HttpServletRequest req) {
        Map<String, Object> identity = new LinkedHashMap<>();
        identity.put("actor", actor);
        String ip = req == null ? null : req.getHeader("Cf-Connecting-Ip");
        if (ip != null && ip.matches("[0-9A-Fa-f:.]{2,45}")) identity.put("client_ip", ip);
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("op", op); in.put("ref", ref); in.put("by", picker); in.put("source", source); in.put("identity", identity);
        return in;
    }

    /** python -m pipeline_worker.swe.picks with the request on stdin; one JSON line back ({error} on any failure). */
    @SuppressWarnings("unchecked")
    private Map<String, Object> runPicksModule(Map<String, Object> in) {
        try {
            ProcessBuilder pb = new ProcessBuilder(python.toString(), "-m", "pipeline_worker.swe.picks")
                    .directory(workerDir.toFile());
            // the module writes exactly where GET /api/swe/picks reads: <data-dir>/helix/picks
            pb.environment().put("PIPELINE_SWE_DATA", picksDir.getParent().toString());
            pb.redirectError(ProcessBuilder.Redirect.DISCARD);
            Process p = pb.start();
            try (var os = p.getOutputStream()) { os.write(om.writeValueAsBytes(in)); }
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            Thread reader = new Thread(() -> {
                try (InputStream is = p.getInputStream()) { is.transferTo(buf); } catch (Exception ignored) { }
            }, "picks-stdout");
            reader.setDaemon(true);
            reader.start();
            if (!p.waitFor(30, TimeUnit.SECONDS)) {
                p.destroyForcibly();
                return Map.of("error", "the picks module timed out");
            }
            reader.join(5_000);
            String out = buf.toString(StandardCharsets.UTF_8).trim();
            String last = out.contains("\n") ? out.substring(out.lastIndexOf('\n') + 1) : out;
            return new LinkedHashMap<>(om.readValue(last, Map.class));
        } catch (Exception e) {
            log.warn("picks module failed: {}", e.toString());
            return Map.of("error", "the picks module failed: " + e.getMessage());
        }
    }
}
