package pipeline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.temporal.activity.Activity;
import io.temporal.activity.DynamicActivity;
import io.temporal.api.common.v1.Payload;
import io.temporal.api.enums.v1.EventType;
import io.temporal.api.history.v1.HistoryEvent;
import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowOptions;
import io.temporal.client.WorkflowStub;
import io.temporal.common.WorkflowExecutionHistory;
import io.temporal.common.converter.EncodedValues;
import io.temporal.testing.TestWorkflowEnvironment;
import io.temporal.testing.WorkflowReplayer;
import io.temporal.worker.Worker;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import pipeline.TemporalConfig;
import pipeline.profile.LadderSpec;
import pipeline.profile.ProfileService;

import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

/**
 * The profile-driven ladder against the built-in one, in a Temporal test environment. Each scenario runs the same family
 * twice with the same scripted model results: unpinned (runLadder, computeTier) and pinned to profiles/realm-terminalcraft
 * the way FamilyService pins it (runProfileLadder and the profile's rules). Every activity the two runs schedule, with its
 * input (stage calls with attempts and early-stop limits, analysis, every event with its payload, cleanup, packaging), every
 * timer, and the result must be the same.
 *
 * Normalised before comparing: the family id, event ids (random), hold timestamps, the profile key of the DesignTask input
 * (the whole workflow input), and, inside a parallel step only, the interleaving of the two stages (activity completions
 * race in both runs; each stage's own calls keep their order). After a luna_haiku rerun, the order of jobs and reruns is
 * not compared: the built-in rerun adds them in Map.of iteration order, which changes from one JVM to the next.
 */
class ProfileLadderWorkflowTest {
    static final Path ROOT = Path.of("..").toAbsolutePath().normalize();
    static final ObjectMapper OM = new ObjectMapper();
    static final String PY = "pipeline-py";
    static final List<String> MODELS = List.of("luna", "haiku", "sol", "opus");
    static Map<String, Object> realmLadder;
    static String realmSha;
    /** Several test servers, each used by one scenario at a time: one in-process server deadlocks under concurrent runs. */
    static final List<TestWorkflowEnvironment> envs = new ArrayList<>();
    static final BlockingQueue<TestWorkflowEnvironment> free = new LinkedBlockingQueue<>();
    static final Map<String, Scenario> byFamily = new ConcurrentHashMap<>();
    static final AtomicInteger seq = new AtomicInteger();

    /** Scripted model results: per "model|label|version" the result of each round ("*" = any version). */
    static final class Scenario {
        final String name;
        final Map<String, List<Map<String, Object>>> rounds = new HashMap<>();
        int hardeningRounds = 0;
        Map<String, Object> rerun;           // a rerun_ladder_stage action, sent at the first family.revision of each run
        boolean sortJobs;                    // the built-in luna_haiku rerun adds jobs and reruns in Map.of iteration order
        final Set<String> sent = ConcurrentHashMap.newKeySet();

        Scenario(String name) { this.name = name; }

        Scenario stage(String model, String version, String label, Map<String, Object>... r) {
            rounds.put(model + "|" + (label == null ? "" : label) + "|" + version, List.of(r));
            return this;
        }

        Scenario main(String model, Map<String, Object>... r) { return stage(model, "*", null, r); }

        List<Map<String, Object>> of(String model, String label, int version) {
            String l = label == null ? "" : label;
            List<Map<String, Object>> r = rounds.get(model + "|" + l + "|" + version);
            return r != null ? r : rounds.get(model + "|" + l + "|*");
        }
    }

