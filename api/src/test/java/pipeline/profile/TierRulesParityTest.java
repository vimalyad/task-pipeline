package pipeline.profile;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** The Java evaluator and hash give the answers the Python ones wrote into worker/tests/fixtures/tier_expr_cases.json. */
class TierRulesParityTest {
    static final Path ROOT = Path.of("..").toAbsolutePath().normalize();

    @SuppressWarnings("unchecked")
    static Map<String, Object> cases() throws Exception {
        return new ObjectMapper().readValue(ROOT.resolve("worker/tests/fixtures/tier_expr_cases.json").toFile(), Map.class);
    }

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> list(Object o) {
        return (List<Map<String, Object>>) o;
    }

    @Test
    @SuppressWarnings("unchecked")
    void everyExpressionNamesTheSameStages() throws Exception {
        List<Map<String, Object>> exprs = list(cases().get("exprs"));
        assertTrue(exprs.size() >= 60);
        for (Map<String, Object> e : exprs) {
            String expr = (String) e.get("expr");
            assertEquals(new TreeSet<>((List<String>) e.get("stages")), new TreeSet<>(TierRules.compile(expr, null).stages()), expr);
        }
    }

    @Test
    void valuesAndMissingStagesMatchOneByOne() throws Exception {
        Map<String, Object> c = cases();
        List<Map<String, Object>> ladders = list(c.get("ladders"));
        for (Map<String, Object> e : list(c.get("exprs"))) {
            String expr = (String) e.get("expr");
            TierRules.Expr fn = TierRules.compile(expr, null).expr();
            List<Map<String, Object>> want = list(e.get("results"));
            assertEquals(ladders.size(), want.size(), expr);
            for (int i = 0; i < ladders.size(); i++) {
                Map<String, Object> w = want.get(i), lad = ladders.get(i);
                String where = expr + " on ladder " + i + " " + lad;
                if (w.containsKey("missing")) {
                    TierRules.MissingStage m = assertThrows(TierRules.MissingStage.class, () -> fn.eval(lad), where);
                    assertEquals(w.get("missing"), m.stage, where);
                } else {
                    assertEquals(((Number) w.get("value")).longValue(), fn.eval(lad), where);
                }
            }
        }
    }

    @Test
    @SuppressWarnings("unchecked")
    void everythingPythonRefusesIsRefused() throws Exception {
        List<String> refused = (List<String>) cases().get("refused");
        assertTrue(refused.size() >= 40);
        for (String e : refused) assertThrows(TierRules.RuleError.class, () -> TierRules.compile(e, null), e);
    }

    @Test
    @SuppressWarnings("unchecked")
    void theProfileHashIsPythons(@TempDir Path tmp) throws Exception {
        int i = 0;
        for (Map<String, Object> h : list(cases().get("hashes"))) {
            Path d = Files.createDirectories(tmp.resolve("case" + i++));
            for (var f : ((Map<String, Object>) h.get("files")).entrySet()) {
                Path p = d.resolve(f.getKey());
                Files.createDirectories(p.getParent());
                Files.writeString(p, (String) f.getValue());
            }
            assertEquals(h.get("sha256"), ProfileService.hash(d), String.valueOf(h.get("files")));
        }
    }

    @Test
    void theRealmProfileDecidesEachLadderAsPythonDoes() throws Exception {
        Map<String, Object> c = cases();
        TierRules rules = ProfileService.load(ROOT.resolve("profiles/realm-terminalcraft"), "x").rules();
        List<Map<String, Object>> ladders = list(c.get("ladders")), want = list(c.get("realm_decisions"));
        for (int i = 0; i < ladders.size(); i++) {
            TierRules.Decision d = rules.explain(ladders.get(i));
            Map<String, Object> w = want.get(i);
            assertEquals(w.get("tier"), d.tier(), "ladder " + i);
            assertEquals(w.get("rule") == null ? null : ((Number) w.get("rule")).intValue(), d.rule(), "ladder " + i);
            assertEquals(w.get("missing_stage"), d.missingStage(), "ladder " + i);
        }
    }

    @Test
    void rulesOnlyNameDeclaredStagesAndTiers() {
        assertThrows(TierRules.RuleError.class, () -> new TierRules(List.of(Map.of("when", "nova.passes > 0", "tier", "A")), List.of("A"), List.of("luna")));
        assertThrows(TierRules.RuleError.class, () -> new TierRules(List.of(Map.of("when", "true", "tier", "B")), List.of("A"), null));
        assertThrows(TierRules.RuleError.class, () -> new TierRules(List.of(), List.of("A"), null));
        assertThrows(TierRules.RuleError.class, () -> new TierRules(List.of(Map.of("when", "true", "tier", "A", "else", "B")), List.of("A"), null));
        assertThrows(TierRules.RuleError.class, () -> new TierRules(List.of(Map.of("when", "true", "tier", "A", "requires", List.of("sol"))), List.of("A"), List.of("luna")));
        TierRules ok = new TierRules(List.of(Map.of("requires", List.of("luna"), "when", "luna.passes > 1", "tier", "A")), List.of("A"), List.of("luna"));
        assertEquals(new TierRules.Decision(null, 0, "luna"), ok.explain(Map.of()));
        assertEquals(new TierRules.Decision(null, null, null), ok.explain(Map.of("luna", Map.of("passes", 1))));
        assertEquals("A", ok.decide(Map.of("luna", Map.of("passes", 2))));
    }
}
