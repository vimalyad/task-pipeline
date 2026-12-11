package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.events.EventBus;
import pipeline.events.EventStore;

import java.sql.Timestamp;
import java.time.OffsetDateTime;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The desk: one list of everything a person must do.
 *
 * Stored items come from desk.item.created events (the worker's desk.publish(): approval requests, actions a profile
 * keeps for a person, capabilities a connector lacks, human-only fields) and live in desk_items. Derived items are read
 * live from the tables that already hold human work and are never copied: instruction gates waiting for their text,
 * family holds (except a pause the person set themselves), open Micro1 review points and held swe builds. A derived
 * item clears itself once the work is done where it belongs; the desk cannot resolve it.
 *
 * Resolving a stored item only records the decision (desk.item.resolved). Approving never runs a platform action: the
 * worker runs it the next time it reaches that step, after it finds the approved record.
 */
@RestController
@RequestMapping("/api/desk")
public class DeskController {
    static final List<String> RESOLVE_TO = List.of("approved", "done", "dismissed", "open");
    static final Map<String, List<String>> STATUS_SETS = Map.of(
            "open", List.of("open"), "approved", List.of("approved"), "done", List.of("done"),
            "dismissed", List.of("dismissed"), "active", List.of("open", "approved"),
            "resolved", List.of("done", "dismissed"), "all", EventStore.DESK_STATUSES);
    /** A pause the person set themselves is not work waiting for them. */
    static final Set<String> NOT_DESK_HOLDS = Set.of("user");
    static final String STORED_COLUMNS = """
            d.id::text as id, d.source, d.kind, d.target, d.family_id, d.evidence, d.details::text as details, d.status,
            d.created_at, d.created_by, d.resolved_at, d.actor, d.note, d.history::text as history,
            f.name as family_name, f.dryrun as family_dryrun""";
    static final Pattern DERIVED_ID = Pattern.compile("^(instruction|hold|point|swe):(.+)$");
    static final Map<String, String> HOLD_TITLES = Map.of(
            "error", "Stopped after an error",
            "qc", "The quality review asked for changes",
            "design_rethink", "The design needs your decision",
            "budget", "Stopped at the spending limit",
            "usage_limit", "Waiting for the model usage limit to reset");

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final ObjectMapper om;

