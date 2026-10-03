"""Read-only feeds for the compact island: Blip iMessage toasts and the weather.

Blip (nixfred.blip) already decides which iMessages deserve a desktop toast: its
collector applies ~/.config/blip/allowlist.json and a dedupe ring, and security
codes get a separate transient "Copy" toast. OmaPill listens (read-only, via
`busctl --user monitor`) to the Notify calls Blip makes to the notification
daemon, so it reuses Blip's decision exactly, needs no patch to Blip, and never
marks anything read.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

BLIP_ID = "nixfred.blip"
CHAT_RE = re.compile(r"^[A-Za-z0-9._@:;$-]{1,256}$")   # same rule Blip applies before building its argv


def home() -> Path:
    return Path(os.environ.get("HOME", str(Path.home())))


MONITOR_CMD = ["busctl", "--user", "monitor", "--json=short", "org.freedesktop.Notifications"]


def notify_entry(message) -> dict | None:
    """One `busctl monitor --json=short` record -> a notification dict, if it is a Notify call."""
    if not isinstance(message, dict) or message.get("member") != "Notify" or message.get("type") != "method_call": return None
    data = (message.get("payload") or {}).get("data")
    if not isinstance(data, list) or len(data) < 7 or not isinstance(data[6], dict): return None
    hints = {k: (v.get("data") if isinstance(v, dict) else v) for k, v in data[6].items()}
    stamp = message.get("timestamp-realtime")
    return {"id": str(message.get("sender")) + "/" + str(message.get("cookie")), "app": data[0], "summary": data[3], "body": data[4],
            "execArgv": hints.get("omarchy-exec-argv"), "transient": bool(hints.get("transient")),
            "timestamp": stamp / 1000 if isinstance(stamp, (int, float)) else None}


def blip_toast(entry) -> dict | None:
    """A Blip *message* toast, or None.

    Message toasts carry `omarchy-exec-argv` = [qs, -p, ROOT, ipc, call, nixfred.blip, goto, CHAT].
    Security-code toasts are transient with no argv, so they never qualify."""
    if not isinstance(entry, dict) or entry.get("app") != "Blip" or entry.get("transient"): return None
    argv = entry.get("execArgv")
    if isinstance(argv, str):
        try: argv = json.loads(argv) if argv else None
        except ValueError: return None
    if not isinstance(argv, list) or len(argv) < 4 or not all(isinstance(a, str) for a in argv): return None
    if argv[-4:-1] != ["call", BLIP_ID, "goto"] or not CHAT_RE.match(argv[-1]): return None
    chat = argv[-1]
    stamp = entry.get("timestamp")
    return {"id": str(entry.get("id")), "name": str(entry.get("summary") or chat)[:120],
            "text": str(entry.get("body") or "")[:280], "chat": chat,
            "at": (stamp / 1000) if isinstance(stamp, (int, float)) else None, "avatar": avatar_for(chat)}


class PopupTracker:
    """Live notification popups, newest first, rebuilt from the bus monitor stream.

    Lets a click on the island fire Blip's own toast action (which opens the exact
    thread, like clicking Blip's toast) only when that toast is provably the newest
    popup on screen; `notifications invokeLast` acts on the newest popup."""
    def __init__(self):
        self.pending = {}     # (sender, cookie) -> Blip toast or None
        self.live = []        # [(notification id, Blip toast or None)], newest first

    def feed(self, message) -> dict | None:
        """Consume one monitor record; returns a Blip message toast when one arrives."""
        if not isinstance(message, dict): return None
        kind, member = message.get("type"), message.get("member")
        data = (message.get("payload") or {}).get("data")
        if kind == "method_call" and member == "Notify":
            toast = blip_toast(notify_entry(message))
            self.pending[(message.get("sender"), message.get("cookie"))] = toast
            if len(self.pending) > 64: self.pending.pop(next(iter(self.pending)))
            return toast
        if kind == "method_return":
            key = (message.get("destination"), message.get("reply_cookie"))
            if key in self.pending and isinstance(data, list) and data and isinstance(data[0], int):
                toast = self.pending.pop(key)
                self.live = [(data[0], toast)] + [x for x in self.live if x[0] != data[0]][:63]
        elif kind == "signal" and member == "NotificationClosed" and isinstance(data, list) and data:
            self.live = [x for x in self.live if x[0] != data[0]]
        return None

    def newest_is(self, chat: str, now: float, max_age: float = 8.0) -> bool:
        if not self.live or not self.live[0][1]: return False
        toast = self.live[0][1]
        return toast["chat"] == chat and toast.get("at") is not None and now - toast["at"] < max_age


def avatar_for(chat: str) -> str:
    """Blip's cached contact photo (read-only), keyed like Blip's avatarKey()."""
    base = Path(os.environ.get("XDG_CACHE_HOME", str(home() / ".cache"))) / "blip/avatars"
    for handle in (chat, "+" + chat):
        path = base / (hashlib.sha256(handle.strip().lower().encode()).hexdigest()[:32] + ".jpg")
        if path.is_file(): return path.as_uri()
    return ""


def weather_location() -> dict | None:
    """Omarchy's configured weather location (set with `omarchy-weather-location`), or None.

    No location means no weather in the island: OmaPill never guesses where you are."""
    try:
        data = json.loads((home() / ".local/state/omarchy/settings/weather.json").read_text())
        lat, lon = float(data["latitude"]), float(data["longitude"])
        return {"name": str(data.get("name") or ""), "latitude": lat, "longitude": lon}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def temperature_unit(settings: dict | None = None) -> str:
    """`temperatureUnit` setting, else Fahrenheit for a US locale and Celsius elsewhere."""
    unit = (settings or {}).get("temperatureUnit")
    if unit in ("celsius", "fahrenheit"): return unit
    for var in ("LC_ALL", "LC_MEASUREMENT", "LANG"):
        value = os.environ.get(var)
        if value: return "fahrenheit" if value.split(".")[0] in ("en_US", "en_LR", "my_MM") else "celsius"
    return "celsius"


def parse_open_meteo(data) -> dict | None:
    current = data.get("current") if isinstance(data, dict) else None
    if not isinstance(current, dict): return None
    temp, code = current.get("temperature_2m"), current.get("weather_code")
    if not isinstance(temp, (int, float)) or not isinstance(code, int): return None
    return {"temp": round(temp), "code": code, "day": current.get("is_day") != 0}


def fetch_weather(location: dict, unit: str = "celsius") -> dict | None:
    if unit not in ("celsius", "fahrenheit"): raise ValueError("unknown temperature unit")
    url = ("https://api.open-meteo.com/v1/forecast?latitude={latitude}&longitude={longitude}"
           "&current=temperature_2m,weather_code,is_day&temperature_unit={unit}").format(unit=unit, **location)
    with urllib.request.urlopen(url, timeout=8) as response:
        parsed = parse_open_meteo(json.loads(response.read(200000)))
    if parsed: parsed["place"] = location.get("name", "")
    return parsed
