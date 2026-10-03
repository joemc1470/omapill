"""The OmaCal port: parser, bar selection (in several timezones), reminder dedupe,
quick-add payload, Google normalization and the quick-add shortcut."""
import asyncio
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
from omapill import calmodel as cm
from omapill import shortcut
from omapill.calendar import Calendar, normalize_events, upcoming_meetings, can_write, WRITE_SCOPE, READ_SCOPES

ZONES = ["UTC", "America/New_York", "America/Los_Angeles", "Europe/Berlin", "Asia/Tokyo", "Pacific/Kiritimati"]
TODAY = date(2026, 9, 29)   # a Tuesday


def timed(title, key, start, end, tz, reminders=(), color="#4285f4", ident=None):
    return {"key": (ident or title) + "@" + key + start, "id": ident or title, "title": title, "allDay": False,
            "start": cm.wall(key, start, tz), "end": cm.wall(key, end, tz) if end > start else cm.wall(cm.add_days(key, 1), end, tz),
            "startDate": None, "endDate": None, "calendarId": "c", "calendar": "Work", "color": color,
            "location": "", "join": "https://meet.google.com/abc", "link": "https://www.google.com/calendar/event?eid=x",
            "reminders": list(reminders), "recurring": False}


def allday(title, first, end, reminders=(), color="#33b679"):
    return {"key": title + "@" + first, "id": title, "title": title, "allDay": True, "start": None, "end": None,
            "startDate": first, "endDate": end, "calendarId": "c", "calendar": "Family", "color": color,
            "location": "", "join": "", "link": "https://www.google.com/calendar/event?eid=y",
            "reminders": list(reminders), "recurring": False}


class ParserTests(unittest.TestCase):
    def test_clock(self):
        cases = {"9": "09:00", "930": "09:30", "9:30": "09:30", "21.30": "21:30", "9pm": "21:00", "9:30pm": "21:30",
                 "9:30 am": "09:30", "12am": "00:00", "12pm": "12:00", "0": "00:00", "2359": "23:59", "9h15": "09:15"}
        for text, expected in cases.items(): self.assertEqual(cm.parse_clock(text), expected, text)
        for bad in ("", "25", "9:75", "13pm", "noon", "0am", "9:3"): self.assertEqual(cm.parse_clock(bad), "", bad)

    def test_day(self):
        cases = {"": "2026-09-29", "today": "2026-09-29", "tomorrow": "2026-09-30", "tmr": "2026-09-30",
                 "fri": "2026-10-02", "friday": "2026-10-02", "tue": "2026-09-29", "next tue": "2026-10-06",
                 "mon": "2026-10-05", "next mon": "2026-10-12", "3 oct": "2026-10-03", "oct 3": "2026-10-03",
                 "3rd october": "2026-10-03", "3": "2026-10-03", "29": "2026-09-29", "28": "2026-10-28",
                 "31": "2026-10-31", "3 jan": "2027-01-03", "5 sep 2027": "2027-09-05", "+3": "2026-10-02",
                 "in 3 days": "2026-10-02", "in 2 weeks": "2026-10-13", "2w": "2026-10-13", "2026-12-25": "2026-12-25"}
        for text, expected in cases.items(): self.assertEqual(cm.parse_day(text, TODAY), expected, text)
        for bad in ("2026-02-30", "30 feb", "someday", "m", "13 smarch"): self.assertEqual(cm.parse_day(bad, TODAY), "", bad)

    def test_validate(self):
        r = cm.validate_event({"title": " Late show ", "day": "fri", "start": "10pm", "end": "1"}, TODAY)
        self.assertEqual((r["title"], r["date"], r["startTime"], r["endTime"], r["endDate"]),
                         ("Late show", "2026-10-02", "22:00", "01:00", "2026-10-03"))
        r = cm.validate_event({"title": "x", "day": "tomorrow", "start": "930"}, TODAY)
        self.assertEqual((r["endTime"], r["endDate"]), ("10:30", "2026-09-30"))    # no end = an hour
        r = cm.validate_event({"title": "x", "start": "23:30"}, TODAY)
        self.assertEqual((r["endTime"], r["endDate"]), ("00:30", "2026-09-30"))
        r = cm.validate_event({"title": "Trip", "day": "3 oct", "allDay": True, "endDay": "5 oct", "remind": "1d"}, TODAY)
        self.assertEqual((r["date"], r["endDate"], r["remind"]), ("2026-10-03", "2026-10-05", "1d"))
        for form in ({"title": "", "start": "9"}, {"title": "x", "start": "nine"}, {"title": "x", "start": "9", "end": "9:00"},
                     {"title": "x", "day": "blursday", "start": "9"}, {"title": "x", "allDay": True, "day": "fri", "endDay": "thu"}):
            with self.assertRaises(ValueError): cm.validate_event(form, TODAY)
        self.assertEqual(cm.validate_event({"title": "x", "start": "9", "remind": "7y"}, TODAY)["remind"], "")

    def test_describe(self):
        r = cm.validate_event({"title": "x", "day": "fri", "start": "10pm", "end": "1"}, TODAY)
        self.assertEqual(cm.describe_request(r), "Fri Oct 2 · 10:00pm – 1:00am (next day)")


