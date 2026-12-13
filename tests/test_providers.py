import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from omapill.bridge import Bridge
from omapill.codex import CodexSession
from omapill.common import private_dir, runtime_dir, socket_path
from omapill.storage import Store


class HookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.tmp.name})
        self.env.start()
        private_dir(runtime_dir())
        self.bridge = Bridge(Store(Path(self.tmp.name) / "state", key=b"x" * 32), emit=lambda m: None)
        self.server = await asyncio.start_unix_server(self.bridge.handle, str(socket_path()))

    async def asyncTearDown(self):
        self.bridge.approvals.close()
        self.server.close()
        await self.server.wait_closed()
        await asyncio.sleep(0.01)
        self.bridge.store.db.close()
        self.env.stop()
        self.tmp.cleanup()

    async def pending(self):
        for _ in range(100):
            if self.bridge.approvals.records():
                return self.bridge.approvals.records()[0]
            await asyncio.sleep(0.01)
        self.fail("request did not appear")

    async def test_claude_process_roundtrip(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(Path(__file__).resolve().parents[1] / "bin/omapill"), "claude-hook",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        payload = {
            "hook_event_name": "PermissionRequest",
            "session_id": "fixture-hook",
            "tool_name": "Bash",
            "tool_input": {"command": "echo fixture"},
        }
        task = asyncio.create_task(process.communicate(json.dumps(payload).encode()))
        record = await self.pending()
        self.bridge.approvals.resolve(record["id"], record["fingerprint"], "deny")
        stdout, _ = await task
        self.assertEqual(json.loads(stdout)["hookSpecificOutput"]["decision"]["behavior"], "deny")
        self.assertEqual(process.returncode, 0)


class CodexTests(unittest.IsolatedAsyncioTestCase):
    async def test_response_keeps_server_request_id(self):
        session = CodexSession("/tmp")
        session.thread = "thread-fixture"
        session.proc = type("Process", (), {"returncode": None})()
        session.send = AsyncMock()
        session.approvals["request-42"] = True
        with patch("omapill.codex.rpc", AsyncMock(return_value="allow")):
            await session.approve({
                "id": "request-42",
                "method": "item/commandExecution/requestApproval",
                "params": {"itemId": "item-fixture"},
            })
        session.send.assert_awaited_once_with({"id": "request-42", "result": {"decision": "accept"}})

    async def test_resolved_request_sends_no_response(self):
        session = CodexSession("/tmp")
        session.proc = type("Process", (), {"returncode": None})()
        session.send = AsyncMock()
        with patch("omapill.codex.rpc", AsyncMock(return_value="allow")):
            await session.approve({
                "id": 42,
                "method": "item/fileChange/requestApproval",
                "params": {},
            })
        session.send.assert_not_awaited()
