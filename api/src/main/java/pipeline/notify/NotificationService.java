package pipeline.notify;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.temporal.api.common.v1.WorkflowExecution;
import io.temporal.api.enums.v1.WorkflowExecutionStatus;
import io.temporal.api.workflowservice.v1.DescribeWorkflowExecutionRequest;
import io.temporal.client.WorkflowClient;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.event.EventListener;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import pipeline.events.EventApplied;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * G50: the notifications feed. Sources: holds, failed families, budget warn/pause, families stale for more than 2 h in one stage,
 * dashboard URL changes, and service failures reported by the watchdog timer (data/watchdog/status.json).
 * Each notification is a notification.created event (projected into the notifications table and pushed on SSE as
 * "notification.created"); an optional webhook ([notify] webhook_url in pipeline.toml, empty by default) gets a JSON POST.
 * G14: on startup, families whose Temporal workflow is missing or closed without a final event are marked failed.
 */
@Service
public class NotificationService {
    private static final Logger log = LoggerFactory.getLogger(NotificationService.class);
    private static final Set<String> DONE = Set.of("final", "failed", "dropped", "rejected");
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final FamilyService families;
    private final WorkflowClient temporal;
    private final ObjectMapper om;
    private final Path dataDir;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
    private final ExecutorService pool = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "notify");
        t.setDaemon(true);
        return t;
    });
    private volatile boolean reconciled = false;

    public NotificationService(JdbcTemplate jdbc, EventBus bus, FamilyService families, WorkflowClient temporal, ObjectMapper om,
                               @Value("${pipeline.data-dir}") String dataDir) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.families = families;
        this.temporal = temporal;
        this.om = om;
        this.dataDir = Path.of(dataDir);
    }

    /** Creates a notification unless one with the same dedupe key exists. */
    public void notify(String level, String kind, String familyId, String text, String dedupe) {
        try {
            if (dedupe != null && jdbc.queryForObject("select count(*) from notifications where dedupe_key=?", Integer.class, dedupe) > 0) return;
            Map<String, Object> p = new LinkedHashMap<>();
            p.put("level", level); p.put("kind", kind); p.put("text", text);
            if (dedupe != null) p.put("dedupe_key", dedupe);
            Map<String, Object> ev = bus.publish("notification.created", familyId, null, p);
            webhook(ev);
        } catch (Exception e) {
            log.warn("notify failed ({}): {}", kind, e.toString());
        }
    }

    private void webhook(Map<String, Object> ev) {
        String url = families.tomlValue("notify", "webhook_url");
        if (url == null || url.isBlank() || !(url.startsWith("https://") || url.startsWith("http://"))) return;
        pool.submit(() -> {
            try {
                HttpRequest r = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(15))
                        .header("Content-Type", "application/json").POST(HttpRequest.BodyPublishers.ofString(om.writeValueAsString(ev))).build();
                HttpResponse<Void> res = http.send(r, HttpResponse.BodyHandlers.discarding());
                if (res.statusCode() >= 300) log.warn("notify webhook returned {}", res.statusCode());
            } catch (Exception e) {
                log.warn("notify webhook failed: {}", e.toString());
            }
        });
    }

    // ------------------------------------------------------------------ event-driven
    @EventListener
    public void onEvent(EventApplied e) {
        String type = e.type();
        if (type.startsWith("notification.")) return;
        Map<String, Object> p = e.payload();
        String fam = e.event().get("family_id") == null ? null : String.valueOf(e.event().get("family_id"));
        switch (type) {
            case "family.hold" -> {
                String kind = String.valueOf(p.get("kind"));
                String level = Set.of("error", "budget").contains(kind) ? "error" : "warn";
                notify(level, "hold." + kind, fam, fam + ": " + kind + " hold - " + p.get("note"), "hold:" + fam + ":" + kind + ":" + p.get("since"));
            }
            case "family.final" -> {
                String st = String.valueOf(p.get("status"));
                if (st.equals("failed")) notify("error", "family.failed", fam, fam + " failed: " + p.get("reason"), "final:" + fam);
                else notify("info", "family.final", fam, fam + " finished " + st + " (" + p.get("best_tier") + ", v" + p.get("best_version") + "): " + p.get("reason"), "final:" + fam);
            }
            // AI pre-screen drafts of instruction.md (pipeline-instruction-drafter)
            case "instruction.draft_failed" -> {
                if (!Boolean.TRUE.equals(p.get("superseded")))
                    notify("warn", "instruction.draft_failed", fam, fam + ": the AI draft of the v" + e.event().get("version")
                            + " instruction failed (" + p.get("reason") + "); the task waits for you to write it", "draft-failed:" + fam + ":" + e.event().get("version") + ":" + p.get("attempt"));
            }
            case "instruction.submitted" -> {
                if ("ai_draft".equals(String.valueOf(p.get("origin"))))
                    notify("info", "instruction.ai_draft", fam, fam + ": an AI draft of the v" + e.event().get("version")
                            + " instruction was submitted for pre-screening; rewrite it yourself before Micro1", "ai-draft:" + fam + ":" + e.event().get("version"));
            }
            case "family.profile" -> {
                if (p.get("error") != null)
                    notify("warn", "profile.pin_failed", fam, fam + ": not pinned to profile " + p.get("requested") + " (" + p.get("error")
                            + "); its tiers are checked against the current profile instead", "profile-pin:" + fam);
            }
            case "cost.recorded", "budget.reserved" -> budgetCheck();
            // limitfb: Claude-limit mode (real scope only) and the health agent's "needs you" notifications
            case "claude.limited" -> {
                if (!"dryrun".equals(String.valueOf(p.get("scope"))))
                    notify("warn", "claude.limited", null, "Claude limit reached" + (p.get("until") != null ? ", resets " + p.get("until") : " (no reset time)")
                            + ". New tasks paused; running tasks continue on OpenAI; Haiku/Opus tests wait. Source: " + p.get("source"),
                            "claude-limited:" + p.get("since") + ":" + p.get("until"));
            }
            case "claude.restored" -> {
                if (!"dryrun".equals(String.valueOf(p.get("scope"))))
                    notify("info", "claude.restored", null, "Claude is available again (" + p.get("source") + "); new tasks may start",
                            "claude-restored:" + p.get("restored_at"));
            }
            case "health.notify" -> {
                if (!Boolean.TRUE.equals(p.get("dryrun")))
                    notify(String.valueOf(p.getOrDefault("level", "warn")), "health.notify", fam, String.valueOf(p.get("text")),
                            p.get("dedupe_key") == null ? null : String.valueOf(p.get("dedupe_key")));
            }
            default -> { }
        }
    }

    private void budgetCheck() {
        try {
            double cap = families.tomlNumber("cap_usd", 500), warn = families.tomlNumber("warn_fraction", 0.8), pause = families.tomlNumber("pause_fraction", 0.95);
            double spent = jdbc.queryForObject("select coalesce(sum(usd),0) from costs where billed", Double.class);
            if (spent >= cap * pause) notify("error", "budget.pause", null, String.format("BetterRate spend $%.2f reached the pause level (%.0f%% of $%.0f): billed stages hold", spent, pause * 100, cap), "budget-pause:" + cap);
            else if (spent >= cap * warn) notify("warn", "budget.warn", null, String.format("BetterRate spend $%.2f passed %.0f%% of the $%.0f cap", spent, warn * 100, cap), "budget-warn:" + cap);
        } catch (Exception e) {
            log.warn("budget check failed: {}", e.toString());
        }
    }

    // ------------------------------------------------------------------ periodic
    /** Families with no stage change for more than 2 hours. */
    @Scheduled(initialDelay = 90_000, fixedDelay = 600_000)
    public void stale() {
        try {
            for (Map<String, Object> r : jdbc.queryForList("""
                    select f.id, f.stage, (select max(ts) from events e where e.family_id=f.id and e.type='family.stage') as since
                    from families f where not f.legacy and f.id not like 'smoke-test%'
                      and coalesce(f.status,'') not in ('final','failed','dropped','rejected')""")) {
                Object since = r.get("since");
                if (since == null) continue;
                long age = System.currentTimeMillis() - ((java.sql.Timestamp) since).getTime();
                if (age < 2 * 3600_000L) continue;
                String fam = String.valueOf(r.get("id"));
                notify("warn", "family.stale", fam, fam + " has been in stage '" + r.get("stage") + "' for " + (age / 3600_000L) + " h",
                        "stale:" + fam + ":" + r.get("stage") + ":" + since);
            }
        } catch (Exception e) {
            log.warn("stale check failed: {}", e.toString());
        }
    }

    /** The quick-tunnel URL changed (G53). */
    @Scheduled(initialDelay = 20_000, fixedDelay = 60_000)
    public void tunnel() {
        try {
            Path f = dataDir.resolve("tunnel_url.txt");
            if (!Files.exists(f)) return;
            String url = Files.readString(f).trim();
            if (url.isEmpty()) return;
            notify("info", "tunnel.url", null, "dashboard URL is now " + url, "tunnel:" + url);
        } catch (Exception e) {
            log.warn("tunnel check failed: {}", e.toString());
        }
    }

    /** Service failures seen by the watchdog timer (bin/watchdog.sh writes data/watchdog/status.json every 2 minutes). */
    @Scheduled(initialDelay = 30_000, fixedDelay = 60_000)
    @SuppressWarnings("unchecked")
    public void watchdog() {
        try {
            Path f = dataDir.resolve("watchdog").resolve("status.json");
            if (!Files.exists(f)) return;
            Map<String, Object> s = om.readValue(Files.readString(f), Map.class);
            Object failed = s.get("failed");
            if (failed instanceof Map<?, ?> m) for (var e : ((Map<String, Object>) m).entrySet())
                notify("error", "service.failed", null, "service " + e.getKey() + " is not active (since " + e.getValue() + ")",
                        "svc:" + e.getKey() + ":" + e.getValue());
        } catch (Exception e) {
            log.warn("watchdog check failed: {}", e.toString());
        }
    }

    /** G14: a projected family whose workflow does not exist (or closed without family.final) is marked failed. Runs once, 60 s after start. */
    @Scheduled(initialDelay = 60_000, fixedDelay = 3_600_000)
    public void reconcileOrphans() {
        try {
            for (String id : jdbc.queryForList("""
                    select id from families where not legacy and coalesce(status,'') not in ('final','failed','dropped','rejected')
                    and created_at < now() - interval '2 minutes'""", String.class)) {
                String why = null;
                try {
                    var res = temporal.getWorkflowServiceStubs().blockingStub().describeWorkflowExecution(DescribeWorkflowExecutionRequest.newBuilder()
                            .setNamespace(temporal.getOptions().getNamespace())
                            .setExecution(WorkflowExecution.newBuilder().setWorkflowId("family-" + id).build()).build());
                    WorkflowExecutionStatus st = res.getWorkflowExecutionInfo().getStatus();
                    if (st != WorkflowExecutionStatus.WORKFLOW_EXECUTION_STATUS_RUNNING) {
                        Thread.sleep(5_000);   // give a just-finished family.final time to be projected
                        String now = jdbc.queryForObject("select status from families where id=?", String.class, id);
                        if (now != null && !DONE.contains(now)) why = "workflow closed (" + st.name() + ") without a final event";
                    }
                } catch (StatusRuntimeException e) {
                    if (e.getStatus().getCode() == Status.Code.NOT_FOUND) why = "no Temporal workflow exists for this family (orphan)";
                }
                if (why != null) {
                    log.warn("reconcile: family {}: {}; marking it failed", id, why);
                    Map<String, Object> p = new LinkedHashMap<>();
                    p.put("status", "failed"); p.put("reason", "reconciled: " + why); p.put("reconciled", true);
                    bus.publish("family.final", id, null, p);
                    notify("error", "family.orphan", id, id + ": " + why + "; marked failed", "orphan:" + id);
                }
            }
        } catch (Exception e) {
            log.warn("orphan reconcile failed: {}", e.toString());
        }
        reconciled = true;
    }
}
