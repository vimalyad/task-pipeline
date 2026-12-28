"""Read-only helpers. All writes go through events (single writer: the API's Kafka consumer).

G61 budget: billed work reserves an estimate before it starts (budget.reserved) and settles it after (budget.settled).
The budget check counts billed spend + open reservations + the new estimate, and fails CLOSED when the database
cannot be read (blocked, with the reason).
"""
import threading
import uuid

import psycopg

from .config import pg_dsn, settings

_local = {}          # reservation id -> (family_id, usd): reserved here, maybe not yet projected
_lock = threading.Lock()


class BudgetDbError(Exception):
    pass


def _q(sql, *args):
    with psycopg.connect(pg_dsn(), connect_timeout=10) as c:
        return c.execute(sql, args).fetchall()


def billed_spend() -> float:
    return float(_q("select coalesce(sum(usd),0) from costs where billed")[0][0])


def family_spend(family_id: str) -> float:
    return float(_q("select coalesce(sum(usd),0) from costs where billed and family_id=%s", family_id)[0][0])


def _open_reservations() -> list[tuple[str, str | None, float]]:
    rows = _q("select id, family_id, usd from budget_reservations where not settled and ts > now() - interval '2 days'")
    seen = {r[0] for r in rows}
    out = [(r[0], r[1], float(r[2] or 0)) for r in rows]
    with _lock:
        for rid, (fid, usd) in _local.items():
            if rid not in seen:
                out.append((rid, fid, usd))
    return out


def estimate(kind: str, n: int = 1) -> float:
    e = settings().get("budget", {}).get("estimates", {})
    dflt = {"agent_codex": 8.0, "qc": 1.5, "eval_luna_trial": 0.3, "eval_sol_trial": 0.6, "analyzer_run": 0.05}
    return float(e.get(kind, dflt.get(kind, 1.0))) * max(1, n)


def budget_state(family_id: str | None = None, est_usd: float = 0.0, ctx: dict | None = None) -> dict:
    s = settings().get("budget", {})
    cap = float(s.get("cap_usd", 500))
    pause_at = cap * float(s.get("pause_fraction", 0.95))
    fam_cap = float(s.get("family_cap_usd", 60))
    from .config import dryrun_cfg
    dr = dryrun_cfg(family_id, ctx)
    if dr and (dr.get("script") or {}).get("family_cap_usd") is not None:
        fam_cap = float(dr["script"]["family_cap_usd"])   # dry-run budget drill only
    try:
        spent = billed_spend()
        fam = family_spend(family_id) if family_id else 0.0
        res = _open_reservations()
    except Exception as e:
        return {"cap": cap, "pause_at": pause_at, "spent": None, "family_spent": None, "family_cap": fam_cap, "reserved": None,
                "blocked": True, "reason": f"budget database unavailable, failing closed: {type(e).__name__}"}
    reserved = sum(u for _, _, u in res)
    fam_reserved = sum(u for _, f, u in res if f == family_id) if family_id else 0.0
    reason = None
    if spent + reserved + est_usd >= pause_at:
        reason = f"global spend ${spent:.2f} + reserved ${reserved:.2f} + estimate ${est_usd:.2f} reaches the pause level ${pause_at:.2f}"
    elif family_id is not None and fam + fam_reserved + est_usd >= fam_cap:
        reason = f"family spend ${fam:.2f} + reserved ${fam_reserved:.2f} + estimate ${est_usd:.2f} reaches the family cap ${fam_cap:.2f}"
    return {"cap": cap, "pause_at": pause_at, "spent": spent, "family_spent": fam, "family_cap": fam_cap, "reserved": reserved,
            "blocked": reason is not None, "reason": reason}


def reserve(family_id: str | None, kind: str, usd: float, ctx: dict | None = None) -> str:
    """Pre-authorises billed work. Raises ApplicationError(BudgetExceeded) when it would cross a cap (or the DB is down)."""
    from temporalio.exceptions import ApplicationError
    from .events import emit
    st = budget_state(family_id, usd, ctx)
    if st["blocked"]:
        raise ApplicationError(f"BetterRate budget: {st['reason']}", type="BudgetExceeded", non_retryable=True)
    rid = str(uuid.uuid4())
    with _lock:
        _local[rid] = (family_id, float(usd))
    emit("budget.reserved", family_id, None, reservation_id=rid, kind=kind, usd=round(float(usd), 4))
    return rid


def settle(rid: str | None, actual_usd: float, family_id: str | None = None, kind: str | None = None):
    if not rid:
        return
    from .events import emit
    emit("budget.settled", family_id, None, reservation_id=rid, kind=kind, actual_usd=round(float(actual_usd or 0), 6))
    with _lock:
        _local.pop(rid, None)


def findings_for(family_id: str, version: int | None = None, limit: int = 60):
    try:
        if version is None:
            rows = _q("select version, category, summary from findings where family_id=%s order by ts desc limit %s", family_id, limit)
        else:
            rows = _q("select version, category, summary from findings where family_id=%s and version=%s order by ts desc limit %s",
                      family_id, version, limit)
        return [{"version": r[0], "category": r[1], "summary": r[2]} for r in rows]
    except Exception:
        return []


def feedback_for(family_id: str):
    try:
        rows = _q("select ts, text from feedback where family_id=%s order by ts", family_id)
        # a "pause: ..." note only says why the family was held; passed on after a resume, agents took it as an order to do nothing
        return [{"ts": str(r[0]), "text": r[1]} for r in rows if not str(r[1] or "").startswith("pause: ")]
    except Exception:
        return []


def family_row(family_id: str) -> dict | None:
    try:
        r = _q("select status, best_version, author::text, dryrun from families where id=%s", family_id)
        if not r:
            return None
        import json
        return {"status": r[0][0], "best_version": r[0][1], "author": json.loads(r[0][2] or "{}"), "dryrun": r[0][3]}
    except Exception:
        return None


def instruction_row(family_id: str, version: int) -> dict | None:
    try:
        r = _q("select status, text, sha256, path from instructions where family_id=%s and version=%s", family_id, version)
        return None if not r else {"status": r[0][0], "text": r[0][1], "sha256": r[0][2], "path": r[0][3]}
    except Exception:
        return None
