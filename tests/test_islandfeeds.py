import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from omapill import islandfeeds

ARGV = ["qs", "-p", "/usr/share/omarchy/shell", "ipc", "call", "nixfred.blip", "goto", "15551234567"]

def popup(**over):
    entry = {"id": 7, "originalId": 7, "app": "Blip", "summary": "Alex", "body": "On my way",
             "execArgv": json.dumps(ARGV), "timestamp": 1790600000000}
    entry.update(over); return entry

class BlipToastTests(unittest.TestCase):
    def test_message_toast_is_read(self):
        t = islandfeeds.blip_toast(popup())
        self.assertEqual((t["name"], t["text"], t["chat"], t["at"]), ("Alex", "On my way", "15551234567", 1790600000.0))
    def test_argv_may_be_a_list(self):
        self.assertEqual(islandfeeds.blip_toast(popup(execArgv=ARGV))["chat"], "15551234567")
    def test_code_toasts_and_other_apps_are_ignored(self):
        self.assertIsNone(islandfeeds.blip_toast(popup(execArgv="")))            # security-code toast: transient, no argv
        self.assertIsNone(islandfeeds.blip_toast(popup(app="vesktop")))
        self.assertIsNone(islandfeeds.blip_toast(popup(execArgv=json.dumps(ARGV[:-2] + ["read", "x"]))))
        self.assertIsNone(islandfeeds.blip_toast(popup(execArgv=json.dumps(ARGV[:-1] + ["$(rm -rf ~)"]))))
        self.assertIsNone(islandfeeds.blip_toast(popup(execArgv="not json")))
    def test_transient_toasts_are_ignored(self):
        self.assertIsNone(islandfeeds.blip_toast(popup(transient=True)))
    def test_notify_call_from_busctl_monitor(self):
        record = {"type": "method_call", "member": "Notify", "sender": ":1.9", "cookie": 4, "timestamp-realtime": 1790600239693667,
                  "payload": {"type": "susssasa{sv}i", "data": ["Blip", 0, "", "Alex", "On my way", [],
                              {"omarchy-exec-argv": {"type": "s", "data": json.dumps(ARGV)}, "urgency": {"type": "y", "data": 1}}, 8000]}}
        t = islandfeeds.blip_toast(islandfeeds.notify_entry(record))
        self.assertEqual((t["id"], t["name"], t["chat"], round(t["at"])), (":1.9/4", "Alex", "15551234567", 1790600240))
        code = json.loads(json.dumps(record)); code["payload"]["data"][6] = {"transient": {"type": "b", "data": True}}
        self.assertIsNone(islandfeeds.blip_toast(islandfeeds.notify_entry(code)))
        self.assertIsNone(islandfeeds.notify_entry({"type": "method_return", "member": "Notify"}))
    def test_avatar_uses_blips_cache_key(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            folder = Path(tmp) / "blip/avatars"; folder.mkdir(parents=True)
            key = hashlib.sha256(b"+15551234567").hexdigest()[:32]
            (folder / (key + ".jpg")).write_bytes(b"x")
            self.assertTrue(islandfeeds.avatar_for("15551234567").endswith(key + ".jpg"))
            self.assertEqual(islandfeeds.avatar_for("someone@example.com"), "")

class WeatherTests(unittest.TestCase):
    def test_parse_open_meteo(self):
        self.assertEqual(islandfeeds.parse_open_meteo({"current": {"temperature_2m": 61.6, "weather_code": 0, "is_day": 1}}),
                         {"temp": 62, "code": 0, "day": True})
        self.assertIsNone(islandfeeds.parse_open_meteo({"current": {"temperature_2m": None, "weather_code": 0}}))
        self.assertIsNone(islandfeeds.parse_open_meteo({}))
    def test_no_location_means_no_weather(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}):
            self.assertIsNone(islandfeeds.weather_location())
            f = Path(tmp) / ".local/state/omarchy/settings"; f.mkdir(parents=True)
            (f / "weather.json").write_text(json.dumps({"name": "Springfield", "latitude": "39.8", "longitude": "-89.6"}))
            self.assertEqual(islandfeeds.weather_location(), {"name": "Springfield", "latitude": 39.8, "longitude": -89.6})
    def test_temperature_unit(self):
        with patch.dict(os.environ, {"LC_ALL": "", "LC_MEASUREMENT": "", "LANG": "en_US.UTF-8"}):
            self.assertEqual(islandfeeds.temperature_unit(), "fahrenheit")
            self.assertEqual(islandfeeds.temperature_unit({"temperatureUnit": "celsius"}), "celsius")
        with patch.dict(os.environ, {"LC_ALL": "", "LC_MEASUREMENT": "", "LANG": "de_DE.UTF-8"}):
            self.assertEqual(islandfeeds.temperature_unit(), "celsius")
            self.assertEqual(islandfeeds.temperature_unit({"temperatureUnit": "bogus"}), "celsius")

class PopupTrackerTests(unittest.TestCase):
    def call(self, app, sender, cookie, argv=ARGV, at=1790600000000000):
        return {"type": "method_call", "member": "Notify", "sender": sender, "cookie": cookie, "timestamp-realtime": at,
                "payload": {"data": [app, 0, "", "Alex", "hi", [], {"omarchy-exec-argv": {"type": "s", "data": json.dumps(argv)}}, 8000]}}
    def ret(self, dest, cookie, nid):
        return {"type": "method_return", "destination": dest, "reply_cookie": cookie, "payload": {"type": "u", "data": [nid]}}
    def test_newest_live_blip_popup(self):
        t = islandfeeds.PopupTracker()
        self.assertIsNotNone(t.feed(self.call("Blip", ":1.5", 3)))
        t.feed(self.ret(":1.5", 3, 41))
        self.assertTrue(t.newest_is("15551234567", 1790600002))
        self.assertFalse(t.newest_is("15551234567", 1790600020))           # too old: popup likely gone
        self.assertIsNone(t.feed(self.call("vesktop", ":1.6", 1)))         # another app pops on top
        t.feed(self.ret(":1.6", 1, 42))
        self.assertFalse(t.newest_is("15551234567", 1790600002))
        t.feed({"type": "signal", "member": "NotificationClosed", "payload": {"data": [42, 2]}})
        self.assertTrue(t.newest_is("15551234567", 1790600002))
        t.feed({"type": "signal", "member": "NotificationClosed", "payload": {"data": [41, 1]}})
        self.assertFalse(t.newest_is("15551234567", 1790600002))
