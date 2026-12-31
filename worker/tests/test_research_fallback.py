import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from pipeline_worker import research as scout
from pipeline_worker.config import stage_cfg


class ScoutFallback(unittest.IsolatedAsyncioTestCase):
    async def run_scout(self, first, engine="claude"):
        reply = json.dumps({"sources": [], "proposals": [], "injection_notes": []})
        agent = AsyncMock(side_effect=[
            dict(ok=True, engine=engine, result=first),
            dict(ok=True, engine="codex", model="gpt-6.3-astra", result=reply),
        ])
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
            scout, STORE=Path(folder), SCRATCH=Path(folder), emit=Mock(),
            research_settings=Mock(return_value={"timeout_min": 10, "max_source_mb": 1}),
            existing_titles=Mock(return_value=[]), prepare_sources=AsyncMock(return_value=[]),
        ), patch.object(scout.sandbox, "sbx_settings", return_value={"enabled": True}), patch.object(
            scout.agents, "run_agent", agent
        ):
            result = await scout.scout_research({"request_id": str(uuid.uuid4())})
        return agent.await_args_list, result

    async def test_topic_decline(self):
        calls, result = await self.run_scout("BIO_TOPIC_UNSUPPORTED")
        first, retry = calls
        self.assertTrue(result["ok"])
        self.assertNotIn("No life-science or bio framing", first.args[3])
        self.assertEqual(first.args, retry.args)
        self.assertEqual(retry.kwargs["codex_sandbox"], "workspace-write")
        self.assertLessEqual(retry.kwargs["timeout_s"], first.kwargs["timeout_s"])
        cfg = stage_cfg("scout", retry.kwargs["ctx"])
        self.assertEqual((cfg["engine"], cfg["model"], cfg["fallback"]), ("codex", "gpt-6.3-astra", []))

    async def test_no_retry(self):
        for engine, reply in [("claude", "I cannot assist for safety reasons"),
                              ("claude", '{"proposals": [], "sources": [{"verdict": "no"}]}'),
                              ("claude", "HTTP 403"), ("codex", "BIO_TOPIC_UNSUPPORTED")]:
            calls, _ = await self.run_scout(reply, engine)
            self.assertEqual(len(calls), 1)
