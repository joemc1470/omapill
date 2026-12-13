"""Wave 4 Final Lock regression tests reproducing every Astra Round 2 probe.

Covers:
  H-R2-01..H-R2-06, M-R2-01..M-R2-13, L-R2-01..L-R2-03.
"""
from __future__ import annotations

import asyncio
import errno
import importlib.util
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
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omapill import calendar as cal_mod
from omapill import drop_actions
from omapill.activities import ModeManager, apply_system_dnd
from omapill.adapters.dictation import DictationAdapter
from omapill.adapters.homelab import HomelabAdapter, validate_http_url
from omapill.adapters.obs import ObsAdapter
from omapill.adapters.ws_client import (
    AsyncWebSocketClient,
    OP_CLOSE,
    OP_PING,
    OP_TEXT,
    WebSocketError,
    encode_frame,
    validate_ws_url,
)
from omapill.bridge import Bridge, _valid_shelf_layout
from omapill.common import CommandError, load_config_strict, private_dir, runtime_dir
from omapill.inotify import IN_MOVE_SELF, IN_Q_OVERFLOW, InotifyWatcher
from omapill.storage import SecretStore, Store


def _load_script(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _png_chunk(ctype: bytes, data: bytes, *, bad_crc: bool = False) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    if bad_crc:
        crc ^= 0xFFFFFFFF
    return struct.pack("!I", len(data)) + ctype + data + struct.pack("!I", crc)


def _valid_png(*extra_chunks: tuple[bytes, bytes]) -> bytes:
    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    for ctype, data in extra_chunks:
        parts.append(_png_chunk(ctype, data))
    parts.append(_png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _jpeg_seg(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack("!H", len(body) + 2) + body


def _valid_jpeg_with_post_sos(*, post_sos_segments: list[tuple[int, bytes]]) -> bytes:
    app0 = _jpeg_seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    sof0 = _jpeg_seg(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00")
    sos_hdr = _jpeg_seg(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    # Include byte-stuffed 0xFF 0x00 and restart marker 0xFF 0xD0 inside scan data.
    scan_data = b"\x11\xff\x00\x22\xff\xd0\x33\x44"
    trailing = b"".join(_jpeg_seg(m, b) for m, b in post_sos_segments)
    return b"\xff\xd8" + app0 + sof0 + sos_hdr + scan_data + trailing + b"\xff\xd9"


def _make_webp(chunks: list[tuple[bytes, bytes]]) -> bytes:
    body = bytearray(b"WEBP")
    for fourcc, payload in chunks:
        body.extend(fourcc)
        body.extend(struct.pack("<I", len(payload)))
        body.extend(payload)
        if len(payload) & 1:
            body.append(0)
    return b"RIFF" + struct.pack("<I", len(body)) + bytes(body)


class Wave4SecurityAndCredentialTests(unittest.IsolatedAsyncioTestCase):
    """H-R2-01, H-R2-02, M-R2-04, L-R2-02."""

    async def test_h_r2_01_ha_immutable_request_config_and_https_only_non_loopback(self):
        # 1. Astra exact probe: delayed worker during HA reconfiguration must NEVER pair old token with new URL.
        ha = HomelabAdapter()
        ha.configure({
            "homelab": True,
            "haUrl": "https://first.invalid",
            "haToken": "first",
            "haUseKeyring": False,
        })

        entered = threading.Event()
        release = threading.Event()
        sent_requests: list[tuple[str, str]] = []

        orig_build = __import__("urllib.request").request.build_opener

        class FakeOpener:
            def open(self, req, timeout=8):
                sent_requests.append((req.full_url, req.get_header("Authorization") or ""))
                raise RuntimeError("should not have opened stale connection")

        orig_worker = ha._run_request_worker

        def delayed_worker(cfg, method, path, body=None):
            entered.set()
            release.wait(timeout=3.0)
            return orig_worker(cfg, method, path, body)

        with patch.object(ha, "_run_request_worker", side_effect=delayed_worker), \
             patch("omapill.adapters.homelab.urllib.request.build_opener", return_value=FakeOpener()):
            poll_task = asyncio.create_task(ha.poll_once())
            await asyncio.to_thread(entered.wait, 2.0)
            # Reconfigure while worker is queued/delayed
            ha.configure({
                "homelab": True,
                "haUrl": "https://second.invalid",
                "haToken": "second",
                "haUseKeyring": False,
            })
            release.set()
            await poll_task

        self.assertEqual(sent_requests, [])

        # Same immutable snapshot & generation guard applies to service calls (toggle_light)
        entered.clear()
        release.clear()
        with patch.object(ha, "_run_request_worker", side_effect=delayed_worker), \
             patch("omapill.adapters.homelab.urllib.request.build_opener", return_value=FakeOpener()):
            svc_task = asyncio.create_task(ha.toggle_light("light.desk"))
            await asyncio.to_thread(entered.wait, 2.0)
            ha.configure({
                "homelab": True,
                "haUrl": "https://third.invalid",
                "haToken": "third",
                "haUseKeyring": False,
            })
            release.set()
            with self.assertRaisesRegex(ValueError, "configuration changed"):
                await svc_task
        self.assertEqual(sent_requests, [])
        self.assertIsNotNone(orig_build)

        # 2. Non-loopback authenticated HTTP strictly rejected (no haAllowInsecureLan exception)
        for bad_http in (
            "http://100.64.0.10:8123",
            "http://192.168.1.50:8123",
            "http://homeassistant.local:8123",
            "http://ha.tail.ts.net:8123",
        ):
            with self.subTest(bad_http=bad_http), self.assertRaises(ValueError):
                validate_http_url(bad_http, has_credentials=True)
            with self.subTest(configure=bad_http), self.assertRaises(ValueError):
                ha.configure({
                    "homelab": True,
                    "haUrl": bad_http,
                    "haToken": "tok",
                    "haAllowInsecureLan": True,
                    "haUseKeyring": False,
                })

        # 3. Embedded query/fragment credentials, userinfo, and invalid ports (L-R2-02) rejected
        for bad_url in (
            "https://ha.invalid/?token=url-canary",
            "https://ha.invalid/#secret=frag-canary",
            "https://user:pass@ha.invalid/",
            "http://localhost:99999",
            "https://ha.invalid:0",
        ):
            with self.subTest(bad_http_url=bad_url), self.assertRaises(ValueError):
                validate_http_url(bad_url)

        for bad_ws in (
            "ws://localhost:99999",
            "ws://127.0.0.1:4455/?token=ws-canary",
            "ws://127.0.0.1:4455/#frag",
            "ws://user:pass@127.0.0.1:4455",
        ):
            with self.subTest(bad_ws=bad_ws), self.assertRaises(ValueError):
                validate_ws_url(bad_ws)

        with self.assertRaises(ValueError):
            cal_mod._validate_calendar_url("http://localhost:99999", has_token=False)

    def test_h_r2_02_public_settings_schema_allowlist_and_url_stripping(self):
        # Astra exact probe: nested privateKey and URL query canary must never appear in snapshot OR deltas.
        emitted: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config" / "omapill"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "settings.json").write_text(json.dumps({
                "haPrinters": [{"id": "x", "privateKey": "nested-canary", "name": "X1C"}],
                "haLights": [{"id": "l1", "entityId": "light.studio", "privateKey": "light-canary"}],
                "haHealthEntities": {"unraid": "sensor.unraid", "privateKey": "health-canary"},
                "haUrl": "https://ha.invalid/?token=url-canary",
                "obsUrl": "ws://user:secretpass@127.0.0.1:4455/ws?token=ws-canary#frag",
            }))
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "config")}):
                store = Store(Path(tmp) / "state", key=b"z" * 32)
                try:
                    bridge = Bridge(store=store, emit=emitted.append)
                    bridge.publish(force_snapshot=True)
                    # Trigger a delta frame by mutating a benign setting
                    bridge.state["settings"]["focusMinutes"] = 30
                    bridge.publish()

                    self.assertEqual(len(emitted), 2)
                    self.assertEqual(emitted[0]["type"], "snapshot")
                    self.assertEqual(emitted[1]["type"], "delta")

                    for frame in emitted:
                        serialized = json.dumps(frame)
                        for canary in ("nested-canary", "url-canary", "light-canary", "health-canary", "ws-canary", "secretpass"):
                            self.assertNotIn(canary, serialized)

                    pub_settings = emitted[0]["data"]["settings"]
                    self.assertEqual(pub_settings["haPrinters"], [{"id": "x", "name": "X1C"}])
                    self.assertEqual(pub_settings["haLights"], [{"id": "l1", "entityId": "light.studio"}])
                    self.assertEqual(pub_settings["haHealthEntities"], {"unraid": "sensor.unraid"})
                    self.assertEqual(pub_settings["haUrl"], "https://ha.invalid/")
                    self.assertEqual(pub_settings["obsUrl"], "ws://127.0.0.1:4455/ws")
                finally:
                    store.db.close()

    async def test_m_r2_04_redacted_socket_status_sanitizes_approval_tool(self):
        # Astra exact probe: title="Read /private/file" must publish tool="action", never leaking path.
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "state", key=b"q" * 32)
            try:
                bridge = Bridge(store=store, emit=lambda _m: None)
                id1 = bridge.approvals.create({
                    "provider": "Claude",
                    "session": "sess-1",
                    "title": "Read /private/file",
                    "details": {"input": "secret"},
                })
                id2 = bridge.approvals.create({
                    "provider": "Claude",
                    "session": "sess-2",
                    "title": "Run command",
                    "details": {"tool": "Bash", "command": "ls"},
                })
                id3 = bridge.approvals.create({
                    "provider": "Claude",
                    "session": "sess-3",
                    "title": "Arbitrary",
                    "details": {"tool": "Read /etc/shadow"},
                })
                try:
                    status = bridge.redacted_status()
                    by_id = {row["id"]: row for row in status["approvals"]}
                    self.assertEqual(by_id[id1]["tool"], "action")
                    self.assertEqual(by_id[id2]["tool"], "Bash")
                    self.assertEqual(by_id[id3]["tool"], "action")
                    serialized = json.dumps(status)
                    self.assertNotIn("/private/file", serialized)
                    self.assertNotIn("/etc/shadow", serialized)
                finally:
                    bridge.approvals.close()
            finally:
                store.db.close()


