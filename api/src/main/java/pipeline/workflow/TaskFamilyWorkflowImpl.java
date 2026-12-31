package pipeline.workflow;

import io.temporal.activity.ActivityCancellationType;
import io.temporal.activity.ActivityOptions;
import io.temporal.common.RetryOptions;
import io.temporal.failure.ActivityFailure;
import io.temporal.failure.ApplicationFailure;
import io.temporal.failure.CanceledFailure;
import io.temporal.workflow.ActivityStub;
import io.temporal.workflow.Async;
import io.temporal.workflow.CancellationScope;
import io.temporal.workflow.Promise;
import io.temporal.workflow.Workflow;
import org.slf4j.Logger;
import pipeline.profile.LadderSpec;
import pipeline.profile.TierRules;

import java.time.Duration;
import java.time.Instant;
import java.util.*;

/**
 * One task family: design, build, validate, oracle, QC, human instruction gate, model ladder, then up to N hardening rounds.
 * Tier rules are code (runLadder, computeTier) or, for a family pinned to a profile, that profile's ladder and rules held as
 * data in the workflow input (runProfileLadder). Agents only design, build and revise; a human writes every version's instruction.md.
 *
 * Holds (wave 1, G05): a family waits while any hold is present (user, error, budget, qc, instruction, usage_limit) or,
 * unless it is a dry-run family, while the pipeline is globally paused. Each hold has its own release.
 * Activities run in a cancellation scope so drop (and accept) cancel the in-flight step at once (G06).
 *
 * Controls phase: human stage actions arrive as the {@code action} signal. Hold-level actions (retry_stage, skip_stage) apply
 * at once in the signal handler; step actions (rerun_*, use_version) wait in {@code pendingActions} and run at the next step
 * boundary (gate), never in the middle of an activity and never inside the parallel Luna + Haiku stage. use_version abandons
 * the current step and continues from a human-edited (manual) version: validate, oracle, QC, gate, ladder.
 * A second workflow run with the same id continues a finished family: {@code continuation} restores its state, and either
 * {@code rework} (a Micro1 rework: a revision of kind rework, then the usual checks, the ladder and a clean package) or
 * {@code start_action} use_version follows. Both stop after that version's ladder and package it.
 */
public class TaskFamilyWorkflowImpl implements TaskFamilyWorkflow {
    private static final String PY = "pipeline-py";
    private static final String TASKS = "/home/coder/pipeline/data/tasks/";
    private static final List<String> TIERS = List.of("NONE", "EASY", "MEDIUM", "HARD");
    private static final Set<String> HOLD_KINDS = Set.of("user", "error", "budget", "qc", "instruction", "usage_limit", "design_rethink");
    private static final Set<String> STEP_ACTIONS = Set.of("rerun_validate", "rerun_oracle", "rerun_qc", "rerun_ladder_stage", "use_version");
    private static final Logger log = Workflow.getLogger(TaskFamilyWorkflowImpl.class);

    private ActivityStub agentAct, runAct, quickAct, qcAct, emitAct, analyzeAct, cleanupAct;
    private boolean qcOn = true;
    private List<Object> qcBlockOn = new ArrayList<>(List.of("FAIL", "HOLD"));
    private final Map<String, Object> qcLast = new LinkedHashMap<>();

    private String familyId;
    private boolean dryrun;
    private boolean globalPaused;
    private final LinkedHashMap<String, Map<String, Object>> holds = new LinkedHashMap<>();
    private final Map<String, String> emittedHolds = new LinkedHashMap<>();
    private boolean dropRequested;
    private boolean acceptRequested;
    private String forcedAction;
    private String stage = "queued";
    private String status = "running";
    private int version = 0;
    private int revisions = 0;
    private int bestVersion = 0;
    private String bestTier = "NONE";
    private final Map<String, Object> ladders = new LinkedHashMap<>();
    private final List<String> feedbackLog = new ArrayList<>();
    private final Map<Integer, String> instructionSha = new LinkedHashMap<>();
    private final List<Object> packages = new ArrayList<>();
    private final List<Map<String, Object>> unsent = new ArrayList<>();
    private Map<String, Object> ctx = new LinkedHashMap<>();
    private int oracleRuns = 3;
    private String note = "";

    // controls phase
    private final List<Map<String, Object>> pendingActions = new ArrayList<>();
    private final List<Map<String, Object>> actionNotes = new ArrayList<>();
    private final List<Map<String, Object>> actionLog = new ArrayList<>();
    private final Set<Integer> skipQc = new LinkedHashSet<>();
    private boolean skipFinalQc;
    private Map<String, Object> redirect;
    private int maxManual = 0;
    private int rerunSeq = 0;
    private boolean inParallel, inAction, finishing;
    private Map<String, Object> stageSnapshot = new LinkedHashMap<>();
    private Map<String, Object> stageOverrides = new LinkedHashMap<>();
    private boolean stopAfterLadder;
    private String runKind = "new";

    // limitfb. Both changes are behind Workflow.getVersion, so histories recorded before the deploy replay unchanged
    // (getVersion returns DEFAULT_VERSION there and the old code path runs).
    /** Change id: repair_from_hold (one more repair build from a qc hold, then validate, oracle and QC again). */
    static final String V_REPAIR_FROM_HOLD = "repair-from-hold";
    /** Change id: Claude usage-limit waits in callStage no longer use up the 12-round cap. */
    static final String V_LIMIT_ROUNDS = "limit-wait-rounds";
    /** Change id (lessons build): QC that oscillates between "leak" and "underspecified" (QcReview stop_repairs) stops the
     *  repair rounds and puts the family on a design_rethink hold instead of spending more repairs. Evaluated only when a QC
     *  result carries stop_repairs, which no QC result recorded before the deploy does. */
    static final String V_QC_STOP = "qc-stop-rule";
    /** Change id (2026-12-02): the stop rule fires only on a REAL oscillation. A stop_repairs QC result ends the repairs only
     *  when its round kinds (stop_sequence) end in an A -> B -> A flip between "leak" and "underspecified / too easy" over at
     *  least three rounds AND the required-fix count (stop_fix_counts) did not decrease over that window. Evaluated only
     *  after V_QC_STOP, when a QC result carries stop_repairs; histories recorded before the deploy have no marker and keep
     *  the old behaviour on replay. */
    static final String V_QC_STOP_OSC = "qc-stop-oscillation";
    /** Change id (accept bug, 2026-12-01): an accept no longer skips the final QC and the clean package. finish() clears the
     *  accept (evaluated only when an accept is pending at finish), and further accepts while finishing are ignored. */
    static final String V_ACCEPT_FINALIZE = "accept-finalize";
    private boolean finalizeOnAccept;
    /** Change id (profile-driven ladder): a family whose input carries its pinned profile's ladder ({@code profile.ladder},
     *  written by FamilyService when the family is created) runs that ladder and decides its tier with that profile's rules
     *  (runProfileLadder, rerunProfileStep). Checked once per run, and only when the input has a ladder, so families
     *  created before profiles were pinned, and every history recorded before the deploy, keep runLadder and computeTier. */
    static final String V_PROFILE_LADDER = "profile-ladder";
    private LadderSpec profileLadder;          // non-null: this run's ladder and tier rules come from the pinned profile
    private boolean repairFromHoldOk;          // true while this run waits in a qc hold that supports repair_from_hold
    private Map<String, Object> pendingRepair; // the accepted repair_from_hold action (with its feedback)
    private int holdRepairs = 0;

    // ---------------------------------------------------------------- signals and queries
    @Override public void pause() { putHold("user", "paused by operator"); }
    @Override public void resume() { holds.remove("user"); }
    @Override public void feedback(String text) { feedbackLog.add(text); }
    @Override public void setGlobalPaused(boolean p) { globalPaused = p; }

    @Override
    public void release(String kind) {
        if (kind == null || "instruction".equals(kind)) return;   // the instruction hold is released only by a submitted text
        holds.remove(kind);
    }

    @Override
    public void instructionSubmitted(int v, String sha256) {
        instructionSha.put(v, sha256);
        if (v == version) holds.remove("instruction");
    }

    @Override
    public void command(String kind, String text) {
        switch (kind) {
            case "drop" -> dropRequested = true;
            case "accept" -> { if (!finalizeOnAccept) acceptRequested = true; }
            case "harden", "soften", "repair", "reword" -> forcedAction = kind;
            case "pause" -> putHold("user", text == null || text.isBlank() ? "paused by operator" : text);
            case "resume" -> holds.remove("user");
            default -> { }
        }
        if (text != null && !text.isBlank()) feedbackLog.add(kind + ": " + text);
    }

    @Override
    public void manualVersion(int v) {
        maxManual = Math.max(maxManual, v);
    }