    public DeskController(JdbcTemplate jdbc, EventBus bus, ObjectMapper om) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.om = om;
    }

    @ExceptionHandler(Ctl.Http.class)
    public ResponseEntity<?> failed(Ctl.Http e) {
        return Ctl.err(e);
    }

    /** Timestamps as ISO instants, so stored and derived items sort together. */
    static String iso(Object o) {
        if (o == null) return null;
        if (o instanceof Timestamp ts) return ts.toInstant().toString();
        String s = String.valueOf(o);
        try { return OffsetDateTime.parse(s).toInstant().toString(); } catch (Exception e) { return s; }
    }

    private static boolean dryFamily(String familyId, Object dryFlag) {
        return Boolean.TRUE.equals(dryFlag) || (familyId != null && familyId.startsWith("dryrun-"));
    }

    // ------------------------------------------------------------------ stored items
    private Map<String, Object> stored(Map<String, Object> r) {
        Map<String, Object> m = new LinkedHashMap<>();
        String kind = Ctl.str(r.get("kind"));
        String source = Ctl.str(r.get("source"));
        String fid = r.get("family_id") == null ? null : Ctl.str(r.get("family_id"));
        m.put("id", Ctl.str(r.get("id")));
        m.put("derived", false);
        m.put("source", source);
        m.put("kind", kind);
        m.put("group", group(kind));
        m.put("title", storedTitle(kind, Ctl.str(r.get("target"))));
        m.put("target", r.get("target"));
        m.put("family_id", fid);
        m.put("family_name", r.get("family_name"));
        m.put("evidence", r.get("evidence"));
        m.put("details", Ctl.jsonMap(om, r.get("details")));
        m.put("status", r.get("status"));
        m.put("created_at", iso(r.get("created_at")));
        m.put("created_by", r.get("created_by"));
        m.put("resolved_at", iso(r.get("resolved_at")));
        m.put("actor", r.get("actor"));
        m.put("note", r.get("note"));
        Object h = Ctl.jsonValue(om, r.get("history"));
        m.put("history", h instanceof List<?> l ? l : List.of());
        m.put("link", link(source, fid, kind));
        m.put("resolve_with", "desk");
        m.put("dryrun", dryFamily(fid, r.get("family_dryrun")));
        return m;
    }

    private Map<String, Object> storedById(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("select " + STORED_COLUMNS
                + " from desk_items d left join families f on f.id = d.family_id where d.id = ?::uuid", id);
        return r.isEmpty() ? null : stored(r.get(0));
    }

    static String group(String kind) {
        int i = kind.indexOf(':');
        return i > 0 ? kind.substring(0, i) : kind;
    }

    static String storedTitle(String kind, String target) {
        String g = group(kind);
        String what = kind.length() > g.length() + 1 ? kind.substring(g.length() + 1).replace('_', ' ') : kind;
        return switch (g) {
            case "approve" -> "Approve: " + what;
            case "action" -> "Only you can do this: " + what;
            case "capability" -> "Do this by hand (the connector can't yet): " + what;
            case "human_only" -> "Write it yourself: " + what;
            default -> what.isEmpty() ? target : what;
        };
    }

    static Map<String, Object> link(String source, String familyId, String kind) {
        Map<String, Object> l = new LinkedHashMap<>();
        if (source.startsWith("swe:")) {
            l.put("page", "swe");
            l.put("id", source.substring(4));
        } else if (source.startsWith("family:") || familyId != null) {
            l.put("page", "family");
            l.put("id", familyId != null ? familyId : source.substring(7));
            if (kind.equals("instruction")) l.put("tab", "instruction");
            else if (kind.startsWith("review_point")) l.put("tab", "micro1");
        } else if (source.startsWith("platform:")) {
            l.put("page", "platform");
            l.put("id", source.substring(9));
        }
        return l;
    }

    // ------------------------------------------------------------------ derived items (read live, never stored)
    private Map<String, Object> derived(String id, String source, String kind, String title, String target, String familyId,
                                        Object familyName, Object evidence, Object since, Map<String, Object> details,
                                        String resolveWith, boolean dry) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", id);
        m.put("derived", true);
        m.put("source", source);
        m.put("kind", kind);
        m.put("group", group(kind));
        m.put("title", title);
        m.put("target", target);
        m.put("family_id", familyId);
        m.put("family_name", familyName);
        m.put("evidence", evidence == null ? "" : evidence);
        m.put("details", details);
        m.put("status", "open");
        m.put("created_at", iso(since));
        m.put("created_by", "pipeline");
        m.put("resolved_at", null);
        m.put("actor", null);
        m.put("note", null);
        m.put("history", List.of());
        m.put("link", link(source, source.startsWith("swe:") ? null : familyId, kind));
        m.put("resolve_with", resolveWith);
        m.put("dryrun", dry);
        return m;
    }

    /** Instruction gates and holds of every unfinished family. */
    @SuppressWarnings("unchecked")
    List<Map<String, Object>> holdItems() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> r : jdbc.queryForList("""
                select f.id, f.name, f.dryrun, f.holds::text as holds,
                  (select i.version from instructions i where i.family_id = f.id and i.status = 'waiting'
                    order by i.version desc limit 1) as waiting_version
                from families f
                where jsonb_array_length(coalesce(f.holds, '[]'::jsonb)) > 0
                  and coalesce(f.status, '') not in ('final', 'failed', 'dropped', 'rejected')""")) {
            String fid = Ctl.str(r.get("id"));
            boolean dry = dryFamily(fid, r.get("dryrun"));
            Object hv = Ctl.jsonValue(om, r.get("holds"));
            if (!(hv instanceof List<?> holds)) continue;
            for (Object o : holds) {
                if (!(o instanceof Map<?, ?> hm)) continue;
                Map<String, Object> h = (Map<String, Object>) hm;
                String kind = Ctl.str(h.get("kind"));
                if (kind.isEmpty() || NOT_DESK_HOLDS.contains(kind)) continue;
                String src = "family:" + fid;
                if (kind.equals("instruction")) {
                    Integer v = Ctl.intOrNull(r.get("waiting_version"));
                    String draft = v == null ? "the current draft" : "Draft " + v;
                    Map<String, Object> d = new LinkedHashMap<>();
                    d.put("version", v); d.put("hold", "instruction");
                    out.add(derived("instruction:" + fid + (v == null ? "" : ":v" + v), src, "instruction",
                            "Write the instruction for " + draft, "instruction.md (" + draft + ")", fid, r.get("name"),
                            Ctl.str(h.get("note")).isBlank() ? "The task waits for your instruction.md before its model tests."
                                    : h.get("note"), h.get("since"), d, "instruction", dry));
                } else {
                    Map<String, Object> d = new LinkedHashMap<>();
                    d.put("hold", kind);
                    out.add(derived("hold:" + fid + ":" + kind, src, "hold:" + kind,
                            HOLD_TITLES.getOrDefault(kind, "Paused: " + kind.replace('_', ' ')), fid, fid, r.get("name"),
                            h.get("note"), h.get("since"), d, "family", dry));
                }
            }
        }
        return out;
    }

    List<Map<String, Object>> pointItems() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> r : jdbc.queryForList("""
                select p.id::text as id, p.family_id, p.attempt, p.text, p.source, p.ts, f.name, f.dryrun
                from micro1_review_points p left join families f on f.id = p.family_id
                where p.status = 'open' order by p.ts""")) {
            String fid = Ctl.str(r.get("family_id"));
            String src = Ctl.str(r.get("source"));
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("attempt", r.get("attempt")); d.put("point_source", src);
            String title = switch (src) {
                case "reviewer" -> "Answer a reviewer point";
                case "qc_prompt" -> "Answer a quality review point (prompt)";
                case "qc_realism" -> "Answer a quality review point (realism)";
                case "qc_scope" -> "Answer a quality review point (scope)";
                default -> "Answer a review point";
            };
            out.add(derived("point:" + r.get("id"), "family:" + fid, "review_point:" + src, title,
                    "Attempt " + r.get("attempt"), fid, r.get("name"), r.get("text"), r.get("ts"), d, "micro1",
                    dryFamily(fid, r.get("dryrun"))));
        }
        return out;
    }

    /** swe builds whose latest build event is swe.build.held. */
    @SuppressWarnings("unchecked")
    List<Map<String, Object>> sweItems() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> r : jdbc.queryForList("""
                select distinct on (family_id) family_id, type, ts, payload::text as payload from events
                where type in ('swe.build.started', 'swe.build.held', 'swe.build.failed') and family_id is not null
                order by family_id, ts desc""")) {
            if (!"swe.build.held".equals(r.get("type"))) continue;
            String run = Ctl.str(r.get("family_id"));
            Map<String, Object> p = Ctl.jsonMap(om, r.get("payload"));
            String hold = Ctl.str(p.get("hold")).isBlank() ? "media" : Ctl.str(p.get("hold"));
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("hold", hold); d.put("pr", p.get("pr")); d.put("done", p.get("done")); d.put("warnings", p.get("warnings"));
            String taskDir = Ctl.str(p.get("task_dir"));
            out.add(derived("swe:" + run, "swe:" + run, "swe_hold:" + hold,
                    "SWE build waits for you: " + hold.replace('_', ' '), taskDir.isBlank() ? run : taskDir, run, null,
                    "The build stopped at the " + hold.replace('_', ' ') + " step, which only a person does. "
                            + "Resume it from SWE builds once that is done.", r.get("ts"), d, "swe", false));
        }
        return out;
    }

    private static boolean keep(String mode, boolean flag) {
        return switch (mode) {
            case "only" -> flag;
            case "exclude" -> !flag;
            default -> true;
        };
    }

    // ------------------------------------------------------------------ endpoints
    @GetMapping
    public Map<String, Object> list(@RequestParam(defaultValue = "open") String status,
                                    @RequestParam(required = false) String source,
                                    @RequestParam(required = false) String kind,
                                    @RequestParam(required = false) String family,
                                    @RequestParam(defaultValue = "include") String derived,
                                    @RequestParam(defaultValue = "exclude") String dryrun,
                                    @RequestParam(defaultValue = "500") int limit) {
        List<String> statuses = new ArrayList<>();
        for (String s : status.split(",")) {
            List<String> set = STATUS_SETS.get(s.trim());
            if (set == null) throw new Ctl.Http(400, "status must be one of " + new TreeSet<>(STATUS_SETS.keySet()) + " (or a comma list)");
            for (String x : set) if (!statuses.contains(x)) statuses.add(x);
        }
        for (String[] m : new String[][]{{"derived", derived}, {"dryrun", dryrun}})
            if (!List.of("include", "exclude", "only").contains(m[1])) throw new Ctl.Http(400, m[0] + " must be include, exclude or only");
        int n = Math.max(1, Math.min(limit, 2000));

        List<Map<String, Object>> all = new ArrayList<>();
        if (!derived.equals("only"))
            for (Map<String, Object> r : jdbc.queryForList("select " + STORED_COLUMNS
                    + " from desk_items d left join families f on f.id = d.family_id order by d.created_at desc limit 5000"))
                all.add(stored(r));
        if (!derived.equals("exclude")) {
            all.addAll(holdItems());
            all.addAll(pointItems());
            all.addAll(sweItems());
        }

        List<Map<String, Object>> matching = all.stream()
                .filter(m -> keep(dryrun, Boolean.TRUE.equals(m.get("dryrun"))))
                .filter(m -> source == null || source.isBlank() || Ctl.str(m.get("source")).equals(source)
                        || (source.endsWith(":") && Ctl.str(m.get("source")).startsWith(source)))
                .filter(m -> kind == null || kind.isBlank() || Ctl.str(m.get("kind")).equals(kind)
                        || Ctl.str(m.get("kind")).startsWith(kind.endsWith(":") ? kind : kind + ":"))
                .filter(m -> family == null || family.isBlank() || family.equals(m.get("family_id")))
                .toList();
        Map<String, Integer> byStatus = new LinkedHashMap<>();
        for (String s : EventStore.DESK_STATUSES) byStatus.put(s, 0);
        for (Map<String, Object> m : matching) byStatus.merge(Ctl.str(m.get("status")), 1, Integer::sum);

        List<Map<String, Object>> items = new ArrayList<>(matching.stream().filter(m -> statuses.contains(Ctl.str(m.get("status")))).toList());
        items.sort(Comparator.comparing((Map<String, Object> m) -> Ctl.str(m.get("created_at"))).reversed());
        Map<String, Integer> byGroup = new TreeMap<>();
        for (Map<String, Object> m : items) byGroup.merge(Ctl.str(m.get("group")), 1, Integer::sum);

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("total", items.size());
        out.put("counts", Map.of("by_status", byStatus, "by_group", byGroup,
                "derived", items.stream().filter(m -> Boolean.TRUE.equals(m.get("derived"))).count()));
        out.put("items", items.size() > n ? items.subList(0, n) : items);
        out.put("truncated", items.size() > n);
        return out;
    }

    @GetMapping("/{id}")
    public Map<String, Object> one(@PathVariable String id) {
        Matcher dm = DERIVED_ID.matcher(id);
        if (dm.matches()) {
            List<Map<String, Object>> all = new ArrayList<>(holdItems());
            all.addAll(pointItems());
            all.addAll(sweItems());
            return all.stream().filter(m -> id.equals(m.get("id"))).findFirst()
                    .orElseThrow(() -> new Ctl.Http(404, "no open desk item " + id + " (done already, or never there)"));
        }
        if (!isUuid(id)) throw new Ctl.Http(404, "no desk item " + id);
        Map<String, Object> m = storedById(id);
        if (m == null) throw new Ctl.Http(404, "no desk item " + id);
        return m;
    }

    private static boolean isUuid(String s) {
        try { UUID.fromString(s); return s.length() == 36; } catch (Exception e) { return false; }
    }

    private static String whereToResolve(String kind) {
        return switch (kind) {
            case "instruction" -> "Write the instruction on the task's Instruction tab (PUT /api/families/{id}/instruction); the gate clears itself.";
            case "hold" -> "Release or retry the hold on the task page (POST /api/families/{id}/release); the desk never releases holds.";
            case "point" -> "Update the point on the task's Micro1 tab (PUT /api/families/{id}/micro1/points/{pid}).";
            case "swe" -> "Do the step, then resume the build from SWE builds (POST /api/swe/resume).";
            default -> "Resolve it where it lives.";
        };
    }

    /**
     * Records a decision on a stored item: approved (approval requests only), done, dismissed, or open to reopen a done
     * or dismissed one. Nothing else happens: no platform action runs and no hold is released.
     */
    @PostMapping("/{id}/resolve")
    public synchronized ResponseEntity<?> resolve(@PathVariable String id, @RequestBody(required = false) Map<String, Object> body,
                                                  HttpServletRequest req) {
        Matcher dm = DERIVED_ID.matcher(id);
        if (dm.matches()) {
            Map<String, Object> extra = new LinkedHashMap<>();
            extra.put("derived", true);
            extra.put("resolve_at", whereToResolve(dm.group(1)));
            throw new Ctl.Http(409, "this item is read live from its own place and clears itself once the work is done there", extra);
        }
        if (!isUuid(id)) throw new Ctl.Http(404, "no desk item " + id);
        Map<String, Object> cur = storedById(id);
        if (cur == null) throw new Ctl.Http(404, "no desk item " + id);
        Map<String, Object> b = body == null ? Map.of() : body;
        String to = Ctl.str(b.get("status")).trim();
        if (!RESOLVE_TO.contains(to)) throw new Ctl.Http(400, "status must be one of " + RESOLVE_TO);
        Object noteObj = b.get("note");
        if (noteObj != null && !(noteObj instanceof String)) throw new Ctl.Http(400, "note must be text");
        String note = noteObj == null ? "" : ((String) noteObj).trim();
        if (note.length() > 2000) throw new Ctl.Http(400, "note is at most 2000 characters");
        String kind = Ctl.str(cur.get("kind"));
        String from = Ctl.str(cur.get("status"));
        if (to.equals("approved") && !kind.startsWith("approve:"))
            throw new Ctl.Http(400, "only an approval request (kind approve:...) can be approved; use done or dismissed");
        boolean allowed = switch (from) {
            case "open" -> !to.equals("open");
            case "approved" -> to.equals("done") || to.equals("dismissed");
            case "done", "dismissed" -> to.equals("open");
            default -> false;
        };
        if (!allowed) {
            Map<String, Object> extra = new LinkedHashMap<>();
            extra.put("status", from);
            throw new Ctl.Http(409, "this item is " + from + "; it cannot become " + to, extra);
        }
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("id", id); p.put("status", to); p.put("note", note); p.put("actor", Ctl.actor(req)); p.put("from", from);
        p.put("source", cur.get("source")); p.put("kind", kind); p.put("target", cur.get("target"));
        bus.publish("desk.item.resolved", (String) cur.get("family_id"), null, p);
        Ctl.await(() -> { Map<String, Object> x = storedById(id); return x != null && to.equals(x.get("status")); }, 10_000);
        Map<String, Object> out = new LinkedHashMap<>(storedById(id));
        if (to.equals("approved"))
            out.put("effect", "Recorded only. The pipeline runs " + kind.substring("approve:".length())
                    + " for this target the next time it gets to that step, then marks this item done.");
        return ResponseEntity.ok(out);
    }
}
