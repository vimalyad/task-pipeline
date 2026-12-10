package pipeline.profile;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;

import static org.junit.jupiter.api.Assertions.*;

class ProfileServiceTest {
    static final Path ROOT = TierRulesParityTest.ROOT;

    @TempDir
    Path tmp;

    ProfileService service(Path profiles) {
        return new ProfileService(profiles.toString(), tmp.resolve("data").toString(), "realm-terminalcraft");
    }

    Path copyRealm() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("profiles/realm-terminalcraft"));
        Files.copy(ROOT.resolve("profiles/realm-terminalcraft/profile.toml"), dir.resolve("profile.toml"));
        return dir;
    }

    @Test
    void bothProfilesLoad() throws Exception {
        ProfileService.Loaded realm = ProfileService.load(ROOT.resolve("profiles/realm-terminalcraft"), "x");
        assertEquals("realm-terminalcraft", realm.id());
        assertEquals(List.of("luna", "haiku", "sol", "opus"), realm.stages());
        assertEquals(9, realm.rules().size());
        assertEquals(List.of("NONE", "NONE_BLOCKED", "NONE_TOO_EASY", "NONE_ZERO_PASS", "EASY", "MEDIUM", "HARD"), realm.rules().tiers());
        ProfileService.Loaded helix = ProfileService.load(ROOT.resolve("profiles/helix-swe-multimodal"), "y");
        assertEquals("helix-swe-multimodal", helix.id());
        assertTrue(helix.stages().contains("frontier"));
    }

    @Test
    void pinningArchivesTheProfileOnceAndNeverOverwrites() throws Exception {
        Path src = copyRealm();
        ProfileService s = service(tmp.resolve("profiles"));
        ProfileService.Loaded a = s.pin("realm-terminalcraft");
        assertEquals(ProfileService.hash(src), a.sha256());
        Path archived = tmp.resolve("data/store/profiles").resolve(a.sha256());
        assertEquals(Files.readString(src.resolve("profile.toml")), Files.readString(archived.resolve("profile.toml")));
        assertEquals(a.sha256(), ProfileService.hash(archived));
        long mtime = Files.getLastModifiedTime(archived.resolve("profile.toml")).toMillis();
        assertEquals(a.sha256(), s.pin("realm-terminalcraft").sha256());
        assertEquals(mtime, Files.getLastModifiedTime(archived.resolve("profile.toml")).toMillis());
        try (Stream<Path> left = Files.list(tmp.resolve("data/store/profiles"))) {
            assertEquals(List.of(archived), left.toList());   // no temporary folders left behind
        }

        Files.writeString(src.resolve("profile.toml"), Files.readString(src.resolve("profile.toml")) + "\n# edited\n");
        ProfileService fresh = service(tmp.resolve("profiles"));
        assertEquals(a.sha256(), fresh.rules("realm-terminalcraft", a.sha256()).sha256());
        assertNotEquals(a.sha256(), fresh.rules("realm-terminalcraft", null).sha256());
        ProfileService.Loaded b = fresh.pin("realm-terminalcraft");
        assertNotEquals(a.sha256(), b.sha256());
        assertTrue(Files.isDirectory(tmp.resolve("data/store/profiles").resolve(b.sha256())));
        assertTrue(Files.isDirectory(archived));
    }

    @Test
    void anUnknownPinOrProfileIsRefused() throws Exception {
        copyRealm();
        ProfileService s = service(tmp.resolve("profiles"));
        assertThrows(NoSuchFileException.class, () -> s.rules("realm-terminalcraft", "f".repeat(64)));
        assertThrows(IllegalArgumentException.class, () -> s.pin("../etc"));
        assertThrows(NoSuchFileException.class, () -> s.pin("no-such-profile"));
        ProfileService.Loaded a = s.pin("realm-terminalcraft");
        assertThrows(IllegalArgumentException.class, () -> s.rules("helix-swe-multimodal", a.sha256()));
    }

    @Test
    void aProfileWhoseIdIsNotItsFolderIsNotPinned() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("profiles/other"));
        Files.copy(ROOT.resolve("profiles/realm-terminalcraft/profile.toml"), dir.resolve("profile.toml"));
        assertThrows(IllegalArgumentException.class, () -> service(tmp.resolve("profiles")).pin("other"));
        assertFalse(Files.exists(tmp.resolve("data/store/profiles")));
    }
}
