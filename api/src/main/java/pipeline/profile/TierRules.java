package pipeline.profile;

import java.math.BigInteger;
import java.util.*;

/**
 * Tier rules held as data: the Java twin of worker/pipeline_worker/platforms/tiers.py, used by the shadow tier check.
 *
 * Same language, same answers: stage.field counts, integers, true/false, + and -, comparisons (chained as in Python),
 * and/or/not with Python's short-circuit values. A stage that never ran makes the rule list undecided, like
 * computeTier's null. Counts are read with the workflow's num(). Integer literals must be decimal.
 * worker/tests/fixtures/tier_expr_cases.json is written from the Python evaluator; both test suites check against it.
 */
public final class TierRules {
    public static final List<String> FIELDS = List.of("attempts", "passes", "fails", "unscored", "blocked", "cancelled",
            "errors_replaced", "errors");
    private static final Map<String, Long> CONSTANTS = Map.of("true", 1L, "false", 0L, "True", 1L, "False", 0L);
    private static final Set<String> KEYWORDS = Set.of("and", "or", "not", "as", "assert", "async", "await", "break", "class",
            "continue", "def", "del", "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is",
            "lambda", "nonlocal", "pass", "raise", "return", "try", "while", "with", "yield", "None");
    private static final Set<String> COMPARISONS = Set.of("<", "<=", ">", ">=", "==", "!=");

    public static class RuleError extends IllegalArgumentException {
        public RuleError(String message) { super(message); }
    }

    static final class MissingStage extends RuntimeException {
        final String stage;

        MissingStage(String stage) {
            super(stage, null, false, false);
            this.stage = stage;
        }
    }

    @FunctionalInterface
    public interface Expr {
        long eval(Map<String, Object> ladder);
    }

    public record Compiled(Expr expr, Set<String> stages) { }

    /** tier null = undecided; rule = the index of the rule that decided (or stopped); missingStage = the stage that never ran. */
    public record Decision(String tier, Integer rule, String missingStage) { }

    private record Rule(String when, String tier, List<String> requires, Expr fn) { }

    private final List<Rule> rules = new ArrayList<>();
    private final List<String> tiers;

    @SuppressWarnings("unchecked")
    public TierRules(List<?> rules, List<String> tiers, Collection<String> stages) {
        this.tiers = List.copyOf(tiers);
        Set<String> stageSet = stages == null ? null : new HashSet<>(stages);
        if (rules == null || rules.isEmpty()) throw new RuleError("no rules");
        for (int i = 0; i < rules.size(); i++) {
            Object o = rules.get(i);
            if (!(o instanceof Map<?, ?> m) || !Set.of("when", "tier", "requires").containsAll(m.keySet())
                    || !m.containsKey("when") || !m.containsKey("tier"))
                throw new RuleError("rule " + i + ": needs exactly when, tier and optionally requires, got " + o);
            Map<String, Object> r = (Map<String, Object>) m;
            if (!(r.get("tier") instanceof String tier) || !tiers.contains(tier))
                throw new RuleError("rule " + i + ": tier " + r.get("tier") + " is not one of " + tiers);
            List<String> req = new ArrayList<>();
            if (r.get("requires") instanceof List<?> l) for (Object s : l) req.add(String.valueOf(s));
            else if (r.get("requires") != null) throw new RuleError("rule " + i + ": requires must be a list of stages");
            if (stageSet != null && !stageSet.containsAll(req)) throw new RuleError("rule " + i + ": requires undeclared stages " + req);
            if (!(r.get("when") instanceof String when)) throw new RuleError("rule " + i + ": when must be a string");
            this.rules.add(new Rule(when, tier, List.copyOf(req), compile(when, stageSet).expr()));
        }
    }

    public List<String> tiers() {
        return tiers;
    }

    public int size() {
        return rules.size();
    }

