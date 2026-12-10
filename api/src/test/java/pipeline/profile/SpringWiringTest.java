package pipeline.profile;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.core.env.MapPropertySource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import pipeline.events.EventApplied;
import pipeline.events.EventBus;
import pipeline.notify.NotificationService;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** Spring builds ProfileService and TierShadow the way the API does (constructor, @Value defaults, @EventListener),
 *  with stand-ins for the database, Kafka and the notification feed; nothing connects to a service. */
class SpringWiringTest {
    @TempDir
    Path tmp;

    @Test
    @SuppressWarnings("unchecked")
    void theListenerIsWiredAndReactsToTierDecided() throws Exception {
        Path profiles = Files.createDirectories(tmp.resolve("profiles/realm-terminalcraft"));
        Files.copy(TierRulesParityTest.ROOT.resolve("profiles/realm-terminalcraft/profile.toml"), profiles.resolve("profile.toml"));
        List<Object[]> published = new ArrayList<>();
        List<String> kinds = new ArrayList<>();
        try (AnnotationConfigApplicationContext ctx = new AnnotationConfigApplicationContext()) {
            ctx.getEnvironment().getPropertySources().addFirst(new MapPropertySource("test", Map.of(
                    "pipeline.data-dir", tmp.resolve("data").toString(), "pipeline.profiles-dir", tmp.resolve("profiles").toString())));
            ctx.registerBean(JdbcTemplate.class, () -> new JdbcTemplate(new DriverManagerDataSource(), true) {
                @Override
                public List<Map<String, Object>> queryForList(String sql, Object... args) {
                    Map<String, Object> row = new HashMap<>();
                    row.put("profile_id", null);
                    row.put("profile_sha256", null);
                    return List.of(row);
                }
            });
            ctx.registerBean(EventBus.class, () -> new EventBus(null, null, null, null) {
                @Override
                public Map<String, Object> publish(String type, String familyId, Integer version, Map<String, Object> payload) {
                    published.add(new Object[]{type, familyId, version, payload});
                    return payload;
                }
            });
            ctx.registerBean(NotificationService.class, () -> new NotificationService(null, null, null, null, null, tmp.toString()) {
                @Override
                public void notify(String level, String kind, String familyId, String text, String dedupe) {
                    kinds.add(kind);
                }
            });
            ctx.register(ProfileService.class, TierShadow.class);
            ctx.refresh();

            assertEquals("realm-terminalcraft", ctx.getBean(ProfileService.class).defaultProfile());
            Map<String, Object> lad = new LinkedHashMap<>();
            lad.put("luna", Map.of("passes", 1)); lad.put("haiku", Map.of("passes", 0));
            lad.put("sol", Map.of("passes", 2)); lad.put("opus", Map.of("passes", 3)); lad.put("tier", "MEDIUM");
            ctx.publishEvent(new EventApplied(Map.of("id", "e1", "type", "tier.decided", "family_id", "fam", "version", 2, "payload", lad)));
        }
        assertEquals(1, published.size());
        assertEquals("tier.shadow", published.get(0)[0]);
        Map<String, Object> out = (Map<String, Object>) published.get(0)[3];
        assertEquals(true, out.get("match"));
        assertEquals("MEDIUM", out.get("profile"));
        assertEquals(false, out.get("pinned"));
        assertTrue(kinds.isEmpty());
    }
}
