package pipeline.profile;

import java.util.*;

/**
 * A profile's model ladder as the task family workflow runs it: {@code [[evaluate.stages]]} plus the {@code [decide]} tiers
 * and rules. Pure data and pure functions, so TaskFamilyWorkflowImpl can rebuild it from its input on every replay.
 *
 * How it runs: stages in profile order. Consecutive stages with the same {@code group} form one step and run in parallel;
 * any other stage is a step of its own. A stage runs only when its {@code run_if} holds on the counts of the stages that
 * ran before its step; a {@code run_if} that names a stage which never ran is false. A stage stops early once its passes
 * exceed {@code stop_when_passes_exceed}. The tier is the first {@code [decide] rules} entry that holds (TierRules).
 *
 * The workflow input form ({@link #toMap()}) is {stages: [{name, models, attempts, stop_when_passes_exceed?, group?,
 * run_if?}], tiers, rules}. {@link #of} must keep accepting every form it accepted before: a family replays its input.
 */
public final class LadderSpec {
    /** Keys the workflow keeps in a ladder next to the stage counts; a stage may not use them as its name. */
    public static final Set<String> RESERVED = Set.of("snapshots", "jobs", "tier", "tier_undecided", "reruns", "rerun");
    /** The tiers TaskFamilyWorkflowImpl.decide() and rank() understand. */
    public static final Set<String> KNOWN_TIERS = Set.of("NONE", "NONE_BLOCKED", "NONE_TOO_EASY", "NONE_ZERO_PASS", "EASY",
            "MEDIUM", "HARD");
    private static final String IDENT = "[a-z][a-z0-9_]*";
    private static final String MODEL_KEY = "[a-z0-9][a-z0-9_.-]*";

    /** One stage: {@code model} is the RunStage model key; {@code stopAbove} is null when the stage never stops early. */
    public record Stage(String name, String model, int attempts, Integer stopAbove, String group, String runIf) { }

    private final List<Stage> stages;
    private final List<String> tiers;
    private final List<Map<String, Object>> rules;
    private final TierRules tierRules;
    private final Map<String, TierRules.Expr> runIf = new HashMap<>();
    private final List<List<Stage>> steps = new ArrayList<>();
    private final List<String> stepKeys = new ArrayList<>();

    private LadderSpec(List<Stage> stages, List<String> tiers, List<Map<String, Object>> rules) {
        this.stages = List.copyOf(stages);
        this.tiers = List.copyOf(tiers);
        this.rules = rules;
        List<String> names = new ArrayList<>();
        for (Stage s : stages) names.add(s.name());
        this.tierRules = new TierRules(rules, tiers, names);
        Set<String> before = new HashSet<>();   // stages of earlier steps
        Set<String> groupsSeen = new HashSet<>();
        for (int i = 0; i < stages.size(); ) {
            Stage first = stages.get(i);
            List<Stage> step = new ArrayList<>(List.of(first));
            int j = i + 1;
            if (!first.group().isEmpty()) {
                if (!groupsSeen.add(first.group()))
                    throw new IllegalArgumentException("group " + first.group() + ": its stages must be next to each other");
                if (names.contains(first.group()))
                    throw new IllegalArgumentException("group " + first.group() + " has the name of a stage");
                while (j < stages.size() && stages.get(j).group().equals(first.group())) step.add(stages.get(j++));
            }
            for (Stage s : step) {
                if (s.runIf().isEmpty()) continue;
                try {
                    runIf.put(s.name(), TierRules.compile(s.runIf(), before).expr());
                } catch (TierRules.RuleError e) {
                    throw new IllegalArgumentException("stage " + s.name() + " run_if: " + e.getMessage()
                            + " (run_if may name only stages of earlier steps)");
                }
            }
            for (Stage s : step) before.add(s.name());
            steps.add(List.copyOf(step));
            stepKeys.add(first.group().isEmpty() ? first.name() : first.group());
            i = j;
        }
    }

