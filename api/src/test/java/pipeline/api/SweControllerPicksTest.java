package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.http.ResponseEntity;
import pipeline.events.EventBus;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/**
 * Picks on the swe API: a dashboard build picks its PR first (409 with who and since when when someone else holds it),
 * release, and GET /api/swe/picks. The worker module is a stand-in, except in the last test, which runs this checkout's
 * pipeline_worker.swe.picks with the worker venv against a temp data dir (skipped where that venv is absent).
 */
class SweControllerPicksTest {
    static final ObjectMapper OM = new ObjectMapper();
    static final Path ROOT = Path.of("..").toAbsolutePath().normalize();
    static final Path VENV_PYTHON = Path.of("/home/coder/pipeline/worker/.venv/bin/python");

    @TempDir
    Path tmp;
    final List<Map<String, Object>> published = new ArrayList<>();
    final List<Map<String, Object>> started = new ArrayList<>();
    final List<Map<String, Object>> workerCalls = new ArrayList<>();
    SweController swe;

    @BeforeEach
    void setUp() {
        published.clear(); started.clear(); workerCalls.clear();
        EventBus bus = new EventBus(null, null, null, null) {
            @Override
            public Map<String, Object> publish(String type, String familyId, Integer version, Map<String, Object> payload) {
                published.add(Map.of("type", type, "payload", payload));
                return payload;
            }
        };
        swe = new SweController(null, bus, null, OM, tmp.resolve("data").toString(), ROOT.resolve("worker").toString()) {
            @Override
            void startWorkflow(String wid, Map<String, Object> input) {
                started.add(input);
            }
        };
    }

    void worker(Map<String, Object> answer) {
        swe.picksWorker = in -> { workerCalls.add(in); return new LinkedHashMap<>(answer); };
    }

    @Test
    void buildPicksThePrForTheTypedNameThenStarts() {
        worker(Map.of("ok", true, "action", "pick"));
        ResponseEntity<?> r = swe.build(new HashMap<>(Map.of("pr", "o/r#5", "picked_by", "  dana  ")), null);
        assertEquals(202, r.getStatusCode().value());
        Map<?, ?> body = (Map<?, ?>) r.getBody();
        assertEquals("pick", body.get("pick"));
        assertEquals("dana", body.get("picked_by"));
        Map<String, Object> call = workerCalls.get(0);
        assertEquals("pick", call.get("op"));
        assertEquals("o/r#5", call.get("ref"));
        assertEquals("dana", call.get("by"));
        assertEquals("dashboard:swe-build", call.get("source"));
        assertEquals(Map.of("actor", "human (dashboard)"), call.get("identity"));
        assertEquals("dana", started.get(0).get("picked_by"));
        assertEquals("human (dashboard)", started.get(0).get("actor"));
        assertFalse(started.get(0).containsKey("force_pick"));
        assertEquals("swe.requested", published.get(0).get("type"));
        assertEquals("dana", ((Map<?, ?>) published.get(0).get("payload")).get("picked_by"));
    }

    @Test
    void someoneElsesPickIs409AndNothingStarts() {
        worker(Map.of("error", "o/r#5 is already picked by alice since 2026-12-18T10:00:00Z", "status", 409,
                "mark", Map.of("picked_by", "alice", "picked_at", "2026-12-18T10:00:00Z")));
        Ctl.Http e = assertThrows(Ctl.Http.class, () -> swe.build(new HashMap<>(Map.of("pr", "o/r#5", "picked_by", "bob")), null));
        assertEquals(409, e.status);
        assertTrue(e.getMessage().contains("alice"));
        assertEquals("alice", ((Map<?, ?>) e.extra.get("mark")).get("picked_by"));
        assertEquals(409, swe.http(e).getStatusCode().value());
        assertTrue(started.isEmpty());
        assertTrue(published.isEmpty());
    }

    @Test
    void forceIsPassedOnAndNoNameFallsBackToTheActor() {
        worker(Map.of("ok", true, "action", "takeover"));
        swe.build(new HashMap<>(Map.of("pr", "o/r#5", "force", true)), null);
        assertEquals(true, workerCalls.get(0).get("force"));
        assertEquals("human (dashboard)", workerCalls.get(0).get("by"));
        assertEquals(true, started.get(0).get("force_pick"));
    }

    @Test
    void aBrokenPickStoreDoesNotStopTheBuildButSaysSo() {
        worker(Map.of("error", "the picks module failed: no python"));
        ResponseEntity<?> r = swe.build(new HashMap<>(Map.of("pr", "o/r#5")), null);
        assertEquals(202, r.getStatusCode().value());
        assertTrue(String.valueOf(((Map<?, ?>) r.getBody()).get("pick_warning")).contains("not recorded"));
        assertEquals(1, started.size());
    }

