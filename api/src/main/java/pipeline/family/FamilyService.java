package pipeline.family;

import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowExecutionAlreadyStarted;
import io.temporal.client.WorkflowOptions;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;
import pipeline.TemporalConfig;
import pipeline.events.EventBus;
import pipeline.profile.LadderSpec;
import pipeline.profile.ProfileService;
import pipeline.settings.StageConfigService;
import pipeline.workflow.TaskFamilyWorkflow;

import java.io.InputStream;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Creates task families: stores datasets, starts the Temporal workflow, then publishes family.created (G14: in that order,
 *  so a family never exists without a workflow). Shared by POST /api/families, the approach queue and the internal dry run. */
@Service
public class FamilyService {
    private static final Logger log = LoggerFactory.getLogger(FamilyService.class);
    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final WorkflowClient temporal;
    private final StageConfigService stages;
    private final ProfileService profiles;
    private final Path dataDir;
    private final Path configDir;

    public record Created(String id, boolean paused) { }

    private final com.fasterxml.jackson.databind.ObjectMapper om;

    public FamilyService(JdbcTemplate jdbc, EventBus bus, WorkflowClient temporal, StageConfigService stages, ProfileService profiles,
                         com.fasterxml.jackson.databind.ObjectMapper om,
                         @Value("${pipeline.data-dir}") String dataDir, @Value("${pipeline.config-dir}") String configDir) {
        this.om = om;
        this.jdbc = jdbc;
        this.bus = bus;
        this.temporal = temporal;
        this.stages = stages;
        this.profiles = profiles;
        this.dataDir = Path.of(dataDir);
        this.configDir = Path.of(configDir);
    }

    /**
     * @param brief       the approach text given to the design agent
     * @param datasetUrls URLs the agent downloads itself (each becomes a dataset.stored event)
     * @param extra       additional workflow-input keys (never overrides the standard ones); may be null
     */
    public Created create(String name, String domain, String brief, String targetTier, List<String> datasetUrls,
                          String licence, String notes, List<MultipartFile> files, Map<String, Object> extra) throws Exception {
        licence = licence == null ? "" : licence;
        notes = notes == null ? "" : notes;
        targetTier = targetTier == null || targetTier.isBlank() ? "HARD" : targetTier.trim().toUpperCase(Locale.ROOT);
        if (!Set.of("EASY", "MEDIUM", "HARD").contains(targetTier)) throw new IllegalArgumentException("target_tier must be EASY, MEDIUM or HARD");
        boolean dry = extra != null && extra.get("dryrun") instanceof Map<?, ?>;
        String qid = extra == null || extra.get("queue_item_id") == null ? null : String.valueOf(extra.get("queue_item_id"));
        // Queue starts get an id derived from the item, so a retried start finds the same workflow (idempotent).
        String suffix = qid != null ? qid.replace("-", "").substring(0, 8) : UUID.randomUUID().toString().substring(0, 6);
        String id = (dry ? "dryrun-" : "") + slug(name).replaceFirst("^dryrun-", "") + "-" + suffix;
        List<Map<String, Object>> datasets = new ArrayList<>();
        if (files != null) for (MultipartFile f : files) if (!f.isEmpty()) datasets.add(storeDataset(f, licence, notes));
        if (datasetUrls != null) for (String url : datasetUrls) {
            if (url == null || url.isBlank()) continue;
            url = url.trim();
            Map<String, Object> d = new LinkedHashMap<>(Map.of("id", "url-" + Integer.toHexString(url.hashCode()), "name", url,
                    "source_url", url, "licence", licence, "notes", notes + " (download it yourself)", "size", 0));
            bus.publish("dataset.stored", null, null, d);
            datasets.add(d);
        }
        boolean paused = "true".equals(setting("global_paused"));
        Map<String, Object> input = new LinkedHashMap<>();
        input.put("family_id", id); input.put("name", name); input.put("domain", domain); input.put("brief", brief);
        input.put("datasets", datasets); input.put("target_tier", targetTier);
        input.put("licence", licence); input.put("notes", notes);
        input.put("dataset_urls", datasetUrls == null ? List.of() : datasetUrls.stream().filter(u -> u != null && !u.isBlank()).map(String::trim).toList());
        // Stage engines/models and hardening rounds are snapshotted here, so later settings edits never change a running family.
        Map<String, Object> eff = stages.effective();
        input.put("stages", eff.get("stages"));
        input.put("stages_version", eff.get("version"));
        input.put("hardening_rounds", eff.get("hardening_rounds"));
        input.put("hardening_mode", eff.get("hardening_mode"));
        input.put("max_revisions", eff.get("hardening_rounds"));
        input.put("max_build_repairs", (int) tomlNumber("max_build_repairs", 2));
        input.put("oracle_runs", (int) tomlNumber("oracle_runs", 3));
        input.put("qc", qcSettings());
        input.put("start_paused", paused);
        // G30: author and task_id are human input, empty until a human fills them (PUT /api/families/{id}/author).
        input.put("author", new LinkedHashMap<>(Map.of("name", "", "email", "", "task_id", "")));
        if (extra != null) extra.forEach((k, v) -> { if (v != null) input.putIfAbsent(k, v); });
        if (!dry) { input.remove("dryrun"); input.remove("timeouts"); }
        else for (String k : List.of("hardening_rounds", "hardening_mode", "max_build_repairs", "oracle_runs"))
            if (extra.get(k) != null) { input.put(k, extra.get(k)); if (k.equals("hardening_rounds")) input.put("max_revisions", extra.get(k)); }
        // The pin goes into the input, so the workflow runs the pinned profile's ladder and tier rules (and replays them).
        input.remove("profile");
        Pin pin = pinProfile(id);
        if (pin.input() != null) input.put("profile", pin.input());
        TaskFamilyWorkflow wf = temporal.newWorkflowStub(TaskFamilyWorkflow.class, WorkflowOptions.newBuilder()
                .setWorkflowId("family-" + id).setTaskQueue(TemporalConfig.JAVA_QUEUE).build());
        try {
            WorkflowClient.start(wf::run, input);
        } catch (WorkflowExecutionAlreadyStarted e) {
            log.warn("family {}: workflow already started (retried create); publishing family.created again (idempotent)", id);
        }
        bus.publish("family.created", id, null, input);
        try {
            bus.publish("family.profile", id, null, pin.event());
        } catch (Exception e) {
            log.warn("family {}: family.profile not published: {}", id, e.toString());
        }
        return new Created(id, paused);
    }

