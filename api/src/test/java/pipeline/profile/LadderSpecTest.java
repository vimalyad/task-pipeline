package pipeline.profile;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.dataformat.toml.TomlMapper;
import org.junit.jupiter.api.Test;
import pipeline.workflow.TaskFamilyWorkflowImpl;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Consumer;

import static org.junit.jupiter.api.Assertions.*;

/**
 * The Realm profile's ladder as LadderSpec plans it, against runLadder's control flow and computeTier: on every stored
 * ladder and on every outcome of every stage. ProfileLadderWorkflowTest runs both ladders in a Temporal test environment.
 */
class LadderSpecTest {
    static final Path ROOT = TierRulesParityTest.ROOT;
    static final Path REALM = ROOT.resolve("profiles/realm-terminalcraft");

    static Map<String, Object> realmData() throws Exception {
        return ProfileService.load(REALM, "x").data();
    }

    static LadderSpec realm() throws Exception {
        return LadderSpec.of(LadderSpec.fromProfile(realmData()));
    }

    @Test
    void theRealmLadderIsRunLaddersLadder() throws Exception {
        LadderSpec spec = realm();
        List<String> steps = new ArrayList<>();
        for (List<LadderSpec.Stage> step : spec.steps()) steps.add(LadderSpec.names(step, " + "));
        assertEquals(List.of("luna + haiku", "sol", "opus"), steps);
        // runLadder: callStage(v, path, "luna", 4, 3, ...), ("haiku", 4, 3), ("sol", 8, 6), ("opus", 4, 2)
        List<String> calls = new ArrayList<>();
        for (LadderSpec.Stage s : spec.stages()) calls.add(s.model() + " " + s.attempts() + " " + s.stopAbove());
        assertEquals(List.of("luna 4 3", "haiku 4 3", "sol 8 6", "opus 4 2"), calls);
        assertEquals("luna_haiku, sol or opus", spec.stepChoices());
        assertEquals(List.of("luna", "haiku"), spec.step("luna_haiku").stream().map(LadderSpec.Stage::name).toList());
        assertEquals("sol", spec.step("sol").get(0).name());
        assertNull(spec.step("luna"));
        assertNull(spec.step("bogus"));
    }

    @Test
    @SuppressWarnings("unchecked")
    void theInputFormSurvivesJsonAndRebuildsTheSameLadder() throws Exception {
        Map<String, Object> form = LadderSpec.fromProfile(realmData());
        ObjectMapper om = new ObjectMapper();
        Map<String, Object> back = om.readValue(om.writeValueAsString(form), Map.class);
        assertEquals(form, back);
        assertEquals(form, LadderSpec.of(back).toMap());
        assertEquals(9, ((List<Object>) form.get("rules")).size());
        assertEquals(List.of("NONE", "NONE_BLOCKED", "NONE_TOO_EASY", "NONE_ZERO_PASS", "EASY", "MEDIUM", "HARD"), form.get("tiers"));
    }