    public Decision explain(Map<String, Object> ladder) {
        for (int i = 0; i < rules.size(); i++) {
            Rule r = rules.get(i);
            for (String s : r.requires()) if (!(ladder.get(s) instanceof Map<?, ?>)) return new Decision(null, i, s);
            try {
                if (r.fn().eval(ladder) != 0) return new Decision(r.tier(), i, null);
            } catch (MissingStage m) {
                return new Decision(null, i, m.stage);
            }
        }
        return new Decision(null, null, null);
    }

    public String decide(Map<String, Object> ladder) {
        return explain(ladder).tier();
    }

    /** The workflow's num(): Number.intValue(), else (int) Double.parseDouble(text), else 0. */
    static int num(Object o) {
        if (o == null) return 0;
        if (o instanceof Number n) return n.intValue();
        try { return (int) Double.parseDouble(String.valueOf(o)); } catch (Exception e) { return 0; }
    }

    /** Compiles one expression; stages, when given, are the stage names it may use. Throws RuleError on anything else. */
    public static Compiled compile(String text, Collection<String> stages) {
        if (text == null || text.isBlank()) throw new RuleError("empty expression");
        Parser p = new Parser(lex(text.strip(), text), text);
        Expr e = p.parse();
        if (stages != null && !stages.containsAll(p.refs)) {
            Set<String> unknown = new TreeSet<>(p.refs);
            unknown.removeAll(stages);
            throw new RuleError("'" + text + "' names stages that are not declared before it: " + unknown);
        }
        return new Compiled(e, Collections.unmodifiableSet(p.refs));
    }

    private record Tok(String kind, String text) { }

    private static List<Tok> lex(String s, String src) {
        List<Tok> out = new ArrayList<>();
        int i = 0, n = s.length();
        while (i < n) {
            char c = s.charAt(i);
            if (Character.isWhitespace(c)) { i++; continue; }
            if (Character.isLetterOrDigit(c) || c == '_') {
                int j = i;
                while (j < n && (Character.isLetterOrDigit(s.charAt(j)) || s.charAt(j) == '_')) j++;
                String w = s.substring(i, j);
                if (Character.isDigit(c)) {
                    if (!w.matches("[0-9](_?[0-9])*") || (w.length() > 1 && w.charAt(0) == '0' && !w.replace("_", "").matches("0+")))
                        throw new RuleError("'" + src + "': only decimal integer constants are allowed (" + w + ")");
                    out.add(new Tok("NUM", w.replace("_", "")));
                } else {
                    out.add(new Tok("NAME", w));
                }
                i = j;
                continue;
            }
            String two = i + 1 < n ? s.substring(i, i + 2) : "";
            if (COMPARISONS.contains(two)) { out.add(new Tok("OP", two)); i += 2; continue; }
            if ("<>+-().".indexOf(c) >= 0) { out.add(new Tok("OP", String.valueOf(c))); i++; continue; }
            throw new RuleError("'" + src + "': '" + c + "' is not allowed");
        }
        out.add(new Tok("END", ""));
        return out;
    }

    /** or > and > not > comparisons > + - > unary minus > atoms, as in Python. */
    private static final class Parser {
        final List<Tok> t;
        final String src;
        final Set<String> refs = new TreeSet<>();
        int i = 0;

        Parser(List<Tok> t, String src) {
            this.t = t;
            this.src = src;
        }

        RuleError err(String why) {
            return new RuleError("'" + src + "': " + why);
        }

        Tok peek() { return t.get(i); }

        boolean op(String s) { return peek().kind().equals("OP") && peek().text().equals(s); }

        boolean word(String w) { return peek().kind().equals("NAME") && peek().text().equals(w); }

        Expr parse() {
            Expr e = or();
            if (!peek().kind().equals("END")) throw err("unexpected '" + peek().text() + "'");
            return e;
        }

        Expr or() {
            List<Expr> parts = new ArrayList<>(List.of(and()));
            while (word("or")) { i++; parts.add(and()); }
            if (parts.size() == 1) return parts.get(0);
            return lad -> {
                long r = 0;
                for (Expr p : parts) { r = p.eval(lad); if (r != 0) return r; }
                return r;
            };
        }

