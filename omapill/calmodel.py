"""Calendar model: the date, event, bar, reminder and parsing math behind the
Calendar card, the compact island and quick add. Qt-free and network-free.

Ported from OmaCal's Calendar.js (https://github.com/crmne/omacal, MIT,
Copyright (c) 2026 Carmine Paolino; see THIRD_PARTY_NOTICES.md), reshaped for
Google Calendar events as normalized by calendar.normalize_events.

Every function that turns an instant into a day or a wall-clock time takes a
`tz` (a tzinfo, e.g. zoneinfo.ZoneInfo). None means the machine's local zone,
DST-correct. Tests pass explicit zones.

A normalized event is a dict:
  key          unique per occurrence (Google singleEvents expansion gives each
               occurrence its own id; the start is added for safety)
  id, calendarId, calendar, color, title, location, join, link
  allDay       True: startDate/endDate ("YYYY-MM-DD", end exclusive), start/end None
               False: start/end are epoch seconds
  reminders    popup reminder minutes before the start (ints)
  recurring    part of a series
"""
from __future__ import annotations
import re
import time
from datetime import date, datetime, timedelta, time as dtime

DEFAULT_LEAD = 15          # minutes: the bar names an event without reminders this early
TITLE_LIMIT = 28           # bar title cap
REMINDER_GRACE = 10 * 60   # a reminder older than this when first seen is history, not news
MAX_DAYS = 90              # bound on how many days one event may cover
REMINDER_CHOICES = {"": None, "10m": 10, "30m": 30, "1h": 60, "1d": 1440}
SHORT_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]   # date.weekday() order
SHORT_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august",
               "september", "october", "november", "december"]
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


# ---------------------------------------------------------------------------- time helpers

def local(ts, tz=None):
    return datetime.fromtimestamp(ts, tz) if tz else datetime.fromtimestamp(ts)

def day_key(ts, tz=None):
    return local(ts, tz).strftime("%Y-%m-%d")

def parse_key(key):
    return date.fromisoformat(key)

def add_days(key, n):
    return (parse_key(key) + timedelta(days=n)).isoformat()

def days_between(a, b):
    return (parse_key(b) - parse_key(a)).days

def midnight(key, tz=None):
    """Epoch seconds of local midnight starting that day."""
    moment = datetime.combine(parse_key(key), dtime(0))
    return (moment.replace(tzinfo=tz) if tz else moment).timestamp()

def wall(key, hhmm, tz=None):
    h, m = (int(x) for x in hhmm.split(":"))
    moment = datetime.combine(parse_key(key), dtime(h, m))
    return (moment.replace(tzinfo=tz) if tz else moment).timestamp()

def format_time(ts, tz=None, hour24=False):
    d = local(ts, tz)
    if hour24: return d.strftime("%H:%M")
    return str(d.hour % 12 or 12) + ":" + d.strftime("%M") + ("am" if d.hour < 12 else "pm")


# ---------------------------------------------------------------------------- days

def event_start(event, tz=None):
    return midnight(event["startDate"], tz) if event["allDay"] else event["start"]

def event_end(event, tz=None):
    if event["allDay"]:
        keys = event_day_keys(event, tz)
        return midnight(add_days(keys[-1], 1), tz) if keys else None
    return event["end"] if event.get("end") is not None else event["start"]

def event_day_keys(event, tz=None):
    """The local days an event occupies. A timed event ending exactly at midnight does
    not spill onto the next day; an all-day event is dates, never instants (end exclusive)."""
    keys = []
    if event["allDay"]:
        first, end = event.get("startDate") or "", event.get("endDate") or ""
        if not first: return []
        if not end or end <= first: return [first]
        cursor = first
        while cursor < end and len(keys) < MAX_DAYS:
            keys.append(cursor); cursor = add_days(cursor, 1)
        return keys or [first]
    start = event["start"]
    end = event.get("end")
    end = start if end is None or end < start else end
    first, last = day_key(start, tz), day_key(end, tz)
    stop = local(end, tz)
    if end > start and stop.hour == 0 and stop.minute == 0 and last > first:
        last = add_days(last, -1)
    cursor = first
    while cursor <= last and len(keys) < MAX_DAYS:
        keys.append(cursor); cursor = add_days(cursor, 1)
    return keys

def span_position(event, key, tz=None):
    keys = event_day_keys(event, tz)
    if len(keys) <= 1: return "single"
    if keys[0] == key: return "first"
    if keys[-1] == key: return "last"
    return "middle"

def sort_key(event):
    return (0 if event["allDay"] else 1, event.get("start") or 0, event.get("title", ""))