class Wave4DeployAndInstallTests(unittest.TestCase):
    """H-R2-03, H-R2-04, H-R2-05, M-R2-01."""

    def setUp(self):
        self.deploy = _load_script("omapill_deploy_w4", "scripts/deploy.py")
        self.install = _load_script("omapill_install_w4", "scripts/install.py")

    def test_h_r2_03_h_r2_04_m_r2_01_hidden_staging_non_destructive_prune_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            live = home / self.deploy.PLUGIN_REL
            (live / "omapill").mkdir(parents=True)
            (live / "manifest.json").write_text(json.dumps({"version": "1.0.0", "gitSha": "oldsha000000"}))
            (live / "marker.txt").write_text("v1-live")

            stage = home / "stage"
            self.deploy.build_stage(ROOT, stage, git_sha="newsha222222", deployed_at="2026-12-13T07:00:00Z")

            observed_staging_names: list[str] = []

            def copy_rsync(cmd, **kwargs):
                if cmd[0] == "rsync":
                    src = Path(cmd[-2].rstrip("/"))
                    dst = Path(cmd[-1].rstrip("/"))
                    observed_staging_names.append(dst.name)
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst)
                    return MagicMock(returncode=0, stdout="", stderr="")
                if cmd[0] in ("omarchy-shell", "omarchy-restart-shell"):
                    return MagicMock(returncode=0, stdout="", stderr="")
                return MagicMock(returncode=0, stdout="", stderr="")

            # 1. Astra exact probe (H-R2-03): injected pruning error MUST NOT delete live installation!
            with patch.object(self.deploy.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}" if x == "omarchy-shell" else None), \
                 patch.object(self.deploy, "prune_backups", side_effect=OSError("injected prune failure")):
                res = self.deploy.deploy_host("local", stage, restart=True, home=home, runner=copy_rsync)
            self.assertTrue(live.is_dir(), "Live installation disappeared after pruning failure!")
            self.assertEqual(res["status"], "deployed")
            self.assertTrue(res["reloaded"])
            self.assertIn("warnings", res)
            self.assertEqual(json.loads((live / "manifest.json").read_text())["gitSha"], "newsha222222")

            # 2. H-R2-04: staging directory MUST be dot-prefixed hidden (ignored by PluginRegistry.qml)
            self.assertTrue(observed_staging_names)
            self.assertTrue(observed_staging_names[0].startswith(".omapill-staging."))
            plugins_dir = home / self.deploy.PLUGINS_PARENT_REL
            visible_children = [p.name for p in plugins_dir.iterdir() if not p.name.startswith(".")]
            self.assertEqual(visible_children, [self.deploy.ID])

            # 3. H-R2-03 step-2 failure: if staging->dest fails after dest->prev, prev is restored!
            orig_rename = Path.rename
            fail_once = {"armed": True}

            def flaky_rename(path_self: Path, target: Path):
                if fail_once["armed"] and path_self.name.startswith(".omapill-staging."):
                    fail_once["armed"] = False
                    raise OSError("simulated rename failure")
                return orig_rename(path_self, target)

            with patch.object(Path, "rename", flaky_rename):
                with self.assertRaisesRegex(OSError, "simulated rename failure"):
                    self.deploy.deploy_host("local", stage, restart=False, home=home, runner=copy_rsync)
            self.assertTrue(live.is_dir())
            self.assertEqual(json.loads((live / "manifest.json").read_text())["gitSha"], "newsha222222")

            # 4. H-R2-03 remote script: execute in sh when step-2 mv fails after MOVED_OLD=1 -> DEST restored!
            remote_home = home / "remote_home"
            r_dest = remote_home / self.deploy.PLUGIN_REL
            (r_dest / "omapill").mkdir(parents=True)
            (r_dest / "manifest.json").write_text(json.dumps({"version": "1.0.0", "gitSha": "remotesha111"}))
            r_staging_rel = f"{self.deploy.PLUGINS_PARENT_REL}/.omapill-staging.test1"
            r_prev_rel = f"{self.deploy.PLUGINS_PARENT_REL}/.omapill-prev.test1"
            r_staging = remote_home / r_staging_rel
            shutil.copytree(stage, r_staging)
            script = self.deploy._remote_post_sync_script(
                staging_rel=r_staging_rel,
                prev_rel=r_prev_rel,
                stamp="20261213T070000Z-abc123",
                validate=False,
                restart=False,
                require_reload=False,
                keep_backups=3,
                expected_sha="newsha222222",
                expected_version="2.0.0",
            )
            self.assertNotIn("assert ", script)
            self.assertIn("MOVED_OLD=1", script)
            # Inject failure right between MOVED_OLD=1 and mv "$STAGING" "$DEST"
            broken_script = script.replace('mv "$STAGING" "$DEST"', 'false && mv "$STAGING" "$DEST"', 1)
            proc = subprocess.run(
                ["sh", "-s"],
                input=broken_script,
                text=True,
                capture_output=True,
                env=dict(os.environ, HOME=str(remote_home)),
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertTrue(r_dest.is_dir(), "Remote rollback left DEST missing after step-2 failure!")
            self.assertEqual(json.loads((r_dest / "manifest.json").read_text())["gitSha"], "remotesha111")

            # 5. M-R2-01: CLI returns non-zero when reload fails, and unverified when headless
            def fail_reload_runner(cmd, **kwargs):
                if cmd[0] == "rsync":
                    return copy_rsync(cmd, **kwargs)
                return MagicMock(returncode=1, stdout="", stderr="reload boom")

            with patch.object(self.deploy.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}" if x == "omarchy-shell" else None):
                res_fail = self.deploy.deploy_host("local", stage, restart=True, home=home, runner=fail_reload_runner)
            self.assertEqual(res_fail["status"], "reload_failed")

            with patch.object(self.deploy.shutil, "which", return_value=None):
                res_unv = self.deploy.deploy_host("local", stage, restart=True, home=home, runner=copy_rsync)
                res_hl = self.deploy.deploy_host("local", stage, restart=True, allow_headless=True, home=home, runner=copy_rsync)
            self.assertEqual(res_unv["status"], "unverified")
            self.assertEqual(res_hl["status"], "deployed")

            with patch.object(self.deploy, "deploy_host", return_value=res_fail):
                rc = self.deploy.main(["--hosts", "local"])
            self.assertEqual(rc, 1)

    def test_h_r2_05_installer_safe_backup_pruning_symlink_refusal_and_compile_check(self):
        # Astra exact probe: unrelated `notes` directory + symlinked backups root in install.py
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backups = root / "backups"
            backups.mkdir()
            notes = backups / "notes"
            notes.mkdir()
            (notes / "important.txt").write_text("do not delete")

            for i in range(4):
                b = backups / f"omapill-backup-20261213T00000{i}Z"
                (b / "plugin").mkdir(parents=True)
                (b / "plugin" / "manifest.json").write_text('{"id":"io.github.joemc1470.omapill","version":"2.0.0"}')
                os.utime(b, (1000 + i, 1000 + i))

            removed = self.install.prune_backups(backups, keep=3)
            self.assertEqual([p.name for p in removed], ["omapill-backup-20261213T000000Z"])
            self.assertTrue(notes.is_dir())
            self.assertEqual((notes / "important.txt").read_text(), "do not delete")

            # Symlinked backups root MUST be refused by both ensure_safe_backups_root and prune_backups
            real_target = root / "real_target"
            real_target.mkdir()
            sym_backups = root / "sym_backups"
            sym_backups.symlink_to(real_target)
            with self.assertRaises(ValueError):
                self.install.ensure_safe_backups_root(sym_backups)
            with self.assertRaises(ValueError):
                self.install.prune_backups(sym_backups, keep=1)
            with self.assertRaises(ValueError):
                self.deploy.prune_backups(sym_backups, keep=1)

            # install.py checks compileall.compile_dir() return value
            install_src = (ROOT / "scripts/install.py").read_text()
            self.assertIn("not compileall.compile_dir(", install_src)


class Wave4ClipboardAndDictationTests(unittest.IsolatedAsyncioTestCase):
    """H-R2-06, M-R2-02."""

    def test_h_r2_06_startup_pin_merge_legacy_blob_cleanup_and_nondestructive_unpin(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            key = b"p" * 32
            large_text = ("sensitive-pinned-payload-" * 300).encode("utf-8")
            img_bytes = b"\x89PNG\r\n\x1a\n" + (b"X" * 8192)

            # Seed two encrypted pins, then close DB
            s1 = Store(state_dir, key=key)
            s1.capture("text/plain", large_text)
            text_id = s1.clipboard()[0]["id"]
            s1.pin(text_id, True)
            s1.capture("image/png", img_bytes)
            img_id = next(e["id"] for e in s1.clipboard() if e["mime"] == "image/png")
            s1.pin(img_id, True)
            s1.db.close()

            # Plant an orphaned legacy plaintext blob on disk for the pinned image
            import hashlib
            legacy_img_blob = state_dir / "blobs" / hashlib.sha256(img_bytes).hexdigest()
            legacy_img_blob.write_bytes(img_bytes)

            # Probe 1 (startup capture overlap): fresh store with defer_pins=True captures the SAME large_text
            # BEFORE deferred pin restoration completes!
            s2 = Store(state_dir, key=key, defer_pins=True)
            try:
                s2.capture("text/plain", large_text)
                pre = [e for e in s2.clipboard() if e["id"] == text_id]
                self.assertEqual(len(pre), 1)
                self.assertFalse(pre[0]["pinned"])
                captured_blob = state_dir / "blobs" / pre[0]["blobHash"]
                self.assertTrue(captured_blob.is_file())

                # Now restore encrypted pins
                rows = s2.read_pin_rows()
                k, dec = s2.decrypt_pin_rows(rows)
                s2.apply_loaded_pins(k, dec)

                # Must merge into ONE pinned record with empty blobHash and purge BOTH blobs!
                matches = [e for e in s2.clipboard() if e["id"] == text_id]
                self.assertEqual(len(matches), 1)
                self.assertTrue(matches[0]["pinned"])
                self.assertEqual(matches[0]["blobHash"], "")
                self.assertFalse(captured_blob.exists(), "Overlapping plaintext blob was not deleted!")
                self.assertFalse(legacy_img_blob.exists(), "Legacy orphaned plaintext blob was not purged!")

                # Probe 2 (ENOSPC during unpin): disk-full failure MUST keep encrypted pin & RAM payload intact!
                with patch.object(s2, "_write_blob", side_effect=OSError(errno.ENOSPC, "No space left on device")):
                    with self.assertRaises(OSError):
                        s2.pin(img_id, False)

                row_left = s2.db.execute("SELECT count(*) FROM pins WHERE id=?", (img_id,)).fetchone()[0]
                self.assertEqual(row_left, 1, "Encrypted SQLite pin row was lost on failed unpin!")
                entry_after, payload_after = s2.clip_bytes(img_id)
                self.assertTrue(entry_after["pinned"])
                self.assertEqual(payload_after, img_bytes)
            finally:
                s2.db.close()

    async def test_m_r2_02_dictation_rapid_toggles_shielded_serialized_teardown(self):
        # Astra exact probe: SIGTERM-ignoring processes + rapid off/on/off/on toggles.
        spawned: list[object] = []
        active_now = 0
        max_concurrent = 0

        class StubbornFakeProc:
            def __init__(self):
                nonlocal active_now, max_concurrent
                self.returncode = None
                self.terminates = 0
                self.kills = 0
                self._dead = asyncio.Event()
                self.stdout = self
                active_now += 1
                max_concurrent = max(max_concurrent, active_now)

            async def readexactly(self, _n: int) -> bytes:
                await self._dead.wait()
                raise asyncio.IncompleteReadError(b"", _n)

            def terminate(self):
                # Ignore SIGTERM (just like Astra's probe!)
                self.terminates += 1

            def kill(self):
                nonlocal active_now
                self.kills += 1
                if self.returncode is None:
                    self.returncode = -9
                    active_now -= 1
                    self._dead.set()

            async def wait(self):
                await self._dead.wait()
                return self.returncode

        async def fake_spawn(*args, **kwargs):
            p = StubbornFakeProc()
            spawned.append(p)
            return p

        da = DictationAdapter(which=lambda name: "/usr/bin/pw-record" if name == "pw-record" else None)
        da._reap_timeout = 0.05

        with patch("omapill.adapters.dictation.asyncio.create_subprocess_exec", side_effect=fake_spawn):
            da.configure({"dictation": True, "dictationAudioMeter": True})
            da.update_state("listening", backend="superwhisper")
            await asyncio.sleep(0.02)
            self.assertEqual(len(spawned), 1)

            # Rapid off / on / off / on while first process is ignoring SIGTERM and being reaped!
            da.configure({"dictation": True, "dictationAudioMeter": False})
            await asyncio.sleep(0.01)
            da.configure({"dictation": True, "dictationAudioMeter": True})
            await asyncio.sleep(0.01)
            da.configure({"dictation": True, "dictationAudioMeter": False})
            await asyncio.sleep(0.01)
            da.configure({"dictation": True, "dictationAudioMeter": True})

            # Wait long enough for reap timeout + kill + second spawn
            await asyncio.sleep(0.15)
            self.assertEqual(max_concurrent, 1, "Two capture processes overlapped concurrently!")
            first = spawned[0]
            self.assertEqual(first.kills, 1)
            self.assertIsNotNone(first.returncode)
            self.assertEqual(len(spawned), 2)

            await da.stop_audio_meter()
            self.assertEqual(active_now, 0)
            self.assertIsNotNone(spawned[-1].returncode)


class Wave4MetadataAndDropActionTests(unittest.IsolatedAsyncioTestCase):
    """M-R2-03, M-R2-05, M-R2-06."""

    async def test_m_r2_03_strict_png_jpeg_webp_probes(self):
        # Probe 1: 4-byte SOI+SOS JPEG MUST be rejected
        with self.assertRaises(ValueError):
            drop_actions.strip_image_metadata_bytes(b"\xff\xd8\xff\xda", ".jpg")

        # Probe 2: zero-length IHDR+IEND PNG, bad-CRC PNG, and missing-IDAT PNG MUST be rejected
        zero_ihdr_png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", b"") + _png_chunk(b"IEND", b"")
        with self.assertRaises(ValueError):
            drop_actions.strip_image_metadata_bytes(zero_ihdr_png, ".png")

        bad_crc_png = (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0), bad_crc=True)
            + _png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
            + _png_chunk(b"IEND", b"")
        )
        with self.assertRaises(ValueError):
            drop_actions.strip_image_metadata_bytes(bad_crc_png, ".png")

        no_idat_png = (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + _png_chunk(b"IEND", b"")
        )
        with self.assertRaises(ValueError):
            drop_actions.strip_image_metadata_bytes(no_idat_png, ".png")

        # Probe 3: Post-SOS APP1 Exif/GPS JPEG MUST be stripped completely & verified clean
        post_sos_jpg = _valid_jpeg_with_post_sos(
            post_sos_segments=[
                (0xE1, b"Exif\x00\x00GPS-COORDINATES-SECRET"),
                (0xFE, b"POST-SOS-COMMENT-SECRET"),
            ]
        )
        cleaned_jpg = drop_actions.strip_image_metadata_bytes(post_sos_jpg, ".jpg")
        self.assertNotIn(b"Exif", cleaned_jpg)
        self.assertNotIn(b"GPS-COORDINATES-SECRET", cleaned_jpg)
        self.assertNotIn(b"POST-SOS-COMMENT-SECRET", cleaned_jpg)
        drop_actions._verify_stripped_image_bytes(cleaned_jpg, ".jpg")

        # Probe 4: WebP RIFF verification rejects remaining EXIF/XMP chunks and accepts clean WebP
        valid_vp8 = b"\x10\x00\x00\x9d\x01\x2a\x01\x00\x01\x00"
        dirty_webp = _make_webp([(b"VP8 ", valid_vp8), (b"EXIF", b"GPS-WEBP")])
        with self.assertRaises(ValueError):
            drop_actions._verify_stripped_image_bytes(dirty_webp, ".webp")
        clean_webp = _make_webp([(b"VP8 ", valid_vp8)])
        drop_actions._verify_stripped_image_bytes(clean_webp, ".webp")

    async def test_m_r2_05_m_r2_06_worker_verify_cancel_zip_stream_cap_and_real_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            out_dir.mkdir()
            png = root / "shot.png"
            png.write_bytes(_valid_png((b"eXIf", b"GPS")))

            # Verify staged_out verification runs off the event-loop thread!
            loop_tid = threading.get_ident()
            verify_tids: list[int] = []
            orig_verify = drop_actions._verify_stripped_image_bytes

            def spy_verify(data: bytes, ext: str):
                verify_tids.append(threading.get_ident())
                return orig_verify(data, ext)

            with patch.object(drop_actions, "_verify_stripped_image_bytes", side_effect=spy_verify):
                res = await drop_actions.strip_exif_and_compress(str(png), output_dir=out_dir, which=lambda _n: None)
            self.assertEqual(res["status"], "ok")
            self.assertTrue(verify_tids)
            self.assertTrue(all(tid != loop_tid for tid in verify_tids))

            # Cancellation during ZIP staging MUST NOT publish any archive!
            f1 = root / "a.bin"
            f2 = root / "b.bin"
            f1.write_bytes(b"A" * 4096)
            f2.write_bytes(b"B" * 4096)
            staging_started = threading.Event()
            release_staging = threading.Event()
            orig_stage = drop_actions._stage_zip_archive

            def slow_stage(resolved, staged_zip, max_total_bytes, cancel_event=None):
                staging_started.set()
                release_staging.wait(timeout=3.0)
                return orig_stage(resolved, staged_zip, max_total_bytes, cancel_event=cancel_event)

            zip_out = root / "zip_out"
            zip_out.mkdir()
            with patch.object(drop_actions, "_stage_zip_archive", side_effect=slow_stage):
                task = asyncio.create_task(
                    drop_actions.zip_and_copy_paths(
                        [str(f1), str(f2)],
                        output_dir=zip_out,
                        archive_name="cancelled.zip",
                        runner=AsyncMock(return_value=""),
                        which=lambda n: "/usr/bin/wl-copy" if n == "wl-copy" else None,
                    )
                )
                await asyncio.to_thread(staging_started.wait, 2.0)
                task.cancel()
                release_staging.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(list(zip_out.iterdir()), [], "Cancelled ZIP published an archive!")

            # Missing wl-copy MUST fail OCR and ZIP-and-copy; non-zero slicer exit MUST fail open_in_slicer
            with self.assertRaisesRegex(RuntimeError, "wl-copy"):
                await drop_actions.ocr_image_to_clipboard(
                    str(png),
                    runner=AsyncMock(return_value="hi"),
                    which=lambda n: "/usr/bin/tesseract" if n == "tesseract" else None,
                )
            with self.assertRaisesRegex(RuntimeError, "wl-copy"):
                await drop_actions.zip_and_copy_paths(
                    [str(f1), str(f2)],
                    output_dir=zip_out,
                    runner=AsyncMock(return_value=""),
                    which=lambda _n: None,
                )
            stl = root / "part.stl"
            stl.write_bytes(b"solid x\nendsolid x\n")
            failing_runner = AsyncMock(side_effect=CommandError("slicer failed", returncode=1))
            with self.assertRaises(CommandError):
                await drop_actions.open_in_slicer(
                    [str(stl)],
                    runner=failing_runner,
                    which=lambda n: "/usr/bin/orca-slicer" if n == "orca-slicer" else None,
                )