    /** event: the family.profile payload; input: the workflow's {@code profile} input {id, sha256, ladder}, null when not pinned. */
    record Pin(Map<String, Object> event, Map<String, Object> input) { }

    /**
     * The profile (and its content hash) a new family starts with, and the ladder the workflow runs from it. Never fails the
     * create: a family that could not be pinned (the profile does not load, or the workflow cannot run its ladder) keeps
     * NULL and is treated like the families from before profiles (the built-in ladder and tier rules).
     */
    Pin pinProfile(String id) {
        Map<String, Object> p = new LinkedHashMap<>();
        try {
            ProfileService.Loaded pin = profiles.pin(profiles.defaultProfile());
            Map<String, Object> in = new LinkedHashMap<>();
            in.put("id", pin.id());
            in.put("sha256", pin.sha256());
            in.put("ladder", LadderSpec.fromProfile(pin.data()));
            p.put("profile_id", pin.id());
            p.put("profile_sha256", pin.sha256());
            return new Pin(p, in);
        } catch (Exception e) {
            log.warn("family {}: profile {} not pinned: {}", id, profiles.defaultProfile(), e.toString());
            p.put("profile_id", null);
            p.put("requested", profiles.defaultProfile());
            p.put("error", e.toString());
            return new Pin(p, null);
        }
    }