def index_by_day(events, tz=None):
    index = {}
    for event in events:
        for key in event_day_keys(event, tz):
            index.setdefault(key, []).append(event)
    for key in index: index[key].sort(key=sort_key)
    return index

def day_chips(day_events, limit=3):
    """One chip per calendar color with that day's count; past `limit` colors the last
    chip becomes "+N" for everything left over."""
    groups, by_color = [], {}
    for event in day_events:
        color = event.get("color") or ""
        if color not in by_color:
            by_color[color] = len(groups)
            groups.append({"color": color, "count": 0, "calendars": []})
        group = groups[by_color[color]]
        group["count"] += 1
        if event.get("calendar") not in group["calendars"]: group["calendars"].append(event.get("calendar"))
    limit = max(1, int(limit or 3))
    if len(groups) <= limit: return groups
    kept = groups[:limit - 1]
    kept.append({"color": "", "count": sum(g["count"] for g in groups[limit - 1:]), "calendars": [], "overflow": True})
    return kept


# ---------------------------------------------------------------------------- now + the bar

def is_now(event, now):
    if event["allDay"]: return False
    end = event["end"] if event.get("end") is not None else event["start"]
    return event["start"] <= now < end

def normalized_lead(value):
    try: minutes = round(float(value))
    except (TypeError, ValueError): return DEFAULT_LEAD
    if minutes != minutes or minutes < 0: return DEFAULT_LEAD
    return min(240, minutes)

def reminder_times(event, tz=None):
    start = event_start(event, tz)
    return sorted(start - int(m) * 60 for m in event.get("reminders") or [] if isinstance(m, (int, float)) and m >= 0)

def bar_window_start(event, lead, tz=None):
    """At the event's earliest reminder; without reminders, `lead` minutes before a timed
    event; an all-day event without reminders is never named."""
    reminders = reminder_times(event, tz)
    if reminders: return reminders[0]
    if event["allDay"]: return None
    lead = normalized_lead(lead)
    return event["start"] - lead * 60 if lead > 0 else None

def bar_events(events, now, lead=DEFAULT_LEAD, tz=None):
    """Every event whose bar window is open, most deserving first:
    1 about to start (within lead) soonest first; 2 under way, ending soonest first;
    3 coming inside its reminder window, soonest first; 4 all-day."""
    lead_s = normalized_lead(lead) * 60
    ranked = []
    for event in events:
        start, until = bar_window_start(event, lead, tz), event_end(event, tz)
        if start is None or until is None or now < start or now >= until: continue
        if event["allDay"]: rank, order = 4, start
        elif is_now(event, now): rank, order = 2, until
        elif event["start"] - now <= lead_s: rank, order = 1, event["start"]
        else: rank, order = 3, event["start"]
        ranked.append((rank, order, sort_key(event), event))
    ranked.sort(key=lambda r: r[:3])
    return [(r[0], r[3]) for r in ranked]

def day_word(key, today):
    days = days_between(today, key)
    if days == 1: return "tomorrow"
    d = parse_key(key)
    if 1 < days < 7: return SHORT_WEEKDAYS[d.weekday()]
    return str(d.day) + " " + SHORT_MONTHS[d.month - 1]

def bar_when(event, now, tz=None, hour24=False):
    today = day_key(now, tz)
    if event["allDay"]:
        return "today" if event["startDate"] <= today else day_word(event["startDate"], today)
    if is_now(event, now):
        return "until " + format_time(event["end"], tz, hour24) if event.get("end") is not None else "now"
    minutes = max(0, round((event["start"] - now) / 60))
    if minutes == 0: return "now"
    if minutes < 60: return "in " + str(minutes) + "m"
    key, at = day_key(event["start"], tz), format_time(event["start"], tz, hour24)
    if key == today: return "at " + at
    return day_word(key, today) + " " + at if days_between(today, key) < 7 else day_word(key, today)

def short_title(title):
    title = str(title or "")
    return title if len(title) <= TITLE_LIMIT else title[:TITLE_LIMIT - 1].rstrip() + "…"

def bar(events, now, lead=DEFAULT_LEAD, tz=None, hour24=False):
    """What the compact island says, or None: the first open event named, the rest counted."""
    selection = bar_events(events, now, lead, tz)
    if not selection: return None
    rank, first = selection[0]
    when = bar_when(first, now, tz, hour24)
    label = short_title(first["title"]) + (" · " + when if when else "")
    more = len(selection) - 1
    return {"label": label + ("  +" + str(more) if more else ""), "title": short_title(first["title"]),
            "when": when, "more": more, "rank": rank, "key": first["key"],
            "items": [short_title(e["title"]) + " · " + bar_when(e, now, tz, hour24) for _, e in selection[:6]]}


