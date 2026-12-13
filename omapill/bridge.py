from __future__ import annotations
import asyncio
import base64
import fcntl
import json
import os
import shutil
import signal
import sys
import time
from pathlib import Path
from .approvals import Approvals
from .downloads import Downloads
from .calendar import Calendar, upcoming_meetings
from .common import (MAX_MESSAGE, directory, runtime_dir, private_dir, socket_path, config,
                     atomic_json, run, safe_url, local_file)
from .storage import Store
from . import islandfeeds, plexamp, calmodel, shortcut
import uuid
from .desktop import system_status, usage_records, pods_status, screenshot_dir, taildrop_targets, activity, agent_windows


SHELF_CARDS = ("files", "nowplaying", "plexamp", "focus", "meetings", "clipboard", "agents", "teleprompter", "controls")

# Free-placement grid: half-column units (175px wide, matching Shelf.qml's unitWidth) so a card
# can be Small/Medium/Large/Wide instead of always a full 1x/2x column. Height stays in whole
# cardHeight rows (184px) — only the column axis got finer-grained.
SHELF_SIZES = {"s": (1, 1), "m": (2, 1), "l": (2, 2), "w": (4, 1)}   # size -> (width units, height units)
SHELF_CARD_SIZES = {
    "files": {"s", "m"}, "nowplaying": {"s", "m", "w"}, "plexamp": {"m"}, "focus": {"s", "m"},
    "meetings": {"l"}, "clipboard": {"m", "w"}, "agents": {"m"}, "teleprompter": {"m"}, "controls": {"s", "m"},
}
SHELF_DEFAULT_SIZE = {
    "files": "m", "nowplaying": "m", "plexamp": "m", "focus": "m", "meetings": "l",
    "clipboard": "m", "agents": "m", "teleprompter": "m", "controls": "s",
}
GRID_UNIT_COLS = 6    # up to 3 full-width cards, in half-column units
GRID_MAX_ROWS = 20    # sanity cap; the panel itself only ever shows 2 rows without scrolling

def _int_in(low, high):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and low <= v <= high

def _valid_shelf_layout(value):
    """shelfLayout: {cardId: [col, row]} or {cardId: [col, row, size]} — explicit free-placement
    slots. Known ids only, in-bounds ints, a size the card actually offers (or the card's default
    when omitted, for data saved before sizes existed), and no overlaps once spans/sizes are
    accounted for."""
    if not isinstance(value, dict) or len(value) > len(SHELF_CARDS):
        return False
    occupied = set()
    for card_id, slot in value.items():
        if card_id not in SHELF_CARDS or not isinstance(slot, list) or len(slot) not in (2, 3):
            return False
        col, row = slot[0], slot[1]
        if not (isinstance(col, int) and not isinstance(col, bool) and 0 <= col < GRID_UNIT_COLS):
            return False
        if not (isinstance(row, int) and not isinstance(row, bool) and 0 <= row < GRID_MAX_ROWS):
            return False
        if len(slot) == 3:
            size = slot[2]
            if size not in SHELF_CARD_SIZES.get(card_id, ()):
                return False
        else:
            size = SHELF_DEFAULT_SIZE.get(card_id, "m")
        w, h = SHELF_SIZES[size]
        if col + w > GRID_UNIT_COLS:
            return False
        for dr in range(h):
            for dc in range(w):
                cell = (col + dc, row + dr)
                if cell in occupied:
                    return False
                occupied.add(cell)
    return True

# Island shelf settings (Droppy-style UI): key -> validator.
SHELF_SETTINGS = {
    "shelfCards": lambda v: isinstance(v, list) and len(v) <= len(SHELF_CARDS) and len(set(v)) == len(v) and all(x in SHELF_CARDS for x in v),
    "shelfLayout": _valid_shelf_layout,
    "focusMinutes": _int_in(1, 120),
    "breakMinutes": _int_in(1, 60),
    "focusSound": lambda v: isinstance(v, bool),
    "teleprompterText": lambda v: isinstance(v, str) and len(v) <= 50000,
    "teleprompterWpm": _int_in(60, 400),
    # Calendar (OmaCal port)
    "quickAddShortcut": lambda v: isinstance(v, str) and len(v) <= 64 and shortcut.parse(v) is not None,
    "alertLeadMinutes": _int_in(0, 240),
    "calendarNotifications": lambda v: isinstance(v, bool),
    "lastCalendarId": lambda v: isinstance(v, str) and 0 < len(v) <= 256,
    "temperatureUnit": lambda v: v in ("celsius", "fahrenheit"),
}

