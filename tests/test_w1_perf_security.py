"""Wave 1 (`w1-backend-perf`) tests: event-driven perf, disk-backed clipboard, keyring cache, and security hardening."""
from __future__ import annotations

import asyncio
import base64
import fcntl
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from omapill.approvals import Approvals
from omapill.bridge import Bridge, SOCKET_ALLOWED_OPS, _terminate_proc
from omapill.calendar import Calendar, normalize_events
from omapill.common import local_file, private_dir, runtime_dir, socket_path
from omapill.desktop import (
    agent_windows,
    classify_agent_process,
    hyprland_clients,
    scan_proc_agents,
    system_status,
    validate_screenshot_dir,
)
from omapill.inotify import InotifyWatcher
from omapill.plexamp import verify_local_plexamp
from omapill.storage import CLIPBOARD_BLOB_LIMIT, CLIPBOARD_PREVIEW_MAX, SecretStore, Store


async def _socket_call(bridge: Bridge, op: str, data=None) -> dict:
    reader = asyncio.StreamReader()
    reader.feed_data(json.dumps({"op": op, "data": data or {}}).encode() + b"\n")
    writer = MagicMock(drain=AsyncMock(), wait_closed=AsyncMock())
    await bridge.handle(reader, writer)
    return json.loads(writer.write.call_args.args[0])


class UnixSocketAllowlistTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(
            os.environ,
            {
                "XDG_RUNTIME_DIR": self.tmp.name,
                "XDG_CONFIG_HOME": self.tmp.name + "/config",
                "XDG_STATE_HOME": self.tmp.name + "/state",
            },
        )
        self.env.start()
        self.store = Store(Path(self.tmp.name) / "state", key=b"k" * 32)
        self.bridge = Bridge(self.store, emit=lambda _: None)

    async def asyncTearDown(self):
        self.bridge.approvals.close()
        self.store.db.close()
        self.env.stop()
        self.tmp.cleanup()

    async def test_privileged_ops_rejected_over_unix_socket(self):
        forbidden = (
            ("taildrop.sendPath", {"file": "/etc/passwd", "target": "100.1.1.1"}),
            ("taildrop.send", {"id": "1", "target": "100.1.1.1"}),
            ("files.open", {"id": "1"}),
            ("files.pick", {}),
            ("calendar.create", {"form": {"title": "x", "start": "9"}}),
            ("clipboard.preview", {"id": "1"}),
            ("clipboard.copy", {"id": "1"}),
            ("settings.set", {"key": "hover", "value": True}),
            ("approval.resolve", {"id": "1", "fingerprint": "f", "decision": "allow"}),
            ("calendar.join", {"id": "1"}),
        )
        for op, data in forbidden:
            with self.subTest(op=op):
                self.assertNotIn(op, SOCKET_ALLOWED_OPS)
                reply = await _socket_call(self.bridge, op, data)
                self.assertFalse(reply["ok"])

    async def test_socket_status_is_redacted(self):
        self.store.capture("text/plain", b"super-secret-clipboard-password")
        self.bridge.state["messages"] = [{"id": "1", "name": "Alice", "text": "private iMessage body", "chat": "123"}]
        self.bridge.state["settings"] = {"hover": True, "teleprompterText": "private script"}
        self.bridge.plex_token = "SECRET_PLEX_TOKEN_1234"

        reply = await _socket_call(self.bridge, "status")
        self.assertTrue(reply["ok"])
        result = reply["result"]
        serialized = json.dumps(result)
        self.assertIn("approvals", result)
        self.assertEqual(result["clipboardCount"], 1)
        self.assertNotIn("clipboard", result)
        self.assertNotIn("messages", result)
        self.assertNotIn("settings", result)
        self.assertNotIn("super-secret-clipboard-password", serialized)
        self.assertNotIn("private iMessage body", serialized)
        self.assertNotIn("SECRET_PLEX_TOKEN_1234", serialized)

        # Trusted stdin dispatch("status") still returns full snapshot.
        full = await self.bridge.dispatch("status", {})
        self.assertEqual(len(full["clipboard"]), 1)
        self.assertEqual(full["messages"][0]["text"], "private iMessage body")

    async def test_socket_allows_clipboard_capture_and_download_update(self):
        encoded = base64.b64encode(b"hello socket").decode()
        reply = await _socket_call(self.bridge, "clipboard.capture", {"mime": "text/plain", "data": encoded})
        self.assertTrue(reply["ok"])
        self.assertEqual(len(self.store.clipboard()), 1)

        dl = await _socket_call(
            self.bridge,
            "download.update",
            {"id": "d1", "name": "iso.img", "received": 10, "total": 100, "state": "in_progress"},
        )
        self.assertTrue(dl["ok"])
        self.assertEqual(self.bridge.state["downloads"][0]["id"], "d1")


class SecurityHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.env = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": self.tmp.name + "/config",
                "XDG_STATE_HOME": self.tmp.name + "/state",
                "XDG_CACHE_HOME": self.tmp.name + "/cache",
                "XDG_RUNTIME_DIR": self.tmp.name + "/run",
            },
        )
        self.env.start()
        self.store = Store(Path(self.tmp.name) / "state", key=b"k" * 32)
        self.bridge = Bridge(self.store, emit=lambda _: None)

    async def asyncTearDown(self):
        self.bridge.approvals.close()
        self.store.db.close()
        self.env.stop()
        self.tmp.cleanup()

    async def test_notify_send_uses_end_of_options_separator(self):
        item = {
            "key": "cal:ev@1",
            "event": {
                "title": "--urgency=critical",
                "allDay": False,
                "start": time.time() + 600,
                "end": time.time() + 3600,
                "startDate": None,
                "color": "#fcb55b",
                "join": "",
                "link": "",
                "location": "",
            },
        }
        with patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            await self.bridge.notify(item, time.time())
        args = runner.await_args.args
        self.assertEqual(args[0], "notify-send")
        sep_idx = args.index("--")
        self.assertEqual(args[sep_idx + 1], "--urgency=critical")

    async def test_screenshot_directory_validation(self):
        valid = self.home / "Screenshots"
        valid.mkdir()
        await self.bridge.dispatch("settings.set", {"key": "screenshotDirectory", "value": "~/Screenshots"})
        self.assertEqual(self.bridge.state["settings"]["screenshotDirectory"], str(valid.resolve()))

        escape_link = self.home / "evil-link"
        escape_link.symlink_to("/etc")

        for bad in (
            "/etc",
            "/proc",
            str(self.home / "../etc"),
            str(escape_link),
            str(escape_link / "sub"),
            str(self.home / "bad\x00dir"),
            "",
            123,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await self.bridge.dispatch("settings.set", {"key": "screenshotDirectory", "value": bad})

    async def test_calendar_join_removed(self):
        with self.assertRaisesRegex(ValueError, "Unknown action"):
            await self.bridge.dispatch("calendar.join", {"id": "abc"})

    async def test_plexamp_open_validates_address_and_json_errors(self):
        self.bridge.state["settings"]["plexamp"] = True
        with patch("omapill.bridge.run", AsyncMock(side_effect=["{not json", ""])) as runner:
            await self.bridge.dispatch("plexamp.open", {})
            self.assertEqual(runner.await_args_list[-1].args[:2], ("gtk-launch", "plexamp"))

        bad_win = json.dumps([{"class": "Plexamp", "address": "0x123; exec evil"}])
        with patch("omapill.bridge.run", AsyncMock(side_effect=[bad_win, ""])) as runner:
            await self.bridge.dispatch("plexamp.open", {})
            self.assertEqual(runner.await_args_list[-1].args[:2], ("gtk-launch", "plexamp"))

        good_win = json.dumps([{"class": "Plexamp", "address": "0x55a1b2c3"}])
        with patch("omapill.bridge.run", AsyncMock(side_effect=[good_win, ""])) as runner:
            await self.bridge.dispatch("plexamp.open", {})
            self.assertEqual(
                runner.await_args_list[-1].args,
                ("hyprctl", "dispatch", "focuswindow", "address:0x55a1b2c3"),
            )

    async def test_files_pick_zenity_kdialog_and_uri_unquote(self):
        sample = self.home / "notes #1 %.txt"
        sample.write_text("teleprompter script line")
        uri = sample.as_uri()
        self.assertIn("%23", uri)
        self.assertIn("%25", uri)
        self.assertEqual(local_file(uri), sample.resolve())

        with patch("omapill.bridge.shutil.which", side_effect=lambda x: "/usr/bin/zenity" if x == "zenity" else None), \
             patch("omapill.bridge.run", AsyncMock(return_value=uri + "\n")) as runner:
            res = await self.bridge.dispatch("files.pick", {"readText": True, "addToTray": True})
            self.assertFalse(res["cancelled"])
            self.assertEqual(res["path"], str(sample.resolve()))
            self.assertEqual(res["text"], "teleprompter script line")
            self.assertEqual(len(self.store.files()), 1)
            self.assertEqual(runner.await_args.args[0], "zenity")

        with patch("omapill.bridge.shutil.which", side_effect=lambda x: "/usr/bin/kdialog" if x == "kdialog" else None), \
             patch("omapill.bridge.run", AsyncMock(return_value="")) as runner:
            res = await self.bridge.dispatch("files.pick", {"multiple": True})
            self.assertTrue(res["cancelled"])
            self.assertEqual(res["files"], [])
            self.assertEqual(runner.await_args.args[0], "kdialog")

    async def test_terminate_proc_kills_hung_child_and_lock_fd_closed(self):
        class HungProc:
            returncode = None
            terminated = False
            killed = False

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                if not self.killed:
                    await asyncio.sleep(10)
                return self.returncode

        proc = HungProc()
        await _terminate_proc(proc, timeout=0.02)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)

        private_dir(runtime_dir())
        lock_path = runtime_dir() / "bridge.lock"
        with open(lock_path, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "already running"):
                await self.bridge.start(standalone=True)


