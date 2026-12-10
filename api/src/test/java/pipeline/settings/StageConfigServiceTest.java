package pipeline.settings;

import org.junit.jupiter.api.Test;

import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

class StageConfigServiceTest {
    private static Map<String, Object> stage(String engine, String provider, String model, String... fallback) {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("engine", engine);
        if (provider != null) s.put("provider", provider);
        s.put("model", model);
        s.put("fallback", new ArrayList<>(List.of(fallback)));
        s.put("timeout_min", 45);
        return s;
    }

    private static void ok(String name, Map<String, Object> s) {
        assertDoesNotThrow(() -> StageConfigService.validateStage(name, s));
    }

    private static String bad(String name, Map<String, Object> s) {
        return assertThrows(StageConfigService.Invalid.class, () -> StageConfigService.validateStage(name, s)).getMessage();
    }

    @Test
    void claudeThroughTheGatewayIsAllowedForQcReviseRepair() {
        for (String n : List.of("qc", "revise", "repair")) {
            ok(n, stage("claude", "gateway", "claude-opus-5-5", "codex:gpt-6.2-sol", "claude@gateway:claude-opus-5-5"));
            ok(n, stage("codex", null, "gpt-6.1-sol"));
            ok(n, stage("codex", "", "gpt-6.1-sol"));
        }
    }

    @Test
    void theSubscriptionStaysRefusedForQcReviseRepair() {
        for (String n : List.of("qc", "revise", "repair")) {
            assertTrue(bad(n, stage("claude", null, "opus")).contains("never runs on the subscription"));
            assertTrue(bad(n, stage("claude", "default", "opus")).contains("never runs on the subscription"));
            assertTrue(bad(n, stage("codex", null, "gpt-6.1-sol", "claude:opus")).contains("claude@gateway"));
        }
    }

    @Test
    void theGatewayRunsOnlyClaudeAndApiWithClaudeModels() {
        assertTrue(bad("design", stage("codex", "gateway", "gpt-6.1-sol")).contains("only the claude and api engines"));
        assertTrue(bad("design", stage("claude", "gateway", "opus", "codex@gateway:gpt-6.1-sol")).contains("only the claude and api"));
        assertTrue(bad("analyze", stage("api", "gateway", "gpt-5.4-mini")).contains("claude-* models only"));
        assertTrue(bad("design", stage("claude", "elsewhere", "opus")).contains("provider must be one of"));
        ok("analyze", stage("api", "gateway", "claude-opus-5-5"));
        ok("parse", stage("api", "gateway", "claude-opus-5-5"));
        ok("design", stage("claude", "gateway", "claude-opus-5-5", "claude:opus", "codex:gpt-6.1-sol"));
        ok("design", stage("claude", null, "opus", "codex"));
    }

    @Test
    void parseStaysApiOrNone() {
        assertTrue(bad("parse", stage("claude", "gateway", "claude-opus-5-5")).contains("must be api"));
    }

    @Test
    void aLayerThatSetsTheEngineWithoutProviderMeansTheUsualProvider() {
        Map<String, Object> base = stage("claude", "gateway", "claude-opus-5-5");
        Map<String, Object> merged = new LinkedHashMap<>(base);
        merged.putAll(StageConfigService.bindProvider(Map.of("engine", "codex", "model", "gpt-6.2-sol"), "engine"));
        assertEquals("", merged.get("provider"));
        ok("qc", merged);
        merged = new LinkedHashMap<>(base);
        merged.putAll(StageConfigService.bindProvider(Map.of("timeout_min", 30), "engine"));
        assertEquals("gateway", merged.get("provider"));
        Map<String, Object> health = new LinkedHashMap<>(StageConfigService.EXTRA.get("health"));
        health.putAll(Map.of("provider", "gateway", "model", "claude-opus-5-5"));
        health.putAll(StageConfigService.bindProvider(Map.of("model", "gpt-6.1-sol"), "model"));
        assertEquals("", health.get("provider"));
    }

    @Test
    void healthProviderIsValidated() {
        Map<String, Object> h = new LinkedHashMap<>(StageConfigService.EXTRA.get("health"));
        h.put("provider", "gateway");
        h.put("model", "claude-opus-5-5");
        assertDoesNotThrow(() -> StageConfigService.validateExtra("health", h));
        h.put("model", "gpt-6.1-sol");
        assertThrows(StageConfigService.Invalid.class, () -> StageConfigService.validateExtra("health", h));
        h.put("provider", "other");
        assertThrows(StageConfigService.Invalid.class, () -> StageConfigService.validateExtra("health", h));
    }
}