    @Override
    @SuppressWarnings("unchecked")
    public void stageSettings(Map<String, Object> overrides) {
        stageOverrides = new LinkedHashMap<>();
        if (overrides != null) for (var e : overrides.entrySet())
            if (e.getValue() instanceof Map<?, ?> m) stageOverrides.put(e.getKey(), new LinkedHashMap<>((Map<String, Object>) m));
        ctx.put("stages", mergedStages());
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> mergedStages() {
        Map<String, Object> merged = new LinkedHashMap<>();
        for (var e : stageSnapshot.entrySet())
            merged.put(e.getKey(), e.getValue() instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : e.getValue());
        for (var e : stageOverrides.entrySet()) {
            Object cur = merged.get(e.getKey());
            Map<String, Object> s = cur instanceof Map<?, ?> m ? (Map<String, Object>) m : new LinkedHashMap<>();
            s.putAll((Map<String, Object>) e.getValue());
            merged.put(e.getKey(), s);
        }
        return merged;
    }

    /** Hold-level actions apply here at once; step actions wait for the next step boundary. */
    @Override
    public void action(Map<String, Object> a0) {
        Map<String, Object> a = new LinkedHashMap<>(a0 == null ? Map.of() : a0);
        String kind = String.valueOf(a.get("action"));
        if (finishing && STEP_ACTIONS.contains(kind)) {
            noteAction(a, "rejected", "the family is finishing (final QC / packaging); try again once it is final");
            return;
        }
        switch (kind) {
            case "retry_stage" -> {
                if (holds.containsKey("error")) {
                    holds.remove("error");
                    noteAction(a, "completed", "released the error hold; the failed step runs again");
                } else if (holds.containsKey("budget")) {
                    holds.remove("budget");
                    noteAction(a, "completed", "released the budget hold; the budget is checked again before the step");
                } else if (holds.containsKey("usage_limit")) {
                    holds.remove("usage_limit");
                    noteAction(a, "completed", "ended the usage-limit wait; the step runs again now");
                } else if (holds.containsKey("qc")) {
                    a.put("action", "rerun_qc");
                    a.put("version", version);
                    a.put("release_qc_on_pass", true);
                    a.put("requested_as", "retry_stage");
                    pendingActions.add(a);
                } else {
                    noteAction(a, "rejected", "nothing has failed and no retriable hold is set (error, budget, usage_limit, qc)");
                }
            }
            case "skip_stage" -> {
                String st = String.valueOf(a.get("stage"));
                if ("qc".equals(st)) {
                    int v = a.get("version") == null ? version : num(a.get("version"));
                    skipQc.add(v);
                    boolean released = holds.containsKey("qc") && v == version;
                    if (released) holds.remove("qc");
                    noteAction(a, "completed", "QC skipped for v" + v + (released ? " (qc hold released; the ladder runs next)" : ""));
                    actionNotes.add(Map.of("type", "stage.skipped", "version", v,
                            "payload", payloadOf(a, Map.of("stage", "qc", "version", v, "released_qc_hold", released))));
                } else if ("final_qc".equals(st)) {
                    skipFinalQc = true;
                    noteAction(a, "completed", "the final QC review will be skipped");
                    actionNotes.add(Map.of("type", "stage.skipped", "version", version,
                            "payload", payloadOf(a, Map.of("stage", "final_qc"))));
                } else {
                    noteAction(a, "rejected", "only qc and final_qc can be skipped");
                }
            }
            case "rerun_validate", "rerun_oracle", "rerun_qc", "rerun_ladder_stage", "use_version" -> pendingActions.add(a);
            case "repair_from_hold" -> {
                // limitfb: only while waiting in a qc hold of a run that supports it (getVersion in flow); the hold is
                // released and flow() runs one more repair build with the feedback, then validate, oracle and QC again
                if (!holds.containsKey("qc") && !holds.containsKey("design_rethink")) {
                    noteAction(a, "rejected", "repair_from_hold needs a qc or design_rethink hold");
                } else if (!repairFromHoldOk) {
                    noteAction(a, "rejected", "this family reached its qc hold before repair_from_hold was deployed; use retry_stage, "
                            + "release the qc hold, or use_version with a manual edit");
                } else if (pendingRepair != null) {
                    noteAction(a, "rejected", "a repair from this hold is already queued");
                } else {
                    pendingRepair = a;
                    holds.remove("qc");
                    holds.remove("design_rethink");
                    noteAction(a, "completed", "qc hold released: one more repair build of v" + version
                            + " with your feedback, then validate, oracle and QC again");
                }
            }
            default -> noteAction(a, "rejected", "unknown action " + kind);
        }
    }

    private Map<String, Object> payloadOf(Map<String, Object> a, Map<String, Object> extra) {
        Map<String, Object> p = new LinkedHashMap<>();
        for (String k : List.of("id", "action", "stage", "version", "reason", "actor", "requested_as"))
            if (a.get(k) != null) p.put(k, a.get(k));
        p.putAll(extra);
        return p;
    }

    /** Queues an action.* event (emitted from the workflow thread at the next sync) and keeps a short log for state(). */
    private void noteAction(Map<String, Object> a, String outcome, String message) {
        noteAction(a, outcome, message, Map.of());
    }

    private void noteAction(Map<String, Object> a, String outcome, String message, Map<String, Object> extra) {
        Map<String, Object> ex = new LinkedHashMap<>(extra);
        ex.put("outcome", outcome);
        ex.put("message", message);
        Map<String, Object> p = payloadOf(a, ex);
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("type", "action." + outcome);
        ev.put("version", a.get("version") == null ? version : num(a.get("version")));
        ev.put("payload", p);
        actionNotes.add(ev);
        Map<String, Object> l = new LinkedHashMap<>(p);
        l.put("at", Instant.ofEpochMilli(Workflow.currentTimeMillis()).toString());
        actionLog.add(l);
        while (actionLog.size() > 30) actionLog.remove(0);
    }

    @SuppressWarnings("unchecked")
    private void flushActionNotes() {
        while (!actionNotes.isEmpty()) {
            Map<String, Object> ev = actionNotes.remove(0);
            emit(String.valueOf(ev.get("type")), num(ev.get("version")), (Map<String, Object>) ev.get("payload"));
        }
    }

    @Override
    public Map<String, Object> state() {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("family_id", familyId); s.put("stage", stage); s.put("status", status);
        s.put("paused", blocked()); s.put("global_paused", globalPaused); s.put("dryrun", dryrun);
        s.put("holds", holdList()); s.put("attention", !holds.isEmpty());
        s.put("version", version); s.put("revisions", revisions); s.put("best_version", bestVersion); s.put("best_tier", bestTier);
        s.put("ladders", ladders); s.put("feedback", feedbackLog); s.put("note", note); s.put("qc", qcLast);
        s.put("awaiting_instruction", holds.containsKey("instruction") ? version : null);
        s.put("packages", packages);
        s.put("run_kind", runKind);
        s.put("pending_actions", new ArrayList<>(pendingActions));
        s.put("actions", new ArrayList<>(actionLog));
        s.put("skip_qc", new ArrayList<>(skipQc));
        s.put("skip_final_qc", skipFinalQc);
        s.put("stage_overrides", stageOverrides);
        s.put("max_manual_version", maxManual);
        s.put("instruction_versions", new ArrayList<>(instructionSha.keySet()));
        s.put("repair_from_hold_supported", repairFromHoldOk && (holds.containsKey("qc") || holds.containsKey("design_rethink")));
        s.put("hold_repairs", holdRepairs);
        return s;
    }

    private void putHold(String kind, String why) {
        Map<String, Object> h = new LinkedHashMap<>();
        h.put("kind", kind); h.put("note", why == null ? "" : why);
        h.put("since", Instant.ofEpochMilli(Workflow.currentTimeMillis()).toString());
        holds.put(kind, h);
    }

    private List<Object> holdList() {
        return new ArrayList<>(holds.values());
    }

    private boolean blocked() {
        return !holds.isEmpty() || (globalPaused && !dryrun);
    }

    private boolean holdsDirty() {
        if (holds.size() != emittedHolds.size()) return true;
        for (var e : holds.entrySet()) if (!Objects.equals(emittedHolds.get(e.getKey()), String.valueOf(e.getValue().get("note")))) return true;
        return false;
    }

    /** Publishes family.hold / family.released for every change since the last sync (holds may change from signals). */
    private void syncHolds() {
        flushActionNotes();
        while (holdsDirty()) {
            Map<String, Map<String, Object>> now = new LinkedHashMap<>(holds);
            List<String> gone = new ArrayList<>();
            for (String k : emittedHolds.keySet()) if (!now.containsKey(k)) gone.add(k);
            List<Map<String, Object>> added = new ArrayList<>();
            for (var e : now.entrySet())
                if (!Objects.equals(emittedHolds.get(e.getKey()), String.valueOf(e.getValue().get("note")))) added.add(e.getValue());
            for (String k : gone) emittedHolds.remove(k);
            for (Map<String, Object> h : added) emittedHolds.put(String.valueOf(h.get("kind")), String.valueOf(h.get("note")));
            for (String k : gone) emit("family.released", null, Map.of("kind", k, "stage", stage));
            for (Map<String, Object> h : added) {
                Map<String, Object> p = new LinkedHashMap<>(h);
                p.put("stage", stage);
                emit("family.hold", null, p);
            }
        }
        flushActionNotes();
    }

    private void setHold(String kind, String why) {
        putHold(kind, why);
        syncHolds();
    }

    private boolean actionsDeferred() {
        return inParallel || inAction || finishing;
    }

    // ---------------------------------------------------------------- main flow
    @Override
    @SuppressWarnings("unchecked")
    public Map<String, Object> run(Map<String, Object> input) {
        familyId = (String) input.get("family_id");
        dryrun = familyId != null && familyId.startsWith("dryrun-") && input.get("dryrun") instanceof Map<?, ?>;
        globalPaused = Boolean.TRUE.equals(input.get("start_paused"));
        String target = String.valueOf(input.getOrDefault("target_tier", "HARD")).toUpperCase(Locale.ROOT);
        if (!TIERS.contains(target) || target.equals("NONE")) target = "HARD";
        // Hardening rounds (alias of the older max_revisions) and mode: until_target stops at the target, always runs all rounds.
        int maxRounds = num(input.containsKey("hardening_rounds") ? input.get("hardening_rounds") : input.getOrDefault("max_revisions", 3));
        String roundsMode = "always".equals(String.valueOf(input.get("hardening_mode"))) ? "always" : "until_target";
        int maxRepairs = num(input.getOrDefault("max_build_repairs", 2));
        oracleRuns = Math.max(1, Math.min(5, num(input.getOrDefault("oracle_runs", 3))));
        Map<String, Object> qcCfg = input.get("qc") instanceof Map<?, ?> qm ? (Map<String, Object>) qm : Map.of();
        qcOn = !Boolean.FALSE.equals(qcCfg.get("enabled"));
        if (qcCfg.get("block_on") instanceof List<?> bl) qcBlockOn = new ArrayList<>(bl);
        int qcTimeoutMin = qcCfg.containsKey("timeout_min") ? Math.max(5, num(qcCfg.get("timeout_min"))) : 45;
        buildStubs(input, qcTimeoutMin);

        // Context every activity gets: the stage config this family started with (plus per-family overrides), and (dry run
        // only) the mock script.
        ctx = new LinkedHashMap<>();
        if (input.get("stages") instanceof Map<?, ?> st) stageSnapshot = new LinkedHashMap<>((Map<String, Object>) st);
        if (input.get("stage_overrides") instanceof Map<?, ?> so) stageSettings((Map<String, Object>) so);
        if (!stageSnapshot.isEmpty() || !stageOverrides.isEmpty()) ctx.put("stages", mergedStages());
        if (dryrun) ctx.put("dryrun", input.get("dryrun"));
        ctx.put("oracle_runs", oracleRuns);
        if (input.get("profile") instanceof Map<?, ?> pm && pm.get("ladder") instanceof Map<?, ?> lm
                && Workflow.getVersion(V_PROFILE_LADDER, Workflow.DEFAULT_VERSION, 1) >= 1) {
            try {
                profileLadder = LadderSpec.of((Map<String, Object>) lm);
            } catch (RuntimeException e) {
                log.warn("family {}: the ladder of profile {} cannot be run ({}); using the built-in ladder", familyId, pm.get("id"), e.toString());
            }
        }

        Map<String, Object> cont = input.get("continuation") instanceof Map<?, ?> cm ? (Map<String, Object>) cm : null;
        Map<String, Object> rework = input.get("rework") instanceof Map<?, ?> rm ? (Map<String, Object>) rm : null;
        Map<String, Object> startAction = input.get("start_action") instanceof Map<?, ?> sa ? (Map<String, Object>) sa : null;
        if (cont != null) restore(cont);
        if (cont == null) emit("family.stage", null, Map.of("stage", "queued", "status", "running"));

        try {
            try {
                String mode = "create";
                Integer parent = null;
                Map<String, Object> reviseCtx = new LinkedHashMap<>();
                boolean skipBuild = false;
                if (cont == null) {
                    setStage("design");
                    Map<String, Object> design = null;
                    for (int i = 0; i < 2 && (design == null || !Boolean.TRUE.equals(design.get("ok"))); i++) {
                        Map<String, Object> d = new LinkedHashMap<>(input);
                        d.put("step", "design-" + i);
                        design = call(agentAct, "DesignTask", d);
                    }
                    if (design == null || !Boolean.TRUE.equals(design.get("ok"))) return finish("failed", "design agent did not produce a specification");
                } else if (rework != null) {
                    runKind = "rework";
                    stopAfterLadder = true;
                    mode = "rework";
                    parent = rework.get("version") != null ? num(rework.get("version")) : version;
                    reviseCtx.put("action", "rework");
                    reviseCtx.put("reason", "Micro1 rework of attempt " + rework.get("attempt") + " (Realm task " + rework.get("realm_task_id") + ")");
                    reviseCtx.put("rework", rework);
                    setStage("rework from v" + parent);
                    emit("family.revision", parent, Map.of("action", "rework", "round", 0, "tier", bestTier, "attempt", String.valueOf(rework.get("attempt"))));
                } else if (startAction != null && "use_version".equals(startAction.get("action"))) {
                    runKind = "continue";
                    stopAfterLadder = true;
                    mode = "manual";
                    version = num(startAction.get("version"));
                    parent = startAction.get("parent") == null ? null : num(startAction.get("parent"));
                    skipBuild = true;
                    noteAction(startAction, "completed", "continuing the finished family from manual v" + version
                            + ": validate, oracle, QC, instruction gate, ladder, clean package");
                } else {
                    return finish("final", "continuation with nothing to do");
                }
                while (true) {
                    try {
                        return flow(input, target, maxRounds, roundsMode, maxRepairs, mode, parent, reviseCtx, skipBuild);
                    } catch (RedirectException r) {
                        Map<String, Object> a = redirect;
                        redirect = null;
                        version = num(a.get("version"));
                        maxManual = Math.max(maxManual, version);
                        parent = a.get("parent") == null ? null : num(a.get("parent"));
                        mode = "manual";
                        reviseCtx = new LinkedHashMap<>();
                        skipBuild = true;
                        // the abandoned step's holds belong to the old version
                        for (String k : List.of("instruction", "error", "qc", "design_rethink")) holds.remove(k);
                        status = "running";
                        note = "";
                        noteAction(a, "completed", "continuing from manual v" + version + ": validate, oracle, QC, instruction gate, ladder");
                        syncHolds();
                        emit("family.resumed", null, Map.of("stage", stage));
                    }
                }
            } catch (AcceptedException e) {
                return finish("final", "accepted by operator");
            }
        } catch (DroppedException e) {
            return finish("dropped", "dropped by operator");
        } catch (RuntimeException e) {
            if (isDropped(e)) return finish("dropped", "dropped by operator");
            if (isAccepted(e)) return finish("final", "accepted by operator");
            throw e;
        }
    }

    /** Continuation run: the state of the previous run of this family (from the API's projections). */
    @SuppressWarnings("unchecked")
    private void restore(Map<String, Object> c) {
        version = num(c.get("version"));
        maxManual = version;
        bestVersion = num(c.get("best_version"));
        bestTier = c.get("best_tier") == null ? "NONE" : String.valueOf(c.get("best_tier"));
        revisions = num(c.get("revisions"));
        if (c.get("instructions") instanceof Map<?, ?> m)
            for (var e : ((Map<String, Object>) m).entrySet())
                instructionSha.put(num(String.valueOf(e.getKey()).replace("v", "")), String.valueOf(e.getValue()));
        if (c.get("ladders") instanceof Map<?, ?> l) ladders.putAll((Map<String, Object>) l);
    }

    private Map<String, Object> flow(Map<String, Object> input, String target, int maxRounds, String roundsMode, int maxRepairs,
                                     String mode, Integer parent, Map<String, Object> reviseCtx, boolean skipBuild) {
        while (true) {
            if (skipBuild) {
                skipBuild = false;
                setStage("manual v" + version);
                Map<String, Object> u = new LinkedHashMap<>();
                u.put("by", "use_version");
                if (parent != null) u.put("parent", parent);
                emit("version.used", version, u);
            } else {
                version = Math.max(version, maxManual) + 1;
                setStage("build v" + version);
                Map<String, Object> b = new LinkedHashMap<>(Map.of("family_id", familyId, "version", version, "mode", mode,
                        "step", "build-v" + version + "-" + mode));
                if (parent != null) b.put("parent_version", parent);
                for (String k : List.of("brief", "notes", "licence", "datasets", "domain", "source")) if (input.get(k) != null) b.put(k, input.get(k));
                b.putAll(reviseCtx);
                call(agentAct, "BuildVersion", b);
            }

            // native validation, oracle ×N and QC, with repair rounds
            boolean ready = false;
            boolean qcBlocked = false;
            Map<String, Object> qcRes = null;
            String rethink = null;
            String taskPath = path(version);
            for (int attempt = 0; attempt <= maxRepairs; attempt++) {
                setStage("validate v" + version);
                Map<String, Object> val = call(quickAct, "ValidateVersion", Map.of("family_id", familyId, "version", version));
                List<Object> problems = new ArrayList<>(list(val.get("problems")));
                String logTail = String.valueOf(val.getOrDefault("log_tail", ""));
                qcBlocked = false;
                if (Boolean.TRUE.equals(val.get("ok"))) {
                    setStage("oracle v" + version);
                    Map<String, Object> o = callStage(version, taskPath, "oracle", oracleRuns, null, "a" + attempt, true);
                    if (num(o.get("passes")) >= oracleRuns) {
                        if (!qcOn) { ready = true; break; }
                        if (skipQc.contains(version)) { ready = true; break; }
                        setStage("qc v" + version);
                        qcRes = qcReview(version, taskPath, "pre-ladder", attempt);
                        if (skipQc.contains(version) || !qcBlocks(qcRes)) { ready = true; break; }
                        qcBlocked = true;
                        problems.add("QC review (pre-ladder) recommended " + qcRes.get("recommendation")
                                + ". Apply every required fix below (full report: " + qcRes.get("report_path") + ")");
                        problems.addAll(list(qcRes.get("required_fixes")));
                        logTail = "QC report: " + qcRes.get("report_path");
                        // lessons build B.5: QC oscillating between leak and underspecified -> stop repairing (design_rethink)
                        boolean stopRepairs = Boolean.TRUE.equals(qcRes.get("stop_repairs"))
                                && Workflow.getVersion(V_QC_STOP, Workflow.DEFAULT_VERSION, 1) >= 1;
                        if (stopRepairs && Workflow.getVersion(V_QC_STOP_OSC, Workflow.DEFAULT_VERSION, 1) >= 1)
                            stopRepairs = realOscillation(qcRes);
                        if (stopRepairs) {
                            rethink = String.valueOf(qcRes.getOrDefault("stop_summary", "QC oscillated between leak and underspecified"));
                            break;
                        }
                    } else {
                        problems.add("oracle run on Daytona passed " + num(o.get("passes")) + " of " + oracleRuns
                                + " (all must pass; see run " + o.get("jobs") + ")");
                    }
                }
                if (attempt == maxRepairs) break;
                setStage("repair v" + version);
                call(agentAct, "BuildVersion", Map.of("family_id", familyId, "version", version, "mode", "repair",
                        "problems", problems, "log_tail", logTail, "step", "repair-v" + version + "-" + attempt));
            }
            if (!ready && qcBlocked && qcRes != null) {
                // QC still blocks after the repair builds: a "qc" hold. Only release {hold:"qc"} (or skip_stage qc) lets the
                // ladder run; retry_stage reruns QC and releases the hold if it passes.
                String holdKind = rethink != null ? "design_rethink" : "qc";
                note = rethink != null
                        ? "needs a design rethink: " + rethink + " (report " + qcRes.get("report_path") + ")"
                        : "needs attention: QC " + qcRes.get("recommendation") + " on v" + version + " after " + maxRepairs
                        + " repair builds (report " + qcRes.get("report_path") + "); release the qc hold to run the ladder anyway, or drop";
                emit("family.error", null, Map.of("activity", "QcReview", "error", note, "hold", holdKind));
                int rfh = Workflow.getVersion(V_REPAIR_FROM_HOLD, Workflow.DEFAULT_VERSION, 1);
                repairFromHoldOk = rfh >= 1;
                setHold(holdKind, note);
                gate();
                repairFromHoldOk = false;
                // limitfb: repair_from_hold releases the qc hold and asks for one more repair build with the human's
                // feedback; afterwards validate, oracle and QC run again. Still blocking -> the qc hold again.
                while (rfh >= 1 && pendingRepair != null) {
                    Map<String, Object> req = pendingRepair;
                    pendingRepair = null;
                    holdRepairs++;
                    Map<String, Object> chk = repairFromHold(version, taskPath, req, qcRes);
                    if (Boolean.TRUE.equals(chk.get("ready"))) break;
                    if (chk.get("qc") instanceof Map<?, ?> q2) {
                        @SuppressWarnings("unchecked") Map<String, Object> qm = (Map<String, Object>) q2;
                        qcRes = qm;
                    }
                    note = "needs attention: after repair_from_hold #" + holdRepairs + " v" + version + " still fails: "
                            + chk.get("why") + "; release the qc hold to run the ladder anyway, repair again with feedback, or drop";
                    emit("family.error", null, Map.of("activity", "RepairFromHold", "error", note, "hold", holdKind));
                    repairFromHoldOk = true;
                    setHold(holdKind, note);
                    gate();
                    repairFromHoldOk = false;
                }
                ready = true;
            }
            if (!ready) {
                if (bestVersion > 0) return finish("final", "v" + version + " could not be validated; keeping v" + bestVersion);
                return finish("failed", "v" + version + " never passed validation and the oracle");
            }

            instructionGate(version, parent);

            Map<String, Object> ladder = profileLadder != null ? runProfileLadder(version, taskPath) : runLadder(version, taskPath);
            astraAfterRefusal(version, taskPath, ladder, null);
            ladders.put("v" + version, ladder);
            String tier = String.valueOf(ladder.get("tier"));
            emit("tier.decided", version, ladder);
            if (stopAfterLadder) {
                // rework / continuation: this version is the one to submit next, whatever its tier (the human decides)
                bestVersion = version;
                bestTier = tier;
                return finish("final", ("rework".equals(runKind) ? "rework" : "manual") + " v" + version + " laddered (" + tier
                        + "); clean package for the next Micro1 attempt");
            }
            // best = highest tier; ties go to the later draft
            if (!tier.startsWith("NONE") && rank(tier) >= rank(bestTier)) { bestTier = tier; bestVersion = version; }
            else if (bestVersion == 0 && !tier.equals("NONE_ZERO_PASS")) { bestVersion = version; }

            if (acceptRequested) return finish("final", "accepted by operator");
            String action = forcedAction != null ? forcedAction : decide(tier, target);
            forcedAction = null;
            if (action == null && roundsMode.equals("until_target")) return finish("final", "reached target tier " + tier);
            if (revisions >= maxRounds)
                return finish("final", "hardening rounds done (" + revisions + "/" + maxRounds + ", " + roundsMode + "); best is v"
                        + bestVersion + " (" + bestTier + ")");
            if (action == null) action = "harden";   // "always": keep hardening a version that already meets the target

            revisions++;
            parent = version;
            mode = "revise";
            reviseCtx = new LinkedHashMap<>();
            reviseCtx.put("action", action);
            reviseCtx.put("reason", "tier " + tier + " on v" + version + ", target " + target + " (round " + revisions + "/" + maxRounds + ", " + roundsMode + ")");
            reviseCtx.put("ladder", ladder);
            reviseCtx.put("evidence_jobs", ladder.get("jobs"));
            if (version != bestVersion) cleanupVersion(version, ladder);
            emit("family.revision", version, Map.of("action", action, "round", revisions, "tier", tier, "rounds", maxRounds, "mode", roundsMode));
        }
    }

    private String path(int v) {
        return TASKS + familyId + "/v" + v;
    }

    /**
     * limitfb repair_from_hold: one more repair build of v with the human's feedback (plus the last QC report's required fixes),
     * then validation, the oracle and QC once. Only reached in runs where getVersion(V_REPAIR_FROM_HOLD) >= 1.
     * Returns {ready, why, qc}.
     */
    private Map<String, Object> repairFromHold(int v, String taskPath, Map<String, Object> req, Map<String, Object> lastQc) {
        int n = holdRepairs;
        String fb = String.valueOf(req.get("feedback") != null ? req.get("feedback") : req.getOrDefault("reason", "")).trim();
        List<Object> problems = new ArrayList<>();
        problems.add("HUMAN FEEDBACK (repair from the QC hold, #" + n + "; highest priority): " + fb);
        if (lastQc != null) {
            problems.add("QC review (pre-ladder) recommended " + lastQc.get("recommendation")
                    + ". Apply every required fix below (full report: " + lastQc.get("report_path") + ")");
            problems.addAll(list(lastQc.get("required_fixes")));
        }
        Map<String, Object> out = new LinkedHashMap<>();
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("n", n); ev.put("feedback", fb); ev.put("action_id", String.valueOf(req.get("id"))); ev.put("actor", String.valueOf(req.get("actor")));
        setStage("repair v" + v + " (from qc hold)");
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("family_id", familyId); b.put("version", v); b.put("mode", "repair"); b.put("problems", problems);
        b.put("log_tail", lastQc == null ? "" : "QC report: " + lastQc.get("report_path"));
        b.put("feedback", fb);
        b.put("step", "repair-v" + v + "-hold" + n);
        call(agentAct, "BuildVersion", b);
        setStage("validate v" + v);
        Map<String, Object> val = call(quickAct, "ValidateVersion", Map.of("family_id", familyId, "version", v));
        if (!Boolean.TRUE.equals(val.get("ok"))) {
            out.put("ready", false);
            out.put("why", "validation failed: " + String.valueOf(list(val.get("problems"))).substring(0, Math.min(300, String.valueOf(list(val.get("problems"))).length())));
        } else {
            setStage("oracle v" + v);
            Map<String, Object> o = callStage(v, taskPath, "oracle", oracleRuns, null, "h" + n, true);
            if (num(o.get("passes")) < oracleRuns) {
                out.put("ready", false);
                out.put("why", "the oracle passed " + num(o.get("passes")) + " of " + oracleRuns);
            } else if (!qcOn || skipQc.contains(v)) {
                out.put("ready", true);
            } else {
                setStage("qc v" + v);
                Map<String, Object> r = qcReview(v, taskPath, "pre-ladder", 100 + n);
                boolean ok = skipQc.contains(v) || !qcBlocks(r);
                out.put("ready", ok);
                out.put("qc", r);
                if (!ok) out.put("why", "QC recommended " + r.get("recommendation") + " (report " + r.get("report_path") + ")");
            }
        }
        ev.put("ready", out.get("ready"));
        if (out.get("why") != null) ev.put("why", out.get("why"));
        emit("repair.from_hold", v, ev);
        return out;
    }

    private void buildStubs(Map<String, Object> input, int qcTimeoutMin) {
        // Dry-run families may shorten heartbeat and retry intervals so kill drills finish in minutes.
        Map<?, ?> t = dryrun && input.get("timeouts") instanceof Map<?, ?> m ? m : Map.of();
        Duration hb = t.get("heartbeat_s") != null ? Duration.ofSeconds(num(t.get("heartbeat_s"))) : Duration.ofMinutes(10);
        Duration retry = t.get("retry_initial_s") != null ? Duration.ofSeconds(num(t.get("retry_initial_s"))) : Duration.ofMinutes(2);
        agentAct = stub(Duration.ofHours(6), hb, 2, retry, "UsageLimit", "BudgetExceeded");
        runAct = stub(Duration.ofHours(8), hb, 2, retry, "UsageLimit", "BudgetExceeded", "QuotaFull");
        quickAct = stub(Duration.ofHours(2), t.get("heartbeat_s") != null ? hb : Duration.ofMinutes(5), 10, Duration.ofSeconds(10));
        qcAct = stub(Duration.ofMinutes(qcTimeoutMin + 20), hb, 2, retry, "UsageLimit", "BudgetExceeded", "QcBadInput");
        analyzeAct = stub(Duration.ofMinutes(40), Duration.ofMinutes(3), 2, Duration.ofSeconds(30));
        cleanupAct = stub(Duration.ofMinutes(30), Duration.ofMinutes(5), 3, Duration.ofSeconds(30));
        emitAct = Workflow.newUntypedActivityStub(ActivityOptions.newBuilder()
                .setTaskQueue(PY).setStartToCloseTimeout(Duration.ofMinutes(1)).setScheduleToCloseTimeout(Duration.ofMinutes(5))
                .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(5).setInitialInterval(Duration.ofSeconds(2))
                        .setMaximumInterval(Duration.ofSeconds(30)).build()).build());
    }

