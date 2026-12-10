package pipeline.reference;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.event.EventListener;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import pipeline.events.EventApplied;
import pipeline.events.EventBus;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * Reference library (~/evals/reference) and proposed cards. When a family finishes (family.final) or gets a Micro1 outcome
 * (micro1.outcome), the worker module pipeline_worker.reflib drafts a factual card from the pipeline's records (no model) into
 * data/reference/pending/; it is recorded as a pending card (reference.drafted, table reference_cards). A human approves it
 * into the library (reference.approved: the card, plus the package for good examples, and an INDEX.md row) or rejects it
 * (reference.rejected). Dry-run families' cards approve into data/dryrun/reference-library/, never the real library.
 */
@Service
public class ReferenceService {
    private static final Logger log = LoggerFactory.getLogger(ReferenceService.class);
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final ObjectMapper om;
    private final Path dataDir;
    private final ExecutorService drafts = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "reference-draft");
        t.setDaemon(true);
        return t;
    });

    public ReferenceService(JdbcTemplate jdbc, EventBus bus, ObjectMapper om, @Value("${pipeline.data-dir}") String dataDir) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.om = om;
        this.dataDir = Path.of(dataDir);
    }

    public static class RefException extends RuntimeException {
        public final int status;
        public RefException(int status, String msg) {
            super(msg);
            this.status = status;
        }
    }

    // ------------------------------------------------------------------ drafting (event-driven)
    @EventListener
    public void onEvent(EventApplied e) {
        String type = e.type();
        if (!type.equals("family.final") && !type.equals("micro1.outcome")) return;
        Object f = e.event().get("family_id");
        if (f == null) return;
        String fid = String.valueOf(f);
        if (fid.startsWith("research-") || fid.startsWith("smoke-test") || fid.equals("qc-selftest")) return;
        Map<String, Object> p = e.payload();
        if (type.equals("family.final") && !"final".equals(String.valueOf(p.getOrDefault("status", "final")))) return;
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("op", "draft");
        in.put("family_id", fid);
        in.put("trigger", type.equals("family.final") ? "final" : "micro1");
        if (type.equals("micro1.outcome")) {
            in.put("attempt", p.get("attempt"));
            in.put("outcome", p.get("outcome"));
        }
        drafts.submit(() -> draft(in));
    }

    private void draft(Map<String, Object> in) {
        try {
            String fid = String.valueOf(in.get("family_id"));
            // the final projection must be visible to the worker module before it reads the family
            for (int i = 0; i < 50; i++) {
                List<String> st = jdbc.queryForList("select status from families where id=?", String.class, fid);
                if (!st.isEmpty() && !"running".equals(st.get(0))) break;
                Thread.sleep(200);
            }
            Map<String, Object> r = runWorker(in, 120);
            if (r.get("error") != null) {
                log.warn("reference: draft for {} failed: {}", fid, r.get("error"));
                return;
            }
            if (Boolean.TRUE.equals(r.get("existing"))) {
                Integer n = jdbc.queryForObject("select count(*) from reference_cards where id=?", Integer.class, r.get("card_id"));
                if (n != null && n > 0) return;
            }
            Map<String, Object> p = new LinkedHashMap<>();
            for (String k : List.of("card_id", "trigger", "attempt", "category", "tier", "title", "path", "card_md", "data_sourcing_step", "dryrun", "package"))
                if (r.get(k) != null) p.put(k, r.get(k));
            bus.publish("reference.drafted", fid, null, p);
            log.info("reference: drafted pending card {} for {} ({})", r.get("card_id"), fid, in.get("trigger"));
        } catch (Exception ex) {
            log.warn("reference: draft failed: {}", ex.toString());
        }
    }

    // ------------------------------------------------------------------ reads
    public Map<String, Object> library(boolean withDryrun) throws Exception {
        Map<String, Object> r = runWorker(Map.of("op", "list"), 60);
        Map<String, Object> out = new LinkedHashMap<>(r);
        out.put("pending", jdbc.queryForObject("select count(*) from reference_cards where status='pending'" + (withDryrun ? "" : " and not dryrun"), Integer.class));
        return out;
    }

    public List<Map<String, Object>> cards(String status, boolean withDryrun) {
        return jdbc.queryForList("""
                select id, family_id, trigger, attempt, status, category, tier, title, path, data_sourcing_step, dryrun, library_path,
                       decided_by, reason, created_at, decided_at, card_md
                from reference_cards where status=?""" + (withDryrun ? "" : " and not dryrun") + " order by created_at", status);
    }

    private Map<String, Object> pendingCard(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("select id, status, family_id, dryrun from reference_cards where id=?", id);
        if (r.isEmpty()) throw new RefException(404, "no reference card " + id);
        if (!"pending".equals(r.get(0).get("status"))) throw new RefException(409, "card " + id + " is " + r.get(0).get("status") + ", not pending");
        return r.get(0);
    }

    private Map<String, Object> row(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("select * from reference_cards where id=?", id);
        return r.isEmpty() ? Map.of() : r.get(0);
    }

    // ------------------------------------------------------------------ decisions (human)
    public Map<String, Object> approve(String id, String actor, String note) throws Exception {
        Map<String, Object> c = pendingCard(id);
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("op", "approve"); in.put("card_id", id); in.put("actor", actor); in.put("note", note == null ? "" : note);
        Map<String, Object> r = runWorker(in, 300);
        if (r.get("error") != null) throw new RefException(502, String.valueOf(r.get("error")));
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("card_id", id); p.put("library_path", r.get("library_path")); p.put("actor", actor);
        if (note != null && !note.isBlank()) p.put("note", note);
        if (r.get("copied") != null) p.put("copied", r.get("copied"));
        bus.publish("reference.approved", String.valueOf(c.get("family_id")), null, p);
        await(() -> "approved".equals(row(id).get("status")), 10_000);
        return row(id);
    }

    public Map<String, Object> reject(String id, String actor, String reason) throws Exception {
        Map<String, Object> c = pendingCard(id);
        Map<String, Object> r = runWorker(Map.of("op", "reject", "card_id", id, "actor", actor, "reason", reason == null ? "" : reason), 60);
        if (r.get("error") != null) throw new RefException(502, String.valueOf(r.get("error")));
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("card_id", id); p.put("actor", actor);
        if (reason != null && !reason.isBlank()) p.put("reason", reason);
        bus.publish("reference.rejected", String.valueOf(c.get("family_id")), null, p);
        await(() -> "rejected".equals(row(id).get("status")), 10_000);
        return row(id);
    }

    // ------------------------------------------------------------------ helpers
    /** Runs pipeline_worker.reflib with JSON on stdin, JSON on stdout (same pattern as the Realm parse helper). */
    @SuppressWarnings("unchecked")
    private Map<String, Object> runWorker(Map<String, Object> in, int timeoutS) throws Exception {
        Path wd = Path.of("/home/coder/pipeline/worker");
        ProcessBuilder pb = new ProcessBuilder(wd.resolve(".venv/bin/python").toString(), "-m", "pipeline_worker.reflib").directory(wd.toFile());
        pb.redirectError(ProcessBuilder.Redirect.appendTo(dataDir.resolve("logs").resolve("reflib.err").toFile()));
        Process pr = pb.start();
        try (var os = pr.getOutputStream()) {
            os.write(om.writeValueAsBytes(in));
        }
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        Thread reader = new Thread(() -> {
            try (InputStream is = pr.getInputStream()) { is.transferTo(buf); } catch (Exception ignored) { }
        }, "reflib-stdout");
        reader.setDaemon(true);
        reader.start();
        if (!pr.waitFor(timeoutS, TimeUnit.SECONDS)) {
            pr.descendants().forEach(ProcessHandle::destroyForcibly);
            pr.destroyForcibly();
            return Map.of("error", "pipeline_worker.reflib timed out after " + timeoutS + " s");
        }
        reader.join(5_000);
        String out = buf.toString(StandardCharsets.UTF_8).trim();
        String last = out.contains("\n") ? out.substring(out.lastIndexOf('\n') + 1) : out;
        try {
            return new LinkedHashMap<>(om.readValue(last, Map.class));
        } catch (Exception e) {
            return Map.of("error", "pipeline_worker.reflib failed (rc " + pr.exitValue() + "); see data/logs/reflib.err");
        }
    }

    private static boolean await(java.util.function.BooleanSupplier cond, long ms) {
        long until = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < until) {
            try { if (cond.getAsBoolean()) return true; } catch (Exception ignored) { }
            try { Thread.sleep(100); } catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
        }
        return false;
    }
}