class CalendarHardeningTests(unittest.TestCase):
    def test_cross_calendar_event_keys_include_calendar_id(self):
        ev1 = {
            "id": "same-id",
            "iCalUID": "uid-1",
            "summary": "Work Event",
            "start": {"dateTime": "2026-10-01T10:00:00Z"},
            "end": {"dateTime": "2026-10-01T11:00:00Z"},
        }
        ev2 = {
            "id": "same-id",
            "iCalUID": "uid-2",
            "summary": "Personal Event",
            "start": {"dateTime": "2026-10-01T10:00:00Z"},
            "end": {"dateTime": "2026-10-01T11:00:00Z"},
        }
        meta_a = {"id": "work@example.com", "name": "Work", "color": "#111111", "reminders": []}
        meta_b = {"id": "personal@example.com", "name": "Personal", "color": "#222222", "reminders": []}
        out = normalize_events([(meta_a, ev1), (meta_b, ev2)])
        self.assertEqual(len(out), 2)
        keys = {e["key"] for e in out}
        self.assertEqual(len(keys), 2)
        self.assertTrue(any(k.startswith("work@example.com:same-id@") for k in keys))
        self.assertTrue(any(k.startswith("personal@example.com:same-id@") for k in keys))

    def test_concurrent_oauth_refresh_locked_to_single_request(self):
        state = {
            "value": json.dumps({
                "client": {"client_id": "cid", "client_secret": "csec"},
                "expires": 0,
                "tokens": {"access_token": "OLD", "refresh_token": "RT"},
            })
        }
        store_lock = threading.Lock()

        class MemSecrets:
            def get(self, name):
                with store_lock:
                    return state["value"]

            def put(self, name, val):
                with store_lock:
                    state["value"] = val

        refresh_calls = 0
        barrier = threading.Barrier(4)

        def fake_http(url, data=None, token=None, json_body=None, method=None):
            nonlocal refresh_calls
            refresh_calls += 1
            time.sleep(0.05)
            return {"access_token": "FRESH_TOKEN", "expires_in": 3600}

        shared_lock = threading.Lock()
        results = []
        errors = []

        def worker():
            try:
                api = Calendar(MemSecrets(), fake_http, token_lock=shared_lock)
                barrier.wait(timeout=2)
                results.append(api.token())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(results, ["FRESH_TOKEN"] * 4)
        self.assertEqual(refresh_calls, 1)