    /**
     * Continues a finished family (final or failed, not legacy, not dropped) in a new workflow run with the same workflow id
     * ("family-<id>"), so signals and queries keep working. The input is the family's original input (families.approach)
     * plus {@code continuation} (the state of the previous run), the per-family stage overrides, the current global pause,
     * and {@code extra} (rework: {...} for a Micro1 rework, or start_action: {action: "use_version", ...}).
     * Never creates a new family. Throws IllegalStateException when the family cannot be continued.
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> continueFamily(String id, String kind, Map<String, Object> extra) throws Exception {
        List<Map<String, Object>> rows = jdbc.queryForList("""
                select approach::text as approach, status, best_version, tier, legacy, dryrun, stage_overrides::text as overrides
                from families where id=?""", id);
        if (rows.isEmpty()) throw new IllegalStateException("no family " + id);
        Map<String, Object> f = rows.get(0);
        if (Boolean.TRUE.equals(f.get("legacy")) || id.startsWith("legacy-"))
            throw new IllegalStateException("family " + id + " is an imported (legacy) family: its versions live outside the pipeline");
        String st = String.valueOf(f.get("status"));
        if (!Set.of("final", "failed").contains(st))
            throw new IllegalStateException("family " + id + " is " + st + "; only a final or failed family can be continued");
        Map<String, Object> input = om.readValue(String.valueOf(f.get("approach")), Map.class);
        Map<String, Object> overrides = new LinkedHashMap<>();
        try { overrides = om.readValue(String.valueOf(f.get("overrides")), Map.class); } catch (Exception ignored) { }
        Map<String, Object> cont = new LinkedHashMap<>();
        cont.put("version", maxVersion(id));
        cont.put("best_version", f.get("best_version") == null ? 0 : f.get("best_version"));
        cont.put("best_tier", f.get("tier") == null ? "NONE" : f.get("tier"));
        cont.put("revisions", jdbc.queryForObject("select count(*) from events where family_id=? and type='family.revision'", Integer.class, id));
        Map<String, Object> ins = new LinkedHashMap<>();
        for (Map<String, Object> r : jdbc.queryForList("select version, sha256 from instructions where family_id=? and status='submitted' order by version", id))
            ins.put("v" + r.get("version"), String.valueOf(r.get("sha256")));
        cont.put("instructions", ins);
        Map<String, Object> lad = new LinkedHashMap<>();
        for (Map<String, Object> r : jdbc.queryForList("select version, counts::text as counts from versions where family_id=? and counts is not null order by version", id)) {
            try { lad.put("v" + r.get("version"), om.readValue(String.valueOf(r.get("counts")), Map.class)); } catch (Exception ignored) { }
        }
        cont.put("ladders", lad);
        cont.put("previous_status", st);
        input.put("continuation", cont);
        input.put("stage_overrides", overrides);
        input.put("start_paused", "true".equals(setting("global_paused")));
        input.remove("rework");
        input.remove("start_action");
        if (extra != null) input.putAll(extra);
        boolean dry = id.startsWith("dryrun-") && input.get("dryrun") instanceof Map<?, ?>;
        if (!dry) { input.remove("dryrun"); input.remove("timeouts"); }
        TaskFamilyWorkflow wf = temporal.newWorkflowStub(TaskFamilyWorkflow.class, WorkflowOptions.newBuilder()
                .setWorkflowId("family-" + id).setTaskQueue(TemporalConfig.JAVA_QUEUE).build());
        WorkflowClient.start(wf::run, input);   // WorkflowExecutionAlreadyStarted if a run is still open
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("kind", kind);
        p.put("stage", "rework".equals(kind) ? "rework" : "continued");
        p.put("from_version", cont.get("version"));
        p.put("previous_status", st);
        if (extra != null && extra.get("queue_item_id") != null) p.put("queue_item_id", extra.get("queue_item_id"));
        if (extra != null && extra.get("rework") instanceof Map<?, ?> rw) p.put("attempt", ((Map<String, Object>) rw).get("attempt"));
        if (extra != null && extra.get("start_action") instanceof Map<?, ?> sa) p.put("start_action", sa);
        bus.publish("family.continued", id, null, p);
        log.info("family {}: continued ({}) from v{}", id, kind, cont.get("version"));
        return p;
    }

    /** The highest version number known for a family: projections and working folders (data/tasks/<id>/v<N>). */
    public int maxVersion(String id) {
        Integer v = jdbc.queryForObject("select max(version) from versions where family_id=?", Integer.class, id);
        int max = v == null ? 0 : v;
        try (var s = Files.newDirectoryStream(dataDir.resolve("tasks").resolve(id), "v*")) {
            for (Path p : s) {
                String n = p.getFileName().toString().substring(1);
                if (n.matches("[0-9]+")) max = Math.max(max, Integer.parseInt(n));
            }
        } catch (Exception ignored) { }
        return max;
    }