class QuickAddPayloadTests(unittest.TestCase):
    NY = ZoneInfo("America/New_York")

    def test_timed_body_carries_the_dates_own_offset(self):
        r = cm.validate_event({"title": "Standup", "day": "3 oct", "start": "9:30", "end": "10", "location": "Room 1", "remind": "10m"}, TODAY)
        body = cm.google_event_body(r, self.NY)
        self.assertEqual(body, {"summary": "Standup", "location": "Room 1",
                                "start": {"dateTime": "2026-10-03T09:30:00-04:00"}, "end": {"dateTime": "2026-10-03T10:00:00-04:00"},
                                "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 10}]}})
        # DST ends 1 Nov 2026 in New York: the same wall time now carries -05:00.
        r = cm.validate_event({"title": "x", "day": "2026-11-01", "start": "9:30"}, TODAY)
        self.assertEqual(cm.google_event_body(r, self.NY)["start"]["dateTime"], "2026-11-01T09:30:00-05:00")

    def test_overnight_and_all_day(self):
        r = cm.validate_event({"title": "x", "day": "fri", "start": "22", "end": "1"}, TODAY)
        self.assertEqual(cm.google_event_body(r, self.NY)["end"]["dateTime"], "2026-10-03T01:00:00-04:00")
        r = cm.validate_event({"title": "Trip", "day": "3 oct", "allDay": True, "endDay": "5 oct"}, TODAY)
        body = cm.google_event_body(r, self.NY)
        self.assertEqual((body["start"], body["end"]), ({"date": "2026-10-03"}, {"date": "2026-10-06"}))  # end exclusive
        self.assertNotIn("reminders", body)     # blank reminder = the calendar's defaults

    def test_create_against_a_fake_google(self):
        calls = []
        class Secrets:
            def __init__(self, scope): self.value = json.dumps({"client": {"client_id": "id"}, "expires": 9e12,
                                                                "tokens": {"access_token": "AT", "refresh_token": "RT", "scope": scope}})
            def get(self, name): return self.value
            def put(self, name, value): self.value = value
        def http(url, data=None, token=None, json_body=None, method=None):
            calls.append((url, token, json_body, method))
            return {"id": "new1", "htmlLink": "https://www.google.com/calendar/event?eid=new1"}
        body = cm.google_event_body(cm.validate_event({"title": "x", "start": "9"}, TODAY), self.NY)
        # Read-only grant: refused before any request is made.
        api = Calendar(Secrets(" ".join(READ_SCOPES)), http)
        self.assertFalse(api.can_write())
        with self.assertRaises(PermissionError): api.create("primary", body)
        self.assertEqual(calls, [])
        api = Calendar(Secrets(" ".join(READ_SCOPES + [WRITE_SCOPE])), http)
        self.assertEqual(api.create("team@group.calendar.google.com", body), {"id": "new1", "link": "https://www.google.com/calendar/event?eid=new1"})
        url, token, sent, method = calls[0]
        self.assertEqual(url, "https://www.googleapis.com/calendar/v3/calendars/team%40group.calendar.google.com/events")
        self.assertEqual((token, sent, method), ("AT", body, "POST"))
        def refused(*a, **k): raise urllib.error.HTTPError("u", 403, "Forbidden", {}, None)
        with self.assertRaises(PermissionError): Calendar(Secrets(WRITE_SCOPE), refused).create("primary", body)

    def test_scope_is_an_exact_token(self):
        self.assertFalse(can_write({"tokens": {"scope": "https://www.googleapis.com/auth/calendar.events.readonly"}}))
        self.assertFalse(can_write({"tokens": {}}))
        self.assertTrue(can_write({"tokens": {"scope": "openid " + WRITE_SCOPE}}))


class BarTests(unittest.TestCase):
    """OmaCal's bar rules; wall-clock fixtures in each zone, so only the zone math varies."""
    def test_rules_in_every_zone(self):
        for name in ZONES:
            tz = ZoneInfo(name)
            with self.subTest(tz=name):
                k = "2026-09-29"
                at = lambda hhmm: cm.wall(k, hhmm, tz)
                standup = timed("Team standup", k, "10:00", "10:15", tz)
                review = timed("Design review", k, "13:00", "14:30", tz)
                dentist = timed("Dentist", cm.add_days(k, 1), "09:00", "10:00", tz, reminders=[1440])
                bday = allday("Alex's birthday", k, cm.add_days(k, 1))
                trip = allday("Trip", k, cm.add_days(k, 3), reminders=[0])
                events = [standup, review, dentist, bday, trip]
                # Before any window opens only the all-day trip (reminder at midnight) is named.
                self.assertEqual(cm.bar(events, at("08:00"), 15, tz)["label"], "Trip · today")
                # The dentist's 1-day reminder opened at 9:00; nothing timed is close yet.
                b = cm.bar(events, at("09:30"), 15, tz)
                self.assertEqual(b["title"], "Dentist"); self.assertEqual(b["rank"], 3)
                self.assertEqual(b["label"], "Dentist · tomorrow 9:00am  +1")
                # 12 minutes out: imminent beats everything.
                b = cm.bar(events, at("09:48"), 15, tz)
                self.assertEqual((b["label"], b["rank"]), ("Team standup · in 12m  +2", 1))
                # 16 minutes before a reminder-less event: not named yet (default lead 15).
                self.assertNotIn("Design review", [i.split(" · ")[0] for i in cm.bar(events, at("12:44"), 15, tz)["items"]])
                self.assertIn("Design review", [i.split(" · ")[0] for i in cm.bar(events, at("12:45"), 15, tz)["items"]])
                # Under way: "until", ending soonest first; an imminent one still outranks it.
                b = cm.bar(events, at("13:10"), 15, tz)
                self.assertEqual((b["label"], b["rank"]), ("Design review · until 2:30pm  +2", 2))
                self.assertEqual(cm.bar(events, at("13:10"), 15, tz, hour24=True)["when"], "until 14:30")
                # A birthday without a reminder is never named.
                self.assertTrue(all("birthday" not in i for i in cm.bar(events, at("13:10"), 15, tz)["items"]))
                # alertLeadMinutes widens the window for reminder-less events.
                self.assertEqual(cm.bar([review], at("12:20"), 45, tz)["when"], "in 40m")
                self.assertIsNone(cm.bar([review], at("12:20"), 15, tz))
                self.assertIsNone(cm.bar([review], at("14:30"), 15, tz))   # ended
                # Only the all-day trip left: rank 4, "today".
                b = cm.bar([trip], at("23:59"), 15, tz)
                self.assertEqual((b["label"], b["rank"]), ("Trip · today", 4))

    def test_all_day_days_never_shift_and_midnight_ends_do_not_spill(self):
        for name in ZONES:
            tz = ZoneInfo(name)
            with self.subTest(tz=name):
                self.assertEqual(cm.event_day_keys(allday("x", "2026-10-03", "2026-10-04"), tz), ["2026-10-03"])
                self.assertEqual(cm.event_day_keys(allday("x", "2026-10-03", "2026-10-06"), tz), ["2026-10-03", "2026-10-04", "2026-10-05"])
                late = timed("Late", "2026-10-03", "22:00", "00:00", tz)
                self.assertEqual(cm.event_day_keys(late, tz), ["2026-10-03"])
                red_eye = timed("Red eye", "2026-10-03", "22:00", "06:00", tz)
                self.assertEqual(cm.event_day_keys(red_eye, tz), ["2026-10-03", "2026-10-04"])
                self.assertEqual(cm.span_position(red_eye, "2026-10-04", tz), "last")

    def test_long_titles_are_capped(self):
        tz = ZoneInfo("UTC")
        e = timed("A" * 40, "2026-09-29", "10:00", "11:00", tz)
        self.assertEqual(len(cm.bar([e], cm.wall("2026-09-29", "09:50", tz), 15, tz)["title"]), cm.TITLE_LIMIT)


class GridTests(unittest.TestCase):
    def test_chips_collapse_past_three_colors(self):
        tz = ZoneInfo("UTC")
        day = [timed(str(i), "2026-09-29", "0%d:00" % i, "0%d:30" % i, tz, color=c)
               for i, c in enumerate(["#1", "#2", "#1", "#3", "#4", "#5"])]
        chips = cm.day_chips(day)
        self.assertEqual([(c["color"], c["count"]) for c in chips], [("#1", 2), ("#2", 1), ("", 3)])
        self.assertTrue(chips[-1]["overflow"])
        self.assertEqual(len(cm.day_chips(day[:4])), 3)

    def test_month_view(self):
        tz = ZoneInfo("America/New_York")
        now = cm.wall("2026-09-29", "10:05", tz)
        events = [timed("Standup", "2026-09-29", "10:00", "10:15", tz), allday("Trip", "2026-10-02", "2026-10-04")]
        view = cm.month_view("2026-09", events, now, tz)
        self.assertEqual(len(view["cells"]), 42)
        self.assertEqual(view["cells"][0]["key"], "2026-08-30")            # Sunday start
        self.assertEqual(view["title"], "September 2026")
        today = next(c for c in view["cells"] if c["today"])
        self.assertEqual((today["key"], today["count"]), ("2026-09-29", 1))
        self.assertTrue(view["days"]["2026-09-29"][0]["now"])
        self.assertEqual(view["days"]["2026-10-03"][0]["when"], "All day")
        self.assertEqual(cm.shift_month("2026-12", 1), "2027-01")
        self.assertEqual(cm.shift_month("2026-01", -1), "2025-12")
        start, end = cm.fetch_window("2026-09", now, tz)
        self.assertEqual(datetime.fromtimestamp(start, tz).isoformat(), "2026-08-30T00:00:00-04:00")
        self.assertGreaterEqual(end, now + 35 * 86400 - 86400)


class ReminderTests(unittest.TestCase):
    def test_due_once_and_stale_ones_skipped(self):
        tz = ZoneInfo("Europe/Berlin")
        e = timed("Standup", "2026-09-29", "10:00", "10:15", tz, reminders=[10, 30])
        at = lambda hhmm: cm.wall("2026-09-29", hhmm, tz)
        self.assertEqual(cm.due_reminders([e], at("09:29"), {}, tz), [])
        due = cm.due_reminders([e], at("09:30"), {}, tz)
        self.assertEqual([d["at"] for d in due], [at("09:30")])
        shown = {due[0]["key"]: at("09:30")}
        self.assertEqual(cm.due_reminders([e], at("09:31"), shown, tz), [])
        self.assertEqual([d["at"] for d in cm.due_reminders([e], at("09:50"), shown, tz)], [at("09:50")])
        # Came due 11 minutes ago while nothing was running: history, not news.
        self.assertEqual(cm.due_reminders([e], at("10:01"), {}, tz), [])

    def test_all_day_reminder_is_before_local_midnight(self):
        for name in ZONES:
            tz = ZoneInfo(name)
            e = allday("Trip", "2026-10-03", "2026-10-04", reminders=[15 * 60])   # 15h before = 9am the day before
            self.assertEqual(cm.reminder_times(e, tz), [cm.wall("2026-10-02", "09:00", tz)])

    def test_bridge_dedupe_survives_restart(self):
        from omapill.bridge import Bridge
        from omapill.storage import Store
        tz = None
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp + "/state", "XDG_RUNTIME_DIR": tmp}):
            now = cm.wall("2026-09-29", "09:30")
            e = timed("Standup", "2026-09-29", "10:00", "10:15", tz, reminders=[30])
            def bridge():
                b = Bridge(Store(Path(tmp) / "store", key=b"x" * 32), emit=lambda m: None)
                b.events = [e]; return b
            first = bridge()
            self.assertEqual(len(first.check_reminders(now + 5)), 1)
            self.assertEqual(first.check_reminders(now + 20), [])
            first.store.db.close(); first.approvals.close()
            second = bridge()                      # a shell restart: new process, same state dir
            self.assertEqual(second.check_reminders(now + 40), [])
            second.state["settings"]["calendarNotifications"] = False
            second.events = [timed("Other", "2026-09-29", "10:00", "10:15", tz, reminders=[30])]
            self.assertEqual(second.check_reminders(now + 50), [])
            second.store.db.close(); second.approvals.close()


