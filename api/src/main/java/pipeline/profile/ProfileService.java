package pipeline.profile;

import com.fasterxml.jackson.dataformat.toml.TomlMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Stream;

/**
 * Profiles (profiles/<id>/profile.toml) as the API sees them: the content hash a family is pinned to, a write-once copy
 * of every pinned profile under data/store/profiles/<sha256>/, and the tier rules of a pinned profile.
 * The hash is the same as worker/pipeline_worker/platforms/profile.py profile_hash().
 */
@Service
public class ProfileService {
    private static final Logger log = LoggerFactory.getLogger(ProfileService.class);
    private final Path profilesDir;
    private final Path archiveDir;
    private final String defaultProfile;
    private final Map<String, Loaded> bySha = new ConcurrentHashMap<>();

    /** data: the parsed profile.toml (LadderSpec.fromProfile reads the ladder from it). */
    public record Loaded(String id, String sha256, Path folder, TierRules rules, List<String> stages, Map<String, Object> data) { }

    public ProfileService(@Value("${pipeline.profiles-dir:/home/coder/pipeline/profiles}") String profilesDir,
                          @Value("${pipeline.data-dir}") String dataDir,
                          @Value("${pipeline.default-profile:realm-terminalcraft}") String defaultProfile) {
        this.profilesDir = Path.of(profilesDir);
        this.archiveDir = Path.of(dataDir).resolve("store").resolve("profiles");
        this.defaultProfile = defaultProfile;
    }

    public String defaultProfile() {
        return defaultProfile;
    }

