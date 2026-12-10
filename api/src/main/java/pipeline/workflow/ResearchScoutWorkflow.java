package pipeline.workflow;

import io.temporal.workflow.QueryMethod;
import io.temporal.workflow.WorkflowInterface;
import io.temporal.workflow.WorkflowMethod;

import java.util.Map;

/** One scout run over a research request (mode initial) or one proposal plus a comment (mode revise). */
@WorkflowInterface
public interface ResearchScoutWorkflow {
    @WorkflowMethod
    Map<String, Object> run(Map<String, Object> input);

    @QueryMethod
    Map<String, Object> state();
}
