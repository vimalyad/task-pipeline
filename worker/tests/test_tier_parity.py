"""fixtures/tier_expr_cases.json: what the Python tier evaluator and profile hash answer, for the Java port
(api/src/main/java/pipeline/profile) to match in TierRulesParityTest.

After changing the evaluator, the cases or the Realm profile's rules, rewrite the fixture:
    cd worker && uv run python tests/test_tier_parity.py
Counts in the ladders are values on which Python's num() and the workflow's Java num() agree.
"""
import json
import sys
import tempfile
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "tier_expr_cases.json"

EXPRS = [
    "true", "false", "True", "False", "0", "7", "00", "1_000 > 999",
    "luna.passes", "luna.passes + haiku.passes", "luna.passes - haiku.passes - 1", "-luna.passes", "- -luna.passes",
    "-(luna.passes - 3)", "luna . passes", "(((sol.passes)))", "true + true", "True - 3",
    "luna.passes <= 3", "luna.passes < haiku.passes < sol.passes", "0 <= luna.passes <= 3 < sol.passes",
    "luna.passes == haiku.passes != sol.passes", "luna.passes < 2 == true", "1 < 2 < 3", "3 > 2 > 1 == 1", "2 == 2 == 2",
    "1 != 1 < gone.passes", "1 == 1 < gone.passes",
    "luna.passes > 3 and sol.passes > 0", "luna.passes and sol.passes", "luna.passes or sol.passes",
    "luna.passes or haiku.passes or opus.passes", "not luna.passes", "not not haiku.blocked", "not luna.passes == 0",
    "(not luna.passes) + 1", "luna.passes and not sol.passes", "true and opus.passes > 2", "false and opus.passes > 2",
    "false or opus.passes", "true or opus.passes", "gone.passes or true", "true or gone.passes", "false and gone.passes",
    "luna.passes > 9 and opus.passes", "luna.passes >= 0 or opus.passes", "luna.passes and haiku.passes or sol.passes",
    "luna.passes or haiku.passes and sol.passes", "not luna.passes or not haiku.passes",
    "luna.passes + haiku.passes + sol.passes + opus.passes == 0", "haiku.blocked >= 2", "sol.fails - sol.passes > luna.attempts",
    "luna.unscored + luna.cancelled + luna.errors_replaced + luna.errors",
    "frontier.passes >= 1 and frontier.passes <= 2 and no_media.passes == 0",
]

REFUSED = [
    "__import__('os').system('id')", "luna.passes.__class__", "luna['passes']", "(lambda: 1)()", "1 if true else 0",
    "[1, 2]", "'a' == 'a'", "luna.secret > 1", "x > 1", "luna.passes * 2", "1.5 > 1", "luna.passes ** 2",
    "true.passes > 0", "True.passes > 0", "", "   ", "luna.passes >", "open('x')", "+luna.passes", "~luna.passes",
    "luna.passes / 2", "luna.passes // 2", "luna.passes % 2", "luna.passes & 1", "luna.passes | 1", "luna.passes << 1",
    "luna.passes in [1]", "luna.passes is 1", "luna.passes not in (1, 2)", "None", "None == 1", "luna.passes = 1",
    "01 > 0", "1e3 > 0", "luna.passes, 1", "{}", "luna[0]", "lambda: 1", "if.passes > 0", "luna.passes.passes",
    "luna.passes()", "(luna.passes", "luna.passes)", "not", "luna.passes and", "-", "luna.", ".passes",
]

