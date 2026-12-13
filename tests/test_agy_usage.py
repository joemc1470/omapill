import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from omapill.desktop import usage_records
from tests.test_audit_bridge import memory_bridge

SIGNED_IN = {"id": "agy", "name": "Antigravity", "ready": True, "hasLocalStats": True, "todayPrompts": 3,
             "limits": [{"label": "Session (5-hour)", "title": "Session", "percent": 0.25, "resetsAt": "2026-11-18T10:35:45+00:00"},
                        {"label": "Weekly (7-day)", "title": "Weekly", "percent": 0.1, "resetsAt": "2026-11-25T05:35:45+00:00"}]}
SIGNED_OUT = {"id": "agy", "name": "Antigravity", "ready": False, "hasLocalStats": False, "usageStatusText": "", "limits": []}


class UsageRecordsTests(unittest.TestCase):
    def records(self, files):
        with tempfile.TemporaryDirectory() as state:
            folder = Path(state) / "omarchy/agents/usage"
            folder.mkdir(parents=True)
            for name, body in files.items():
                (folder / name).write_text(body if isinstance(body, str) else json.dumps(body))
            with patch.dict(os.environ, {"XDG_STATE_HOME": state}):
                return usage_records()

    def test_antigravity_is_a_third_row_after_claude_and_codex(self):
        records = self.records({"claude.json": {"id": "claude"}, "codex.json": {"id": "codex"}, "agy.json": SIGNED_IN})
        self.assertEqual([r["provider"] for r in records], ["claude", "codex", "Antigravity"])
        self.assertEqual(records[2]["record"]["limits"][0]["label"], "Session (5-hour)")

    def test_missing_or_broken_agy_file_leaves_claude_and_codex_unchanged(self):
        base = {"claude.json": {"id": "claude"}, "codex.json": {"id": "codex"}}
        expected = [(r["provider"], r["record"]) for r in self.records(base)]
        for extra in ({}, {"agy.json": "{not json"}, {"agy.json": "[]"}):
            got = [(r["provider"], r["record"]) for r in self.records({**base, **extra})]
            self.assertEqual(got, expected)

    def test_signed_out_record_has_no_limits_so_the_card_shows_its_unavailable_line(self):
        records = self.records({"agy.json": SIGNED_OUT})
        self.assertEqual(records[0]["record"]["limits"], [])


class UsageRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def refresh(self, agy_behaviour):
        bridge = memory_bridge()
        calls = []

        async def fake_run(*args, timeout=15, **_):
            calls.append(args)
            if "agy" in args:
                await agy_behaviour()
            return ""

        with patch("omapill.bridge.run", side_effect=fake_run), \
             patch("omapill.bridge.usage_records", return_value=[{"provider": "claude"}]):
            await asyncio.wait_for(bridge.dispatch("usage.refresh", {}), 1)
            self.assertEqual(bridge.state["usage"], [{"provider": "claude"}])
            agy = bridge.agy_refresh
            await asyncio.wait_for(asyncio.gather(agy, return_exceptions=True), 2)
        return bridge, calls, agy

    async def test_claude_codex_command_is_unchanged_and_agy_runs_separately(self):
        async def ok(): return None
        bridge, calls, agy = await self.refresh(ok)
        self.assertIn(("omarchy-agent-usage-update", "--limits-only", "claude", "codex"), calls)
        self.assertIn(("omarchy-agent-usage-update", "--limits-only", "agy"), calls)
        self.assertIsNone(agy.exception())

    async def test_failing_agy_reader_is_swallowed(self):
        async def fail(): raise RuntimeError("omarchy-agent-usage-update: agy collector failed")
        bridge, _, agy = await self.refresh(fail)
        self.assertIsNone(agy.exception())
        self.assertFalse(any(c.args[0].get("type") == "error" for c in bridge.emit.call_args_list))

    async def test_slow_agy_reader_does_not_delay_the_refresh(self):
        gate = asyncio.Event()
        async def hang(): await gate.wait()
        bridge = memory_bridge()

        async def fake_run(*args, timeout=15, **_):
            if "agy" in args: await hang()
            return ""

        with patch("omapill.bridge.run", side_effect=fake_run), patch("omapill.bridge.usage_records", return_value=[]):
            await asyncio.wait_for(bridge.dispatch("usage.refresh", {}), 0.5)   # returns while agy still hangs
            first = bridge.agy_refresh
            self.assertFalse(first.done())
            await asyncio.wait_for(bridge.dispatch("usage.refresh", {}), 0.5)
            self.assertIs(bridge.agy_refresh, first)   # no pile-up of agy readers
            gate.set()
            await asyncio.wait_for(first, 1)


if __name__ == "__main__":
    unittest.main()
