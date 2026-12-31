package pipeline.research;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.testing.TestWorkflowEnvironment;
import org.junit.jupiter.api.Test;
import pipeline.events.EventBus;
import pipeline.events.EventStore;
import pipeline.family.FamilyService;
import pipeline.testdb.TempPostgres;

import java.time.OffsetDateTime;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

class ResearchBatchTest {
    @Test
    void releasesOnlyOneBatchPerClick() throws Exception {
        assumeTrue(TempPostgres.available());
        var jdbc = TempPostgres.freshDatabase();
        var om = new ObjectMapper();
        var store = new EventStore(jdbc, om);
        EventBus bus = new EventBus(null, null, null, null) {
            @Override
            public Map<String, Object> publish(String type, String family, Integer version, Map<String, Object> payload) {
                Map<String, Object> event = Map.of("id", UUID.randomUUID().toString(), "type", type,
                        "ts", OffsetDateTime.now().toString(), "payload", payload);
                store.apply(event);
                return event;
            }
        };
        try (var env = TestWorkflowEnvironment.newInstance()) {
            env.start();
            var families = new FamilyService(jdbc, bus, env.getWorkflowClient(), null, null, om, ".", ".");
            var service = new ResearchService(jdbc, bus, env.getWorkflowClient(), null, families, om, ".", ".");
            List<String> ids = new ArrayList<>();
            for (int i = 0; i < 303; i++) {
                var r = service.submit("paper " + i, "notes", "https://example.org/" + i, null);
                assertEquals("queued", r.get("status"));
                ids.add((String) r.get("id"));
            }
            String active = "select count(*) from research_requests where status='scouting'";
            assertEquals(0, jdbc.queryForObject(active, Integer.class));
            for (int i = 0; i < ids.size(); i += 10) {
                String first = ids.get(i);
                var batch = ids.subList(i, Math.min(ids.size(), i + 10));
                assertEquals(batch, service.runNext(first).get("ids"));
                assertEquals(batch.size(), jdbc.queryForObject(active, Integer.class));
                assertThrows(ResearchService.ResearchException.class, () -> service.runNext(first));
                jdbc.update("update research_requests set status='ready' where status='scouting'");
                assertThrows(ResearchService.ResearchException.class, () -> service.runNext(first));
            }
        }
    }
}