    private static ActivityStub stub(Duration startToClose, Duration hb, int attempts, Duration retry, String... noRetry) {
        return Workflow.newUntypedActivityStub(ActivityOptions.newBuilder()
                .setTaskQueue(PY).setStartToCloseTimeout(startToClose).setHeartbeatTimeout(hb)
                .setCancellationType(ActivityCancellationType.WAIT_CANCELLATION_COMPLETED)
                .setRetryOptions(RetryOptions.newBuilder().setMaximumAttempts(attempts).setInitialInterval(retry)
                        .setDoNotRetry(noRetry).build()).build());
    }

    /** null = done; otherwise the revision action. */
    private String decide(String tier, String target) {
        if (tier.equals("NONE_BLOCKED")) return "reword";
        if (tier.equals("NONE_ZERO_PASS")) return "soften";
        if (tier.equals("NONE_TOO_EASY")) return "harden";
        if (rank(tier) >= rank(target)) return null;
        return "harden";
    }

    /** K1: before the version's first ladder run, the human writes instruction.md. The workflow waits on the "instruction" hold. */
    private void instructionGate(int v, Integer parent) {
        if (instructionSha.containsKey(v)) {
            call(quickAct, "ApplyInstruction", Map.of("family_id", familyId, "version", v, "sha256", instructionSha.get(v)));
            return;
        }
        Map<String, Object> in = new LinkedHashMap<>(Map.of("family_id", familyId, "version", v));
        if (parent != null) in.put("parent_version", parent);
        call(quickAct, "PrepareInstruction", in);
        setStage("awaiting_instruction");
        if (!instructionSha.containsKey(v)) {
            note = "v" + v + " needs its instruction.md written by a human (PUT /api/families/" + familyId + "/instruction)";
            setHold("instruction", note);
            gate();
        }
        note = "";
        setStage("instruction v" + v);
        call(quickAct, "ApplyInstruction", Map.of("family_id", familyId, "version", v, "sha256", instructionSha.get(v)));
    }

