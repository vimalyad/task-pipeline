package pipeline.workflow;

import io.temporal.activity.ActivityOptions;
import io.temporal.common.RetryOptions;
import io.temporal.failure.ActivityFailure;
import io.temporal.failure.ApplicationFailure;
import io.temporal.workflow.ActivityStub;
import io.temporal.workflow.Workflow;

import java.time.Duration;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Research scout: runs the Python ScoutResearch activity once. It only reads sources and proposes, so it is not
 * gated by the global pause. A Claude usage limit waits until the reset time (as in TaskFamilyWorkflowImpl);
 * BudgetExceeded and other failures end the run with research.failed. The activity emits research.scouted itself.
 */
public class ResearchScoutWorkflowImpl implements ResearchScoutWorkflow {
    private static final String PY = "pipeline-py";

    private final ActivityStub quickAct = Workflow.newUntypedActivityStub(ActivityOptions.newBuilder()
            .setTaskQueue(PY).setStartToCloseTimeout(Duration.ofMinutes(5))
            .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(10).setInitialInterval(Duration.ofSeconds(10)).build()).build());

    private String stage = "starting";
    private String note = "";
    private String requestId;

    @Override
    public Map<String, Object> state() {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("request_id", requestId); s.put("stage", stage); s.put("note", note);
        return s;
    }

    @Override
    @SuppressWarnings("unchecked")
    public Map<String, Object> run(Map<String, Object> input) {
        requestId = String.valueOf(input.get("request_id"));
        int timeoutMin = Math.max(5, num(input.getOrDefault("timeout_min", 40)));
        ActivityStub scout = Workflow.newUntypedActivityStub(ActivityOptions.newBuilder()
                .setTaskQueue(PY).setStartToCloseTimeout(Duration.ofMinutes(timeoutMin + 20L)).setHeartbeatTimeout(Duration.ofMinutes(10))
                .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(2).setInitialInterval(Duration.ofMinutes(1))
                        .setDoNotRetry("UsageLimit", "BudgetExceeded", "ResearchBadInput").build()).build());
        while (true) {
            stage = "scouting";
            try {
                Map<String, Object> r = scout.execute("ScoutResearch", Map.class, input);
                stage = "done";
                return r;
            } catch (ActivityFailure e) {
                ApplicationFailure af = e.getCause() instanceof ApplicationFailure a ? a : null;
                String type = af == null ? "" : af.getType();
                if ("UsageLimit".equals(type)) {
                    String reset = af.getDetails().get(0, String.class);
                    waitUntil(reset);
                    continue;
                }
                String msg = "BudgetExceeded".equals(type)
                        ? "BetterRate budget reached; the Codex fallback was not run. Raise the cap or wait, then submit again."
                        : "scout failed: " + (e.getCause() == null ? e.getMessage() : e.getCause().getMessage());
                stage = "failed";
                note = msg;
                Map<String, Object> p = new LinkedHashMap<>();
                p.put("request_id", requestId);
                p.put("proposal_id", input.get("proposal_id"));
                p.put("mode", input.getOrDefault("mode", "initial"));
                p.put("error", msg.length() > 2000 ? msg.substring(0, 2000) : msg);
                p.put("raw_tail", "");
                emit("research.failed", null, p);
                return Map.of("ok", false, "error", msg);
            }
        }
    }

    private void waitUntil(String iso) {
        long now = Workflow.currentTimeMillis();
        long at;
        try { at = Instant.parse(iso.replace("+00:00", "Z")).toEpochMilli(); } catch (Exception e) { at = now + 3_600_000L; }
        long ms = Math.max(60_000L, at - now);
        stage = "waiting";
        note = "Claude usage limit; waiting until " + iso;
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("until", iso); p.put("reason", "research scout hit a usage limit"); p.put("request_id", requestId);
        emit("limit.wait", "research-" + requestId, p);
        Workflow.sleep(Duration.ofMillis(ms));
        note = "";
    }

    private void emit(String type, String familyId, Map<String, Object> payload) {
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("type", type); in.put("family_id", familyId); in.put("version", null); in.put("payload", payload);
        quickAct.execute("Emit", Map.class, in);
    }

    private static int num(Object o) {
        if (o == null) return 0;
        if (o instanceof Number n) return n.intValue();
        try { return (int) Double.parseDouble(String.valueOf(o)); } catch (Exception e) { return 0; }
    }
}
