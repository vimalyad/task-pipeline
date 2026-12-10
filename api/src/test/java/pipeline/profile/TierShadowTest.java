package pipeline.profile;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import pipeline.events.EventApplied;
import pipeline.workflow.TaskFamilyWorkflowImpl;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** The shadow check on every stored ladder, on every count combination, and as an event listener with stand-ins. */
class TierShadowTest {
    static final Path ROOT = TierRulesParityTest.ROOT;
    static final Path REALM = ROOT.resolve("profiles/realm-terminalcraft");

    @TempDir
    Path tmp;
    ProfileService profiles;
    List<Object[]> published = new ArrayList<>();
    List<String[]> notified = new ArrayList<>();
    Map<String, TierShadow.Pin> pins = new HashMap<>();
    TierShadow shadow;

    @BeforeEach
    void setUp() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("profiles/realm-terminalcraft"));
        Files.copy(REALM.resolve("profile.toml"), dir.resolve("profile.toml"));
        profiles = new ProfileService(tmp.resolve("profiles").toString(), tmp.resolve("data").toString(), "realm-terminalcraft");
        shadow = new TierShadow(fid -> pins.getOrDefault(fid, new TierShadow.Pin(null, null)),
                (type, fam, ver, payload) -> published.add(new Object[]{type, fam, ver, payload}),
                (level, kind, fam, text, dedupe) -> notified.add(new String[]{level, kind, fam, text, dedupe}), profiles);
    }

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> storedLadders() throws Exception {
        return new ObjectMapper().readValue(ROOT.resolve("worker/tests/fixtures/stored_ladders.json").toFile(), List.class);
    }

    static TierRules realmRules() throws Exception {
        return ProfileService.load(REALM, "x").rules();
    }

    @Test
    @SuppressWarnings("unchecked")
    void theShadowAgreesOnEveryStoredLadder() throws Exception {
        TierRules rules = realmRules();
        List<Map<String, Object>> rows = storedLadders();
        assertEquals(348, rows.size());
        int decided = 0, undecided = 0;
        for (Map<String, Object> r : rows) {
            Map<String, Object> lad = (Map<String, Object>) r.get("ladder");
            Map<String, Object> s = TierShadow.compare(lad, rules);
            String where = r.get("source") + " " + r.get("id");
            assertEquals(true, s.get("match"), where + " " + s);
            assertEquals(TaskFamilyWorkflowImpl.computeTier(lad), s.get("profile"), where);
            if (s.get("profile") != null) {
                decided++;
                assertEquals(r.get("recorded"), s.get("profile"), where);
            } else {
                undecided++;
                assertEquals("sol", s.get("missing_stage"), where);
            }
        }
        assertEquals(338, decided);
        assertEquals(10, undecided);
    }

    @Test
    void theRulesEqualComputeTierOnEveryCountCombination() throws Exception {
        TierRules rules = realmRules();
        int n = 0;
        for (int L = 0; L < 5; L++) for (int H = 0; H < 5; H++) for (int HB = 0; HB < 5; HB++)
            for (int S = -1; S < 9; S++) for (int O = -1; O < 5; O++) for (int OB = 0; OB < (O < 0 ? 1 : 5); OB++) {
                Map<String, Object> lad = new HashMap<>();
                lad.put("luna", Map.of("passes", L));
                lad.put("haiku", Map.of("passes", H, "blocked", HB));
                if (S >= 0) lad.put("sol", Map.of("passes", S));
                if (O >= 0) lad.put("opus", Map.of("passes", O, "blocked", OB));
                assertEquals(TaskFamilyWorkflowImpl.computeTier(lad), rules.decide(lad), lad.toString());
                n++;
            }
        assertTrue(n > 30000);
    }

    @Test
    void aChangedThresholdIsCaught() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("mutant"));
        Files.writeString(dir.resolve("profile.toml"), Files.readString(REALM.resolve("profile.toml"))
                .replace("{ when = \"opus.passes <= 2\", tier = \"HARD\" }", "{ when = \"opus.passes <= 1\", tier = \"HARD\" }"));
        TierRules mutant = ProfileService.load(dir, "x").rules();
        long bad = 0;
        for (Map<String, Object> r : storedLadders()) {
            @SuppressWarnings("unchecked") Map<String, Object> lad = (Map<String, Object>) r.get("ladder");
            if (!Boolean.TRUE.equals(TierShadow.compare(lad, mutant).get("match"))) bad++;
        }
        assertTrue(bad > 0, "a stricter HARD rule must disagree somewhere");
    }

    static Map<String, Object> decided(String id, String fam, int v, Map<String, Object> ladder) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("id", id); ev.put("type", "tier.decided"); ev.put("family_id", fam); ev.put("version", v); ev.put("payload", ladder);
        return ev;
    }

    static Map<String, Object> hardLadder(String tier) {
        Map<String, Object> lad = new LinkedHashMap<>();
        lad.put("luna", Map.of("passes", 1)); lad.put("haiku", Map.of("passes", 0));
        lad.put("sol", Map.of("passes", 2)); lad.put("opus", Map.of("passes", 1)); lad.put("tier", tier);
        return lad;
    }

    @Test
    @SuppressWarnings("unchecked")
    void aPinnedFamilyIsCheckedAgainstItsPinnedProfileEvenAfterTheProfileChanges() throws Exception {
        ProfileService.Loaded pin = profiles.pin("realm-terminalcraft");
        pins.put("fam-a", new TierShadow.Pin(pin.id(), pin.sha256()));
        Path toml = tmp.resolve("profiles/realm-terminalcraft/profile.toml");
        Files.writeString(toml, Files.readString(toml).replace("opus.passes <= 2", "opus.passes <= 0"));
        shadow.onEvent(new EventApplied(decided("e1", "fam-a", 3, hardLadder("HARD"))));
        assertEquals(1, published.size());
        Object[] p = published.get(0);
        assertEquals("tier.shadow", p[0]);
        assertEquals("fam-a", p[1]);
        assertEquals(3, p[2]);
        Map<String, Object> out = (Map<String, Object>) p[3];
        assertEquals("HARD", out.get("java"));
        assertEquals("HARD", out.get("profile"));
        assertEquals(true, out.get("match"));
        assertEquals(true, out.get("pinned"));
        assertEquals(pin.sha256(), out.get("profile_sha256"));
        assertEquals("e1", out.get("decided_event"));
        assertTrue(notified.isEmpty());
    }

    @Test
    @SuppressWarnings("unchecked")
    void aMismatchRaisesOneNotification() throws Exception {
        ProfileService.Loaded pin = profiles.pin("realm-terminalcraft");
        pins.put("fam-b", new TierShadow.Pin(pin.id(), pin.sha256()));
        shadow.onEvent(new EventApplied(decided("e2", "fam-b", 1, hardLadder("MEDIUM"))));
        Map<String, Object> out = (Map<String, Object>) published.get(0)[3];
        assertEquals(false, out.get("match"));
        assertEquals("MEDIUM", out.get("java"));
        assertEquals("HARD", out.get("profile"));
        assertEquals(1, notified.size());
        assertArrayEquals(new String[]{"error", "tier.shadow_mismatch", "fam-b"}, Arrays.copyOf(notified.get(0), 3));
        assertEquals("tier-shadow:e2", notified.get(0)[4]);
    }

    @Test
    @SuppressWarnings("unchecked")
    void aFamilyFromBeforeProfilesIsCheckedAgainstTheCurrentDefault() {
        shadow.onEvent(new EventApplied(decided("e3", "legacy-x", 2, hardLadder("HARD"))));
        Map<String, Object> out = (Map<String, Object>) published.get(0)[3];
        assertEquals(false, out.get("pinned"));
        assertEquals("realm-terminalcraft", out.get("profile_id"));
        assertEquals(true, out.get("match"));
        assertTrue(notified.isEmpty());
    }

    @Test
    @SuppressWarnings("unchecked")
    void anUndecidableLadderMatchesLikeComputeTier() {
        Map<String, Object> lad = new LinkedHashMap<>();
        lad.put("luna", Map.of("passes", 0)); lad.put("haiku", Map.of("passes", 0)); lad.put("tier", "NONE_ZERO_PASS");
        shadow.onEvent(new EventApplied(decided("e4", "ext-1", 1, lad)));
        Map<String, Object> out = (Map<String, Object>) published.get(0)[3];
        assertNull(out.get("profile"));
        assertEquals("sol", out.get("missing_stage"));
        assertEquals(true, out.get("match"));
        assertTrue(notified.isEmpty());
    }

    @Test
    @SuppressWarnings("unchecked")
    void aPinThatCannotBeFoundIsReportedNotGuessed() {
        pins.put("fam-c", new TierShadow.Pin("realm-terminalcraft", "0".repeat(64)));
        shadow.onEvent(new EventApplied(decided("e5", "fam-c", 1, hardLadder("HARD"))));
        Map<String, Object> out = (Map<String, Object>) published.get(0)[3];
        assertEquals(false, out.get("match"));
        assertNull(out.get("profile"));
        assertTrue(String.valueOf(out.get("error")).contains("neither archived"));
        assertEquals("tier.shadow_error", notified.get(0)[1]);
    }

    @Test
    void aProfileThatDecidesAnIncompleteLadderDoesNotMatch() {
        TierRules rules = new TierRules(List.of(Map.of("when", "true", "tier", "HARD")), List.of("HARD"), null);
        assertEquals(false, TierShadow.compare(Map.of("tier", "HARD"), rules).get("match"));
    }

    @Test
    void otherEventsAreIgnored() {
        for (String type : List.of("tier.shadow", "family.final", "run.finished", "tier.overridden")) {
            Map<String, Object> ev = decided("x", "fam-a", 1, hardLadder("HARD"));
            ev.put("type", type);
            shadow.onEvent(new EventApplied(ev));
        }
        assertTrue(published.isEmpty() && notified.isEmpty());
    }

    @Test
    void aFailingPublisherNeverThrowsIntoTheConsumer() {
        TierShadow broken = new TierShadow(fid -> new TierShadow.Pin(null, null),
                (type, fam, ver, payload) -> { throw new IllegalStateException("kafka down"); },
                (level, kind, fam, text, dedupe) -> notified.add(new String[]{level, kind, fam, text, dedupe}), profiles);
        assertDoesNotThrow(() -> broken.onEvent(new EventApplied(decided("e6", "fam-d", 1, hardLadder("MEDIUM")))));
        assertEquals("tier.shadow_mismatch", notified.get(0)[1]);
    }
}