class NormalizeTests(unittest.TestCase):
    META = {"id": "me@example.com", "name": "Personal", "color": "#9fe1e7", "reminders": [10]}

    def ev(self, **changes):
        value = {"id": "a", "iCalUID": "uid", "summary": "Meeting", "htmlLink": "https://www.google.com/calendar/event?eid=a",
                 "start": {"dateTime": "2026-09-29T14:00:00Z"}, "end": {"dateTime": "2026-09-29T15:00:00Z"}}
        value.update(changes); return value

    def test_all_day_reminders_and_links(self):
        out = normalize_events([(self.META, self.ev()), (self.META, self.ev(id="b", iCalUID="u2", start={"date": "2026-10-03"}, end={"date": "2026-10-04"},
                                reminders={"useDefault": False, "overrides": [{"method": "email", "minutes": 60}, {"method": "popup", "minutes": 900}]},
                                htmlLink="javascript:alert(1)"))])
        timed_event, day = out
        self.assertEqual((timed_event["reminders"], timed_event["color"], timed_event["calendar"]), ([10], "#9fe1e7", "Personal"))
        self.assertEqual((day["allDay"], day["startDate"], day["endDate"], day["reminders"], day["link"]), (True, "2026-10-03", "2026-10-04", [900], ""))

    def test_recurring_occurrences_are_distinct(self):
        # singleEvents=true returns one instance per occurrence, same iCalUID, different ids/starts.
        a = self.ev(id="s_20260929", recurringEventId="s")
        b = self.ev(id="s_20260930", recurringEventId="s", start={"dateTime": "2026-09-30T14:00:00Z"}, end={"dateTime": "2026-09-30T15:00:00Z"})
        out = normalize_events([(self.META, a), (self.META, b)])
        self.assertEqual(len(out), 2); self.assertNotEqual(out[0]["key"], out[1]["key"]); self.assertTrue(out[0]["recurring"])
        self.assertEqual(len(upcoming_meetings(out, out[0]["start"] - 60, days=2)), 2)

    def test_events_request_uses_google_expansion(self):
        urls = []
        class Secrets:
            def get(self, name): return json.dumps({"client": {}, "expires": 9e12, "tokens": {"access_token": "AT"}})
        def http(url, data=None, token=None, **k):
            urls.append(url); return {"items": [self.ev()]}
        events = Calendar(Secrets(), http).events(["primary"], 0, 86400, [dict(self.META, primary=True)])
        self.assertIn("singleEvents=true", urls[0]); self.assertIn("orderBy=startTime", urls[0])
        self.assertIn("timeMin=1970-01-01T00%3A00%3A00Z", urls[0])
        self.assertEqual(events[0]["calendar"], "Personal")


