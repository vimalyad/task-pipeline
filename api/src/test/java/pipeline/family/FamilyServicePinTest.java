package pipeline.family;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import pipeline.profile.LadderSpec;
import pipeline.profile.ProfileService;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

/** What create() puts in the workflow input and the family.profile event when it pins a new family. */
class FamilyServicePinTest {
    static final Path ROOT = Path.of("..").toAbsolutePath().normalize();

    @TempDir
    Path tmp;

    FamilyService service(String defaultProfile) throws Exception {
        for (String id : new String[]{"realm-terminalcraft", "helix-swe-multimodal"}) {
            Path dir = Files.createDirectories(tmp.resolve("profiles").resolve(id));
            Files.copy(ROOT.resolve("profiles").resolve(id).resolve("profile.toml"), dir.resolve("profile.toml"));
        }
        ProfileService profiles = new ProfileService(tmp.resolve("profiles").toString(), tmp.resolve("data").toString(), defaultProfile);
        return new FamilyService(null, null, null, null, profiles, null, tmp.resolve("data").toString(), tmp.resolve("config").toString());
    }

    @Test
    @SuppressWarnings("unchecked")
    void aPinnedFamilyGetsItsProfilesLadderInItsInput() throws Exception {
        FamilyService.Pin pin = service("realm-terminalcraft").pinProfile("fam-1");
        String sha = ProfileService.hash(tmp.resolve("profiles/realm-terminalcraft"));
        assertEquals(Map.of("profile_id", "realm-terminalcraft", "profile_sha256", sha), pin.event());
        assertEquals("realm-terminalcraft", pin.input().get("id"));
        assertEquals(sha, pin.input().get("sha256"));
        Map<String, Object> ladder = (Map<String, Object>) pin.input().get("ladder");
        assertEquals(LadderSpec.fromProfile(ProfileService.load(ROOT.resolve("profiles/realm-terminalcraft"), "x").data()), ladder);
        // the input goes through Temporal's JSON converter: it must come back as the same ladder
        ObjectMapper om = new ObjectMapper();
        Map<String, Object> back = om.readValue(om.writeValueAsString(pin.input()), Map.class);
        assertEquals(ladder, LadderSpec.of((Map<String, Object>) back.get("ladder")).toMap());
        assertTrue(Files.isDirectory(tmp.resolve("data/store/profiles").resolve(sha)));
    }

    @Test
    void aProfileWhoseLadderTheWorkflowCannotRunLeavesTheFamilyUnpinned() throws Exception {
        FamilyService.Pin pin = service("helix-swe-multimodal").pinProfile("fam-2");
        assertNull(pin.input());
        assertNull(pin.event().get("profile_id"));
        assertEquals("helix-swe-multimodal", pin.event().get("requested"));
        assertTrue(String.valueOf(pin.event().get("error")).contains("variant stages are not supported by the workflow"), String.valueOf(pin.event()));
    }

    @Test
    void aMissingProfileLeavesTheFamilyUnpinned() throws Exception {
        FamilyService.Pin pin = service("no-such-profile").pinProfile("fam-3");
        assertNull(pin.input());
        assertNull(pin.event().get("profile_id"));
        assertTrue(pin.event().containsKey("error"));
    }
}