    static Map<String, Object> res(int passes, int fails, int blocked) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("passes", passes); m.put("fails", fails); m.put("blocked", blocked);
        m.put("unscored", 0); m.put("cancelled", 0); m.put("errors_replaced", 0);
        return m;
    }

    static Map<String, Object> with(Map<String, Object> m, String k, Object v) {
        Map<String, Object> c = new LinkedHashMap<>(m);
        c.put(k, v);
        return c;
    }

    static int num(Object o) {
        return o instanceof Number n ? n.intValue() : o == null ? 0 : (int) Double.parseDouble(String.valueOf(o));
    }

    // ---------------------------------------------------------------- the activities the workflow calls (pipeline-py)

    static final class Activities implements DynamicActivity {
        final WorkflowClient client;

        Activities(WorkflowClient client) { this.client = client; }

        @Override
        @SuppressWarnings("unchecked")
        public Object execute(EncodedValues args) {
            String type = Activity.getExecutionContext().getInfo().getActivityType();
            Map<String, Object> in = args.get(0, Map.class);
            String fid = String.valueOf(in.get("family_id"));
            return switch (type) {
                case "DesignTask", "BuildVersion" -> Map.of("ok", true);
                case "ValidateVersion" -> Map.of("ok", true, "problems", List.of());
                case "PrepareInstruction", "ApplyInstruction", "AnalyzeStage", "CleanupSnapshots", "CleanupFamily" -> Map.of();
                case "PackageClean" -> Map.of("path", "/clean/v" + in.get("version"), "stripped", List.of());
                case "RunStage" -> runStage(fid, in);
                case "Emit" -> emit(client, fid, in);
                default -> throw new IllegalStateException("unexpected activity " + type);
            };
        }

        static Map<String, Object> runStage(String fid, Map<String, Object> in) {
            String model = String.valueOf(in.get("model"));
            int attempts = num(in.get("attempts")), round = num(in.get("round")), v = num(in.get("version"));
            String label = in.get("label") == null ? null : String.valueOf(in.get("label"));
            Map<String, Object> r;
            List<Map<String, Object>> script = "oracle".equals(model) ? null : byFamily.get(fid).of(model, label, v);
            if ("oracle".equals(model)) r = res(attempts, 0, 0);
            else if (script == null) r = res(0, attempts, 0);
            else r = new LinkedHashMap<>(script.get(Math.min(round, script.size()) - 1));
            r.put("model", model);
            r.put("jobs", List.of("job-" + model + "-v" + v + "-" + (label == null ? "main" : label) + "-r" + round));
            r.put("snapshots", List.of("snap-" + model + "-v" + v));
            Object stop = in.get("stop_when_passes_exceed");
            r.putIfAbsent("early_stopped", stop != null && num(r.get("passes")) > num(stop));
            return r;
        }

        @SuppressWarnings("unchecked")
        static Map<String, Object> emit(WorkflowClient client, String fid, Map<String, Object> in) {
            Scenario sc = byFamily.get(fid);
            String type = String.valueOf(in.get("type"));
            Map<String, Object> p = in.get("payload") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
            TaskFamilyWorkflow wf = client.newWorkflowStub(TaskFamilyWorkflow.class, "family-" + fid);
            // signals sent from inside the activity are recorded before its completion, so the workflow sees them first
            if ("family.revision".equals(type) && sc.rerun != null && sc.sent.add(fid)) wf.action(sc.rerun);
            if ("family.paused".equals(type) && String.valueOf(p.get("holds")).contains("kind=error")) wf.release("error");
            return Map.of("id", String.valueOf(in.get("id")));
        }
    }

    @BeforeAll
    static void start() throws Exception {
        ProfileService.Loaded realm = ProfileService.load(ROOT.resolve("profiles/realm-terminalcraft"), "x");
        realmLadder = LadderSpec.fromProfile(realm.data());   // what FamilyService puts in the input
        realmSha = ProfileService.hash(ROOT.resolve("profiles/realm-terminalcraft"));
        for (int i = 0; i < 4; i++) {
            TestWorkflowEnvironment env = TestWorkflowEnvironment.newInstance();
            Worker java = env.newWorker(TemporalConfig.JAVA_QUEUE);
            java.registerWorkflowImplementationTypes(TaskFamilyWorkflowImpl.class);
            Worker py = env.newWorker(PY);
            py.registerActivitiesImplementations(new Activities(env.getWorkflowClient()));
            env.start();
            envs.add(env);
            free.add(env);
        }
    }

    @AfterAll
    static void stop() {
        for (TestWorkflowEnvironment env : envs) env.close();
    }

    // ---------------------------------------------------------------- running and comparing

    record Run(String fid, Map<String, Object> result, WorkflowExecutionHistory history) { }

    static Run run(Scenario sc, boolean pinned) throws Exception {
        TestWorkflowEnvironment env = free.take();
        try {
            return run(env.getWorkflowClient(), sc, pinned);
        } finally {
            free.put(env);
        }
    }

    static Run run(WorkflowClient client, Scenario sc, boolean pinned) throws TimeoutException {
        String fid = "t" + seq.incrementAndGet() + (pinned ? "pinned" : "builtin");
        byFamily.put(fid, sc);
        Map<String, Object> in = new LinkedHashMap<>();
        in.put("family_id", fid); in.put("name", sc.name); in.put("domain", "test"); in.put("brief", "synthetic ladder test");
        in.put("target_tier", "HARD"); in.put("hardening_rounds", sc.hardeningRounds); in.put("hardening_mode", "until_target");
        in.put("max_build_repairs", 0); in.put("oracle_runs", 1); in.put("qc", Map.of("enabled", false));
        if (pinned) in.put("profile", Map.of("id", "realm-terminalcraft", "sha256", realmSha, "ladder", realmLadder));
        TaskFamilyWorkflow wf = client.newWorkflowStub(TaskFamilyWorkflow.class, WorkflowOptions.newBuilder()
                .setWorkflowId("family-" + fid).setTaskQueue(TemporalConfig.JAVA_QUEUE).build());
        WorkflowClient.start(wf::run, in);
        for (int v = 1; v <= sc.hardeningRounds + 1; v++) wf.instructionSubmitted(v, "sha-v" + v);
        @SuppressWarnings("unchecked")
        Map<String, Object> result = WorkflowStub.fromTyped(wf).getResult(60, TimeUnit.SECONDS, Map.class);
        return new Run(fid, result, client.fetchHistory("family-" + fid));
    }

    /** One entry per scheduled activity and timer, as normalised JSON (lane = the stage it belongs to in a parallel step). */
    record Step(String lane, String json, Map<String, Object> data) { }

    @SuppressWarnings("unchecked")
    static List<Step> trace(Run r, boolean sortJobs) throws Exception {
        List<Step> out = new ArrayList<>();
        for (HistoryEvent e : r.history().getEvents()) {
            Map<String, Object> d = new LinkedHashMap<>();
            if (e.getEventType() == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED) {
                var a = e.getActivityTaskScheduledEventAttributes();
                Payload p = a.getInput().getPayloads(0);
                Map<String, Object> in = OM.readValue(p.getData().toStringUtf8().replace(r.fid(), "FAMILY"), Map.class);
                String type = a.getActivityType().getName();
                if (type.equals("Emit")) in.remove("id");
                if (type.equals("DesignTask")) in.remove("profile");
                d.put("activity", type);
                d.put("input", clean(in, sortJobs));
            } else if (e.getEventType() == EventType.EVENT_TYPE_TIMER_STARTED) {
                d.put("timer", e.getTimerStartedEventAttributes().getStartToFireTimeout().getSeconds());
            } else continue;   // signals are the test's input, and arrive whenever the server takes them
            out.add(new Step(lane(d), OM.writeValueAsString(d), d));
        }
        return canonical(out);
    }

    @SuppressWarnings("unchecked")
    static Object clean(Object o, boolean sortJobs) {
        if (o instanceof Map<?, ?> m) {
            Map<String, Object> c = new LinkedHashMap<>();
            for (var e : ((Map<String, Object>) m).entrySet()) {
                if (e.getKey().equals("since")) continue;
                Object v = clean(e.getValue(), sortJobs);
                if (sortJobs && e.getKey().equals("jobs") && v instanceof List<?> l) {
                    List<String> s = new ArrayList<>();
                    for (Object x : l) s.add(String.valueOf(x));
                    Collections.sort(s);
                    v = s;
                }
                if (sortJobs && e.getKey().equals("reruns") && v instanceof Map<?, ?> rm) v = new TreeMap<>((Map<String, Object>) rm);
                c.put(e.getKey(), v);
            }
            return c;
        }
        if (o instanceof List<?> l) {
            List<Object> c = new ArrayList<>();
            for (Object x : l) c.add(clean(x, sortJobs));
            return c;
        }
        return o;
    }

    @SuppressWarnings("unchecked")
    static String lane(Map<String, Object> d) {
        Map<String, Object> in = d.get("input") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
        Object model = in.get("model");
        if (model == null && in.get("run") instanceof Map<?, ?> run) model = run.get("model");
        if (model == null && in.get("payload") instanceof Map<?, ?> p) model = p.get("model");
        return model == null ? "" : String.valueOf(model);
    }

    static boolean stageEvent(Step s) {
        return s.json().contains("\"type\":\"family.stage\"") || s.json().contains("\"type\":\"tier.decided\"");
    }

    /** Inside a parallel step (from its family.stage event to the next family.stage or tier.decided), stage by stage. */
    static List<Step> canonical(List<Step> steps) {
        List<Step> out = new ArrayList<>();
        for (int i = 0; i < steps.size(); ) {
            Step s = steps.get(i);
            out.add(s);
            i++;
            if (!(stageEvent(s) && s.json().matches(".*\"stage\":\"(rerun )?ladder v\\d+: [a-z_]+( \\+ [a-z_]+)+\".*"))) continue;
            TreeMap<String, List<Step>> lanes = new TreeMap<>();
            while (i < steps.size() && !stageEvent(steps.get(i))) {
                Step x = steps.get(i++);
                lanes.computeIfAbsent(x.lane(), k -> new ArrayList<>()).add(x);
            }
            for (List<Step> l : lanes.values()) out.addAll(l);
        }
        return out;
    }

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> decided(List<Step> t) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Step s : t) {
            Map<String, Object> in = (Map<String, Object>) s.data().get("input");
            if (in != null && "tier.decided".equals(in.get("type"))) out.add((Map<String, Object>) in.get("payload"));
        }
        return out;
    }

    /** null when both runs did the same; otherwise where they first differ. */
    static String compare(Scenario sc) {
        TestWorkflowEnvironment env = null;
        try {
            env = free.take();
            Run builtin = run(env.getWorkflowClient(), sc, false), pinned = run(env.getWorkflowClient(), sc, true);
            List<Step> a = trace(builtin, sc.sortJobs), b = trace(pinned, sc.sortJobs);
            for (int i = 0; i < Math.max(a.size(), b.size()); i++) {
                String x = i < a.size() ? a.get(i).json() : "(end)", y = i < b.size() ? b.get(i).json() : "(end)";
                if (!x.equals(y)) return sc.name + ": step " + i + " differs\n  built-in: " + x + "\n  profile:  " + y;
            }
            String ra = OM.writeValueAsString(clean(builtin.result(), sc.sortJobs)), rb = OM.writeValueAsString(clean(pinned.result(), sc.sortJobs));
            if (!ra.equals(rb)) return sc.name + ": results differ\n  built-in: " + ra + "\n  profile:  " + rb;
            if (decided(a).isEmpty()) return sc.name + ": no tier was decided";
            return null;
        } catch (Exception e) {
            return sc.name + ": " + e;
        } finally {
            if (env != null) free.add(env);
        }
    }

    static void compareAll(List<Scenario> scenarios) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(envs.size());
        try {
            List<Future<String>> fs = new ArrayList<>();
            for (Scenario sc : scenarios) fs.add(pool.submit(() -> compare(sc)));
            List<String> bad = new ArrayList<>();
            for (Future<String> f : fs) {
                String r = f.get(10, TimeUnit.MINUTES);
                if (r != null) bad.add(r);
            }
            assertTrue(bad.isEmpty(), bad.size() + " of " + scenarios.size() + " scenarios differ:\n" + String.join("\n", bad.subList(0, Math.min(5, bad.size()))));
        } finally {
            pool.shutdownNow();
        }
    }

    // ---------------------------------------------------------------- scenarios

    @SuppressWarnings("unchecked")
    static Scenario fromStored(Map<String, Object> row) {
        Map<String, Object> lad = (Map<String, Object>) row.get("ladder");
        Scenario sc = new Scenario("stored " + row.get("source") + " " + row.get("id"));
        for (String m : MODELS) {
            if (!(lad.get(m) instanceof Map<?, ?> c)) continue;
            Map<String, Object> r = res(0, 0, 0);
            for (String k : List.of("passes", "fails", "blocked", "unscored", "cancelled", "errors_replaced"))
                r.put(k, num(((Map<String, Object>) c).get(k)));
            sc.main(m, r);
        }
        return sc;
    }

    @Test
    void hardTargetReturnsEasierDraftsForHardening() throws Exception {
        for (String tier : List.of("NONE_TOO_EASY", "EASY", "MEDIUM")) {
            Scenario sc = new Scenario(tier).stage("luna", "1", null,
                    tier.equals("NONE_TOO_EASY") ? res(4, 0, 0) : res(1, 3, 0))
                    .main("haiku", res(1, 3, 0))
                    .stage("sol", "1", null, tier.equals("EASY") ? res(7, 1, 0) : res(5, 3, 0))
                    .stage("sol", "2", null, res(2, 6, 0)).main("opus", res(1, 3, 0));
            sc.hardeningRounds = 1;
            var events = trace(run(sc, true), false);
            var decisions = decided(events);
            assertEquals(tier, decisions.get(0).get("tier"));
            assertFalse(decisions.get(0).containsKey("opus"));
            assertEquals(!tier.equals("NONE_TOO_EASY"), decisions.get(0).containsKey("sol"));
            assertTrue(events.toString().contains("harden"));
            assertEquals("HARD", decisions.get(1).get("tier"));
        }
    }

    @Test
    void astraOnlyAfterOpusRefusal() throws Exception {
        for (boolean pinned : List.of(false, true)) {
            for (int blocked : List.of(0, 1, 4)) {
                Scenario sc = new Scenario("comparison").main("luna", res(1, 3, 0)).main("haiku", res(1, 3, 0))
                        .main("sol", res(2, 6, 0)).main("opus", res(0, 4 - blocked, blocked));
                var trace = trace(run(sc, pinned), false);
                var ladder = decided(trace).get(0);
                assertEquals(blocked > 0, ladder.containsKey("astra"));
                assertEquals(blocked >= 2 ? "NONE_BLOCKED" : "HARD", ladder.get("tier"));
                if (blocked > 0) assertEquals(4, ((Map<?, ?>) ladder.get("astra")).get("attempts"));
            }
        }
    }

    @Test
    @SuppressWarnings("unchecked")
    void everyStoredLadderRunsTheSameWayAndGetsTheRecordedTier() throws Exception {
        List<Map<String, Object>> rows = OM.readValue(ROOT.resolve("worker/tests/fixtures/stored_ladders.json").toFile(), List.class);
        assertEquals(348, rows.size());
        List<Scenario> all = new ArrayList<>();
        for (Map<String, Object> row : rows) all.add(fromStored(row));
        compareAll(all);
        // and the pinned run reaches the tier recorded for that ladder (the ladders computeTier can decide)
        int checked = 0;
        for (int i = 0; i < rows.size(); i++) {
            Map<String, Object> lad = (Map<String, Object>) rows.get(i).get("ladder");
            if (TaskFamilyWorkflowImpl.computeTier(lad) == null) continue;
            if (i % 7 != 0) continue;   // a sample: compareAll already showed both runs decide the same tier
            Run r = run(fromStored(rows.get(i)), true);
            assertEquals(rows.get(i).get("recorded"), decided(trace(r, false)).get(0).get("tier"), String.valueOf(rows.get(i).get("id")));
            checked++;
        }
        assertTrue(checked >= 40);
    }

    @Test
    void aGridOfOutcomesRunsTheSameWay() throws Exception {
        List<Scenario> all = new ArrayList<>();
        int[][] lh = new int[15][];
        int k = 0;
        for (int p = 0; p <= 4; p++) for (int b = 0; p + b <= 4; b++) lh[k++] = new int[]{p, b};
        // every Luna x Haiku outcome (passes, blocked), with a Sol and Opus result that keeps the ladder going
        for (int[] l : lh) for (int[] h : lh)
            all.add(new Scenario("grid luna " + Arrays.toString(l) + " haiku " + Arrays.toString(h))
                    .main("luna", res(l[0], 4 - l[0] - l[1], l[1])).main("haiku", res(h[0], 4 - h[0] - h[1], h[1]))
                    .main("sol", res(2, 6, 0)).main("opus", res(1, 3, 0)));
        // every Sol outcome after an easy-enough Luna + Haiku, then every Opus outcome after a low Sol
        for (int p = 0; p <= 8; p++) for (int b = 0; p + b <= 8; b++)
            all.add(new Scenario("grid sol " + p + "/" + b).main("luna", res(1, 3, 0)).main("haiku", res(1, 2, 1))
                    .main("sol", res(p, 8 - p - b, b)).main("opus", res(1, 3, 0)));
        for (int s : new int[]{0, 4}) for (int[] o : lh)
            all.add(new Scenario("grid opus " + Arrays.toString(o) + " after sol " + s).main("luna", res(0, 4, 0))
                    .main("haiku", res(0, 4, 0)).main("sol", res(s, 8 - s, 0)).main("opus", res(o[0], 4 - o[0] - o[1], o[1])));
        assertEquals(300, all.size());
        compareAll(all);
    }

    @Test
    void replacementsUsageLimitsAndInconclusiveHoldsRunTheSameWay() throws Exception {
        List<Scenario> all = new ArrayList<>();
        // a short round, then the replacement round fills the stage (round 2 is called with the missing attempts only)
        all.add(new Scenario("sol short then filled").main("luna", res(1, 3, 0)).main("haiku", res(0, 4, 0))
                .main("sol", with(res(1, 4, 0), "limit_reset", "2000-01-01T00:00:00Z"), res(0, 3, 0)).main("opus", res(1, 3, 0)));
        // a usage-limit wait in one of the parallel stages
        all.add(new Scenario("haiku usage limit").main("luna", res(2, 2, 0))
                .main("haiku", with(res(0, 1, 0), "limit_reset", "2000-01-01T00:00:00Z"), res(1, 2, 0))
                .main("sol", res(3, 5, 0)).main("opus", res(2, 2, 0)));
        // inconclusive: the stage stays short, the error hold is released and only the missing trials run
        all.add(new Scenario("opus inconclusive then released").main("luna", res(0, 4, 0)).main("haiku", res(0, 4, 0))
                .main("sol", res(1, 7, 0)).main("opus", with(res(1, 1, 0), "unscored", 2), res(0, 2, 0)));
        all.add(new Scenario("luna inconclusive in the parallel step").main("luna", with(res(1, 0, 0), "unscored", 3), res(0, 3, 0))
                .main("haiku", res(1, 3, 0)).main("sol", res(2, 6, 0)).main("opus", res(0, 4, 0)));
        // early stops in a later round: the limit sent is what is left above the passes so far
        all.add(new Scenario("sol early stop in round 2").main("luna", res(0, 4, 0)).main("haiku", res(1, 3, 0))
                .main("sol", with(res(5, 0, 0), "limit_reset", "2000-01-01T00:00:00Z"), with(res(2, 0, 0), "early_stopped", true)));
        all.add(new Scenario("worker early stop flag").main("luna", with(res(4, 0, 0), "early_stopped", true)).main("haiku", res(3, 1, 0)));
        // two versions: the second ladder of a hardening round
        Scenario two = new Scenario("two versions").stage("luna", "1", null, res(4, 0, 0)).stage("haiku", "1", null, res(4, 0, 0))
                .stage("luna", "2", null, res(0, 4, 0)).stage("haiku", "2", null, res(1, 3, 0)).main("sol", res(1, 7, 0)).main("opus", res(2, 2, 0));
        two.hardeningRounds = 1;
        all.add(two);
        compareAll(all);
    }

    /** v1 ends below the target, so a revision starts; the rerun of v1 arrives with it and runs at the next step boundary. */
    static Scenario rerun(String stage, boolean tooEasy) {
        Scenario sc = new Scenario("rerun " + stage + (tooEasy ? " after too easy" : ""));
        if (tooEasy) sc.stage("luna", "1", null, res(4, 0, 0)).stage("haiku", "1", null, res(4, 0, 0));
        else sc.stage("luna", "1", null, res(0, 4, 0)).stage("haiku", "1", null, res(0, 4, 0))
                .stage("sol", "1", null, res(3, 5, 0)).stage("opus", "1", null, res(3, 1, 0));
        sc.stage("luna", "1", "rr1", tooEasy ? res(1, 3, 0) : res(4, 0, 0)).stage("haiku", "1", "rr1", tooEasy ? res(2, 2, 0) : res(4, 0, 0))
                .stage("sol", "1", "rr1", res(7, 1, 0)).stage("opus", "1", "rr1", res(1, 3, 0))
                .stage("luna", "2", null, res(1, 3, 0)).stage("haiku", "2", null, res(1, 3, 0)).stage("sol", "2", null, res(7, 1, 0));
        sc.hardeningRounds = 1;
        sc.sortJobs = stage.equals("luna_haiku");
        sc.rerun = new LinkedHashMap<>(Map.of("id", "act-" + stage, "action", "rerun_ladder_stage", "version", 1, "stage", stage,
                "actor", "test"));
        return sc;
    }

    @SuppressWarnings("unchecked")
    static List<String> actionMessages(Run r) throws Exception {
        List<String> out = new ArrayList<>();
        for (Step s : trace(r, false)) {
            Map<String, Object> in = (Map<String, Object>) s.data().get("input");
            if (in != null && String.valueOf(in.get("type")).matches("action\\.(completed|rejected)"))
                out.add(in.get("type") + ": " + ((Map<String, Object>) in.get("payload")).get("message"));
        }
        return out;
    }

    @Test
    void rerunsOfEachStepRunTheSameWay() throws Exception {
        Map<Scenario, String> want = new LinkedHashMap<>();
        want.put(rerun("luna_haiku", false), "action.completed: reran luna_haiku on v1; tier MEDIUM -> NONE_TOO_EASY");
        want.put(rerun("sol", false), "action.completed: reran sol on v1; tier MEDIUM -> EASY");
        want.put(rerun("opus", false), "action.completed: reran opus on v1; tier MEDIUM -> HARD");
        want.put(rerun("luna_haiku", true), "action.completed: reran luna_haiku on v1; tier kept (NONE_TOO_EASY): the stage the rules "
                + "need next was never run");
        want.put(rerun("bogus", false), "action.rejected: stage must be luna_haiku, sol or opus");
        compareAll(new ArrayList<>(want.keySet()));
        for (var e : want.entrySet()) assertEquals(List.of(e.getValue()), actionMessages(run(e.getKey(), true)), e.getKey().name);
    }

    // ---------------------------------------------------------------- the version marker and replay

    static boolean hasMarker(WorkflowExecutionHistory h, String changeId) {
        for (HistoryEvent e : h.getEvents()) {
            if (e.getEventType() != EventType.EVENT_TYPE_MARKER_RECORDED) continue;
            var d = e.getMarkerRecordedEventAttributes().getDetailsMap().get("changeId");
            if (d != null && d.getPayloadsCount() > 0 && d.getPayloads(0).getData().toStringUtf8().contains(changeId)) return true;
        }
        return false;
    }

    @Test
    void onlyPinnedRunsRecordTheChangeAndBothReplay() throws Exception {
        Scenario sc = new Scenario("replay").main("luna", res(1, 3, 0)).main("haiku", res(0, 4, 0)).main("sol", res(2, 6, 0)).main("opus", res(1, 3, 0));
        Run builtin = run(sc, false), pinned = run(sc, true);
        assertFalse(hasMarker(builtin.history(), TaskFamilyWorkflowImpl.V_PROFILE_LADDER));
        assertTrue(hasMarker(pinned.history(), TaskFamilyWorkflowImpl.V_PROFILE_LADDER));
        WorkflowReplayer.replayWorkflowExecution(builtin.history(), TaskFamilyWorkflowImpl.class);
        WorkflowReplayer.replayWorkflowExecution(pinned.history(), TaskFamilyWorkflowImpl.class);
        assertEquals("HARD", decided(trace(pinned, false)).get(0).get("tier"));
    }

    @Test
    @SuppressWarnings("unchecked")
    void aPinnedLadderThatTheRulesCannotDecideIsRecordedAsNone() throws Exception {
        // a profile whose run_if skips Opus while its rules still need it: the tier is NONE with the reason
        Map<String, Object> broken = OM.readValue(OM.writeValueAsString(realmLadder), Map.class);
        ((Map<String, Object>) ((List<Object>) broken.get("stages")).get(3)).put("run_if", "sol.passes < 0");
        Map<String, Object> saved = realmLadder;
        Scenario sc = new Scenario("undecided").main("luna", res(1, 3, 0)).main("haiku", res(0, 4, 0)).main("sol", res(2, 6, 0));
        try {
            realmLadder = broken;
            Run r = run(sc, true);
            Map<String, Object> d = decided(trace(r, false)).get(0);
            assertEquals("NONE", d.get("tier"));
            assertEquals(Map.of("rule", 5, "missing_stage", "opus"), d.get("tier_undecided"));
            assertFalse(d.containsKey("opus"));
        } finally {
            realmLadder = saved;
        }
    }
}
