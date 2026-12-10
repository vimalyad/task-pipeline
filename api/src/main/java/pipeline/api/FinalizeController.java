package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.api.common.v1.WorkflowExecution;
import io.temporal.api.enums.v1.WorkflowExecutionStatus;
import io.temporal.api.workflow.v1.WorkflowExecutionInfo;
import io.temporal.api.workflowservice.v1.DescribeWorkflowExecutionRequest;
import io.temporal.api.workflowservice.v1.ListWorkflowExecutionsRequest;
import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowExecutionAlreadyStarted;
import io.temporal.client.WorkflowOptions;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.TemporalConfig;
import pipeline.events.EventBus;
import pipeline.workflow.FinalizePackageWorkflow;

import java.time.Duration;
import java.util.*;

/**
 * POST /api/families/{id}/finalize-package {version?, force?, skip_qc?} (accept bug fix 2, 2026-12-01): for a FINAL family,
 * run the chosen version's final QC, build its clean package and run the advisory clean-package oracle, with no ladder re-run.
 * A separate workflow (FinalizePackageWorkflow, id finalize-<family>-v<N>-<ms>), so the finished family workflow is untouched.
 * 409 unless the family is final (or failed with a best version), when the version already has a package (unless force), or
 * while a finalize run for it is in flight. Event finalize.requested (actor).
 */
@RestController
@RequestMapping("/api")
public class FinalizeController {
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final WorkflowClient temporal;
    private final ObjectMapper om;
    /** (family#version) -> workflow id of the last run this API started; checked with a strongly consistent describe. */
    private final Map<String, String> lastStarted = new HashMap<>();

