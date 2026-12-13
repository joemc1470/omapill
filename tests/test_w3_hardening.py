"""Wave 3 Pre-Ship Hardening regression tests covering ALL Astra & Carbon audit findings:
H-01..H-08, M-01..M-16, L-01..L-04, and Carbon MEDIUM-1/MEDIUM-2/LOW-1..LOW-5.
"""
from __future__ import annotations

import asyncio
import contextlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from omapill import calendar as cal_mod
from omapill import drop_actions
from omapill.activities import ActivityManager, ModeManager, apply_system_dnd
from omapill.adapters.dictation import DictationAdapter
from omapill.adapters.homelab import HomelabAdapter, validate_http_url
from omapill.adapters.obs import ObsAdapter
from omapill.adapters.ws_client import (
    OP_CONTINUATION,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    PONG_SENTINEL,
    AsyncWebSocketClient,
    WebSocketError,
    compute_accept_key,
    decode_frame,
    encode_frame,
)
from omapill.bridge import Bridge, _valid_shelf_layout
from omapill.common import CommandError, private_dir, rpc, runtime_dir, socket_path
from omapill.desktop import validate_screenshot_dir
from omapill.downloads import scan_media_captures
from omapill.inotify import IN_Q_OVERFLOW, InotifyWatcher, _EVENT_HEADER
from omapill.storage import SecretStore, Store

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_valid_png(*extra_chunks: tuple[bytes, bytes]) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + ctype + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", ihdr)]
    for ctype, data in extra_chunks:
        parts.append(chunk(ctype, data))
    parts.append(chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")))
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def _make_valid_jpeg(*extra_segments: tuple[int, bytes]) -> bytes:
    parts = [b"\xff\xd8"]
    # APP0 JFIF segment (preserved)
    app0_body = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    parts.append(b"\xff\xe0" + struct.pack("!H", len(app0_body) + 2) + app0_body)
    for marker, body in extra_segments:
        parts.append(bytes([0xFF, marker]) + struct.pack("!H", len(body) + 2) + body)
    # Minimal valid SOF0 frame header (1x1, 1 component)
    sof0_body = b"\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    parts.append(b"\xff\xc0" + struct.pack("!H", len(sof0_body) + 2) + sof0_body)
    # SOS + minimal entropy bytes + EOI
    parts.append(b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x11\x22\xff\xd9")
    return b"".join(parts)


class ClipboardStorageAndStartupTests(unittest.IsolatedAsyncioTestCase):
    """H-01, M-02, M-03, Carbon LOW-4."""

    async def test_h01_async_pin_load_keeps_sqlite_on_event_loop_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            key = b"k" * 32

            # Seed an encrypted pin into a real SQLite DB, then close it.
            s1 = Store(state_dir, key=key)
            s1.capture("text/plain", b"super secret pinned text" * 300)
            entry_id = s1.clipboard()[0]["id"]
            s1.pin(entry_id, True)
            s1.db.close()

            # Reopen with defer_pins=True on main thread and load via Bridge._load_pins_async()
            emitted = []
            s2 = Store(state_dir, key=key, defer_pins=True)
            bridge = Bridge(store=s2, emit=emitted.append)
            try:
                await bridge._load_pins_async()
                self.assertTrue(s2._pins_loaded)
                self.assertEqual(s2.clipboard_error, "")
                self.assertEqual(len(s2.clipboard()), 1)
                self.assertEqual(s2.clipboard()[0]["id"], entry_id)
                _, raw = s2.clip_bytes(entry_id)
                self.assertEqual(raw, b"super secret pinned text" * 300)
                # Verify clipboard status was published cleanly
                self.assertGreaterEqual(len(emitted), 1)
                # M-02: Loading pins MUST NOT create plaintext blob files on disk!
                self.assertEqual(list(s2.blob_dir.iterdir()), [])
            finally:
                s2.db.close()

    async def test_h01_locked_keyring_publishes_clipboard_error_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            s1 = Store(state_dir, key=b"z" * 32)
            s1.capture("text/plain", b"pinned item")
            s1.pin(s1.clipboard()[0]["id"], True)
            s1.db.close()

            fake_secrets = MagicMock()
            fake_secrets.get.return_value = None
            emitted = []
            s2 = Store(state_dir, key=None, secret_store=fake_secrets, defer_pins=True)
            bridge = Bridge(store=s2, emit=emitted.append)
            try:
                await bridge._load_pins_async()
                self.assertIn("Pinned history locked:", s2.clipboard_error)
                self.assertTrue(emitted)
                self.assertIn("Pinned history locked:", emitted[-1]["data"]["clipboardStatus"])
            finally:
                s2.db.close()

    def test_m02_m03_pinned_items_leave_no_plaintext_blobs_and_survive_eviction(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            store = Store(state_dir, key=b"m" * 32, blob_limit=2048)
            try:
                large_img = b"\x89PNG\r\n\x1a\n" + b"P" * 5000
                store.capture("image/png", large_img)
                eid = store.clipboard()[0]["id"]
                # Before pinning, large image has a temporary disk blob
                self.assertEqual(len(list(store.blob_dir.iterdir())), 1)

                # Pinning encrypts to SQLite, removes plaintext blob from disk, keeps in RAM
                store.pin(eid, True)
                self.assertEqual(list(store.blob_dir.iterdir()), [])
                self.assertEqual(store.clipboard()[0]["blobHash"], "")

                # Capture unpinned blobs that trigger eviction
                store.capture("text/plain", b"A" * 6000)
                store.capture("text/plain", b"B" * 6000)

                # Simulate RAM cache clear AND empty blob dir: decrypt-on-demand from SQLite must succeed!
                store._pin_payloads.clear()
                for p in list(store.blob_dir.iterdir()):
                    p.unlink()
                _, restored = store.clip_bytes(eid)
                self.assertEqual(restored, large_img)
            finally:
                store.db.close()

    def test_carbon_low4_secret_store_caches_none_misses(self):
        ss = SecretStore()
        with patch("omapill.storage.subprocess.run", return_value=MagicMock(returncode=1, stdout=b"")) as proc:
            self.assertIsNone(ss.get("google-calendar"))
            self.assertIsNone(ss.get("google-calendar"))
            self.assertEqual(proc.call_count, 1)
            ss.invalidate("google-calendar")
            self.assertIsNone(ss.get("google-calendar"))
            self.assertEqual(proc.call_count, 2)


class CredentialBoundaryTests(unittest.IsolatedAsyncioTestCase):
    """H-02, H-03."""

    def test_h02_no_redirects_for_homelab_and_calendar_and_https_enforcement(self):
        received_on_target = []

        class RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/leak")
                    self.end_headers()
                else:
                    received_on_target.append(self.headers.get("Authorization"))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            ha = HomelabAdapter()
            ha.configure({"homelab": True, "haUrl": base, "haToken": "secret-ha-tok", "haUseKeyring": False})
            with self.assertRaisesRegex(ValueError, "redirects are not allowed"):
                ha._default_http_request("GET", "/redirect", "secret-ha-tok")

            with self.assertRaisesRegex(ValueError, "redirects are not allowed"):
                cal_mod.request(base + "/redirect", token="secret-cal-tok")

            self.assertEqual(received_on_target, [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        # Non-loopback HTTP with credentials is ALWAYS strictly rejected (HTTPS-only non-loopback)
        self.assertEqual(validate_http_url("http://127.0.0.1:8123", has_credentials=True), "http://127.0.0.1:8123")
        self.assertEqual(validate_http_url("http://localhost:8123", has_credentials=True), "http://localhost:8123")
        self.assertEqual(validate_http_url("http://[::1]:8123", has_credentials=True), "http://[::1]:8123")
        self.assertEqual(validate_http_url("https://ha.example.com", has_credentials=True), "https://ha.example.com")

        for non_loopback_http in (
            "http://100.64.0.10:8123",
            "http://192.168.1.50:8123",
            "http://10.0.0.5:8123",
            "http://172.16.0.5:8123",
            "http://homeassistant.local:8123",
            "http://ha.tail.ts.net:8123",
            "http://8.8.8.8:8123",
            "http://ha.public-example.com:8123",
        ):
            with self.assertRaises(ValueError):
                validate_http_url(non_loopback_http, has_credentials=True)

        # Calendar rejects non-loopback HTTP
        with self.assertRaises(ValueError):
            cal_mod.request("http://www.googleapis.com/calendar/v3/test", token="secret")

    def test_h03_public_settings_allowlist_and_recursive_secret_stripping_and_obs_keyring(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config" / "omapill"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "settings.json").write_text(json.dumps({
                "welcome": False,
                "obsPassword": "top-secret-obs-pw",
                "password": "legacy-alias-obs-pw",
                "haToken": "top-secret-ha-tok",
                "token": "legacy-alias-ha-tok",
                "customApiKey": "leaked-api-key",
                "authCookie": "leaked-cookie",
                "haPrinters": [{"id": "p1", "name": "Bambu", "api_key": "nested-secret", "token": "nested-tok"}],
                "haHealthEntities": {"unraid": "sensor.unraid", "secret_token": "hidden"},
            }))
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "config")}):
                store = Store(Path(tmp) / "state", key=b"a" * 32)
                try:
                    bridge = Bridge(store=store, emit=lambda _m: None)
                    pub = bridge.snapshot()["settings"]
                    serialized = json.dumps(pub)
                    for secret in (
                        "top-secret-obs-pw",
                        "legacy-alias-obs-pw",
                        "top-secret-ha-tok",
                        "legacy-alias-ha-tok",
                        "leaked-api-key",
                        "leaked-cookie",
                        "nested-secret",
                        "nested-tok",
                        "hidden",
                    ):
                        self.assertNotIn(secret, serialized)
                    self.assertEqual(pub["haPrinters"], [{"id": "p1", "name": "Bambu"}])
                finally:
                    store.db.close()

        # OBS keyring option: never blocks configure() synchronously; resolves off-thread in _resolve_password()
        obs = ObsAdapter()
        with patch("omapill.adapters.obs.lookup_obs_password_from_keyring", return_value="keyring-obs-pw") as lk:
            obs.configure({"obs": True, "obsUrl": "ws://127.0.0.1:4455", "obsUseKeyring": True})
            lk.assert_not_called()
            resolved_pw = asyncio.run(obs._resolve_password(obs._config_gen))
            lk.assert_called_once()
            self.assertEqual(resolved_pw, "keyring-obs-pw")
            self.assertEqual(obs._password, "keyring-obs-pw")
            self.assertNotIn("keyring-obs-pw", json.dumps(obs.snapshot()))