    // Keep the official Opus verdict intact. Astra is a separately attributed comparison.
    private void astraAfterRefusal(int v, String path, Map<String, Object> ladder, String label) {
        if (!(ladder.get("opus") instanceof Map<?, ?> opus)) return;
        if (label != null) ladder.remove("astra");
        if (num(opus.get("blocked")) < 1 ||
                Workflow.getVersion("opus-astra-comparison", Workflow.DEFAULT_VERSION, 1) < 1) return;
        setStage("ladder v" + v + ": astra");
        Map<String, Object> a = callStage(v, path, "astra", 4, null, label, true);
        ladder.put("astra", counts(a));
        List<Object> jobs = new ArrayList<>(list(ladder.get("jobs")));
        jobs.addAll(list(a.get("jobs")));
        ladder.put("jobs", jobs);
        List<Object> snaps = new ArrayList<>(list(ladder.get("snapshots")));
        addSnaps(snaps, a);
        ladder.put("snapshots", snaps);
    }

    private Map<String, Object> runLadder(int v, String path) {
        Map<String, Object> out = new LinkedHashMap<>();
        List<Object> jobs = new ArrayList<>();
        List<Object> snaps = new ArrayList<>();
        out.put("snapshots", snaps);
        setStage("ladder v" + v + ": luna + haiku");
        Map<String, Object> l, h;
        inParallel = true;
        try {
            Promise<Map<String, Object>> lp = Async.function(() -> callStage(v, path, "luna", 4, 3, null, true));
            Promise<Map<String, Object>> hp = Async.function(() -> callStage(v, path, "haiku", 4, 3, null, true));
            l = lp.get();
            h = hp.get();
        } finally {
            inParallel = false;
        }
        int L = num(l.get("passes")), H = num(h.get("passes"));
        jobs.addAll(list(l.get("jobs"))); jobs.addAll(list(h.get("jobs")));
        addSnaps(snaps, l); addSnaps(snaps, h);
        out.put("luna", counts(l)); out.put("haiku", counts(h));
        int blocked = num(h.get("blocked"));
        out.put("jobs", jobs);
        if (blocked >= 2) { out.put("tier", "NONE_BLOCKED"); return out; }
        boolean easy = L <= 3 && H <= 3 && L + H <= 5;
        if (!easy) { out.put("tier", "NONE_TOO_EASY"); return out; }

        setStage("ladder v" + v + ": sol");
        Map<String, Object> s = callStage(v, path, "sol", 8, 6, null, true);
        int S = num(s.get("passes"));
        jobs.addAll(list(s.get("jobs")));
        addSnaps(snaps, s);
        out.put("sol", counts(s));
        int total = L + H + S;
        if (S > 6) { out.put("tier", "EASY"); return out; }
        if (S > 4) { out.put("tier", total == 0 ? "NONE_ZERO_PASS" : "MEDIUM"); return out; }

        setStage("ladder v" + v + ": opus");
        Map<String, Object> o = callStage(v, path, "opus", 4, 2, null, true);
        int O = num(o.get("passes"));
        jobs.addAll(list(o.get("jobs")));
        addSnaps(snaps, o);
        out.put("opus", counts(o));
        total += O;
        if (num(o.get("blocked")) >= 2) { out.put("tier", "NONE_BLOCKED"); return out; }
        if (total == 0) { out.put("tier", "NONE_ZERO_PASS"); return out; }
        out.put("tier", O <= 2 ? "HARD" : "MEDIUM");
        return out;
    }

