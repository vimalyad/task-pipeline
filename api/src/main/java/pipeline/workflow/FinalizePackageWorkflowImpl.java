package pipeline.workflow;

import io.temporal.activity.ActivityOptions;
import io.temporal.common.RetryOptions;
import io.temporal.workflow.ActivityStub;
import io.temporal.workflow.Workflow;
import org.slf4j.Logger;

import java.time.Duration;
import java.util.*;

/**
 * finalize_package (lessons build, 2026-12-01): for an already-final family, the chosen version's final QC review (recorded,
 * never blocking), its clean package (shims stripped) and the advisory clean-package oracle on Daytona. No ladder runs, the
 * family workflow is not touched. Same Python activities as TaskFamilyWorkflowImpl.finish(): QcReview phase "final",
 * PackageClean, RunStage oracle label "clean" (one round, no replacement rounds). Events: finalize.started, qc.completed
 * (worker), package.prepared (worker), package.created, finalize.finished | finalize.failed.
 */
public class FinalizePackageWorkflowImpl implements FinalizePackageWorkflow {
    private static final String PY = "pipeline-py";
    private static final Logger log = Workflow.getLogger(FinalizePackageWorkflowImpl.class);
    private final Map<String, Object> st = new LinkedHashMap<>();
    private String familyId;
    private int version;

    @Override
    public Map<String, Object> state() {
        return st;
    }

    private static ActivityStub stub(Duration startToClose, Duration hb, int attempts) {
        return Workflow.newUntypedActivityStub(ActivityOptions.newBuilder().setTaskQueue(PY).setStartToCloseTimeout(startToClose)
                .setHeartbeatTimeout(hb).setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(attempts)
                        .setInitialInterval(Duration.ofMinutes(1)).setDoNotRetry("BudgetExceeded", "QcBadInput").build()).build());
    }

    private void emit(String type, Map<String, Object> payload) {
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("id", Workflow.randomUUID().toString());
        in.put("type", type); in.put("family_id", familyId); in.put("version", version); in.put("payload", payload);
        try {
            Workflow.newUntypedActivityStub(ActivityOptions.newBuilder().setTaskQueue(PY).setStartToCloseTimeout(Duration.ofMinutes(1))
                    .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(10).build()).build()).execute("Emit", Map.class, in);
        } catch (RuntimeException e) {
            log.warn("Emit {} failed: {}", type, e.toString());
        }
    }

    private static int num(Object o) {
        if (o instanceof Number n) return n.intValue();
        try { return Integer.parseInt(String.valueOf(o)); } catch (Exception e) { return 0; }
    }

    @Override
    @SuppressWarnings("unchecked")
    public Map<String, Object> run(Map<String, Object> input) {
        familyId = String.valueOf(input.get("family_id"));
        version = num(input.get("version"));
        int oracleRuns = Math.max(1, Math.min(5, num(input.getOrDefault("oracle_runs", 3))));
        int qcMin = Math.max(5, num(input.getOrDefault("qc_timeout_min", 45)));
        boolean skipQc = Boolean.TRUE.equals(input.get("skip_qc"));
        Map<String, Object> ctx = input.get("ctx") instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : new LinkedHashMap<>();
        ctx.put("oracle_runs", oracleRuns);
        String path = "/home/coder/pipeline/data/tasks/" + familyId + "/v" + version;
        Map<String, Object> started = new LinkedHashMap<>();
        started.put("actor", String.valueOf(input.get("actor"))); started.put("skip_qc", skipQc);
        emit("finalize.started", started);
        st.put("stage", "started");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("family_id", familyId); out.put("version", version);
        try {
            if (!skipQc) {
                st.put("stage", "qc final");
                try {
                    Map<String, Object> q = stub(Duration.ofMinutes(qcMin + 20), Duration.ofMinutes(10), 2).execute("QcReview", Map.class,
                            new LinkedHashMap<>(Map.of("family_id", familyId, "version", version, "task_path", path, "phase", "final",
                                    "attempt", 0, "ctx", ctx)));
                    out.put("qc", Map.of("recommendation", String.valueOf(q.get("recommendation")), "report_path", String.valueOf(q.get("report_path"))));
                } catch (RuntimeException e) {
                    out.put("qc_error", e.toString());   // final QC is recorded, never blocking: packaging still runs
                }
            }
            st.put("stage", "package");
            Map<String, Object> pk = stub(Duration.ofHours(2), Duration.ofMinutes(5), 3).execute("PackageClean", Map.class,
                    new LinkedHashMap<>(Map.of("family_id", familyId, "version", version, "ctx", ctx)));
            String cpath = String.valueOf(pk.get("path"));
            st.put("stage", "oracle clean");
            Map<String, Object> o;
            try {
                Map<String, Object> in = new LinkedHashMap<>(Map.of("family_id", familyId, "version", version, "model", "oracle",
                        "attempts", oracleRuns, "task_path", cpath, "round", 1, "label", "clean", "ctx", ctx));
                o = stub(Duration.ofHours(8), Duration.ofMinutes(10), 2).execute("RunStage", Map.class, in);
            } catch (RuntimeException e) {
                o = new LinkedHashMap<>(Map.of("passes", 0, "error", e.toString()));
            }
            Map<String, Object> rec = new LinkedHashMap<>();
            rec.put("version", version); rec.put("path", cpath);
            rec.put("oracle", new LinkedHashMap<>(Map.of("runs", oracleRuns, "passes", num(o.get("passes")))));
            rec.put("stripped", pk.get("stripped")); rec.put("jobs", o.get("jobs"));
            rec.put("oracle_advisory", true);
            rec.put("oracle_note", "advisory: the stripped package may hang on Daytona; verify with rv oracle on a Docker host");
            rec.put("by", "finalize_package");
            if (o.get("error") != null) rec.put("oracle_error", String.valueOf(o.get("error")));
            emit("package.created", rec);
            out.put("package", rec);
            st.put("stage", "done");
            emit("finalize.finished", out);
            return out;
        } catch (RuntimeException e) {
            out.put("error", e.toString());
            st.put("stage", "failed");
            emit("finalize.failed", out);
            return out;
        }
    }
}
