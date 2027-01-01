package pipeline.api;

import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import pipeline.testdb.TempPostgres;

import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.*;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

class CompletedTaskPicksControllerTest {
    static JdbcTemplate db;
    static CompletedTaskPicksController controller;

    @BeforeAll static void setup() throws Exception {
        assumeTrue(TempPostgres.available(), "PostgreSQL test binaries are not available");
        db = TempPostgres.freshDatabase();
        controller = new CompletedTaskPicksController(db);
    }

    @Test void onlyFinishedPipelineTasksCanBePicked() {
        db.update("insert into families(id,status,legacy,dryrun) values ('running','running',false,false), ('imported','final',true,false), ('smoke','final',false,true)");
        assertEquals(400, controller.pick("running", Map.of("picked_by", " ")).getStatusCode().value());
        assertEquals(404, controller.pick("absent", Map.of("picked_by", "Alex")).getStatusCode().value());
        for (String id : new String[]{"running", "imported", "smoke"}) {
            assertEquals(409, controller.pick(id, Map.of("picked_by", "Alex")).getStatusCode().value());
        }
    }

    @Test void oneConcurrentWinnerAndStaleReleaseCannotClearANewPick() throws Exception {
        db.update("insert into families(id,status) values ('complete','final')");
        var start = new CountDownLatch(1);
        try (var pool = Executors.newFixedThreadPool(2)) {
            var a = pool.submit(() -> { start.await(); return controller.pick("complete", Map.of("picked_by", " Alex ")); });
            var b = pool.submit(() -> { start.await(); return controller.pick("complete", Map.of("picked_by", "Sam")); });
            start.countDown();
            int first = a.get(10, TimeUnit.SECONDS).getStatusCode().value();
            int second = b.get(10, TimeUnit.SECONDS).getStatusCode().value();
            assertTrue((first == 201 && second == 409) || (first == 409 && second == 201));
        }
        var row = db.queryForMap("select pick_id, picked_by, picked_at from completed_task_picks where family_id='complete'");
        var name = row.get("picked_by");
        var old = Map.<String, Object>of("pick_id", row.get("pick_id").toString(), "picked_by", name);
        assertNotNull(row.get("picked_at"));
        assertEquals(409, controller.release("complete", Map.of("pick_id", row.get("pick_id").toString(), "picked_by", "Wrong name")).getStatusCode().value());
        assertEquals(200, controller.release("complete", old).getStatusCode().value());
        assertEquals(201, controller.pick("complete", Map.of("picked_by", name)).getStatusCode().value());
        assertEquals(409, controller.release("complete", old).getStatusCode().value());
        assertNotEquals(row.get("pick_id"), db.queryForObject("select pick_id from completed_task_picks where family_id='complete'", UUID.class));
        assertEquals("final", db.queryForObject("select status from families where id='complete'", String.class));
    }
}
