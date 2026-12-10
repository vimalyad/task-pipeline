"""Self-test of the QcReview activity path without Temporal or a real family (spends one Codex review).

Calls the activity function directly (heartbeat patched) for the throwaway family "qc-selftest", then checks that the
qc.completed event, the findings and the cost reached Postgres through Kafka and the API's projection, and that
GET /api/families/qc-selftest/qc returns the review.

Usage: python -m pipeline_worker.qc_selftest <task_copy_dir>
"""
import asyncio
import json
import sys
import time
from unittest import mock

import httpx
import temporalio.activity

from . import db, qc
from .config import SECRETS

FID = "qc-selftest"
API = "http://127.0.0.1:8080"


def main(path: str) -> int:
    with mock.patch.object(temporalio.activity, "heartbeat", lambda *a, **k: None):
        out = asyncio.run(qc.qc_review({"family_id": FID, "version": 1, "task_path": path, "phase": "pre-ladder"}))
    print("activity returned:", json.dumps({k: v for k, v in out.items() if k != "required_fixes"}))
    c = out["counts"]
    want_findings = c["required_fixes"] + c["fail_areas"] + c["concern_areas"]
    rows = []
    for _ in range(30):
        rows = db._q("select recommendation, phase, version from qc_reviews where family_id=%s and report_path=%s", FID, out["report_path"])
        if rows:
            break
        time.sleep(2)
    findings = db._q("select count(*) from findings where family_id=%s and source='qc' and evidence->>'report_path'=%s",
                     FID, out["report_path"])[0][0]
    cost = db._q("select coalesce(sum(usd),0), count(*) from costs where family_id=%s and kind='agent:qc-pre-ladder' and billed",
                 FID)[0]
    tok = httpx.post(f"{API}/api/login", json={"password": SECRETS.get("DASHBOARD_PASSWORD", "")}).cookies.get("pl_session")
    api_rows = httpx.get(f"{API}/api/families/{FID}/qc", headers={"Cookie": f"pl_session={tok}"}).json()
    api_hit = [r for r in api_rows if r.get("report_path") == out["report_path"]]
    checks = {
        "qc_reviews row": bool(rows) and rows[0][0] == out["recommendation"],
        f"findings rows ({findings} of {want_findings})": findings == want_findings,
        f"cost rows (total ${float(cost[0]):.3f}, {cost[1]} rows)": cost[1] >= 1,
        f"GET /api/families/{FID}/qc ({len(api_rows)} reviews)": len(api_hit) == 1,
    }
    for k, ok in checks.items():
        print(f"{'OK ' if ok else 'BAD'} {k}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