LADDERS = [
    {},
    {"luna": {"passes": 0}, "haiku": {"passes": 0}},
    {"luna": {"passes": 3, "attempts": 4}, "haiku": {"passes": 2, "blocked": 1}, "sol": {"passes": 5}, "opus": {"passes": 1}},
    {"luna": {"passes": 4}, "haiku": {"passes": 4, "blocked": 2}, "sol": {"passes": 8}, "opus": {"passes": 4, "blocked": 3}},
    {"luna": {"passes": "3"}, "haiku": {"passes": "3.9"}, "sol": {"passes": " 4 "}, "opus": {"passes": "x"}},
    {"luna": {"passes": 2.7}, "haiku": {"passes": -2.7}, "sol": {"passes": True}, "opus": {"passes": None}},
    {"luna": {"passes": 1}, "haiku": {}, "sol": 5, "opus": [1]},
    {"luna": {"passes": 0, "fails": 4, "unscored": 1, "cancelled": 2, "errors_replaced": 3, "errors": 4},
     "haiku": {"passes": 1}, "sol": {"passes": 0, "fails": 8}},
    {"haiku": {"passes": 1, "blocked": 0}, "opus": {"passes": 2}},
    {"luna": {"passes": 1}, "haiku": {"passes": 1}, "sol": {"passes": 4}, "tier": "HARD", "jobs": ["x"]},
    {"frontier": {"passes": 1, "attempts": 4}, "no_media": {"passes": 0}, "cheap": {"passes": 3}},
    {"luna": {"passes": False}, "haiku": {"passes": "1e1"}, "sol": {"passes": "-3"}, "opus": {"passes": 0}},
    {"luna": {"passes": 3}, "haiku": {"passes": 3}, "sol": {"passes": 6}, "opus": {"passes": 3, "blocked": 1}},
    {"luna": {"passes": 0}, "haiku": {"passes": 0}, "sol": {"passes": 0}, "opus": {"passes": 0}},
    {"luna": {"passes": 1}, "haiku": {"passes": 0}, "sol": {"passes": 2}, "opus": {"passes": 2}},
    {"luna": {"passes": 2}, "haiku": {"passes": 3}, "sol": {"passes": 7}},
]

HASH_CASES = [
    {},
    {"profile.toml": "a = 1\n"},
    {"a/b": "1", "a-b/x": "2", "a.b": "3", "A": "4", "b/c/d.txt": "5", "ü.txt": "6", "ab": "7",
     ".hidden": "h", "sub/.dot/x": "d", "__pycache__/m.pyc": "c", "z/__pycache__/n": "n", "z/keep": "k"},
]


def _num_ok(v):
    """True for counts on which Python's num() and Java's agree (no exotic strings, no int overflow)."""
    return v is None or isinstance(v, (bool, float)) or (isinstance(v, int) and abs(v) < 2**31) or \
        (isinstance(v, str) and v.strip().lstrip("-").replace(".", "", 1).replace("e", "", 1).isdigit()) or v == "x"


def realm_exprs():
    from pipeline_worker.platforms import load_profile
    p = load_profile("realm-terminalcraft")
    return list(dict.fromkeys([r.when for r in p.tier_rules.rules] + [s.run_if for s in p.stages if s.run_if]))


def build():
    from pipeline_worker.platforms import RuleError, compile_expr, load_profile
    from pipeline_worker.platforms.profile import profile_hash
    from pipeline_worker.platforms.tiers import MissingStage

    for lad in LADDERS:
        for s in lad.values():
            if isinstance(s, dict):
                assert all(_num_ok(v) for v in s.values()), s
    exprs = []
    for e in list(dict.fromkeys(EXPRS + realm_exprs())):
        fn, refs = compile_expr(e)
        results = []
        for lad in LADDERS:
            try:
                results.append({"value": int(fn(lad))})
            except MissingStage as m:
                results.append({"missing": m.stage})
        exprs.append({"expr": e, "stages": sorted(refs), "results": results})
    for e in REFUSED:
        try:
            compile_expr(e)
        except RuleError:
            continue
        raise AssertionError(f"the Python evaluator accepts {e!r}")
    hashes = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, files in enumerate(HASH_CASES):
            d = Path(tmp) / f"case{i}"
            d.mkdir()
            for rel, text in files.items():
                (d / rel).parent.mkdir(parents=True, exist_ok=True)
                (d / rel).write_text(text)
            hashes.append({"files": files, "sha256": profile_hash(d)})
    realm = load_profile("realm-terminalcraft")
    decisions = [{"tier": d.tier, "rule": d.rule, "missing_stage": d.missing_stage}
                 for d in (realm.tier_rules.explain(lad) for lad in LADDERS)]
    return {"ladders": LADDERS, "exprs": exprs, "refused": REFUSED, "hashes": hashes, "realm_decisions": decisions}


def test_fixture_is_what_the_python_evaluator_answers():
    assert json.loads(FIXTURE.read_text()) == build()


def test_the_fixture_covers_every_operator_and_outcome():
    data = build()
    kinds = {k for e in data["exprs"] for r in e["results"] for k in r}
    assert kinds == {"value", "missing"}
    assert {r["tier"] for r in data["realm_decisions"]} >= {None, "NONE_TOO_EASY", "NONE_BLOCKED", "NONE_ZERO_PASS",
                                                                 "EASY", "MEDIUM", "HARD"}
    assert len(data["refused"]) >= 40 and len(data["exprs"]) >= 60


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    FIXTURE.write_text(json.dumps(build(), indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {FIXTURE}")