    /** The tier rules of runLadder applied to stored stage counts; null when a stage the rules need is missing. */
    @SuppressWarnings("unchecked")
    public static String computeTier(Map<String, Object> lad) {
        Map<String, Object> l = lad.get("luna") instanceof Map<?, ?> m ? (Map<String, Object>) m : null;
        Map<String, Object> h = lad.get("haiku") instanceof Map<?, ?> m ? (Map<String, Object>) m : null;
        if (l == null || h == null) return null;
        int L = num(l.get("passes")), H = num(h.get("passes"));
        if (num(h.get("blocked")) >= 2) return "NONE_BLOCKED";
        if (!(L <= 3 && H <= 3 && L + H <= 5)) return "NONE_TOO_EASY";
        Map<String, Object> s = lad.get("sol") instanceof Map<?, ?> m ? (Map<String, Object>) m : null;
        if (s == null) return null;
        int S = num(s.get("passes"));
        int total = L + H + S;
        if (S > 6) return "EASY";
        if (S > 4) return total == 0 ? "NONE_ZERO_PASS" : "MEDIUM";
        Map<String, Object> o = lad.get("opus") instanceof Map<?, ?> m ? (Map<String, Object>) m : null;
        if (o == null) return null;
        int O = num(o.get("passes"));
        total += O;
        if (num(o.get("blocked")) >= 2) return "NONE_BLOCKED";
        if (total == 0) return "NONE_ZERO_PASS";
        return O <= 2 ? "HARD" : "MEDIUM";
    }

    /**
     * runLadder for a family pinned to a profile: the profile's steps in order (a group's stages in parallel, the others one
     * by one), each stage only when its run_if holds on the stages before it, with the profile's attempts and early-stop
     * limits; then the first tier rule that holds. Every stage goes through callStage, so replacement rounds, usage-limit
     * waits and the inconclusive error hold are those of runLadder. The ladder map has runLadder's keys in runLadder's order.
     */
    private Map<String, Object> runProfileLadder(int v, String path) {
        Map<String, Object> out = new LinkedHashMap<>();
        List<Object> jobs = new ArrayList<>();
        List<Object> snaps = new ArrayList<>();
        out.put("snapshots", snaps);
        for (List<LadderSpec.Stage> step : profileLadder.steps()) {
            List<LadderSpec.Stage> run = profileLadder.runnable(step, out);
            if (run.isEmpty()) continue;
            setStage("ladder v" + v + ": " + LadderSpec.names(run, " + "));
            List<Map<String, Object>> res = runLadderStep(v, path, run, null);
            for (Map<String, Object> r : res) jobs.addAll(list(r.get("jobs")));
            for (Map<String, Object> r : res) addSnaps(snaps, r);
            for (int i = 0; i < run.size(); i++) out.put(run.get(i).name(), counts(res.get(i)));
            out.putIfAbsent("jobs", jobs);
        }
        out.putIfAbsent("jobs", jobs);
        TierRules.Decision d = profileLadder.decide(out);
        if (d.tier() == null) {
            // the profile skipped a stage its own rules need: record why, and the lowest tier (tier.shadow reports it)
            Map<String, Object> u = new LinkedHashMap<>();
            u.put("rule", d.rule());
            u.put("missing_stage", d.missingStage());
            out.put("tier_undecided", u);
        }
        out.put("tier", d.tier() == null ? "NONE" : d.tier());
        return out;
    }