# Optional third-party integrations. All are off until the user turns them on.
#   blipMessages: show iMessage toasts from the Blip plugin (reads Notify calls on the session bus).
#   plexamp:      Plexamp card (reads Plexamp's own sign-in token from its local storage to call your Plex server).
INTEGRATIONS = ("blipMessages", "plexamp")
SHELF_SETTINGS.update({name: (lambda v: isinstance(v, bool)) for name in INTEGRATIONS})


def battery_plug_changed(old, current):
    """True only on plug/unplug. Near full, batteries flap between "Charging" and
    "Not charging"; treating that as an event kept the island stuck on the OSD."""
    if not old or not current: return False
    return (old.get("status") == "Discharging") != (current.get("status") == "Discharging")

class Bridge:
    def __init__(self, store=None, emit=None):
        self.store = store or Store()
        self.emit = emit or (lambda value: print(json.dumps(value, ensure_ascii=False), flush=True))
        self.approvals = Approvals(self.publish)
        self.state = {"system": {}, "usage": [], "pods": None, "meetings": [], "calendarStatus": "Not connected",
                      "calendarList": [], "downloads": [], "targets": [], "activity": [], "notice": "",
                      "started": time.time(), "settings": config(), "connected": True,
                      "messages": [], "weather": None}
        self.popups = islandfeeds.PopupTracker()
        self.blip_proc = None
        self.state["plexamp"] = {"available": False}
        self.plex_token = ""
        self.plex_server = {}
        self.children = []
        self.tasks = set()
        self.agy_refresh = None
        self.last_shots = set()
        self.download_tracker = Downloads()
        self.calendar_lock = asyncio.Lock()
        self.key_lock = asyncio.Lock()
        self.last_volume = None
        self.osd_until = 0
        # Calendar model (see calmodel.py): events stay private; the snapshot carries views.
        self.events = []
        self.events_version = 0
        self.calendar_meta = []
        self.calendar_meta_at = 0
        self.fetched = (0, 0)
        self.month = None                 # None follows today; "YYYY-MM" once navigated
        self.view_cache = (None, None)
        self.shortcut_owner = uuid.uuid4().hex
        self.shortcut_registered = ""
        self.shortcut_lock = asyncio.Lock()
        self.state.update(calendarBar=None, calendarView=None, calendarCanWrite=False, shortcutStatus="")

    def enabled(self, integration):
        return self.state["settings"].get(integration) is True

    def shown_month(self, now=None):
        return self.month or calmodel.day_key(now or time.time())[:7]

    def calendar_views(self, now):
        """Month grid + day lists and the island's bar label, from the private event cache."""
        lead = self.state["settings"].get("alertLeadMinutes", calmodel.DEFAULT_LEAD)
        month = self.shown_month(now)
        key = (self.events_version, month, int(now // 20))
        if self.view_cache[0] != key:
            try:
                view = calmodel.month_view(month, self.events, now)
                view["calendars"] = [{"id": c["id"], "name": c["name"], "color": c["color"], "writable": c.get("writable", False)}
                                     for c in self.calendar_meta]
            except Exception as error:   # a model bug must never take the island down
                self.emit({"type": "error", "error": "Calendar view: " + str(error)[:200]})
                view = None
            self.view_cache = (key, view)
        # The bar's "in 12m" is recomputed every publish (cheap), so it never lags the view cache.
        try: bar = calmodel.bar(self.events, now, lead)
        except Exception: bar = None
        return self.view_cache[1], bar

    def snapshot(self):
        now = time.time()
        self.state["calendarView"], self.state["calendarBar"] = self.calendar_views(now)
        return {**self.state, "files": self.store.files(), "clipboard": self.store.clipboard(),
                "clipboardStatus": self.store.clipboard_error,
                "approvals": self.approvals.records(), "now": time.time()}

    def publish(self):
        self.emit({"type": "state", "state": self.snapshot()})

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def refresh_agy_usage(self):
        """Antigravity refreshes on its own so a slow or signed-out reader never holds up Claude/Codex."""
        try: await run("omarchy-agent-usage-update", "--limits-only", "agy", timeout=60)
        except Exception: return   # not installed / not signed in / timed out: keep the last record
        self.state["usage"] = usage_records()
        self.publish()

    async def dispatch(self, op, data):
        if not isinstance(data, dict): raise ValueError("Invalid action data")
        if op == "status": return self.snapshot()
        if op == "files.add": self.store.add_files(data.get("files", []))
        elif op == "files.remove": self.store.remove_file(data["id"])
        elif op == "files.pin": self.store.pin_file(data["id"], data["pinned"])
        elif op == "files.open": await run("xdg-open", self.store.file(data["id"]))
        elif op == "files.copy":
            await run("wl-copy", "--type", "text/uri-list", data=(self.store.file(data["id"]).as_uri() + "\r\n").encode())
        elif op == "files.copyPaths":
            paths = [local_file(str(f)) for f in data.get("files", [])][:50]
            if not paths or not all(p.exists() for p in paths): raise ValueError("Only existing local files can be copied")
            await run("wl-copy", "--type", "text/uri-list", data="".join(p.as_uri() + "\r\n" for p in paths).encode())
            self.state["notice"] = "Copied " + (paths[0].name if len(paths) == 1 else str(len(paths)) + " files")
        elif op == "taildrop.sendPath":
            path = local_file(str(data.get("file", "")))
            if not path.is_file(): raise ValueError("Only an existing local file can be sent")
            targets = await taildrop_targets()
            if data.get("target") not in {t["id"] for t in targets}: raise ValueError("Taildrop destination no longer available")
            self.state["notice"] = "Sending " + path.name
            self.publish()
            await run("tailscale", "file", "cp", str(path), data["target"] + ":", timeout=600)
            self.state["notice"] = "Sent " + path.name
        elif op == "taildrop.targets": self.state["targets"] = await taildrop_targets()
        elif op == "taildrop.send":
            path = self.store.file(data["id"])
            targets = await taildrop_targets()
            if data["target"] not in {t["id"] for t in targets}: raise ValueError("Taildrop destination no longer available")
            self.state["notice"] = "Sending " + path.name
            self.publish()
            await run("tailscale", "file", "cp", str(path), data["target"] + ":", timeout=600)
            self.state["notice"] = "Sent " + path.name
        elif op == "taildrop.receive":
            target = Path.home() / "Downloads/Taildrop"
            target.mkdir(parents=True, exist_ok=True)
            await run("tailscale", "file", "get", "--conflict=rename", str(target), timeout=120)
            self.store.add_files([str(p) for p in target.iterdir() if p.is_file()])
            self.state["notice"] = "Taildrop inbox received"
        elif op == "clipboard.capture":
            self.store.capture(str(data["mime"]), base64.b64decode(data["data"], validate=True), bool(data.get("sensitive")))
        elif op == "clipboard.preview":
            entry = self.store.clip(data["id"])
            return {"id": entry["id"], "url": ("data:" + entry["mime"] + ";base64," + entry["data"]) if entry["mime"].startswith("image/") else ""}
        elif op == "clipboard.copy":
            entry = self.store.clip(data["id"])
            await run("wl-copy", "--type", entry["mime"], data=base64.b64decode(entry["data"]))
        elif op == "clipboard.pin":
            async with self.key_lock:
                if data["pinned"] and self.store.key is None:
                    has_pins = bool(self.store.db.execute("SELECT count(*) FROM pins").fetchone()[0])
                    self.store.key = await asyncio.to_thread(self.store.unlock_key, has_pins)
                self.store.pin(data["id"], data["pinned"])
        elif op == "clipboard.delete": self.store.delete_clip(data["id"])
        elif op == "approval.resolve": return self.approvals.resolve(data["id"], data["fingerprint"], data["decision"])
        elif op == "audio.set":
            value = max(0, min(100, int(data["value"])))
            await run("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", str(value) + "%")
            self.state["osd"] = {"label": "Volume", "value": value, "until": time.time() + 2}
        elif op == "audio.mute": await run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")
        elif op == "brightness.set":
            value = max(1, min(100, int(data["value"])))
            await run("brightnessctl", "set", str(value) + "%")
            self.state["osd"] = {"label": "Brightness", "value": value, "until": time.time() + 2}
        elif op == "screenshot":
            mode = data.get("mode", "region")
            if mode not in ("region", "windows", "fullscreen"): raise ValueError("Invalid screenshot mode")
            await run("omarchy", "capture", "screenshot", mode, "save", timeout=120)
        elif op == "calendar.connect":
            # No file picker: Qt's FileDialog crashed its Quickshell process on this box (2026-09-29).
            # The client JSON lives at a fixed path; an explicit "file" is still accepted.
            if data.get("file"):
                client = local_file(data["file"])
            else:
                client = directory("config") / "google-oauth-client.json"
                if not client.is_file():
                    raise ValueError("Put the Google OAuth Desktop client JSON at " + str(client))
            self.state["calendarStatus"] = "Complete sign-in in your browser"
            self.publish()
            script = Path(__file__).resolve().parent.parent / "bin/omapill"
            await run(sys.executable, str(script), "calendar-auth", str(client), timeout=360)
            await self.refresh_calendar()
        elif op == "calendar.refresh": await self.refresh_calendar(force_meta=True)
        elif op == "calendar.list":
            self.calendar_meta = await asyncio.to_thread(Calendar().calendars)
            self.calendar_meta_at = time.time()
            self.state["calendarList"] = self.calendar_meta
        elif op == "calendar.grantWrite":
            self.state["calendarStatus"] = "Grant write access in your browser"
            self.publish()
            script = Path(__file__).resolve().parent.parent / "bin/omapill"
            try: await run(sys.executable, str(script), "calendar-auth", "--write", timeout=360)
            finally: await self.refresh_calendar(force_meta=True)   # never leave the status on "…in your browser"
        elif op == "calendar.month":
            current = calmodel.day_key(time.time())[:7]
            month = data.get("month")
            if month == "today": month = None
            elif isinstance(data.get("delta"), int) and not isinstance(data.get("delta"), bool) and abs(data["delta"]) <= 24:
                month = calmodel.shift_month(self.shown_month(), data["delta"])
            elif not (isinstance(month, str) and len(month) == 7 and month[:4].isdigit() and month[4] == "-" and month[5:].isdigit()
                      and 1 <= int(month[5:]) <= 12):
                raise ValueError("Invalid month")
            self.month = None if month == current else month
            start, end = calmodel.fetch_window(self.shown_month(), time.time())
            if start < self.fetched[0] or end > self.fetched[1]: self.spawn(self.refresh_calendar())
        elif op == "calendar.open":
            event = next((e for e in self.events if e["key"] == data.get("key")), None)
            if not event: raise ValueError("That event is no longer in the calendar")
            link = event.get("join") or event.get("link")
            if not link: raise ValueError("That event has no link to open")
            await run("xdg-open", safe_url(link))
        elif op == "calendar.preview":
            try: return {"ok": True, "text": calmodel.describe_request(calmodel.validate_event(data.get("form"), calmodel.day_key(time.time())))}
            except ValueError as error: return {"ok": False, "error": str(error)}
        elif op == "calendar.create":
            request = calmodel.validate_event(data.get("form"), calmodel.day_key(time.time()))
            writable = {c["id"] for c in self.calendar_meta if c.get("writable")} | {"primary"}
            if request["calendarId"] not in writable: raise ValueError("That calendar is read-only")
            created = await asyncio.to_thread(Calendar().create, request["calendarId"], calmodel.google_event_body(request))
            self.state["notice"] = "Added " + request["title"][:60] + " · " + calmodel.describe_request(request)
            self.spawn(self.refresh_calendar())
            self.publish()
            return {"status": "ok", "id": created["id"]}
        elif op == "shortcut.apply": await self.apply_shortcut()
        elif op == "calendar.join":
            meeting = next((e for e in self.state["meetings"] if e["id"] == data["id"]), None)
            if not meeting or meeting["end"] < time.time(): raise ValueError("Meeting has ended")
            await run("xdg-open", safe_url(meeting["join"]))
        elif op == "usage.refresh":
            if not (self.agy_refresh and not self.agy_refresh.done()):
                self.agy_refresh = self.spawn(self.refresh_agy_usage())
            await run("omarchy-agent-usage-update", "--limits-only", "claude", "codex", timeout=90)
            self.state["usage"] = usage_records()
        elif op == "agent.focus":
            windows = await agent_windows()
            if data.get("id") not in {w["id"] for w in windows}: raise ValueError("Agent window is no longer available")
            await run("hyprctl", "dispatch", "focuswindow", "address:" + data["id"])
        elif op == "activity.refresh": self.state["activity"] = await activity()
        elif op == "settings.set":
            allowed = {"transparent", "hover", "welcome", "calendarIds", "screenshotDirectory"} | set(SHELF_SETTINGS)
            if data.get("key") not in allowed: raise ValueError("Unknown setting")
            if data["key"] == "calendarIds" and not (isinstance(data["value"], list) and all(isinstance(x, str) for x in data["value"])):
                raise ValueError("Calendar selection must be a list")
            if data["key"] in SHELF_SETTINGS and not SHELF_SETTINGS[data["key"]](data.get("value")):
                raise ValueError("Invalid value for " + data["key"])
            self.state["settings"][data["key"]] = data["value"]
            atomic_json(directory("config") / "settings.json", self.state["settings"])
            if data["key"] == "calendarIds": self.spawn(self.refresh_calendar())
            if data["key"] == "quickAddShortcut": self.spawn(self.apply_shortcut())
            if data["key"] == "blipMessages" and not data["value"] and self.blip_proc and self.blip_proc.returncode is None:
                self.blip_proc.terminate()   # stop reading the notification bus right away
        elif op.startswith("imessage.") and not self.enabled("blipMessages"):
            raise ValueError("The Blip integration is off (setting blipMessages)")
        elif op.startswith("plexamp.") and not self.enabled("plexamp"):
            raise ValueError("The Plexamp integration is off (setting plexamp)")
        elif op == "imessage.open":
            chat = data.get("chat")
            if not isinstance(chat, str) or not islandfeeds.CHAT_RE.match(chat): raise ValueError("Invalid conversation id")
            shell = str(Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy")) / "shell")
            # 1) Blip's toast for this chat is the newest popup: fire its own action (opens the thread).
            if self.popups.newest_is(chat, time.time()):
                if (await run("qs", "-p", shell, "ipc", "call", "notifications", "invokeLast", check=False)) == "ok": return {"status": "ok"}
            # 2) Blip IPC (needs automation=on in ~/.config/blip/bridge.conf), 3) just open Blip.
            answer = await run("qs", "-p", shell, "ipc", "call", islandfeeds.BLIP_ID, "goto", chat.lstrip("+"), check=False)
            if "shown" not in answer:
                await run("qs", "-p", shell, "ipc", "call", islandfeeds.BLIP_ID, "open", check=False)
        elif op == "plexamp.play":
            info = self.state["plexamp"]
            item = next((i for i in info.get("stations", []) + info.get("playlists", [])
                         if i["key"] == data.get("key") and i["kind"] == data.get("kind")), None)
            if not item: raise ValueError("That station or playlist is no longer offered")
            plex = await asyncio.to_thread(self.plex)
            await asyncio.to_thread(plex.play, item["kind"], item["key"])
            self.spawn(self.plexamp_refresh(force=True))
        elif op == "plexamp.like":
            info = self.state["plexamp"]
            track = info.get("track") or {}
            if (not info.get("available") or info.get("error") or not track.get("ratingKey") or not info.get("serverId")
                    or data.get("ratingKey") != track["ratingKey"] or data.get("serverId") != info["serverId"]
                    or not isinstance(data.get("liked"), bool)):
                raise ValueError("Displayed Plex track is no longer available to rate")
            await asyncio.to_thread(self.rate_plex_track, data["ratingKey"], data["serverId"], data["liked"])
            current = self.state["plexamp"]
            if current.get("serverId") == data["serverId"] and (current.get("track") or {}).get("ratingKey") == data["ratingKey"]:
                current["liked"] = data["liked"]
        elif op == "plexamp.open":
            windows = json.loads(await run("hyprctl", "clients", "-j", check=False) or "[]")
            win = next((w for w in windows if str(w.get("class", "")).lower() == "plexamp"), None)
            if win: await run("hyprctl", "dispatch", "focuswindow", "address:" + win["address"])
            else: await run("gtk-launch", "plexamp", check=False)
        elif op == "download.update":
            entry = {k: data.get(k) for k in ("id", "name", "received", "total", "state", "speed", "path")}
            if not isinstance(entry["id"], str): raise ValueError("Invalid download id")
            entry["updated"] = time.time()
            self.state["downloads"] = [entry] + [e for e in self.state["downloads"] if e["id"] != entry["id"]][:19]
            if entry["state"] == "complete" and entry.get("path"):
                self.store.add_files([entry["path"]])
        else: raise ValueError("Unknown action: " + str(op))
        self.publish()
        return {"status": "ok"}

    async def refresh_calendar(self, force_meta=False):
        async with self.calendar_lock:
            try:
                api = Calendar()
                if force_meta or not self.calendar_meta or time.time() - self.calendar_meta_at > 1800:
                    try:
                        self.calendar_meta = await asyncio.to_thread(api.calendars)
                        self.calendar_meta_at = time.time()
                        self.state["calendarList"] = self.calendar_meta
                    except Exception:
                        if not self.calendar_meta: raise
                start, end = calmodel.fetch_window(self.shown_month(), time.time())
                events = await asyncio.to_thread(api.events, self.state["settings"].get("calendarIds", ["primary"]),
                                                 start, end, self.calendar_meta)
                self.events, self.fetched = events, (start, end)
                self.events_version += 1
                self.state["meetings"] = upcoming_meetings(events, time.time())
                self.state["calendarCanWrite"] = await asyncio.to_thread(api.can_write)
                self.state["calendarStatus"] = "Updated"
                self.state["calendarUpdated"] = time.time()
            except Exception as error:
                # HTTP responses and tokens never enter a visible error or log.
                self.state["calendarStatus"] = "Connect or unlock Google Calendar" if isinstance(error, (RuntimeError, FileNotFoundError)) else "Calendar unavailable; last update retained"
            self.publish()

    # ---- reminders -> desktop notifications (once per event reminder, across restarts)
    def shown_path(self):
        return directory("state") / "reminders-shown.json"

    def load_shown(self):
        from .common import load_json
        value = load_json(self.shown_path(), {})
        return value if isinstance(value, dict) else {}

    def check_reminders(self, now=None):
        """Claim every due reminder (persisted before sending) and return them."""
        now = now or time.time()
        if self.state["settings"].get("calendarNotifications") is False or not self.events: return []
        shown = calmodel.prune_shown(self.load_shown(), now)
        due = calmodel.due_reminders(self.events, now, shown)
        if due:
            for item in due: shown[item["key"]] = now
            atomic_json(self.shown_path(), shown)
        return due

    async def notify(self, item, now):
        event = item["event"]
        day = int((event["startDate"] or calmodel.day_key(event["start"]))[8:]) if event["allDay"] else int(calmodel.day_key(event["start"])[8:])
        color = event.get("color") or "#fcb55b"
        icons = private_dir(directory("cache") / "icons")
        icon = icons / ("cal-" + color.lstrip("#").lower()[:6] + "-" + str(day) + ".svg")
        if not icon.exists(): icon.write_text(calmodel.notification_icon(color, day))
        link = event.get("join") or event.get("link") or ""
        choice = await run("notify-send", "--app-name=OmaPill", "--icon=" + str(icon), "--action=default=Open",
                           event["title"], calmodel.notification_body(event, now), timeout=6 * 3600, check=False)
        if choice.strip() == "default" and link:
            await run("xdg-open", safe_url(link), check=False)

    async def reminder_loop(self):
        while True:
            try:
                now = time.time()
                for item in self.check_reminders(now): self.spawn(self.notify(item, now))
            except Exception as error:
                self.emit({"type": "error", "error": "Reminders: " + str(error)[:200]})
            await asyncio.sleep(15)

    # ---- quick-add shortcut (Hyprland, runtime bind; never over a taken one)
    async def apply_shortcut(self):
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not shutil.which("hyprctl"): return
        async with self.shortcut_lock:
            text = await run("hyprctl", "binds", check=False, timeout=5)
            status, code, registered = shortcut.plan(text, self.state["settings"].get("quickAddShortcut"),
                                                     self.shortcut_registered, self.shortcut_owner)
            if code:
                answer = await run("hyprctl", "eval", code, check=False, timeout=5)
                if answer.strip() == "ok": self.shortcut_registered = registered
                else: status = "Quick add: could not bind the shortcut. Check your Hyprland configuration."
            self.state["shortcutStatus"] = status
            self.publish()

    async def release_shortcut(self):
        if not self.shortcut_registered: return
        try: await run("hyprctl", "eval", shortcut.release_code(self.shortcut_registered, self.shortcut_owner), check=False, timeout=3)
        except Exception: pass
        self.shortcut_registered = ""

    async def blip_loop(self):
        """Blip message toasts (seen on the session bus) -> state["messages"], newest first."""
        while True:
            if not self.enabled("blipMessages"):
                if self.state["messages"]: self.state["messages"] = []; self.publish()
                await asyncio.sleep(5)
                continue
            try:
                proc = await asyncio.create_subprocess_exec(*islandfeeds.MONITOR_CMD, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=MAX_MESSAGE)
            except OSError:
                return   # no busctl: the island simply shows no iMessage activity
            self.children.append(proc)
            self.blip_proc = proc
            try:
                while self.enabled("blipMessages"):
                    line = await proc.stdout.readline()
                    if not line or not self.enabled("blipMessages"): break
                    try: toast = self.popups.feed(json.loads(line))
                    except ValueError: continue
                    if not toast: continue
                    self.state["messages"] = [toast] + [m for m in self.state["messages"] if m["id"] != toast["id"]][:4]
                    self.publish()
            finally:
                if proc.returncode is None: proc.terminate()
                await proc.wait()
                self.children.remove(proc)
                self.blip_proc = None
            await asyncio.sleep(5)

    def plex(self, server=None):
        if not self.plex_token: self.plex_token = plexamp.find_token()
        server = plexamp.trusted_server(server if server is not None else self.plex_server, self.plex_token)
        return plexamp.Plex(server, self.plex_token)

    def rate_plex_track(self, rating_key, server_id, liked):
        # Re-read at the point of use, after the UI/bridge polling transition window.
        current = plexamp.timeline()
        if (not current or (current.get("track") or {}).get("ratingKey") != rating_key
                or current["server"].get("machineIdentifier") != server_id):
            raise ValueError("Plex track changed; wait for the current track")
        self.plex(current["server"]).rate(rating_key, liked)

    async def plexamp_refresh(self, force=False):
        """Poll Plexamp's local timeline; fetch server extras when the track changes (or every 10 min)."""
        info = self.state["plexamp"]
        try:
            tl = await asyncio.to_thread(plexamp.timeline)
        except Exception:
            if info.get("available"): self.state["plexamp"] = {"available": False}; self.publish()
            return False
        if not tl: return True
        self.plex_server = tl["server"]
        track = tl["track"] or {}
        server_changed = tl["server"].get("machineIdentifier") != info.get("serverId")
        changed = server_changed or track.get("ratingKey") != (info.get("track") or {}).get("ratingKey")
        next_info = dict(info, available=True, state=tl["state"], shuffle=tl["shuffle"], repeat=tl["repeat"],
                         serverId=tl["server"].get("machineIdentifier"),
                         track={k: track.get(k) for k in ("ratingKey", "title", "artist", "album", "year")} if track else None)
        stale = force or changed or time.time() - info.get("extrasAt", 0) > 600
        if stale and track.get("ratingKey"):
            try:
                plex = await asyncio.to_thread(self.plex)
                next_info["liked"] = (await asyncio.to_thread(plex.rating, track["ratingKey"]) or 0) >= 10
                if force or server_changed or time.time() - info.get("extrasAt", 0) > 600 or track.get("artistKey") != info.get("artistKey"):
                    next_info["stations"] = await asyncio.to_thread(plex.stations, track.get("section"), track.get("artistKey"))
                    next_info["playlists"] = await asyncio.to_thread(plex.playlists)
                    next_info["extrasAt"] = time.time()
                next_info["artistKey"], next_info["error"] = track.get("artistKey"), ""
            except Exception as error:
                if getattr(error, "code", None) == 401: self.plex_token = ""   # re-read after a sign-in change
                next_info["error"] = "Plex server unavailable" if not isinstance(error, ValueError) else str(error)
        public = {k: v for k, v in next_info.items()}
        if public != info:
            self.state["plexamp"] = public
            self.publish()
        return True

    async def plexamp_loop(self):
        while True:
            if not self.enabled("plexamp"):
                if self.state["plexamp"].get("available"): self.state["plexamp"] = {"available": False}; self.publish()
                self.plex_token = ""
                await asyncio.sleep(5)
                continue
            try: up = await self.plexamp_refresh()
            except Exception: up = False
            await asyncio.sleep(3 if up else 15)

    async def weather_loop(self):
        while True:
            try:
                location = islandfeeds.weather_location()
                if not location:   # no Omarchy weather location set: show no weather, check again later
                    if self.state["weather"]: self.state["weather"] = None; self.publish()
                    await asyncio.sleep(60)
                    continue
                unit = islandfeeds.temperature_unit(self.state["settings"])
                weather = await asyncio.to_thread(islandfeeds.fetch_weather, location, unit)
                if not weather: raise ValueError("unexpected weather response")
                weather["updated"] = time.time()
                self.state["weather"], self.state["weatherError"] = weather, ""
                self.publish()
                await asyncio.sleep(900)   # cached 15 min
            except Exception as error:
                self.state["weatherError"] = type(error).__name__ + ": " + str(error)[:120]
                await asyncio.sleep(60)    # keep the last reading; retry soon

    async def poll(self):
        initial = True
        while True:
            try:
                old = self.state["system"]
                current = await system_status()
                if old.get("volume") and current.get("volume") and current["volume"] != old["volume"]:
                    self.state["osd"] = {"label": "Volume", "value": current["volume"]["percent"], "until": time.time() + 2}
                elif old.get("brightness") is not None and current.get("brightness") != old["brightness"]:
                    self.state["osd"] = {"label": "Brightness", "value": current["brightness"], "until": time.time() + 2}
                if battery_plug_changed(old.get("battery"), current.get("battery")):
                    self.state["osd"] = {"label": current["battery"]["status"], "value": current["battery"]["percent"], "until": time.time() + 4}
                self.state.update(system=current, usage=usage_records(), pods=pods_status(), agentWindows=await agent_windows())
                folder = screenshot_dir()
                shots = {str(p) for p in folder.glob("screenshot-*.png")} if folder.is_dir() else set()
                if not initial:
                    self.store.add_files(list(shots - self.last_shots))
                self.last_shots, initial = shots, False
                fallback, completed = self.download_tracker.scan()
                if completed: self.store.add_files(completed)
                browser = [e for e in self.state["downloads"] if not e["id"].startswith("file:") and e["updated"] > time.time() - 3600]
                names = {e["name"] for e in browser if e["updated"] > time.time() - 10}
                self.state["downloads"] = browser + [e for e in fallback if e["name"] not in names]
                self.publish()
            except Exception as error:
                self.emit({"type": "error", "error": "Desktop refresh: " + str(error)[:200]})
            await asyncio.sleep(2)

    async def calendar_loop(self):
        while True:
            await self.refresh_calendar()
            await asyncio.sleep(120)

    async def handle(self, reader, writer):
        waiting = None
        disconnect = None
        try:
            message = json.loads(await asyncio.wait_for(reader.readline(), 10))
            op, data = message.get("op"), message.get("data", {})
            if op == "approval.resolve":
                raise ValueError("Resolve approvals through the OmaPill UI")
            if op == "approval.wait":
                identity = self.approvals.create(data)
                waiting = asyncio.create_task(self.approvals.wait(identity))
                disconnect = asyncio.create_task(reader.read(1))
                done, _ = await asyncio.wait([waiting, disconnect], return_when=asyncio.FIRST_COMPLETED)
                if disconnect in done:
                    self.approvals.cancel(identity)
                    await waiting
                    return
                result = waiting.result()
            else:
                result = await self.dispatch(op, data)
            writer.write((json.dumps({"ok": True, "result": result}) + "\n").encode())
        except Exception as error:
            writer.write((json.dumps({"ok": False, "error": str(error)[:500]}) + "\n").encode())
        finally:
            if disconnect: disconnect.cancel()
            if waiting and not waiting.done(): waiting.cancel()
            try: await writer.drain()
            except (ConnectionError, BrokenPipeError): pass
            writer.close()
            try: await writer.wait_closed()
            except ConnectionError: pass

    async def stdin_loop(self):
        reader = asyncio.StreamReader(limit=MAX_MESSAGE)
        protocol = asyncio.StreamReaderProtocol(reader)
        await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, sys.stdin)
        async def action(message):
            try:
                result = await self.dispatch(message.get("op"), message.get("data", {}))
                self.emit({"type": "result", "id": message.get("id"), "result": result})
            except Exception as error:
                self.emit({"type": "error", "id": message.get("id"), "error": str(error)[:500]})
        while True:
            line = await reader.readline()
            if not line: break
            try: self.spawn(action(json.loads(line)))
            except ValueError: self.emit({"type": "error", "error": "Invalid UI message"})

    async def start(self, standalone=False):
        os.umask(0o077)
        private_dir(runtime_dir())
        lock = open(runtime_dir() / "bridge.lock", "w")
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError("OmaPill bridge already running")
        path = socket_path()
        if path.exists(): path.unlink()
        server = await asyncio.start_unix_server(self.handle, path=str(path), limit=MAX_MESSAGE)
        path.chmod(0o600)
        if shutil.which("wl-paste") and os.environ.get("WAYLAND_DISPLAY"):
            script = Path(__file__).resolve().parent.parent / "bin/omapill"
            for kind, mime in (("text", "text/plain"), ("image", "image/png")):
                proc = await asyncio.create_subprocess_exec("wl-paste", "--type", kind, "--watch", str(script), "capture", mime,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                self.children.append(proc)
        self.spawn(self.poll())
        self.spawn(self.calendar_loop())
        self.spawn(self.blip_loop())
        self.spawn(self.weather_loop())
        self.spawn(self.plexamp_loop())
        self.spawn(self.reminder_loop())
        self.spawn(self.apply_shortcut())
        self.publish()
        try:
            if standalone: await asyncio.Event().wait()
            else: await self.stdin_loop()
        finally:
            await self.release_shortcut()
            self.approvals.close()
            server.close(); await server.wait_closed()
            for task in list(self.tasks): task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            for proc in self.children:
                if proc.returncode is None: proc.terminate()
            for proc in self.children: await proc.wait()
            path.unlink(missing_ok=True)
            lock.close()