    @Test
    void resumeIsNotAPick() {
        worker(Map.of("ok", true));
        swe.resume(new HashMap<>(Map.of("task_dir", "/x/t", "pr", "o/r#5")), null);
        assertTrue(workerCalls.isEmpty());
        assertEquals(1, started.size());
    }

    @Test
    void releaseMapsConflictsAndNeedsARef() {
        assertEquals(400, assertThrows(Ctl.Http.class, () -> swe.release(new HashMap<>(), null)).status);
        worker(Map.of("error", "only the picker releases it", "status", 409, "mark", Map.of("picked_by", "alice")));
        assertEquals(409, assertThrows(Ctl.Http.class,
                () -> swe.release(new HashMap<>(Map.of("ref", "o/r#5", "picked_by", "bob")), null)).status);
        worker(Map.of("ok", true, "action", "release", "key", "o/r#5"));
        ResponseEntity<?> r = swe.release(new HashMap<>(Map.of("ref", "o/r#5", "picked_by", "alice", "note", "done")), null);
        assertEquals(200, r.getStatusCode().value());
        Map<String, Object> call = workerCalls.get(workerCalls.size() - 1);
        assertEquals("release", call.get("op"));
        assertEquals("dashboard:release", call.get("source"));
        assertEquals("done", call.get("note"));
    }

    @Test
    void listReadsTheMarksAndTheLogTail() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("data/helix/picks"));
        Files.writeString(dir.resolve("marks.json"), """
                {"marks": {"x/y#2": {"key": "x/y#2", "picked_by": "bob", "picked_at": "2026-12-18T11:00:00Z"},
                           "o/r#5": {"key": "o/r#5", "picked_by": "alice", "picked_at": "2026-12-18T10:00:00Z"}}}""");
        Files.writeString(dir.resolve("picks.jsonl"), """
                {"ts": "2026-12-18T10:00:00Z", "action": "pick", "key": "o/r#5"}
                not json
                {"ts": "2026-12-18T11:00:00Z", "action": "pick", "key": "x/y#2"}
                """);
        Map<String, Object> out = swe.picks(50);
        List<?> marks = (List<?>) out.get("marks");
        assertEquals("o/r#5", ((Map<?, ?>) marks.get(0)).get("key"));
        assertEquals(2, ((List<?>) out.get("log")).size());
        assertEquals(1, ((List<?>) swe.picks(1).get("log")).size());
        assertEquals(0, ((List<?>) swe.picks(0).get("log")).size());
    }

    @Test
    void emptyStoreListsNothing() throws Exception {
        Map<String, Object> out = swe.picks(50);
        assertEquals(List.of(), out.get("marks"));
        assertEquals(List.of(), out.get("log"));
    }

    @Test
    void theRealWorkerModuleWritesWhereTheApiReads() throws Exception {
        Assumptions.assumeTrue(Files.isExecutable(VENV_PYTHON), "no worker venv here");
        SweController real = new SweController(null, null, null, OM, tmp.resolve("data").toString(), ROOT.resolve("worker").toString()) {
            @Override
            void startWorkflow(String wid, Map<String, Object> input) { started.add(input); }
        };
        real.python = VENV_PYTHON;
        // release via the API, pick via the module (the same function the CLI and the build use)
        Map<String, Object> got = real.picksWorker.apply(new LinkedHashMap<>(Map.of(
                "op", "pick", "ref", "https://github.com/o/r/pull/5", "by", "alice", "source", "cli:claim")));
        assertEquals("pick", got.get("action"), String.valueOf(got));
        Map<String, Object> listed = real.picks(10);
        assertEquals("alice", ((Map<?, ?>) ((List<?>) listed.get("marks")).get(0)).get("picked_by"));
        assertEquals("o/r#5", ((Map<?, ?>) ((List<?>) listed.get("marks")).get(0)).get("key"));
        Ctl.Http e = assertThrows(Ctl.Http.class,
                () -> real.release(new HashMap<>(Map.of("ref", "o/r#5", "picked_by", "bob")), null));
        assertEquals(409, e.status);
        assertEquals(200, real.release(new HashMap<>(Map.of("ref", "o/r#5", "picked_by", "alice")), null).getStatusCode().value());
        List<?> log = (List<?>) real.picks(10).get("log");
        assertEquals(List.of("pick", "release_refused", "release"),
                log.stream().map(r -> ((Map<?, ?>) r).get("action")).toList());
        assertEquals("dashboard:release", ((Map<?, ?>) log.get(2)).get("source"));
        assertTrue(Files.isRegularFile(tmp.resolve("data/helix/picks/picks.jsonl")));
    }
}
