package pipeline.ops;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import pipeline.events.EventBus;
import pipeline.settings.StageConfigService;

import java.time.Instant;
import java.util.*;

/**
 * limitfb: the Claude-limit flag and the manual "pause new starts" switch.
 * <ul>
 * <li>Claude limit: settings row {@code claude_limit} (dry runs: {@code claude_limit:dryrun}), projected by EventStore from
 *   {@code claude.limited} / {@code claude.restored} / {@code claude.probe}. The worker sets it on a usage-limit error and its probe
 *   clears it; a human can set or clear it here. While set (and [claude_limit] enabled), the queue starts nothing new.</li>
 * <li>Intake pause: settings row {@code queue_intake_paused} (event settings.changed). While on, the queue starts nothing new;
 *   running families continue. Separate from the global pause (which halts running work) and from the Claude-limit gate.</li>
 * </ul>
 */
@Service
public class OpsService {
    public static final String INTAKE_KEY = "queue_intake_paused";
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final ObjectMapper om;
    private final StageConfigService stages;

    public OpsService(JdbcTemplate jdbc, EventBus bus, ObjectMapper om, StageConfigService stages) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.om = om;
        this.stages = stages;
    }

    public static String key(String scope) {
        return "dryrun".equals(scope) ? "claude_limit:dryrun" : "claude_limit";
    }

    private String setting(String k) {
        List<String> v = jdbc.queryForList("select value from settings where key=?", String.class, k);
        return v.isEmpty() ? null : v.get(0);
    }

    @SuppressWarnings("unchecked")
    public Map<String, Object> claudeConfig() {
        try {
            Object c = stages.effective().get("claude_limit");
            if (c instanceof Map<?, ?> m) return new LinkedHashMap<>((Map<String, Object>) m);
        } catch (Exception ignored) { }
        return new LinkedHashMap<>(Map.of("enabled", true, "probe_every_min", 15, "failover", true));
    }

    /** The stored flag plus the config: {limited, until, since, source, reason, manual, ..., enabled, failover, probe_every_min, active}. */
    public Map<String, Object> claude(String scope) {
        Map<String, Object> st = new LinkedHashMap<>();
        String raw = setting(key(scope));
        if (raw != null) {
            try { st.putAll(om.readValue(raw, new TypeReference<Map<String, Object>>() { })); } catch (Exception ignored) { }
        }
        st.putIfAbsent("limited", false);
        st.put("scope", scope);
        Map<String, Object> cfg = claudeConfig();
        st.put("config", cfg);
        st.put("active", Boolean.TRUE.equals(st.get("limited")) && !Boolean.FALSE.equals(cfg.get("enabled")));
        return st;
    }

    public boolean claudeLimited(String scope) {
        return Boolean.TRUE.equals(claude(scope).get("active"));
    }

    /** Manual toggle. limited=true with an optional reset time (ISO); limited=false clears the flag. */
    public Map<String, Object> setClaude(String scope, boolean limited, String until, String reason, String actor) {
        Map<String, Object> cur = claude(scope);
        Map<String, Object> p = new LinkedHashMap<>();
        String now = Instant.now().toString();
        p.put("scope", scope);
        p.put("limited", limited);
        p.put("manual", true);
        p.put("source", actor == null ? "human" : actor);
        p.put("reason", reason == null ? "" : reason);
        p.put("updated_at", now);
        p.put("last_probe_at", cur.get("last_probe_at"));
        p.put("last_probe_ok", cur.get("last_probe_ok"));
        if (limited) {
            if (until != null && !until.isBlank()) {
                try { p.put("until", Instant.parse(until.trim()).toString()); }
                catch (Exception e) { throw new IllegalArgumentException("until must be an ISO-8601 UTC time like 2026-12-01T09:00:00Z"); }
            } else p.put("until", null);
            p.put("reset_known", p.get("until") != null);
            p.put("since", Boolean.TRUE.equals(cur.get("limited")) && cur.get("since") != null ? cur.get("since") : now);
        } else {
            p.put("until", null);
            p.put("previous_until", cur.get("until"));
            p.put("restored_at", now);
        }
        bus.publish(limited ? "claude.limited" : "claude.restored", null, null, p);
        long end = System.currentTimeMillis() + 5000;
        while (System.currentTimeMillis() < end) {
            if (now.equals(String.valueOf(claude(scope).get("updated_at")))) break;
            try { Thread.sleep(100); } catch (InterruptedException e) { break; }
        }
        return claude(scope);
    }

    // ------------------------------------------------------------------ intake pause
    public boolean intakePaused() {
        return "true".equals(setting(INTAKE_KEY));
    }

    public Map<String, Object> intake() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("paused", intakePaused());
        List<Map<String, Object>> last = jdbc.queryForList("""
                select ts, payload->>'actor' as actor, payload->>'reason' as reason from events
                where type='settings.changed' and payload->>'key'=? order by ts desc limit 1""", INTAKE_KEY);
        if (!last.isEmpty()) { m.put("since", last.get(0).get("ts")); m.put("actor", last.get(0).get("actor")); m.put("reason", last.get(0).get("reason")); }
        return m;
    }

    public Map<String, Object> setIntake(boolean paused, String reason, String actor) {
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("key", INTAKE_KEY);
        p.put("value", String.valueOf(paused));
        p.put("actor", actor == null ? "human" : actor);
        p.put("reason", reason == null ? "" : reason);
        bus.publish("settings.changed", null, null, p);
        long end = System.currentTimeMillis() + 5000;
        while (System.currentTimeMillis() < end && intakePaused() != paused) {
            try { Thread.sleep(100); } catch (InterruptedException e) { break; }
        }
        return intake();
    }

    // ------------------------------------------------------------------ health (read)
    @SuppressWarnings("unchecked")
    public Map<String, Object> health() {
        Map<String, Object> out = new LinkedHashMap<>();
        List<Map<String, Object>> last = jdbc.queryForList("""
                select ts, payload::text as p from events where type='health.check'
                and coalesce(payload->>'dryrun','false') <> 'true' order by ts desc limit 1""");
        if (!last.isEmpty()) {
            try {
                Map<String, Object> p = om.readValue(String.valueOf(last.get(0).get("p")), new TypeReference<Map<String, Object>>() { });
                p.remove("checks");
                out.put("last", p);
                out.put("last_at", last.get(0).get("ts"));
            } catch (Exception ignored) { }
        }
        out.put("recent_actions", jdbc.queryForList("""
                select ts, payload->>'type' as type, payload->>'service' as service, payload->>'family_id' as family_id,
                  payload->>'hold' as hold, payload->>'outcome' as outcome, payload->>'detail' as detail
                from events where type='health.action' and coalesce(payload->>'dryrun','false') <> 'true'
                and ts > now() - interval '3 days' order by ts desc limit 20"""));
        out.put("cost_today_usd", jdbc.queryForObject(
                "select coalesce(sum(usd),0) from costs where kind='agent:health' and ts >= date_trunc('day', now())", Double.class));
        out.put("cost_7d_usd", jdbc.queryForObject(
                "select coalesce(sum(usd),0) from costs where kind='agent:health' and ts > now() - interval '7 days'", Double.class));
        out.put("runs_24h", jdbc.queryForObject(
                "select count(*) from events where type='health.check' and coalesce(payload->>'dryrun','false') <> 'true' and ts > now() - interval '24 hours'", Integer.class));
        try { out.put("config", stages.effective().get("health")); } catch (Exception ignored) { }
        return out;
    }
}
