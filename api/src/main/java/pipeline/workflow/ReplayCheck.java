package pipeline.workflow;

import io.temporal.api.workflow.v1.WorkflowExecutionInfo;
import io.temporal.api.workflowservice.v1.ListWorkflowExecutionsRequest;
import io.temporal.api.workflowservice.v1.ListWorkflowExecutionsResponse;
import io.temporal.client.WorkflowClient;
import io.temporal.common.WorkflowExecutionHistory;
import io.temporal.serviceclient.WorkflowServiceStubs;
import io.temporal.serviceclient.WorkflowServiceStubsOptions;
import io.temporal.worker.Worker;
import io.temporal.worker.WorkerFactory;

import java.util.ArrayList;
import java.util.List;

/**
 * limitfb determinism check: replays recorded TaskFamilyWorkflow histories against the workflow code in THIS jar, without
 * polling any task queue and without side effects (the factory is never started). Exit 0 = every history replayed.
 *
 * Run (no Spring context):
 *   java -cp pipeline-api.jar -Dloader.main=pipeline.workflow.ReplayCheck org.springframework.boot.loader.launch.PropertiesLauncher \
 *        [--running] [--closed N] [workflowId ...]
 * Default: every running TaskFamilyWorkflow plus the 30 most recently closed ones.
 */
public class ReplayCheck {
    public static void main(String[] args) throws Exception {
        String target = System.getProperty("temporal", "127.0.0.1:7233");
        boolean running = args.length == 0;
        int closed = args.length == 0 ? 30 : 0;
        List<String> ids = new ArrayList<>();
        for (int i = 0; i < args.length; i++) {
            if (args[i].equals("--running")) running = true;
            else if (args[i].equals("--closed")) closed = Integer.parseInt(args[++i]);
            else ids.add(args[i]);
        }
        WorkflowServiceStubs stubs = WorkflowServiceStubs.newServiceStubs(WorkflowServiceStubsOptions.newBuilder().setTarget(target).build());
        WorkflowClient client = WorkflowClient.newInstance(stubs);
        List<String[]> runs = new ArrayList<>();   // {workflowId, runId, status}
        if (running) runs.addAll(list(client, "WorkflowType='TaskFamilyWorkflow' AND ExecutionStatus='Running'", 500));
        if (closed > 0) runs.addAll(list(client, "WorkflowType='TaskFamilyWorkflow' AND ExecutionStatus!='Running'", closed));
        for (String id : ids) runs.add(new String[]{id, "", "given"});

        WorkerFactory factory = WorkerFactory.newInstance(client);
        Worker worker = factory.newWorker("replay-check-only");   // never polled: the factory is not started
        worker.registerWorkflowImplementationTypes(TaskFamilyWorkflowImpl.class);
        int ok = 0, bad = 0;
        for (String[] r : runs) {
            try {
                WorkflowExecutionHistory h = r[1].isEmpty() ? client.fetchHistory(r[0]) : client.fetchHistory(r[0], r[1]);
                worker.replayWorkflowExecution(h);
                ok++;
                System.out.println("OK      " + r[2] + "  " + r[0] + "  events=" + h.getEvents().size());
            } catch (Exception e) {
                bad++;
                Throwable c = e;
                while (c.getCause() != null && c.getCause() != c) c = c.getCause();
                System.out.println("FAILED  " + r[2] + "  " + r[0] + "  " + e + " / " + c);
            }
        }
        System.out.println("replayed " + (ok + bad) + ": " + ok + " ok, " + bad + " failed");
        stubs.shutdown();
        System.exit(bad == 0 && ok > 0 ? 0 : 1);
    }

    private static List<String[]> list(WorkflowClient client, String query, int max) {
        List<String[]> out = new ArrayList<>();
        com.google.protobuf.ByteString token = com.google.protobuf.ByteString.EMPTY;
        do {
            ListWorkflowExecutionsResponse res = client.getWorkflowServiceStubs().blockingStub().listWorkflowExecutions(
                    ListWorkflowExecutionsRequest.newBuilder().setNamespace(client.getOptions().getNamespace()).setQuery(query)
                            .setPageSize(Math.min(100, max)).setNextPageToken(token).build());
            for (WorkflowExecutionInfo i : res.getExecutionsList()) {
                if (out.size() >= max) break;
                out.add(new String[]{i.getExecution().getWorkflowId(), i.getExecution().getRunId(), i.getStatus().name().replace("WORKFLOW_EXECUTION_STATUS_", "")});
            }
            token = res.getNextPageToken();
        } while (!token.isEmpty() && out.size() < max);
        return out;
    }
}