class ClipboardAndKeyringTests(unittest.IsolatedAsyncioTestCase):
    def test_disk_backed_clipboard_metadata_permissions_and_lru_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            store = Store(root, key=b"k" * 32, blob_limit=25 * 1024)
            try:
                self.assertEqual(CLIPBOARD_BLOB_LIMIT, 50 * 1024 * 1024)
                self.assertEqual(stat.S_IMODE((root / "store.sqlite3").stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE((root / "blobs").stat().st_mode), 0o700)

                # Capture 3 large 10 KB payloads -> total 30 KB > 25 KB cap -> oldest evicted!
                p1 = b"A" * 10240
                p2 = b"B" * 10240
                p3 = b"C" * 10240
                self.assertTrue(store.capture("text/plain", p1))
                id1 = store.clipboard()[0]["id"]
                self.assertTrue(store.capture("text/plain", p2))
                id2 = store.clipboard()[0]["id"]

                # Touch p1 via clip_bytes so p2 becomes least-recently-used!
                _, got1 = store.clip_bytes(id1)
                self.assertEqual(got1, p1)

                self.assertTrue(store.capture("text/plain", p3))
                id3 = store.clipboard()[0]["id"]

                # Check blob permissions and LRU cap enforcement.
                blobs = list((root / "blobs").iterdir())
                total_size = sum(b.stat().st_size for b in blobs)
                self.assertLessEqual(total_size, 25 * 1024)
                for b in blobs:
                    self.assertEqual(stat.S_IMODE(b.stat().st_mode), 0o600)

                # p1 and p3 survived; p2 was evicted as LRU.
                remaining_ids = {item["id"] for item in store.clipboard()}
                self.assertIn(id1, remaining_ids)
                self.assertIn(id3, remaining_ids)
                self.assertNotIn(id2, remaining_ids)
                with self.assertRaises(ValueError):
                    store.clip_bytes(id2)

                # RAM history and clipboard() carry ONLY lightweight metadata (no "data", preview <= 200).
                for item in store.history + store.clipboard():
                    self.assertNotIn("data", item)
                    self.assertLessEqual(len(item["preview"]), CLIPBOARD_PREVIEW_MAX)
                    self.assertIn("sizeBytes", item)
                    self.assertIn("blobHash", item)
                    self.assertIn("ts", item)

                # Image payload always goes to blob store even if < 4 KB.
                img = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
                self.assertTrue(store.capture("image/png", img))
                img_meta = store.clipboard()[0]
                self.assertTrue(img_meta["blobHash"])
                self.assertNotIn("data", img_meta)
                self.assertEqual(store.clip_bytes(img_meta["id"])[1], img)
            finally:
                store.db.close()

    def test_secret_store_caches_and_invalidates(self):
        secrets = SecretStore()
        ok_proc = MagicMock(returncode=0, stdout=b"cached-secret\n")
        with patch("omapill.storage.subprocess.run", return_value=ok_proc) as runner:
            self.assertEqual(secrets.get("google-calendar"), "cached-secret")
            self.assertEqual(secrets.get("google-calendar"), "cached-secret")
            self.assertEqual(secrets.get("google-calendar"), "cached-secret")
            self.assertEqual(runner.call_count, 1)

            secrets.invalidate("google-calendar")
            self.assertEqual(secrets.get("google-calendar"), "cached-secret")
            self.assertEqual(runner.call_count, 2)

            secrets.put("google-calendar", "updated-secret")
            self.assertEqual(runner.call_count, 3)
            self.assertEqual(secrets.get("google-calendar"), "updated-secret")
            self.assertEqual(runner.call_count, 3)

    def test_calendar_401_invalidates_secret_cache(self):
        secrets = SecretStore()
        payload = json.dumps({"client": {}, "expires": 9e12, "tokens": {"access_token": "AT"}}).encode()
        with patch("omapill.storage.subprocess.run", return_value=MagicMock(returncode=0, stdout=payload)) as runner:
            def unauthorized(*args, **kwargs):
                raise urllib.error.HTTPError("https://example.com", 401, "Unauthorized", {}, None)

            api = Calendar(secrets, unauthorized)
            with self.assertRaises(RuntimeError):
                api.calendars()
            self.assertEqual(runner.call_count, 1)
            # Cache was invalidated on 401 -> next get() calls secret-tool again.
            secrets.get("google-calendar")
            self.assertEqual(runner.call_count, 2)


class PerfAndEventDrivenTests(unittest.IsolatedAsyncioTestCase):
    async def test_delta_publishing_emits_zero_frames_on_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "state", key=b"k" * 32)
            frames = []
            bridge = Bridge(store, emit=frames.append)
            try:
                self.assertTrue(bridge.publish())
                self.assertEqual(len(frames), 1)
                self.assertEqual(frames[0]["type"], "snapshot")
                self.assertIn("data", frames[0])

                # Repeated no-op publish emits ZERO frames!
                self.assertFalse(bridge.publish())
                self.assertFalse(bridge.publish())
                self.assertEqual(len(frames), 1)

                # Mutating one slice emits a minimal delta patch containing ONLY changed slice + now.
                bridge.state["notice"] = "Saved!"
                self.assertTrue(bridge.publish())
                self.assertEqual(len(frames), 2)
                self.assertEqual(frames[1]["type"], "delta")
                self.assertEqual(set(frames[1]["patch"].keys()), {"notice", "now"})
                self.assertEqual(frames[1]["patch"]["notice"], "Saved!")
            finally:
                bridge.approvals.close()
                store.db.close()

    async def test_system_status_never_spawns_wpctl(self):
        with patch("omapill.desktop.run", AsyncMock(side_effect=AssertionError("should not spawn subprocess"))):
            status = await system_status()
        self.assertIsNone(status["volume"])
        self.assertIn("battery", status)
        self.assertIn("brightness", status)

    async def test_proc_scanner_detects_agents_and_wrappers_without_ps(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)

            def add_proc(pid: int, ppid: int, comm: str, argv: list[str]):
                d = proc / str(pid)
                d.mkdir()
                (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 1 1 0 -1 0 0 0 0 0 0 0 0 20 0 1 0 0 0 0\n")
                (d / "cmdline").write_bytes(b"\x00".join(a.encode() for a in argv) + b"\x00")

            add_proc(10, 1, "kitty", ["kitty"])
            add_proc(11, 10, "claude", ["/usr/bin/claude"])
            add_proc(12, 10, "node", ["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js", "--cwd", "/tmp"])
            add_proc(13, 10, "codex", ["codex", "app-server"])
            add_proc(14, 10, "agy", ["agy"])
            add_proc(15, 10, "python3.14", ["python3.14", "-m", "juno", "--serve"])
            add_proc(16, 10, "env", ["/usr/bin/env", "node", "/opt/izzy/bin/izzy.js"])
            add_proc(17, 10, "antigravity", ["/usr/local/bin/antigravity"])
            # Unrelated script whose argument happens to mention claude -> must NOT match!
            add_proc(18, 10, "python3", ["python3", "/home/joe/notes.py", "--cwd", "/home/joe/claude"])
            # Process with spaces & nested parens in comm
            add_proc(19, 10, "my (app) 1", ["/usr/bin/my-app"])

            parents, agents = scan_proc_agents(proc)
            found = dict(agents)
            self.assertEqual(found.get(11), "claude")
            self.assertEqual(found.get(12), "claude")
            self.assertEqual(found.get(13), "codex")
            self.assertEqual(found.get(14), "agy")
            self.assertEqual(found.get(15), "juno")
            self.assertEqual(found.get(16), "izzy")
            self.assertEqual(found.get(17), "antigravity")
            self.assertNotIn(18, found)
            self.assertNotIn(19, found)
            self.assertEqual(parents[19], 10)

    async def test_hyprland_direct_sockets_avoid_subprocess_forks(self):
        with tempfile.TemporaryDirectory() as tmp:
            sig = "test-sig"
            hdir = Path(tmp) / "hypr" / sig
            hdir.mkdir(parents=True)

            async def handle_cmd(reader, writer):
                req = await reader.read(64)
                if req == b"j/clients":
                    writer.write(json.dumps([{"pid": 10, "address": "0xdeadbeef", "title": "Terminal"}]).encode())
                    await writer.drain()
                writer.close()
                await writer.wait_closed()

            s1 = await asyncio.start_unix_server(handle_cmd, str(hdir / ".socket.sock"))

            event_sent = asyncio.Event()

            async def handle_events(reader, writer):
                writer.write(b"openwindow>>deadbeef,1,kitty,Terminal\n")
                await writer.drain()
                await event_sent.wait()
                writer.close()
                await writer.wait_closed()

            s2 = await asyncio.start_unix_server(handle_events, str(hdir / ".socket2.sock"))

            try:
                with patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp, "HYPRLAND_INSTANCE_SIGNATURE": sig}), \
                     patch("omapill.desktop.run", AsyncMock(side_effect=AssertionError("must not fork hyprctl"))):
                    clients = await hyprland_clients()
                    self.assertEqual(clients[0]["address"], "0xdeadbeef")

                    store = Store(Path(tmp) / "state", key=b"k" * 32)
                    bridge = Bridge(store, emit=lambda _: None)
                    task = asyncio.create_task(bridge.hyprland_event_loop())
                    try:
                        await asyncio.wait_for(bridge.state_dirty.wait(), timeout=2.0)
                        self.assertIn("windows", bridge.dirty_slices)
                    finally:
                        event_sent.set()
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        bridge.approvals.close()
                        store.db.close()
            finally:
                s1.close()
                await s1.wait_closed()
                s2.close()
                await s2.wait_closed()

    async def test_inotify_watcher_fires_and_falls_back_gracefully(self):
        # Fallback when libc unavailable
        with patch("omapill.inotify._load_libc", return_value=None):
            fallback = InotifyWatcher()
            self.assertFalse(fallback.available)
            self.assertFalse(fallback.watch("/tmp", lambda *_: None))
            fallback.close()

        # Real Linux inotify test
        watcher = InotifyWatcher(asyncio.get_running_loop())
        if not watcher.available:
            self.skipTest("inotify unavailable in this environment")
        fired = asyncio.Event()
        seen_names = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.assertTrue(watcher.watch(tmp, lambda _p, _m, name: (seen_names.append(name), fired.set())))
                (Path(tmp) / "screenshot-1.png").write_bytes(b"png")
                await asyncio.wait_for(fired.wait(), timeout=2.0)
                self.assertIn("screenshot-1.png", seen_names)
        finally:
            watcher.close()

    async def test_disabled_integration_loops_gate_on_event_without_sleeping(self):
        real_sleep = asyncio.sleep
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            store = Store(Path(tmp) / "state", key=b"k" * 32)
            bridge = Bridge(store, emit=lambda _: None)
            try:
                with patch("omapill.bridge.asyncio.sleep", AsyncMock(side_effect=AssertionError("busy sleep!"))) as sleeper:
                    t1 = asyncio.create_task(bridge.blip_loop())
                    t2 = asyncio.create_task(bridge.plexamp_loop())
                    await real_sleep(0.05)
                    sleeper.assert_not_called()
                    # Toggling plexamp wakes plexamp_wakeup immediately.
                    self.assertFalse(bridge.plexamp_wakeup.is_set())
                    await bridge.dispatch("settings.set", {"key": "plexamp", "value": True})
                    self.assertTrue(bridge.plexamp_wakeup.is_set())
                    await bridge.dispatch("settings.set", {"key": "plexamp", "value": False})
                    t1.cancel()
                    t2.cancel()
                    await asyncio.gather(t1, t2, return_exceptions=True)
            finally:
                bridge.approvals.close()
                store.db.close()