    /** One ladder step: a single stage directly, several stages (one group) in parallel like Luna + Haiku in runLadder. */
    private List<Map<String, Object>> runLadderStep(int v, String path, List<LadderSpec.Stage> step, String label) {
        List<Map<String, Object>> out = new ArrayList<>();
        if (step.size() == 1) {
            LadderSpec.Stage s = step.get(0);
            out.add(callStage(v, path, s.model(), s.attempts(), s.stopAbove(), label, true));
            return out;
        }
        inParallel = true;
        try {
            List<Promise<Map<String, Object>>> ps = new ArrayList<>();
            for (LadderSpec.Stage s : step)
                ps.add(Async.function(() -> callStage(v, path, s.model(), s.attempts(), s.stopAbove(), label, true)));
            for (Promise<Map<String, Object>> pr : ps) out.add(pr.get());
        } finally {
            inParallel = false;
        }
        return out;
    }

    /** rerun_ladder_stage for a family pinned to a profile: stage names one step (a group, or a stage outside any group). */
    @SuppressWarnings("unchecked")
    private void rerunProfileStep(Map<String, Object> a, int v, String p) {
        String st = String.valueOf(a.get("stage"));
        if (!instructionSha.containsKey(v)) { noteAction(a, "rejected", "v" + v + " has not passed the instruction gate"); return; }
        Map<String, Object> lad = ladders.get("v" + v) instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : new LinkedHashMap<>();
        String label = "rr" + (++rerunSeq);
        List<Object> jobs = new ArrayList<>(list(lad.get("jobs")));
        Map<String, Object> reruns = lad.get("reruns") instanceof Map<?, ?> rr ? new LinkedHashMap<>((Map<String, Object>) rr) : new LinkedHashMap<>();
        List<LadderSpec.Stage> step = profileLadder.step(st);
        if (step == null) { noteAction(a, "rejected", "stage must be " + profileLadder.stepChoices()); return; }
        List<String> models = new ArrayList<>();
        for (LadderSpec.Stage s : step) models.add(s.name());
        setStage("rerun ladder v" + v + ": " + LadderSpec.names(step, " + "));
        List<Map<String, Object>> res = runLadderStep(v, p, step, label);
        for (int i = 0; i < step.size(); i++) {
            String name = step.get(i).name();
            if (lad.get(name) != null) reruns.put(name + "@" + label, lad.get(name));
            lad.put(name, counts(res.get(i)));
            jobs.addAll(list(res.get(i).get("jobs")));
        }
        lad.put("jobs", jobs);
        lad.put("reruns", reruns);
        if (models.contains("opus")) astraAfterRefusal(v, p, lad, label);
        String old = lad.get("tier") == null ? null : String.valueOf(lad.get("tier"));
        String nt = profileLadder.decide(lad).tier();
        Map<String, Object> ex = new LinkedHashMap<>();
        ex.put("models", models);
        for (String m : models) ex.put(m, lad.get(m));
        ex.put("previous_tier", old);
        if (nt != null) {
            lad.remove("tier_undecided");
            lad.put("tier", nt);
            lad.put("rerun", label);
            ladders.put("v" + v, lad);
            emit("tier.decided", v, lad);
            recomputeBest();
            ex.put("tier", nt);
            noteAction(a, "completed", "reran " + st + " on v" + v + "; tier " + old + " -> " + nt, ex);
        } else {
            ladders.put("v" + v, lad);
            noteAction(a, "completed", "reran " + st + " on v" + v + "; tier kept (" + old + "): the stage the rules need next was never run", ex);
        }
    }

    // ---------------------------------------------------------------- stage actions (controls phase)
    /** Runs queued step actions at a step boundary. use_version throws RedirectException (caught in run()). */
    private void processActions() {
        if (actionsDeferred()) return;
        while (!pendingActions.isEmpty()) {
            Map<String, Object> a = pendingActions.remove(0);
            String kind = String.valueOf(a.get("action"));
            if ("use_version".equals(kind)) {
                noteAction(a, "started", "abandoning the current step (" + stage + ") for manual v" + a.get("version"));
                syncHolds();
                redirect = a;
                throw new RedirectException();
            }
            String prevStage = stage;
            inAction = true;
            try {
                noteAction(a, "started", kind + " started");
                syncHolds();
                runStepAction(a);
            } catch (DroppedException | AcceptedException e) {
                throw e;
            } catch (RuntimeException e) {
                if (isDropped(e) || isAccepted(e)) throw e;
                noteAction(a, "failed", kind + " failed: " + e.getMessage());
            } finally {
                inAction = false;
                if (!stage.equals(prevStage)) setStage(prevStage);
                syncHolds();
            }
        }
    }

    @SuppressWarnings("unchecked")
    private void runStepAction(Map<String, Object> a) {
        String kind = String.valueOf(a.get("action"));
        int v = a.get("version") == null ? version : num(a.get("version"));
        if (v <= 0) { noteAction(a, "rejected", "no version to act on yet"); return; }
        String p = path(v);
        switch (kind) {
            case "rerun_validate" -> {
                setStage("rerun validate v" + v);
                Map<String, Object> val = call(quickAct, "ValidateVersion", Map.of("family_id", familyId, "version", v));
                noteAction(a, "completed", "validation of v" + v + (Boolean.TRUE.equals(val.get("ok")) ? " passed" : " failed"),
                        Map.of("ok", Boolean.TRUE.equals(val.get("ok")), "problems", list(val.get("problems"))));
            }
            case "rerun_oracle" -> {
                setStage("rerun oracle v" + v);
                Map<String, Object> o = callStage(v, p, "oracle", oracleRuns, null, "rr" + (++rerunSeq), false);
                noteAction(a, "completed", "oracle on v" + v + " passed " + num(o.get("passes")) + " of " + oracleRuns,
                        Map.of("passes", num(o.get("passes")), "runs", oracleRuns, "jobs", list(o.get("jobs"))));
            }
            case "rerun_qc" -> {
                if (!qcOn) { noteAction(a, "rejected", "QC is disabled for this family"); return; }
                setStage("rerun qc v" + v);
                Map<String, Object> r = qcReview(v, p, "rerun", 0);
                boolean blocking = qcBlocks(r);
                boolean released = false;
                if (!blocking && holds.containsKey("qc") && v == version) { holds.remove("qc"); released = true; }
                noteAction(a, "completed", "QC rerun on v" + v + ": " + r.get("recommendation") + (blocking ? " (blocking)" : "")
                                + (released ? "; qc hold released" : ""),
                        Map.of("recommendation", String.valueOf(r.get("recommendation")), "blocking", blocking,
                                "report_path", String.valueOf(r.get("report_path")), "released_qc_hold", released));
            }
            case "rerun_ladder_stage" -> {
                if (profileLadder != null) { rerunProfileStep(a, v, p); return; }
                String st = String.valueOf(a.get("stage"));
                if (!instructionSha.containsKey(v)) { noteAction(a, "rejected", "v" + v + " has not passed the instruction gate"); return; }
                Map<String, Object> lad = ladders.get("v" + v) instanceof Map<?, ?> m ? new LinkedHashMap<>((Map<String, Object>) m) : new LinkedHashMap<>();
                String label = "rr" + (++rerunSeq);
                List<Object> jobs = new ArrayList<>(list(lad.get("jobs")));
                Map<String, Object> reruns = lad.get("reruns") instanceof Map<?, ?> rr ? new LinkedHashMap<>((Map<String, Object>) rr) : new LinkedHashMap<>();
                List<String> models;
                switch (st) {
                    case "luna_haiku" -> {
                        models = List.of("luna", "haiku");
                        setStage("rerun ladder v" + v + ": luna + haiku");
                        Map<String, Object> l, h;
                        inParallel = true;
                        try {
                            Promise<Map<String, Object>> lp = Async.function(() -> callStage(v, p, "luna", 4, 3, label, true));
                            Promise<Map<String, Object>> hp = Async.function(() -> callStage(v, p, "haiku", 4, 3, label, true));
                            l = lp.get();
                            h = hp.get();
                        } finally {
                            inParallel = false;
                        }
                        for (var e : Map.of("luna", l, "haiku", h).entrySet()) {
                            if (lad.get(e.getKey()) != null) reruns.put(e.getKey() + "@" + label, lad.get(e.getKey()));
                            lad.put(e.getKey(), counts(e.getValue()));
                            jobs.addAll(list(e.getValue().get("jobs")));
                        }
                    }
                    case "sol", "opus" -> {
                        models = List.of(st);
                        setStage("rerun ladder v" + v + ": " + st);
                        Map<String, Object> r = st.equals("sol") ? callStage(v, p, "sol", 8, 6, label, true) : callStage(v, p, "opus", 4, 2, label, true);
                        if (lad.get(st) != null) reruns.put(st + "@" + label, lad.get(st));
                        lad.put(st, counts(r));
                        jobs.addAll(list(r.get("jobs")));
                    }
                    default -> { noteAction(a, "rejected", "stage must be luna_haiku, sol or opus"); return; }
                }
                lad.put("jobs", jobs);
                lad.put("reruns", reruns);
                if (models.contains("opus")) astraAfterRefusal(v, p, lad, label);
                String old = lad.get("tier") == null ? null : String.valueOf(lad.get("tier"));
                String nt = computeTier(lad);
                Map<String, Object> ex = new LinkedHashMap<>();
                ex.put("models", models);
                for (String m : models) ex.put(m, lad.get(m));
                ex.put("previous_tier", old);
                if (nt != null) {
                    lad.put("tier", nt);
                    lad.put("rerun", label);
                    ladders.put("v" + v, lad);
                    emit("tier.decided", v, lad);
                    recomputeBest();
                    ex.put("tier", nt);
                    noteAction(a, "completed", "reran " + st + " on v" + v + "; tier " + old + " -> " + nt, ex);
                } else {
                    ladders.put("v" + v, lad);
                    noteAction(a, "completed", "reran " + st + " on v" + v + "; tier kept (" + old + "): the stage the rules need next was never run", ex);
                }
            }
            default -> noteAction(a, "rejected", "unknown action " + kind);
        }
    }

