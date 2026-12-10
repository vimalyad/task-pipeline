package pipeline.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.client.WorkflowClient;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import pipeline.events.EventBus;
import pipeline.family.FamilyService;
import pipeline.settings.StageConfigService;
import pipeline.workflow.TaskFamilyWorkflow;

import java.nio.file.*;
import java.util.*;

/**
 * Stage actions (workflow signals handled between activities), the human tier override and per-family stage settings.
 * POST /api/families/{id}/actions returns 202 {accepted: true} or 409 with the reason when the action is not allowed now.
 */
@RestController
@RequestMapping("/api")
public class ActionsController {
    static final List<String> ACTIONS = List.of("rerun_validate", "rerun_oracle", "rerun_qc", "rerun_ladder_stage", "retry_stage",
            "skip_stage", "use_version", "repair_from_hold");
    static final List<String> LADDER_STAGES = List.of("luna_haiku", "sol", "opus");
    static final List<String> SKIPPABLE = List.of("qc", "final_qc");
    static final List<String> TIERS = List.of("EASY", "MEDIUM", "HARD", "NONE");

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final WorkflowClient temporal;
    private final ObjectMapper om;
    private final FamilyService families;
    private final StageConfigService stages;

    public ActionsController(JdbcTemplate jdbc, EventBus bus, WorkflowClient temporal, ObjectMapper om, FamilyService families,
                             StageConfigService stages) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.temporal = temporal;
        this.om = om;
        this.families = families;
        this.stages = stages;
    }

    @ExceptionHandler(Ctl.Http.class)
    public ResponseEntity<?> failed(Ctl.Http e) {
        return Ctl.err(e);
    }

    @ExceptionHandler(StageConfigService.Invalid.class)
    public ResponseEntity<?> invalid(StageConfigService.Invalid e) {
        return Ctl.err(400, e.getMessage());
    }

    private TaskFamilyWorkflow wf(String id) {
        return temporal.newWorkflowStub(TaskFamilyWorkflow.class, "family-" + id);
    }

    private Map<String, Object> family(String id) {
        List<Map<String, Object>> r = jdbc.queryForList("""
                select id, status, stage, tier, best_version, legacy, dryrun, holds::text as holds, approach::text as approach,
                  stage_overrides::text as overrides, tier_override::text as tier_override from families where id=?""", id);
        if (r.isEmpty()) throw new Ctl.Http(404, "no family " + id);
        return r.get(0);
    }

    /** Live workflow state when the family is running (null when it is finished or its workflow cannot be queried). */
    private Map<String, Object> live(String id, Map<String, Object> fam) {
        if (Ctl.FINISHED.contains(Ctl.str(fam.get("status")))) return null;
        try { return wf(id).state(); } catch (Exception e) { return null; }
    }

    @SuppressWarnings("unchecked")
    private static List<String> holdKinds(Map<String, Object> live) {
        List<String> k = new ArrayList<>();
        if (live != null && live.get("holds") instanceof List<?> l)
            for (Object o : l) if (o instanceof Map<?, ?> m) k.add(String.valueOf(m.get("kind")));
        return k;
    }

    private boolean versionExists(String id, int v) {
        return jdbc.queryForObject("select count(*) from versions where family_id=? and version=?", Integer.class, id, v) > 0
                || Files.isDirectory(Path.of("/home/coder/pipeline/data/tasks", id, "v" + v));
    }

    // ------------------------------------------------------------------ stage actions
    @PostMapping("/families/{id}/actions")
    @SuppressWarnings("unchecked")
    public ResponseEntity<?> action(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) throws Exception {
        Map<String, Object> fam = family(id);
        String action = Ctl.str(body.get("action"));
        if (!ACTIONS.contains(action)) throw new Ctl.Http(400, "action must be one of " + ACTIONS);
        String stage = body.get("stage") == null ? null : Ctl.str(body.get("stage"));
        String reason = Ctl.str(body.get("reason")).trim();
        Integer v = body.get("version") == null ? null : Ctl.intOrNull(body.get("version"));
        if (body.get("version") != null && (v == null || v < 1)) throw new Ctl.Http(400, "version must be a positive integer");
        if (reason.length() > 5000) throw new Ctl.Http(400, "reason is at most 5000 characters");
        if (Boolean.TRUE.equals(fam.get("legacy")) || id.startsWith("legacy-"))
            throw new Ctl.Http(409, "family " + id + " is imported (legacy): it has no workflow to act on");
        String st = Ctl.str(fam.get("status"));
        Map<String, Object> live = live(id, fam);
        boolean running = live != null;
        if (!running && !Set.of("final", "failed").contains(st)) throw new Ctl.Http(409, "family " + id + " is " + st + " and its workflow is not running");

        String feedback = Ctl.str(body.get("feedback")).trim();
        if (feedback.length() > 20000) throw new Ctl.Http(400, "feedback is at most 20000 characters");
        // action-specific checks
        switch (action) {
            case "repair_from_hold" -> {
                if (feedback.isBlank() && reason.isBlank()) throw new Ctl.Http(400, "repair_from_hold needs feedback for the repair build");
                if (!running) throw new Ctl.Http(409, "family " + id + " is " + st + "; repair_from_hold needs a running family in a qc hold");
                if (!holdKinds(live).contains("qc") && !holdKinds(live).contains("design_rethink"))
                    throw new Ctl.Http(409, "repair_from_hold needs a qc or design_rethink hold (holds: " + holdKinds(live) + ")");
                if (!Boolean.TRUE.equals(live.get("repair_from_hold_supported")))
                    throw new Ctl.Http(409, "this family reached its qc hold before repair_from_hold was deployed (its workflow history "
                            + "cannot take the new step); use retry_stage, release the qc hold, or use_version with a manual edit",
                            Map.of("gated", "started_before_deploy"));
            }
            case "skip_stage" -> {
                if (stage == null || !SKIPPABLE.contains(stage))
                    throw new Ctl.Http(409, "only qc and final_qc can be skipped (never the instruction gate or the ladder decisions)");
                if (reason.isBlank()) throw new Ctl.Http(400, "skip_stage needs a reason");
            }
            case "rerun_ladder_stage" -> {
                if (stage == null || !LADDER_STAGES.contains(stage)) throw new Ctl.Http(400, "stage must be one of " + LADDER_STAGES);
            }
            case "use_version" -> {
                if (v == null) throw new Ctl.Http(400, "use_version needs the manual version");
                List<String> mode = jdbc.queryForList("select coalesce(mode, '') from versions where family_id=? and version=?", String.class, id, v);
                if (mode.isEmpty() || !"manual".equals(mode.get(0)))
                    throw new Ctl.Http(409, "v" + v + " is not a manual version (create one with PUT /api/families/" + id + "/versions/{v}/file)");
                if (!Files.isDirectory(Path.of("/home/coder/pipeline/data/tasks", id, "v" + v))) throw new Ctl.Http(409, "the folder of v" + v + " is missing");
            }
            default -> { }
        }
        if (v != null && !versionExists(id, v)) throw new Ctl.Http(409, "family " + id + " has no version " + v);
        int cur = live == null ? Ctl.intOrNull(Optional.ofNullable(fam.get("best_version")).orElse(0)) : Ctl.intOrNull(live.get("version"));
        int target = v == null ? cur : v;
        if (action.equals("rerun_ladder_stage")
                && jdbc.queryForObject("select count(*) from instructions where family_id=? and version=? and status='submitted'", Integer.class, id, target) == 0)
            throw new Ctl.Http(409, "v" + target + " has not passed the instruction gate, so it has no ladder to rerun");

        Map<String, Object> a = new LinkedHashMap<>();
        a.put("id", UUID.randomUUID().toString());
        a.put("action", action);
        if (v != null) a.put("version", v);
        if (stage != null) a.put("stage", stage);
        if (!reason.isBlank()) a.put("reason", reason);
        if (action.equals("repair_from_hold")) a.put("feedback", feedback.isBlank() ? reason : feedback);
        a.put("actor", Ctl.actor(req));

        if (!running) {
            // a finished family: only use_version continues it (a new workflow run of the SAME family); reworks go through the queue
            if (!action.equals("use_version"))
                throw new Ctl.Http(409, "family " + id + " is " + st + "; on a finished family only use_version (a manual version) "
                        + "continues it; for a Micro1 rework use POST /api/families/" + id + "/micro1/rework");
            List<Integer> par = jdbc.queryForList("select parent from versions where family_id=? and version=?", Integer.class, id, v);
            if (!par.isEmpty() && par.get(0) != null) a.put("parent", par.get(0));
            bus.publish("action.requested", id, v, a);
            Map<String, Object> extra = new LinkedHashMap<>();
            extra.put("start_action", a);
            try {
                families.continueFamily(id, "use_version", extra);
            } catch (IllegalStateException e) {
                throw new Ctl.Http(409, e.getMessage());
            } catch (io.temporal.client.WorkflowExecutionAlreadyStarted e) {
                throw new Ctl.Http(409, "the workflow of " + id + " is still running; try again in a moment");
            }
            return ResponseEntity.status(202).body(Map.of("accepted", true, "id", a.get("id"), "action", action, "continued", true,
                    "applies", "a new run of the same family: validate, oracle, QC, instruction gate, ladder, clean package"));
        }

        List<String> kinds = holdKinds(live);
        String applies = "at the next step boundary";
        switch (action) {
            case "retry_stage" -> {
                if (kinds.stream().noneMatch(k -> Set.of("error", "budget", "usage_limit", "qc").contains(k))) {
                    if (kinds.contains("instruction"))
                        throw new Ctl.Http(409, "the family is waiting for its instruction.md (PUT /api/families/" + id + "/instruction); nothing to retry",
                                Map.of("holds", kinds));
                    throw new Ctl.Http(409, "nothing has failed and no retriable hold is set (error, budget, usage_limit, qc)", Map.of("holds", kinds));
                }
                applies = kinds.contains("error") ? "now: the error hold is released and the failed step runs again"
                        : kinds.contains("budget") ? "now: the budget hold is released and the budget is checked again"
                        : kinds.contains("usage_limit") ? "now: the usage-limit wait ends"
                        : "at the next step boundary: QC reruns; the qc hold is released if it passes";
            }
            case "repair_from_hold" -> {
                applies = "now: the qc hold is released; one repair build with your feedback, then validate, oracle and QC again";
                bus.publish("feedback.received", id, null, Map.of("text", "repair_from_hold: " + a.get("feedback")));
            }
            case "skip_stage" -> applies = "now: " + ("qc".equals(stage) ? "QC is skipped for v" + target
                    + (kinds.contains("qc") ? " and the qc hold is released" : "") : "the final QC review will be skipped");
            case "rerun_ladder_stage" -> {
                if (!(live.get("instruction_versions") instanceof List<?> iv) || !iv.stream().map(String::valueOf).toList().contains(String.valueOf(target)))
                    throw new Ctl.Http(409, "v" + target + " has not passed the instruction gate in this run");
            }
            case "use_version" -> {
                Object stg = live.get("stage");
                if (String.valueOf(stg).startsWith("qc final") || String.valueOf(stg).startsWith("package") || String.valueOf(stg).startsWith("oracle clean"))
                    throw new Ctl.Http(409, "the family is finishing (" + stg + "); use_version after it is final");
                List<Integer> par = jdbc.queryForList("select parent from versions where family_id=? and version=?", Integer.class, id, v);
                if (!par.isEmpty() && par.get(0) != null) a.put("parent", par.get(0));
                applies = "at the next step boundary: the current step (" + stg + ") is abandoned for v" + v;
            }
            default -> { }
        }
        if (Set.of("rerun_validate", "rerun_oracle", "rerun_qc").contains(action) && target <= 0)
            throw new Ctl.Http(409, "the family has no version yet");
        bus.publish("action.requested", id, v, a);
        try {
            wf(id).action(a);
        } catch (Exception e) {
            throw new Ctl.Http(409, "workflow not running: " + e.getMessage());
        }
        return ResponseEntity.status(202).body(Map.of("accepted", true, "id", a.get("id"), "action", action, "applies", applies));
    }

    // ------------------------------------------------------------------ tier override (human)
    @PostMapping("/families/{id}/tier-override")
    public ResponseEntity<?> tierOverride(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
        Map<String, Object> fam = family(id);
        Object t = body.get("tier");
        String tier = t == null ? null : Ctl.str(t).trim().toUpperCase(Locale.ROOT);
        String reason = Ctl.str(body.get("reason")).trim();
        if (tier != null && !TIERS.contains(tier)) throw new Ctl.Http(400, "tier must be one of " + TIERS + " (or null to clear the override)");
        if (tier != null && reason.isBlank()) throw new Ctl.Http(400, "a tier override needs a reason");
        if (reason.length() > 5000) throw new Ctl.Http(400, "reason is at most 5000 characters");
        Integer v = body.get("version") == null ? Ctl.intOrNull(fam.get("best_version")) : Ctl.intOrNull(body.get("version"));
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("tier", tier);
        p.put("reason", reason);
        p.put("version", v);
        p.put("computed_tier", fam.get("tier"));
        p.put("actor", Ctl.actor(req));
        p.put("at", java.time.OffsetDateTime.now().toString());
        bus.publish("tier.overridden", id, v, p);
        Ctl.await(() -> {
            String cur = jdbc.queryForObject("select tier_override::text from families where id=?", String.class, id);
            return tier == null ? cur == null : cur != null && cur.contains("\"" + tier + "\"");
        }, 10_000);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tier_override", tier == null ? null : p);
        out.put("computed_tier", fam.get("tier"));
        return ResponseEntity.ok(out);
    }

    // ------------------------------------------------------------------ per-family stage settings
    @GetMapping("/families/{id}/stage-settings")
    public Map<String, Object> getStageSettings(@PathVariable String id) {
        return effective(id, family(id));
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> effective(String id, Map<String, Object> fam) {
        Map<String, Object> approach = Ctl.jsonMap(om, fam.get("approach"));
        Map<String, Object> overrides = Ctl.jsonMap(om, fam.get("overrides"));
        Map<String, Object> global = (Map<String, Object>) stages.effective().get("stages");
        Map<String, Object> snapshot = approach.get("stages") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
        Map<String, Object> eff = new LinkedHashMap<>();
        for (String name : StageConfigService.STAGES) {
            Map<String, Object> s = new LinkedHashMap<>();
            Object g = snapshot.containsKey(name) ? snapshot.get(name) : global.get(name);   // the worker falls back to the global config
            if (g instanceof Map<?, ?> gm) s.putAll((Map<String, Object>) gm);
            if (overrides.get(name) instanceof Map<?, ?> om2) s.putAll((Map<String, Object>) om2);
            eff.put(name, s);
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("family_id", id);
        out.put("effective", eff);
        out.put("stages", eff);
        out.put("snapshot", snapshot);
        out.put("snapshot_version", approach.get("stages_version"));
        out.put("overrides", overrides);
        out.put("running", !Ctl.FINISHED.contains(Ctl.str(fam.get("status"))));
        out.put("note", "overrides apply to this family's future steps only; stages missing from the snapshot use the global settings");
        return out;
    }

    @PutMapping("/families/{id}/stage-settings")
    @SuppressWarnings("unchecked")
    public ResponseEntity<?> putStageSettings(@PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
        Map<String, Object> fam = family(id);
        if (Boolean.TRUE.equals(fam.get("legacy"))) throw new Ctl.Http(409, "family " + id + " is imported (legacy): it runs no steps");
        Object in = body.containsKey("stages") ? body.get("stages") : body;
        if (!(in instanceof Map<?, ?> inm) || inm.isEmpty()) throw new Ctl.Http(400, "give {stages: {stage: {field: value}}}");
        Map<String, Object> overrides = Ctl.jsonMap(om, fam.get("overrides"));
        for (var e : ((Map<String, Object>) inm).entrySet()) {
            if (!StageConfigService.STAGES.contains(e.getKey())) throw new Ctl.Http(400, "unknown stage '" + e.getKey() + "' (allowed: " + StageConfigService.STAGES + ")");
            if (e.getValue() == null) { overrides.remove(e.getKey()); continue; }   // null clears the stage's override
            if (!(e.getValue() instanceof Map<?, ?> m)) throw new Ctl.Http(400, "stages." + e.getKey() + " must be an object");
            for (Object k : m.keySet())
                if (!StageConfigService.FIELDS.contains(String.valueOf(k))) throw new Ctl.Http(400, "stages." + e.getKey() + ": unknown field '" + k + "'");
            Map<String, Object> cur = overrides.get(e.getKey()) instanceof Map<?, ?> c ? new LinkedHashMap<>((Map<String, Object>) c) : new LinkedHashMap<>();
            cur.putAll((Map<String, Object>) m);
            overrides.put(e.getKey(), cur);
        }
        // validate the resulting effective config of every overridden stage with the global rules
        Map<String, Object> probe = new LinkedHashMap<>(fam);
        try { probe.put("overrides", om.writeValueAsString(overrides)); } catch (Exception ex) { throw new Ctl.Http(400, "bad overrides"); }
        Map<String, Object> eff = (Map<String, Object>) effective(id, probe).get("effective");
        for (String name : overrides.keySet()) StageConfigService.validateStage(name, (Map<String, Object>) eff.get(name));
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("overrides", overrides);
        p.put("changed", in);
        p.put("actor", Ctl.actor(req));
        bus.publish("family.stage_settings", id, null, p);
        String want;
        try { want = om.writeValueAsString(overrides); } catch (Exception ex) { want = "{}"; }
        String w = want;
        Ctl.await(() -> {
            try { return om.readTree(w).equals(om.readTree(jdbc.queryForObject("select stage_overrides::text from families where id=?", String.class, id))); }
            catch (Exception ex) { return false; }
        }, 10_000);
        boolean signalled = false;
        if (!Ctl.FINISHED.contains(Ctl.str(fam.get("status")))) {
            try { wf(id).stageSettings(overrides); signalled = true; } catch (Exception ignored) { }
        }
        Map<String, Object> out = effective(id, family(id));
        out.put("signalled", signalled);
        return ResponseEntity.ok(out);
    }
}