    /** Reads and checks the workflow input form. Throws IllegalArgumentException (TierRules.RuleError included). */
    public static LadderSpec of(Map<String, Object> spec) {
        if (spec == null) throw new IllegalArgumentException("no ladder");
        if (!(spec.get("stages") instanceof List<?> raw) || raw.isEmpty()) throw new IllegalArgumentException("stages must be a non-empty list");
        List<Stage> stages = new ArrayList<>();
        Set<String> names = new HashSet<>();
        for (int i = 0; i < raw.size(); i++) {
            String where = "stage #" + (i + 1);
            if (!(raw.get(i) instanceof Map<?, ?> s)) throw new IllegalArgumentException(where + " must be a table");
            Set<Object> keys = new HashSet<>(s.keySet());
            keys.removeAll(Set.of("name", "models", "attempts", "stop_when_passes_exceed", "group", "run_if", "variant"));
            if (!keys.isEmpty()) throw new IllegalArgumentException(where + ": unknown fields " + keys);
            if (!(s.get("name") instanceof String name) || !name.matches(IDENT)) throw new IllegalArgumentException(where + " name must be a lower-case identifier");
            where = "stage " + name;
            if (RESERVED.contains(name)) throw new IllegalArgumentException(where + ": the name is reserved");
            if (!names.add(name)) throw new IllegalArgumentException(where + " is named twice");
            if (!(s.get("models") instanceof List<?> models) || models.size() != 1 || !(models.get(0) instanceof String model)
                    || !model.matches(MODEL_KEY))
                throw new IllegalArgumentException(where + ": the workflow runs exactly one model per stage (models = [\"<key>\"])");
            if (s.get("variant") != null && !"".equals(s.get("variant")))
                throw new IllegalArgumentException(where + ": variant stages are not supported by the workflow");
            int attempts = whole(s.get("attempts"), where + " attempts");
            if (attempts < 1) throw new IllegalArgumentException(where + " attempts must be at least 1");
            Integer stop = null;
            if (s.get("stop_when_passes_exceed") != null) {
                stop = whole(s.get("stop_when_passes_exceed"), where + " stop_when_passes_exceed");
                if (stop < 0 || stop > attempts) throw new IllegalArgumentException(where + " stop_when_passes_exceed must be from 0 to attempts");
            }
            String group = text(s.get("group"), where + " group");
            if (!group.isEmpty() && !group.matches(IDENT)) throw new IllegalArgumentException(where + " group must be a lower-case identifier");
            if (RESERVED.contains(group)) throw new IllegalArgumentException(where + ": group name " + group + " is reserved");
            String runIf = text(s.get("run_if"), where + " run_if");
            stages.add(new Stage(name, model, attempts, stop, group, runIf.strip()));
        }
        if (!(spec.get("tiers") instanceof List<?> t) || t.isEmpty()) throw new IllegalArgumentException("tiers must be a non-empty list");
        List<String> tiers = new ArrayList<>();
        for (Object o : t) {
            if (!(o instanceof String tier) || tiers.contains(tier)) throw new IllegalArgumentException("tiers must be distinct names");
            if (!KNOWN_TIERS.contains(tier)) throw new IllegalArgumentException("tier " + tier + " is not one the workflow knows " + new TreeSet<>(KNOWN_TIERS));
            tiers.add(tier);
        }
        if (!(spec.get("rules") instanceof List<?> r) || r.isEmpty()) throw new IllegalArgumentException("rules must be a non-empty list");
        List<Map<String, Object>> rules = new ArrayList<>();
        for (Object o : r) rules.add(plainRule(o));
        return new LadderSpec(stages, tiers, rules);
    }

    /**
     * The workflow input form of a parsed profile.toml: its stages (each model must be in [evaluate.models]) and its [decide]
     * tiers and rules. Throws IllegalArgumentException when the workflow cannot run that ladder.
     */
    public static Map<String, Object> fromProfile(Map<String, Object> data) {
        Map<String, Object> evaluate = table(data, "evaluate");
        Map<String, Object> models = table(evaluate, "models");
        List<Object> stages = new ArrayList<>();
        for (Object o : evaluate.get("stages") instanceof List<?> l ? l : List.of()) {
            if (!(o instanceof Map<?, ?> s)) throw new IllegalArgumentException("[[evaluate.stages]] entries must be tables");
            if (s.get("models") instanceof List<?> ms) for (Object m : ms)
                if (!models.containsKey(String.valueOf(m))) throw new IllegalArgumentException("stage " + s.get("name") + ": model " + m + " is not in [evaluate.models]");
            stages.add(s);
        }
        Map<String, Object> decide = table(data, "decide");
        Map<String, Object> spec = new LinkedHashMap<>();
        spec.put("stages", stages);
        spec.put("tiers", decide.get("tiers"));
        spec.put("rules", decide.get("rules"));
        return of(spec).toMap();
    }