    /** best = highest tier; ties go to the later draft (same rule as the main loop), over every laddered version. */
    private void recomputeBest() {
        List<Integer> vs = new ArrayList<>();
        for (String k : ladders.keySet()) if (k.startsWith("v")) vs.add(num(k.substring(1)));
        Collections.sort(vs);
        int bv = 0;
        String bt = "NONE";
        for (int v : vs) {
            Object t = ladders.get("v" + v) instanceof Map<?, ?> m ? m.get("tier") : null;
            String tier = String.valueOf(t);
            if (!tier.startsWith("NONE") && rank(tier) >= rank(bt)) { bt = tier; bv = v; }
            else if (bv == 0 && !tier.equals("NONE_ZERO_PASS")) bv = v;
        }
        if (bv > 0) { bestVersion = bv; bestTier = bt; }
    }

    // ---------------------------------------------------------------- helpers
    /**
     * Runs one model stage until it has {@code attempts} decided trials (scored or provider-blocked), or passes exceed stopAbove.
     * G02: a tier is never decided on fewer decided trials than attempts. Unscored trials are rerun after a usage-limit wait;
     * if the worker's replacement rounds still leave the stage short, the family gets an "error" hold (inconclusive) and,
     * once released, runs only the missing trials.
     */
    private Map<String, Object> callStage(int v, String path, String model, int attempts, Integer stopAbove, String label, boolean holdOnShort) {
        Map<String, Object> merged = null;
        int need = attempts;
        int cap = 12;
        for (int round = 1; need > 0 && round <= cap; round++) {
            Map<String, Object> in = new LinkedHashMap<>(Map.of("family_id", familyId, "version", v, "model", model,
                    "attempts", need, "task_path", path, "round", round));
            if (label != null) in.put("label", label);
            if (stopAbove != null) in.put("stop_when_passes_exceed", Math.max(0, stopAbove - (merged == null ? 0 : num(merged.get("passes")))));
            Map<String, Object> r = call(runAct, "RunStage", in);
            analyze(r);
            merged = merge(merged, r);
            if (Boolean.TRUE.equals(r.get("early_stopped"))) break;
            if (stopAbove != null && num(merged.get("passes")) > stopAbove) break;
            int decided = num(merged.get("passes")) + num(merged.get("fails")) + num(merged.get("blocked"));
            need = attempts - decided;
            if (need <= 0) break;
            Object reset = r.get("limit_reset");
            if (reset != null) {
                // limitfb: a Claude-limit wait is not a failed round; in runs recorded after the deploy it does not use up the cap
                if (Workflow.getVersion(V_LIMIT_ROUNDS, Workflow.DEFAULT_VERSION, 1) >= 1 && cap < 500) cap++;
                waitUntil(String.valueOf(reset), "usage limit during " + model + " runs");
                continue;
            }
            if (!holdOnShort) break;
            note = "inconclusive: " + model + " on v" + v + " has " + decided + " of " + attempts
                    + " scored trials after replacements (infrastructure errors); release the error hold to run the " + need + " missing trials";
            emit("stage.inconclusive", v, Map.of("model", model, "decided", decided, "attempts", attempts, "jobs", merged.get("jobs")));
            setHold("error", note);
            gate();
        }
        if (merged != null) merged.put("attempts", attempts);
        return merged;
    }

    /** G08: findings are best-effort; a failing analyzer never blocks or fails the family. */
    private void analyze(Map<String, Object> run) {
        try {
            Map<String, Object> in = new LinkedHashMap<>(Map.of("run", run));
            in.put("ctx", ctx);
            exec(analyzeAct, "AnalyzeStage", in);
        } catch (DroppedException | AcceptedException e) {
            throw e;
        } catch (RuntimeException e) {
            if (isDropped(e) || isAccepted(e)) throw e;
            log.warn("AnalyzeStage failed for {} (ignored): {}", familyId, e.toString());
        }
    }

    private Map<String, Object> merge(Map<String, Object> a, Map<String, Object> b) {
        if (a == null) return new LinkedHashMap<>(b);
        Map<String, Object> m = new LinkedHashMap<>(a);
        for (String k : List.of("passes", "fails", "blocked", "cancelled", "errors_replaced")) m.put(k, num(a.get(k)) + num(b.get(k)));
        m.put("unscored", num(b.get("unscored")));
        List<Object> jobs = new ArrayList<>(list(a.get("jobs"))); jobs.addAll(list(b.get("jobs"))); m.put("jobs", jobs);
        m.put("early_stopped", b.get("early_stopped"));
        List<Object> snaps = new ArrayList<>(list(a.get("snapshots"))); addSnaps(snaps, b); m.put("snapshots", snaps);
        return m;
    }

    private static void addSnaps(List<Object> snaps, Map<String, Object> r) {
        for (Object s : list(r.get("snapshots"))) if (!snaps.contains(s)) snaps.add(s);
    }

    private Map<String, Object> counts(Map<String, Object> r) {
        Map<String, Object> c = new LinkedHashMap<>();
        for (String k : List.of("attempts", "passes", "fails", "unscored", "blocked", "cancelled", "errors_replaced")) c.put(k, num(r.get(k)));
        c.put("jobs", r.get("jobs"));
        return c;
    }

    private void cleanupVersion(int v, Map<String, Object> ladder) {
        List<Object> snaps = new ArrayList<>(list(ladder.get("snapshots")));
        if (snaps.isEmpty()) return;
        try {
            exec(cleanupAct, "CleanupSnapshots", new LinkedHashMap<>(Map.of("family_id", familyId, "version", v, "snapshots", snaps, "ctx", ctx)));
        } catch (DroppedException | AcceptedException e) {
            throw e;
        } catch (RuntimeException e) {
            if (isDropped(e) || isAccepted(e)) throw e;
            log.warn("CleanupSnapshots failed (ignored): {}", e.toString());
        }
    }

    private Map<String, Object> qcReview(int v, String path, String phase, int attempt) {
        Map<String, Object> r = call(qcAct, "QcReview", Map.of("family_id", familyId, "version", v, "task_path", path, "phase", phase,
                "attempt", attempt));
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("recommendation", r.get("recommendation")); s.put("report_path", r.get("report_path")); s.put("counts", r.get("counts"));
        qcLast.put("v" + v + " " + phase, s);
        return r;
    }

    /** qc-stop-oscillation: >= 3 rounds, the last three kinds flip A -> B -> A between leak and underspecified / too easy, and
     *  the required-fix count of the last round is not below the count of the round that opened the flip. Pure function of
     *  the QC activity result (deterministic). */
    static boolean realOscillation(Map<String, Object> r) {
        List<Object> seq = list(r.get("stop_sequence"));
        List<Object> counts = list(r.get("stop_fix_counts"));
        int n = seq.size();
        if (n < 3 || counts.size() != n) return false;
        String a = oscGroup(seq.get(n - 3)), b = oscGroup(seq.get(n - 2)), c = oscGroup(seq.get(n - 1));
        if (a == null || b == null || c == null || !a.equals(c) || a.equals(b)) return false;
        return num(counts.get(n - 1)) >= num(counts.get(n - 3));
    }

    private static String oscGroup(Object kind) {
        String k = String.valueOf(kind);
        if (k.equals("leak")) return "leak";
        if (k.equals("underspecified") || k.equals("too_easy")) return "under";
        return null;
    }

    private boolean qcBlocks(Map<String, Object> r) {
        String rec = String.valueOf(r.get("recommendation"));
        if (!qcBlockOn.contains(rec)) return false;
        return rec.equals("FAIL") || !list(r.get("required_fixes")).isEmpty();
    }

    /** Runs an activity until it succeeds; every failure becomes a hold of the matching kind, and the release retries it. */
    @SuppressWarnings("unchecked")
    private Map<String, Object> call(ActivityStub stub, String name, Map<String, Object> in0) {
        Map<String, Object> in = new LinkedHashMap<>(in0);
        in.putIfAbsent("ctx", ctx);
        if (inAction) {
            // a human stage action runs now, whatever holds the family waits on; a failure ends the action (action.failed)
            syncHolds();
            if (dropRequested) throw new DroppedException();
            if (acceptRequested && bestVersion > 0) throw new AcceptedException();
            in.put("ctx", ctx);
            return exec(stub, name, in);
        }
        while (true) {
            gate();
            in.put("ctx", ctx);   // per-family stage overrides apply to every future step, retries included
            try {
                return exec(stub, name, in);
            } catch (ActivityFailure e) {
                ApplicationFailure af = e.getCause() instanceof ApplicationFailure a ? a : null;
                String type = af == null ? "" : af.getType();
                if ("UsageLimit".equals(type)) {
                    String reset = af.getDetails().get(0, String.class);
                    waitUntil(reset, name + " hit a usage limit");
                    continue;
                }
                if ("QuotaFull".equals(type)) {
                    note = "Daytona snapshot quota is full; retrying in 15 minutes (free snapshots to unblock)";
                    emit("quota.wait", null, Map.of("activity", name));
                    Workflow.await(Duration.ofMinutes(15), () -> dropRequested);
                    note = "";
                    continue;
                }
                if ("BudgetExceeded".equals(type)) {
                    note = "BetterRate budget reached during " + name + " (" + (af.getOriginalMessage()) + "); raise the cap, then release the budget hold";
                    emit("budget.paused", null, Map.of("activity", name, "error", String.valueOf(af.getOriginalMessage())));
                    setHold("budget", note);
                    continue;
                }
                note = name + " failed: " + String.valueOf(e.getCause() == null ? e.getMessage() : e.getCause().getMessage());
                emit("family.error", null, Map.of("activity", name, "error", note, "hold", "error"));
                status = "error";
                setHold("error", note);   // release {hold:"error"} (or retry_stage) retries the same step
            }
        }
    }

