"""Every state change is an event on Kafka. The API's consumer persists it to Postgres.

Delivery: idempotent producer, acks=all. If Kafka is unreachable the event is appended to a local spool file and replayed
later in order, so nothing is lost:
- while the spool is non-empty, new events are appended behind it (order is kept);
- a failed send marks Kafka down for 15 s, so callers block at most a few seconds (G08: no 30 s stalls per event);
- the spool is rewritten atomically (temp file + rename).
Callers may pass an explicit event id (the workflow does), which makes retried emits idempotent in the event table.
"""
import collections
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone

from confluent_kafka import Producer

from .config import EVENTS_TOPIC, KAFKA_BOOTSTRAP, LOGS

_lock = threading.RLock()
_producer = None
_down_until = 0.0
SPOOL = LOGS / "event-spool.jsonl"
log = logging.getLogger("pipeline_worker.events")
# End-to-end delivery check: sent events are kept here until they show up in Postgres (the API consumer's table).
# An event still missing after CONFIRM_AFTER_S while the consumer is demonstrably live is re-sent (ids dedupe).
_unconfirmed = collections.OrderedDict()   # id -> [sent_at, line, resends]
CONFIRM_AFTER_S = 45
DRYRUN_MANIFEST = LOGS / "dryrun-emitted.txt"


def _get():
    global _producer
    if _producer is None:
        _producer = Producer({
            "bootstrap.servers": KAFKA_BOOTSTRAP,
            "enable.idempotence": True,
            "acks": "all",
            "message.timeout.ms": 5000,
            "socket.timeout.ms": 5000,
        })
    return _producer


def _send_many(evs: list[dict], timeout: float = 8.0) -> int:
    """Sends events in order; returns how many leading events were delivered."""
    if not evs:
        return 0
    p = _get()
    results = [None] * len(evs)
    for i, ev in enumerate(evs):
        def cb(err, msg, i=i):
            results[i] = err is None
        p.produce(EVENTS_TOPIC, key=(ev.get("family_id") or "global").encode(), value=json.dumps(ev, default=str).encode(),
                  on_delivery=cb)
        p.poll(0)
    p.flush(timeout)
    n = 0
    for r in results:
        if r is not True:
            break
        n += 1
    now = time.time()
    for ev in evs[:n]:
        if ev.get("id") and ev["id"] not in _unconfirmed:
            _unconfirmed[ev["id"]] = [now, json.dumps(ev, default=str), 0]
    while len(_unconfirmed) > 20000:
        _unconfirmed.popitem(last=False)
    return n


def _spool_lines() -> list[str]:
    if not SPOOL.exists() or SPOOL.stat().st_size == 0:
        return []
    return [l for l in SPOOL.read_text().splitlines() if l.strip()]


def _write_spool(lines: list[str]):
    tmp = SPOOL.with_suffix(".tmp")
    tmp.write_text("".join(l + "\n" for l in lines))
    os.replace(tmp, SPOOL)


def emit(type_: str, family_id: str | None = None, version: int | None = None, _id: str | None = None, **payload) -> dict:
    return emit_payload(type_, family_id, version, _id, payload)


def emit_payload(type_: str, family_id: str | None, version: int | None, _id: str | None, payload: dict) -> dict:
    """Like emit, with the payload as a dict (its keys may be anything, e.g. "version")."""
    global _down_until
    ev = {
        "id": _id or str(uuid.uuid4()),
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": type_,
        "family_id": family_id,
        "version": version,
        "payload": payload,
    }
    line = json.dumps(ev, default=str)
    with _lock:
        if family_id and str(family_id).startswith("dryrun-"):
            with DRYRUN_MANIFEST.open("a") as f:
                f.write(f"{ev['id']} {type_} {family_id}\n")
        spooled = _spool_lines()
        if spooled or time.time() < _down_until:
            with SPOOL.open("a") as f:
                f.write(line + "\n")
            if time.time() >= _down_until:
                replay_spool()
            return ev
        try:
            ok = _send_many([ev]) == 1
        except Exception:
            ok = False
        if not ok:
            _down_until = time.time() + 15
            with SPOOL.open("a") as f:
                f.write(line + "\n")
    return ev


def replay_spool():
    """Sends spooled events in order; keeps the undelivered tail. Stops at the first failure."""
    global _down_until
    with _lock:
        lines = _spool_lines()
        if not lines:
            return
        evs = []
        for l in lines:
            try:
                evs.append(json.loads(l))
            except Exception:
                evs.append(None)
        sent = 0
        batch = 200
        while sent < len(evs):
            chunk = [e for e in evs[sent:sent + batch]]
            good = [e for e in chunk if e is not None]
            if len(good) != len(chunk):   # an unparseable line: drop it (kept in the .bad file)
                with (LOGS / "event-spool.bad").open("a") as f:
                    for e, l in zip(chunk, lines[sent:sent + batch]):
                        if e is None:
                            f.write(l + "\n")
            try:
                n = _send_many(good)
            except Exception:
                n = 0
            if n < len(good):
                # keep everything from the first undelivered event on
                kept = [json.dumps(e, default=str) for e in good[n:]] + lines[sent + len(chunk):]
                _write_spool(kept)
                _down_until = time.time() + 15
                log.warning("spool replay: %d sent, %d kept (Kafka unavailable)", sent + n, len(kept))
                return
            sent += len(chunk)
        _write_spool([])
        log.info("spool replay: all %d spooled events sent", len(evs))


def confirm_delivery():
    """Drops sent events that reached Postgres; re-spools those still missing after CONFIRM_AFTER_S, but only while the
    API consumer is live (it projected something in the last 60 s), at most 3 times each."""
    with _lock:
        due = [(i, v) for i, v in _unconfirmed.items() if time.time() - v[0] > CONFIRM_AFTER_S]
    if not due:
        return
    try:
        import psycopg
        from .config import pg_dsn
        with psycopg.connect(pg_dsn(), connect_timeout=5) as c:
            ids = [i for i, _ in due]
            have = {str(r[0]) for r in c.execute("select id from events where id = any(%s::uuid[])", (ids,)).fetchall()}
            live = c.execute("select count(*) from events where received_at > now() - interval '60 seconds'").fetchone()[0] > 0
    except Exception:
        return
    resend = []
    with _lock:
        for i, v in due:
            if i in have:
                _unconfirmed.pop(i, None)
            elif live and v[2] < 3:
                v[2] += 1
                v[0] = time.time()
                resend.append(v[1])
            elif v[2] >= 3:
                _unconfirmed.pop(i, None)
                log.error("event %s still not in the event table after 3 re-sends", i)
        if resend:
            with SPOOL.open("a") as f:
                for l in resend:
                    f.write(l + chr(10))
    if resend:
        log.warning("delivery check: re-sending %d events that never reached the event table", len(resend))


def spool_replayer():
    while True:
        try:
            if time.time() >= _down_until:
                replay_spool()
            confirm_delivery()
        except Exception as e:
            log.warning("spool replayer: %s", e)
        time.sleep(10)


def spool_size() -> int:
    return len(_spool_lines())
