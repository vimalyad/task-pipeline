package pipeline.settings;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.dataformat.toml.TomlMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import pipeline.events.EventBus;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

/**
 * Per-stage engine/model config and the hardening-rounds settings.
 * Effective config = built-in defaults, overlaid by pipeline.toml ([agents], [analyzer], [qc], [pipeline], [stages.NAME]),
 * overlaid by the latest saved version (settings key stages_config, written by a settings.changed event).
 * Families snapshot the effective config into their workflow input when they start.
 */
@Service
public class StageConfigService {
    public static final String KEY = "stages_config";
    public static final List<String> STAGES = List.of("design", "build", "revise", "repair", "qc", "scout", "analyze", "parse", "instruction");
    /** Fields a stage config may set. */
    public static final Set<String> FIELDS = Set.of("engine", "model", "fallback", "timeout_min", "effort", "provider");
    /** Stages that make one direct API call (no agent): engine api or none only. */
    public static final Set<String> API_ONLY = Set.of("parse");
    public static final List<String> ENGINES = List.of("claude", "codex", "api", "none");
    /** These stages never run on the subscription: codex on BetterRate, or the claude engine with provider gateway. */
    public static final Set<String> BETTERRATE_ONLY = Set.of("revise", "repair", "qc");
    /** provider: "" or "default" = the engine's usual one (subscription, BetterRate); "gateway" = the model gateway
     *  (worker module gateway.py). A fallback entry names it as engine@provider[:model]. */
    public static final String GATEWAY = "gateway";
    public static final List<String> PROVIDERS = List.of("", "default", GATEWAY);
    /** Engines that can run through the gateway (GATEWAY_OPENAI_BASE_URL is not used). */
    public static final Set<String> GATEWAY_ENGINES = Set.of("claude", "api");
    public static final List<String> MODES = List.of("until_target", "always");
    /** [pipeline] instruction_mode: ai_draft = the drafter writes and submits a labelled AI pre-screen draft; human = wait for a person. */
    public static final List<String> INSTRUCTION_MODES = List.of("ai_draft", "human");

    private final JdbcTemplate jdbc;
    private final EventBus bus;
    private final ObjectMapper om;
    private final Path toml;

    public StageConfigService(JdbcTemplate jdbc, EventBus bus, ObjectMapper om, @Value("${pipeline.config-dir}") String configDir) {
        this.jdbc = jdbc;
        this.bus = bus;
        this.om = om;
        this.toml = Path.of(configDir).resolve("pipeline.toml");
    }

