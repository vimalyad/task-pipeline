package pipeline.events;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import pipeline.testdb.TempPostgres;

import java.time.OffsetDateTime;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** desk.item.created / desk.item.resolved projected into desk_items, on a throwaway Postgres with every migration. */
class DeskProjectionTest {
    static JdbcTemplate jdbc;
    static EventStore store;
    static final ObjectMapper OM = new ObjectMapper();

    @BeforeAll
    static void db() throws Exception {
        Assumptions.assumeTrue(TempPostgres.available(), "no PostgreSQL server binaries here");
        jdbc = TempPostgres.freshDatabase();
        store = new EventStore(jdbc, OM);
    }

    @BeforeEach
    void clean() {
        jdbc.update("delete from desk_items");
    }

    static Map<String, Object> event(String type, String fam, Map<String, Object> payload) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("id", UUID.randomUUID().toString());
        ev.put("ts", OffsetDateTime.now().toString());
        ev.put("type", type);
        ev.put("family_id", fam);
        ev.put("version", null);
        ev.put("payload", payload);
        return ev;
    }

    static Map<String, Object> created(String source, String kind, String target) {
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("source", source); p.put("kind", kind); p.put("target", target); p.put("evidence", "why");
        p.put("details", Map.of("args", List.of(target))); p.put("reopen", false); p.put("actor", "pipeline");
        return p;
    }

    static String create(String fam, Map<String, Object> p) {
        Map<String, Object> ev = event("desk.item.created", fam, p);
        assertTrue(store.apply(ev));
        return String.valueOf(ev.get("id"));
    }

    static void resolve(String id, String status, String actor) {
        assertTrue(store.apply(event("desk.item.resolved", null, Map.of("id", id, "status", status, "note", "n", "actor", actor))));
    }

    static Map<String, Object> row(String source, String kind, String target) {
        return jdbc.queryForMap("select id::text as id, status, family_id, evidence, details::text as details, actor, note, resolved_at, "
                + "jsonb_array_length(history) as steps from desk_items where source=? and kind=? and target=?", source, kind, target);
    }

    static int count() {
        return jdbc.queryForObject("select count(*) from desk_items", Integer.class);
    }

    @Test
    void createInsertsOneOpenItemWithTheEventIdAndFamily() throws Exception {
        String id = create("fam-1", created("family:fam-1", "approve:upload", "/tmp/task"));
        Map<String, Object> r = row("family:fam-1", "approve:upload", "/tmp/task");
        assertEquals(id, r.get("id"));
        assertEquals("open", r.get("status"));
        assertEquals("fam-1", r.get("family_id"));
        assertEquals("why", r.get("evidence"));
        assertEquals(Map.of("args", List.of("/tmp/task")), OM.readValue(String.valueOf(r.get("details")), Map.class));
        assertEquals(1, ((Number) r.get("steps")).intValue());
    }

    @Test
    void familyComesFromTheSourceWhenTheEventHasNone() {
        create(null, created("family:fam-2", "action:dispute", "ref"));
        assertEquals("fam-2", row("family:fam-2", "action:dispute", "ref").get("family_id"));
        create(null, created("platform:helix", "capability:claim", "idea-1"));
        assertNull(row("platform:helix", "capability:claim", "idea-1").get("family_id"));
    }

    @Test
    void createIsIdempotentPerSourceKindAndTarget() {
        String first = create("f", created("family:f", "approve:submit", "ref"));
        create("f", created("family:f", "approve:submit", "ref"));
        Map<String, Object> again = created("family:f", "approve:submit", "ref");
        again.put("reopen", true);   // reopen only touches done items
        create("f", again);
        assertEquals(1, count());
        assertEquals(first, row("family:f", "approve:submit", "ref").get("id"));
        create("f", created("family:f", "approve:submit", "other-ref"));
        create("f", created("swe:f", "approve:submit", "ref"));
        create("f", created("family:f", "approve:upload", "ref"));
        assertEquals(4, count());
    }

    @Test
    void aRepeatNeverReopensAResolvedItemUnlessAskedTo() {
        String id = create("f", created("family:f", "human_only:instruction.md", "/t"));
        resolve(id, "done", "human (dashboard)");
        create("f", created("family:f", "human_only:instruction.md", "/t"));
        assertEquals("done", row("family:f", "human_only:instruction.md", "/t").get("status"));

        String ap = create("f", created("family:f", "approve:upload", "/t"));
        resolve(ap, "approved", "human (dashboard)");
        resolve(ap, "done", "pipeline");
        Map<String, Object> again = created("family:f", "approve:upload", "/t");
        again.put("reopen", true);
        create("f", again);
        Map<String, Object> r = row("family:f", "approve:upload", "/t");
        assertEquals("open", r.get("status"));
        assertEquals(ap, r.get("id"));
        assertNull(r.get("resolved_at"));
        assertNull(r.get("actor"));
        assertEquals(4, ((Number) r.get("steps")).intValue());   // asked, approved, done, asked again

        String dis = create("f", created("family:f", "approve:claim", "idea"));
        resolve(dis, "dismissed", "human (dashboard)");
        Map<String, Object> ask = created("family:f", "approve:claim", "idea");
        ask.put("reopen", true);
        create("f", ask);
        assertEquals("dismissed", row("family:f", "approve:claim", "idea").get("status"));
    }

    @Test
    void resolveFollowsTheAllowedTransitions() {
        String id = create("f", created("family:f", "approve:submit", "ref"));
        resolve(id, "approved", "human (dashboard)");
        Map<String, Object> r = row("family:f", "approve:submit", "ref");
        assertEquals("approved", r.get("status"));
        assertEquals("human (dashboard)", r.get("actor"));
        assertNotNull(r.get("resolved_at"));
        resolve(id, "approved", "x");        // approved -> approved: ignored
        resolve(id, "open", "x");            // approved -> open: ignored
        assertEquals("human (dashboard)", row("family:f", "approve:submit", "ref").get("actor"));
        resolve(id, "done", "pipeline");
        assertEquals("done", row("family:f", "approve:submit", "ref").get("status"));
        resolve(id, "dismissed", "x");       // done -> dismissed: ignored
        assertEquals("done", row("family:f", "approve:submit", "ref").get("status"));
        resolve(id, "open", "human (dashboard)");
        r = row("family:f", "approve:submit", "ref");
        assertEquals("open", r.get("status"));
        assertNull(r.get("resolved_at"));
    }

    @Test
    void onlyApprovalRequestsCanBeApproved() {
        String id = create("f", created("family:f", "action:dispute", "ref"));
        resolve(id, "approved", "human (dashboard)");
        assertEquals("open", row("family:f", "action:dispute", "ref").get("status"));
        resolve(id, "dismissed", "human (dashboard)");
        assertEquals("dismissed", row("family:f", "action:dispute", "ref").get("status"));
    }

    @Test
    void malformedEventsAreSkippedNotThrown() {
        assertTrue(store.apply(event("desk.item.created", "f", Map.of("source", "nope", "kind", "approve:x", "target", "t"))));
        assertTrue(store.apply(event("desk.item.created", "f", Map.of("source", "family:f", "kind", "", "target", "t"))));
        assertTrue(store.apply(event("desk.item.created", "f", Map.of("source", "family:f", "kind", "approve:x", "target", " "))));
        assertTrue(store.apply(event("desk.item.created", "f", Map.of("source", "family:f", "kind", "k", "target", "t", "details", "not a map"))));
        assertEquals(1, count());
        assertTrue(store.apply(event("desk.item.resolved", null, Map.of("id", "not-a-uuid", "status", "done"))));
        assertTrue(store.apply(event("desk.item.resolved", null, Map.of("id", UUID.randomUUID().toString(), "status", "weird"))));
        assertEquals("open", jdbc.queryForObject("select status from desk_items", String.class));
    }

    @Test
    void longValuesAreClippedAndStillKeyed() {
        String target = "t".repeat(5000);
        create("f", created("family:f", "approve:upload", target));
        create("f", created("family:f", "approve:upload", target));
        assertEquals(1, count());
        assertEquals(2000, jdbc.queryForObject("select length(target) from desk_items", Integer.class));
    }

    @Test
    void theSameEventTwiceIsProjectedOnce() {
        Map<String, Object> ev = event("desk.item.created", "f", created("family:f", "approve:upload", "/t"));
        assertTrue(store.apply(ev));
        assertFalse(store.apply(ev));
        assertEquals(1, ((Number) row("family:f", "approve:upload", "/t").get("steps")).intValue());
    }
}