    private Map<String, Object> storeDataset(MultipartFile f, String licence, String notes) throws Exception {
        Path tmp = Files.createTempFile(dataDir, "upload-", ".part");
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (InputStream in = f.getInputStream(); var out = Files.newOutputStream(tmp)) {
            byte[] b = new byte[1 << 20];
            int n;
            while ((n = in.read(b)) > 0) { md.update(b, 0, n); out.write(b, 0, n); }
        }
        String sha = HexFormat.of().formatHex(md.digest());
        String fname = Path.of(Objects.requireNonNullElse(f.getOriginalFilename(), "dataset.bin")).getFileName().toString();
        Path dst = dataDir.resolve("store").resolve("datasets").resolve(sha).resolve(fname);
        Files.createDirectories(dst.getParent());
        if (Files.exists(dst)) Files.delete(tmp); else Files.move(tmp, dst);
        Map<String, Object> d = new LinkedHashMap<>(Map.of("id", sha.substring(0, 16), "name", fname, "path", dst.toString(), "sha256", sha,
                "size", Files.size(dst), "licence", licence, "notes", notes));
        bus.publish("dataset.stored", null, null, d);
        return d;
    }

    public String setting(String key) {
        List<String> v = jdbc.queryForList("select value from settings where key=?", String.class, key);
        return v.isEmpty() ? null : v.get(0);
    }

    /** The [qc] table of pipeline.toml: enabled, model, timeout_min, block_on. */
    public Map<String, Object> qcSettings() {
        Map<String, Object> q = new LinkedHashMap<>();
        q.put("enabled", true); q.put("model", "gpt-6.1-sol"); q.put("timeout_min", 45); q.put("block_on", List.of("FAIL", "HOLD"));
        try {
            Matcher sec = Pattern.compile("(?ms)^\\[qc\\][ \\t]*$(.*?)(?=^\\[|\\z)").matcher(Files.readString(configDir.resolve("pipeline.toml")));
            if (!sec.find()) return q;
            String s = sec.group(1);
            Matcher m = Pattern.compile("(?m)^\\s*enabled\\s*=\\s*(true|false)").matcher(s);
            if (m.find()) q.put("enabled", Boolean.parseBoolean(m.group(1)));
            m = Pattern.compile("(?m)^\\s*model\\s*=\\s*\"([^\"]*)\"").matcher(s);
            if (m.find()) q.put("model", m.group(1));
            m = Pattern.compile("(?m)^\\s*timeout_min\\s*=\\s*([0-9.]+)").matcher(s);
            if (m.find()) q.put("timeout_min", (int) Double.parseDouble(m.group(1)));
            m = Pattern.compile("(?m)^\\s*block_on\\s*=\\s*\\[([^\\]]*)\\]").matcher(s);
            if (m.find()) {
                List<String> b = new ArrayList<>();
                Matcher w = Pattern.compile("\"([A-Za-z_]+)\"").matcher(m.group(1));
                while (w.find()) b.add(w.group(1).toUpperCase(Locale.ROOT));
                q.put("block_on", b);
            }
        } catch (Exception ignored) { }
        return q;
    }

    /** [dryrun] enabled = true in pipeline.toml: the internal dry-run API and the dry-run-only scheduler are on. */
    public boolean dryrunEnabled() {
        return "true".equals(tomlValue("dryrun", "enabled"));
    }

    /** A scalar from one [section] of pipeline.toml (strings unquoted), or null. */
    public String tomlValue(String section, String key) {
        try {
            Matcher sec = Pattern.compile("(?ms)^\\[" + Pattern.quote(section) + "\\][ \\t]*$(.*?)(?=^\\[|\\z)")
                    .matcher(Files.readString(configDir.resolve("pipeline.toml")));
            if (!sec.find()) return null;
            Matcher m = Pattern.compile("(?m)^\\s*" + Pattern.quote(key) + "\\s*=\\s*(\"([^\"]*)\"|[^#\\s]+)").matcher(sec.group(1));
            if (!m.find()) return null;
            return m.group(2) != null ? m.group(2) : m.group(1);
        } catch (Exception e) {
            return null;
        }
    }

    public double tomlNumber(String key, double dflt) {
        try {
            Matcher m = Pattern.compile("(?m)^\\s*" + key + "\\s*=\\s*([0-9.]+)").matcher(Files.readString(configDir.resolve("pipeline.toml")));
            return m.find() ? Double.parseDouble(m.group(1)) : dflt;
        } catch (Exception e) {
            return dflt;
        }
    }

    public static String slug(String s) {
        String x = s.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9]+", "-").replaceAll("(^-|-$)", "");
        return x.isEmpty() ? "family" : x.substring(0, Math.min(40, x.length())).replaceAll("-$", "");
    }
}
