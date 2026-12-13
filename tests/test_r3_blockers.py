"""Regression tests for Astra Round 3 findings (H-R3-01..H-R3-03, M-R3-01..M-R3-07)."""
from __future__ import annotations

import asyncio
import errno
import importlib.util
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omapill import bridge as bridge_mod
from omapill import deploy_helpers, drop_actions
from omapill.adapters import homelab


def _load_deploy():
    spec = importlib.util.spec_from_file_location("deploy_r3", ROOT / "scripts" / "deploy.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _make_webp(chunks: list[tuple[bytes, bytes]]) -> bytes:
    body = bytearray(b"WEBP")
    for fourcc, payload in chunks:
        body += fourcc + struct.pack("<I", len(payload)) + payload
        if len(payload) & 1:
            body += b"\x00"
    return b"RIFF" + struct.pack("<I", len(body)) + bytes(body)


class Round3BlockersTest(unittest.IsolatedAsyncioTestCase):
    def test_h_r3_03_remote_manifest_verifier_compiles_and_runs_under_all_opt_levels(self):
        deploy = _load_deploy()
        script = deploy._remote_post_sync_script(
            staging_rel=".config/omarchy/plugins/.omapill-staging.t1",
            prev_rel=".config/omarchy/plugins/.omapill-prev.t1",
            stamp="20261213T070000Z-r3test",
            validate=False,
            restart=True,
            require_reload=False,
            keep_backups=3,
            expected_sha="abcdef123456",
            expected_version="2.0.0",
        )
        tokens = shlex.split(script)
        py_snippets = [
            tokens[i + 2]
            for i in range(len(tokens) - 2)
            if tokens[i] == "python3" and tokens[i + 1] == "-c"
        ]
        self.assertGreaterEqual(len(py_snippets), 4)
        for src in py_snippets:
            for opt in (0, 1, 2):
                compile(src, "<remote_snippet>", "exec", optimize=opt)

        # End-to-end successful remote transaction simulation (no reload binary -> skipped).
        with tempfile.TemporaryDirectory() as tmp:
            remote_home = Path(tmp)
            r_dest = remote_home / deploy.PLUGIN_REL
            (r_dest / "omapill").mkdir(parents=True)
            (r_dest / "omapill" / "__init__.py").write_text("# old\n")
            (r_dest / "manifest.json").write_text(json.dumps({
                "id": deploy.PLUGIN_ID,
                "version": "1.0.0",
                "gitSha": "oldsha000000",
            }))
            r_staging_rel = f"{deploy.PLUGINS_PARENT_REL}/.omapill-staging.ok"
            r_prev_rel = f"{deploy.PLUGINS_PARENT_REL}/.omapill-prev.ok"
            r_staging = remote_home / r_staging_rel
            (r_staging / "omapill").mkdir(parents=True)
            (r_staging / "omapill" / "__init__.py").write_text("# new\n")
            (r_staging / "manifest.json").write_text(json.dumps({
                "id": deploy.PLUGIN_ID,
                "version": "2.0.0",
                "gitSha": "newsha111111",
            }))
            ok_script = deploy._remote_post_sync_script(
                staging_rel=r_staging_rel,
                prev_rel=r_prev_rel,
                stamp="20261213T070000Z-ok1234",
                validate=False,
                restart=False,
                require_reload=False,
                keep_backups=2,
                expected_sha="newsha111111",
                expected_version="2.0.0",
            )
            proc = subprocess.run(
                ["sh", "-s"],
                input=ok_script,
                text=True,
                capture_output=True,
                env=dict(os.environ, HOME=str(remote_home)),
            )
            self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}")
            self.assertIn("OMAPILL_RELOAD=skipped", proc.stdout)
            live = json.loads((r_dest / "manifest.json").read_text("utf-8"))
            self.assertEqual(live["gitSha"], "newsha111111")
            self.assertFalse((remote_home / r_prev_rel).exists())

    def test_m_r3_01_backup_pruning_checks_manifest_id_ownership(self):
        with tempfile.TemporaryDirectory() as tmp:
            backups = Path(tmp) / "backups"
            backups.mkdir()
            other = backups / "omapill-backup-20261213T010000Z-other1"
            (other / "plugin").mkdir(parents=True)
            (other / "plugin" / "manifest.json").write_text(json.dumps({"id": "other.plugin", "version": "1.0.0"}))
            for i in range(4):
                own = backups / f"omapill-backup-20261213T0{i + 2}0000Z-own{i}"
                (own / "plugin").mkdir(parents=True)
                (own / "plugin" / "manifest.json").write_text(json.dumps({"id": deploy_helpers.PLUGIN_ID, "version": "2.0.0"}))
            self.assertFalse(deploy_helpers.is_managed_backup_dir(other))
            removed = deploy_helpers.prune_backups(backups, keep=2)
            self.assertEqual(len(removed), 2)
            self.assertTrue(other.exists(), "Unrelated plugin backup was deleted!")

    async def test_h_r3_01_ha_url_change_never_reuses_previous_server_token(self):
        adapter = homelab.HomelabAdapter()
        adapter.configure({
            "homelab": True,
            "haUrl": "https://first.invalid",
            "haToken": "first-secret",
            "haUseKeyring": False,
        })
        # URL-only reconfiguration with stale token string carried over: MUST drop old token!
        adapter.configure({
            "homelab": True,
            "haUrl": "https://second.invalid",
            "haToken": "first-secret",
            "haUseKeyring": False,
        })
        cfg = await adapter._capture_request_config()
        assert cfg is not None
        self.assertEqual(cfg.url, "https://second.invalid")
        self.assertEqual(cfg.token, "")

        # Keyring lookups MUST be scoped per origin!
        seen_origins: list[str] = []

        def fake_lookup(service="omapill", key="ha_token", *, origin=""):
            seen_origins.append(origin)
            return "tok-first" if origin == "https://first.invalid:443" else ""

        with patch.object(homelab, "lookup_ha_token_from_keyring", side_effect=fake_lookup):
            a2 = homelab.HomelabAdapter()
            a2.configure({"homelab": True, "haUrl": "https://first.invalid", "haUseKeyring": True})
            c1 = await a2._capture_request_config()
            a2.configure({"homelab": True, "haUrl": "https://second.invalid", "haUseKeyring": True})
            c2 = await a2._capture_request_config()
        assert c1 is not None and c2 is not None
        self.assertEqual(c1.token, "tok-first")
        self.assertEqual(c2.token, "")
        self.assertEqual(seen_origins, ["https://first.invalid:443", "https://second.invalid:443"])

    def test_h_r3_02_nested_printer_dict_never_leaks_through_rendered_state(self):
        adapter = homelab.HomelabAdapter()
        adapter.configure({
            "homelab": True,
            "haUrl": "https://ha.invalid",
            "haUseKeyring": False,
            "haPrinters": [{"id": "x", "name": {"privateKey": "nested-canary"}}],
        })
        adapter.apply_states([])
        snap = adapter.snapshot()
        raw = json.dumps(snap)
        self.assertNotIn("nested-canary", raw)
        self.assertNotIn("privateKey", raw)
        self.assertEqual(snap["printers"][0]["name"], "x")

    def test_m_r3_04_malformed_url_never_crashes_public_sanitizer(self):
        self.assertEqual(bridge_mod._sanitize_public_url("https://[bad"), "")
        self.assertEqual(bridge_mod._sanitize_public_url("https://ha.invalid:99999/x"), "")
        self.assertEqual(bridge_mod._sanitize_public_url("https://ha.invalid/?token=secret"), "https://ha.invalid/")

    async def test_m_r3_03_clipboard_delete_during_deferred_restore_never_resurrects_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp, "XDG_CONFIG_HOME": tmp, "XDG_RUNTIME_DIR": tmp}):
                from omapill.storage import Store
                store = Store()
                try:
                    # Seed encrypted pin directly in SQLite.
                    key = b"k" * 32
                    store.key = key
                    store.capture("text/plain", b"super-secret-pin", False)
                    identity = store.history[0]["id"]
                    store.pin(identity, True)
                    store.history = []
                    store._pin_payloads.clear()
                    store._pins_loaded = False

                    rows = store.read_pin_rows()
                    self.assertEqual(len(rows), 1)
                    # Simulate concurrent deletion BEFORE apply_loaded_pins runs!
                    dec_key, decrypted = store.decrypt_pin_rows(rows)
                    store.delete_clip(identity)
                    store.apply_loaded_pins(dec_key, decrypted)
                    self.assertEqual(store.db.execute("SELECT count(*) FROM pins").fetchone()[0], 0)
                    self.assertFalse(any(e["id"] == identity for e in store.history))
                    self.assertNotIn(identity, store._pin_payloads)
                finally:
                    store.db.close()

    def test_m_r3_05_webp_rejects_empty_image_chunks(self):
        for fourcc in (b"VP8 ", b"VP8L", b"ANMF"):
            bad = _make_webp([(fourcc, b"")])
            with self.assertRaises(ValueError, msg=f"Accepted 0-byte {fourcc!r}"):
                drop_actions._verify_stripped_webp_bytes(bad)
        # Valid VP8L lossless 1x1 header (signature 0x2F + 4 packed dimension bytes)
        valid_vp8l = _make_webp([(b"VP8L", b"\x2f\x00\x00\x00\x00")])
        drop_actions._verify_stripped_webp_bytes(valid_vp8l)

    async def test_m_r3_06_image_reads_strictly_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big = root / "big.png"
            big.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 100)
            with patch.object(drop_actions, "MAX_IMAGE_BYTES", 32):
                with self.assertRaises(ValueError):
                    drop_actions._read_bounded_bytes(big, drop_actions.MAX_IMAGE_BYTES, "Image")

    async def test_m_r3_07_zip_cancel_during_exdev_publish_leaves_zero_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "out"
            out_dir.mkdir()
            f1 = root / "a.bin"
            f2 = root / "b.bin"
            f1.write_bytes(b"A" * (512 * 1024))
            f2.write_bytes(b"B" * (512 * 1024))

            entered_fallback = threading.Event()
            release_fallback = threading.Event()
            orig_open = Path.open

            def slow_exdev_open(self_path, mode="r", *args, **kwargs):
                fh = orig_open(self_path, mode, *args, **kwargs)
                if self_path.name == "bundle.zip" and "rb" in mode:
                    entered_fallback.set()
                    release_fallback.wait(timeout=5)
                return fh

            def exdev_link(src, dst):
                if Path(src).name == "bundle.zip":
                    raise OSError(errno.EXDEV, "Invalid cross-device link")
                return os.link(src, dst)

            with (
                patch.object(drop_actions.os, "link", side_effect=exdev_link),
                patch.object(Path, "open", autospec=True, side_effect=slow_exdev_open),
            ):
                task = asyncio.create_task(
                    drop_actions.zip_and_copy_paths(
                        [str(f1), str(f2)],
                        output_dir=out_dir,
                        which=lambda _n: "/usr/bin/wl-copy",
                    )
                )
                self.assertTrue(await asyncio.to_thread(entered_fallback.wait, 5))
                task.cancel()
                release_fallback.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

            leftovers = list(out_dir.iterdir())
            self.assertEqual(leftovers, [], f"Cancelled cross-FS ZIP left behind files: {leftovers}")


if __name__ == "__main__":
    unittest.main()
