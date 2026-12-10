package pipeline.queue;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.Map;

/** Approach queue API (behind AuthFilter, like everything under /api). */
@RestController
@RequestMapping("/api")
public class QueueController {
    private final QueueService queue;

    public QueueController(QueueService queue) {
        this.queue = queue;
    }

    @GetMapping("/queue")
    public Map<String, Object> list(@RequestParam(required = false) String all, @RequestParam(required = false) String dryrun) {
        return queue.list(all != null && (all.equals("1") || all.equalsIgnoreCase("true")),
                dryrun != null && (dryrun.equals("1") || dryrun.equalsIgnoreCase("true")));
    }

    @PostMapping("/queue")
    public Map<String, Object> add(@RequestBody Map<String, Object> body) {
        java.util.Map<String, Object> b = new java.util.LinkedHashMap<>(body);
        b.remove("_dryrun");   // dry-run items come only from the internal API
        b.remove("kind");      // rework items come only from POST /api/families/{id}/micro1/rework
        b.remove("family_id");
        return queue.add(b);
    }

    /** G37: {"confirmed": bool}; returns the item. */
    @PostMapping("/queue/{id}/licence")
    public Map<String, Object> licence(@PathVariable String id, @RequestBody Map<String, Object> body) {
        return queue.setLicence(id, body.get("confirmed"));
    }

    /** {"path": "/home/coder/evals/tasks/archive/iterations/<folder>"} (or null to clear): resume that partial build. */
    @PostMapping("/queue/{id}/resume-from")
    public Map<String, Object> resumeFrom(@PathVariable String id, @RequestBody Map<String, Object> body) {
        return queue.setResumeFrom(id, body.get("path"));
    }

    @PostMapping("/queue/{id}/move")
    public Map<String, Object> move(@PathVariable String id, @RequestBody Map<String, Object> body) {
        return queue.move(id, body.get("position"));
    }

    @PostMapping("/queue/{id}/remove")
    public Map<String, Object> remove(@PathVariable String id) {
        return queue.remove(id);
    }

    @PostMapping("/queue/{id}/start-now")
    public Map<String, Object> startNow(@PathVariable String id) {
        return queue.startNow(id);
    }

    @PostMapping("/settings/max-active")
    public Map<String, Object> maxActive(@RequestBody Map<String, Object> body) {
        return queue.setMaxActive(body.get("value"));
    }

    @ExceptionHandler(QueueService.QueueException.class)
    public ResponseEntity<?> failed(QueueService.QueueException e) {
        return ResponseEntity.status(e.status).body(Map.of("error", e.getMessage()));
    }
}