# ---------------------------------------------------------------------------- reminders

def reminder_key(event, at):
    return event["key"] + "#" + str(int(at))

def due_reminders(events, now, shown, tz=None, grace=REMINDER_GRACE):
    """Reminders that have come due within `grace` and are not in `shown` (a persisted
    set/dict of reminder keys), oldest first. Restarting inside the grace still delivers
    what was missed; `shown` keeps each one to a single notification."""
    out = []
    for event in events:
        for at in reminder_times(event, tz):
            if at > now or at < now - grace: continue
            key = reminder_key(event, at)
            if key in shown: continue
            out.append({"key": key, "at": at, "event": event})
    out.sort(key=lambda r: r["at"])
    return out

def prune_shown(shown, now, keep=2 * 86400):
    return {k: v for k, v in shown.items() if isinstance(v, (int, float)) and now - v < keep}

def reminder_lead(event, now, tz=None):
    if event["allDay"]:
        days = days_between(day_key(now, tz), event["startDate"])
        return "Today" if days <= 0 else ("Tomorrow" if days == 1 else "In " + str(days) + " days")
    minutes = round((event["start"] - now) / 60)
    if minutes <= 0: return "Now"
    if minutes < 60: return "In " + str(minutes) + " min"
    hours, rest = divmod(minutes, 60)
    if hours < 24: return "In " + str(hours) + " h" + (" " + str(rest) + " min" if rest else "")
    d = round(hours / 24)
    return "Tomorrow" if d == 1 else "In " + str(d) + " days"

def range_label(event, tz=None, hour24=False):
    if event["allDay"]: return "All day"
    start = format_time(event["start"], tz, hour24)
    if event.get("end") is None or event["end"] <= event["start"]: return start
    return start + " – " + format_time(event["end"], tz, hour24)

def notification_body(event, now, tz=None, hour24=False):
    lines = [reminder_lead(event, now, tz) + " · " + range_label(event, tz, hour24)]
    if event.get("calendar"): lines.append(event["calendar"])
    if event.get("location"): lines.append(event["location"])
    return "\n".join(lines)

def notification_icon(color, day):
    """A small calendar page in the event's calendar colour with its day on it."""
    fill = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color or "") else "#fcb55b"
    ink = "#1b2632"
    number = str(max(1, min(31, int(day or 1))))
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">'
            '<rect x="10" y="16" width="108" height="104" rx="22" fill="' + fill + '"/>'
            '<path d="M10 38a22 22 0 0 1 22-22h64a22 22 0 0 1 22 22v8H10z" fill="' + ink + '" fill-opacity="0.22"/>'
            '<rect x="36" y="6" width="10" height="24" rx="5" fill="' + ink + '"/>'
            '<rect x="82" y="6" width="10" height="24" rx="5" fill="' + ink + '"/>'
            '<text x="64" y="102" text-anchor="middle" font-family="Inter, sans-serif" font-weight="700"'
            ' font-size="52" fill="' + ink + '">' + number + '</text></svg>')


# ---------------------------------------------------------------------------- month grid + day view

def month_start(month):
    return date(int(month[:4]), int(month[5:7]), 1)

def grid_days(month, week_start=6):
    """42 day keys covering the month; week_start uses date.weekday() (6 = Sunday)."""
    first = month_start(month)
    back = (first.weekday() - week_start) % 7
    begin = first - timedelta(days=back)
    return [(begin + timedelta(days=i)).isoformat() for i in range(42)]

