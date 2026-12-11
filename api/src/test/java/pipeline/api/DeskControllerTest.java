package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import pipeline.events.EventBus;
import pipeline.events.EventStore;
import pipeline.testdb.TempPostgres;

import java.time.OffsetDateTime;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/**
 * GET /api/desk and POST /api/desk/{id}/resolve on a throwaway Postgres. The event bus is a stand-in that projects each
 * event at once, the way the Kafka consumer does, and records what was published.
 */
class DeskControllerTest {
    static JdbcTemplate jdbc;
    static EventStore store;
    static final ObjectMapper OM = new ObjectMapper();
    static final List<Map<String, Object>> published = new ArrayList<>();
    static DeskController desk;

    @BeforeAll
    static void db() throws Exception {
        Assumptions.assumeTrue(TempPostgres.available(), "no PostgreSQL server binaries here");
        jdbc = TempPostgres.freshDatabase();
        store = new EventStore(jdbc, OM);
        EventBus bus = new EventBus(null, null, null, null) {
            @Override
            public Map<String, Object> publish(String type, String familyId, Integer version, Map<String, Object> payload) {
                Map<String, Object> ev = ev(type, familyId, version, payload);
                published.add(ev);
                store.apply(ev);
                return ev;
            }
        };
        desk = new DeskController(jdbc, bus, OM);
    }

    @BeforeEach
    void clean() {
        for (String t : List.of("desk_items", "families", "instructions", "micro1_review_points", "events")) jdbc.update("delete from " + t);
        published.clear();
    }

