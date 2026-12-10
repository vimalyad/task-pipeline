package pipeline.api;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import pipeline.family.FamilyService;
import pipeline.ops.OpsService;
import pipeline.queue.QueueService;

import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.*;

/**
 * limitfb: Claude-limit flag, queue intake pause and the health agent's last result.
 * GET /api/claude-limit, POST /api/claude-limit {limited, until?, reason?};
 * GET /api/queue/intake, POST /api/queue/intake {paused, reason?};
 * GET /api/health;
 * POST /api/internal/dryrun/claude-limit {limited, until?} (dry-run token; the dry-run scope only).
 */
@RestController
@RequestMapping("/api")
public class OpsController {
    private final OpsService ops;
    private final QueueService queue;
    private final FamilyService families;
    private final Path dataDir;

    public OpsController(OpsService ops, QueueService queue, FamilyService families, @Value("${pipeline.data-dir}") String dataDir) {
        this.ops = ops;
        this.queue = queue;
        this.families = families;
        this.dataDir = Path.of(dataDir);
    }

    @GetMapping("/claude-limit")
    public Map<String, Object> claude() {
        return ops.claude("real");
    }

    @PostMapping("/claude-limit")
    public ResponseEntity<?> setClaude(@RequestBody Map<String, Object> body, HttpServletRequest req) {
        if (!(body.get("limited") instanceof Boolean b)) return Ctl.err(400, "limited must be true or false");
        try {
            Map<String, Object> r = ops.setClaude("real", b, body.get("until") == null ? null : String.valueOf(body.get("until")),
                    Ctl.str(body.get("reason")), Ctl.actor(req));
            if (!b) queue.runOnce("claude limit cleared");
            return ResponseEntity.ok(r);
        } catch (IllegalArgumentException e) {
            return Ctl.err(400, e.getMessage());
        }
    }

    @GetMapping("/queue/intake")
    public Map<String, Object> intake() {
        return ops.intake();
    }

    @PostMapping("/queue/intake")
    public ResponseEntity<?> setIntake(@RequestBody Map<String, Object> body, HttpServletRequest req) {
        if (!(body.get("paused") instanceof Boolean b)) return Ctl.err(400, "paused must be true or false");
        Map<String, Object> r = ops.setIntake(b, Ctl.str(body.get("reason")), Ctl.actor(req));
        if (!b) queue.runOnce("intake resumed");
        return ResponseEntity.ok(r);
    }

    @GetMapping("/health")
    public Map<String, Object> health() {
        return ops.health();
    }

    private boolean dryrunAllowed(HttpServletRequest req) {
        if (!families.dryrunEnabled()) return false;
        String given = req.getHeader("X-Dryrun-Token");
        try {
            String token = Files.readString(dataDir.resolve("dryrun").resolve("token")).trim();
            return given != null && token.length() >= 32 && MessageDigest.isEqual(token.getBytes(), given.trim().getBytes());
        } catch (Exception e) {
            return false;
        }
    }

    /** Dry run only: sets or clears the dry-run scope flag (never the real one). */
    @PostMapping("/internal/dryrun/claude-limit")
    public ResponseEntity<?> dryrunClaude(HttpServletRequest req, @RequestBody Map<String, Object> body) {
        if (!dryrunAllowed(req)) return Ctl.err(403, "dry run is disabled or the token is wrong");
        if (!(body.get("limited") instanceof Boolean b)) return Ctl.err(400, "limited must be true or false");
        try {
            Map<String, Object> r = ops.setClaude("dryrun", b, body.get("until") == null ? null : String.valueOf(body.get("until")),
                    "dry run", "dryrun");
            if (!b) queue.runOnce("dry-run claude limit cleared");
            return ResponseEntity.ok(r);
        } catch (IllegalArgumentException e) {
            return Ctl.err(400, e.getMessage());
        }
    }

    @GetMapping("/internal/dryrun/claude-limit")
    public ResponseEntity<?> dryrunClaudeGet(HttpServletRequest req) {
        if (!dryrunAllowed(req)) return Ctl.err(403, "dry run is disabled or the token is wrong");
        return ResponseEntity.ok(ops.claude("dryrun"));
    }
}
