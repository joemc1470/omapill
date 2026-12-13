"""End-to-end integration tests for OmaPill v2.0 Wave 2 wiring."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from omapill import cli
from omapill.bridge import Bridge, SOCKET_ALLOWED_OPS
from omapill.common import private_dir, rpc, runtime_dir, socket_path
from omapill.downloads import Downloads, scan_media_captures
from omapill.storage import Store


class V2BridgeIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.env = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_RUNTIME_DIR": self.tmp.name + "/run",
                "XDG_CONFIG_HOME": self.tmp.name + "/config",
                "XDG_STATE_HOME": self.tmp.name + "/state",
                "XDG_CACHE_HOME": self.tmp.name + "/cache",
            },
        )
        self.env.start()
        private_dir(runtime_dir())
        self.emitted: list[dict] = []
        self.store = Store(Path(self.tmp.name) / "state", key=b"z" * 32)
        self.bridge = Bridge(self.store, emit=self.emitted.append)
        self.server = await asyncio.start_unix_server(self.bridge.handle, str(socket_path()))
        self.bridge.publish(force_snapshot=True)
        self.emitted.clear()

    async def asyncTearDown(self):
        await self.bridge.dictation.stop_audio_meter()
        self.bridge.approvals.close()
        self.server.close()
        await self.server.wait_closed()
        for task in list(self.bridge.tasks):
            task.cancel()
        if self.bridge.tasks:
            await asyncio.gather(*self.bridge.tasks, return_exceptions=True)
        await asyncio.sleep(0.01)
        self.store.db.close()
        self.env.stop()
        self.tmp.cleanup()

    async def test_activity_set_and_clear_over_unix_socket_triggers_delta(self):
        rec = await rpc(
            "activity.set",
            {
                "id": "build.w2",
                "source": "ci",
                "icon": "build",
                "label": "Building v2",
                "sublabel": "Wave 2",
                "progress": 0.45,
                "tint": "cyan",
                "priority": 80,
                "click_op": "shelf.open",
                "click_args": {"card": "agents"},
            },
        )
        self.assertEqual(rec["id"], "build.w2")
        self.assertFalse(rec["trusted"])

        snap = self.bridge.snapshot()
        self.assertEqual(len(snap["activities"]["items"]), 1)
        top = snap["activities"]["top"]
        self.assertEqual(top["id"], "build.w2")
        self.assertEqual(top["label"], "Building v2")
        self.assertEqual(top["clickOp"], "shelf.open")
        self.assertEqual(top["clickArgs"], {"card": "agents"})

        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.emitted[0]["type"], "delta")
        self.assertIn("activities", self.emitted[0]["patch"])

        # Clearing removes it and emits another delta.
        self.emitted.clear()
        cleared = await rpc("activity.clear", {"id": "build.w2"})
        self.assertTrue(cleared["cleared"])
        self.assertIsNone(self.bridge.snapshot()["activities"]["top"])
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.emitted[0]["type"], "delta")
        self.assertIn("activities", self.emitted[0]["patch"])

    async def test_agent_status_and_fleet_inbox_over_unix_socket_update_alert_level(self):
        self.assertEqual(self.bridge.snapshot()["fleet"]["alertLevel"], "none")

        await rpc(
            "agent.status",
            {
                "agent": "claude",
                "state": "working",
                "task": "Integrating v2",
                "quota_pct": 40,
                "window_addr": "0x1234abcd",
            },
        )
        fleet = self.bridge.snapshot()["fleet"]
        self.assertEqual(fleet["alertLevel"], "active")
        self.assertEqual(fleet["agents"][0]["agent"], "claude")
        self.assertEqual(fleet["agents"][0]["quotaPct"], 40.0)
        self.assertEqual(fleet["agents"][0]["windowAddr"], "0x1234abcd")

        # Quota > 80% elevates alertLevel to "quota".
        await rpc("agent.status", {"agent": "codex", "state": "idle", "quota_pct": 88})
        self.assertEqual(self.bridge.snapshot()["fleet"]["alertLevel"], "quota")

        # Unread fleet mail elevates alertLevel to "urgent" and sets latestMail/unreadMail.
        await rpc(
            "fleet.inbox",
            {"unread": 3, "sender": "izzy", "subject": "Wave 2 sign-off", "agent": "izzy"},
        )
        fleet = self.bridge.snapshot()["fleet"]
        self.assertEqual(fleet["alertLevel"], "urgent")
        self.assertEqual(fleet["unreadMail"], 3)
        self.assertEqual(fleet["latestMail"]["from"], "izzy")
        self.assertEqual(fleet["latestMail"]["subject"], "Wave 2 sign-off")

        # Redacted socket status reflects fleet summary without leaking secrets.
        status = await rpc("status")
        self.assertEqual(status["fleetUnread"], 3)
        self.assertEqual(status["fleetAlertLevel"], "urgent")

    async def test_mode_set_switches_mode_and_syncs_dnd(self):
        dnd_calls: list[bool] = []
        self.bridge.modes._dnd_handler = lambda flag: dnd_calls.append(flag) or True

        res = await rpc("mode.set", {"mode": "streaming"})
        self.assertEqual(res["active"], "streaming")
        self.assertTrue(res["dnd"])
        self.assertEqual(self.bridge.snapshot()["mode"]["active"], "streaming")
        self.assertTrue(self.bridge.snapshot()["mode"]["dnd"])
        self.assertIn(True, dnd_calls)

        # Switch back to coding disables DND.
        res2 = await self.bridge.dispatch("mode.set", {"mode": "coding"})
        self.assertEqual(res2["active"], "coding")
        self.assertFalse(res2["dnd"])
        self.assertIn(False, dnd_calls)

    async def test_drop_classify_and_drop_actions_trusted_stdin_only(self):
        img = self.home / "shot.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        doc = self.home / "notes.txt"
        doc.write_text("hello world")
        stl = self.home / "bracket.stl"
        stl.write_text("solid test\nendsolid test\n")

        # Rejected over Unix socket
        for op, payload in (
            ("drop.classify", {"files": [str(img)]}),
            ("drop.action", {"action": "taildrop", "files": [str(img), str(doc)], "target": "x13"}),
            ("drop.action", {"action": "zip", "files": [str(img), str(doc)]}),
            ("drop.action", {"action": "ocr", "files": [str(img)]}),
            ("drop.action", {"action": "slicer", "files": [str(stl)]}),
        ):
            self.assertNotIn(op, SOCKET_ALLOWED_OPS)
            with self.assertRaisesRegex(RuntimeError, "not allowed over Unix socket"):
                await rpc(op, payload)

        # Classification over trusted stdin: image -> OCR, multi -> Zip, 3D -> Slicer
        with patch("omapill.drop_actions.shutil.which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("tesseract", "orca-slicer") else None):
            cls_img = await self.bridge.dispatch("drop.classify", {"files": [str(img)]})
            self.assertIn("image", cls_img["categories"])
            self.assertTrue(any(a["id"] == "image.ocr" and a["available"] for a in cls_img["actions"]))

            cls_stl = await self.bridge.dispatch("drop.classify", {"files": [str(stl)]})
            self.assertIn("print3d", cls_stl["categories"])
            self.assertTrue(any(a["id"] == "print3d.open_slicer" and a["available"] for a in cls_stl["actions"]))

        # Multi-file Taildrop over trusted stdin
        with patch("omapill.bridge.taildrop_targets", AsyncMock(return_value=[{"id": "100.64.0.10", "name": "X13"}])), \
             patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            res = await self.bridge.dispatch(
                "drop.action",
                {"action": "taildrop", "files": [str(img), str(doc)], "target": "x13"},
            )
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["peer"], "100.64.0.10")
            args = runner.await_args.args
            self.assertEqual(args[:4], ("tailscale", "file", "cp", "--"))
            self.assertIn(str(img.resolve()), args)
            self.assertIn(str(doc.resolve()), args)

        # Zip & Copy over trusted stdin
        downloads_dir = self.home / "Downloads"
        downloads_dir.mkdir()
        with patch("omapill.drop_actions.shutil.which", side_effect=lambda x: "/usr/bin/wl-copy" if x == "wl-copy" else None), \
             patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            zres = await self.bridge.dispatch("drop.action", {"action": "zip", "files": [str(img), str(doc)]})
            self.assertEqual(zres["count"], 2)
            self.assertTrue(Path(zres["archive"]).is_file())
            self.assertTrue(zres["copied"])
            self.assertEqual(runner.await_args.args[0], "wl-copy")

        # OCR over trusted stdin
        with patch("omapill.drop_actions.shutil.which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("tesseract", "wl-copy") else None), \
             patch("omapill.bridge.run", AsyncMock(side_effect=["Recognized text", ""])) as runner:
            ores = await self.bridge.dispatch("drop.action", {"action": "ocr", "files": [str(img)]})
            self.assertEqual(ores["text"], "Recognized text")
            self.assertEqual(runner.await_args_list[0].args[0], "tesseract")
            self.assertEqual(runner.await_args_list[1].args[0], "wl-copy")

        # Slicer over trusted stdin
        with patch("omapill.drop_actions.shutil.which", side_effect=lambda x: "/usr/bin/orca-slicer" if x == "orca-slicer" else None), \
             patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            sres = await self.bridge.dispatch("drop.action", {"action": "slicer", "files": [str(stl)]})
            self.assertEqual(sres["slicer"], "orca-slicer")
            self.assertEqual(runner.await_args.args[:2], ("orca-slicer", "--"))

    async def test_privileged_v2_ops_rejected_over_socket_accepted_over_stdin(self):
        for op, data in (
            ("files.pick", {"multiple": True, "target": "tray"}),
            ("obs.action", {"action": "toggleRecord"}),
            ("homelab.toggleLight", {"entityId": "light.studio_key"}),
            ("activity.click", {"id": "obs.live"}),
            ("window.focus", {"address": "0xabc123"}),
        ):
            self.assertNotIn(op, SOCKET_ALLOWED_OPS)
            with self.assertRaisesRegex(RuntimeError, "not allowed over Unix socket"):
                await rpc(op, data)

        # files.pick (tray + teleprompter target) over trusted stdin
        picked_file = self.home / "script.md"
        picked_file.write_text("Teleprompter line 1")
        with patch("omapill.bridge.shutil.which", side_effect=lambda x: "/usr/bin/zenity" if x == "zenity" else None), \
             patch("omapill.bridge.run", AsyncMock(return_value=str(picked_file) + "\n")):
            tray_res = await self.bridge.dispatch("files.pick", {"multiple": True, "target": "tray"})
            self.assertEqual(tray_res["target"], "tray")
            self.assertEqual(len(self.store.files()), 1)

            tp_res = await self.bridge.dispatch(
                "files.pick", {"multiple": False, "target": "teleprompter", "filters": ["*.txt", "*.md"]}
            )
            self.assertEqual(tp_res["target"], "teleprompter")
            self.assertEqual(tp_res["file"], str(picked_file.resolve()))

        # obs.action over trusted stdin
        self.bridge.obs.toggle_record = AsyncMock(return_value={"outputActive": True})
        self.bridge.obs.set_scene = AsyncMock(return_value={"ok": True})
        res_rec = await self.bridge.dispatch("obs.action", {"action": "toggleRecord"})
        self.assertTrue(res_rec["outputActive"])
        await self.bridge.dispatch("obs.action", {"action": "scene", "scene": "Coding"})
        self.bridge.obs.set_scene.assert_awaited_once_with("Coding")

        # homelab.toggleLight over trusted stdin (light & scene)
        http_calls = []

        def fake_http(method, path, token, body):
            http_calls.append((method, path, body))
            return {}

        self.bridge.homelab._http_fetch = fake_http
        await self.bridge.dispatch("settings.set", {"key": "haUrl", "value": "http://127.0.0.1:8123"})
        await self.bridge.dispatch("settings.set", {"key": "haToken", "value": "super-secret-ha-token"})
        await self.bridge.dispatch("settings.set", {"key": "homelabEnabled", "value": True})
        await self.bridge.dispatch("homelab.toggleLight", {"entityId": "light.studio_key"})
        await self.bridge.dispatch("homelab.toggleLight", {"entityId": "scene.stream_on"})
        self.assertEqual(http_calls[0], ("POST", "/api/services/light/toggle", {"entity_id": "light.studio_key"}))
        self.assertEqual(http_calls[1], ("POST", "/api/services/scene/turn_on", {"entity_id": "scene.stream_on"}))
        # Ensure haToken is NEVER exposed in public snapshot settings!
        self.assertNotIn("haToken", self.bridge.snapshot()["settings"])

        # window.focus over trusted stdin
        with patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            await self.bridge.dispatch("window.focus", {"address": "0x55a1b2c3"})
            runner.assert_awaited_once_with("hyprctl", "dispatch", "focuswindow", "address:0x55a1b2c3")
            with self.assertRaises(ValueError):
                await self.bridge.dispatch("window.focus", {"address": "0x1; rm -rf /"})

        # activity.click over trusted stdin: untrusted socket activity can only run read-only navigation
        await rpc(
            "activity.set",
            {"id": "custom.1", "label": "Open Agents", "click_op": "shelf.open", "click_args": {"card": "agents"}},
        )
        nav_res = await self.bridge.dispatch("activity.click", {"id": "custom.1"})
        self.assertEqual(nav_res["action"], "shelf.open")
        self.assertEqual(nav_res["card"], "agents")

        # Trusted bridge-created activity can invoke privileged actions server-side by ID
        self.bridge.activities.set_activity(
            {"id": "mode.switch", "source": "mode", "label": "Focus", "click_op": "mode.set", "click_args": {"mode": "focus"}},
            trusted=True,
        )
        self.bridge.modes._dnd_handler = lambda _flag: True
        click_res = await self.bridge.dispatch("activity.click", {"id": "mode.switch"})
        self.assertEqual(click_res["active"], "focus")

    async def test_disabled_adapters_sleep_with_zero_polls_and_noop_emits_zero_deltas(self):
        # Defaults: welcome=False, all 3 opt-in adapters disabled.
        settings = self.bridge.snapshot()["settings"]
        self.assertIs(settings["welcome"], False)
        self.assertIs(settings["obsEnabled"], False)
        self.assertIs(settings["homelabEnabled"], False)
        self.assertIs(settings["dictationEnabled"], False)

        ws_factory = MagicMock(side_effect=AssertionError("OBS must not open sockets when disabled"))
        http_fetch = MagicMock(side_effect=AssertionError("Homelab must not poll HTTP when disabled"))
        self.bridge.obs._ws_factory = ws_factory
        self.bridge.homelab._http_fetch = http_fetch

        with patch("omapill.adapters.dictation.DictationAdapter.read_state_file", side_effect=AssertionError("Dictation must not poll when disabled")):
            tasks = [
                asyncio.create_task(self.bridge.obs.run_forever()),
                asyncio.create_task(self.bridge.homelab.run_forever()),
                asyncio.create_task(self.bridge.dictation.run_forever()),
            ]
            await asyncio.sleep(0.08)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        ws_factory.assert_not_called()
        http_fetch.assert_not_called()

        # Repeated publish() with unchanged state emits ZERO JSON frames!
        self.emitted.clear()
        self.assertFalse(self.bridge.publish())
        self.assertFalse(self.bridge.publish())
        self.assertEqual(self.emitted, [])

    async def test_homelab_and_dictation_snapshot_shapes_match_qml_contracts(self):
        # Populate Homelab & OBS state directly and verify QML field names.
        self.bridge.obs.state.update(
            enabled=True,
            connected=True,
            streaming=True,
            recording=False,
            timecode="00:12:34",
            currentScene="Coding",
            scenes=["Intro", "Coding"],
            micMuted=True,
        )
        self.bridge.homelab.apply_states([
            {"entity_id": "sensor.x1c_print_status", "state": "printing", "attributes": {"friendly_name": "X1C Print Status"}},
            {"entity_id": "sensor.x1c_print_progress", "state": "64"},
            {"entity_id": "sensor.x1c_remaining_time", "state": "85"},
            {"entity_id": "light.studio_bar", "state": "on", "attributes": {"friendly_name": "Studio Bar"}},
            {"entity_id": "sensor.unraid_array_status", "state": "Started", "attributes": {"friendly_name": "Unraid Array"}},
        ])
        self.bridge.dictation.update_state("listening", snippet="testing one two", backend="superwhisper")

        snap = self.bridge.snapshot()
        hl = snap["homelab"]
        self.assertTrue(hl["enabled"])
        self.assertEqual(hl["obs"]["scene"], "Coding")
        self.assertEqual(hl["obs"]["timecode"], "00:12:34")
        self.assertEqual(hl["printers"][0]["eta"], "1h25m")
        self.assertEqual(hl["printers"][0]["alert"], "")
        self.assertEqual(hl["lights"][0]["entityId"], "light.studio_bar")
        self.assertEqual(hl["unraid"]["status"], "Started")

        dc = snap["dictation"]
        self.assertTrue(dc["active"])
        self.assertEqual(dc["state"], "listening")
        self.assertEqual(dc["mode"], "superwhisper")
        self.assertEqual(len(dc["bars"]), 5)

        # Settings allows adding "homelab" card to shelfCards and shelfLayout.
        await self.bridge.dispatch("settings.set", {"key": "shelfCards", "value": ["nowplaying", "homelab", "agents"]})
        await self.bridge.dispatch("settings.set", {"key": "pinnedPeers", "value": ["x13", "p14"]})
        self.assertEqual(self.bridge.snapshot()["settings"]["pinnedPeers"], ["x13", "p14"])

    async def test_media_captures_include_screen_recordings_and_screenshots(self):
        pics = self.home / "Pictures"
        pics.mkdir()
        shot = pics / "screenshot-2026-12-13.png"
        rec = pics / "recording-2026-12-13.mp4"
        other = pics / "vacation.jpg"
        shot.write_bytes(b"png")
        rec.write_bytes(b"mp4")
        other.write_bytes(b"jpg")

        found = scan_media_captures(pics)
        self.assertIn(str(shot), found)
        self.assertIn(str(rec), found)
        self.assertNotIn(str(other), found)

        # Downloads.scan() also picks up newly created screen recordings.
        dl_dir = self.home / "Downloads"
        dl_dir.mkdir()
        tracker = Downloads(dl_dir)
        rows1, comp1 = tracker.scan()
        self.assertEqual(rows1, [])
        self.assertEqual(comp1, [])
        new_rec = dl_dir / "recording-demo.mkv"
        new_rec.write_bytes(b"mkv")
        _, comp2 = tracker.scan()
        self.assertIn(str(new_rec), comp2)

    async def test_cli_v2_subcommands_roundtrip_over_socket(self):
        self.bridge.modes._dnd_handler = lambda _flag: True

        def run_cli(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.main(argv)
            return json.loads(buf.getvalue())

        out_act = await asyncio.to_thread(
            run_cli,
            ["activity", "set", "cli.1", "CLI Build", "--progress", "0.5", "--tint", "green", "--ttl", "60"],
        )
        self.assertEqual(out_act["id"], "cli.1")
        self.assertEqual(self.bridge.snapshot()["activities"]["top"]["label"], "CLI Build")

        out_clr = await asyncio.to_thread(run_cli, ["activity", "clear", "cli.1"])
        self.assertTrue(out_clr["cleared"])

        out_ag = await asyncio.to_thread(
            run_cli, ["agent", "status", "juno", "working", "--task", "Reviewing", "--quota", "55"]
        )
        self.assertEqual(out_ag["agent"], "juno")
        self.assertEqual(self.bridge.snapshot()["fleet"]["alertLevel"], "active")

        out_in = await asyncio.to_thread(
            run_cli, ["fleet", "inbox", "--unread", "1", "--sender", "izzy", "--subject", "Ship it"]
        )
        self.assertEqual(out_in["unread"], 1)
        self.assertEqual(self.bridge.snapshot()["fleet"]["alertLevel"], "urgent")

        out_mode = await asyncio.to_thread(run_cli, ["mode", "focus"])
        self.assertEqual(out_mode["active"], "focus")
        self.assertTrue(out_mode["dnd"])

        out_doc = await asyncio.to_thread(run_cli, ["doctor"])
        self.assertEqual(out_doc["version"], "2.0.0")
        self.assertTrue(out_doc["bridgeSocketPresent"])


if __name__ == "__main__":
    unittest.main()
