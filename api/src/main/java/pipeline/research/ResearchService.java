package pipeline.research;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowOptions;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;
import pipeline.TemporalConfig;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;
import pipeline.queue.QueueService;
import pipeline.workflow.ResearchScoutWorkflow;

import java.io.InputStream;
import java.io.OutputStream;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.security.MessageDigest;
import java.util.*;
import java.util.function.BooleanSupplier;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Research intake: the operator submits sources (URLs and files); a scout agent (ResearchScoutWorkflow, Python activity
 * ScoutResearch) judges whether original benchmark-task approaches follow from them and proposes some. Proposals are
 * approved into the approach queue, commented on (the scout revises that proposal) or rejected.
 * Every change is an event (research.* / proposal.*), projected by EventStore into research_requests and research_proposals.
 */
@Service
public class ResearchService {
    private static final Logger log = LoggerFactory.getLogger(ResearchService.class);
    private static final Set<String> EXTENSIONS = Set.of("pdf", "zip", "md", "txt", "csv", "json");
    private static final String PROPOSAL_COLS = """
            p.id::text as id, p.request_id::text as request_id, p.parent_id::text as parent_id, p.revision, p.run_id, p.source_ref,
            p.verdict, p.title, p.domain, p.target_tier, p.tier_guess, p.brief, p.licence, p.licence_confirmed,
            p.dataset_urls::text as dataset_urls, p.rules_met::text as rules_met, p.rules_broken::text as rules_broken,
            p.risks::text as risks, p.status, p.comment, p.reject_reason, p.error, p.queue_item_id::text as queue_item_id,
            p.created_at, p.decided_at, q.status as queue_status, q.position as queue_position, q.family_id as queue_family_id""";
    private static final List<String> JSON_LIST_COLS = List.of("dataset_urls", "rules_met", "rules_broken", "risks");

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final WorkflowClient temporal;
    private final QueueService queue;
    private final FamilyService families;
    private final ObjectMapper om;
    private final Path dataDir;
    private final Path configDir;

