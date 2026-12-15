"""The profile's tier rules against computeTier: on every stored ladder, and on every count combination."""
import importlib.util
import itertools
import json
import os
from pathlib import Path

import pytest

from pipeline_worker.platforms import RuleError, TierRules, compile_expr, load_profile
from pipeline_worker.platforms.tiers import num

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).parent / "fixtures" / "stored_ladders.json"


def _tier_replay():
    spec = importlib.util.spec_from_file_location("tier_replay", ROOT / "bin" / "tier_replay.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


replay = _tier_replay()
REALM = load_profile("realm-terminalcraft")


def check_rows(rows):
    decided = 0
    for r in rows:
        port = replay.compute_tier(r["ladder"])
        assert REALM.decide(r["ladder"]) == port, (r["source"], r["id"], r["ladder"])
        if port is not None:
            decided += 1
            assert port == r["recorded"], (r["source"], r["id"])
    return decided


def test_rules_give_the_recorded_tier_on_every_stored_ladder():
    # exported by: bin/tier_replay.py --export worker/tests/fixtures/stored_ladders.json (the Step 0 replay;
    # its port of computeTier was checked against the Java class on every row with --java)
    rows = json.loads(FIXTURE.read_text())
    assert len(rows) >= 300
    assert check_rows(rows) == sum(1 for r in rows if replay.compute_tier(r["ladder"]) is not None)


@pytest.mark.skipif(not os.environ.get("PIPELINE_LIVE_DB"), reason="set PIPELINE_LIVE_DB=1 to read today's ladders from Postgres")
def test_rules_give_the_recorded_tier_on_the_live_ladders():
    rows = replay.load_ladders()
    assert rows and check_rows(rows) > 0


def test_rules_match_compute_tier_on_every_count_combination():
    stage = lambda passes, blocked=0: {"passes": passes, "blocked": blocked}
    n = 0
    for L, H, HB in itertools.product(range(5), range(5), range(5)):
        for S in [None, *range(9)]:
            for O, OB in [(None, 0), *itertools.product(range(5), range(5))]:
                lad = {"luna": stage(L), "haiku": stage(H, HB)}
                if S is not None:
                    lad["sol"] = stage(S)
                if O is not None:
                    lad["opus"] = stage(O, OB)
                assert REALM.decide(lad) == replay.compute_tier(lad), lad
                n += 1
    for missing in ({}, {"luna": stage(0)}, {"haiku": stage(0, 3)}, {"sol": stage(1), "opus": stage(1)}):
        assert REALM.decide(missing) is None and replay.compute_tier(missing) is None
    assert n > 30000


def test_run_if_says_which_stages_ran():
    rows = [r for r in json.loads(FIXTURE.read_text())
            if replay.compute_tier(r["ladder"]) is not None and "reruns" not in r["ladder"]]
    for r in rows:
        lad = r["ladder"]
        for name in ("sol", "opus"):
            before = {k: v for k, v in lad.items() if k in ("luna", "haiku", "sol")[: 2 if name == "sol" else 3]}
            if name == "opus" and "sol" not in lad:
                continue
            assert REALM.should_run(name, before) == (name in lad), (r["id"], name, lad)


def test_run_if_on_a_stage_that_never_ran_is_false():
    # as in the workflow: once Sol is skipped, Opus (run_if "sol.passes <= 4") is skipped too
    too_easy = {"luna": {"passes": 4}, "haiku": {"passes": 4}}
    assert REALM.should_run("sol", too_easy) is False
    assert REALM.should_run("opus", too_easy) is False
    assert REALM.should_run("opus", {**too_easy, "sol": {"passes": 4}}) is True
    assert REALM.should_run("luna", {}) is True


def test_missing_stage_leaves_the_tier_undecided():
    d = REALM.tier_rules.explain({"luna": {"passes": 0}, "haiku": {"passes": 1}})
    assert d.tier is None and d.missing_stage == "sol"


@pytest.mark.parametrize("bad", [
    "__import__('os').system('id')", "luna.passes.__class__", "luna['passes']", "(lambda: 1)()",
    "1 if true else 0", "[1, 2]", "'a' == 'a'", "luna.secret > 1", "x > 1", "luna.passes * 2", "1.5 > 1",
    "luna.passes ** 2", "true.passes > 0", "", "luna.passes >", "open('x')",
])
def test_unsafe_or_unknown_expressions_are_refused(bad):
    with pytest.raises(RuleError):
        compile_expr(bad)


def test_rules_only_name_declared_stages():
    with pytest.raises(RuleError):
        TierRules([{"when": "gpt.passes > 0", "tier": "A"}], ["A"], ["luna"])
    with pytest.raises(RuleError):
        TierRules([{"when": "true", "tier": "B"}], ["A"])
    with pytest.raises(RuleError):
        TierRules([], ["A"])


def test_num_matches_the_java_coercion():
    for v in [None, 0, 3, -2, True, False, 2.7, -2.7, "3", "3.9", " 4 ", "x", "", float("nan"), float("inf"), 10**12, [], {}]:
        assert num(v) == replay.num(v), v