    static Map<String, Object> st(int passes, int blocked) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("passes", passes);
        m.put("blocked", blocked);
        return m;
    }

    /** runLadder's control flow written out: the stages it calls, in order, for these results. */
    static List<String> runLadderStages(Map<String, Map<String, Object>> r) {
        List<String> out = new ArrayList<>(List.of("luna", "haiku"));
        int L = (int) r.get("luna").get("passes"), H = (int) r.get("haiku").get("passes");
        if ((int) r.get("haiku").get("blocked") >= 2) return out;
        if (!(L <= 3 && H <= 3 && L + H <= 5)) return out;
        out.add("sol");
        if ((int) r.get("sol").get("passes") > 4) return out;
        out.add("opus");
        return out;
    }

    /** The planner as runProfileLadder drives it: run_if is read on the stages of earlier steps only. */
    static List<String> profileStages(LadderSpec spec, Map<String, Map<String, Object>> r, Map<String, Object> lad) {
        List<String> out = new ArrayList<>();
        for (List<LadderSpec.Stage> step : spec.steps()) {
            List<LadderSpec.Stage> run = spec.runnable(step, lad);
            for (LadderSpec.Stage s : run) {
                out.add(s.name());
                lad.put(s.name(), r.get(s.name()));
            }
        }
        return out;
    }

    @Test
    void everyOutcomeRunsTheSameStagesAndGetsTheSameTier() throws Exception {
        LadderSpec spec = realm();
        int n = 0;
        Set<String> tiers = new TreeSet<>();
        Set<String> paths = new TreeSet<>();
        for (int L = 0; L <= 4; L++) for (int LB = 0; L + LB <= 4; LB++)
            for (int H = 0; H <= 4; H++) for (int HB = 0; H + HB <= 4; HB++)
                for (int S = 0; S <= 8; S++) for (int SB = 0; S + SB <= 8; SB++)
                    for (int O = 0; O <= 4; O++) for (int OB = 0; O + OB <= 4; OB++) {
                        Map<String, Map<String, Object>> r = Map.of("luna", st(L, LB), "haiku", st(H, HB), "sol", st(S, SB),
                                "opus", st(O, OB));
                        List<String> want = runLadderStages(r);
                        // outcomes of stages that never run cannot change anything: count each path once
                        if (!want.contains("opus") && (O + OB) > 0) continue;
                        if (!want.contains("sol") && (S + SB) > 0) continue;
                        Map<String, Object> lad = new LinkedHashMap<>();
                        assertEquals(want, profileStages(spec, r, lad), r.toString());
                        String tier = spec.decide(lad).tier();
                        assertNotNull(tier, r.toString());
                        assertEquals(TaskFamilyWorkflowImpl.computeTier(lad), tier, r.toString());
                        tiers.add(tier);
                        paths.add(String.join(",", want));
                        n++;
                    }
        assertEquals(Set.of("NONE_BLOCKED", "NONE_TOO_EASY", "NONE_ZERO_PASS", "EASY", "MEDIUM", "HARD"), tiers);
        assertEquals(Set.of("luna,haiku", "luna,haiku,sol", "luna,haiku,sol,opus"), paths);
        assertTrue(n > 5000, "outcomes: " + n);
    }

    @Test
    @SuppressWarnings("unchecked")
    void everyStoredLadderRanTheStagesTheProfilePlans() throws Exception {
        LadderSpec spec = realm();
        List<Map<String, Object>> rows = TierShadowTest.storedLadders();
        int checked = 0;
        for (Map<String, Object> row : rows) {
            Map<String, Object> stored = (Map<String, Object>) row.get("ladder");
            if (TaskFamilyWorkflowImpl.computeTier(stored) == null || stored.containsKey("reruns")) continue;
            Map<String, Map<String, Object>> r = new HashMap<>();
            for (String s : List.of("luna", "haiku", "sol", "opus"))
                if (stored.get(s) instanceof Map<?, ?> m) r.put(s, (Map<String, Object>) m);
            Map<String, Object> lad = new LinkedHashMap<>();
            List<String> ran = profileStages(spec, r, lad);
            List<String> present = new ArrayList<>();
            for (String s : List.of("luna", "haiku", "sol", "opus")) if (stored.containsKey(s)) present.add(s);
            assertEquals(present, ran, row.get("source") + " " + row.get("id"));
            assertEquals(row.get("recorded"), spec.decide(lad).tier(), row.get("source") + " " + row.get("id"));
            checked++;
        }
        assertEquals(338, checked);
    }

    @Test
    void aRunIfThatNamesAStageThatNeverRanIsFalse() throws Exception {
        LadderSpec spec = realm();
        Map<String, Object> lad = new LinkedHashMap<>();
        lad.put("luna", st(4, 0));
        lad.put("haiku", st(4, 0));
        assertEquals(List.of(), spec.runnable(spec.step("sol"), lad));
        assertEquals(List.of(), spec.runnable(spec.step("opus"), lad));
        assertEquals(2, spec.runnable(spec.step("luna_haiku"), new HashMap<>()).size());
    }

    // ---------------------------------------------------------------- what the workflow refuses to run

    @SuppressWarnings("unchecked")
    static String refused(Consumer<Map<String, Object>> edit) throws Exception {
        Map<String, Object> data = new TomlMapper().readValue(Files.readString(REALM.resolve("profile.toml")), Map.class);
        edit.accept(data);
        IllegalArgumentException e = assertThrows(IllegalArgumentException.class, () -> LadderSpec.fromProfile(data));
        return e.getMessage();
    }

    @SuppressWarnings("unchecked")
    static Map<String, Object> stage(Map<String, Object> data, int i) {
        return (Map<String, Object>) ((List<Object>) ((Map<String, Object>) data.get("evaluate")).get("stages")).get(i);
    }

    @SuppressWarnings("unchecked")
    static List<Object> stages(Map<String, Object> data) {
        return (List<Object>) ((Map<String, Object>) data.get("evaluate")).get("stages");
    }

    @Test
    void laddersTheWorkflowCannotRunAreRefused() throws Exception {
        assertTrue(refused(d -> stage(d, 2).put("models", List.of("sol", "opus"))).contains("exactly one model"));
        assertTrue(refused(d -> stage(d, 2).put("models", List.of("no-such-model"))).contains("not in [evaluate.models]"));
        assertTrue(refused(d -> stage(d, 2).put("variant", "strip_media")).contains("variant"));
        assertTrue(refused(d -> stage(d, 0).put("attempts", 0)).contains("at least 1"));
        assertTrue(refused(d -> stage(d, 0).put("attempts", "4")).contains("whole number"));
        assertTrue(refused(d -> stage(d, 0).put("stop_when_passes_exceed", 5)).contains("from 0 to attempts"));
        assertTrue(refused(d -> stage(d, 3).put("name", "jobs")).contains("reserved"));
        assertTrue(refused(d -> stage(d, 3).put("name", "sol")).contains("named twice"));
        assertTrue(refused(d -> stage(d, 3).put("timeout", 5)).contains("unknown fields"));
        assertTrue(refused(d -> stage(d, 3).put("group", "luna_haiku")).contains("next to each other"));
        assertTrue(refused(d -> stage(d, 3).put("group", "sol")).contains("name of a stage"));
        assertTrue(refused(d -> stage(d, 1).put("run_if", "luna.passes < 2")).contains("earlier steps"));
        assertTrue(refused(d -> stage(d, 2).put("run_if", "opus.passes < 2")).contains("earlier steps"));
        assertTrue(refused(d -> stage(d, 2).put("run_if", "luna.passes * 2")).contains("run_if"));
        assertTrue(refused(d -> stages(d).clear()).contains("non-empty"));
        assertTrue(refused(d -> ((Map<String, Object>) d.get("decide")).put("tiers", List.of("NONE", "READY", "HARD")))
                .contains("not one the workflow knows"));
        assertTrue(refused(d -> ((List<Object>) ((Map<String, Object>) d.get("decide")).get("rules"))
                .add(0, Map.of("when", "true", "tier", "HARD", "why", "x"))).contains("only when, tier"));
        assertTrue(refused(d -> ((List<Object>) ((Map<String, Object>) d.get("decide")).get("rules"))
                .add(0, Map.of("when", "ghost.passes > 1", "tier", "HARD"))).contains("not declared"));
    }

    @Test
    void theHelixProfileIsNotRunByTheWorkflow() throws Exception {
        Map<String, Object> helix = ProfileService.load(ROOT.resolve("profiles/helix-swe-multimodal"), "y").data();
        assertThrows(IllegalArgumentException.class, () -> LadderSpec.fromProfile(helix));
    }

    @Test
    void stagesWithoutGroupsOrLimitsRunOneByOne() {
        Map<String, Object> spec = new LinkedHashMap<>();
        spec.put("stages", List.of(
                Map.of("name", "a", "models", List.of("luna"), "attempts", 2),
                Map.of("name", "b", "models", List.of("opus"), "attempts", 1, "run_if", "a.passes == 0"),
                Map.of("name", "c", "models", List.of("haiku"), "attempts", 3, "group", "g"),
                Map.of("name", "d", "models", List.of("sol"), "attempts", 3, "group", "g", "run_if", "b.passes > 0")));
        spec.put("tiers", List.of("NONE", "HARD"));
        spec.put("rules", List.of(Map.of("when", "a.passes > 0", "tier", "NONE"), Map.of("when", "true", "tier", "HARD")));
        LadderSpec l = LadderSpec.of(spec);
        assertEquals(3, l.steps().size());
        assertNull(l.stages().get(0).stopAbove());
        assertEquals("a, b or g", l.stepChoices());
        Map<String, Object> lad = new LinkedHashMap<>();
        lad.put("a", st(1, 0));
        assertEquals(List.of(), l.runnable(l.step("b"), lad));
        assertEquals(List.of("c"), l.runnable(l.step("g"), lad).stream().map(LadderSpec.Stage::name).toList());
        assertEquals("NONE", l.decide(lad).tier());
    }
}