    /** sha256 over every file of the folder (relative path, NUL, bytes, NUL), in Python's Path order; dot files and __pycache__ skipped. */
    public static String hash(Path folder) throws IOException {
        List<Path> files;
        try (Stream<Path> s = Files.walk(folder)) {
            files = new ArrayList<>(s.filter(Files::isRegularFile).map(folder::relativize)
                    .filter(ProfileService::included).toList());
        }
        files.sort(ProfileService::comparePaths);
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            for (Path rel : files) {
                md.update(rel.toString().getBytes(StandardCharsets.UTF_8));
                md.update((byte) 0);
                md.update(Files.readAllBytes(folder.resolve(rel)));
                md.update((byte) 0);
            }
            return HexFormat.of().formatHex(md.digest());
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static boolean included(Path rel) {
        for (Path part : rel) {
            String p = part.toString();
            if (p.startsWith(".") || p.equals("__pycache__")) return false;
        }
        return true;
    }

    /** Part by part, like Python's PurePath ordering (so "a/b" sorts before "a-b/x"). */
    private static int comparePaths(Path a, Path b) {
        int n = Math.min(a.getNameCount(), b.getNameCount());
        for (int i = 0; i < n; i++) {
            int c = a.getName(i).toString().compareTo(b.getName(i).toString());
            if (c != 0) return c;
        }
        return Integer.compare(a.getNameCount(), b.getNameCount());
    }

    /** Loads and checks one profile folder: its id, stages and tier rules. */
    @SuppressWarnings("unchecked")
    public static Loaded load(Path folder, String sha256) throws IOException {
        Map<String, Object> data = new TomlMapper().readValue(Files.readString(folder.resolve("profile.toml")), Map.class);
        Map<String, Object> profile = table(data, "profile");
        if (!(profile.get("id") instanceof String id) || id.isBlank()) throw new IllegalArgumentException(folder + ": [profile] id is missing");
        List<String> stages = new ArrayList<>();
        Object st = table(data, "evaluate").get("stages");
        for (Object o : st instanceof List<?> l ? l : List.of())
            if (o instanceof Map<?, ?> m && m.get("name") instanceof String name) stages.add(name);
        if (stages.isEmpty()) throw new IllegalArgumentException(folder + ": [[evaluate.stages]] is empty");
        Map<String, Object> decide = table(data, "decide");
        List<String> tiers = new ArrayList<>();
        for (Object t : decide.get("tiers") instanceof List<?> l ? l : List.of()) tiers.add(String.valueOf(t));
        TierRules rules = new TierRules(decide.get("rules") instanceof List<?> l ? l : List.of(), tiers, stages);
        return new Loaded(id, sha256, folder, rules, List.copyOf(stages), data);
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> table(Map<String, Object> data, String key) {
        return data.get(key) instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
    }

    /**
     * The profile a new family is pinned to: its id and hash, with a write-once copy kept in the archive. What is returned is
     * read back from that archived copy, whose content is checked to have the hash, so a profile edited while it was
     * pinned can never pair one content with another content's hash.
     */
    public Loaded pin(String profileId) throws IOException {
        if (profileId == null || !profileId.matches("[a-z0-9][a-z0-9-]*")) throw new IllegalArgumentException("bad profile id " + profileId);
        Path folder = profilesDir.resolve(profileId);
        String sha = hash(folder);
        Loaded p = load(folder, sha);
        if (!p.id().equals(profileId)) throw new IllegalArgumentException(folder + ": [profile] id is " + p.id() + ", not " + profileId);
        Path copy = archive(folder, sha);
        if (!hash(copy).equals(sha)) throw new IOException(copy + " does not have the hash " + sha);
        p = load(copy, sha);
        if (!p.id().equals(profileId)) throw new IllegalArgumentException(copy + ": [profile] id is " + p.id() + ", not " + profileId);
        bySha.putIfAbsent(sha, p);
        return p;
    }

    /** Copies the folder to data/store/profiles/<sha256>/ unless that copy exists; never overwrites. */
    Path archive(Path folder, String sha) throws IOException {
        Path dst = archiveDir.resolve(sha);
        if (Files.isDirectory(dst)) return dst;
        Files.createDirectories(archiveDir);
        Path tmp = Files.createTempDirectory(archiveDir, ".tmp-" + sha.substring(0, 12) + "-");
        try {
            List<Path> files;
            try (Stream<Path> s = Files.walk(folder)) {
                files = s.filter(Files::isRegularFile).map(folder::relativize).filter(ProfileService::included).toList();
            }
            for (Path rel : files) {
                Path to = tmp.resolve(rel.toString());
                Files.createDirectories(to.getParent());
                Files.copy(folder.resolve(rel), to);
            }
            String got = hash(tmp);
            if (!got.equals(sha)) throw new IOException(folder + " changed while it was archived (" + got + " != " + sha + ")");
            try {
                Files.move(tmp, dst, StandardCopyOption.ATOMIC_MOVE);
            } catch (FileAlreadyExistsException | DirectoryNotEmptyException e) {
                log.info("profile archive {} was written by someone else first", dst);
            }
        } finally {
            if (Files.exists(tmp)) deleteTree(tmp);
        }
        return dst;
    }

    private static void deleteTree(Path p) throws IOException {
        try (Stream<Path> s = Files.walk(p)) {
            for (Path x : s.sorted(Comparator.reverseOrder()).toList()) Files.deleteIfExists(x);
        }
    }

    /**
     * The rules a family's tier is checked against. Pinned (sha256 given): the archived copy of exactly that profile, or the
     * profile folder if its content still has that hash. Not pinned (families from before profiles): the profile as it is now.
     */
    public Loaded rules(String profileId, String sha256) throws IOException {
        if (sha256 == null) {
            Path folder = profilesDir.resolve(profileId);
            return load(folder, hash(folder));
        }
        Loaded cached = bySha.get(sha256);
        if (cached != null && cached.id().equals(profileId)) return cached;
        for (Path folder : List.of(archiveDir.resolve(sha256), profilesDir.resolve(profileId))) {
            if (!Files.isRegularFile(folder.resolve("profile.toml")) || !hash(folder).equals(sha256)) continue;
            Loaded p = load(folder, sha256);
            if (!p.id().equals(profileId)) throw new IllegalArgumentException(folder + " holds profile " + p.id() + ", not " + profileId);
            bySha.put(sha256, p);
            return p;
        }
        throw new NoSuchFileException("profile " + profileId + " " + sha256.substring(0, Math.min(12, sha256.length()))
                + " is neither archived in " + archiveDir + " nor the current " + profilesDir.resolve(profileId));
    }
}