    public ResearchService(JdbcTemplate jdbc, EventBus bus, WorkflowClient temporal, QueueService queue, FamilyService families,
                           ObjectMapper om, @Value("${pipeline.data-dir}") String dataDir, @Value("${pipeline.config-dir}") String configDir) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.temporal = temporal;
        this.queue = queue;
        this.families = families;
        this.om = om;
        this.dataDir = Path.of(dataDir);
        this.configDir = Path.of(configDir);
    }

    /** HTTP-mappable failure. */
    public static class ResearchException extends RuntimeException {
        public final int status;
        public ResearchException(int status, String message) {
            super(message);
            this.status = status;
        }
    }

    // ------------------------------------------------------------------ settings ([research] in pipeline.toml)
    public Map<String, Object> settings() {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("enabled", true); s.put("run_while_paused", true); s.put("timeout_min", 40); s.put("max_sources", 10); s.put("max_source_mb", 50);
        try {
            Matcher sec = Pattern.compile("(?ms)^\\[research\\][ \\t]*$(.*?)(?=^\\[|\\z)").matcher(Files.readString(configDir.resolve("pipeline.toml")));
            if (!sec.find()) return s;
            String body = sec.group(1);
            for (String k : List.of("enabled", "run_while_paused")) {
                Matcher m = Pattern.compile("(?m)^\\s*" + k + "\\s*=\\s*(true|false)").matcher(body);
                if (m.find()) s.put(k, Boolean.parseBoolean(m.group(1)));
            }
            for (String k : List.of("timeout_min", "max_sources", "max_source_mb")) {
                Matcher m = Pattern.compile("(?m)^\\s*" + k + "\\s*=\\s*([0-9.]+)").matcher(body);
                if (m.find()) s.put(k, (int) Double.parseDouble(m.group(1)));
            }
        } catch (Exception ignored) { }
        return s;
    }

    private boolean paused() {
        return "true".equals(families.setting("global_paused"));
    }

    /** Refuses to start a scout when research is disabled, or when paused and run_while_paused is off. */
    private Map<String, Object> checkCanScout() {
        Map<String, Object> s = settings();
        if (!Boolean.TRUE.equals(s.get("enabled"))) throw new ResearchException(409, "research intake is disabled ([research] enabled = false)");
        if (paused() && !Boolean.TRUE.equals(s.get("run_while_paused")))
            throw new ResearchException(409, "the pipeline is globally paused and [research] run_while_paused = false");
        return s;
    }

    // ------------------------------------------------------------------ reads
    public Map<String, Object> list() {
        List<Map<String, Object>> rows = jdbc.queryForList("""
                select r.id::text as id, r.title, r.notes, r.status, r.error, r.created_at, r.updated_at, r.scout_runs,
                  jsonb_array_length(r.sources) as n_sources, jsonb_array_length(r.injection_notes) as n_injection_notes,
                  count(p.id) filter (where p.status <> 'superseded') as proposals,
                  count(p.id) filter (where p.status = 'proposed') as open,
                  count(p.id) filter (where p.status = 'commented') as revising,
                  count(p.id) filter (where p.status = 'approved') as approved,
                  count(p.id) filter (where p.status = 'rejected') as rejected,
                  count(p.id) filter (where p.status <> 'superseded' and p.verdict = 'yes') as yes,
                  count(p.id) filter (where p.status <> 'superseded' and p.verdict = 'with_changes') as with_changes,
                  count(p.id) filter (where p.status <> 'superseded' and p.verdict = 'no') as no
                from research_requests r left join research_proposals p on p.request_id = r.id
                group by r.id order by r.created_at desc, r.id desc""");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("settings", settings());
        out.put("global_paused", paused());
        out.put("requests", rows);
        return out;
    }

    public Map<String, Object> request(String id) {
        if (!isUuid(id)) return null;
        List<Map<String, Object>> r = jdbc.queryForList("""
                select id::text as id, title, notes, sources::text as sources, status, source_verdicts::text as source_verdicts,
                  injection_notes::text as injection_notes, error, scout_runs, created_at, updated_at
                from research_requests where id = ?::uuid""", id);
        if (r.isEmpty()) return null;
        Map<String, Object> m = new LinkedHashMap<>(r.get(0));
        for (String k : List.of("sources", "source_verdicts", "injection_notes")) m.put(k, parseList(m.get(k)));
        return m;
    }

    public Map<String, Object> detail(String id) {
        Map<String, Object> req = request(id);
        if (req == null) throw new ResearchException(404, "no research request " + id);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("request", req);
        out.put("source_verdicts", req.get("source_verdicts"));
        out.put("injection_notes", req.get("injection_notes"));
        out.put("proposals", jdbc.queryForList("select " + PROPOSAL_COLS
                + " from research_proposals p left join approach_queue q on q.id = p.queue_item_id where p.request_id = ?::uuid"
                + " order by p.created_at, p.revision, p.id", id).stream().map(this::shapeProposal).toList());
        String fam = "research-" + id;
        out.put("cost", jdbc.queryForMap("""
                select coalesce(sum(usd) filter (where billed), 0) as billed_usd, coalesce(sum(usd) filter (where not billed), 0) as subscription_usd,
                  count(*) as calls, string_agg(distinct model, ', ') as models
                from costs where family_id = ?""", fam));
        out.put("events", jdbc.queryForList("""
                select ts, type, family_id, payload::text as payload from events
                where family_id = ? or ((type like 'research.%' or type like 'proposal.%') and payload->>'request_id' = ?)
                order by ts desc limit 60""", fam, id));
        out.put("settings", settings());
        return out;
    }

    public Map<String, Object> proposal(String pid) {
        if (!isUuid(pid)) return null;
        List<Map<String, Object>> r = jdbc.queryForList("select " + PROPOSAL_COLS
                + " from research_proposals p left join approach_queue q on q.id = p.queue_item_id where p.id = ?::uuid", pid);
        return r.isEmpty() ? null : shapeProposal(r.get(0));
    }

    private Map<String, Object> shapeProposal(Map<String, Object> row) {
        Map<String, Object> m = new LinkedHashMap<>(row);
        for (String k : JSON_LIST_COLS) m.put(k, parseList(m.get(k)));
        return m;
    }

    private List<Object> parseList(Object json) {
        if (json == null) return List.of();
        try {
            Object v = om.readValue(String.valueOf(json), Object.class);
            return v instanceof List<?> l ? new ArrayList<>(l) : List.of(v);
        } catch (Exception e) {
            return List.of();
        }
    }

    private Map<String, Object> openProposal(String pid) {
        Map<String, Object> p = proposal(pid);
        if (p == null) throw new ResearchException(404, "no proposal " + pid);
        if (!"proposed".equals(p.get("status"))) throw new ResearchException(409, "proposal is " + p.get("status") + ", not proposed");
        return p;
    }

    // ------------------------------------------------------------------ submit
    public Map<String, Object> submit(String title, String notes, String urls, List<MultipartFile> files) throws Exception {
        Map<String, Object> cfg = checkCanScout();
        title = title == null ? "" : title.trim();
        if (title.isBlank()) throw new ResearchException(400, "title is required");
        int maxSources = ((Number) cfg.get("max_sources")).intValue();
        long maxBytes = ((Number) cfg.get("max_source_mb")).longValue() * 1024 * 1024;
        LinkedHashSet<String> urlSet = new LinkedHashSet<>();
        for (String u : (urls == null ? "" : urls).split("\\r?\\n")) {
            u = u.trim();
            if (u.isEmpty()) continue;
            if (!u.matches("(?i)^https?://\\S+$")) throw new ResearchException(400, "not an http(s) URL: " + u);
            urlSet.add(u);
        }
        List<MultipartFile> uploads = new ArrayList<>();
        if (files != null) for (MultipartFile f : files) if (f != null && !f.isEmpty()) uploads.add(f);
        for (MultipartFile f : uploads) {
            String ext = extension(f.getOriginalFilename());
            if (!EXTENSIONS.contains(ext))
                throw new ResearchException(400, "file type not accepted: " + f.getOriginalFilename() + " (PDF, ZIP, MD, TXT, CSV or JSON)");
            if (f.getSize() > maxBytes) throw new ResearchException(400, f.getOriginalFilename() + " is over " + cfg.get("max_source_mb") + " MB");
        }
        int n = urlSet.size() + uploads.size();
        if (n == 0) throw new ResearchException(400, "add at least one URL or file");
        if (n > maxSources) throw new ResearchException(400, n + " sources; at most " + maxSources + " per request ([research] max_sources)");

        String id = UUID.randomUUID().toString();
        List<Map<String, Object>> sources = new ArrayList<>();
        for (String u : urlSet) sources.add(new LinkedHashMap<>(Map.of("kind", "url", "url", u)));
        for (MultipartFile f : uploads) sources.add(storeUpload(id, f));
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id); p.put("title", title); p.put("notes", notes == null ? "" : notes.trim()); p.put("sources", sources);
        p.put("queued", true);
        bus.publish("research.submitted", null, null, p);
        await(() -> request(id) != null, 10_000);
        log.info("research: submitted '{}' ({}) with {} sources", title, id, sources.size());

        Map<String, Object> r = request(id);
        return r != null ? r : p;
    }

    /** One click releases one FIFO batch. A stale tab must not accidentally release the following batch. */
    public synchronized Map<String, Object> runNext(String first) {
        Map<String, Object> cfg = checkCanScout();
        if (Boolean.TRUE.equals(jdbc.queryForObject(
                "select exists(select 1 from research_requests where status='scouting')", Boolean.class)))
            throw new ResearchException(409, "Wait for the current research batch to finish.");
        List<String> ids = jdbc.queryForList("""
                select id::text from research_requests where status='queued' order by created_at, id limit 10""", String.class);
        if (ids.isEmpty() || !ids.get(0).equals(first))
            throw new ResearchException(409, "The research queue changed. Refresh before running another batch.");
        for (String id : ids) {
            Map<String, Object> r = request(id);
            if (r == null || !"queued".equals(r.get("status"))) continue;
            Map<String, Object> in = new LinkedHashMap<>();
            in.put("request_id", id);
            in.put("mode", "initial");
            for (String k : List.of("title", "notes", "sources")) in.put(k, r.get(k));
            for (String k : List.of("timeout_min", "max_source_mb")) in.put(k, cfg.get(k));
            startScout(id, null, in);
            bus.publish("research.started", null, null, Map.of("request_id", id));
        }
        if (!await(() -> ids.stream().noneMatch(id -> "queued".equals(request(id).get("status"))), 10_000))
            throw new ResearchException(503, "Batch dispatched. Refresh to check research status.");
        return Map.of("ids", ids);
    }

    /** Write-once: data/store/research/<request>/uploads/<sha256[:16]>/<name>, read-only. */
    private Map<String, Object> storeUpload(String requestId, MultipartFile f) throws Exception {
        Path dir = dataDir.resolve("store").resolve("research").resolve(requestId).resolve("uploads");
        Files.createDirectories(dir);
        Path tmp = Files.createTempFile(dir, "upload-", ".part");
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        long size = 0;
        try (InputStream in = f.getInputStream(); OutputStream out = Files.newOutputStream(tmp)) {
            byte[] b = new byte[1 << 20];
            int k;
            while ((k = in.read(b)) > 0) { md.update(b, 0, k); out.write(b, 0, k); size += k; }
        }
        String sha = HexFormat.of().formatHex(md.digest());
        String name = safeName(f.getOriginalFilename());
        Path dst = dir.resolve(sha.substring(0, 16)).resolve(name);
        Files.createDirectories(dst.getParent());
        if (Files.exists(dst)) Files.delete(tmp);          // same bytes, same name, same request: already stored
        else Files.move(tmp, dst);                          // never replaces
        try { Files.setPosixFilePermissions(dst, PosixFilePermissions.fromString("r--r--r--")); } catch (Exception ignored) { }
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("kind", "upload"); s.put("name", name); s.put("file_path", dst.toString()); s.put("sha256", sha); s.put("size", size);
        return s;
    }

    private static String extension(String name) {
        String n = name == null ? "" : name.toLowerCase(Locale.ROOT);
        int i = n.lastIndexOf('.');
        return i < 0 ? "" : n.substring(i + 1);
    }

    private static String safeName(String name) {
        String n = Path.of(Objects.requireNonNullElse(name, "upload.bin").replace('\\', '/')).getFileName().toString();
        n = n.replaceAll("[^A-Za-z0-9._-]+", "_").replaceAll("^[._]+", "");
        if (n.isBlank()) n = "upload.bin";
        return n.length() > 120 ? n.substring(n.length() - 120) : n;
    }

    private void startScout(String requestId, String proposalId, Map<String, Object> input) {
        String wid = "research-" + requestId + "-" + (proposalId == null ? "initial" : proposalId + "-" + System.currentTimeMillis());
        try {
            WorkflowOptions.Builder options = WorkflowOptions.newBuilder().setWorkflowId(wid).setTaskQueue(TemporalConfig.JAVA_QUEUE);
            if (proposalId == null) options.setWorkflowIdReusePolicy(
                    io.temporal.api.enums.v1.WorkflowIdReusePolicy.WORKFLOW_ID_REUSE_POLICY_REJECT_DUPLICATE);
            ResearchScoutWorkflow wf = temporal.newWorkflowStub(ResearchScoutWorkflow.class, options.build());
            WorkflowClient.start(wf::run, input);
            log.info("research: started scout workflow {}", wid);
        } catch (io.temporal.client.WorkflowExecutionAlreadyStarted existing) {
            if (proposalId != null) throw existing;
            // The previous dispatch reached Temporal before its started event was projected.
        } catch (Exception e) {
            log.error("research: could not start scout workflow {}", wid, e);
            Map<String, Object> p = new LinkedHashMap<>();
            p.put("request_id", requestId); p.put("proposal_id", proposalId); p.put("mode", input.get("mode"));
            p.put("error", "could not start the scout workflow: " + e.getMessage()); p.put("raw_tail", "");
            bus.publish("research.failed", null, null, p);
            throw new ResearchException(503, "could not start the scout: " + e.getMessage());
        }
    }

    // ------------------------------------------------------------------ decisions
    public synchronized Map<String, Object> approve(String pid) {
        Map<String, Object> pr = openProposal(pid);
        String rid = String.valueOf(pr.get("request_id"));
        Map<String, Object> req = request(rid);
        boolean confirmed = Boolean.TRUE.equals(pr.get("licence_confirmed"));
        String licence = str(pr.get("licence")).trim();
        StringBuilder notes = new StringBuilder();
        if (!confirmed)
            notes.append("LICENCE CHECK PENDING: the scout could not confirm the licence (")
                    .append(licence.isBlank() ? "none given" : licence)
                    .append("). Confirm that it allows commercial redistribution before building.\n");
        notes.append("From research request \"").append(req == null ? rid : req.get("title")).append("\" (").append(rid)
                .append("), proposal ").append(pid).append(" revision ").append(pr.get("revision"))
                .append("; scout verdict ").append(pr.get("verdict")).append(", tier guess ").append(str(pr.get("tier_guess"))).append('.');
        List<?> broken = (List<?>) pr.get("rules_broken");
        if (broken != null && !broken.isEmpty()) notes.append("\nRules at risk: ").append(String.join("; ", broken.stream().map(String::valueOf).toList()));
        List<?> risks = (List<?>) pr.get("risks");
        if (risks != null && !risks.isEmpty()) notes.append("\nRisks: ").append(String.join("; ", risks.stream().map(String::valueOf).toList()));

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("title", str(pr.get("title")));
        body.put("domain", str(pr.get("domain")).isBlank() ? "unspecified" : pr.get("domain"));
        body.put("target_tier", str(pr.get("target_tier")).isBlank() ? "HARD" : pr.get("target_tier"));
        body.put("brief", pr.get("brief"));
        body.put("notes", notes.toString());
        body.put("dataset_urls", pr.get("dataset_urls"));
        body.put("licence", licence.isBlank() ? null : licence);
        body.put("source", "research:" + rid);
        Map<String, Object> item;
        try {
            item = queue.add(body);
        } catch (QueueService.QueueException e) {
            throw new ResearchException(e.status, "queue refused the proposal: " + e.getMessage());
        }
        String qid = String.valueOf(item.get("id"));
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", pid); p.put("request_id", rid); p.put("queue_item_id", qid); p.put("title", body.get("title"));
        p.put("licence_confirmed", confirmed);
        bus.publish("proposal.approved", null, null, p);
        await(() -> "approved".equals(proposal(pid).get("status")), 10_000);
        log.info("research: approved proposal {} into queue item {}", pid, qid);
        return proposal(pid);
    }

    public synchronized Map<String, Object> comment(String pid, String comment) {
        Map<String, Object> cfg = checkCanScout();
        String text = comment == null ? "" : comment.trim();
        if (text.isBlank()) throw new ResearchException(400, "comment is required");
        Map<String, Object> pr = openProposal(pid);
        String rid = String.valueOf(pr.get("request_id"));
        Map<String, Object> req = request(rid);
        if (req == null) throw new ResearchException(404, "no research request " + rid);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("id", pid); ev.put("request_id", rid); ev.put("comment", text); ev.put("revision", pr.get("revision"));
        bus.publish("proposal.commented", null, null, ev);
        await(() -> "commented".equals(proposal(pid).get("status")), 10_000);

        Map<String, Object> prior = new LinkedHashMap<>(pr);
        for (String k : List.of("queue_status", "queue_position", "queue_family_id", "queue_item_id", "decided_at", "created_at", "error"))
            prior.remove(k);
        prior.put("created_at", String.valueOf(pr.get("created_at")));
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("request_id", rid); in.put("mode", "revise"); in.put("proposal_id", pid); in.put("proposal", prior); in.put("comment", text);
        in.put("title", req.get("title")); in.put("notes", req.get("notes")); in.put("sources", req.get("sources"));
        in.put("timeout_min", cfg.get("timeout_min")); in.put("max_source_mb", cfg.get("max_source_mb"));
        startScout(rid, pid, in);
        log.info("research: re-scouting proposal {} (revision {}) with a comment", pid, pr.get("revision"));
        return proposal(pid);
    }

    public synchronized Map<String, Object> reject(String pid, String reason) {
        Map<String, Object> pr = openProposal(pid);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("id", pid); ev.put("request_id", pr.get("request_id"));
        ev.put("reason", reason == null || reason.isBlank() ? null : reason.trim());
        bus.publish("proposal.rejected", null, null, ev);
        await(() -> "rejected".equals(proposal(pid).get("status")), 10_000);
        return proposal(pid);
    }

    // ------------------------------------------------------------------ helpers
    private static boolean await(BooleanSupplier cond, long ms) {
        long until = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < until) {
            try { if (cond.getAsBoolean()) return true; } catch (Exception ignored) { }
            try { Thread.sleep(100); } catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
        }
        try { return cond.getAsBoolean(); } catch (Exception e) { return false; }
    }

    private static boolean isUuid(String s) {
        try { UUID.fromString(s); return true; } catch (Exception e) { return false; }
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }
}
