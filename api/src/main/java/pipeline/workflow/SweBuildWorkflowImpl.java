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
 * swe_multimodal build: runs the Python SweBuild activity once, from a PR to the media human hold (or, with
 * resume + task_dir, re-runs QC with the captured media and advances the holds). The activity emits
 * swe.build.started / swe.build.stage / swe.build.held | swe.build.failed itself, so this workflow is thin: it
 * waits out a Claude usage limit (as in ResearchScoutWorkflowImpl) and ends with swe.build.failed on an
 * unexpected failure. SweBadInput and BudgetExceeded are not retried.
 */
public class SweBuildWorkflowImpl implements SweBuildWorkflow {
    private static final String PY = "pipeline-py";

    private final ActivityStub quickAct = Workflow.newUntypedActivityStub(ActivityOptions.newBuilder()
            .setTaskQueue(PY).setStartToCloseTimeout(Duration.ofMinutes(5))
            .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(10).setInitialInterval(Duration.ofSeconds(10)).build()).build());

    private String stage = "starting";
    private String note = "";
    private String requestId;
    private String pr;

    @Override
    public Map<String, Object> state() {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("request_id", requestId); s.put("pr", pr); s.put("stage", stage); s.put("note", note);
        return s;
    }

    @Override
    @SuppressWarnings("unchecked")
    public Map<String, Object> run(Map<String, Object> input) {
        requestId = String.valueOf(input.get("request_id"));
        pr = String.valueOf(input.getOrDefault("pr", ""));
        // The build clones a repo, splits the PR diff, runs the suite in docker (compute_ids) and the drafter;
        // give it a wide window with heartbeats. SweBadInput / BudgetExceeded are terminal.
        ActivityStub build = Workflow.newUntypedActivityStub(ActivityOptions.newBuilder()
                .setTaskQueue(PY).setStartToCloseTimeout(Duration.ofMinutes(90)).setHeartbeatTimeout(Duration.ofMinutes(15))
                .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(2).setInitialInterval(Duration.ofMinutes(1))
                        .setDoNotRetry("UsageLimit", "BudgetExceeded", "SweBadInput").build()).build());
        while (true) {
            stage = "building";
            try {
                Map<String, Object> r = build.execute("SweBuild", Map.class, input);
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
                        ? "BetterRate budget reached during the build; raise the cap or wait, then submit again."
                        : "swe build failed: " + (e.getCause() == null ? e.getMessage() : e.getCause().getMessage());
                stage = "failed";
                note = msg;
                Map<String, Object> p = new LinkedHashMap<>();
                p.put("request_id", requestId);
                p.put("pr", pr);
                p.put("error", msg.length() > 2000 ? msg.substring(0, 2000) : msg);
                emit("swe.build.failed", famId(), p);
                return Map.of("ok", false, "error", msg);
            }
        }
    }

    private String famId() {
        // mirror the Python _family_id when a PR identity is parseable (owner/repo#num -> swe-owner__repo-num)
        String id = pr.replaceAll("^https?://github.com/", "").replaceAll("/pull/", "#");
        int hash = id.indexOf('#');
        if (hash > 0 && id.substring(0, hash).contains("/")) {
            return "swe-" + id.replace("/", "__").replace("#", "-");
        }
        return "swe-" + requestId;
    }

    private void waitUntil(String iso) {
        long now = Workflow.currentTimeMillis();
        long at;
        try { at = Instant.parse(iso.replace("+00:00", "Z")).toEpochMilli(); } catch (Exception e) { at = now + 3_600_000L; }
        long ms = Math.max(60_000L, at - now);
        stage = "waiting";
        note = "Claude usage limit; waiting until " + iso;
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("until", iso); p.put("reason", "swe build hit a usage limit"); p.put("request_id", requestId);
        emit("limit.wait", famId(), p);
        Workflow.sleep(Duration.ofMillis(ms));
        note = "";
    }

    private void emit(String type, String familyId, Map<String, Object> payload) {
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("type", type); in.put("family_id", familyId); in.put("version", null); in.put("payload", payload);
        quickAct.execute("Emit", Map.class, in);
    }
}