    static Map<String, Object> ev(String type, String fam, Integer version, Map<String, Object> payload) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("id", UUID.randomUUID().toString());
        ev.put("ts", OffsetDateTime.now().toString());
        ev.put("type", type);
        ev.put("family_id", fam);
        ev.put("version", version);
        ev.put("payload", payload);
        return ev;
    }

    static void apply(String type, String fam, Integer version, Map<String, Object> payload) {
        assertTrue(store.apply(ev(type, fam, version, payload)));
    }

    static void family(String id, boolean dryrun) {
        Map<String, Object> p = new LinkedHashMap<>(Map.of("name", "Task " + id, "domain", "d"));
        if (dryrun) p.put("dryrun", true);
        apply("family.created", id, null, p);
    }

    static void hold(String fam, String kind, String note) {
        apply("family.hold", fam, null, Map.of("kind", kind, "note", note));
    }

    static String deskItem(String source, String kind, String target, String fam) {
        Map<String, Object> e = ev("desk.item.created", fam, null,
                Map.of("source", source, "kind", kind, "target", target, "evidence", "e", "details", Map.of(), "reopen", false));
        assertTrue(store.apply(e));
        return String.valueOf(e.get("id"));
    }

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> items(Map<String, Object> res) {
        return (List<Map<String, Object>>) res.get("items");
    }

    static Map<String, Object> list() {
        return desk.list("open", null, null, null, "include", "exclude", 500);
    }

    static Set<String> ids(Map<String, Object> res) {
        Set<String> out = new TreeSet<>();
        for (Map<String, Object> m : items(res)) out.add(String.valueOf(m.get("id")));
        return out;
    }

    static int status(Runnable r) {
        try { r.run(); return 200; } catch (Ctl.Http e) { return e.status; }
    }

    // ------------------------------------------------------------------ derived items
    @Test
    void derivedItemsComeFromHoldsGatesPointsAndHeldSweBuilds() {
        family("fam-a", false);
        apply("instruction.requested", "fam-a", 2, Map.of("facts_md", "- fact"));
        hold("fam-a", "instruction", "write it");
        hold("fam-a", "qc", "quality review asked for changes");
        hold("fam-a", "user", "paused by you");
        family("fam-b", false);
        apply("micro1.point", "fam-b", null, Map.of("id", "6f1d1c9e-1111-4111-8111-111111111111", "attempt", 1,
                "text", "the instruction leaks the answer", "source", "reviewer", "status", "open"));
        apply("micro1.point", "fam-b", null, Map.of("id", "6f1d1c9e-2222-4222-8222-222222222222", "attempt", 1,
                "text", "done already", "source", "qc_scope", "status", "addressed"));
        apply("swe.build.started", "swe-o__r-1", null, Map.of("pr", "o/r#1"));
        apply("swe.build.held", "swe-o__r-1", null, Map.of("hold", "media", "task_dir", "/data/swe/o__r-1", "pr", "o/r#1"));
        apply("swe.build.held", "swe-o__r-2", null, Map.of("hold", "media", "task_dir", "/x"));
        apply("swe.build.started", "swe-o__r-2", null, Map.of("pr", "o/r#2", "resume", true));

        Map<String, Object> res = list();
        assertEquals(Set.of("hold:fam-a:qc", "instruction:fam-a:v2", "point:6f1d1c9e-1111-4111-8111-111111111111", "swe:swe-o__r-1"), ids(res));
        Map<String, Map<String, Object>> by = new HashMap<>();
        for (Map<String, Object> m : items(res)) by.put(String.valueOf(m.get("id")), m);
        Map<String, Object> gate = by.get("instruction:fam-a:v2");
        assertEquals(true, gate.get("derived"));
        assertEquals("family:fam-a", gate.get("source"));
        assertEquals("instruction", gate.get("kind"));
        assertEquals("Write the instruction for Draft 2", gate.get("title"));
        assertEquals(Map.of("page", "family", "id", "fam-a", "tab", "instruction"), gate.get("link"));
        assertEquals("instruction", gate.get("resolve_with"));
        Map<String, Object> point = by.get("point:6f1d1c9e-1111-4111-8111-111111111111");
        assertEquals("review_point:reviewer", point.get("kind"));
        assertEquals("the instruction leaks the answer", point.get("evidence"));
        assertEquals("micro1", ((Map<?, ?>) point.get("link")).get("tab"));
        Map<String, Object> swe = by.get("swe:swe-o__r-1");
        assertEquals("swe_hold:media", swe.get("kind"));
        assertEquals("/data/swe/o__r-1", swe.get("target"));
        assertEquals(Map.of("page", "swe", "id", "swe-o__r-1"), swe.get("link"));
        assertEquals("hold:qc", by.get("hold:fam-a:qc").get("kind"));
    }

    @Test
    void finishedFamiliesAndStaleGatesAreLeftOut() {
        family("fam-c", false);
        apply("instruction.requested", "fam-c", 1, Map.of());   // a waiting row with no instruction hold: an abandoned gate
        family("fam-d", false);
        hold("fam-d", "error", "boom");
        apply("family.stage", "fam-d", null, Map.of("stage", "done", "status", "dropped"));
        assertTrue(items(list()).isEmpty());
    }

    @Test
    void dryRunFamiliesAreHiddenUnlessAskedFor() {
        family("dryrun-x", true);
        hold("dryrun-x", "error", "boom");
        deskItem("family:dryrun-x", "approve:upload", "/t", "dryrun-x");
        assertTrue(items(list()).isEmpty());
        assertEquals(2, items(desk.list("open", null, null, null, "include", "include", 500)).size());
        assertEquals(2, items(desk.list("open", null, null, null, "include", "only", 500)).size());
    }

    @Test
    void derivedStateIsNeverCopiedIntoTheDeskTable() {
        family("fam-e", false);
        hold("fam-e", "budget", "cap");
        list();
        assertEquals(0, jdbc.queryForObject("select count(*) from desk_items", Integer.class));
        apply("family.released", "fam-e", null, Map.of("kind", "budget"));
        assertTrue(items(list()).isEmpty());
    }

    // ------------------------------------------------------------------ filters and counts
    @Test
    void filtersByStatusSourceKindFamilyAndDerived() {
        family("fam-f", false);
        hold("fam-f", "error", "boom");
        String a = deskItem("family:fam-f", "approve:upload", "/t", "fam-f");
        String b = deskItem("platform:helix", "capability:claim", "idea-1", null);
        String c = deskItem("swe:swe-o__r-3", "human_only:instruction.md", "/s", "swe-o__r-3");
        desk.resolve(b, Map.of("status", "dismissed"), null);

        assertEquals(Set.of(a, c, "hold:fam-f:error"), ids(list()));
        assertEquals(Set.of(b), ids(desk.list("dismissed", null, null, null, "include", "exclude", 500)));
        assertEquals(Set.of(a, b, c, "hold:fam-f:error"), ids(desk.list("all", null, null, null, "include", "exclude", 500)));
        assertEquals(Set.of(a, b, c), ids(desk.list("open,dismissed", null, null, null, "exclude", "exclude", 500)));
        assertEquals(Set.of("hold:fam-f:error"), ids(desk.list("open", null, null, null, "only", "exclude", 500)));
        assertEquals(Set.of(a), ids(desk.list("open", null, "approve", null, "include", "exclude", 500)));
        assertEquals(Set.of(a), ids(desk.list("open", null, "approve:upload", null, "include", "exclude", 500)));
        assertEquals(Set.of("hold:fam-f:error"), ids(desk.list("open", null, "hold", null, "include", "exclude", 500)));
        assertEquals(Set.of(c), ids(desk.list("open", "swe:", null, null, "include", "exclude", 500)));
        assertEquals(Set.of(a, "hold:fam-f:error"), ids(desk.list("open", "family:fam-f", null, null, "include", "exclude", 500)));
        assertEquals(Set.of(a, "hold:fam-f:error"), ids(desk.list("open", null, null, "fam-f", "include", "exclude", 500)));
        Map<String, Object> res = list();
        Map<?, ?> counts = (Map<?, ?>) res.get("counts");
        assertEquals(3, ((Map<?, ?>) counts.get("by_status")).get("open"));
        assertEquals(1, ((Map<?, ?>) counts.get("by_status")).get("dismissed"));
        assertEquals(1L, counts.get("derived"));
        assertEquals(1, items(desk.list("all", null, null, null, "include", "exclude", 1)).size());
        assertEquals(400, status(() -> desk.list("later", null, null, null, "include", "exclude", 500)));
        assertEquals(400, status(() -> desk.list("open", null, null, null, "maybe", "exclude", 500)));
    }

    // ------------------------------------------------------------------ resolve
    @Test
    void approvingOnlyRecordsTheDecision() {
        family("fam-g", false);
        hold("fam-g", "qc", "changes");
        String id = deskItem("family:fam-g", "approve:submit", "task-ref", "fam-g");
        ResponseEntity<?> r = desk.resolve(id, Map.of("status", "approved", "note", "go ahead"), null);
        assertEquals(200, r.getStatusCode().value());
        Map<?, ?> body = (Map<?, ?>) r.getBody();
        assertEquals("approved", body.get("status"));
        assertEquals("go ahead", body.get("note"));
        assertEquals("human (dashboard)", body.get("actor"));
        assertTrue(String.valueOf(body.get("effect")).startsWith("Recorded only."));
        assertEquals(1, published.size());
        assertEquals("desk.item.resolved", published.get(0).get("type"));
        // the hold of the same family is untouched: approving never releases anything
        assertEquals("qc", jdbc.queryForObject("select holds->0->>'kind' from families where id='fam-g'", String.class));
        assertEquals(1, jdbc.queryForObject("select jsonb_array_length(holds) from families where id='fam-g'", Integer.class));
        assertEquals("done", ((Map<?, ?>) desk.resolve(id, Map.of("status", "done"), null).getBody()).get("status"));
    }

    @Test
    void resolveValidatesStatusNoteKindAndTransition() {
        String ap = deskItem("family:f", "approve:upload", "/t", "f");
        String act = deskItem("family:f", "action:dispute", "ref", "f");
        assertEquals(400, status(() -> desk.resolve(ap, Map.of("status", "maybe"), null)));
        assertEquals(400, status(() -> desk.resolve(ap, Map.of(), null)));
        assertEquals(400, status(() -> desk.resolve(ap, null, null)));
        assertEquals(400, status(() -> desk.resolve(ap, Map.of("status", "done", "note", 5), null)));
        assertEquals(400, status(() -> desk.resolve(ap, Map.of("status", "done", "note", "x".repeat(2001)), null)));
        assertEquals(400, status(() -> desk.resolve(act, Map.of("status", "approved"), null)));
        assertEquals(409, status(() -> desk.resolve(ap, Map.of("status", "open"), null)));
        assertEquals(200, status(() -> desk.resolve(ap, Map.of("status", "approved"), null)));
        assertEquals(409, status(() -> desk.resolve(ap, Map.of("status", "approved"), null)));
        assertEquals(409, status(() -> desk.resolve(ap, Map.of("status", "open"), null)));
        assertEquals(200, status(() -> desk.resolve(ap, Map.of("status", "dismissed", "note", "changed my mind"), null)));
        assertEquals(409, status(() -> desk.resolve(ap, Map.of("status", "done"), null)));
        assertEquals(200, status(() -> desk.resolve(ap, Map.of("status", "open"), null)));
        assertEquals("open", desk.one(ap).get("status"));
        assertEquals(404, status(() -> desk.resolve(UUID.randomUUID().toString(), Map.of("status", "done"), null)));
        assertEquals(404, status(() -> desk.resolve("nonsense", Map.of("status", "done"), null)));
        assertEquals(404, status(() -> desk.one("nonsense")));
    }

    @Test
    void derivedItemsCannotBeResolvedOnTheDesk() {
        family("fam-h", false);
        apply("instruction.requested", "fam-h", 1, Map.of());
        hold("fam-h", "instruction", "write it");
        hold("fam-h", "error", "boom");
        for (String id : List.of("instruction:fam-h:v1", "hold:fam-h:error", "point:6f1d1c9e-1111-4111-8111-111111111111", "swe:swe-x")) {
            try {
                desk.resolve(id, Map.of("status", "done"), null);
                fail("resolved a derived item " + id);
            } catch (Ctl.Http e) {
                assertEquals(409, e.status);
                assertEquals(true, e.extra.get("derived"));
                assertNotNull(e.extra.get("resolve_at"));
            }
        }
        assertTrue(published.isEmpty());
        assertEquals(2, jdbc.queryForObject("select jsonb_array_length(holds) from families where id='fam-h'", Integer.class));
        assertEquals("waiting", jdbc.queryForObject("select status from instructions where family_id='fam-h'", String.class));
        assertEquals("instruction:fam-h:v1", desk.one("instruction:fam-h:v1").get("id"));
        assertEquals(404, status(() -> desk.one("hold:fam-h:budget")));
    }

    @Test
    void anMcpActorIsRecorded() {
        String id = deskItem("family:f", "approve:claim", "idea-7", "f");
        jakarta.servlet.http.HttpServletRequest r = (jakarta.servlet.http.HttpServletRequest) java.lang.reflect.Proxy.newProxyInstance(
                getClass().getClassLoader(), new Class<?>[]{jakarta.servlet.http.HttpServletRequest.class},
                (proxy, method, args) -> method.getName().equals("getHeader") && "X-Actor".equals(args[0]) ? "mcp:test-client" : null);
        desk.resolve(id, Map.of("status", "dismissed", "note", "not now (via MCP (test-client))"), r);
        assertEquals("mcp:test-client", desk.one(id).get("actor"));
    }
}