class PlexampOwnershipTests(unittest.TestCase):
    def _build_fake_proc(self, root: Path, uid: int, sock_uid: int, comm: str, cmdline: str, inode: str = "99999"):
        (root / "net").mkdir(parents=True)
        # Port 32500 == 0x7EF4
        tcp_line = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            f"   0: 0100007F:7EF4 00000000:0000 0A 00000000:00000000 00:00000000 00000000  {sock_uid}        0 {inode} 1\n"
        )
        (root / "net" / "tcp").write_text(tcp_line)
        pdir = root / "4242"
        (pdir / "fd").mkdir(parents=True)
        (pdir / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (pdir / "comm").write_text(comm + "\n")
        (pdir / "cmdline").write_bytes(cmdline.encode() + b"\x00")
        (pdir / "fd" / "7").symlink_to(f"socket:[{inode}]")

    def test_accepts_same_uid_plexamp_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            uid = os.getuid()
            self._build_fake_proc(Path(tmp), uid=uid, sock_uid=uid, comm="plexamp", cmdline="/opt/Plexamp/plexamp")
            self.assertEqual(verify_local_plexamp(port=32500, proc_root=tmp, uid=uid), 4242)

    def test_rejects_wrong_uid_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            uid = os.getuid()
            self._build_fake_proc(Path(tmp), uid=uid + 1, sock_uid=uid + 1, comm="plexamp", cmdline="/opt/Plexamp/plexamp")
            with self.assertRaises(PermissionError):
                verify_local_plexamp(port=32500, proc_root=tmp, uid=uid)

    def test_rejects_same_uid_rogue_non_plexamp_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            uid = os.getuid()
            self._build_fake_proc(Path(tmp), uid=uid, sock_uid=uid, comm="python3", cmdline="python3 fake_plex.py")
            with self.assertRaises(PermissionError):
                verify_local_plexamp(port=32500, proc_root=tmp, uid=uid)

    def test_rejects_when_no_listener_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "net").mkdir()
            (Path(tmp) / "net" / "tcp").write_text("  sl local_address rem_address st tx rx tr tm retr uid to inode\n")
            with self.assertRaises(PermissionError):
                verify_local_plexamp(port=32500, proc_root=tmp, uid=os.getuid())


class GeneralizedApprovalProvidersTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_fleet_and_sanitized_providers(self):
        approvals = Approvals()
        try:
            for provider in ("Claude", "Codex", "AGY", "Juno", "Izzy", "Custom_Agent-01", "A" * 24):
                identity = approvals.create({"provider": provider, "session": f"sess-{provider}"})
                rec = next(r for r in approvals.records() if r["id"] == identity)
                self.assertEqual(rec["provider"], provider)
                res = approvals.resolve(identity, rec["fingerprint"], "allow")
                self.assertEqual(res["decision"], "allow")
        finally:
            approvals.close()

    async def test_rejects_invalid_or_overlong_providers(self):
        approvals = Approvals()
        try:
            for bad in ("", None, 42, "A" * 25, "bad space", "-dash", "../path", "a;b", "a/b"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    approvals.create({"provider": bad, "session": "s1"})
        finally:
            approvals.close()