class Wave4RuntimeProtocolAndModeTests(unittest.IsolatedAsyncioTestCase):
    """M-R2-07, M-R2-08, M-R2-09, M-R2-10, M-R2-13."""

    async def test_m_r2_07_inotify_rebuild_and_empty_settings_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            watched_dir = root / "dir"
            watched_dir.mkdir()
            loop = asyncio.get_running_loop()
            watcher = InotifyWatcher(loop)
            if not watcher.available:
                self.skipTest("inotify unavailable")
            try:
                events = []
                watcher.watch_target(watched_dir, lambda p, m, n: events.append((p, m, n)), is_dir=True)
                old_inode = watcher._targets[watched_dir].watched_inode
                # Replace directory with a brand-new inode
                moved = root / "dir_moved"
                watched_dir.rename(moved)
                watched_dir.mkdir()
                new_inode_actual = (watched_dir.stat().st_dev, watched_dir.stat().st_ino)
                self.assertNotEqual(old_inode, new_inode_actual)

                # Simulate IN_Q_OVERFLOW -> rebuilds watch onto the NEW inode!
                overflow_pkt = struct.pack("=iIII", -1, IN_Q_OVERFLOW, 0, 0)
                watcher._dispatch_events(overflow_pkt)
                self.assertEqual(watcher._targets[watched_dir].watched_inode, new_inode_actual)

                # Also simulate IN_MOVE_SELF on the current wd -> rebuilds cleanly
                cur_wd = watcher._targets[watched_dir].wd
                moved2 = root / "dir_moved_2"
                watched_dir.rename(moved2)
                watched_dir.mkdir()
                new_inode_2 = (watched_dir.stat().st_dev, watched_dir.stat().st_ino)
                move_self_pkt = struct.pack("=iIII", cur_wd, IN_MOVE_SELF, 0, 0)
                watcher._dispatch_events(move_self_pkt)
                self.assertEqual(watcher._targets[watched_dir].watched_inode, new_inode_2)
            finally:
                watcher.close()

            # Empty {} settings.json is distinct from invalid JSON read error
            cfg_dir = root / "cfg" / "omapill"
            cfg_dir.mkdir(parents=True)
            settings_file = cfg_dir / "settings.json"
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root / "cfg")}):
                settings_file.write_text("{}")
                self.assertEqual(load_config_strict(), {})
                settings_file.write_text("{corrupt")
                self.assertIsNone(load_config_strict())

    async def test_m_r2_08_ws_client_rejects_masked_server_frames_1byte_close_and_control_deadline(self):
        # Probe 1: Masked server text frame MUST raise WebSocketError (never return "abc")
        ws = AsyncWebSocketClient("ws://127.0.0.1:4455")
        reader = asyncio.StreamReader()
        reader.feed_data(encode_frame(OP_TEXT, b"abc", fin=True, mask=True, mask_key=b"\x01\x02\x03\x04"))
        reader.feed_eof()
        ws._reader = reader
        ws._writer = MagicMock()
        ws._writer.wait_closed = AsyncMock()
        ws._closed = False
        with self.assertRaisesRegex(WebSocketError, "masked"):
            await ws.recv(timeout=1.0)

        # Probe 2: 1-byte close frame MUST raise WebSocketError
        ws2 = AsyncWebSocketClient("ws://127.0.0.1:4455")
        reader2 = asyncio.StreamReader()
        reader2.feed_data(encode_frame(OP_CLOSE, b"\x03", fin=True, mask=False))
        reader2.feed_eof()
        ws2._reader = reader2
        ws2._writer = MagicMock()
        ws2._writer.wait_closed = AsyncMock()
        ws2._closed = False
        with self.assertRaisesRegex(WebSocketError, "1-byte"):
            await ws2.recv(timeout=1.0)

        # Probe 3: Control-frame pong drain honors remaining absolute receive deadline
        ws3 = AsyncWebSocketClient("ws://127.0.0.1:4455", timeout=10.0)
        reader3 = asyncio.StreamReader()
        reader3.feed_data(encode_frame(OP_PING, b"hi", fin=True, mask=False))
        ws3._reader = reader3

        async def hang_drain():
            await asyncio.sleep(5.0)

        writer3 = MagicMock()
        writer3.drain = hang_drain
        writer3.wait_closed = AsyncMock()
        ws3._writer = writer3
        ws3._closed = False
        t0 = time.monotonic()
        with self.assertRaises(asyncio.TimeoutError):
            await ws3.recv(timeout=0.06)
        self.assertLess(time.monotonic() - t0, 1.0)

    async def test_m_r2_09_m_r2_13_plexamp_obs_gen_guards_and_secret_store_transient_errors(self):
        # 1. Plexamp: disabling mid-rating prevents stations() and playlists() calls
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "state", key=b"m" * 32)
            try:
                bridge = Bridge(store=store, emit=lambda _m: None)
                bridge.state["settings"]["plexamp"] = True
                fake_plex = MagicMock()
                fake_plex.stations = MagicMock(side_effect=AssertionError("stations() must not run after disable"))
                fake_plex.playlists = MagicMock(side_effect=AssertionError("playlists() must not run after disable"))

                def rating_then_disable(_rk):
                    bridge.state["settings"]["plexamp"] = False
                    bridge._settings_gen += 1
                    return 10

                fake_plex.rating.side_effect = rating_then_disable
                tl = {
                    "state": "playing", "shuffle": False, "repeat": 0,
                    "server": {"machineIdentifier": "srv1"},
                    "track": {"ratingKey": "42", "title": "Song", "artist": "Art", "album": "Alb", "year": 2026, "section": "1", "artistKey": "a1"},
                }
                with patch("omapill.bridge.plexamp.timeline", return_value=tl), \
                     patch.object(bridge, "plex", return_value=fake_plex):
                    ok = await bridge.plexamp_refresh(force=True)
                self.assertFalse(ok)
                fake_plex.stations.assert_not_called()
                fake_plex.playlists.assert_not_called()
            finally:
                store.db.close()

        # 2. OBS: disabling during handshake cancels in-flight connect and never sets connected=True
        connect_started = asyncio.Event()

        class HangingWs:
            closed = False
            async def connect(self):
                connect_started.set()
                await asyncio.sleep(5.0)
            async def close(self):
                self.closed = True

        obs = ObsAdapter(ws_factory=lambda _u, **_kw: HangingWs())
        obs.configure({"obs": True, "obsUrl": "ws://127.0.0.1:4455"})
        task = asyncio.create_task(obs.run_forever())
        try:
            await asyncio.wait_for(connect_started.wait(), timeout=2.0)
            obs.configure({"obs": False, "obsUrl": "ws://127.0.0.1:4455"})
            await asyncio.sleep(0.05)
            self.assertFalse(obs.state["connected"])
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        # 3. SecretStore.get(): temporary errors/timeouts are NOT cached; definite miss expires after TTL
        ss = SecretStore(miss_ttl=0.05)
        with patch("omapill.storage.subprocess.run", side_effect=[
            subprocess.TimeoutExpired(["secret-tool"], 10),
            MagicMock(returncode=1, stdout=b"", stderr=b"keyring is locked"),
            MagicMock(returncode=0, stdout=b"unlocked-secret\n", stderr=b""),
        ]) as run_mock:
            self.assertIsNone(ss.get("clipboard-key"))
            self.assertIsNone(ss.get("clipboard-key"))
            self.assertEqual(ss.get("clipboard-key"), "unlocked-secret")
            self.assertEqual(run_mock.call_count, 3)

        # Definite miss caches briefly then expires after miss_ttl
        with patch("omapill.storage.subprocess.run", return_value=MagicMock(returncode=1, stdout=b"", stderr=b"")) as miss_mock:
            self.assertIsNone(ss.get("absent-key"))
            self.assertIsNone(ss.get("absent-key"))
            self.assertEqual(miss_mock.call_count, 1)
            time.sleep(0.06)
            self.assertIsNone(ss.get("absent-key"))
            self.assertEqual(miss_mock.call_count, 2)

    async def test_m_r2_10_dnd_fallback_failure_and_streaming_precedence(self):
        # 1. DND fallback non-zero exit returns False
        fail_runner = AsyncMock(side_effect=CommandError("failed", returncode=1))
        self.assertFalse(await apply_system_dnd(
            True, runner=fail_runner, which=lambda n: "/usr/bin/omarchy-dnd" if n == "omarchy-dnd" else None
        ))
        self.assertFalse(await apply_system_dnd(
            True, runner=fail_runner, which=lambda n: "/usr/bin/makoctl" if n == "makoctl" else None
        ))

        # 2. Astra exact mode sequence: OBS live -> meeting approaches -> meeting leaves -> STAYS streaming!
        modes = ModeManager()
        modes.on_obs_state(True)
        self.assertEqual(modes.current, "streaming")
        modes.on_meeting_proximity(120.0)
        self.assertEqual(modes.current, "streaming")
        modes.on_meeting_proximity(None)
        self.assertEqual(modes.current, "streaming")
        modes.on_obs_state(False)
        self.assertEqual(modes.current, "coding")