class ShortcutTests(unittest.TestCase):
    BINDS = ("bind\n\tmodmask: 64\n\tsubmap: \n\tkey: SPACE\n\tdescription: Omarchy menu\n\targ: 11\n\n"
             "bind\n\tmodmask: 72\n\tsubmap: \n\tkey: SPACE\n\tdescription: Apps menu\n\targ: 19\n\n"
             "bind\n\tmodmask: 65\n\tsubmap: \n\tkey: SPACE\n\tdescription: Toggle top bar\n\targ: 94\n")

    def test_parse(self):
        self.assertEqual(shortcut.parse("alt+shift+space"), {"text": "ALT + SHIFT + SPACE", "mask": 9, "key": "SPACE"})
        self.assertEqual(shortcut.parse("shift alt control k")["text"], "CTRL + ALT + SHIFT + K")
        self.assertEqual(shortcut.parse("")["text"], "")
        for bad in ("SPACE", "ALT + ALT + K", "HYPER + K", "ALT + ESCAPE"): self.assertIsNone(shortcut.parse(bad))

    def test_free_shortcut_is_bound_and_taken_one_refused(self):
        status, code, registered = shortcut.plan(self.BINDS, None, "", "owner1")
        self.assertEqual((status, registered), ("", "ALT + SHIFT + SPACE"))
        self.assertIn('hl.bind("ALT + SHIFT + SPACE", hl.dsp.exec_cmd("omarchy-shell shell summon io.github.joemc1470.omapill \'{\\"mode\\":\\"quickadd\\"}\'")', code)
        self.assertIn('{description="OmaPill quick add"}', code)
        self.assertNotIn("hl.unbind", code)
        status, code, _ = shortcut.plan(self.BINDS, "SUPER + SPACE", "", "owner1")
        self.assertIsNone(code); self.assertIn("already assigned to Omarchy menu", status)

    def test_rebind_replaces_only_our_own(self):
        ours = self.BINDS + "\nbind\n\tmodmask: 9\n\tsubmap: \n\tkey: SPACE\n\tdescription: OmaPill quick add\n\targ: 0\n"
        status, code, registered = shortcut.plan(ours, "CTRL + ALT + K", "ALT + SHIFT + SPACE", "o")
        self.assertTrue(code.startswith('hl.unbind("ALT + SHIFT + SPACE"); hl.bind("CTRL + ALT + K"'))
        status, code, registered = shortcut.plan(ours, "", "ALT + SHIFT + SPACE", "o")   # turned off
        self.assertEqual(registered, ""); self.assertIn('hl.unbind("ALT + SHIFT + SPACE")', code); self.assertNotIn("hl.bind(", code)
        self.assertEqual(shortcut.release_code("ALT + SHIFT + SPACE", "o"),
                         'if _G.__omapill_shortcut_owner == "o" then hl.unbind("ALT + SHIFT + SPACE"); _G.__omapill_shortcut_owner = nil end')


if __name__ == "__main__": unittest.main()