def shift_month(month, delta):
    d = month_start(month)
    total = d.year * 12 + d.month - 1 + delta
    return "%04d-%02d" % (total // 12, total % 12 + 1)

def event_row(event, key, now, tz=None, hour24=False):
    """One event as the day view and hover list draw it."""
    position = span_position(event, key, tz)
    if event["allDay"]: when = "All day"
    elif position == "first": when = "from " + format_time(event["start"], tz, hour24)
    elif position == "last": when = "until " + format_time(event["end"], tz, hour24)
    elif position == "middle": when = "all day"
    else: when = range_label(event, tz, hour24)
    ended = not event["allDay"] and event_end(event, tz) <= now
    return {"key": event["key"], "title": event["title"], "allDay": event["allDay"], "when": when,
            "calendar": event.get("calendar", ""), "color": event.get("color", ""), "location": event.get("location", ""),
            "now": is_now(event, now), "past": ended, "canOpen": bool(event.get("join") or event.get("link")),
            "start": event.get("start"), "end": event.get("end")}

def month_view(month, events, now, tz=None, week_start=6, hour24=False):
    today = day_key(now, tz)
    index = index_by_day(events, tz)
    cells = []
    for key in grid_days(month, week_start):
        day_events = index.get(key, [])
        cells.append({"key": key, "day": int(key[8:]), "inMonth": key[:7] == month, "today": key == today,
                      "past": key < today, "count": len(day_events), "chips": day_chips(day_events),
                      "lines": [(r["when"] + "  " if not r["allDay"] else "") + r["title"]
                                for r in (event_row(e, key, now, tz, hour24) for e in day_events[:8])]
                               + (["+" + str(len(day_events) - 8) + " more"] if len(day_events) > 8 else [])})
    days = {key: [event_row(e, key, now, tz, hour24) for e in evs] for key, evs in index.items()
            if key in {c["key"] for c in cells}}
    return {"month": month, "title": month_start(month).strftime("%B %Y"), "today": today, "cells": cells, "days": days}

def fetch_window(month, now, tz=None, week_start=6, ahead_days=35):
    """Epoch-second [start, end) covering the displayed grid plus the days whose
    reminders the bar and notifications need."""
    grid = grid_days(month, week_start)
    today = day_key(now, tz)
    first = min(grid[0], add_days(today, -1))
    last = max(add_days(grid[-1], 1), add_days(today, ahead_days))
    return midnight(first, tz), midnight(last, tz)


# ---------------------------------------------------------------------------- quick-add parsing

def parse_clock(value):
    """Loose clock input: "9", "930", "9:30", "21.30", "9pm", "9:30 am" -> "HH:MM" or ""."""
    text = re.sub(r"\s+", "", str(value or "").lower())
    m = re.fullmatch(r"(\d{1,2})(?:[:.h]?(\d{2}))?(a|am|p|pm)?", text)
    if not m: return ""
    hours, minutes, suffix = int(m.group(1)), int(m.group(2) or 0), m.group(3) or ""
    if minutes > 59: return ""
    if suffix:
        if not 1 <= hours <= 12: return ""
        if suffix[0] == "p" and hours != 12: hours += 12
        if suffix[0] == "a" and hours == 12: hours = 0
    if hours > 23: return ""
    return "%02d:%02d" % (hours, minutes)

def _match_name(word, names, minimum):
    if len(word) < minimum: return -1
    return next((i for i, name in enumerate(names) if name.startswith(word)), -1)

def _safe_date(y, m, d):
    try: return date(y, m, d)
    except ValueError: return None

def parse_day(value, today):
    """Loose day input relative to `today` (a date or key): "", "today", "tomorrow", "fri"
    (next Friday, today included), "next fri" (a week later), "in 3 days", "+3", "3 oct",
    "oct 3", "3" (the next 3rd), "2026-10-03". Returns "YYYY-MM-DD" or ""."""
    today = parse_key(today) if isinstance(today, str) else today
    text = re.sub(r"\s+", " ", re.sub(r"[,.]", " ", str(value or "").lower())).strip()
    if text in ("", "today", "tod"): return today.isoformat()
    if text in ("tomorrow", "tmr", "tom"): return (today + timedelta(days=1)).isoformat()
    if text == "yesterday": return (today - timedelta(days=1)).isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        d = _safe_date(int(text[:4]), int(text[5:7]), int(text[8:]))
        return d.isoformat() if d else ""
    m = re.fullmatch(r"(?:in )?\+?(\d{1,3}) ?(d|day|days|w|wk|week|weeks)?", text)
    if m and (m.group(2) or re.match(r"(in |\+)", text)):
        n = int(m.group(1))
        return (today + timedelta(days=n * 7 if (m.group(2) or "").startswith("w") else n)).isoformat()
    m = re.fullmatch(r"(next )?([a-z]+)", text)
    if m:
        weekday = _match_name(m.group(2), WEEKDAYS, 2)
        if weekday != -1:
            delta = (weekday - today.weekday()) % 7
            return (today + timedelta(days=delta + (7 if m.group(1) else 0))).isoformat()
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?(?: ([a-z]+))?(?: (\d{4}))?", text)
    if m:
        day, month_word, year = int(m.group(1)), m.group(2), m.group(3)
        month = _match_name(month_word, MONTH_NAMES, 3) if month_word else -2
        if month_word and month == -1: return ""
    else:
        m = re.fullmatch(r"([a-z]+) (\d{1,2})(?:st|nd|rd|th)?(?: (\d{4}))?", text)
        if not m: return ""
        month = _match_name(m.group(1), MONTH_NAMES, 3)
        day, year = int(m.group(2)), m.group(3)
        if month == -1: return ""
    if month == -2:   # a bare day number: the next one to come
        candidate = _safe_date(today.year, today.month, day)
        if not candidate or candidate < today:
            nxt = today.replace(day=1) + timedelta(days=32)
            candidate = _safe_date(nxt.year, nxt.month, day)
        return candidate.isoformat() if candidate else ""
    candidate = _safe_date(int(year) if year else today.year, month + 1, day)
    if not candidate: return ""
    if not year and candidate < today:
        candidate = _safe_date(today.year + 1, month + 1, day)
    return candidate.isoformat() if candidate else ""

def _minutes(hhmm):
    h, m = hhmm.split(":"); return int(h) * 60 + int(m)

def suggested_start(key, now, tz=None):
    """Today: the next half hour; other days: nine, as HEY's own form fills in."""
    moment = local(now, tz)
    if key != moment.date().isoformat(): return "09:00"
    nxt = -(-(moment.hour * 60 + moment.minute + 1) // 30) * 30
    return "23:30" if nxt >= 1440 else "%02d:%02d" % divmod(nxt, 60)

def validate_event(form, today):
    """The quick-add form -> a checked request, or ValueError with a human message.
    `day` is loose text (parse_day); times are loose (parse_clock); an end before the
    start is the next morning; no end means an hour."""
    f = form if isinstance(form, dict) else {}
    title = str(f.get("title") or "").strip()
    if not title: raise ValueError("Give the event a title.")
    if len(title) > 256: raise ValueError("That title is too long.")
    key = parse_day(f.get("day", ""), today)
    if not key: raise ValueError("That day is not a day.")
    calendar = str(f.get("calendarId") or "primary")
    if len(calendar) > 256: raise ValueError("Pick a calendar.")
    request = {"title": title, "date": key, "endDate": key, "allDay": f.get("allDay") is True,
               "startTime": "", "endTime": "", "calendarId": calendar,
               "location": str(f.get("location") or "").strip()[:256], "remind": ""}
    if request["allDay"]:
        end_text = str(f.get("endDay") or "").strip()
        if end_text:
            end = parse_day(end_text, today)
            if not end or end < key: raise ValueError("It has to end after it starts.")
            request["endDate"] = end
    else:
        start = parse_clock(f.get("start", ""))
        if not start: raise ValueError("The start time is not a time.")
        request["startTime"] = start
        end_text = str(f.get("end") or "").strip()
        if end_text:
            end = parse_clock(end_text)
            if not end: raise ValueError("The end time is not a time.")
            if _minutes(end) == _minutes(start): raise ValueError("It has to end after it starts.")
        else:
            total = _minutes(start) + 60
            end = "%02d:%02d" % divmod(total % 1440, 60)
        if _minutes(end) < _minutes(start): request["endDate"] = add_days(key, 1)
        request["endTime"] = end
    remind = str(f.get("remind") or "")
    if remind in REMINDER_CHOICES and remind: request["remind"] = remind
    return request

def google_event_body(request, tz=None):
    """The events.insert body for a validated request. Timed events carry an explicit
    UTC offset for their own date (DST-correct); all-day ends are exclusive."""
    body = {"summary": request["title"]}
    if request.get("location"): body["location"] = request["location"]
    if request["allDay"]:
        body["start"] = {"date": request["date"]}
        body["end"] = {"date": add_days(request["endDate"], 1)}
    else:
        def stamp(key, hhmm):
            h, m = (int(x) for x in hhmm.split(":"))
            moment = datetime.combine(parse_key(key), dtime(h, m))
            return (moment.replace(tzinfo=tz) if tz else moment.astimezone()).isoformat()
        body["start"] = {"dateTime": stamp(request["date"], request["startTime"])}
        body["end"] = {"dateTime": stamp(request["endDate"], request["endTime"])}
    minutes = REMINDER_CHOICES.get(request.get("remind") or "")
    if minutes is not None:
        body["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": minutes}]}
    return body

def describe_request(request):
    """A one-line preview of what quick add will create."""
    d = parse_key(request["date"])
    head = d.strftime("%a %b ") + str(d.day)
    if request["allDay"]:
        if request["endDate"] != request["date"]:
            e = parse_key(request["endDate"]); head += " – " + e.strftime("%a %b ") + str(e.day)
        return head + " · all day"
    def twelve(hhmm):
        h, m = (int(x) for x in hhmm.split(":"))
        return str(h % 12 or 12) + ":" + "%02d" % m + ("am" if h < 12 else "pm")
    tail = " (next day)" if request["endDate"] != request["date"] else ""
    return head + " · " + twelve(request["startTime"]) + " – " + twelve(request["endTime"]) + tail
