package pipeline;

import io.temporal.client.WorkflowClient;
import io.temporal.serviceclient.WorkflowServiceStubs;
import io.temporal.serviceclient.WorkflowServiceStubsOptions;
import io.temporal.worker.Worker;
import io.temporal.worker.WorkerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import pipeline.workflow.FinalizePackageWorkflowImpl;
import pipeline.workflow.ResearchScoutWorkflowImpl;
import pipeline.workflow.SweBuildWorkflowImpl;
import pipeline.workflow.TaskFamilyWorkflowImpl;

@Configuration
public class TemporalConfig {
    public static final String JAVA_QUEUE = "pipeline-java";

    @Bean(destroyMethod = "shutdown")
    public WorkflowServiceStubs serviceStubs(@Value("${pipeline.temporal-target}") String target) {
        return WorkflowServiceStubs.newServiceStubs(WorkflowServiceStubsOptions.newBuilder().setTarget(target).build());
    }

    @Bean
    public WorkflowClient workflowClient(WorkflowServiceStubs stubs) {
        return WorkflowClient.newInstance(stubs);
    }

    @Bean(destroyMethod = "shutdown")
    public WorkerFactory workerFactory(WorkflowClient client) {
        WorkerFactory factory = WorkerFactory.newInstance(client);
        Worker worker = factory.newWorker(JAVA_QUEUE);
        worker.registerWorkflowImplementationTypes(TaskFamilyWorkflowImpl.class, ResearchScoutWorkflowImpl.class,
                FinalizePackageWorkflowImpl.class, SweBuildWorkflowImpl.class);
        factory.start();
        return factory;
    }
}
