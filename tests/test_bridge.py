import asyncio
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from omapill.bridge import Bridge
from omapill.storage import Store
from omapill.common import rpc, socket_path, private_dir, runtime_dir

class SocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.tmp.name})
        self.env.start()
        private_dir(runtime_dir())
        self.bridge = Bridge(Store(Path(self.tmp.name) / "state", key=b"x" * 32), emit=lambda m: None)
        self.server = await asyncio.start_unix_server(self.bridge.handle, str(socket_path()))
    async def asyncTearDown(self):
        self.bridge.approvals.close()
        self.server.close(); await self.server.wait_closed()
        await asyncio.sleep(0.01)
        self.bridge.store.db.close(); self.env.stop(); self.tmp.cleanup()
    async def pending(self):
        for _ in range(100):
            if self.bridge.approvals.records(): return self.bridge.approvals.records()[0]
            await asyncio.sleep(0.01)
        self.fail("request did not appear")
    async def test_real_socket_roundtrip(self):
        waiter = asyncio.create_task(rpc("approval.wait", {"provider": "Claude", "session": "test-session", "details": {"command": "echo fixture"}}))
        record = await self.pending()
        # Other RPC traffic remains responsive while approval waits (socket status redacts sensitive fields).
        status = await rpc("status")
        self.assertEqual(status["pendingApprovalsCount"], 1)
        self.assertEqual(status["approvals"][0]["provider"], "Claude")
        self.assertNotIn("session", status["approvals"][0])
        self.assertNotIn("details", status["approvals"][0])
        await self.bridge.dispatch("approval.resolve", {"id": record["id"], "fingerprint": record["fingerprint"], "decision": "allow"})
        self.assertEqual(await waiter, "allow")
        self.assertEqual((await rpc("status"))["approvals"], [])
    async def test_disconnected_request_cannot_be_approved(self):
        reader, writer = await asyncio.open_unix_connection(str(socket_path()))
        writer.write(json.dumps({"op": "approval.wait", "data": {"provider": "Codex", "session": "gone"}}).encode() + b"\n")
        await writer.drain(); record = await self.pending()
        writer.close(); await writer.wait_closed(); await asyncio.sleep(0.03)
        with self.assertRaises(ValueError):
            await self.bridge.dispatch("approval.resolve", {"id": record["id"], "fingerprint": record["fingerprint"], "decision": "allow"})
    async def test_unknown_action_does_not_execute(self):
        with self.assertRaises(RuntimeError): await rpc("exec", {"command": "whoami"})
    async def test_taildrop_checks_eligibility_before_running(self):
        source = Path(self.tmp.name) / "fixture.txt"; source.write_text("test")
        self.bridge.store.add_files([str(source)])
        identity = self.bridge.store.files()[0]["id"]
        with patch("omapill.bridge.taildrop_targets", AsyncMock(return_value=[{"id": "100.1.1.1"}])), patch("omapill.bridge.run", AsyncMock()) as command:
            with self.assertRaises(RuntimeError): await rpc("taildrop.send", {"id": identity, "target": "100.1.1.1"})
            with self.assertRaises(ValueError): await self.bridge.dispatch("taildrop.send", {"id": identity, "target": "evil; rm"})
            command.assert_not_called()
    async def test_copy_preserves_unusual_filename_as_argument(self):
        source = Path(self.tmp.name) / "$(echo bad); 'file.txt"; source.write_text("test")
        self.bridge.store.add_files([str(source)])
        with patch("omapill.bridge.run", AsyncMock()) as command:
            with self.assertRaises(RuntimeError): await rpc("files.open", {"id": self.bridge.store.files()[0]["id"]})
            await self.bridge.dispatch("files.open", {"id": self.bridge.store.files()[0]["id"]})
            command.assert_awaited_once_with("xdg-open", source.resolve())

class ShelfSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.tmp.name, "XDG_CONFIG_HOME": self.tmp.name + "/config"})
        self.env.start()
        self.bridge = Bridge(Store(Path(self.tmp.name) / "state", key=b"x" * 32), emit=lambda m: None)
    async def asyncTearDown(self):
        self.bridge.approvals.close(); self.bridge.store.db.close(); self.env.stop(); self.tmp.cleanup()
    async def test_accepts_and_persists_valid_shelf_settings(self):
        for key, value in (("shelfCards", ["nowplaying", "focus", "files"]), ("focusMinutes", 30), ("breakMinutes", 5),
                           ("focusSound", False), ("teleprompterText", "Hello there"), ("teleprompterWpm", 140)):
            await self.bridge.dispatch("settings.set", {"key": key, "value": value})
            self.assertEqual(self.bridge.state["settings"][key], value)
        saved = json.loads((Path(self.tmp.name) / "config" / "omapill" / "settings.json").read_text())
        self.assertEqual(saved["shelfCards"], ["nowplaying", "focus", "files"])
    async def test_reordered_shelf_cards_keep_the_set_and_persist_the_order(self):
        first = ["nowplaying", "focus", "files", "meetings"]
        await self.bridge.dispatch("settings.set", {"key": "shelfCards", "value": first})
        moved = ["nowplaying", "files", "focus", "meetings"]          # Shelf.moveCard("files", -1)
        await self.bridge.dispatch("settings.set", {"key": "shelfCards", "value": moved})
        saved = json.loads((Path(self.tmp.name) / "config" / "omapill" / "settings.json").read_text())["shelfCards"]
        self.assertEqual(saved, moved)
        self.assertEqual(sorted(saved), sorted(first))
    async def test_rejects_invalid_shelf_settings(self):
        for key, value in (("shelfCards", ["nowplaying", "bogus"]), ("shelfCards", ["focus", "focus"]), ("shelfCards", "focus"),
                           ("focusMinutes", 0), ("focusMinutes", True), ("teleprompterWpm", 1000),
                           ("teleprompterText", "x" * 50001), ("focusSound", "yes")):
            with self.assertRaises(ValueError):
                await self.bridge.dispatch("settings.set", {"key": key, "value": value})
            self.assertNotIn(key, self.bridge.state["settings"])

    async def test_accepts_valid_shelf_layout_with_and_without_size(self):
        layout = {"nowplaying": [0, 0, "m"], "focus": [2, 0, "s"], "meetings": [4, 0]}  # meetings omits size -> defaults to "l"
        await self.bridge.dispatch("settings.set", {"key": "shelfLayout", "value": layout})
        self.assertEqual(self.bridge.state["settings"]["shelfLayout"], layout)
        saved = json.loads((Path(self.tmp.name) / "config" / "omapill" / "settings.json").read_text())
        self.assertEqual(saved["shelfLayout"], layout)

    async def test_rejects_invalid_shelf_layout(self):
        for value in (
            {"bogus": [0, 0]},                      # unknown card id
            {"focus": [0]},                         # too short
            {"focus": [0, 0, 1, 1]},                # too long
            {"focus": [-1, 0]},                     # col out of range
            {"focus": [0, -1]},                     # row out of range
            {"focus": [6, 0]},                      # col at/above the unit-grid width
            {"focus": [0, 0, "w"]},                 # size not offered by this card
            {"meetings": [5, 0]},                   # meetings is 2 units wide (Large); doesn't fit at col 5 of 6
            {"nowplaying": [0, 0, "w"], "focus": [2, 0, "s"]},  # nowplaying's Wide (4 units) overlaps focus at col 2
            {"nowplaying": [0, 0], "plexamp": [0, 0]},          # two cards in the same cell (both default to Medium)
            "nope",
            {"focus": "nope"},
        ):
            with self.assertRaises(ValueError):
                await self.bridge.dispatch("settings.set", {"key": "shelfLayout", "value": value})
            self.assertNotIn("shelfLayout", self.bridge.state["settings"])

class BatteryOsdTests(unittest.TestCase):
    def test_only_plug_and_unplug_trigger_the_osd(self):
        from omapill.bridge import battery_plug_changed
        b = lambda status: {"status": status, "percent": 99}
        self.assertFalse(battery_plug_changed(b("Charging"), b("Not charging")))
        self.assertFalse(battery_plug_changed(b("Not charging"), b("Full")))
        self.assertTrue(battery_plug_changed(b("Discharging"), b("Charging")))
        self.assertTrue(battery_plug_changed(b("Not charging"), b("Discharging")))
        self.assertFalse(battery_plug_changed(None, b("Charging")))

class IMessageOpenTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_unsafe_conversation_ids(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            bridge = Bridge(Store(Path(tmp) / "state", key=b"x" * 32), emit=lambda m: None)
            bridge.state["settings"]["blipMessages"] = True
            try:
                for chat in ("", "--help x", "a b", None, "x" * 300):
                    with self.assertRaises(ValueError):
                        await bridge.dispatch("imessage.open", {"chat": chat})
            finally:
                bridge.approvals.close(); bridge.store.db.close()

class PlexampOpTests(unittest.IsolatedAsyncioTestCase):
    async def test_play_only_offered_items(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            bridge = Bridge(Store(Path(tmp) / "state", key=b"x" * 32), emit=lambda m: None)
            bridge.state["settings"]["plexamp"] = True
            try:
                bridge.state["plexamp"] = {"available": True, "stations": [{"kind": "station", "key": "/library/sections/3/stations/1"}], "playlists": []}
                with self.assertRaises(ValueError):
                    await bridge.dispatch("plexamp.play", {"kind": "station", "key": "/library/sections/9/stations/1"})
                with self.assertRaises(ValueError):
                    await bridge.dispatch("plexamp.like", {"liked": True})
                await bridge.dispatch("settings.set", {"key": "shelfCards", "value": ["plexamp", "focus"]})
            finally:
                bridge.approvals.close(); bridge.store.db.close()

class OptionalIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_integrations_are_off_by_default(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            bridge = Bridge(Store(Path(tmp) / "state", key=b"x" * 32), emit=lambda m: None)
            try:
                self.assertFalse(bridge.enabled("blipMessages")); self.assertFalse(bridge.enabled("plexamp"))
                with self.assertRaisesRegex(ValueError, "Blip integration is off"):
                    await bridge.dispatch("imessage.open", {"chat": "15551234567"})
                with self.assertRaisesRegex(ValueError, "Plexamp integration is off"):
                    await bridge.dispatch("plexamp.open", {})
                # Disabled loops never start the bus monitor or read Plexamp's token.
                with patch("asyncio.create_subprocess_exec") as spawn, patch("omapill.plexamp.find_token") as token, \
                     patch("omapill.plexamp.timeline") as timeline:
                    for loop in (bridge.blip_loop, bridge.plexamp_loop):
                        task = asyncio.ensure_future(loop()); await asyncio.sleep(0.05); task.cancel()
                        with self.assertRaises(asyncio.CancelledError): await task
                    spawn.assert_not_called(); token.assert_not_called(); timeline.assert_not_called()
                with self.assertRaises(ValueError):
                    await bridge.dispatch("settings.set", {"key": "plexamp", "value": "yes"})
                await bridge.dispatch("settings.set", {"key": "plexamp", "value": True})
                self.assertTrue(bridge.enabled("plexamp"))
            finally:
                bridge.approvals.close(); bridge.store.db.close()

    async def test_no_weather_without_a_location(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp, "HOME": tmp}):
            bridge = Bridge(Store(Path(tmp) / "state", key=b"x" * 32), emit=lambda m: None)
            try:
                with patch("omapill.islandfeeds.fetch_weather") as fetch:
                    task = asyncio.ensure_future(bridge.weather_loop()); await asyncio.sleep(0.05); task.cancel()
                    with self.assertRaises(asyncio.CancelledError): await task
                    fetch.assert_not_called()
                self.assertIsNone(bridge.state["weather"])
            finally:
                bridge.approvals.close(); bridge.store.db.close()

class DropOpsTests(unittest.IsolatedAsyncioTestCase):
    async def test_copy_and_send_validate_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            bridge = Bridge(Store(Path(tmp) / "state", key=b"x" * 32), emit=lambda m: None)
            try:
                real = Path(tmp) / "a b.txt"; real.write_text("x")
                with patch("omapill.bridge.run", new=AsyncMock(return_value="")) as runner:
                    await bridge.dispatch("files.copyPaths", {"files": [real.as_uri()]})
                    self.assertEqual(runner.await_args.kwargs["data"], (real.resolve().as_uri() + "\r\n").encode())
                for bad in ({"files": []}, {"files": ["https://example.com/x"]}, {"files": [str(Path(tmp) / "missing")]}):
                    with self.assertRaises((ValueError, OSError)): await bridge.dispatch("files.copyPaths", bad)
                with patch("omapill.bridge.taildrop_targets", new=AsyncMock(return_value=[{"id": "phone", "name": "Phone"}])), \
                     patch("omapill.bridge.run", new=AsyncMock(return_value="")) as runner:
                    await bridge.dispatch("taildrop.sendPath", {"file": real.as_uri(), "target": "phone"})
                    self.assertEqual(runner.await_args.args[:3], ("tailscale", "file", "cp"))
                    with self.assertRaises(ValueError): await bridge.dispatch("taildrop.sendPath", {"file": real.as_uri(), "target": "stranger"})
            finally:
                bridge.approvals.close(); bridge.store.db.close()
