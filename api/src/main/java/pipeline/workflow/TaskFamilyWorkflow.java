package pipeline.workflow;

import io.temporal.workflow.QueryMethod;
import io.temporal.workflow.SignalMethod;
import io.temporal.workflow.WorkflowInterface;
import io.temporal.workflow.WorkflowMethod;

import java.util.Map;

@WorkflowInterface
public interface TaskFamilyWorkflow {
    @WorkflowMethod
    Map<String, Object> run(Map<String, Object> input);

    /** Sets the family's "user" hold (operator pause of this family). */
    @SignalMethod
    void pause();

    /** Releases the "user" hold only. */
    @SignalMethod
    void resume();

    @SignalMethod
    void feedback(String text);

    /** kind: accept | drop | harden | soften | repair | reword | pause | resume */
    @SignalMethod
    void command(String kind, String text);

    /** Releases exactly one hold kind: user | error | budget | qc | usage_limit (instruction is released by submitInstruction). */
    @SignalMethod
    void release(String kind);

    /** The global pause (settings global_paused). Dry-run families ignore it. */
    @SignalMethod
    void setGlobalPaused(boolean paused);

    /** The human instruction for {@code version} was stored write-once with this sha256. */
    @SignalMethod
    void instructionSubmitted(int version, String sha256);

    /**
     * A human stage action: {id, action, version?, stage?, reason?, parent?, actor}. action: rerun_validate | rerun_oracle |
     * rerun_qc | rerun_ladder_stage (stage luna_haiku|sol|opus; for a family pinned to a profile, a group or ungrouped stage
     * of the profile's ladder) | retry_stage | skip_stage (stage qc|final_qc, reason) |
     * use_version (a manual version). Handled deterministically between activities; outcomes are action.* events.
     */
    @SignalMethod
    void action(Map<String, Object> action);

    /** Per-family stage overrides ({stage: {field: value}}) for the family's future steps (merged over the snapshot). */
    @SignalMethod
    void stageSettings(Map<String, Object> overrides);

    /** A human edit created version {@code version} outside the workflow; the next build gets a higher number. */
    @SignalMethod
    void manualVersion(int version);

    @QueryMethod
    Map<String, Object> state();
}