    public static class Invalid extends RuntimeException {
        public Invalid(String m) { super(m); }
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> readToml() {
        try {
            return new TomlMapper().readValue(Files.readString(toml), Map.class);
        } catch (Exception e) {
            return Map.of();
        }
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> table(Map<String, Object> m, String k) {
        return m.get(k) instanceof Map<?, ?> t ? (Map<String, Object>) t : Map.of();
    }

    private static Map<String, Object> stage(String engine, String model, List<String> fallback, int timeoutMin, String effort) {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("engine", engine); s.put("model", model); s.put("fallback", new ArrayList<>(fallback)); s.put("timeout_min", timeoutMin);
        s.put("effort", effort); s.put("provider", "");
        return s;
    }

    /**
     * A settings layer that sets the engine (for [health]: the model) without a provider means the engine's usual provider:
     * a provider never carries over from a lower layer onto an engine it was not chosen for. Same rule in the worker.
     */
    static Map<String, Object> bindProvider(Map<String, Object> layer, String key) {
        if (!layer.containsKey(key) || layer.containsKey("provider")) return layer;
        Map<String, Object> out = new LinkedHashMap<>(layer);
        out.put("provider", "");
        return out;
    }

    static String provider(Object p) {
        return p == null ? "" : String.valueOf(p).trim().toLowerCase(Locale.ROOT);
    }

    static boolean isGateway(Object p) {
        return GATEWAY.equals(provider(p));
    }

    /** Defaults from the code plus pipeline.toml. */
    @SuppressWarnings("unchecked")
    public Map<String, Object> base() {
        Map<String, Object> t = readToml();
        Map<String, Object> agents = table(t, "agents");
        Map<String, Object> analyzer = table(t, "analyzer");
        Map<String, Object> qc = table(t, "qc");
        Map<String, Object> research = table(t, "research");
        String claudeModel = String.valueOf(agents.getOrDefault("claude_model", "opus"));
        String codexModel = String.valueOf(agents.getOrDefault("codex_model", "gpt-6.1-sol"));
        List<String> order = agents.get("engine_order") instanceof List<?> l ? l.stream().map(String::valueOf).toList() : List.of("claude", "codex");
        String first = order.isEmpty() ? "claude" : order.get(0);
        List<String> fb = new ArrayList<>();
        for (int i = 1; i < order.size(); i++) fb.add(order.get(i).equals("codex") ? "codex:" + codexModel : order.get(i));
        String firstModel = first.equals("codex") ? codexModel : claudeModel;

        Map<String, Object> st = new LinkedHashMap<>();
        st.put("design", stage(first, firstModel, fb, 240, null));
        st.put("build", stage(first, firstModel, fb, 240, null));
        st.put("revise", stage("codex", codexModel, List.of(), 240, null));
        st.put("repair", stage("codex", codexModel, List.of(), 240, null));
        st.put("qc", stage("codex", String.valueOf(qc.getOrDefault("model", codexModel)), List.of(), num(qc.get("timeout_min"), 45), null));
        st.put("scout", stage(first, firstModel, fb, num(research.get("timeout_min"), 40), null));
        st.put("analyze", stage("api", String.valueOf(analyzer.getOrDefault("model", "gpt-5.4-mini")), List.of(), 10, null));
        st.put("parse", stage("api", "gpt-5.4-mini", List.of(), 2, null));
        st.put("instruction", stage(first, firstModel, fb, 30, null));   // AI pre-screen draft of instruction.md (drafter, outside the workflow)
        Map<String, Object> tomlStages = table(t, "stages");
        for (String name : STAGES) {
            Map<String, Object> o = table(tomlStages, name);
            ((Map<String, Object>) st.get(name)).putAll(bindProvider(o, "engine"));
        }
        Map<String, Object> pl = table(t, "pipeline");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("stages", st);
        out.put("hardening_rounds", num(pl.containsKey("hardening_rounds") ? pl.get("hardening_rounds") : pl.get("max_revisions"), 3));
        out.put("hardening_mode", String.valueOf(pl.getOrDefault("hardening_mode", "until_target")));
        String im = String.valueOf(pl.getOrDefault("instruction_mode", "human"));
        out.put("instruction_mode", INSTRUCTION_MODES.contains(im) ? im : "human");
        // limitfb: [claude_limit], [health], [harbor] ladder_effort (defaults < pipeline.toml < saved version, like the rest)
        for (String name : EXTRA.keySet()) {
            Map<String, Object> e = new LinkedHashMap<>(EXTRA.get(name));
            Map<String, Object> src = name.equals("ladder_effort") ? table(table(t, "harbor"), "ladder_effort") : table(t, name);
            if (name.equals("health")) src = bindProvider(src, "model");
            for (var x : src.entrySet()) if (e.containsKey(x.getKey())) e.put(x.getKey(), x.getValue());
            out.put(name, e);
        }
        return out;
    }

    /** limitfb settings blocks and their defaults (keys are the only allowed fields). */
    public static final Map<String, Map<String, Object>> EXTRA = new LinkedHashMap<>();
    static {
        EXTRA.put("claude_limit", new LinkedHashMap<>(Map.of("enabled", true, "probe_every_min", 15, "failover", true)));
        Map<String, Object> h = new LinkedHashMap<>();
        h.put("enabled", true); h.put("every_min", 30); h.put("run_cap_usd", 0.5); h.put("day_cap_usd", 8.0); h.put("model", "gpt-6.1-sol");
        h.put("provider", "");
        EXTRA.put("health", h);
        Map<String, Object> le = new LinkedHashMap<>();
        le.put("luna", ""); le.put("haiku", ""); le.put("sol", ""); le.put("opus", "");
        EXTRA.put("ladder_effort", le);
    }
    public static final List<String> CLAUDE_EFFORTS = List.of("low", "medium", "high", "xhigh", "max");
    public static final List<String> CODEX_EFFORTS = List.of("none", "minimal", "low", "medium", "high", "xhigh", "max");

    @SuppressWarnings("unchecked")
    static void validateExtra(String name, Map<String, Object> v) {
        for (String k : v.keySet())
            if (!EXTRA.get(name).containsKey(k)) throw new Invalid(name + ": unknown field '" + k + "' (allowed: " + EXTRA.get(name).keySet() + ")");
        switch (name) {
            case "claude_limit" -> {
                if (!(v.get("enabled") instanceof Boolean) || !(v.get("failover") instanceof Boolean))
                    throw new Invalid("claude_limit.enabled and claude_limit.failover must be true or false");
                int p = num(v.get("probe_every_min"), -1);
                if (p < 5 || p > 240) throw new Invalid("claude_limit.probe_every_min must be 5 to 240");
            }
            case "health" -> {
                if (!(v.get("enabled") instanceof Boolean)) throw new Invalid("health.enabled must be true or false");
                int e = num(v.get("every_min"), -1);
                if (e < 10 || e > 720) throw new Invalid("health.every_min must be 10 to 720");
                double rc = dbl(v.get("run_cap_usd"), -1), dc = dbl(v.get("day_cap_usd"), -1);
                if (rc < 0 || rc > 2) throw new Invalid("health.run_cap_usd must be 0 to 2");
                if (dc < 0 || dc > 20) throw new Invalid("health.day_cap_usd must be 0 to 20");
                if (String.valueOf(v.get("model")).isBlank()) throw new Invalid("health.model must be non-empty");
                if (!PROVIDERS.contains(provider(v.get("provider")))) throw new Invalid("health.provider must be one of " + PROVIDERS);
                if (isGateway(v.get("provider")) && String.valueOf(v.get("model")).trim().startsWith("gpt-"))
                    throw new Invalid("health: the gateway runs claude-* models only (GATEWAY_OPENAI_BASE_URL is not used)");
            }
            case "ladder_effort" -> {
                for (var e : v.entrySet()) {
                    String s = e.getValue() == null ? "" : String.valueOf(e.getValue()).trim().toLowerCase(Locale.ROOT);
                    List<String> ok = Set.of("haiku", "opus").contains(e.getKey()) ? CLAUDE_EFFORTS : CODEX_EFFORTS;
                    if (!s.isEmpty() && !ok.contains(s))
                        throw new Invalid("ladder_effort." + e.getKey() + " must be empty (harness default) or one of " + ok);
                    v.put(e.getKey(), s);
                }
            }
            default -> { }
        }
    }

    private static double dbl(Object o, double d) {
        if (o instanceof Number n) return n.doubleValue();
        try { return Double.parseDouble(String.valueOf(o)); } catch (Exception e) { return d; }
    }

    /** The latest saved version, or null. */
    public Map<String, Object> saved() {
        List<String> v = jdbc.queryForList("select value from settings where key=?", String.class, KEY);
        if (v.isEmpty() || v.get(0) == null) return null;
        try { return om.readValue(v.get(0), new TypeReference<>() { }); } catch (Exception e) { return null; }
    }

    @SuppressWarnings("unchecked")
    public Map<String, Object> effective() {
        Map<String, Object> out = base();
        Map<String, Object> sv = saved();
        int ver = 0;
        String source = "pipeline.toml";
        if (sv != null) {
            ver = num(sv.get("version"), 0);
            source = "settings v" + ver;
            Map<String, Object> st = (Map<String, Object>) out.get("stages");
            Map<String, Object> ss = sv.get("stages") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
            for (String name : STAGES)
                if (ss.get(name) instanceof Map<?, ?> o) ((Map<String, Object>) st.get(name)).putAll(bindProvider((Map<String, Object>) o, "engine"));
            if (sv.get("hardening_rounds") != null) out.put("hardening_rounds", num(sv.get("hardening_rounds"), 3));
            if (sv.get("hardening_mode") != null) out.put("hardening_mode", String.valueOf(sv.get("hardening_mode")));
            if (sv.get("instruction_mode") != null && INSTRUCTION_MODES.contains(String.valueOf(sv.get("instruction_mode"))))
                out.put("instruction_mode", String.valueOf(sv.get("instruction_mode")));
            for (String name : EXTRA.keySet())
                if (sv.get(name) instanceof Map<?, ?> m) {
                    Map<String, Object> e = (Map<String, Object>) out.get(name);
                    Map<String, Object> layer = name.equals("health") ? bindProvider((Map<String, Object>) m, "model") : (Map<String, Object>) m;
                    for (var x : layer.entrySet()) if (e.containsKey(x.getKey())) e.put(x.getKey(), x.getValue());
                }
        }
        out.put("version", ver);
        out.put("source", source);
        out.put("allowed_engines", ENGINES);
        out.put("allowed_modes", MODES);
        out.put("allowed_instruction_modes", INSTRUCTION_MODES);
        out.put("betterrate_only", new TreeSet<>(BETTERRATE_ONLY));
        out.put("allowed_providers", PROVIDERS);
        out.put("gateway_engines", new TreeSet<>(GATEWAY_ENGINES));
        out.put("api_only", new TreeSet<>(API_ONLY));
        return out;
    }

    /** Validates a full or partial config and saves it as the next version (settings.changed key stages_config). */
    @SuppressWarnings("unchecked")
    public Map<String, Object> save(Map<String, Object> body) throws Exception {
        Map<String, Object> cur = effective();
        Map<String, Object> st = new LinkedHashMap<>();
        for (var e : ((Map<String, Object>) cur.get("stages")).entrySet()) st.put(e.getKey(), new LinkedHashMap<>((Map<String, Object>) e.getValue()));
        Object in = body.get("stages");
        if (in != null && !(in instanceof Map<?, ?>)) throw new Invalid("stages must be an object keyed by stage name");
        Map<String, Object> ins = in == null ? Map.of() : (Map<String, Object>) in;
        for (var e : ins.entrySet()) {
            if (!STAGES.contains(e.getKey())) throw new Invalid("unknown stage '" + e.getKey() + "' (allowed: " + STAGES + ")");
            if (!(e.getValue() instanceof Map<?, ?> m)) throw new Invalid("stages." + e.getKey() + " must be an object");
            for (Object k : m.keySet())
                if (!FIELDS.contains(String.valueOf(k)))
                    throw new Invalid("stages." + e.getKey() + ": unknown field '" + k + "'");
            ((Map<String, Object>) st.get(e.getKey())).putAll((Map<String, Object>) m);
        }
        for (String name : STAGES) validateStage(name, (Map<String, Object>) st.get(name));
        int rounds = body.containsKey("hardening_rounds") ? num(body.get("hardening_rounds"), -1) : num(cur.get("hardening_rounds"), 3);
        if (rounds < 1 || rounds > 5) throw new Invalid("hardening_rounds must be an integer from 1 to 5");
        String mode = String.valueOf(body.getOrDefault("hardening_mode", cur.get("hardening_mode")));
        if (!MODES.contains(mode)) throw new Invalid("hardening_mode must be one of " + MODES);
        String imode = String.valueOf(body.getOrDefault("instruction_mode", cur.get("instruction_mode")));
        if (!INSTRUCTION_MODES.contains(imode)) throw new Invalid("instruction_mode must be one of " + INSTRUCTION_MODES);
        int next = num(cur.get("version"), 0) + 1;
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("version", next); value.put("stages", st); value.put("hardening_rounds", rounds); value.put("hardening_mode", mode);
        value.put("instruction_mode", imode);
        for (String name : EXTRA.keySet()) {
            Map<String, Object> e = new LinkedHashMap<>((Map<String, Object>) cur.get(name));
            Object in2 = body.get(name);
            if (in2 != null && !(in2 instanceof Map<?, ?>)) throw new Invalid(name + " must be an object");
            if (in2 != null) {
                for (Object k : ((Map<?, ?>) in2).keySet())
                    if (!EXTRA.get(name).containsKey(String.valueOf(k))) throw new Invalid(name + ": unknown field '" + k + "'");
                e.putAll((Map<String, Object>) in2);
            }
            validateExtra(name, e);
            value.put(name, e);
        }
        bus.publish("settings.changed", null, null, Map.of("key", KEY, "value", om.writeValueAsString(value), "version", next));
        long until = System.currentTimeMillis() + 10_000;
        while (System.currentTimeMillis() < until) {
            Map<String, Object> sv = saved();
            if (sv != null && num(sv.get("version"), 0) >= next) break;
            Thread.sleep(100);
        }
        return effective();
    }

    public static void validateStage(String name, Map<String, Object> s) {
        String engine = String.valueOf(s.get("engine"));
        if (!ENGINES.contains(engine)) throw new Invalid("stages." + name + ".engine must be one of " + ENGINES);
        String prov = provider(s.get("provider"));
        if (!PROVIDERS.contains(prov)) throw new Invalid("stages." + name + ".provider must be one of " + PROVIDERS);
        boolean gw = GATEWAY.equals(prov);
        if (gw && !GATEWAY_ENGINES.contains(engine))
            throw new Invalid("stages." + name + ": provider gateway runs only the claude and api engines (GATEWAY_OPENAI_BASE_URL is not used)");
        if (API_ONLY.contains(name) && !Set.of("api", "none").contains(engine))
            throw new Invalid("stages." + name + ".engine must be api (one API call) or none (rules only)");
        String model = s.get("model") == null ? "" : String.valueOf(s.get("model")).trim();
        if (!engine.equals("none") && model.isEmpty()) throw new Invalid("stages." + name + ".model must be non-empty");
        if (gw && model.startsWith("gpt-")) throw new Invalid("stages." + name + ": the gateway runs claude-* models only, not " + model);
        Object fb = s.get("fallback");
        if (fb != null && !(fb instanceof List<?>)) throw new Invalid("stages." + name + ".fallback must be a list");
        List<?> fl = fb == null ? List.of() : (List<?>) fb;
        for (Object f : fl) {
            String[] em = String.valueOf(f).split(":", 2);
            String[] ep = em[0].split("@", 2);
            String fe = ep[0];
            String fp = ep.length > 1 ? provider(ep[1]) : "";
            if (!ENGINES.contains(fe) || fe.equals("none"))
                throw new Invalid("stages." + name + ".fallback entries must be engine, engine:model, engine@gateway or engine@gateway:model with engine in " + ENGINES);
            if (!PROVIDERS.contains(fp)) throw new Invalid("stages." + name + ".fallback entry '" + f + "': provider must be one of " + PROVIDERS);
            if (GATEWAY.equals(fp) && !GATEWAY_ENGINES.contains(fe))
                throw new Invalid("stages." + name + ".fallback entry '" + f + "': the gateway runs only the claude and api engines");
            if (BETTERRATE_ONLY.contains(name) && fe.equals("claude") && !GATEWAY.equals(fp))
                throw new Invalid("stages." + name + " never runs on the subscription: a claude fallback must be claude@gateway");
        }
        if (BETTERRATE_ONLY.contains(name) && !engine.equals("codex") && !(engine.equals("claude") && gw))
            throw new Invalid("stages." + name + " never runs on the subscription: engine codex (BetterRate), or claude with provider gateway");
        if (s.get("timeout_min") != null) {
            int t = num(s.get("timeout_min"), -1);
            if (t < 1 || t > 600) throw new Invalid("stages." + name + ".timeout_min must be 1 to 600");
        }
        Object eff = s.get("effort");
        if (eff != null && !Set.of("minimal", "low", "medium", "high", "xhigh").contains(String.valueOf(eff)))
            throw new Invalid("stages." + name + ".effort must be one of minimal, low, medium, high, xhigh (or omitted)");
    }

    private static int num(Object o, int d) {
        if (o == null) return d;
        if (o instanceof Number n) return n.intValue();
        try { return (int) Double.parseDouble(String.valueOf(o)); } catch (Exception e) { return d; }
    }
}