    /** The workflow input form: plain lists, maps, strings and integers. */
    public Map<String, Object> toMap() {
        List<Object> st = new ArrayList<>();
        for (Stage s : stages) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("name", s.name());
            m.put("models", new ArrayList<>(List.of(s.model())));
            m.put("attempts", s.attempts());
            if (s.stopAbove() != null) m.put("stop_when_passes_exceed", s.stopAbove());
            if (!s.group().isEmpty()) m.put("group", s.group());
            if (!s.runIf().isEmpty()) m.put("run_if", s.runIf());
            st.add(m);
        }
        List<Object> rs = new ArrayList<>();
        for (Map<String, Object> r : rules) rs.add(plainRule(r));
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("stages", st);
        out.put("tiers", new ArrayList<>(tiers));
        out.put("rules", rs);
        return out;
    }

    public List<Stage> stages() {
        return stages;
    }

    /** The steps in order; each holds one stage, or the stages of one group (run in parallel). */
    public List<List<Stage>> steps() {
        return steps;
    }

    /** The step a stage action names: a group, or a stage outside any group. null when there is none. */
    public List<Stage> step(String key) {
        int i = stepKeys.indexOf(key);
        return i < 0 ? null : steps.get(i);
    }

    /** The names a stage action may use, as "a, b or c". */
    public String stepChoices() {
        if (stepKeys.size() == 1) return stepKeys.get(0);
        return String.join(", ", stepKeys.subList(0, stepKeys.size() - 1)) + " or " + stepKeys.get(stepKeys.size() - 1);
    }

    /** The stages of a step that run, given the ladder so far: no run_if, or a run_if that holds (a missing stage = false). */
    public List<Stage> runnable(List<Stage> step, Map<String, Object> ladder) {
        List<Stage> out = new ArrayList<>();
        for (Stage s : step) {
            TierRules.Expr e = runIf.get(s.name());
            if (e == null) { out.add(s); continue; }
            try {
                if (e.eval(ladder) != 0) out.add(s);
            } catch (TierRules.MissingStage m) {
                // a stage it depends on never ran: neither does this one
            }
        }
        return out;
    }

    public TierRules.Decision decide(Map<String, Object> ladder) {
        return tierRules.explain(ladder);
    }

    public static String names(List<Stage> stages, String sep) {
        List<String> n = new ArrayList<>();
        for (Stage s : stages) n.add(s.name());
        return String.join(sep, n);
    }

    private static Map<String, Object> plainRule(Object o) {
        if (!(o instanceof Map<?, ?> m)) throw new IllegalArgumentException("each rule must be a table, got " + o);
        Map<String, Object> r = new LinkedHashMap<>();
        for (String k : List.of("requires", "when", "tier")) {
            if (!m.containsKey(k)) continue;
            Object v = m.get(k);
            r.put(k, v instanceof List<?> l ? new ArrayList<Object>(l) : v);
        }
        if (r.size() != m.size()) throw new IllegalArgumentException("a rule has only when, tier and optionally requires, got " + m);
        return r;
    }

    private static int whole(Object o, String what) {
        if (o instanceof Integer || o instanceof Long || o instanceof Short) {
            long v = ((Number) o).longValue();
            if (v >= Integer.MIN_VALUE && v <= Integer.MAX_VALUE) return (int) v;
        }
        throw new IllegalArgumentException(what + " must be a whole number, got " + o);
    }

    private static String text(Object o, String what) {
        if (o == null) return "";
        if (o instanceof String s) return s;
        throw new IllegalArgumentException(what + " must be a string");
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> table(Map<String, Object> data, String key) {
        return data != null && data.get(key) instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
    }
}