class ActivityTrustAndRedactionTests(unittest.IsolatedAsyncioTestCase):
    """H-04, M-01, Carbon LOW-5."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_RUNTIME_DIR": str(self.home / "run"),
        })
        self.env.start()
        private_dir(runtime_dir())
        self.store = Store(self.home / "state", key=b"h" * 32)
        self.bridge = Bridge(store=self.store, emit=lambda _m: None)
        self.server = await asyncio.start_unix_server(self.bridge.handle, str(socket_path()))

    async def asyncTearDown(self):
        self.bridge.approvals.close()
        self.server.close()
        await self.server.wait_closed()
        for t in list(self.bridge.tasks):
            t.cancel()
        if self.bridge.tasks:
            await asyncio.gather(*self.bridge.tasks, return_exceptions=True)
        self.store.db.close()
        self.env.stop()
        self.tmp.cleanup()

    async def test_h04_socket_activities_cannot_hijack_internal_or_invoke_privileged_actions(self):
        # Seed trusted internal activity
        self.bridge.activities.set_activity({
            "id": "obs.live",
            "source": "obs",
            "label": "LIVE 00:05:00",
            "click_op": "obs.toggle_stream",
            "click_args": {},
        }, trusted=True)

        # Socket cannot claim reserved sources or IDs
        for payload in (
            {"id": "obs.live", "source": "external", "label": "Spoof"},
            {"id": "obs.fake", "source": "external", "label": "Spoof"},
            {"id": "homelab.printer.1", "source": "external", "label": "Spoof"},
            {"id": "ext.1", "source": "obs", "label": "Spoof"},
            {"id": "ext.2", "source": "homelab", "label": "Spoof"},
            {"id": "ext.3", "source": "dictation", "label": "Spoof"},
            {"id": "ext.4", "source": "internal", "label": "Spoof"},
        ):
            with self.assertRaises(RuntimeError):
                await rpc("activity.set", payload)

        # Socket cannot clear trusted activity or reserved source
        with self.assertRaises(RuntimeError):
            await rpc("activity.clear", {"id": "obs.live"})
        with self.assertRaises(RuntimeError):
            await rpc("activity.clear", {"source": "obs"})

        # Socket cannot bind privileged click_op
        for bad_op in ("obs.action", "obs.toggle_stream", "homelab.toggleLight", "settings.set", "drop.action", "mode.set"):
            with self.assertRaises(RuntimeError):
                await rpc("activity.set", {"id": "ext.bad", "label": "Click me", "click_op": bad_op, "click_args": {}})

        # Socket CAN bind read-only shelf.open or validated hex window.focus
        rec = await rpc("activity.set", {"id": "ext.nav", "label": "Open", "click_op": "shelf.open", "click_args": {"card": "files"}})
        self.assertFalse(rec["trusted"])

        # Client-supplied clickOp/clickArgs are IGNORED by activity.click (server resolves by ID only!)
        self.bridge.obs.toggle_record = AsyncMock()
        res = await self.bridge.dispatch(
            "activity.click",
            {"id": "ext.nav", "clickOp": "obs.toggle_record", "clickArgs": {"action": "toggleRecord"}},
        )
        self.assertEqual(res["action"], "shelf.open")
        self.bridge.obs.toggle_record.assert_not_awaited()

        # Unknown id with forged clickOp is ignored (never executes forged clickOp)
        res2 = await self.bridge.dispatch(
            "activity.click",
            {"id": "does.not.exist", "clickOp": "obs.toggle_record", "clickArgs": {}},
        )
        self.assertTrue(res2.get("ignored"))
        self.bridge.obs.toggle_record.assert_not_awaited()

    async def test_m01_redacted_socket_status_strips_approval_secrets(self):
        waiter = asyncio.create_task(rpc("approval.wait", {
            "provider": "Claude",
            "session": "secret-session-id",
            "title": "Bash",
            "cwd": "/home/joe/private-project",
            "details": {"tool": "Bash", "input": {"command": "cat ~/.ssh/id_ed25519"}, "diff": "SECRET DIFF"},
        }))
        for _ in range(50):
            if self.bridge.approvals.records():
                break
            await asyncio.sleep(0.01)
        try:
            sock_status = await rpc("status")
            self.assertEqual(sock_status["pendingApprovalsCount"], 1)
            self.assertEqual(len(sock_status["approvals"]), 1)
            item = sock_status["approvals"][0]
            self.assertEqual(set(item.keys()), {"id", "provider", "tool", "createdAt"})
            serialized = json.dumps(sock_status)
            for leaked in ("secret-session-id", "private-project", "id_ed25519", "SECRET DIFF"):
                self.assertNotIn(leaked, serialized)
            # Trusted UI channel still gets complete record
            trusted_rec = self.bridge.snapshot()["approvals"][0]
            self.assertEqual(trusted_rec["session"], "secret-session-id")
            self.assertIn("id_ed25519", trusted_rec["details"])
        finally:
            self.bridge.approvals.close()
            await waiter

    async def test_carbon_low5_legacy_taildrop_passes_double_dash(self):
        sample = self.home / "doc.txt"
        sample.write_text("hi")
        self.store.add_files([str(sample)])
        fid = self.store.files()[0]["id"]
        with patch("omapill.bridge.taildrop_targets", AsyncMock(return_value=[{"id": "100.64.0.10", "name": "X13"}])), \
             patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            await self.bridge.dispatch("taildrop.sendPath", {"file": str(sample), "target": "100.64.0.10"})
            self.assertEqual(runner.await_args.args[:4], ("tailscale", "file", "cp", "--"))
            runner.reset_mock()
            await self.bridge.dispatch("taildrop.send", {"id": fid, "target": "100.64.0.10"})
            self.assertEqual(runner.await_args.args[:4], ("tailscale", "file", "cp", "--"))


class DropActionsHardeningTests(unittest.IsolatedAsyncioTestCase):
    """H-05, M-10, M-11."""

    async def test_h05_m10_m11_exclusive_output_symlink_safety_caps_and_fail_closed_exif(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            out_dir.mkdir()
            canary = root / "canary.txt"
            canary.write_text("DO NOT OVERWRITE")

            # Valid PNG & JPEG with metadata
            png = root / "photo.png"
            png.write_bytes(_make_valid_png((b"eXIf", b"GPS-42"), (b"iTXt", b"secret")))
            jpg = root / "photo.jpg"
            jpg.write_bytes(_make_valid_jpeg((0xE1, b"Exif\x00\x00GPS"), (0xFE, b"comment")))

            # Pre-plant destination symlink at photo-clean.png -> canary!
            evil_link = out_dir / "photo-clean.png"
            evil_link.symlink_to(canary)

            res1 = await drop_actions.strip_exif_and_compress(str(png), output_dir=out_dir, which=lambda _n: None)
            self.assertEqual(canary.read_text(), "DO NOT OVERWRITE")
            self.assertNotEqual(Path(res1["output"]), evil_link)
            self.assertTrue(Path(res1["output"]).name.startswith("photo-clean-1"))
            self.assertNotIn(b"GPS-42", Path(res1["output"]).read_bytes())

            # Second run must not overwrite res1 output either
            res2 = await drop_actions.strip_exif_and_compress(str(png), output_dir=out_dir, which=lambda _n: None)
            self.assertNotEqual(res1["output"], res2["output"])

            # JPEG strip removes APP1 + COM and keeps valid JPEG
            res_jpg = await drop_actions.strip_exif_and_compress(str(jpg), output_dir=out_dir, which=lambda _n: None)
            cleaned_jpg = Path(res_jpg["output"]).read_bytes()
            self.assertNotIn(b"GPS", cleaned_jpg)
            self.assertNotIn(b"comment", cleaned_jpg)
            self.assertTrue(cleaned_jpg.startswith(b"\xff\xd8"))

            # M-11: WebP without external tools MUST fail closed (raise ValueError, no output file!)
            webp = root / "img.webp"
            webp.write_bytes(b"RIFF\x10\x00\x00\x00WEBPVP8X\x00\x00\x00\x00EXIF-SECRET")
            with self.assertRaises(ValueError):
                await drop_actions.strip_exif_and_compress(str(webp), output_dir=out_dir, which=lambda _n: None)
            self.assertFalse((out_dir / "img-clean.webp").exists())

            # M-11: Malformed PNG and JPEG MUST fail closed
            bad_png = root / "broken.png"
            bad_png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\xffIHDRshort")
            with self.assertRaises(ValueError):
                await drop_actions.strip_exif_and_compress(str(bad_png), output_dir=out_dir, which=lambda _n: None)

            bad_jpg = root / "broken.jpg"
            bad_jpg.write_bytes(b"\xff\xd8\xff\xe1\x00\x50truncated")
            with self.assertRaises(ValueError):
                await drop_actions.strip_exif_and_compress(str(bad_jpg), output_dir=out_dir, which=lambda _n: None)

            # H-05: ZIP refuses symlink overwrite and never overwrites existing archive
            f1 = root / "a.txt"
            f2 = root / "b.txt"
            f1.write_text("111111")
            f2.write_text("222222")
            zip_link = out_dir / "bundle.zip"
            zip_link.symlink_to(canary)
            z1 = drop_actions.create_zip_bundle([str(f1), str(f2)], output_dir=out_dir, archive_name="bundle.zip")
            z2 = drop_actions.create_zip_bundle([str(f1), str(f2)], output_dir=out_dir, archive_name="bundle.zip")
            self.assertEqual(canary.read_text(), "DO NOT OVERWRITE")
            self.assertNotEqual(z1, z2)
            self.assertTrue(z1.is_file() and z2.is_file())

            # M-10: Aggregate ZIP size cap and image size cap enforced
            with self.assertRaisesRegex(ValueError, "exceed maximum ZIP size"):
                drop_actions.create_zip_bundle([str(f1), str(f2)], output_dir=out_dir, max_total_bytes=5)
            with patch.object(drop_actions, "MAX_IMAGE_BYTES", 8):
                with self.assertRaisesRegex(ValueError, "exceeds maximum size"):
                    await drop_actions.strip_exif_and_compress(str(png), output_dir=out_dir, which=lambda _n: None)


class DeployHardeningTests(unittest.TestCase):
    """H-06, H-07, M-15, M-16, Carbon MEDIUM-1."""

    def setUp(self):
        self.deploy = _load_script("omapill_deploy_w3", "scripts/deploy.py")

    def test_h07_strict_host_validation_and_ssh_double_dash(self):
        for bad in ("-evil", "-oProxyCommand=id@x13", "user@-x13", "1user@x13", "bad host", "@x13", "x13@"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.deploy.validate_host(bad)
            with self.subTest(bad_doctor=bad), self.assertRaises(ValueError):
                self.deploy.run_doctor([bad])

        for good in ("local", "x13", "p14", "joe@x13", "joe_dev@p14.tail.ts.net"):
            self.assertEqual(self.deploy.validate_host(good), good)

        # Verify "--" precedes host in BOTH deploy and doctor SSH commands
        res = self.deploy.deploy_host("joe@x13", ROOT, dry_run=True, validate=True, restart=True)
        for cmd in res["commands"]:
            if cmd[0] == "ssh":
                dash_idx = cmd.index("--")
                self.assertEqual(cmd[dash_idx + 1], "joe@x13")

        captured = []

        def fake_ssh(cmd, **kwargs):
            captured.append(cmd)
            return MagicMock(returncode=0, stdout=json.dumps({"gitSha": "abc", "deployedAt": "now"}), stderr="")

        self.deploy.run_doctor(["joe@x13"], runner=fake_ssh)
        self.assertEqual(captured[0][captured[0].index("--") + 1], "joe@x13")

    def test_dry_run_creates_zero_temp_dirs(self):
        env = dict(os.environ, TMPDIR="/nonexistent-readonly-tmp-omapill-test")
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/deploy.py"), "--dry-run", "--validate", "--hosts", "local,x13,p14"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("[planned] local", proc.stdout)
        self.assertIn("[planned] x13", proc.stdout)
        self.assertIn("[planned] p14", proc.stdout)

    def test_h06_m15_m16_transactional_local_deploy_backup_validation_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            live = home / self.deploy.PLUGIN_REL
            (live / "omapill").mkdir(parents=True)
            (live / "manifest.json").write_text(json.dumps({"id": "io.github.joemc1470.omapill", "version": "1.0.0", "gitSha": "oldsha000000"}))
            (live / "marker.txt").write_text("v1-live")

            stage = home / "stage"
            self.deploy.build_stage(ROOT, stage, git_sha="newsha111111", deployed_at="2026-12-13T06:00:00Z")

            def copy_rsync(cmd, **kwargs):
                if cmd[0] == "rsync":
                    src = Path(cmd[-2].rstrip("/"))
                    dst = Path(cmd[-1].rstrip("/"))
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst)
                    return MagicMock(returncode=0, stdout="", stderr="")
                if cmd[0] == "omarchy":
                    return MagicMock(returncode=0, stdout="", stderr="")
                if cmd[0] in ("omarchy-shell", "omarchy-restart-shell"):
                    return MagicMock(returncode=1, stdout="", stderr="shell not running")
                return MagicMock(returncode=0, stdout="", stderr="")

            # 1. Compilation failure aborts BEFORE touching live
            with patch.object(self.deploy.compileall, "compile_dir", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "compilation failed"):
                    self.deploy.deploy_host("local", stage, home=home, runner=copy_rsync)
            self.assertEqual((live / "marker.txt").read_text(), "v1-live")

            # 2. --validate fails when omarchy CLI is missing (live untouched!)
            with patch.object(self.deploy.shutil, "which", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "omarchy CLI not found"):
                    self.deploy.deploy_host("local", stage, validate=True, home=home, runner=copy_rsync)
            self.assertEqual((live / "marker.txt").read_text(), "v1-live")

            # 3. --require-reload failure rolls back live atomically to v1!
            with patch.object(self.deploy.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("omarchy", "omarchy-shell") else None):
                with self.assertRaisesRegex(RuntimeError, "shell not running"):
                    self.deploy.deploy_host("local", stage, validate=True, restart=True, require_reload=True, home=home, runner=copy_rsync)
            self.assertEqual((live / "marker.txt").read_text(), "v1-live")

            # 4. Reload failure reports truthful status="reload_failed" (NOT "deployed") while preserving backup & new files
            with patch.object(self.deploy.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("omarchy", "omarchy-shell") else None):
                res = self.deploy.deploy_host("local", stage, validate=True, restart=True, require_reload=False, home=home, runner=copy_rsync)
            self.assertEqual(res["status"], "reload_failed")
            self.assertFalse(res["reloaded"])
            self.assertIn("shell not running", res["reload_note"])
            self.assertIsNotNone(res["backup"])
            backup_path = Path(res["backup"])
            self.assertEqual(backup_path.stat().st_mode & 0o777, 0o700)
            self.assertEqual((backup_path / "plugin" / "marker.txt").read_text(), "v1-live")
            self.assertEqual(json.loads((live / "manifest.json").read_text())["gitSha"], "newsha111111")

            # 5. M-16: keep_backups < 1 rejected everywhere; unrelated files untouched; legacy <ts>/plugin/manifest.json pruned
            with self.assertRaises(ValueError):
                self.deploy.validate_keep_backups(0)
            with self.assertRaises(ValueError):
                self.deploy.prune_backups(home / self.deploy.BACKUPS_REL, keep=0)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                self.deploy.main(["--dry-run", "--keep-backups", "0"])

            bdir = home / self.deploy.BACKUPS_REL
            (bdir / "my-notes.txt").write_text("keep")
            (bdir / "random-dir").mkdir()
            legacy = bdir / "1700000000000000000"
            (legacy / "plugin").mkdir(parents=True)
            (legacy / "plugin" / "manifest.json").write_text('{"id":"io.github.joemc1470.omapill","version":"1.0.0"}')
            os.utime(legacy, (100, 100))
            self.deploy.prune_backups(bdir, keep=1)
            self.assertTrue((bdir / "my-notes.txt").is_file())
            self.assertTrue((bdir / "random-dir").is_dir())
            self.assertFalse(legacy.exists())


class RuntimeAdaptersAndWatchersTests(unittest.IsolatedAsyncioTestCase):
    """M-04, M-05, M-06, M-07, M-08, M-09, M-14, L-01, L-02, L-03."""

    async def test_m04_dictation_fail_closed_meter_toggle_and_reap(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text(json.dumps({"state": "listening", "backend": "superwhisper"}))
            acts = ActivityManager()
            da = DictationAdapter(activities=acts, which=lambda _n: None)
            da._poll_interval = 0.02
            da.configure({"dictation": True, "dictationStateFile": str(state_file), "dictationAudioMeter": True})

            task = asyncio.create_task(da.run_forever())
            try:
                for _ in range(30):
                    if da.state["state"] == "listening":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(da.state["state"], "listening")

                # Toggling dictationAudioMeter=False while dictationEnabled=True stops meter & zeros bars
                da.state["bars"] = [0.5, 0.6, 0.7, 0.8, 0.9]
                fake_proc = MagicMock(returncode=None)
                da._audio_proc = fake_proc
                da.configure({"dictation": True, "dictationStateFile": str(state_file), "dictationAudioMeter": False})
                fake_proc.terminate.assert_called_once()
                self.assertEqual(da.state["bars"], [0.0] * 5)

                # Removing state file while listening MUST fail closed -> idle!
                state_file.unlink()
                for _ in range(30):
                    if da.state["state"] == "idle":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(da.state["state"], "idle")
                self.assertFalse(da.state["recording"])
                self.assertEqual(acts.snapshot(), [])
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        # _reap_proc ALWAYS awaits proc.wait() after kill()
        class StubbornProc:
            returncode = None
            killed = False
            waited_after_kill = False

            def terminate(self):
                pass

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                if not self.killed:
                    await asyncio.sleep(10)
                self.waited_after_kill = True
                return -9

        proc = StubbornProc()
        await DictationAdapter._reap_proc(proc, timeout=0.02)
        self.assertTrue(proc.killed)
        self.assertTrue(proc.waited_after_kill)

    async def test_m05_inotify_survives_atomic_replace_promotes_ancestors_and_recovers_overflow(self):
        loop = asyncio.get_running_loop()
        overflows = []
        watcher = InotifyWatcher(loop, on_overflow=lambda: overflows.append(True))
        if not watcher.available:
            self.skipTest("inotify unavailable")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = Path(tmp) / "settings.json"
                cfg.write_text('{"v": 1}')
                hits = []
                watcher.watch_target(cfg, lambda p, m, n: hits.append((p, m, n)), is_dir=False)

                # Multiple atomic os.replace() swaps must keep firing!
                for i in range(2, 5):
                    t = cfg.with_name(f"settings.json.tmp.{i}")
                    t.write_text(json.dumps({"v": i}))
                    os.replace(t, cfg)
                    await asyncio.sleep(0.05)
                self.assertGreaterEqual(len(hits), 3)

                # Ancestor promotion when missing directory is created
                nested_dir = Path(tmp) / "newsub" / "deep"
                nested_hits = []
                watcher.watch_target(nested_dir, lambda p, m, n: nested_hits.append((p, n)), is_dir=True)
                nested_dir.mkdir(parents=True)
                await asyncio.sleep(0.05)
                (nested_dir / "file.json").write_text("{}")
                await asyncio.sleep(0.05)
                self.assertTrue(nested_hits)

                # Simulated IN_Q_OVERFLOW fires overflow callback AND all target callbacks
                before = len(hits)
                watcher._dispatch_events(_EVENT_HEADER.pack(-1, IN_Q_OVERFLOW, 0, 0))
                self.assertEqual(len(overflows), 1)
                self.assertGreater(len(hits), before)
        finally:
            watcher.close()

    async def test_m06_continuous_dirty_events_do_not_starve_full_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "state", key=b"p" * 32)
            bridge = Bridge(store=store, emit=lambda _m: None)
            bridge.poll_interval = 0.08
            sys_calls = 0

            async def fake_sys():
                nonlocal sys_calls
                sys_calls += 1
                return {"volume": None, "brightness": 50, "battery": None}

            async def fake_windows():
                return []

            with patch("omapill.bridge.system_status", side_effect=fake_sys), \
                 patch("omapill.bridge.agent_windows", side_effect=fake_windows), \
                 patch("omapill.bridge.usage_records", return_value=[]), \
                 patch("omapill.bridge.pods_status", return_value=None):
                poll_task = asyncio.create_task(bridge.poll())
                try:
                    # Spam unrelated "windows" events every 15ms for ~220ms (> 2 poll_intervals)
                    for _ in range(15):
                        bridge.mark_dirty("windows")
                        await asyncio.sleep(0.015)
                    self.assertGreaterEqual(sys_calls, 2, "Periodic system refresh was starved by continuous events")
                finally:
                    poll_task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await poll_task
                    store.db.close()

    async def test_m07_obs_heartbeat_ping_and_premature_eof_backoff(self):
        pings = []

        class QuietFakeWS:
            def __init__(self, url, timeout=10.0):
                self.closed = False
                self._step = 0

            async def connect(self):
                pass

            async def send_json(self, obj):
                pass

            async def send_ping(self, payload=b""):
                pings.append(payload)

            async def recv_json(self, timeout=None, *, return_on_pong=False):
                self._step += 1
                if self._step == 1:
                    return {"op": 0, "d": {"rpcVersion": 1}}
                if self._step == 2:
                    return {"op": 2, "d": {}}
                if self._step == 3:
                    raise asyncio.TimeoutError()
                if self._step == 4 and return_on_pong:
                    return PONG_SENTINEL
                return None  # clean EOF

            async def close(self):
                self.closed = True

        obs = ObsAdapter(ws_factory=QuietFakeWS)
        obs._heartbeat_interval = 0.02
        obs._pong_timeout = 0.05
        obs.configure({"obs": True, "obsUrl": "ws://127.0.0.1:4455"})
        await obs._connect_and_listen()
        self.assertEqual(pings, [b"omapill"])

        # Premature clean EOF triggers backoff sleep (not tight spin)
        sleeps = []
        attempts = 0
        done_evt = asyncio.Event()
        real_sleep = asyncio.sleep

        async def fake_sleep(s):
            sleeps.append(s)
            await real_sleep(0)

        async def fake_connect():
            nonlocal attempts
            attempts += 1
            if attempts >= 3:
                obs.configure({"obs": False})
                done_evt.set()
            return 0.05  # < STABLE_CONNECTION_SECONDS

        obs._connect_and_listen = fake_connect
        obs.configure({"obs": True, "obsUrl": "ws://127.0.0.1:4455"})
        with patch("omapill.adapters.obs.asyncio.sleep", side_effect=fake_sleep):
            task = asyncio.create_task(obs.run_forever())
            await asyncio.wait_for(done_evt.wait(), timeout=2.0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(sleeps[:2], [1.0, 2.0])

    async def test_m08_ws_client_control_frame_upgrade_and_fragment_limits(self):
        # Fragmented control frame rejected
        with self.assertRaises(WebSocketError):
            decode_frame(encode_frame(OP_PING, b"hi", fin=False, mask=False))
        # Control frame > 125 bytes rejected
        with self.assertRaises(WebSocketError):
            decode_frame(encode_frame(OP_PING, b"x" * 126, fin=True, mask=False))
        # Non-zero RSV bit rejected
        bad_rsv = bytes([0xC0 | OP_TEXT, 0x00])
        with self.assertRaises(WebSocketError):
            decode_frame(bad_rsv)

        # Missing Upgrade: websocket header rejected during handshake
        async def bad_upgrade_server(reader, writer):
            req = await reader.readuntil(b"\r\n\r\n")
            key = next(line.split(":", 1)[1].strip() for line in req.decode().splitlines() if line.lower().startswith("sec-websocket-key:"))
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {compute_accept_key(key)}\r\n\r\n"
            )
            writer.write(resp.encode())
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        srv = await asyncio.start_server(bad_upgrade_server, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            ws = AsyncWebSocketClient(f"ws://127.0.0.1:{port}/", timeout=2.0)
            with self.assertRaisesRegex(WebSocketError, "Upgrade: websocket"):
                await ws.connect()
        finally:
            srv.close()
            await srv.wait_closed()

        # Fragment count limit enforced
        reader = asyncio.StreamReader()
        reader.feed_data(encode_frame(OP_TEXT, b"a", fin=False, mask=False))
        for _ in range(5):
            reader.feed_data(encode_frame(OP_CONTINUATION, b"b", fin=False, mask=False))
        reader.feed_data(encode_frame(OP_CONTINUATION, b"c", fin=True, mask=False))
        client = AsyncWebSocketClient("ws://127.0.0.1:4455", max_fragments=3)
        client._reader = reader
        client._writer = MagicMock()
        client._closed = False
        with self.assertRaisesRegex(WebSocketError, "fragment count"):
            await client.recv(timeout=2.0)

    async def test_m09_config_gen_discards_stale_homelab_and_plexamp_results(self):
        gate = threading.Event()
        started = threading.Event()

        def slow_fetch(method, path, token, body):
            started.set()
            gate.wait(timeout=2.0)
            return [{"entity_id": "light.studio_key", "state": "on", "attributes": {"friendly_name": "Key"}}]

        ha = HomelabAdapter(http_fetch=slow_fetch)
        ha.configure({"homelab": True, "haUrl": "https://ha.local", "haToken": "tok", "haUseKeyring": False})
        poll_task = asyncio.create_task(ha.poll_once())
        await asyncio.to_thread(started.wait, 1.0)
        # Disable while poll is in flight
        ha.configure({"homelab": False})
        gate.set()
        await poll_task
        self.assertFalse(ha.state["enabled"])
        self.assertFalse(ha.state["connected"])
        self.assertEqual(ha.state["lights"], [])

    async def test_m14_meeting_proximity_single_dnd_sync_and_dnd_applied_truth(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "state", key=b"d" * 32)
            bridge = Bridge(store=store, emit=lambda _m: None)
            try:
                dnd_calls = []
                bridge.modes._dnd_handler = lambda flag: (dnd_calls.append(flag) or False)

                # Manual mode.set calls sync_dnd ONCE (no duplicate) and reports dndApplied=False truthfully
                res = await bridge.dispatch("mode.set", {"mode": "streaming"})
                self.assertEqual(dnd_calls, [True])
                self.assertTrue(res["dnd"])
                self.assertFalse(res["dndApplied"])

                # Reset to coding, then simulate calendar refresh with meeting starting in 60s
                bridge.modes._dnd_handler = lambda flag: (dnd_calls.append(flag) or True)
                await bridge.dispatch("mode.set", {"mode": "coding"})
                now = time.time()
                fake_cal = MagicMock()
                fake_cal.calendars.return_value = [{"id": "primary", "name": "Work", "color": "#fff", "writable": True}]
                fake_cal.events.return_value = [{
                    "key": "k1", "id": "e1", "title": "Standup", "allDay": False,
                    "start": now + 60, "end": now + 1860, "startDate": None, "endDate": None,
                    "calendarId": "primary", "calendar": "Work", "color": "#fff", "location": "",
                    "join": "", "link": "", "reminders": [], "recurring": False,
                }]
                fake_cal.can_write.return_value = True
                bridge._calendar = lambda: fake_cal
                await bridge.refresh_calendar(force_meta=True)
                self.assertEqual(bridge.modes.current, "meeting")
                self.assertTrue(bridge.modes.auto_active)
                self.assertEqual(bridge.modes.auto_source, "calendar")

                # Omarchy notifications IPC DND probe
                fake_shell = Path(tmp) / "shell"
                (fake_shell / "plugins" / "notifications").mkdir(parents=True)
                (fake_shell / "plugins" / "notifications" / "Service.qml").write_text("// stub")
                runner = AsyncMock(return_value="on\n")
                applied = await apply_system_dnd(
                    True,
                    runner=runner,
                    which=lambda n: "/usr/bin/qs" if n == "qs" else None,
                    shell_path=fake_shell,
                )
                self.assertTrue(applied)
                runner.assert_awaited_once_with(
                    "qs", "-p", str(fake_shell), "ipc", "call", "notifications", "setDnd", "on",
                    timeout=5, check=False,
                )
            finally:
                for t in list(bridge.tasks):
                    t.cancel()
                if bridge.tasks:
                    await asyncio.gather(*bridge.tasks, return_exceptions=True)
                store.db.close()

    async def test_l01_l02_l03_screenshot_dir_symlink_pango_escape_and_picker_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            shots = home / "Shots"
            shots.mkdir()
            outside = home / "outside.png"
            outside.write_bytes(b"secret")
            (shots / "screenshot-escape.png").symlink_to(outside)
            good_shot = shots / "screenshot-ok.png"
            good_shot.write_bytes(b"ok")
            reg_file = home / "not-a-dir"
            reg_file.write_text("file")

            with patch.dict(os.environ, {"HOME": str(home)}):
                self.assertEqual(validate_screenshot_dir(str(shots)), str(shots.resolve()))
                for bad in ("relative/path", str(home / "does-not-exist"), str(reg_file)):
                    with self.assertRaises(ValueError):
                        validate_screenshot_dir(bad)

            found = scan_media_captures(shots)
            self.assertIn(str(good_shot), found)
            self.assertNotIn(str(shots / "screenshot-escape.png"), found)

            # L-02: Pango markup escaped in notify-send
            store = Store(home / "state", key=b"e" * 32)
            bridge = Bridge(store=store, emit=lambda _m: None)
            try:
                now = time.time()
                item = {
                    "event": {
                        "title": "<b>Fake & Alert</b>",
                        "allDay": False,
                        "start": now + 60,
                        "end": now + 660,
                        "startDate": None,
                        "calendar": "<span color='red'>Cal</span>",
                        "location": "<a href='x'>Room & 1</a>",
                        "color": "#fcb55b",
                        "join": "",
                        "link": "",
                    }
                }
                with patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
                    await bridge.notify(item, now)
                args = runner.await_args.args
                sep = args.index("--")
                self.assertEqual(args[sep + 1], "&lt;b&gt;Fake &amp; Alert&lt;/b&gt;")
                self.assertIn("&lt;span color='red'&gt;Cal&lt;/span&gt;", args[sep + 2])
                self.assertIn("&lt;a href='x'&gt;Room &amp; 1&lt;/a&gt;", args[sep + 2])

                # L-03: picker distinguishes cancel (exit 1 empty stderr) from real failure (exit 1/2 with stderr)
                with patch("omapill.bridge.shutil.which", side_effect=lambda x: "/usr/bin/zenity" if x == "zenity" else None):
                    with patch("omapill.bridge.run", AsyncMock(side_effect=CommandError("zenity failed", returncode=1, stdout="", stderr=""))):
                        cancel_res = await bridge.dispatch("files.pick", {"target": "teleprompter"})
                        self.assertTrue(cancel_res["cancelled"])
                    with patch("omapill.bridge.run", AsyncMock(side_effect=CommandError("Gtk-WARNING: cannot open display", returncode=1, stdout="", stderr="Gtk-WARNING: cannot open display"))):
                        with self.assertRaisesRegex(RuntimeError, "cannot open display"):
                            await bridge.dispatch("files.pick", {"target": "teleprompter"})
            finally:
                store.db.close()


class QmlHardeningContractTests(unittest.TestCase):
    """H-08, M-12, M-13, L-03 (QML), L-04, Carbon MEDIUM-2, LOW-2."""

    def test_h08_card_controls_uses_pipewire_for_both_sizes(self):
        src = (ROOT / "CardControls.qml").read_text()
        self.assertIn("import Quickshell.Services.Pipewire", src)
        self.assertIn("PwObjectTracker", src)
        self.assertIn("Pipewire.defaultAudioSink", src)
        self.assertIn("volumeAvailable", src)
        self.assertIn("sinkAudio.volume", src)
        self.assertIn("sinkAudio.muted", src)
        self.assertNotIn("enabled: !!card.sys.volume", src)

    def test_m12_shelf_one_unit_arrow_swap_snaps_to_origin_and_passes_python_validator(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (ROOT / "Shelf.qml").read_text()

        def extract(marker: str) -> str:
            i = src.index(marker) + len(marker) - 1
            depth, j = 0, i
            while True:
                if src[j] == "{":
                    depth += 1
                elif src[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            return src[i + 1 : j]

        script = (
            "const sizeUnits = {s:{w:1,h:1}, m:{w:2,h:1}, l:{w:2,h:2}, w:{w:4,h:1}};\n"
            "const allowedSizes = {nowplaying:['s','m','w'], focus:['s','m'], meetings:['l']};\n"
            "const defaultSize = {nowplaying:'m', focus:'m', meetings:'l'};\n"
            "const gap = 10, cardHeight = 184, unitWidth = 175;\n"
            "let cards = ['nowplaying', 'focus'], selected = ['nowplaying', 'focus'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], focus: [2, 0, 'm']};\n"
            "let savedLayout = null;\n"
            "function setting(k, v) { savedLayout = v; }\n"
            f"function sizeOf(id) {{{extract('function sizeOf(id) {')}}}\n"
            f"function unitsOf(id) {{{extract('function unitsOf(id) {')}}}\n"
            f"let placed = (function() {{{extract('readonly property var placed: {')}}})();\n"
            f"function slotOf(id) {{{extract('function slotOf(id) {')}}}\n"
            f"function fitsAt(id, col, row) {{{extract('function fitsAt(id, col, row) {')}}}\n"
            f"function saveLayout(next) {{{extract('function saveLayout(next) {')}}}\n"
            f"function canMove(id, dcol, drow) {{{extract('function canMove(id, dcol, drow) {')}}}\n"
            f"function moveTo(id, dcol, drow) {{{extract('function moveTo(id, dcol, drow) {')}}}\n"
            "moveTo('nowplaying', 1, 0);\n"
            "console.log(JSON.stringify(savedLayout));\n"
        )
        res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
        saved = json.loads(res.stdout)
        self.assertEqual(saved["nowplaying"], [2, 0, "m"])
        self.assertEqual(saved["focus"], [0, 0, "m"])
        self.assertTrue(_valid_shelf_layout(saved))

        # Carbon LOW-2: wide card clamps wantedSize to "m" when cols < 4
        self.assertIn('(s === "w" && root.cols < 4) ? "m" : s', src)

    def test_m13_dropzones_aligned_extensions_strip_tile_and_rpc_callback_feedback(self):
        src = (ROOT / "DropZones.qml").read_text()
        for bad_ext in ('".bmp"', '".gif"', '".step"'):
            self.assertNotIn(bad_ext, src)
        self.assertIn('"strip_compress"', src)
        self.assertIn("Strip EXIF", src)
        self.assertIn("function onActionResult", src)
        self.assertIn("function onActionFailed", src)
        self.assertIn("pendingOp", src)

    def test_l03_l04_m02_teleprompter_clipboard_and_service_timeout(self):
        tp = (ROOT / "CardTeleprompter.qml").read_text()
        self.assertIn('s.startsWith("file://")', tp)

        clip = (ROOT / "CardClipboard.qml").read_text()
        self.assertNotIn("Recent entries stay in memory.", clip)
        self.assertIn("temp cache", clip)

        svc = (ROOT / "Service.qml").read_text()
        self.assertIn("pendingDeadlines", svc)
        self.assertIn("expireStalePending", svc)
        self.assertIn("pendingTimeoutTimer", svc)
        self.assertIn("running: root.hasPending", svc)


if __name__ == "__main__":
    unittest.main()
