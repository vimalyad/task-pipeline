package pipeline.api;

import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowOptions;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.TemporalConfig;
import pipeline.events.EventBus;
import pipeline.workflow.SweBuildWorkflow;

import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * swe_multimodal builds. POST /api/swe/build {pr} starts a SweBuildWorkflow that drives the Python SweBuild
 * activity from a PR to the media human hold; POST /api/swe/resume {task_dir} re-runs QC with the captured media
 * and advances the holds. GET /api/swe/runs lists recent swe builds from the generic events table. The workflow
 * and activity emit swe.build.* themselves; this controller only emits swe.requested and starts the workflow.
 */
@RestController
@RequestMapping("/api/swe")
public class SweController {
    private final WorkflowClient temporal;
    private final EventBus bus;
    private final JdbcTemplate jdbc;

    public SweController(WorkflowClient temporal, EventBus bus, JdbcTemplate jdbc) {
        this.temporal = temporal;
        this.bus = bus;
        this.jdbc = jdbc;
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
        Map<String, Object> input = new LinkedHashMap<>();
        input.put("pr", pr);
        input.put("request_id", requestId);
        input.put("resume", resume);
        if (body.get("task_dir") != null) input.put("task_dir", body.get("task_dir"));

        String wid = "swe-" + requestId + "-" + System.currentTimeMillis();
        SweBuildWorkflow wf = temporal.newWorkflowStub(SweBuildWorkflow.class, WorkflowOptions.newBuilder()
                .setTaskQueue(TemporalConfig.JAVA_QUEUE).setWorkflowId(wid)
                .setWorkflowExecutionTimeout(Duration.ofHours(4)).build());
        WorkflowClient.start(wf::run, input);

        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("workflow_id", wid); ev.put("pr", pr); ev.put("request_id", requestId);
        ev.put("resume", resume); ev.put("actor", Ctl.actor(req));
        bus.publish("swe.requested", null, null, ev);

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true); out.put("workflow_id", wid); out.put("request_id", requestId);
        return ResponseEntity.accepted().body(out);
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
}
