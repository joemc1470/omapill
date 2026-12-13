import asyncio
import base64
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from omapill.approvals import Approvals
from omapill.storage import Store
from omapill.calendar import normalize_events
from omapill.common import local_file, safe_url
from omapill.codex import approval_result

class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self): self.a = Approvals()
    def new(self, session="one", timeout=300):
        return self.a.create({"provider": "Codex", "session": session, "details": {"command": "printf test"}}, timeout)
    async def test_allow_once_and_double_click(self):
        identity = self.new(); waiter = asyncio.create_task(self.a.wait(identity)); await asyncio.sleep(0)
        fingerprint = self.a.records()[0]["fingerprint"]
        self.a.resolve(identity, fingerprint, "allow")
        self.assertEqual(await waiter, "allow")
        with self.assertRaises(ValueError): self.a.resolve(identity, fingerprint, "allow")
    async def test_mismatched_preview_rejected(self):
        identity = self.new()
        with self.assertRaises(ValueError): self.a.resolve(identity, "different", "allow")
        self.assertEqual(len(self.a.records()), 1)
        self.a.close()
    async def test_sessions_do_not_cross(self):
        first, second = self.new("A"), self.new("B")
        a, b = asyncio.create_task(self.a.wait(first)), asyncio.create_task(self.a.wait(second))
        await asyncio.sleep(0)
        self.a.resolve(first, self.a.pending[first][0]["fingerprint"], "allow")
        self.assertEqual(await a, "allow"); self.assertFalse(b.done())
        self.a.close(); self.assertEqual(await b, "deny")
    async def test_expired_request_denied(self):
        identity = self.new(); self.a.pending[identity][0]["expires"] = 0
        with self.assertRaises(ValueError): self.a.resolve(identity, self.a.pending[identity][0]["fingerprint"], "allow")
        self.assertEqual(await self.a.wait(identity), "deny")
    async def test_cancel_clears_request(self):
        identity = self.new(); waiter = asyncio.create_task(self.a.wait(identity)); await asyncio.sleep(0)
        self.a.cancel(identity); self.assertEqual(await waiter, "deny"); self.assertEqual(self.a.records(), [])
    async def test_only_explicit_decisions(self):
        identity = self.new()
        with self.assertRaises(ValueError): self.a.resolve(identity, self.a.pending[identity][0]["fingerprint"], "yes")
        self.a.close()
    async def test_shutdown_denies(self):
        identity = self.new(); waiter = asyncio.create_task(self.a.wait(identity)); await asyncio.sleep(0)
        self.a.close(); self.assertEqual(await waiter, "deny")
    async def test_unknown_provider_rejected(self):
        for bad in ("", None, "bad provider", "../evil", "-flag", "x" * 25, "a;rm"):
            with self.assertRaises(ValueError): self.a.create({"provider": bad, "session": "x"})

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.path = Path(self.tmp.name)
        self.store = Store(self.path / "state", key=b"x" * 32)
    def tearDown(self): self.store.db.close(); self.tmp.cleanup()
    def test_tray_never_deletes_source(self):
        source = self.path / "a file; $(bad).txt"; source.write_text("keep")
        self.store.add_files([source.as_uri(), str(source)])
        self.assertEqual(len(self.store.files()), 1)
        self.store.remove_file(self.store.files()[0]["id"])
        self.assertEqual(source.read_text(), "keep")
    def test_missing_file_is_visible(self):
        p = self.path / "x"; p.write_text("a"); self.store.add_files([str(p)]); p.unlink()
        self.assertFalse(self.store.files()[0]["exists"])
        with self.assertRaises(FileNotFoundError): self.store.file(self.store.files()[0]["id"])
    def test_remote_url_rejected(self):
        for uri in ("file://evil/tmp/x", "https://example.org/a"):
            with self.assertRaises(ValueError): local_file(uri)
    def test_clipboard_dedup_and_sensitive(self):
        self.store.capture("text/plain", b"one"); self.store.capture("text/plain", b"one")
        self.store.capture("text/plain", b"secret", sensitive=True)
        self.assertEqual(len(self.store.clipboard()), 1)
    def test_history_bounded(self):
        for i in range(120): self.store.capture("text/plain", str(i).encode())
        self.assertEqual(len(self.store.clipboard()), 100)
    def test_pinned_encryption_and_reload(self):
        try: import cryptography
        except ImportError: self.skipTest("cryptography required")
        secret = b"unique-secret-text-12345"
        self.store.capture("text/plain", secret)
        identity = self.store.clipboard()[0]["id"]
        self.store.pin(identity, True)
        self.assertNotIn(secret, (self.path / "state/store.sqlite3").read_bytes())
        other = Store(self.path / "state", key=b"x" * 32)
        self.assertEqual(base64.b64decode(other.clip(identity)["data"]), secret)
        other.pin(identity, False); other.db.close()
        final = Store(self.path / "state", key=b"x" * 32)
        self.assertEqual(final.clipboard(), []); final.db.close()
    def test_unpinned_content_not_persisted(self):
        self.store.capture("text/plain", b"ephemeral")
        other = Store(self.path / "state", key=b"x" * 32)
        self.assertEqual(other.clipboard(), []); other.db.close()
    def test_invalid_mime_and_large_payload_ignored(self):
        self.assertFalse(self.store.capture("text/html", b"<script>"))
        self.assertFalse(self.store.capture("text/plain", b"x" * (4 * 1024 * 1024 + 1)))

