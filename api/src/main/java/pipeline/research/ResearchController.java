package pipeline.research;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;

import java.util.List;
import java.util.Map;

/** Research intake API (behind AuthFilter, like everything under /api). */
@RestController
@RequestMapping("/api/research")
public class ResearchController {
    private final ResearchService research;

    public ResearchController(ResearchService research) {
        this.research = research;
    }

    @PostMapping(consumes = "multipart/form-data")
    public Map<String, Object> submit(@RequestParam(required = false, defaultValue = "") String title,
                                      @RequestParam(required = false, defaultValue = "") String notes,
                                      @RequestParam(required = false, defaultValue = "") String urls,
                                      @RequestParam(required = false) List<MultipartFile> files) throws Exception {
        return research.submit(title, notes, urls, files);
    }

    @PostMapping("/run-next")
    public Map<String, Object> runNext(@RequestParam String first) {
        return research.runNext(first);
    }

    @GetMapping
    public Map<String, Object> list() {
        return research.list();
    }

    @GetMapping("/{id}")
    public Map<String, Object> detail(@PathVariable String id) {
        return research.detail(id);
    }

    @PostMapping("/proposals/{pid}/approve")
    public Map<String, Object> approve(@PathVariable String pid) {
        return research.approve(pid);
    }

    @PostMapping("/proposals/{pid}/comment")
    public Map<String, Object> comment(@PathVariable String pid, @RequestBody(required = false) Map<String, Object> body) {
        return research.comment(pid, body == null || body.get("comment") == null ? "" : String.valueOf(body.get("comment")));
    }

    @PostMapping("/proposals/{pid}/reject")
    public Map<String, Object> reject(@PathVariable String pid, @RequestBody(required = false) Map<String, Object> body) {
        return research.reject(pid, body == null || body.get("reason") == null ? null : String.valueOf(body.get("reason")));
    }

    @ExceptionHandler(ResearchService.ResearchException.class)
    public ResponseEntity<?> failed(ResearchService.ResearchException e) {
        return ResponseEntity.status(e.status).body(Map.of("error", e.getMessage()));
    }
}
