package pipeline.workflow;

import io.temporal.workflow.QueryMethod;
import io.temporal.workflow.WorkflowInterface;
import io.temporal.workflow.WorkflowMethod;

import java.util.Map;

/** finalize_package: final QC + clean package + advisory clean oracle for one version of an already-final family. */
@WorkflowInterface
public interface FinalizePackageWorkflow {
    @WorkflowMethod
    Map<String, Object> run(Map<String, Object> input);

    @QueryMethod
    Map<String, Object> state();
}