class Wave4QmlAndPickerContractTests(unittest.IsolatedAsyncioTestCase):
    """M-R2-06, M-R2-11, M-R2-12, L-R2-01, L-R2-03."""

    def test_m_r2_11_shelf_rejects_out_of_range_row_20_and_large_row_19(self):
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
            "let cards = ['nowplaying', 'focus', 'meetings'], selected = ['nowplaying', 'focus', 'meetings'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], focus: [2, 0, 'm'], meetings: [4, 0, 'l']};\n"
            "let savedLayout = null;\n"
            "function setting(k, v) { savedLayout = v; }\n"
            f"function sizeOf(id) {{{extract('function sizeOf(id) {')}}}\n"
            f"function unitsOf(id) {{{extract('function unitsOf(id) {')}}}\n"
            f"let placed = (function() {{{extract('readonly property var placed: {')}}})();\n"
            f"function slotOf(id) {{{extract('function slotOf(id) {')}}}\n"
            f"function fitsAt(id, col, row) {{{extract('function fitsAt(id, col, row) {')}}}\n"
            f"function saveLayout(next) {{{extract('function saveLayout(next) {')}}}\n"
            f"function dropCard(id, col, row) {{{extract('function dropCard(id, col, row) {')}}}\n"
            "dropCard('nowplaying', 0, 20);\n"
            "const afterRow20 = savedLayout;\n"
            "dropCard('meetings', 0, 19);\n"
            "const afterLarge19 = savedLayout;\n"
            "dropCard('nowplaying', 0, 19);\n"
            "const afterValid19 = savedLayout;\n"
            "console.log(JSON.stringify({afterRow20, afterLarge19, afterValid19}));\n"
        )
        res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
        out = json.loads(res.stdout)
        self.assertIsNone(out["afterRow20"], "Row 20 must NOT be saved!")
        self.assertIsNone(out["afterLarge19"], "2-row card at row 19 (19+2 > 20) must NOT be saved!")
        self.assertIsNotNone(out["afterValid19"])
        self.assertTrue(_valid_shelf_layout(out["afterValid19"]))

    async def test_m_r2_12_teleprompter_bounded_read_and_picker_preserves_spaces(self):
        tp = (ROOT / "CardTeleprompter.qml").read_text()
        self.assertIn("readText: true", tp)
        self.assertIn('"files.readText"', tp)
        self.assertNotIn("FileView", tp)

        # Picker preserves filenames with trailing spaces (strips only \r\n, not spaces)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spaced = root / "script with trailing space .txt "
            spaced.write_text("hello teleprompter")
            store = Store(root / "state", key=b"t" * 32)
            try:
                bridge = Bridge(store=store, emit=lambda _m: None)
                with patch("omapill.bridge.shutil.which", side_effect=lambda n: "/usr/bin/zenity" if n == "zenity" else None), \
                     patch("omapill.bridge.run", AsyncMock(return_value=str(spaced) + "\n")):
                    res = await bridge._pick_files({"target": "teleprompter", "readText": True})
                self.assertFalse(res["cancelled"])
                self.assertEqual(res["path"], str(spaced.resolve()))
                self.assertEqual(res["text"], "hello teleprompter")

                # Bounded files.readText caps read cleanly
                big = root / "big.txt"
                big.write_text("X" * 300_000)
                read_res = await bridge.dispatch("files.readText", {"path": str(big), "target": "teleprompter"})
                self.assertEqual(len(read_res["text"]), 50000)
            finally:
                store.db.close()

    def test_m_r2_06_l_r2_01_l_r2_03_service_dropzones_and_widget_contracts(self):
        svc = (ROOT / "Service.qml").read_text()
        self.assertIn("signal actionResult(string action, var result, string id)", svc)
        self.assertIn("signal actionFailed(string action, string error, string id)", svc)
        self.assertIn("return id;", svc)
        self.assertIn("615000", svc)
        self.assertIn("135000", svc)

        dz = (ROOT / "DropZones.qml").read_text()
        self.assertIn("pendingId", dz)
        self.assertIn("classifyId", dz)
        self.assertIn("reqId !== root.pendingId", dz)
        self.assertIn("result.copied === false", dz)

        widget = (ROOT / "Widget.qml").read_text()
        self.assertIn('action !== "activity.click"', widget)
        self.assertIn('nav === "shelf.open"', widget)
        self.assertIn('nav === "homelab.open"', widget)
        self.assertIn('nav === "dictation.toggle"', widget)


if __name__ == "__main__":
    unittest.main()