        Expr and() {
            List<Expr> parts = new ArrayList<>(List.of(not()));
            while (word("and")) { i++; parts.add(not()); }
            if (parts.size() == 1) return parts.get(0);
            return lad -> {
                long r = 1;
                for (Expr p : parts) { r = p.eval(lad); if (r == 0) return r; }
                return r;
            };
        }

        Expr not() {
            if (word("not")) {
                i++;
                Expr inner = not();
                return lad -> inner.eval(lad) == 0 ? 1 : 0;
            }
            return comparison();
        }

        Expr comparison() {
            Expr left = arith();
            List<String> ops = new ArrayList<>();
            List<Expr> rights = new ArrayList<>();
            while (peek().kind().equals("OP") && COMPARISONS.contains(peek().text())) {
                ops.add(peek().text());
                i++;
                rights.add(arith());
            }
            if (word("in") || word("is") || word("not")) throw err("comparison " + peek().text() + " is not allowed");
            if (ops.isEmpty()) return left;
            return lad -> {
                long a = left.eval(lad);
                for (int k = 0; k < ops.size(); k++) {
                    long b = rights.get(k).eval(lad);
                    boolean ok = switch (ops.get(k)) {
                        case "<" -> a < b;
                        case "<=" -> a <= b;
                        case ">" -> a > b;
                        case ">=" -> a >= b;
                        case "==" -> a == b;
                        default -> a != b;
                    };
                    if (!ok) return 0;
                    a = b;
                }
                return 1;
            };
        }

        Expr arith() {
            Expr e = unary();
            while (op("+") || op("-")) {
                boolean plus = op("+");
                i++;
                Expr l = e, r = unary();
                e = plus ? lad -> l.eval(lad) + r.eval(lad) : lad -> l.eval(lad) - r.eval(lad);
            }
            return e;
        }

        Expr unary() {
            if (op("-")) {
                i++;
                Expr inner = unary();
                return lad -> -inner.eval(lad);
            }
            if (op("+")) throw err("operator UAdd is not allowed");
            return atom();
        }

        @SuppressWarnings("unchecked")
        Expr atom() {
            Tok k = peek();
            if (k.kind().equals("NUM")) {
                i++;
                BigInteger b = new BigInteger(k.text());
                if (b.bitLength() > 62) throw err("constant " + k.text() + " is too large");
                long v = b.longValue();
                return lad -> v;
            }
            if (op("(")) {
                i++;
                Expr e = or();
                if (!op(")")) throw err("missing ')'");
                i++;
                return e;
            }
            if (k.kind().equals("NAME")) {
                if (KEYWORDS.contains(k.text())) throw err("'" + k.text() + "' is not allowed here");
                i++;
                if (op(".")) {
                    if (CONSTANTS.containsKey(k.text())) throw err("only <stage>.<field> is allowed");
                    i++;
                    Tok f = peek();
                    if (!f.kind().equals("NAME")) throw err("only <stage>.<field> is allowed");
                    i++;
                    if (!FIELDS.contains(f.text())) throw err("unknown field '" + f.text() + "' (one of " + String.join(", ", FIELDS) + ")");
                    if (op(".") || op("(")) throw err("only <stage>.<field> is allowed");
                    String stage = k.text(), field = f.text();
                    refs.add(stage);
                    return lad -> {
                        if (!(lad.get(stage) instanceof Map<?, ?> s)) throw new MissingStage(stage);
                        return num(((Map<String, Object>) s).get(field));
                    };
                }
                if (CONSTANTS.containsKey(k.text())) {
                    long v = CONSTANTS.get(k.text());
                    return lad -> v;
                }
                throw err("bare name '" + k.text() + "'; use <stage>.<field>");
            }
            throw err(k.kind().equals("END") ? "the expression ends too early" : "unexpected '" + k.text() + "'");
        }
    }
}
