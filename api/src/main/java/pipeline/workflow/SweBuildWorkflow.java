package pipeline.workflow;

import io.temporal.workflow.QueryMethod;
import io.temporal.workflow.WorkflowInterface;
import io.temporal.workflow.WorkflowMethod;

import java.util.Map;

/** One swe_multimodal build: drives the Python SweBuild activity from a PR to the media human hold. */
@WorkflowInterface
public interface SweBuildWorkflow {
    @WorkflowMethod
    Map<String, Object> run(Map<String, Object> input);

    @QueryMethod
    Map<String, Object> state();
}
