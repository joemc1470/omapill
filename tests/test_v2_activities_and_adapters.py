from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import math
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from omapill.activities import ActivityManager, ModeManager, apply_system_dnd
from omapill.adapters.dictation import DictationAdapter, compute_rms_bars
from omapill.adapters.homelab import HomelabAdapter, parse_ha_states, validate_entity_id, validate_http_url
from omapill.adapters.obs import ObsAdapter, build_identify_message, compute_obs_auth
from omapill.adapters.ws_client import (
    OP_CONTINUATION,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    AsyncWebSocketClient,
    compute_accept_key,
    decode_frame,
    encode_frame,
    read_frame,
    validate_ws_url,
)
from omapill.drop_actions import (
    classify_dropped_files,
    create_zip_bundle,
    is_media_capture_file,
    ocr_image_to_clipboard,
    open_in_slicer,
    send_taildrop_many,
    strip_exif_and_compress,
    strip_image_metadata_bytes,
    validate_dropped_paths,
    validate_peer_name,
    zip_and_copy_paths,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ActivityAndFleetTests(unittest.TestCase):
    def test_activity_priority_ordering_and_ttl_expiration(self):
        now = [1000.0]
        changes = []
        mgr = ActivityManager(on_change=lambda: changes.append(True), clock=lambda: now[0])

        mgr.set_activity({
            "id": "low.task",
            "source": "external",
            "icon": "sync",
            "label": "Syncing",
            "priority": 20,
            "ttl_sec": 60,
        })
        mgr.set_activity({
            "id": "high.alert",
            "source": "obs",
            "icon": "radio_button_checked",
            "label": "LIVE 00:01:00",
            "priority": 90,
            "tint": "red",
            "ttl_sec": 10,
            "click_op": "obs.toggle_stream",
            "click_args": {},
        })
        mgr.set_activity({
            "id": "mid.print",
            "source": "homelab",
            "icon": "print",
            "label": "P1S 78% · 14m",
            "progress": 0.78,
            "priority": 60,
            "tint": "cyan",
        })

        snap = mgr.snapshot()
        self.assertEqual([a["id"] for a in snap], ["high.alert", "mid.print", "low.task"])
        self.assertAlmostEqual(snap[1]["progress"], 0.78)
        self.assertAlmostEqual(mgr.next_expiry(), 10.0)

        # Advance 11s: high.alert expires, mid.print becomes top
        now[0] += 11.0
        pruned = mgr.prune_expired()
        self.assertEqual(pruned, ["high.alert"])
        self.assertEqual([a["id"] for a in mgr.snapshot()], ["mid.print", "low.task"])

        # Clear by source and id
        self.assertEqual(mgr.clear_source("homelab"), 1)
        self.assertTrue(mgr.clear_activity("low.task"))
        self.assertFalse(mgr.clear_activity("nonexistent"))
        self.assertEqual(mgr.snapshot(), [])
        self.assertGreaterEqual(len(changes), 5)

    def test_activity_validation_rejects_bad_inputs(self):
        mgr = ActivityManager()
        for bad in (
            {"id": "../bad space", "label": "X"},
            {"id": "ok", "label": ""},
            {"id": "ok", "label": "X", "progress": True},
            {"id": "ok", "label": "X", "progress": float("nan")},
            {"id": "ok", "label": "X", "ttl_sec": -5},
            {"id": "ok", "label": "X", "tint": "javascript:alert(1)"},
            {"id": "ok", "label": "X", "click_op": "bad op; rm -rf"},
        ):
            with self.assertRaises(ValueError):
                mgr.set_activity(bad)

    def test_agent_fleet_pulse_precedence_and_inbox(self):
        mgr = ActivityManager(clock=lambda: 500.0)
        self.assertEqual(mgr.fleet_snapshot()["pulse"], "idle")

        # Working agent -> purple pulse
        mgr.set_agent_status({
            "agent": "Claude",
            "state": "working",
            "task": "Refactoring Wave 1",
            "quota_pct": 80.0,  # boundary: exactly 80 is NOT >80
            "window_addr": "0xabc",
        })
        snap = mgr.fleet_snapshot()
        self.assertEqual(snap["pulse"], "purple")
        self.assertEqual(snap["working_count"], 1)
        self.assertEqual(snap["high_quota_agents"], [])

        # Quota strictly >80% -> amber pulse overrides purple
        mgr.set_agent_status({
            "agent": "agy",
            "state": "idle",
            "quota_pct": 85.5,
        })
        snap = mgr.fleet_snapshot()
        self.assertEqual(snap["pulse"], "amber")
        self.assertEqual(snap["high_quota_agents"], ["agy"])

        # Unread fleet-mail -> red pulse overrides amber
        mgr.push_fleet_inbox({
            "unread": 2,
            "sender": "Izzy",
            "subject": "Wave 2 merge plan",
            "agent": "izzy",
        })
        snap = mgr.fleet_snapshot()
        self.assertEqual(snap["pulse"], "red")
        self.assertEqual(snap["pulse_reason"], "fleet-mail")
        self.assertEqual(snap["inbox"]["unread"], 2)

        # Pending approvals -> red pulse with reason approval
        mgr.push_fleet_inbox({"unread": 0, "sender": "", "subject": ""})
        snap = mgr.fleet_snapshot(pending_approvals=1)
        self.assertEqual(snap["pulse"], "red")
        self.assertEqual(snap["pulse_reason"], "approval")

        # Unknown agent rejected
        with self.assertRaises(ValueError):
            mgr.set_agent_status({"agent": "unknown_bot", "state": "working"})


class ModeManagerTests(unittest.IsolatedAsyncioTestCase):
    def test_auto_switch_rules_and_restore(self):
        modes = ModeManager()
        self.assertEqual(modes.current, "coding")
        self.assertFalse(modes.dnd_active)

        # OBS live -> streaming (DND on, saves coding)
        modes.evaluate_auto_rules(obs_live=True)
        self.assertEqual(modes.current, "streaming")
        self.assertTrue(modes.auto_active)
        self.assertTrue(modes.dnd_active)
        self.assertEqual(modes.previous, "coding")

        # OBS stops -> restores coding
        modes.evaluate_auto_rules(obs_live=False)
        self.assertEqual(modes.current, "coding")
        self.assertFalse(modes.auto_active)
        self.assertFalse(modes.dnd_active)

        # Meeting T-90s -> meeting mode
        modes.on_meeting_proximity(90.0)
        self.assertEqual(modes.current, "meeting")
        self.assertEqual(modes.auto_source, "calendar")

        # Unrelated source restore does not clobber calendar auto-mode
        modes.restore_previous_mode(source="obs")
        self.assertEqual(modes.current, "meeting")

        # Calendar clears -> restores coding
        modes.on_meeting_proximity(None)
        self.assertEqual(modes.current, "coding")

        # Focus mode auto-switch and restore
        modes.on_focus_state(True)
        self.assertEqual(modes.current, "focus")
        modes.on_focus_state(False)
        self.assertEqual(modes.current, "coding")

        # Auto-switch disabled blocks automatic transitions
        modes.set_auto_switch_enabled(False)
        modes.on_obs_state(True)
        self.assertEqual(modes.current, "coding")

    async def test_apply_system_dnd_prefers_omarchy_dnd_then_makoctl(self):
        runner = AsyncMock(return_value="")
        ok = await apply_system_dnd(
            True, runner=runner, which=lambda name: "/usr/bin/omarchy-dnd" if name == "omarchy-dnd" else None
        )
        self.assertTrue(ok)
        runner.assert_awaited_once_with("omarchy-dnd", "on", timeout=5, check=True)

        runner.reset_mock()
        ok = await apply_system_dnd(
            False, runner=runner, which=lambda name: "/usr/bin/makoctl" if name == "makoctl" else None
        )
        self.assertTrue(ok)
        runner.assert_awaited_once_with("makoctl", "mode", "-r", "do-not-disturb", timeout=5, check=True)

        runner.reset_mock()
        ok = await apply_system_dnd(True, runner=runner, which=lambda _name: None)
        self.assertFalse(ok)
        runner.assert_not_awaited()


class WebSocketClientTests(unittest.IsolatedAsyncioTestCase):
    def test_url_validation_and_rfc6455_accept_key(self):
        self.assertEqual(
            compute_accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
        )
        self.assertEqual(validate_ws_url("ws://127.0.0.1:4455"), ("ws", "127.0.0.1", 4455, "/"))
        self.assertEqual(validate_ws_url("wss://ha.local/api/websocket"), ("wss", "ha.local", 443, "/api/websocket"))
        for bad in (
            "http://127.0.0.1:4455",
            "file:///tmp/x",
            "ws://user:pass@127.0.0.1:4455",
            "ws://127.0.0.1:4455/\r\nX-Evil: 1",
        ):
            with self.assertRaises(ValueError):
                validate_ws_url(bad)

    def test_frame_encode_decode_all_payload_sizes(self):
        for payload in (b"", b"hello world", b"A" * 126, b"B" * 300, b"C" * 70000):
            for masked in (False, True):
                raw = encode_frame(OP_TEXT, payload, fin=True, mask=masked, mask_key=b"\x12\x34\x56\x78")
                frame, rest = decode_frame(raw + b"TAIL")
                self.assertEqual(rest, b"TAIL")
                self.assertTrue(frame.fin)
                self.assertEqual(frame.opcode, OP_TEXT)
                self.assertEqual(frame.masked, masked)
                self.assertEqual(frame.payload, payload)

    async def test_loopback_handshake_ping_pong_fragment_and_close(self):
        pong_received = asyncio.Event()

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                sec_key = ""
                while True:
                    line = await reader.readline()
                    if line in (b"\r\n", b"\n", b""):
                        break
                    decoded = line.decode("latin1").strip()
                    if decoded.lower().startswith("sec-websocket-key:"):
                        sec_key = decoded.split(":", 1)[1].strip()
                accept = compute_accept_key(sec_key)
                resp = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
                writer.write(resp)
                await writer.drain()

                # Receive client JSON
                req = await read_frame(reader)
                self.assertTrue(req.masked)
                data = json.loads(req.payload.decode("utf-8"))
                self.assertEqual(data["ping"], "hello")

                # Send PING, expect automatic PONG before delivering fragmented text
                writer.write(encode_frame(OP_PING, b"beat", mask=False))
                writer.write(encode_frame(OP_TEXT, b'{"ok":', fin=False, mask=False))
                writer.write(encode_frame(OP_CONTINUATION, b"true}", fin=True, mask=False))
                await writer.drain()

                pong = await read_frame(reader)
                if pong.opcode == OP_PONG and pong.payload == b"beat":
                    pong_received.set()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            async with AsyncWebSocketClient(f"ws://127.0.0.1:{port}/test") as ws:
                await ws.send_json({"ping": "hello"})
                reply = await ws.recv_json(timeout=5.0)
                self.assertEqual(reply, {"ok": True})
                await asyncio.wait_for(pong_received.wait(), timeout=2.0)
        finally:
            server.close()
            await server.wait_closed()


class ObsAdapterTests(unittest.IsolatedAsyncioTestCase):
    def test_obs_v5_sha256_auth_and_identify(self):
        # Verify exact obs-websocket v5 auth formula
        pw, salt, challenge = "supersecret", "testsalt", "testchallenge"
        expected_secret = base64.b64encode(hashlib.sha256((pw + salt).encode()).digest()).decode()
        expected_auth = base64.b64encode(hashlib.sha256((expected_secret + challenge).encode()).digest()).decode()
        self.assertEqual(compute_obs_auth(pw, salt, challenge), expected_auth)

        msg = build_identify_message(
            {"rpcVersion": 1, "authentication": {"salt": salt, "challenge": challenge}},
            password=pw,
        )
        self.assertEqual(msg["op"], 1)
        self.assertEqual(msg["d"]["authentication"], expected_auth)
        with self.assertRaises(ValueError):
            build_identify_message({"rpcVersion": 1, "authentication": {"salt": salt, "challenge": challenge}}, "")

    def test_obs_events_push_activities_and_switch_mode(self):
        activities = ActivityManager()
        modes = ModeManager()
        obs = ObsAdapter(activities=activities, modes=modes)
        obs.configure({"obs": True, "obsPassword": "secret-never-exposed"})

        # Password must never appear in snapshot
        self.assertNotIn("secret-never-exposed", json.dumps(obs.snapshot()))

        # Initial scenes & recording start + mic muted
        obs.handle_message({
            "op": 7,
            "d": {
                "requestType": "GetSceneList",
                "requestId": "r1",
                "requestStatus": {"result": True},
                "responseData": {
                    "currentProgramSceneName": "Main Cam",
                    "scenes": [{"sceneName": "Main Cam"}, {"sceneName": "Screen"}],
                },
            },
        })
        obs.handle_message({
            "op": 5,
            "d": {
                "eventType": "RecordStateChanged",
                "eventData": {"outputActive": True, "outputTimecode": "00:42:10.500"},
            },
        })
        obs.handle_message({
            "op": 5,
            "d": {
                "eventType": "InputMuteStateChanged",
                "eventData": {"inputName": "Mic/Aux", "inputMuted": True},
            },
        })

        self.assertTrue(obs.state["recording"])
        self.assertEqual(obs.state["timecode"], "00:42:10")
        self.assertEqual(modes.current, "streaming")
        act_ids = [a["id"] for a in activities.snapshot()]
        self.assertEqual(act_ids, ["obs.mic_muted", "obs.live"])
        live_act = next(a for a in activities.snapshot() if a["id"] == "obs.live")
        self.assertIn("REC 00:42:10", live_act["label"])

        # Stop recording -> clears activities & restores coding mode
        obs.handle_message({
            "op": 5,
            "d": {"eventType": "RecordStateChanged", "eventData": {"outputActive": False}},
        })
        self.assertEqual(activities.snapshot(), [])
        self.assertEqual(modes.current, "coding")

    async def test_obs_disabled_sleeps_with_zero_sockets_and_actions_work_when_connected(self):
        ws_factory = MagicMock()
        obs = ObsAdapter(ws_factory=ws_factory)
        task = asyncio.create_task(obs.run_forever())
        await asyncio.sleep(0.03)
        ws_factory.assert_not_called()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        # Test 1-click action roundtrip
        sent = []

        class FakeWS:
            closed = False

            async def send_json(self, obj):
                sent.append(obj)
                req_id = obj["d"]["requestId"]
                req_type = obj["d"]["requestType"]
                obs.handle_message({
                    "op": 7,
                    "d": {
                        "requestType": req_type,
                        "requestId": req_id,
                        "requestStatus": {"result": True},
                        "responseData": {"outputActive": True},
                    },
                })

            async def close(self):
                self.closed = True

        obs._enabled = True
        obs._ws = FakeWS()
        await obs.toggle_record()
        await obs.toggle_stream()
        await obs.set_scene("Screen")
        await obs.toggle_mic_mute("Mic/Aux")
        self.assertEqual(
            [m["d"]["requestType"] for m in sent],
            ["ToggleRecord", "ToggleStream", "SetCurrentProgramScene", "ToggleInputMute"],
        )


class HomelabAdapterTests(unittest.IsolatedAsyncioTestCase):
    def test_url_and_entity_security_validation(self):
        self.assertEqual(validate_http_url("https://ha.tail.ts.net/"), "https://ha.tail.ts.net")
        for bad in ("file:///etc/passwd", "ws://ha.local", "http://user:pw@ha.local", "http://ha\r\n"):
            with self.assertRaises(ValueError):
                validate_http_url(bad)
        self.assertEqual(validate_entity_id("light.studio_key", "light"), "light.studio_key")
        with self.assertRaises(ValueError):
            validate_entity_id("shell_command.reboot", "light")

    async def test_five_printers_progress_alert_lights_and_zero_idle_cost(self):
        activities = ActivityManager()
        calls = []

        def fake_fetch(method, path, token, body):
            calls.append((method, path, body))
            return []

        ha = HomelabAdapter(activities=activities, http_fetch=fake_fetch)

        # Disabled -> zero polls
        task = asyncio.create_task(ha.run_forever())
        await asyncio.sleep(0.03)
        self.assertEqual(calls, [])
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        # Configure enabled with token over HTTPS (authenticated non-loopback HTTP is strictly rejected)
        ha.configure({
            "homelab": True,
            "haUrl": "https://100.64.0.10:8123",
            "haToken": "ha-secret-token-xyz",
            "haUseKeyring": False,
        })
        self.assertNotIn("ha-secret-token-xyz", json.dumps(ha.snapshot()))

        sample_states = [
            # Printer 1: printing 78% 14m
            {"entity_id": "sensor.p1s_print_status", "state": "printing", "attributes": {"friendly_name": "P1S Print Status"}},
            {"entity_id": "sensor.p1s_print_progress", "state": "78", "attributes": {}},
            {"entity_id": "sensor.p1s_remaining_time", "state": "14", "attributes": {}},
            # Printer 2: filament error
            {"entity_id": "sensor.x1c_print_status", "state": "error", "attributes": {"friendly_name": "X1C Print Status"}},
            {"entity_id": "binary_sensor.x1c_print_error", "state": "on", "attributes": {"message": "AMS filament runout"}},
            # Printers 3, 4, 5: idle
            {"entity_id": "sensor.a1_print_status", "state": "idle", "attributes": {"friendly_name": "A1 Print Status"}},
            {"entity_id": "sensor.a1_mini_print_status", "state": "idle", "attributes": {"friendly_name": "A1 Mini Print Status"}},
            {"entity_id": "sensor.voron_print_status", "state": "idle", "attributes": {"friendly_name": "Voron Print Status"}},
            # Studio light & scene
            {"entity_id": "light.studio_key", "state": "on", "attributes": {"friendly_name": "Studio Key Light"}},
            {"entity_id": "scene.bar_stream", "state": "scening", "attributes": {"friendly_name": "Bar Stream"}},
            # Homelab health
            {"entity_id": "sensor.unraid_array_status", "state": "started", "attributes": {"friendly_name": "Unraid Array"}},
            {"entity_id": "binary_sensor.opnsense_wan_status", "state": "on", "attributes": {"friendly_name": "OPNsense WAN"}},
            {"entity_id": "sensor.tailscale_status", "state": "connected", "attributes": {"friendly_name": "Tailscale"}},
        ]
        snap = ha.apply_states(sample_states)
        self.assertEqual(len(snap["printers"]), 5)
        p1s = next(p for p in snap["printers"] if p["id"] == "p1s")
        self.assertEqual(p1s["label"], "P1S 78% · 14m")
        self.assertTrue(p1s["printing"])
        self.assertTrue(snap["health"]["healthy"])
        self.assertEqual(len(snap["lights"]), 2)

        # Error printer ranks above printing printer in ActivityManager
        acts = activities.snapshot()
        self.assertEqual([a["id"] for a in acts], ["homelab.printer.x1c", "homelab.printer.p1s"])
        self.assertEqual(acts[0]["tint"], "red")
        self.assertEqual(acts[1]["label"], "P1S 78% · 14m")
        self.assertAlmostEqual(acts[1]["progress"], 0.78)

        # Light toggle & scene activation call proper REST service payloads
        await ha.toggle_light("light.studio_key")
        await ha.activate_scene("scene.bar_stream")
        self.assertEqual(
            calls[-2:],
            [
                ("POST", "/api/services/light/toggle", {"entity_id": "light.studio_key"}),
                ("POST", "/api/services/scene/turn_on", {"entity_id": "scene.bar_stream"}),
            ],
        )


class DictationAdapterTests(unittest.IsolatedAsyncioTestCase):
    def test_rms_bar_normalization(self):
        # Silence -> all zeros
        silence = b"\x00\x00" * 800
        self.assertEqual(compute_rms_bars(silence), [0.0, 0.0, 0.0, 0.0, 0.0])

        # Loud sine wave -> 5 normalized bars strictly in (0, 1]
        samples = [int(14000 * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(800)]
        pcm = struct.pack(f"<{len(samples)}h", *samples)
        bars = compute_rms_bars(pcm)
        self.assertEqual(len(bars), 5)
        self.assertTrue(all(0.5 < b <= 1.0 for b in bars), bars)

    async def test_state_transitions_and_zero_idle_cost(self):
        activities = ActivityManager()
        adapter = DictationAdapter(activities=activities, which=lambda _n: None)

        task = asyncio.create_task(adapter.run_forever())
        await asyncio.sleep(0.03)
        self.assertIsNone(adapter._audio_proc)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        adapter.configure({"dictation": True, "audioMeter": False})
        adapter.update_state("listening", backend="superwhisper")
        self.assertEqual(activities.top_activity()["label"], "Listening")
        self.assertEqual(activities.top_activity()["tint"], "red")

        adapter.update_state("transcribing")
        self.assertEqual(activities.top_activity()["label"], "Transcribing")
        self.assertEqual(activities.top_activity()["tint"], "amber")

        adapter.update_state("done", snippet="Ship OmaPill v2 tonight")
        top = activities.top_activity()
        self.assertEqual(top["tint"], "green")
        self.assertEqual(top["sublabel"], "Ship OmaPill v2 tonight")
        self.assertEqual(top["ttl_sec"], 4.0)

        adapter.update_state("idle")
        self.assertEqual(activities.snapshot(), [])


class DropActionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_classification_and_media_capture_matcher(self):
        img = self.dir / "screenshot-20261213.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        stl = self.dir / "bracket.stl"
        stl.write_text("solid bracket\nendsolid bracket\n")
        txt = self.dir / "notes.txt"
        txt.write_text("hello")

        fake_which = lambda name: "/usr/bin/" + name if name in ("tesseract", "orca-slicer") else None

        res_img = classify_dropped_files([str(img)], which=fake_which)
        img_ids = {a["id"] for a in res_img["actions"]}
        self.assertIn("taildrop.send", img_ids)
        self.assertIn("taildrop.quick.x13", img_ids)
        self.assertIn("image.ocr", img_ids)
        self.assertIn("image.strip_compress", img_ids)
        self.assertNotIn("multi.zip_copy", img_ids)

        res_3d = classify_dropped_files([str(stl)], which=fake_which)
        ids_3d = {a["id"] for a in res_3d["actions"]}
        self.assertIn("print3d.open_slicer", ids_3d)
        self.assertIn("print3d.send_x13", ids_3d)
        self.assertNotIn("print3d.upload_printer", ids_3d)

        res_multi = classify_dropped_files([str(img), str(txt)], pinned_targets=["x13", "p14"], which=fake_which)
        self.assertIn("multi.zip_copy", {a["id"] for a in res_multi["actions"]})
        self.assertEqual(res_multi["pinnedTargets"], ["x13", "p14"])

        # Media capture matcher
        self.assertTrue(is_media_capture_file("screenshot-2026-12-13.png"))
        self.assertTrue(is_media_capture_file("/home/joe/Videos/recording-2026-12-13.mp4"))
        self.assertTrue(is_media_capture_file("recording-demo.mkv"))
        self.assertTrue(is_media_capture_file("recording-clip.webm"))
        self.assertFalse(is_media_capture_file("random-photo.png"))

    def test_security_validation_rejects_urls_and_bad_peers(self):
        for bad in ("https://example.com/a.png", "file://evil/tmp/a.png", "a\x00b"):
            with self.assertRaises(ValueError):
                validate_dropped_paths([bad])
        for bad_peer in ("-bad", "x13; rm -rf /", "peer with spaces", ""):
            with self.assertRaises(ValueError):
                validate_peer_name(bad_peer)

    async def test_taildrop_many_zip_bundle_exif_strip_ocr_and_slicer(self):
        f1 = self.dir / "a.txt"
        f2 = self.dir / "b.txt"
        sub = self.dir / "sub"
        sub.mkdir()
        f3 = sub / "a.txt"  # duplicate basename collision check
        f1.write_text("alpha")
        f2.write_text("beta")
        f3.write_text("gamma")

        runner = AsyncMock(return_value="recognized text")
        res = await send_taildrop_many([str(f1), str(f2), str(f3)], "p14", runner=runner)
        self.assertEqual(res["count"], 3)
        runner.assert_awaited_once_with(
            "tailscale", "file", "cp", "--", str(f1.resolve()), str(f2.resolve()), str(f3.resolve()), "p14:", timeout=600
        )

        # Real ZIP bundling
        out_dir = self.dir / "out"
        zip_res = await zip_and_copy_paths(
            [str(f1), str(f2), str(f3)],
            output_dir=out_dir,
            archive_name="bundle.zip",
            runner=runner,
            which=lambda name: "/usr/bin/wl-copy" if name == "wl-copy" else None,
        )
        archive = Path(zip_res["archive"])
        self.assertTrue(archive.is_file())
        with zipfile.ZipFile(archive, "r") as zf:
            names = sorted(zf.namelist())
            self.assertEqual(names, ["a-1.txt", "a.txt", "b.txt"])
            self.assertEqual(zf.read("a.txt"), b"alpha")
            self.assertEqual(zf.read("a-1.txt"), b"gamma")

        # Pure-stdlib PNG metadata stripper removes eXIf & tEXt chunks from a valid PNG
        import zlib
        def _png_chunk(ctype: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
            return struct.pack("!I", len(data)) + ctype + data + struct.pack("!I", crc)

        fake_png = (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + _png_chunk(b"eXIf", b"GPS-SECRET-DATA")
            + _png_chunk(b"tEXt", b"Author\x00Joe")
            + _png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
            + _png_chunk(b"IEND", b"")
        )
        png_path = self.dir / "shot.png"
        png_path.write_bytes(fake_png)
        cleaned = strip_image_metadata_bytes(fake_png, ".png")
        self.assertNotIn(b"GPS-SECRET-DATA", cleaned)
        self.assertNotIn(b"Author", cleaned)
        self.assertIn(b"IHDR", cleaned)

        strip_res = await strip_exif_and_compress(str(png_path), output_dir=out_dir, which=lambda _n: None)
        self.assertEqual(strip_res["method"], "stdlib")
        self.assertNotIn(b"GPS-SECRET-DATA", Path(strip_res["output"]).read_bytes())

        # OCR & Slicer invocation use list args cleanly
        runner.reset_mock()
        ocr_res = await ocr_image_to_clipboard(
            str(png_path),
            runner=runner,
            which=lambda name: "/usr/bin/" + name if name in ("tesseract", "wl-copy") else None,
        )
        self.assertEqual(ocr_res["text"], "recognized text")

        stl = self.dir / "part.3mf"
        stl.write_bytes(b"PK\x03\x04")
        runner.reset_mock()
        slicer_res = await open_in_slicer(
            [str(stl)],
            runner=runner,
            which=lambda name: "/usr/bin/orca-slicer" if name == "orca-slicer" else None,
        )
        self.assertEqual(slicer_res["slicer"], "orca-slicer")
        runner.assert_awaited_once_with("orca-slicer", "--", str(stl.resolve()), timeout=15, check=True)


class DeployInstallIntegrateTests(unittest.TestCase):
    def test_deploy_stage_stamp_dry_run_prune_and_doctor_skew(self):
        deploy = _load_script("omapill_deploy", "scripts/deploy.py")

        self.assertEqual(deploy.parse_hosts("local, x13 , p14,x13"), ["local", "x13", "p14"])
        with self.assertRaises(ValueError):
            deploy.parse_hosts("x13; rm -rf /")
        with self.assertRaises(ValueError):
            deploy.parse_hosts("-evil")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stage = deploy.build_stage(
                ROOT,
                tmp_path / "stage",
                git_sha="abc123456789",
                deployed_at="2026-12-13T05:00:00Z",
            )
            manifest = json.loads((stage / "manifest.json").read_text())
            self.assertEqual(manifest["gitSha"], "abc123456789")
            self.assertEqual(manifest["deployedAt"], "2026-12-13T05:00:00Z")
            self.assertFalse((stage / "tests").exists())
            self.assertFalse((stage / "preview.png").exists())

            # Dry run produces rsync --dry-run commands and never mutates destination
            fake_runner = MagicMock()
            local_res = deploy.deploy_host(
                "local", stage, dry_run=True, validate=True, restart=True, home=tmp_path, runner=fake_runner
            )
            remote_res = deploy.deploy_host(
                "x13", stage, dry_run=True, validate=True, restart=True, home=tmp_path, runner=fake_runner
            )
            fake_runner.assert_not_called()
            self.assertIn("--dry-run", local_res["commands"][0])
            self.assertIn("--delete", local_res["commands"][0])
            self.assertTrue(any("x13:~/" in " ".join(c) for c in remote_res["commands"]))

            # Backup pruning keeps last 3 managed backups and never touches unrelated entries
            backups = tmp_path / "backups"
            backups.mkdir()
            (backups / "keep-unrelated.txt").write_text("important")
            for i in range(6):
                d = backups / f"omapill-backup-20261213T00000{i}Z"
                (d / "plugin").mkdir(parents=True)
                (d / "plugin" / "manifest.json").write_text('{"id":"io.github.joemc1470.omapill","version":"2.0.0"}')
                os.utime(d, (1000 + i, 1000 + i))
            removed = deploy.prune_backups(backups, keep=3)
            self.assertEqual(len(removed), 3)
            remaining = sorted(p.name for p in backups.iterdir())
            self.assertEqual(
                remaining,
                [
                    "keep-unrelated.txt",
                    "omapill-backup-20261213T000003Z",
                    "omapill-backup-20261213T000004Z",
                    "omapill-backup-20261213T000005Z",
                ],
            )

            # Doctor detects version skew between local/x13 and p14
            local_manifest = tmp_path / deploy.PLUGIN_REL / "manifest.json"
            local_manifest.parent.mkdir(parents=True)
            local_manifest.write_text(json.dumps({"gitSha": "deadbeef1234", "deployedAt": "2026-12-13T05:00:00Z"}))

            def fake_ssh(cmd, **kwargs):
                host = cmd[cmd.index("--") + 1]
                sha = "deadbeef1234" if host == "x13" else "0000oldsha00"
                return MagicMock(returncode=0, stdout=json.dumps({"gitSha": sha, "deployedAt": "2026-12-12T01:00:00Z"}), stderr="")

            with patch.object(deploy, "current_git_sha", return_value="deadbeef1234"):
                report = deploy.run_doctor(["local", "x13", "p14"], home=tmp_path, runner=fake_ssh)
            self.assertFalse(report["inSync"])
            self.assertEqual(report["skewedHosts"], ["p14"])

    def test_integrate_resolves_stable_installed_path(self):
        integrate = _load_script("omapill_integrate", "scripts/integrate.py")
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            resolved = integrate.resolve_bin("omapill", home=fake_home)
            self.assertEqual(
                resolved,
                fake_home / ".config/omarchy/plugins/io.github.joemc1470.omapill/bin/omapill",
            )
            native = integrate.resolve_bin("omapill-native", home=fake_home)
            self.assertEqual(
                native,
                fake_home / ".config/omarchy/plugins/io.github.joemc1470.omapill/bin/omapill-native",
            )


if __name__ == "__main__":
    unittest.main()
