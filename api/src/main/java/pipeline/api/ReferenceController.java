package pipeline.api;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import pipeline.reference.ReferenceService;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Reference library API (behind the dashboard login, like everything under /api):
 * GET /api/reference (the library: entries from each CARD.md front matter, plus the pending count),
 * GET /api/reference/pending (cards the pipeline drafted on family.final / micro1.outcome, waiting for a human),
 * GET /api/reference/cards?status=approved|rejected|pending,
 * POST /api/reference/{id}/approve {"note"?} and POST /api/reference/{id}/reject {"reason"?} (409 unless pending).
 * ?dryrun=1 includes dry-run families' cards.
 */
@RestController
@RequestMapping("/api")
public class ReferenceController {
    private final ReferenceService refs;

    public ReferenceController(ReferenceService refs) {
        this.refs = refs;
    }

    private static boolean flag(String v) {
        return v != null && (v.equals("1") || v.equalsIgnoreCase("true"));
    }

    @GetMapping("/reference")
    public Map<String, Object> library(@RequestParam(required = false) String dryrun) throws Exception {
        return refs.library(flag(dryrun));
    }

    @GetMapping("/reference/pending")
    public Map<String, Object> pending(@RequestParam(required = false) String dryrun) {
        List<Map<String, Object>> c = refs.cards("pending", flag(dryrun));
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("count", c.size());
        out.put("cards", c);
        return out;
    }

    @GetMapping("/reference/cards")
    public Map<String, Object> cards(@RequestParam(defaultValue = "approved") String status, @RequestParam(required = false) String dryrun) {
        if (!List.of("pending", "approved", "rejected").contains(status)) throw new ReferenceService.RefException(400, "status must be pending, approved or rejected");
        List<Map<String, Object>> c = refs.cards(status, flag(dryrun));
        return Map.of("count", c.size(), "cards", c);
    }

    @PostMapping("/reference/{id}/approve")
    public Map<String, Object> approve(@PathVariable String id, @RequestBody(required = false) Map<String, Object> body, HttpServletRequest req) throws Exception {
        return refs.approve(id, Ctl.actor(req), body == null ? null : Ctl.str(body.get("note")));
    }

    @PostMapping("/reference/{id}/reject")
    public Map<String, Object> reject(@PathVariable String id, @RequestBody(required = false) Map<String, Object> body, HttpServletRequest req) throws Exception {
        return refs.reject(id, Ctl.actor(req), body == null ? null : Ctl.str(body.get("reason")));
    }

    @ExceptionHandler(ReferenceService.RefException.class)
    public ResponseEntity<?> failed(ReferenceService.RefException e) {
        return ResponseEntity.status(e.status).body(Map.of("error", e.getMessage()));
    }
}
