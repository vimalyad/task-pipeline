package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;

import java.io.InputStream;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.function.BooleanSupplier;
import java.util.stream.Stream;

/** Small helpers shared by the controls-phase controllers. */
final class Ctl {
    private Ctl() { }

    /** HTTP-mappable failure. */
    static class Http extends RuntimeException {
        final int status;
        final Map<String, Object> extra;
        Http(int status, String msg) { this(status, msg, Map.of()); }
        Http(int status, String msg, Map<String, Object> extra) { super(msg); this.status = status; this.extra = extra; }
    }

    static ResponseEntity<?> err(int status, String msg) {
        return ResponseEntity.status(status).body(Map.of("error", msg));
    }

    static ResponseEntity<?> err(Http e) {
        Map<String, Object> b = new LinkedHashMap<>(e.extra);
        b.put("error", e.getMessage());
        return ResponseEntity.status(e.status).body(b);
    }

    /** "mcp:<client>" when the MCP server acted (X-Actor), else the dashboard human. */
    static String actor(HttpServletRequest req) {
        String a = req == null ? null : req.getHeader("X-Actor");
        if (a != null && a.matches("mcp:[A-Za-z0-9._ /-]{1,60}")) return a;
        return "human (dashboard)";
    }

    static boolean isMcp(HttpServletRequest req) {
        return actor(req).startsWith("mcp:");
    }

    static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }

    static Integer intOrNull(Object o) {
        if (o == null) return null;
        if (o instanceof Number n) return n.intValue();
        try { return Integer.parseInt(String.valueOf(o).trim()); } catch (Exception e) { return null; }
    }

    static String sha256(byte[] b) {
        try { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(b)); }
        catch (Exception e) { throw new IllegalStateException(e); }
    }

    static String sha256(Path p) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (InputStream in = Files.newInputStream(p)) {
            byte[] buf = new byte[1 << 16];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
        }
        return HexFormat.of().formatHex(md.digest());
    }

    /** Tree digest of a folder: sha256 over the sorted lines "<sha256 of file>  <relative path>\n" (__pycache__ skipped). */
    static String treeDigest(Path root) throws Exception {
        List<Path> files;
        try (Stream<Path> s = Files.walk(root)) {
            files = s.filter(Files::isRegularFile).filter(p -> !root.relativize(p).toString().contains("__pycache__")).sorted().toList();
        }
        StringBuilder sb = new StringBuilder();
        for (Path f : files) sb.append(sha256(f)).append("  ").append(root.relativize(f).toString().replace('\\', '/')).append('\n');
        return sha256(sb.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }

    static Object jsonValue(ObjectMapper om, Object o) {
        if (o == null) return null;
        String s = o instanceof org.postgresql.util.PGobject pg ? pg.getValue() : String.valueOf(o);
        if (s == null) return null;
        try { return om.readValue(s, Object.class); } catch (Exception e) { return null; }
    }

    @SuppressWarnings("unchecked")
    static Map<String, Object> jsonMap(ObjectMapper om, Object o) {
        Object v = jsonValue(om, o);
        return v instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : new LinkedHashMap<>();
    }

    /** Events are projected asynchronously by the Kafka consumer; wait until the projection shows the change. */
    static boolean await(BooleanSupplier cond, long ms) {
        long until = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < until) {
            try { if (cond.getAsBoolean()) return true; } catch (Exception ignored) { }
            try { Thread.sleep(100); } catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
        }
        try { return cond.getAsBoolean(); } catch (Exception e) { return false; }
    }

    static final Set<String> FINISHED = Set.of("final", "failed", "dropped", "rejected");
}