    public FinalizeController(JdbcTemplate jdbc, EventBus bus, WorkflowClient temporal, ObjectMapper om) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.temporal = temporal;
        this.om = om;
    }

    @PostMapping("/families/{id}/finalize-package")
    @SuppressWarnings("unchecked")
    public synchronized ResponseEntity<?> finalizePackage(@PathVariable String id, @RequestBody(required = false) Map<String, Object> body,
                                                          HttpServletRequest req) throws Exception {
        Map<String, Object> b = body == null ? Map.of() : body;
        List<Map<String, Object>> fr = jdbc.queryForList("select status, best_version, legacy, dryrun, approach::text as approach from families where id=?", id);
        if (fr.isEmpty()) throw new Ctl.Http(404, "no family " + id);
        Map<String, Object> f = fr.get(0);
        if (Boolean.TRUE.equals(f.get("legacy")) || id.startsWith("legacy-")) throw new Ctl.Http(409, "family " + id + " is imported (legacy)");
        String st = Ctl.str(f.get("status"));
        if (!Set.of("final", "failed").contains(st)) throw new Ctl.Http(409, "family " + id + " is " + st + "; finalize_package is for finished families");
        Integer v = b.get("version") == null ? Ctl.intOrNull(f.get("best_version")) : Ctl.intOrNull(b.get("version"));
        if (v == null || v <= 0) throw new Ctl.Http(409, "family " + id + " has no best version; give a version");
        if (jdbc.queryForObject("select count(*) from versions where family_id=? and version=? and validated", Integer.class, id, v) == 0)
            throw new Ctl.Http(409, "v" + v + " of " + id + " does not exist or never passed validation");
        boolean force = Boolean.TRUE.equals(b.get("force"));
        if (!force && jdbc.queryForObject("select count(*) from packages where family_id=? and version=?", Integer.class, id, v) > 0)
            throw new Ctl.Http(409, "v" + v + " already has a clean package; pass force=true to rebuild it");
        Map<String, Object> approach = Ctl.jsonMap(om, f.get("approach"));
        Map<String, Object> ctx = new LinkedHashMap<>();
        if (approach.get("stages") instanceof Map<?, ?> s) ctx.put("stages", s);
        boolean dry = Boolean.TRUE.equals(f.get("dryrun")) && approach.get("dryrun") instanceof Map<?, ?>;
        if (dry) ctx.put("dryrun", approach.get("dryrun"));
        Map<String, Object> qc = approach.get("qc") instanceof Map<?, ?> q ? (Map<String, Object>) q : Map.of();
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("family_id", id); in.put("version", v); in.put("ctx", ctx); in.put("actor", Ctl.actor(req));
        in.put("oracle_runs", approach.getOrDefault("oracle_runs", 3));
        in.put("qc_timeout_min", qc.getOrDefault("timeout_min", 45));
        in.put("skip_qc", Boolean.TRUE.equals(b.get("skip_qc")) || Boolean.FALSE.equals(qc.get("enabled")));
        // one run per (family, version) at a time: the running-workflow check uses a stable prefix
        String prefix = "finalize-" + id + "-v" + v + "-";
        Integer running = jdbc.queryForObject("""
                select count(*) from events where family_id=? and version=? and type='finalize.started'
                and ts > now() - interval '10 hours' and not exists (select 1 from events e2 where e2.family_id=events.family_id
                  and e2.version=events.version and e2.type in ('finalize.finished','finalize.failed') and e2.ts > events.ts)""", Integer.class, id, v);
        if (running != null && running > 0) throw new Ctl.Http(409, "a finalize_package run for v" + v + " is already in progress");
        // finalize.started is emitted by the workflow and projected asynchronously (Kafka), so a second request right after
        // the first can miss it (dry run finalize_package, 2026-11-30): also ask Temporal itself.
        String key = id + "#" + v;
        String inFlight = runningFinalize(lastStarted.get(key), prefix);
        if (inFlight != null) throw new Ctl.Http(409, "a finalize_package run for v" + v + " is already in progress (" + inFlight + ")");
        String wid = prefix + System.currentTimeMillis();
        FinalizePackageWorkflow wf = temporal.newWorkflowStub(FinalizePackageWorkflow.class, WorkflowOptions.newBuilder()
                .setTaskQueue(TemporalConfig.JAVA_QUEUE).setWorkflowId(wid).setWorkflowExecutionTimeout(Duration.ofHours(12)).build());
        try {
            WorkflowClient.start(wf::run, in);
        } catch (WorkflowExecutionAlreadyStarted e) {
            throw new Ctl.Http(409, "a finalize_package run for v" + v + " is already in progress");
        }
        lastStarted.put(key, wid);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("workflow_id", wid); ev.put("actor", Ctl.actor(req)); ev.put("force", force); ev.put("skip_qc", in.get("skip_qc"));
        bus.publish("finalize.requested", id, v, ev);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("accepted", true); out.put("workflow_id", wid); out.put("version", v);
        out.put("applies", "final QC review, clean package and the advisory clean-package oracle; no ladder runs");
        return ResponseEntity.status(202).body(out);
    }

    /** The id of a running FinalizePackageWorkflow for this (family, version), or null. */
    private String runningFinalize(String remembered, String prefix) {
        String ns = temporal.getOptions().getNamespace();
        var stub = temporal.getWorkflowServiceStubs().blockingStub();
        if (remembered != null) {
            try {
                var res = stub.describeWorkflowExecution(DescribeWorkflowExecutionRequest.newBuilder().setNamespace(ns)
                        .setExecution(WorkflowExecution.newBuilder().setWorkflowId(remembered).build()).build());
                if (res.getWorkflowExecutionInfo().getStatus() == WorkflowExecutionStatus.WORKFLOW_EXECUTION_STATUS_RUNNING) return remembered;
            } catch (RuntimeException e) {
                // NOT_FOUND or a transient error: fall through to the visibility list
            }
        }
        try {
            var res = stub.listWorkflowExecutions(ListWorkflowExecutionsRequest.newBuilder().setNamespace(ns).setPageSize(200)
                    .setQuery("WorkflowType='FinalizePackageWorkflow' AND ExecutionStatus='Running'").build());
            for (WorkflowExecutionInfo i : res.getExecutionsList())
                if (i.getExecution().getWorkflowId().startsWith(prefix)) return i.getExecution().getWorkflowId();
        } catch (RuntimeException e) {
            // visibility unavailable: the events check above still applies
        }
        return null;
    }

    @ExceptionHandler(Ctl.Http.class)
    public ResponseEntity<?> failed(Ctl.Http e) {
        return Ctl.err(e);
    }
}