class CalendarTests(unittest.TestCase):
    def event(self, **changes):
        value = {"id": "a", "iCalUID": "uid", "start": {"dateTime": "2026-09-26T10:00:00Z"}, "end": {"dateTime": "2026-09-26T11:00:00Z"}, "summary": "Meeting", "hangoutLink": "https://meet.google.com/abc"}
        value.update(changes); return value
    def test_duplicate_calendars_and_join(self):
        result = normalize_events([self.event(), self.event(id="other")], 0)
        self.assertEqual(len(result), 1); self.assertEqual(result[0]["join"], "https://meet.google.com/abc")
    def test_canceled_declined_excluded_all_day_kept(self):
        self.assertEqual(normalize_events([self.event(status="cancelled"), self.event(attendees=[{"self": True, "responseStatus": "declined"}])], 0), [])
        day = normalize_events([self.event(start={"date": "2026-09-26"}, end={"date": "2026-09-27"})], 0)
        self.assertEqual((day[0]["allDay"], day[0]["startDate"]), (True, "2026-09-26"))
    def test_malicious_join_omitted(self):
        self.assertEqual(normalize_events([self.event(hangoutLink="file:///tmp/run.sh")], 0)[0]["join"], "")
    def test_ended_event_excluded(self): self.assertEqual(normalize_events([self.event()], 9999999999), [])

class ProtocolTests(unittest.TestCase):
    def test_codex_maps_only_allow_to_accept(self):
        self.assertEqual(approval_result("allow"), {"decision": "accept"})
        for value in (None, "true", "yes", "deny"): self.assertEqual(approval_result(value), {"decision": "decline"})
    def test_claude_merge_preserves_existing_hooks(self):
        spec = importlib.util.spec_from_file_location("integrate", Path(__file__).parents[1] / "scripts/integrate.py")
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        value = {"hooks": {"PermissionRequest": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "my-policy"}]}]}, "permissions": {"deny": ["Bash(rm *)"]}}
        for _ in range(2): module.merge_claude(value, Path("/a path/omapill"))
        self.assertEqual(len(value["hooks"]["PermissionRequest"]), 2)
        self.assertEqual(value["permissions"]["deny"], ["Bash(rm *)"])
        module.merge_claude(value, Path("/a path/omapill"), True)
        self.assertEqual(len(value["hooks"]["PermissionRequest"]), 1)

if __name__ == "__main__": unittest.main()


class IconFontDoctorTests(unittest.TestCase):
    def test_icon_font_detection(self):
        from unittest.mock import patch, MagicMock
        from omapill import cli
        with patch("omapill.cli.shutil.which", return_value=None):
            self.assertFalse(cli.icon_font_installed())
        with patch("omapill.cli.shutil.which", return_value="/usr/bin/fc-list"), \
             patch("omapill.cli.subprocess.run", return_value=MagicMock(stdout="Material Symbols Rounded\n")):
            self.assertTrue(cli.icon_font_installed())
        with patch("omapill.cli.shutil.which", return_value="/usr/bin/fc-list"), \
             patch("omapill.cli.subprocess.run", return_value=MagicMock(stdout="")):
            self.assertFalse(cli.icon_font_installed())