    /**
     * Executes one activity inside its own cancellation scope. Drop (and accept, once a version exists) cancels the scope at once;
     * the activity's finally kills its process group and Daytona sandboxes (worker side) before the cancel completes.
     */
    @SuppressWarnings("unchecked")
    private Map<String, Object> exec(ActivityStub stub, String name, Map<String, Object> in) {
        List<Promise<Map>> box = new ArrayList<>();
        CancellationScope scope = Workflow.newCancellationScope(() -> box.add(stub.executeAsync(name, Map.class, in)));
        scope.run();
        Promise<Map> p = box.get(0);
        while (true) {
            Workflow.await(() -> p.isCompleted() || dropRequested || (acceptRequested && bestVersion > 0) || holdsDirty() || !actionNotes.isEmpty());
            if (p.isCompleted()) return (Map<String, Object>) p.get();
            if (dropRequested || (acceptRequested && bestVersion > 0)) {
                scope.cancel();
                Workflow.await(Duration.ofMinutes(3), p::isCompleted);
                if (dropRequested) throw new DroppedException();
                throw new AcceptedException();
            }
            syncHolds();
        }
    }

    private void gate() {
        syncHolds();
        if (dropRequested) throw new DroppedException();
        if (acceptRequested && bestVersion > 0) throw new AcceptedException();
        processActions();
        if (blocked()) {
            Map<String, Object> pp = new LinkedHashMap<>();
            pp.put("stage", stage); pp.put("holds", holdList()); pp.put("global_paused", globalPaused && !dryrun);
            emit("family.paused", null, pp);
            while (true) {
                Workflow.await(() -> !blocked() || dropRequested || (acceptRequested && bestVersion > 0) || holdsDirty()
                        || !actionNotes.isEmpty() || (!pendingActions.isEmpty() && !actionsDeferred()));
                syncHolds();
                if (dropRequested) throw new DroppedException();
                if (acceptRequested && bestVersion > 0) throw new AcceptedException();
                processActions();
                if (!blocked()) break;
            }
            status = "running";
            note = "";
            emit("family.resumed", null, Map.of("stage", stage));
        }
    }

    /** A usage-limit wait is the "usage_limit" hold: it releases itself at the reset time, or earlier by release. */
    private void waitUntil(String iso, String why) {
        long now = Workflow.currentTimeMillis();
        long at;
        try { at = Instant.parse(iso.replace("+00:00", "Z")).toEpochMilli(); } catch (Exception e) { at = now + 3_600_000L; }
        long ms = Math.max(60_000L, at - now);
        note = why + "; waiting until " + iso;
        emit("limit.wait", null, Map.of("until", iso, "reason", why));
        setHold("usage_limit", note);
        Workflow.await(Duration.ofMillis(ms), () -> dropRequested || !holds.containsKey("usage_limit"));
        holds.remove("usage_limit");
        syncHolds();
        if (dropRequested) throw new DroppedException();
        note = "";
    }

    private void setStage(String s) {
        stage = s;
        emit("family.stage", null, Map.of("stage", s, "status", status));
    }

    private Map<String, Object> finish(String finalStatus, String reason) {
        boolean wasDrop = "dropped".equals(finalStatus);
        finishing = true;
        holds.clear();
        for (Map<String, Object> a : new ArrayList<>(pendingActions))
            noteAction(a, "rejected", "the family finished before the action ran (" + finalStatus + ")");
        pendingActions.clear();
        if ("final".equals(finalStatus) && bestVersion > 0 && !dropRequested) {
            if (acceptRequested && Workflow.getVersion(V_ACCEPT_FINALIZE, Workflow.DEFAULT_VERSION, 1) >= 1) {
                // the accept chose the final version; final QC and the clean package must still run (they used to be skipped)
                acceptRequested = false;
                finalizeOnAccept = true;
            }
            try {
                if (qcOn && qcAct != null && !skipFinalQc) {
                    // Final QC of the chosen version (on its human-written instruction): recorded, never blocks.
                    setStage("qc final v" + bestVersion);
                    qcReview(bestVersion, path(bestVersion), "final", 0);
                } else if (skipFinalQc) {
                    emit("stage.skipped", bestVersion, Map.of("stage", "final_qc", "version", bestVersion, "applied", true));
                }
                packageClean(bestVersion);
            } catch (DroppedException e) {
                finalStatus = "dropped";
                reason = "dropped by operator";
                wasDrop = true;
            } catch (AcceptedException e) {
                // already finishing
            } catch (RuntimeException e) {
                if (isDropped(e)) { finalStatus = "dropped"; reason = "dropped by operator"; wasDrop = true; }
                else log.warn("final QC / packaging failed (ignored): {}", e.toString());
            }
        }
        // G12: delete this family's Daytona sandboxes and the snapshots of every version except the final one.
        try {
            Map<String, Object> in = new LinkedHashMap<>();
            in.put("family_id", familyId); in.put("keep_version", wasDrop || !"final".equals(finalStatus) ? 0 : bestVersion);
            in.put("reason", finalStatus); in.put("ctx", ctx);
            Promise<Map> p = cleanupAct.executeAsync("CleanupFamily", Map.class, in);
            p.get();
        } catch (RuntimeException e) {
            log.warn("CleanupFamily failed (the sweeper retries): {}", e.toString());
        }
        status = finalStatus;
        stage = "done";
        flushActionNotes();
        Map<String, Object> f = new LinkedHashMap<>();
        f.put("status", finalStatus); f.put("reason", reason); f.put("best_version", bestVersion); f.put("best_tier", bestTier);
        f.put("revisions", revisions); f.put("ladders", ladders); f.put("packages", packages); f.put("run_kind", runKind);
        emit("family.final", null, f);
        return f;
    }

    /**
     * K2: a clean copy without the Daytona-only shims, then the oracle ×N on that copy through the same RunStage path.
     * The result is advisory (the stripped image hangs on Daytona without the USER root shim); the authoritative check is
     * `rv oracle` on a Docker host.
     */
    private void packageClean(int v) {
        setStage("package v" + v);
        Map<String, Object> pk = call(quickAct, "PackageClean", Map.of("family_id", familyId, "version", v));
        String path = String.valueOf(pk.get("path"));
        setStage("oracle clean v" + v);
        Map<String, Object> o = callStage(v, path, "oracle", oracleRuns, null, "clean", false);
        Map<String, Object> oracle = new LinkedHashMap<>(Map.of("runs", oracleRuns, "passes", num(o.get("passes"))));
        Map<String, Object> rec = new LinkedHashMap<>();
        rec.put("version", v); rec.put("path", path); rec.put("oracle", oracle); rec.put("stripped", pk.get("stripped"));
        rec.put("jobs", o.get("jobs"));
        rec.put("oracle_advisory", true);
        rec.put("oracle_note", "advisory: the stripped package may hang on Daytona; verify with rv oracle on a Docker host");
        packages.add(rec);
        emit("package.created", v, rec);
    }

    /** G07: an event that cannot be delivered never fails the workflow; it is kept and retried with the next emit. */
    private void emit(String type, Integer v, Map<String, Object> payload) {
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("id", Workflow.randomUUID().toString());
        in.put("type", type); in.put("family_id", familyId); in.put("version", v == null ? version : v); in.put("payload", payload);
        // earlier undelivered events first (each tried once per call), then this one; nothing here can block or fail the family
        List<Map<String, Object>> pending = new ArrayList<>(unsent);
        unsent.clear();
        pending.add(in);
        for (Map<String, Object> next : pending) {
            try {
                emitAct.execute("Emit", Map.class, next);
            } catch (CanceledFailure e) {
                unsent.add(next);
            } catch (RuntimeException e) {
                int tries = num(next.get("_tries")) + 1;
                next.put("_tries", tries);
                if (tries < 20) {
                    unsent.add(next);
                    log.warn("Emit of {} failed (try {}); kept for the next emit: {}", next.get("type"), tries, e.toString());
                } else {
                    log.error("Emit of {} failed {} times; giving up on it (it stays in the workflow history): {}", next.get("type"), tries, e.toString());
                }
            }
        }
    }

    private static boolean isDropped(Throwable t) {
        for (Throwable x = t; x != null; x = x.getCause()) if (x instanceof DroppedException) return true;
        return false;
    }

    private static boolean isAccepted(Throwable t) {
        for (Throwable x = t; x != null; x = x.getCause()) if (x instanceof AcceptedException) return true;
        return false;
    }

    private static int rank(String tier) {
        int i = TIERS.indexOf(tier);
        return i < 0 ? 0 : i;
    }

    private static int num(Object o) {
        if (o == null) return 0;
        if (o instanceof Number n) return n.intValue();
        try { return (int) Double.parseDouble(String.valueOf(o)); } catch (Exception e) { return 0; }
    }

    @SuppressWarnings("unchecked")
    private static List<Object> list(Object o) {
        if (o instanceof List<?> l) return (List<Object>) l;
        return new ArrayList<>();
    }

    static class DroppedException extends RuntimeException { }

    static class AcceptedException extends RuntimeException { }

    /** use_version: abandon the current step and continue from a manual version (caught in run()). */
    static class RedirectException extends RuntimeException { }
}
