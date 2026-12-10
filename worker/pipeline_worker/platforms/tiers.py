"""Tier rules as data: a small expression language over stage counts, compiled without eval().

An expression may use only:
  stage.field            a count of a stage that ran (fields below); a stage that never ran makes the rule undecided
  integers, true/false
  + -  < <= > >= == !=   and or not   ( )
Rules are tried top to bottom and the first whose `when` holds gives the tier, like the early returns of
TaskFamilyWorkflowImpl.computeTier. A rule may list `requires`: stages that must have run before it is even read.
"""
from __future__ import annotations

import ast
import math
import operator
from dataclasses import dataclass, field
from typing import Callable, Iterable

FIELDS = ("attempts", "passes", "fails", "unscored", "blocked", "cancelled", "errors_replaced", "errors")
INT_MAX, INT_MIN = 2**31 - 1, -(2**31)
_CONST_NAMES = {"true": True, "false": False, "True": True, "False": False}
_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.Eq: operator.eq, ast.NotEq: operator.ne}
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub}

Expr = Callable[[dict], object]


class RuleError(ValueError):
    pass


class MissingStage(Exception):
    def __init__(self, stage: str):
        super().__init__(stage)
        self.stage = stage


def num(o) -> int:
    """The Java side's num(): Number.intValue(), else (int) Double.parseDouble(text), else 0."""
    if o is None or isinstance(o, bool):
        return 0
    if isinstance(o, int):
        return o
    try:
        d = float(o)
    except (TypeError, ValueError):
        return 0
    if math.isnan(d):
        return 0
    if math.isinf(d):
        return INT_MAX if d > 0 else INT_MIN
    return max(INT_MIN, min(INT_MAX, int(d)))


def compile_expr(text: str, stages: Iterable[str] | None = None) -> tuple[Expr, frozenset[str]]:
    """Compiles one expression; returns the callable and the stages it names. Raises RuleError on anything else."""
    if not isinstance(text, str) or not text.strip():
        raise RuleError("empty expression")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as e:
        raise RuleError(f"{text!r}: {e.msg}") from None
    refs: set[str] = set()
    fn = _compile(tree.body, text, refs)
    if stages is not None:
        unknown = refs - set(stages)
        if unknown:
            raise RuleError(f"{text!r} names stages that are not declared before it: {sorted(unknown)}")
    return fn, frozenset(refs)


def _compile(node: ast.AST, text: str, refs: set[str]) -> Expr:
    if isinstance(node, ast.BoolOp):
        parts = [_compile(v, text, refs) for v in node.values]
        if isinstance(node.op, ast.And):
            def f_and(lad, parts=parts):
                r = True
                for p in parts:
                    r = p(lad)
                    if not r:
                        return r
                return r
            return f_and

        def f_or(lad, parts=parts):
            r = False
            for p in parts:
                r = p(lad)
                if r:
                    return r
            return r
        return f_or
    if isinstance(node, ast.UnaryOp):
        inner = _compile(node.operand, text, refs)
        if isinstance(node.op, ast.Not):
            return lambda lad: not inner(lad)
        if isinstance(node.op, ast.USub):
            return lambda lad: -inner(lad)
        raise RuleError(f"{text!r}: operator {type(node.op).__name__} is not allowed")
    if isinstance(node, ast.Compare):
        left = _compile(node.left, text, refs)
        ops = []
        for op, comp in zip(node.ops, node.comparators):
            if type(op) not in _CMP:
                raise RuleError(f"{text!r}: comparison {type(op).__name__} is not allowed")
            ops.append((_CMP[type(op)], _compile(comp, text, refs)))

        def f_cmp(lad, left=left, ops=ops):
            a = left(lad)
            for cmp, right in ops:
                b = right(lad)
                if not cmp(a, b):
                    return False
                a = b
            return True
        return f_cmp
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BIN:
            raise RuleError(f"{text!r}: operator {type(node.op).__name__} is not allowed")
        a, b, op = _compile(node.left, text, refs), _compile(node.right, text, refs), _BIN[type(node.op)]
        return lambda lad: op(a(lad), b(lad))
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or isinstance(node.value, int):
            v = node.value
            return lambda lad: v
        raise RuleError(f"{text!r}: only integer and true/false constants are allowed")
    if isinstance(node, ast.Name):
        if node.id in _CONST_NAMES:
            v = _CONST_NAMES[node.id]
            return lambda lad: v
        raise RuleError(f"{text!r}: bare name {node.id!r}; use <stage>.<field>")
    if isinstance(node, ast.Attribute):
        if not isinstance(node.value, ast.Name) or node.value.id in _CONST_NAMES:
            raise RuleError(f"{text!r}: only <stage>.<field> is allowed")
        stage, fld = node.value.id, node.attr
        if fld not in FIELDS:
            raise RuleError(f"{text!r}: unknown field {fld!r} (one of {', '.join(FIELDS)})")
        refs.add(stage)

        def f_get(lad, stage=stage, fld=fld):
            s = lad.get(stage)
            if not isinstance(s, dict):
                raise MissingStage(stage)
            return num(s.get(fld))
        return f_get
    raise RuleError(f"{text!r}: {type(node).__name__} is not allowed")


@dataclass(frozen=True)
class Rule:
    when: str
    tier: str
    requires: tuple[str, ...] = ()
    fn: Expr = field(compare=False, repr=False, default=None)


@dataclass(frozen=True)
class Decision:
    tier: str | None
    rule: int | None = None           # index of the rule that decided
    missing_stage: str | None = None  # set when undecided because a stage never ran


class TierRules:
    """An ordered decision list. decide() returns the tier, or None when the stages the rules need are missing."""

    def __init__(self, rules: list[dict], tiers: Iterable[str], stages: Iterable[str] | None = None):
        tiers = list(tiers)
        stage_set = None if stages is None else set(stages)
        if not rules:
            raise RuleError("no rules")
        compiled = []
        for i, r in enumerate(rules):
            if not isinstance(r, dict) or set(r) - {"when", "tier", "requires"} or "when" not in r or "tier" not in r:
                raise RuleError(f"rule {i}: needs exactly when, tier and optionally requires, got {r!r}")
            if r["tier"] not in tiers:
                raise RuleError(f"rule {i}: tier {r['tier']!r} is not one of {tiers}")
            req = tuple(r.get("requires") or ())
            if stage_set is not None and set(req) - stage_set:
                raise RuleError(f"rule {i}: requires undeclared stages {sorted(set(req) - stage_set)}")
            fn, _ = compile_expr(r["when"], stage_set)
            compiled.append(Rule(r["when"], r["tier"], req, fn))
        self.rules: tuple[Rule, ...] = tuple(compiled)
        self.tiers = tuple(tiers)

    def explain(self, ladder: dict) -> Decision:
        for i, r in enumerate(self.rules):
            for s in r.requires:
                if not isinstance(ladder.get(s), dict):
                    return Decision(None, i, s)
            try:
                if r.fn(ladder):
                    return Decision(r.tier, i)
            except MissingStage as m:
                return Decision(None, i, m.stage)
        return Decision(None)

    def decide(self, ladder: dict) -> str | None:
        return self.explain(ladder).tier
