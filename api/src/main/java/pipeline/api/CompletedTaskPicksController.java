package pipeline.api;

import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;

import java.util.Map;
import java.util.UUID;

/** Pickup for completed pipeline builds, separate from queue and SWE picks. */
@RestController
@RequestMapping("/api/families/{id}/pick")
public class CompletedTaskPicksController {
    private final JdbcTemplate jdbc;

    public CompletedTaskPicksController(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    @PostMapping
    public ResponseEntity<?> pick(@PathVariable String id, @RequestBody Map<String, Object> body) {
        String name = picker(body);
        if (name == null) return Ctl.err(400, "Enter a display name of 1–80 characters.");
        var inserted = jdbc.queryForList("""
                insert into completed_task_picks(family_id, pick_id, picked_by)
                select id, ?, ? from families where id=? and status='final' and not legacy and not dryrun
                for update
                on conflict (family_id) do nothing
                returning pick_id, picked_by, picked_at
                """, UUID.randomUUID(), name, id);
        if (!inserted.isEmpty()) return ResponseEntity.status(201).body(inserted.getFirst());
        if (Boolean.FALSE.equals(jdbc.queryForObject("select exists(select 1 from families where id=?)", Boolean.class, id)))
            return Ctl.err(404, "No such task.");
        var existing = jdbc.queryForList("select picked_by, picked_at from completed_task_picks where family_id=?", id);
        return Ctl.err(409, existing.isEmpty() ? "Only completed pipeline builds can be picked." : "This task is already picked. Refresh to see who took it.");
    }

    @PostMapping("/release")
    public ResponseEntity<?> release(@PathVariable String id, @RequestBody Map<String, Object> body) {
        String name = picker(body);
        if (name == null) return Ctl.err(400, "Enter the display name used to pick the task.");
        UUID pick;
        try { pick = UUID.fromString(Ctl.str(body.get("pick_id"))); }
        catch (IllegalArgumentException e) { return Ctl.err(400, "A valid pick ID is required."); }
        return jdbc.update("delete from completed_task_picks where family_id=? and pick_id=? and picked_by=?", id, pick, name) == 1
                ? ResponseEntity.ok(Map.of("released", true))
                : Ctl.err(409, "The name does not match, or the pick has changed. Refresh and try again.");
    }

    private static String picker(Map<String, Object> body) {
        if (!(body.get("picked_by") instanceof String raw)) return null;
        String name = raw.strip();
        return name.isEmpty() || name.length() > 80 || name.codePoints().anyMatch(Character::isISOControl) ? null : name;
    }
}
