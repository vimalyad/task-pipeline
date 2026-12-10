package pipeline.api;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;
import pipeline.events.EventBus;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;
import java.util.stream.Stream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/**
 * Deliverable download: GET /api/families/{id}/versions/{v}/download?kind=clean|full streams a zip of the clean package
 * (data/packages/<fid>/v<N>-clean/) or of the version's whole task folder (dev/ included), with a generated HANDOFF.md at
 * the zip root. Caches are excluded, symlinks are never followed out of the folder, and the zip is capped at 2 GB.
 * Imported families (no pipeline folder) allow kind=full on their recorded source folder. Records package.downloaded.
 */
@RestController
@RequestMapping("/api")
public class DownloadController {
    static final long CAP = 2L << 30;
    static final Set<String> SKIP_DIRS = Set.of("__pycache__", ".pytest_cache", "node_modules", ".venv");

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final RunsController runs;
    private final Path dataDir;

    public DownloadController(JdbcTemplate jdbc, EventBus bus, RunsController runs, @Value("${pipeline.data-dir}") String dataDir) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.runs = runs;
        this.dataDir = Path.of(dataDir);
    }

    @ExceptionHandler(Ctl.Http.class)
    public ResponseEntity<?> failed(Ctl.Http e) {
        return Ctl.err(e);
    }

    record Entry(String rel, Path file, long size) { }

    private static boolean skipped(Path rel) {
        for (Path part : rel) if (SKIP_DIRS.contains(part.toString())) return true;
        return rel.getFileName() != null && rel.getFileName().toString().endsWith(".pyc");
    }

    /** Regular files under root (no caches); a symlink is included only if its real target is a file inside root. */
    private static List<Entry> collect(Path root, List<String> excludePrefixes, List<String> skippedLinks) throws Exception {
        Path real = root.toRealPath();
        List<Entry> out = new ArrayList<>();
        try (Stream<Path> s = Files.walk(root)) {   // does not follow links
            for (Path p : s.sorted().toList()) {
                Path rel = root.relativize(p);
                if (rel.toString().isEmpty() || skipped(rel)) continue;
                String rs = rel.toString().replace('\\', '/');
                if (excludePrefixes.stream().anyMatch(x -> rs.equals(x) || rs.startsWith(x + "/"))) continue;
                if (Files.isSymbolicLink(p)) {
                    Path t;
                    try { t = p.toRealPath(); } catch (Exception e) { skippedLinks.add(rs + " (broken link)"); continue; }
                    if (!t.startsWith(real) || !Files.isRegularFile(t)) { skippedLinks.add(rs + " -> outside the folder or not a file"); continue; }
                    out.add(new Entry(rs, t, Files.size(t)));
                } else if (Files.isRegularFile(p, LinkOption.NOFOLLOW_LINKS)) {
                    out.add(new Entry(rs, p, Files.size(p)));
                }
            }
        }
        return out;
    }

    @GetMapping("/families/{id}/versions/{v}/download")
    public ResponseEntity<StreamingResponseBody> download(@PathVariable String id, @PathVariable int v, @RequestParam(defaultValue = "clean") String kind,
                                      HttpServletRequest req) throws Exception {
        if (!kind.equals("clean") && !kind.equals("full")) throw new Ctl.Http(400, "kind must be clean or full");
        List<Map<String, Object>> fam = jdbc.queryForList("select id, name, legacy, tier from families where id=?", id);
        if (fam.isEmpty()) throw new Ctl.Http(404, "no family " + id);
        Path root;
        Map<String, Object> pkg = jdbc.queryForList("select path, oracle_runs, oracle_passes, created_at from packages where family_id=? and version=?", id, v)
                .stream().findFirst().orElse(null);
        if (kind.equals("clean")) {
            root = dataDir.resolve("packages").resolve(id).resolve("v" + v + "-clean");
            if (!Files.isDirectory(root)) throw new Ctl.Http(404, "no clean package for this draft");
        } else {
            Path own = dataDir.resolve("tasks").resolve(id).resolve("v" + v);
            List<String> vp = jdbc.queryForList("select path from versions where family_id=? and version=? and path is not null", String.class, id, v);
            if (Files.isDirectory(own)) root = own;
            else if (!vp.isEmpty() && Files.isDirectory(Path.of(vp.get(0)))) root = Path.of(vp.get(0));   // imported: archived/source folder
            else throw new Ctl.Http(404, "no task folder for v" + v + " of " + id);
            Path real = root.toRealPath();
            if (!(real.startsWith(dataDir.toRealPath()) || real.startsWith(Path.of("/home/coder/evals")) || real.startsWith(Path.of("/home/coder/runs"))))
                throw new Ctl.Http(403, "the folder of v" + v + " is outside the pipeline's data and task archives");
        }
        List<String> skippedLinks = new ArrayList<>();
        List<String> excluded = new ArrayList<>();
        List<Entry> files = collect(root, List.of(), skippedLinks);
        long total = files.stream().mapToLong(Entry::size).sum();
        if (total > CAP && Files.isDirectory(root.resolve("dev/drill-runs"))) {
            excluded.add("dev/drill-runs");
            skippedLinks.clear();
            files = collect(root, excluded, skippedLinks);
            total = files.stream().mapToLong(Entry::size).sum();
        }
        if (total > CAP) throw new Ctl.Http(413, "the folder holds " + total + " bytes; the download is capped at 2 GB");

        if ("HEAD".equalsIgnoreCase(req.getMethod())) {   // availability check: no zip, no download event
            return ResponseEntity.ok()
                    .contentType(org.springframework.http.MediaType.parseMediaType("application/zip"))
                    .header("Content-Disposition", "attachment; filename=\"" + id + "-v" + v + "-" + kind + ".zip\"")
                    .build();
        }
        String handoff = handoff(id, v, kind, root, files, pkg, skippedLinks, excluded, String.valueOf(fam.get(0).get("tier")));
        String name = id + "-v" + v + "-" + kind + ".zip";
        String actor = Ctl.actor(req);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("kind", kind); ev.put("version", v); ev.put("path", root.toString()); ev.put("files", files.size()); ev.put("bytes", total);
        ev.put("actor", actor); ev.put("excluded", excluded); ev.put("skipped_links", skippedLinks);
        bus.publish("package.downloaded", id, v, ev);
        List<Entry> fl = files;
        StreamingResponseBody body = os -> {
            try (ZipOutputStream z = new ZipOutputStream(os)) {
                z.putNextEntry(new ZipEntry("HANDOFF.md"));
                z.write(handoff.getBytes(StandardCharsets.UTF_8));
                z.closeEntry();
                byte[] buf = new byte[1 << 16];
                for (Entry e : fl) {
                    if (e.rel().equals("HANDOFF.md")) continue;
                    z.putNextEntry(new ZipEntry(e.rel()));
                    try (InputStream in = Files.newInputStream(e.file())) {
                        int n;
                        while ((n = in.read(buf)) > 0) z.write(buf, 0, n);
                    }
                    z.closeEntry();
                }
            }
        };
        return ResponseEntity.ok()
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"" + name + "\"")
                .contentType(MediaType.parseMediaType("application/zip"))
                .body(body);
    }

    private String handoff(String id, int v, String kind, Path root, List<Entry> files, Map<String, Object> pkg, List<String> skippedLinks,
                           List<String> excluded, String tier) throws Exception {
        StringBuilder s = new StringBuilder();
        // AI pre-screen draft (instruction_mode ai_draft): a prominent warning above everything else; the file stays for reference
        String origin = jdbc.queryForList("select origin from instructions where family_id=? and version=? and status='submitted'", String.class, id, v)
                .stream().findFirst().orElse(null);
        if ("ai_draft".equals(origin)) {
            s.append("> **WARNING: AI-WRITTEN INSTRUCTION.** instruction.md in this package was written by AI for pre-screening only. "
                    + "Micro1 requires you to write it yourself; replace it before rv submit.\n\n");
        }
        s.append("# Handoff: ").append(id).append(" v").append(v).append(" (").append(kind).append(")\n\n");
        s.append("- Family: `").append(id).append("`\n- Version: v").append(v).append("\n- Kind: ").append(kind)
                .append(kind.equals("clean") ? " (Daytona shims stripped, author fields written)" : " (whole task folder, dev/ included)").append('\n');
        s.append("- Source folder: `").append(root).append("`\n- Pipeline tier (pre-screen): ").append(tier).append('\n');
        s.append("- Generated: ").append(Instant.now()).append("\n\n");
        s.append("## Clean-package oracle (advisory)\n\n");
        if (pkg == null) s.append("No clean package was recorded for this version.\n\n");
        else s.append("Oracle on the stripped package: ").append(pkg.get("oracle_passes")).append(" of ").append(pkg.get("oracle_runs"))
                .append(" runs passed (Daytona). This is ADVISORY: the stripped image may hang on Daytona without the USER root shim. "
                        + "The authoritative check is `rv oracle` on a Docker host.\n\n");
        s.append("## Built outside rv (declare this in the Realm task comments)\n\n");
        List<Map<String, Object>> ar;
        try { ar = runs.agentRuns(id); } catch (Exception e) { ar = List.of(); }
        if (ar.isEmpty()) s.append("No agent runs are recorded for this family (imported work: see its own history).\n");
        else {
            s.append("| Role | Version | Engine | Model | Started | Status |\n|---|---|---|---|---|---|\n");
            for (Map<String, Object> r : ar)
                s.append("| ").append(r.get("role")).append(" | ").append(r.get("version") == null ? "" : "v" + r.get("version")).append(" | ")
                        .append(Ctl.str(r.get("engine"))).append(" | ").append(Ctl.str(r.get("model"))).append(" | ")
                        .append(Ctl.str(r.get("started_at"))).append(" | ").append(Ctl.str(r.get("status"))).append(" |\n");
        }
        s.append("\nThe task was designed, built, validated and pre-screened by the autonomous pipeline (agents above, Harbor on Daytona), "
                + "not inside an rv session.\n\n");
        s.append("## What the human must still do\n\n");
        if ("ai_draft".equals(origin))
            s.append("0. The `instruction.md` included here is an AI pre-screen draft (the model tests ran on it). Do not submit, edit or "
                    + "\"humanize\" it: write a new one yourself from the task files.\n");
        s.append("1. Write `instruction.md` yourself (Micro1 forbids AI-written instructions; do not humanize AI text), and write or rewrite every "
                + "technical document under `environment/` yourself.\n");
        s.append("2. `rv init --realm terminalcraft` (same domain and subdomain as the Realm task), then copy these files into the new folder.\n");
        s.append("3. Work inside a recorded rv session for every change from here on.\n");
        s.append("4. Run `rv check`, `rv oracle` three times (all must pass), `rv probe`, then `rv submit --full-check`.\n");
        s.append("5. Realm: upload, validate, submit build, oracle, the run ladder, a verdict and a rationale in your own words for every run, "
                + "Flow QC and run QC, the final verdict, Submit for Review; reply to every review point.\n");
        s.append("6. Declare in the task comments which parts were made outside rv (the section above).\n\n");
        s.append("## File fingerprints (sha256)\n\n");
        if (!excluded.isEmpty()) s.append("Excluded to stay under 2 GB: ").append(String.join(", ", excluded)).append("\n\n");
        if (!skippedLinks.isEmpty()) s.append("Symlinks not followed: ").append(String.join("; ", skippedLinks)).append("\n\n");
        s.append("```\n");
        for (Entry e : files) if (!e.rel().equals("HANDOFF.md")) s.append(Ctl.sha256(e.file())).append("  ").append(e.rel()).append('\n');
        s.append("```\n");
        return s.toString();
    }
}
