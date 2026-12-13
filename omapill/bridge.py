from __future__ import annotations
import asyncio
import base64
import fcntl
import hashlib
import html
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from .activities import ActivityManager, EXTERNAL_ALLOWED_CLICK_OPS, ModeManager, VALID_MODES
from .adapters import DictationAdapter, HomelabAdapter, ObsAdapter
from .adapters.homelab import _format_eta, normalized_origin as _ha_normalized_origin, validate_entity_id, validate_http_url
from .adapters.ws_client import validate_ws_url
from .approvals import Approvals
from .downloads import Downloads, scan_media_captures
from .calendar import Calendar, upcoming_meetings
from .common import (MAX_MESSAGE, CommandError, directory, runtime_dir, private_dir, socket_path, config,
                     load_config_strict, atomic_json, run, safe_url, local_file)
from .inotify import InotifyWatcher
from .storage import Store, SecretStore
from . import drop_actions, islandfeeds, plexamp, calmodel, shortcut
from .desktop import (system_status, usage_records, usage_dir, pods_status, pods_path,
                      screenshot_dir, validate_screenshot_dir, taildrop_targets, activity,
                      agent_windows, hyprland_socket_path)


SHELF_CARDS = ("files", "nowplaying", "plexamp", "focus", "meetings", "clipboard", "agents", "teleprompter", "homelab", "controls")

# Free-placement grid: half-column units (175px wide, matching Shelf.qml's unitWidth) so a card
# can be Small/Medium/Large/Wide instead of always a full 1x/2x column. Height stays in whole
# cardHeight rows (184px) — only the column axis got finer-grained.
SHELF_SIZES = {"s": (1, 1), "m": (2, 1), "l": (2, 2), "w": (4, 1)}   # size -> (width units, height units)
SHELF_CARD_SIZES = {
    "files": {"s", "m"}, "nowplaying": {"s", "m", "w"}, "plexamp": {"m"}, "focus": {"s", "m"},
    "meetings": {"l"}, "clipboard": {"m", "w"}, "agents": {"m"}, "teleprompter": {"m"},
    "homelab": {"m", "w"}, "controls": {"s", "m"},
}
SHELF_DEFAULT_SIZE = {
    "files": "m", "nowplaying": "m", "plexamp": "m", "focus": "m", "meetings": "l",
    "clipboard": "m", "agents": "m", "teleprompter": "m", "homelab": "m", "controls": "s",
}
GRID_UNIT_COLS = 6    # up to 3 full-width cards, in half-column units
GRID_MAX_ROWS = 20    # sanity cap; the panel itself only ever shows 2 rows without scrolling

# Explicit allowlist for operations permitted over the Unix socket (`bridge.sock`).
# Privileged operations (taildrop.sendPath, files.open, files.pick, calendar.create,
# clipboard.preview, settings.set, approval.resolve, etc.) are ONLY accepted over trusted stdin.
SOCKET_ALLOWED_OPS = frozenset({
    "approval.wait",
    "clipboard.capture",
    "download.update",
    "activity.set",
    "activity.clear",
    "agent.status",
    "fleet.inbox",
    "mode.set",
    "status",
})

_HYPR_WINDOW_EVENTS = frozenset({"openwindow", "closewindow", "activewindow", "movewindow"})
_SAFE_FILTER_RE = re.compile(r"^[A-Za-z0-9.*_ -]{1,80}$")
_PULSE_TO_ALERT = {"idle": "none", "purple": "active", "amber": "quota", "red": "urgent"}
_SAFE_PUBLIC_TOOL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,31}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

PUBLIC_PRINTER_FIELDS = frozenset({
    "id", "name", "label", "entity", "entityId",
    "progressEntity", "stateEntity", "etaEntity", "remainingEntity",
    "bedTempEntity", "nozzleTempEntity",
})
PUBLIC_LIGHT_FIELDS = frozenset({
    "id", "name", "label", "entity", "entityId", "kind", "domain",
})
PUBLIC_HEALTH_ENTITY_KEYS = frozenset({"unraid", "opnsense", "tailscale"})
PUBLIC_URL_SETTING_KEYS = frozenset({"haUrl", "obsUrl", "unraidUrl"})
PUBLIC_BOOL_SETTING_KEYS = frozenset({
    "transparent", "hover", "welcome", "focusSound", "calendarNotifications",
    "autoModes", "obs", "obsEnabled", "obsUseKeyring", "obsAutoMode",
    "homelab", "homelabEnabled", "haUseKeyring",
    "dictation", "dictationEnabled", "dictationAudioMeter",
    "blipMessages", "plexamp",
})
PUBLIC_INT_SETTING_KEYS = frozenset({
    "focusMinutes", "breakMinutes", "teleprompterWpm", "alertLeadMinutes",
})
PUBLIC_STR_SETTING_KEYS = frozenset({
    "screenshotDirectory", "quickAddShortcut", "lastCalendarId",
    "temperatureUnit", "obsMicInput", "dictationStateFile",
})
PUBLIC_SETTING_KEYS = (
    PUBLIC_BOOL_SETTING_KEYS
    | PUBLIC_INT_SETTING_KEYS
    | PUBLIC_STR_SETTING_KEYS
    | PUBLIC_URL_SETTING_KEYS
    | frozenset({
        "calendarIds", "shelfCards", "shelfLayout", "shelfSlots", "teleprompterText",
        "pinnedPeers", "haPollInterval", "haPrinters", "haLights", "haHealthEntities",
    })
)
_ADAPTER_ALIAS_PAIRS = (
    ("obs", "obsEnabled"),
    ("homelab", "homelabEnabled"),
    ("dictation", "dictationEnabled"),
)


def _clean_public_str(value, max_len: int = 256) -> str:
    if not isinstance(value, str):
        return ""
    return _CONTROL_CHARS_RE.sub("", value).strip()[:max_len]


def _sanitize_public_url(value) -> str:
    """Strip userinfo, query, and fragment from URL settings before publishing to QML."""
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", value).strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        if not scheme or not host:
            return ""
        port = parsed.port
        if port is not None and not (1 <= port <= 65535):
            return ""
        host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
        netloc = f"{host_fmt}:{port}" if port is not None else host_fmt
        return urlunsplit((scheme, netloc, parsed.path or "", "", ""))
    except ValueError:
        return ""


def _sanitize_public_printers(value) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for item in value[:5]:
        if not isinstance(item, dict):
            continue
        clean: dict[str, str] = {}
        for field in PUBLIC_PRINTER_FIELDS:
            raw = item.get(field)
            if isinstance(raw, str):
                text = _clean_public_str(raw, 160)
                if text:
                    clean[field] = text
        if clean:
            out.append(clean)
    return out


def _sanitize_public_lights(value) -> list:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:20]:
        if isinstance(item, str):
            text = _clean_public_str(item, 160)
            if text:
                out.append(text)
        elif isinstance(item, dict):
            clean: dict[str, str] = {}
            for field in PUBLIC_LIGHT_FIELDS:
                raw = item.get(field)
                if isinstance(raw, str):
                    text = _clean_public_str(raw, 160)
                    if text:
                        clean[field] = text
            if clean:
                out.append(clean)
    return out


def _sanitize_public_health_entities(value) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for k in PUBLIC_HEALTH_ENTITY_KEYS:
        raw = value.get(k)
        if isinstance(raw, str):
            text = _clean_public_str(raw, 160)
            if text:
                out[k] = text
    return out


def _sanitize_public_shelf_layout(value) -> dict[str, list]:
    if not isinstance(value, dict) or not _valid_shelf_layout(value):
        return {}
    out: dict[str, list] = {}
    for card_id, slot in value.items():
        if len(slot) == 3:
            out[card_id] = [int(slot[0]), int(slot[1]), str(slot[2])]
        else:
            out[card_id] = [int(slot[0]), int(slot[1])]
    return out


def _sanitize_public_shelf_slots(value) -> list[list]:
    if not isinstance(value, list):
        return []
    out: list[list] = []
    for slot in value[:len(SHELF_CARDS)]:
        if not isinstance(slot, (list, tuple)) or len(slot) != 3:
            continue
        col, row, size = slot[0], slot[1], slot[2]
        if (
            isinstance(col, int) and not isinstance(col, bool) and 0 <= col < GRID_UNIT_COLS
            and isinstance(row, int) and not isinstance(row, bool) and 0 <= row < GRID_MAX_ROWS
            and isinstance(size, str) and size in SHELF_SIZES
        ):
            w, h = SHELF_SIZES[size]
            if col + w <= GRID_UNIT_COLS and row + h <= GRID_MAX_ROWS:
                out.append([col, row, size])
    return out


def _sanitize_public_tool(value) -> str:
    if isinstance(value, str):
        cleaned = value.strip()
        if _SAFE_PUBLIC_TOOL_RE.fullmatch(cleaned):
            return cleaned
    return "action"


def _int_in(low, high):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and low <= v <= high


def _valid_pinned_peers(value):
    return (
        isinstance(value, list)
        and len(value) <= 12
        and all(isinstance(item, str) and bool(drop_actions.PEER_RE.fullmatch(item.strip())) for item in value)
    )


def _valid_ws_url_opt(value):
    if not isinstance(value, str) or len(value) > 512:
        return False
    if not value.strip():
        return True
    try:
        validate_ws_url(value)
        return True
    except ValueError:
        return False


def _valid_http_url_opt(value):
    if not isinstance(value, str) or len(value) > 512:
        return False
    if not value.strip():
        return True
    try:
        validate_http_url(value)
        return True
    except ValueError:
        return False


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
        if col + w > GRID_UNIT_COLS or row + h > GRID_MAX_ROWS:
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
    # v2 Modes, DropZones & Opt-in Adapters
    "autoModes": lambda v: isinstance(v, bool),
    "pinnedPeers": _valid_pinned_peers,
    "obsUrl": _valid_ws_url_opt,
    "obsPassword": lambda v: isinstance(v, str) and len(v) <= 256,
    "obsUseKeyring": lambda v: isinstance(v, bool),
    "obsAutoMode": lambda v: isinstance(v, bool),
    "obsMicInput": lambda v: isinstance(v, str) and len(v) <= 128,
    "haUrl": _valid_http_url_opt,
    "haToken": lambda v: isinstance(v, str) and len(v) <= 512,
    "haUseKeyring": lambda v: isinstance(v, bool),
    "haPollInterval": lambda v: not isinstance(v, bool) and isinstance(v, (int, float)) and 5 <= float(v) <= 300,
    "haPrinters": lambda v: isinstance(v, list) and len(v) <= 5 and all(isinstance(p, dict) for p in v),
    "haLights": lambda v: isinstance(v, list) and len(v) <= 20 and all(isinstance(e, str) and len(e) <= 160 for e in v),
    "haHealthEntities": lambda v: isinstance(v, dict) and len(v) <= 10 and all(k in PUBLIC_HEALTH_ENTITY_KEYS and isinstance(val, str) for k, val in v.items()),
    "dictationAudioMeter": lambda v: isinstance(v, bool),
    "dictationStateFile": lambda v: isinstance(v, str) and "\x00" not in v and len(v) <= 512,
}

# Optional third-party integrations. All are off until the user turns them on.
#   blipMessages: show iMessage toasts from the Blip plugin (reads Notify calls on the session bus).
#   plexamp:      Plexamp card (reads Plexamp's own sign-in token from its local storage to call your Plex server).
#   obs/obsEnabled, homelab/homelabEnabled, dictation/dictationEnabled: v2 opt-in adapters (0 idle cost when off).
INTEGRATIONS = ("blipMessages", "plexamp", "obs", "obsEnabled", "homelab", "homelabEnabled", "dictation", "dictationEnabled")
SHELF_SETTINGS.update({name: (lambda v: isinstance(v, bool)) for name in INTEGRATIONS})


def battery_plug_changed(old, current):
    """True only on plug/unplug. Near full, batteries flap between "Charging" and
    "Not charging"; treating that as an event kept the island stuck on the OSD."""
    if not old or not current:
        return False
    return (old.get("status") == "Discharging") != (current.get("status") == "Discharging")


def _slice_hash(value) -> bytes:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.blake2b(raw, digest_size=16).digest()


async def _terminate_proc(proc, timeout: float = 3.0) -> None:
    if proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            return
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass


class Bridge:
    def __init__(self, store=None, emit=None):
        self.store = store or Store(defer_pins=True)
        self.emit = emit or (lambda value: print(json.dumps(value, ensure_ascii=False), flush=True))
        self.approvals = Approvals(self.publish)
        self.state = {
            "system": {}, "usage": [], "pods": None, "meetings": [], "calendarStatus": "Not connected",
            "calendarList": [], "downloads": [], "targets": [], "activity": [], "notice": "",
            "started": time.time(), "settings": config(), "connected": True,
            "messages": [], "weather": None,
        }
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
        self.calendar_token_lock = threading.Lock()
        self.key_lock = asyncio.Lock()
        self.state_dirty = asyncio.Event()
        self.dirty_slices: set[str] = set()
        self.poll_interval = 30.0
        self.blip_wakeup = asyncio.Event()
        self.plexamp_wakeup = asyncio.Event()
        self.watcher: InotifyWatcher | None = None
        self._watched_screenshot_dir: Path | None = None
        self._hypr_events_connected = False
        self._published_initial = False
        self._slice_hashes: dict[str, bytes] = {}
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
        # v2 Live-Activity bus, Modes, and strictly opt-in adapters (zero idle cost when disabled).
        self._homelab_config_error = ""
        self._settings_gen: int = 0
        self._settings_mtime_ns: int = self._read_settings_mtime_ns()
        self._suppress_auto_dnd_sync: bool = False
        self._normalize_v2_settings(self.state["settings"])
        self.activities = ActivityManager()
        self.modes = ModeManager(
            auto_switch_enabled=self.state["settings"].get("autoModes", True) is not False,
            on_change=lambda _m: self._on_mode_change(),
        )
        self.obs = ObsAdapter(
            activities=self.activities,
            modes=self.modes,
            on_change=lambda _s: self._on_adapter_change(),
        )
        self.homelab = HomelabAdapter(
            activities=self.activities,
            on_change=lambda _s: self._on_adapter_change(),
        )
        self.dictation = DictationAdapter(
            activities=self.activities,
            on_change=lambda _s: self._on_adapter_change(),
        )
        self._configure_adapters()

    def _read_settings_mtime_ns(self) -> int:
        try:
            return (directory("config") / "settings.json").stat().st_mtime_ns
        except OSError:
            return 0

    def _normalize_v2_settings(self, settings: dict) -> None:
        settings.setdefault("welcome", False)
        settings.setdefault("obsUseKeyring", False)
        settings.pop("haAllowInsecureLan", None)
        # Normalize legacy credential aliases so plaintext aliases never survive in settings.
        if "password" in settings:
            legacy_pw = settings.pop("password")
            if legacy_pw and not settings.get("obsPassword"):
                settings["obsPassword"] = str(legacy_pw)
        if "token" in settings:
            legacy_tok = settings.pop("token")
            if legacy_tok and not settings.get("haToken"):
                settings["haToken"] = str(legacy_tok)
        for short_key, long_key in _ADAPTER_ALIAS_PAIRS:
            is_on = (settings.get(short_key) is True) or (settings.get(long_key) is True)
            settings[short_key] = is_on
            settings[long_key] = is_on
        if "pinnedPeers" not in settings or not _valid_pinned_peers(settings.get("pinnedPeers")):
            settings["pinnedPeers"] = list(drop_actions.DEFAULT_PINNED_TARGETS)

    def _on_adapter_change(self) -> None:
        if self._published_initial:
            self.publish()

    async def _sync_dnd_and_publish(self) -> None:
        await self.modes.sync_dnd()
        if self._published_initial:
            self.publish()

    def _on_mode_change(self) -> None:
        if not self._suppress_auto_dnd_sync:
            try:
                asyncio.get_running_loop()
                self.spawn(self._sync_dnd_and_publish())
            except RuntimeError:
                pass
        if self._published_initial:
            self.publish()

    def _configure_adapters(self) -> None:
        settings = self.state["settings"]
        self.modes.set_auto_switch_enabled(settings.get("autoModes", True) is not False)
        try:
            self.obs.configure(settings)
        except ValueError as err:
            self.obs.configure({"obs": False})
            self.obs.state["error"] = str(err)[:160]
        self._homelab_config_error = ""
        try:
            self.homelab.configure(settings)
        except ValueError as err:
            self._homelab_config_error = str(err)[:160]
            self.homelab.configure({"homelab": False})
            self.homelab.state["error"] = self._homelab_config_error
        try:
            self.dictation.configure(settings)
        except ValueError:
            self.dictation.configure({"dictation": False})

    def _public_settings(self) -> dict:
        """Build public settings strictly from explicit per-field allowlist schemas."""
        src = self.state["settings"]
        pub: dict = {}
        for k, v in src.items():
            if k not in PUBLIC_SETTING_KEYS:
                continue
            if k in PUBLIC_BOOL_SETTING_KEYS:
                pub[k] = bool(v)
            elif k in PUBLIC_INT_SETTING_KEYS:
                if isinstance(v, int) and not isinstance(v, bool):
                    pub[k] = v
            elif k == "haPollInterval":
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    pub[k] = float(v)
            elif k in PUBLIC_STR_SETTING_KEYS:
                if isinstance(v, str):
                    pub[k] = _clean_public_str(v, 512)
            elif k == "teleprompterText":
                if isinstance(v, str):
                    pub[k] = v.replace("\x00", "")[:50000]
            elif k in PUBLIC_URL_SETTING_KEYS:
                pub[k] = _sanitize_public_url(v)
            elif k == "calendarIds":
                if isinstance(v, list):
                    pub[k] = [_clean_public_str(x, 256) for x in v if isinstance(x, str) and _clean_public_str(x, 256)]
            elif k == "shelfCards":
                if isinstance(v, list):
                    seen = set()
                    cards = []
                    for x in v:
                        if isinstance(x, str) and x in SHELF_CARDS and x not in seen:
                            seen.add(x)
                            cards.append(x)
                    pub[k] = cards
            elif k == "shelfLayout":
                if isinstance(v, dict):
                    pub[k] = _sanitize_public_shelf_layout(v)
            elif k == "shelfSlots":
                if isinstance(v, list):
                    pub[k] = _sanitize_public_shelf_slots(v)
            elif k == "pinnedPeers":
                if isinstance(v, list):
                    pub[k] = [
                        item.strip()
                        for item in v[:12]
                        if isinstance(item, str) and drop_actions.PEER_RE.fullmatch(item.strip())
                    ]
            elif k == "haPrinters":
                pub[k] = _sanitize_public_printers(v)
            elif k == "haLights":
                pub[k] = _sanitize_public_lights(v)
            elif k == "haHealthEntities":
                pub[k] = _sanitize_public_health_entities(v)
        return pub

    def _activities_snapshot(self, now: float) -> dict:
        raw_items = self.activities.snapshot(now=now)
        items = []
        for item in raw_items:
            entry = dict(item)
            entry["clickOp"] = item.get("click_op")
            entry["clickArgs"] = item.get("click_args")
            items.append(entry)
        return {"items": items, "top": items[0] if items else None}

    def _fleet_snapshot(self, now: float) -> dict:
        raw = self.activities.fleet_snapshot(now=now, pending_approvals=len(self.approvals.records()))
        agents = []
        for a in raw["agents"]:
            row = dict(a)
            row["quotaPct"] = a.get("quota_pct")
            row["windowAddr"] = a.get("window_addr", "")
            row["approvalsPending"] = a.get("approvals_pending", 0)
            agents.append(row)
        inbox = raw["inbox"]
        unread = int(inbox.get("unread", 0))
        latest_mail = None
        if unread > 0 or inbox.get("subject") or inbox.get("sender"):
            latest_mail = {
                "from": inbox.get("sender") or inbox.get("agent") or "Fleet",
                "sender": inbox.get("sender") or "",
                "subject": inbox.get("subject") or "",
                "agent": inbox.get("agent") or "",
                "urgent": bool(inbox.get("urgent", False)),
                "updatedAt": inbox.get("updated_at", 0.0),
            }
        return {
            **raw,
            "agents": agents,
            "unreadMail": unread,
            "latestMail": latest_mail,
            "alertLevel": _PULSE_TO_ALERT.get(raw.get("pulse", "idle"), "none"),
        }

    def _mode_snapshot(self) -> dict:
        snap = self.modes.snapshot()
        return {**snap, "active": snap["mode"]}

    def _homelab_snapshot(self) -> dict:
        hl = self.homelab.snapshot()
        obs = self.obs.snapshot()
        obs_view = {**obs, "scene": obs.get("currentScene", "")}
        printers = []
        for p in hl.get("printers", []):
            eta_min = p.get("eta_minutes")
            printers.append({
                **p,
                "eta": _format_eta(eta_min) if eta_min is not None else "",
                "alert": p.get("error_message") or ("Printer error" if p.get("error") else ""),
            })
        lights = [{**l, "entityId": l.get("entity_id", "")} for l in hl.get("lights", [])]
        unraid_health = (hl.get("health") or {}).get("unraid") or {}
        unraid_state = str(unraid_health.get("state") or "")
        unraid_view = {
            "status": "" if unraid_state.lower() in ("", "unknown") else unraid_state,
            "arrayPct": 0,
            "healthy": bool(unraid_health.get("healthy", True)),
        }
        return {
            "enabled": bool(hl.get("enabled") or obs.get("enabled")),
            "connected": bool(hl.get("connected")),
            "printers": printers,
            "lights": lights,
            "obs": obs_view,
            "unraid": unraid_view,
            "health": hl.get("health") or {},
            "error": hl.get("error") or self._homelab_config_error,
        }

    def _dictation_snapshot(self) -> dict:
        d = self.dictation.snapshot()
        st = d.get("state", "idle")
        return {
            **d,
            "active": st in ("listening", "transcribing", "done"),
            "mode": d.get("backend", ""),
        }

    def _calendar(self) -> Calendar:
        secrets = getattr(self.store, "secrets", None)
        return Calendar(
            secret_store=secrets if isinstance(secrets, SecretStore) else None,
            token_lock=self.calendar_token_lock,
        )

    def mark_dirty(self, *slices: str) -> None:
        if slices:
            self.dirty_slices.update(slices)
        self.state_dirty.set()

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
                view["calendars"] = [
                    {"id": c["id"], "name": c["name"], "color": c["color"], "writable": c.get("writable", False)}
                    for c in self.calendar_meta
                ]
            except Exception as error:   # a model bug must never take the island down
                self.emit({"type": "error", "error": "Calendar view: " + str(error)[:200]})
                view = None
            self.view_cache = (key, view)
        # The bar's "in 12m" is recomputed every publish (cheap), so it never lags the view cache.
        try:
            bar = calmodel.bar(self.events, now, lead)
        except Exception:
            bar = None
        return self.view_cache[1], bar

    def snapshot(self):
        now = time.time()
        self.state["calendarView"], self.state["calendarBar"] = self.calendar_views(now)
        return {
            **self.state,
            "settings": self._public_settings(),
            "files": self.store.files(),
            "clipboard": self.store.clipboard(),
            "clipboardStatus": self.store.clipboard_error,
            "approvals": self.approvals.records(),
            "activities": self._activities_snapshot(now),
            "fleet": self._fleet_snapshot(now),
            "mode": self._mode_snapshot(),
            "homelab": self._homelab_snapshot(),
            "dictation": self._dictation_snapshot(),
            "now": time.time(),
        }

    def redacted_status(self):
        """Redacted status summary returned over the untrusted Unix socket (no clipboard previews, messages, approval inputs, or tokens)."""
        now = time.time()
        fleet = self._fleet_snapshot(now)
        raw_approvals = self.approvals.records()
        minimal_approvals = [
            {
                "id": a.get("id", ""),
                "provider": a.get("provider", ""),
                "tool": _sanitize_public_tool(a.get("tool")),
                "createdAt": a.get("createdAt", 0.0),
            }
            for a in raw_approvals
        ]
        return {
            "connected": bool(self.state.get("connected")),
            "started": self.state.get("started"),
            "now": now,
            "pendingApprovalsCount": len(minimal_approvals),
            "approvals": minimal_approvals,
            "downloadsCount": len(self.state.get("downloads", [])),
            "filesCount": len(self.store.files()),
            "clipboardCount": len(self.store.clipboard()),
            "calendarStatus": self.state.get("calendarStatus", ""),
            "mode": self.modes.current,
            "dnd": self.modes.dnd_active,
            "dndApplied": self.modes.dnd_applied,
            "activitiesCount": len(self.activities.snapshot(now=now)),
            "fleetUnread": fleet["unreadMail"],
            "fleetAlertLevel": fleet["alertLevel"],
        }

    def publish(self, force_snapshot: bool = False) -> bool:
        """Emit full snapshot on first publish / reconnect, then only changed-slice deltas (zero frames on no-op)."""
        snap = self.snapshot()
        new_hashes = {k: _slice_hash(v) for k, v in snap.items() if k != "now"}
        if force_snapshot or not self._published_initial:
            self._slice_hashes = new_hashes
            self._published_initial = True
            self.emit({"type": "snapshot", "data": snap})
            return True
        changed_keys = [k for k, h in new_hashes.items() if self._slice_hashes.get(k) != h]
        removed_keys = [k for k in self._slice_hashes if k not in new_hashes]
        if not changed_keys and not removed_keys:
            return False
        patch = {k: snap[k] for k in changed_keys}
        for k in removed_keys:
            patch[k] = None
        patch["now"] = snap["now"]
        self._slice_hashes = new_hashes
        self.emit({"type": "delta", "patch": patch})
        return True

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def _load_pins_async(self):
        if not hasattr(self.store, "load_pins"):
            return
        async with self.key_lock:
            if getattr(self.store, "_pins_loaded", False):
                return
            try:
                if (
                    hasattr(self.store, "read_pin_rows")
                    and hasattr(self.store, "decrypt_pin_rows")
                    and hasattr(self.store, "apply_loaded_pins")
                ):
                    # Keep ALL SQLite queries/mutations strictly on the owning event-loop thread.
                    rows = self.store.read_pin_rows()
                    if not rows:
                        self.store.clipboard_error = ""
                        self.store._pins_loaded = True
                    else:
                        key, decrypted = await asyncio.to_thread(self.store.decrypt_pin_rows, rows)
                        self.store.apply_loaded_pins(key, decrypted)
                else:
                    self.store.load_pins()
            except Exception as error:
                self.store.clipboard_error = "Pinned history locked: " + type(error).__name__
        self.publish()

    def _read_clip_bytes(self, identity: str) -> tuple[dict, bytes]:
        if hasattr(self.store, "clip_bytes"):
            return self.store.clip_bytes(identity)
        entry = self.store.clip(identity)
        return entry, base64.b64decode(entry["data"])

    async def refresh_agy_usage(self):
        """Antigravity refreshes on its own so a slow or signed-out reader never holds up Claude/Codex."""
        try:
            await run("omarchy-agent-usage-update", "--limits-only", "agy", timeout=60)
        except Exception:
            return   # not installed / not signed in / timed out: keep the last record
        self.state["usage"] = usage_records()
        self.publish()

    async def _pick_files(self, data: dict) -> dict:
        """Out-of-process file picker (zenity / kdialog fallback) so QML never opens crashing QtQuick.Dialogs.FileDialog."""
        multiple = bool(data.get("multiple", False))
        target = str(data.get("target") or "").strip()[:40]
        title = str(data.get("title") or "Choose file").replace("\x00", "")[:120]
        raw_dir = data.get("startDir")
        start_dir = Path(os.environ.get("HOME", str(Path.home())))
        if isinstance(raw_dir, str) and raw_dir.strip() and "\x00" not in raw_dir:
            candidate = Path(raw_dir.strip()).expanduser()
            if candidate.is_dir():
                start_dir = candidate
        raw_filter = data.get("filter")
        file_filter = ""
        if isinstance(raw_filter, str) and _SAFE_FILTER_RE.fullmatch(raw_filter.strip()):
            file_filter = raw_filter.strip()
        elif isinstance(data.get("filters"), list):
            clean_filters = [
                str(f).strip() for f in data["filters"][:12]
                if isinstance(f, str) and _SAFE_FILTER_RE.fullmatch(f.strip())
            ]
            if clean_filters:
                file_filter = " ".join(clean_filters)

        if shutil.which("zenity"):
            cmd = ["zenity", "--file-selection", "--title", title, "--filename", str(start_dir) + "/"]
            if multiple:
                cmd.extend(["--multiple", "--separator=\n"])
            if file_filter:
                cmd.extend(["--file-filter", file_filter])
        elif shutil.which("kdialog"):
            cmd = ["kdialog", "--title", title, "--getopenfilename", str(start_dir)]
            if multiple:
                cmd.extend(["--multiple", "--separate-output"])
            if file_filter:
                cmd.append(file_filter)
        else:
            raise RuntimeError("Install zenity or kdialog to pick files")

        try:
            out = await run(*cmd, timeout=300, check=True, strip_output=False)
        except CommandError as err:
            # zenity/kdialog exit 1 (or 5 on zenity timeout) with no stdout/stderr on normal cancel.
            if err.returncode in (1, 5) and not err.stdout and not err.stderr:
                return {"cancelled": True, "files": [], "path": "", "file": "", "target": target}
            raise RuntimeError(err.stderr[:200] or f"{cmd[0]} failed (exit {err.returncode})") from None
        lines = [line.rstrip("\r\n") for line in out.splitlines() if line.rstrip("\r\n")]
        if not lines:
            return {"cancelled": True, "files": [], "path": "", "file": "", "target": target}
        paths = [local_file(item) for item in lines[:50]]
        if data.get("addToTray") or target == "tray":
            self.store.add_files([str(p) for p in paths])
            self.publish()
        result = {
            "cancelled": False,
            "files": [str(p) for p in paths],
            "path": str(paths[0]),
            "file": str(paths[0]),
            "target": target,
        }
        if data.get("readText"):
            with paths[0].open("rb") as fh:
                raw_chunk = fh.read(200_000)
            result["text"] = raw_chunk.decode("utf-8", errors="replace")[:50000]
        return result

    async def _handle_obs_action(self, data: dict) -> dict:
        action = str(data.get("action") or "").strip()
        if action in ("toggleMute", "toggle_mic_mute", "toggleMicMute"):
            return await self.obs.toggle_mic_mute(data.get("input"))
        if action in ("toggleRecord", "toggle_record"):
            return await self.obs.toggle_record()
        if action in ("toggleStream", "toggle_stream"):
            return await self.obs.toggle_stream()
        if action in ("scene", "setScene", "set_scene"):
            scene = data.get("scene") or data.get("sceneName") or ""
            return await self.obs.set_scene(scene)
        raise ValueError("Unknown OBS action: " + action)

    async def _handle_homelab_toggle_light(self, data: dict) -> dict:
        entity_id = validate_entity_id(str(data.get("entityId") or data.get("entity_id") or "").strip())
        if entity_id.startswith("scene."):
            res = await self.homelab.activate_scene(entity_id)
        elif entity_id.startswith("switch."):
            res = await self.homelab.call_service("switch", "toggle", entity_id)
        else:
            res = await self.homelab.toggle_light(entity_id)
        self.homelab._wakeup_event.set()
        return res

    async def _handle_drop_action(self, data: dict) -> dict:
        action = str(data.get("action") or "").strip().lower()
        files = data.get("files") if "files" in data else data.get("paths", [])
        if action in ("taildrop", "drop.taildrop"):
            raw_target = str(data.get("target") or data.get("peer") or "").strip()
            peer = drop_actions.validate_peer_name(raw_target)
            targets = await taildrop_targets()
            resolved_peer = peer
            allowed_ids = {t["id"] for t in targets if isinstance(t, dict) and t.get("id")}
            if peer not in allowed_ids:
                hit = next(
                    (t["id"] for t in targets if isinstance(t, dict) and str(t.get("name", "")).lower() == peer.lower()),
                    None,
                )
                if hit:
                    resolved_peer = hit
            res = await drop_actions.send_taildrop_many(files, resolved_peer, allowed_targets=allowed_ids, runner=run)
            self.state["notice"] = f"Sent {res['count']} file" + ("" if res["count"] == 1 else "s") + f" to {resolved_peer}"
            return res
        if action in ("ocr", "drop.ocr"):
            resolved = drop_actions.validate_dropped_paths(files)
            img = next((p for p in resolved if p.suffix.lower() in drop_actions.IMAGE_EXTENSIONS), resolved[0])
            res = await drop_actions.ocr_image_to_clipboard(str(img), runner=run)
            self.state["notice"] = f"OCR copied ({res['chars']} chars)"
            return res
        if action in ("strip_compress", "compress", "drop.strip_compress"):
            resolved = drop_actions.validate_dropped_paths(files)
            img = next((p for p in resolved if p.suffix.lower() in drop_actions.IMAGE_EXTENSIONS), resolved[0])
            res = await drop_actions.strip_exif_and_compress(str(img), runner=run)
            self.store.add_files([res["output"]])
            self.state["notice"] = "Cleaned " + Path(res["output"]).name
            return res
        if action in ("zip", "zip_and_copy", "drop.zip_and_copy"):
            res = await drop_actions.zip_and_copy_paths(files, runner=run)
            self.store.add_files([res["archive"]])
            self.state["notice"] = "Zipped " + str(res["count"]) + " files"
            return res
        if action in ("slicer", "open_slicer", "drop.open_slicer"):
            res = await drop_actions.open_in_slicer(files, runner=run)
            self.state["notice"] = "Opening in " + res["displayName"]
            return res
        raise ValueError("Unknown drop action: " + action)

    async def _handle_activity_click(self, data: dict) -> dict:
        aid = str(data.get("id") or "").strip()
        if not aid:
            return {"status": "ok", "ignored": True}
        # Always resolve click_op & click_args server-side by activity ID; never trust client-supplied clickOp/clickArgs.
        found = self.activities.get_activity(aid)
        if found is None:
            return {"status": "ok", "ignored": True}
        is_trusted = bool(found.get("trusted"))
        click_op = found.get("click_op")
        click_args = found.get("click_args") if isinstance(found.get("click_args"), dict) else {}
        if not click_op or not isinstance(click_op, str):
            return {"status": "ok", "ignored": True}
        if not is_trusted:
            if click_op not in EXTERNAL_ALLOWED_CLICK_OPS:
                raise ValueError("Untrusted activity cannot invoke privileged action: " + str(click_op))
            if click_op == "shelf.open":
                return {"status": "ok", "action": "shelf.open", "card": str(click_args.get("card") or "")[:40]}
            if click_op == "window.focus":
                return await self.dispatch("window.focus", {"address": click_args.get("address") or click_args.get("windowAddr") or ""})
            raise ValueError("Unsupported external activity click action: " + str(click_op))
        if click_op == "shelf.open":
            return {"status": "ok", "action": "shelf.open", "card": str(click_args.get("card") or "")[:40]}
        if click_op == "obs.toggle_record":
            return await self.obs.toggle_record()
        if click_op == "obs.toggle_stream":
            return await self.obs.toggle_stream()
        if click_op == "obs.toggle_mic_mute":
            return await self.obs.toggle_mic_mute(click_args.get("input"))
        if click_op == "obs.action":
            return await self._handle_obs_action(click_args)
        if click_op == "homelab.toggleLight":
            return await self._handle_homelab_toggle_light(click_args)
        if click_op == "homelab.open":
            return {"status": "ok", "action": "homelab.open", "args": click_args}
        if click_op == "dictation.toggle":
            return {"status": "ok", "action": "dictation.toggle"}
        if click_op == "window.focus":
            return await self.dispatch("window.focus", click_args)
        if click_op == "agent.focus":
            return await self.dispatch("agent.focus", click_args)
        if click_op == "mode.set":
            return await self.dispatch("mode.set", click_args)
        raise ValueError("Unsupported activity click action: " + str(click_op))

    async def dispatch(self, op, data, *, trusted: bool = True):
        if not isinstance(data, dict):
            raise ValueError("Invalid action data")
        if op == "status":
            return self.snapshot()
        if op == "files.add":
            self.store.add_files(data.get("files", []))
        elif op == "files.remove":
            self.store.remove_file(data["id"])
        elif op == "files.pin":
            self.store.pin_file(data["id"], data["pinned"])
        elif op == "files.open":
            await run("xdg-open", self.store.file(data["id"]))
        elif op == "files.pick":
            return await self._pick_files(data)
        elif op == "files.readText":
            raw_path = str(data.get("path") or data.get("file") or "")
            if not raw_path or "\x00" in raw_path:
                raise ValueError("A local file path is required")
            target_tag = str(data.get("target") or "").strip()[:40]
            file_path = local_file(raw_path)
            def _read_bounded_text(p: Path) -> str:
                with p.open("rb") as fh:
                    return fh.read(200_000).decode("utf-8", errors="replace")[:50000]
            text = await asyncio.to_thread(_read_bounded_text, file_path)
            return {"path": str(file_path), "target": target_tag, "text": text}
        elif op == "files.copy":
            await run("wl-copy", "--type", "text/uri-list", data=(self.store.file(data["id"]).as_uri() + "\r\n").encode())
        elif op == "files.copyPaths":
            paths = [local_file(str(f)) for f in data.get("files", [])][:50]
            if not paths or not all(p.exists() for p in paths):
                raise ValueError("Only existing local files can be copied")
            await run("wl-copy", "--type", "text/uri-list", data="".join(p.as_uri() + "\r\n" for p in paths).encode())
            self.state["notice"] = "Copied " + (paths[0].name if len(paths) == 1 else str(len(paths)) + " files")
        elif op == "taildrop.sendPath":
            path = local_file(str(data.get("file", "")))
            if not path.is_file():
                raise ValueError("Only an existing local file can be sent")
            targets = await taildrop_targets()
            if data.get("target") not in {t["id"] for t in targets}:
                raise ValueError("Taildrop destination no longer available")
            self.state["notice"] = "Sending " + path.name
            self.publish()
            await run("tailscale", "file", "cp", "--", str(path), data["target"] + ":", timeout=600)
            self.state["notice"] = "Sent " + path.name
        elif op == "taildrop.targets":
            self.state["targets"] = await taildrop_targets()
        elif op == "taildrop.send":
            path = self.store.file(data["id"])
            targets = await taildrop_targets()
            if data["target"] not in {t["id"] for t in targets}:
                raise ValueError("Taildrop destination no longer available")
            self.state["notice"] = "Sending " + path.name
            self.publish()
            await run("tailscale", "file", "cp", "--", str(path), data["target"] + ":", timeout=600)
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
            entry, raw = self._read_clip_bytes(data["id"])
            url = ("data:" + entry["mime"] + ";base64," + base64.b64encode(raw).decode()) if entry["mime"].startswith("image/") else ""
            return {"id": entry["id"], "url": url}
        elif op in ("clipboard.copy", "clipboard.paste"):
            entry, raw = self._read_clip_bytes(data["id"])
            await run("wl-copy", "--type", entry["mime"], data=raw)
        elif op == "clipboard.pin":
            async with self.key_lock:
                if data["pinned"] and self.store.key is None:
                    has_pins = bool(self.store.db.execute("SELECT count(*) FROM pins").fetchone()[0])
                    self.store.key = await asyncio.to_thread(self.store.unlock_key, has_pins)
                self.store.pin(data["id"], data["pinned"])
        elif op == "clipboard.delete":
            async with self.key_lock:
                self.store.delete_clip(data["id"])
        elif op == "approval.resolve":
            return self.approvals.resolve(data["id"], data["fingerprint"], data["decision"])
        elif op == "audio.set":
            value = max(0, min(100, int(data["value"])))
            await run("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", str(value) + "%")
            self.state["osd"] = {"label": "Volume", "value": value, "until": time.time() + 2}
        elif op == "audio.mute":
            await run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")
        elif op == "brightness.set":
            value = max(1, min(100, int(data["value"])))
            await run("brightnessctl", "set", str(value) + "%")
            self.state["osd"] = {"label": "Brightness", "value": value, "until": time.time() + 2}
        elif op == "screenshot":
            mode = data.get("mode", "region")
            if mode not in ("region", "windows", "fullscreen"):
                raise ValueError("Invalid screenshot mode")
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
            if hasattr(self.store, "secrets") and hasattr(self.store.secrets, "invalidate"):
                self.store.secrets.invalidate("google-calendar")
            await self.refresh_calendar()
        elif op == "calendar.refresh":
            await self.refresh_calendar(force_meta=True)
        elif op == "calendar.list":
            async with self.calendar_lock:
                self.calendar_meta = await asyncio.to_thread(self._calendar().calendars)
                self.calendar_meta_at = time.time()
                self.state["calendarList"] = self.calendar_meta
        elif op == "calendar.grantWrite":
            self.state["calendarStatus"] = "Grant write access in your browser"
            self.publish()
            script = Path(__file__).resolve().parent.parent / "bin/omapill"
            try:
                await run(sys.executable, str(script), "calendar-auth", "--write", timeout=360)
            finally:
                if hasattr(self.store, "secrets") and hasattr(self.store.secrets, "invalidate"):
                    self.store.secrets.invalidate("google-calendar")
                await self.refresh_calendar(force_meta=True)   # never leave the status on "…in your browser"
        elif op == "calendar.month":
            current = calmodel.day_key(time.time())[:7]
            month = data.get("month")
            if month == "today":
                month = None
            elif isinstance(data.get("delta"), int) and not isinstance(data.get("delta"), bool) and abs(data["delta"]) <= 24:
                month = calmodel.shift_month(self.shown_month(), data["delta"])
            elif not (isinstance(month, str) and len(month) == 7 and month[:4].isdigit() and month[4] == "-" and month[5:].isdigit()
                      and 1 <= int(month[5:]) <= 12):
                raise ValueError("Invalid month")
            self.month = None if month == current else month
            start, end = calmodel.fetch_window(self.shown_month(), time.time())
            if start < self.fetched[0] or end > self.fetched[1]:
                self.spawn(self.refresh_calendar())
        elif op == "calendar.open":
            event = next((e for e in self.events if e["key"] == data.get("key")), None)
            if not event:
                raise ValueError("That event is no longer in the calendar")
            link = event.get("join") or event.get("link")
            if not link:
                raise ValueError("That event has no link to open")
            await run("xdg-open", safe_url(link))
        elif op == "calendar.preview":
            try:
                return {"ok": True, "text": calmodel.describe_request(calmodel.validate_event(data.get("form"), calmodel.day_key(time.time())))}
            except ValueError as error:
                return {"ok": False, "error": str(error)}
        elif op == "calendar.create":
            request = calmodel.validate_event(data.get("form"), calmodel.day_key(time.time()))
            writable = {c["id"] for c in self.calendar_meta if c.get("writable")} | {"primary"}
            if request["calendarId"] not in writable:
                raise ValueError("That calendar is read-only")
            async with self.calendar_lock:
                created = await asyncio.to_thread(
                    self._calendar().create, request["calendarId"], calmodel.google_event_body(request)
                )
            self.state["notice"] = "Added " + request["title"][:60] + " · " + calmodel.describe_request(request)
            self.spawn(self.refresh_calendar())
            self.publish()
            return {"status": "ok", "id": created["id"]}
        elif op == "shortcut.apply":
            await self.apply_shortcut()
        elif op == "usage.refresh":
            if not (self.agy_refresh and not self.agy_refresh.done()):
                self.agy_refresh = self.spawn(self.refresh_agy_usage())
            await run("omarchy-agent-usage-update", "--limits-only", "claude", "codex", timeout=90)
            self.state["usage"] = usage_records()
        elif op == "agent.focus":
            windows = await agent_windows()
            target_id = str(data.get("id") or "").strip()
            hit = next((w for w in windows if w["id"] == target_id), None)
            if hit is None and target_id:
                hit = next((w for w in windows if str(w.get("provider", "")).lower() == target_id.lower()), None)
            if hit is None:
                raise ValueError("Agent window is no longer available")
            await run("hyprctl", "dispatch", "focuswindow", "address:" + hit["id"])
        elif op == "window.focus":
            address = str(data.get("address") or data.get("windowAddr") or "").strip()
            if not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", address):
                raise ValueError("Invalid window address")
            await run("hyprctl", "dispatch", "focuswindow", "address:" + address)
        elif op == "activity.refresh":
            self.state["activity"] = await activity()
        elif op == "activity.set":
            rec = self.activities.set_activity(data, trusted=trusted)
            self.publish()
            return rec
        elif op == "activity.clear":
            if data.get("source") and not data.get("id"):
                cleared = self.activities.clear_source(str(data["source"]), trusted=trusted)
            else:
                cleared = self.activities.clear_activity(str(data.get("id") or ""), trusted=trusted)
            self.publish()
            return {"status": "ok", "cleared": cleared}
        elif op == "activity.click":
            res = await self._handle_activity_click(data)
            self.publish()
            return res
        elif op == "agent.status":
            if data.get("clear") is True:
                cleared = self.activities.clear_agent_status(str(data.get("agent") or ""))
                self.publish()
                return {"status": "ok", "cleared": cleared}
            rec = self.activities.set_agent_status(data)
            self.publish()
            return rec
        elif op == "fleet.inbox":
            rec = self.activities.push_fleet_inbox(data)
            self.publish()
            return rec
        elif op == "mode.set":
            self._suppress_auto_dnd_sync = True
            try:
                self.modes.set_mode(
                    data.get("mode"),
                    auto=bool(data.get("auto", False)),
                    source=data.get("source"),
                )
            finally:
                self._suppress_auto_dnd_sync = False
            await self.modes.sync_dnd()
            self.publish()
            return self._mode_snapshot()
        elif op == "obs.action":
            res = await self._handle_obs_action(data)
            self.publish()
            return res
        elif op == "homelab.toggleLight":
            res = await self._handle_homelab_toggle_light(data)
            self.publish()
            return res
        elif op == "drop.classify":
            files = data.get("files") if "files" in data else data.get("paths", [])
            return drop_actions.classify_dropped_files(
                files,
                pinned_targets=self.state["settings"].get("pinnedPeers"),
            )
        elif op == "drop.action":
            res = await self._handle_drop_action(data)
            self.publish()
            return res
        elif op == "settings.set":
            allowed = {"transparent", "hover", "welcome", "calendarIds", "screenshotDirectory"} | set(SHELF_SETTINGS)
            key = data.get("key")
            value = data.get("value")
            if key not in allowed:
                raise ValueError("Unknown setting")
            if key in ("transparent", "hover", "welcome") and not isinstance(value, bool):
                raise ValueError("Invalid value for " + key)
            if key == "calendarIds" and not (isinstance(value, list) and all(isinstance(x, str) for x in value)):
                raise ValueError("Calendar selection must be a list")
            if key == "screenshotDirectory":
                value = validate_screenshot_dir(value)
            if key in SHELF_SETTINGS and not SHELF_SETTINGS[key](value):
                raise ValueError("Invalid value for " + key)
            prev_ha_url = self.state["settings"].get("haUrl")
            self.state["settings"][key] = value
            if key == "haUrl":
                if _ha_normalized_origin(prev_ha_url) != _ha_normalized_origin(value):
                    # Changing the Home Assistant server origin invalidates any prior inline token
                    # so credentials from the previous server are never sent to the new host.
                    self.state["settings"].pop("haToken", None)
                    self.state["settings"].pop("token", None)
                    self.state["settings"].pop("haTokenOrigin", None)
            elif key == "haToken":
                origin = _ha_normalized_origin(self.state["settings"].get("haUrl"))
                if value and origin:
                    self.state["settings"]["haTokenOrigin"] = origin
                else:
                    self.state["settings"].pop("haTokenOrigin", None)
            for short_key, long_key in _ADAPTER_ALIAS_PAIRS:
                if key == short_key:
                    self.state["settings"][long_key] = value
                elif key == long_key:
                    self.state["settings"][short_key] = value
            self._settings_gen += 1
            atomic_json(directory("config") / "settings.json", self.state["settings"])
            self._settings_mtime_ns = self._read_settings_mtime_ns()
            if key == "calendarIds":
                self.spawn(self.refresh_calendar())
            if key == "quickAddShortcut":
                self.spawn(self.apply_shortcut())
            if key == "screenshotDirectory":
                self._watch_screenshots()
            if key == "blipMessages":
                self.blip_wakeup.set()
                if not value and self.blip_proc and self.blip_proc.returncode is None:
                    self.blip_proc.terminate()   # stop reading the notification bus right away
            if key == "plexamp":
                self.plexamp_wakeup.set()
            if key in (
                "autoModes", "obs", "obsEnabled", "obsUrl", "obsPassword", "obsUseKeyring", "obsAutoMode", "obsMicInput",
                "homelab", "homelabEnabled", "haUrl", "haToken", "haUseKeyring", "haPollInterval",
                "haPrinters", "haLights", "haHealthEntities",
                "dictation", "dictationEnabled", "dictationAudioMeter", "dictationStateFile",
            ):
                self._configure_adapters()
        elif op.startswith("imessage.") and not self.enabled("blipMessages"):
            raise ValueError("The Blip integration is off (setting blipMessages)")
        elif op.startswith("plexamp.") and not self.enabled("plexamp"):
            raise ValueError("The Plexamp integration is off (setting plexamp)")
        elif op == "imessage.open":
            chat = data.get("chat")
            if not isinstance(chat, str) or not islandfeeds.CHAT_RE.match(chat):
                raise ValueError("Invalid conversation id")
            shell = str(Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy")) / "shell")
            # 1) Blip's toast for this chat is the newest popup: fire its own action (opens the thread).
            if self.popups.newest_is(chat, time.time()):
                if (await run("qs", "-p", shell, "ipc", "call", "notifications", "invokeLast", check=False)) == "ok":
                    return {"status": "ok"}
            # 2) Blip IPC (needs automation=on in ~/.config/blip/bridge.conf), 3) just open Blip.
            answer = await run("qs", "-p", shell, "ipc", "call", islandfeeds.BLIP_ID, "goto", chat.lstrip("+"), check=False)
            if "shown" not in answer:
                await run("qs", "-p", shell, "ipc", "call", islandfeeds.BLIP_ID, "open", check=False)
        elif op == "plexamp.play":
            info = self.state["plexamp"]
            item = next((i for i in info.get("stations", []) + info.get("playlists", [])
                         if i["key"] == data.get("key") and i["kind"] == data.get("kind")), None)
            if not item:
                raise ValueError("That station or playlist is no longer offered")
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
            try:
                windows = json.loads(await run("hyprctl", "clients", "-j", check=False) or "[]")
            except ValueError:
                windows = []
            if not isinstance(windows, list):
                windows = []
            win = next((w for w in windows if isinstance(w, dict) and str(w.get("class", "")).lower() == "plexamp"), None)
            address = str(win.get("address", "")) if win else ""
            if win and re.fullmatch(r"0x[0-9a-fA-F]+", address):
                await run("hyprctl", "dispatch", "focuswindow", "address:" + address)
            else:
                await run("gtk-launch", "plexamp", check=False)
        elif op == "download.update":
            entry = {k: data.get(k) for k in ("id", "name", "received", "total", "state", "speed", "path")}
            if not isinstance(entry["id"], str):
                raise ValueError("Invalid download id")
            entry["updated"] = time.time()
            self.state["downloads"] = [entry] + [e for e in self.state["downloads"] if e["id"] != entry["id"]][:19]
            if entry["state"] == "complete" and entry.get("path"):
                self.store.add_files([entry["path"]])
        else:
            raise ValueError("Unknown action: " + str(op))
        self.publish()
        return {"status": "ok"}

    def _nearest_upcoming_meeting_sec(self, now: float) -> float | None:
        nearest: float | None = None
        for ev in self.events:
            if ev.get("allDay"):
                continue
            start = ev.get("start")
            end = ev.get("end")
            if start is None:
                continue
            if end is not None and start <= now < end:
                return 0.0
            if start >= now:
                delta = start - now
                if nearest is None or delta < nearest:
                    nearest = delta
        return nearest

    async def refresh_calendar(self, force_meta=False):
        async with self.calendar_lock:
            try:
                api = self._calendar()
                if force_meta or not self.calendar_meta or time.time() - self.calendar_meta_at > 1800:
                    try:
                        self.calendar_meta = await asyncio.to_thread(api.calendars)
                        self.calendar_meta_at = time.time()
                        self.state["calendarList"] = self.calendar_meta
                    except Exception:
                        if not self.calendar_meta:
                            raise
                now = time.time()
                start, end = calmodel.fetch_window(self.shown_month(), now)
                events = await asyncio.to_thread(
                    api.events, self.state["settings"].get("calendarIds", ["primary"]),
                    start, end, self.calendar_meta,
                )
                self.events, self.fetched = events, (start, end)
                self.events_version += 1
                self.state["meetings"] = upcoming_meetings(events, now)
                self.state["calendarCanWrite"] = await asyncio.to_thread(api.can_write)
                self.state["calendarStatus"] = "Updated"
                self.state["calendarUpdated"] = now
                self.modes.on_meeting_proximity(self._nearest_upcoming_meeting_sec(now))
            except Exception as error:
                if hasattr(error, "close"):
                    try:
                        error.close()
                    except Exception:
                        pass
                # HTTP responses and tokens never enter a visible error or log.
                self.state["calendarStatus"] = (
                    "Connect or unlock Google Calendar"
                    if isinstance(error, (RuntimeError, FileNotFoundError))
                    else "Calendar unavailable; last update retained"
                )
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
        if self.state["settings"].get("calendarNotifications") is False or not self.events:
            return []
        shown = calmodel.prune_shown(self.load_shown(), now)
        due = calmodel.due_reminders(self.events, now, shown)
        if due:
            for item in due:
                shown[item["key"]] = now
            atomic_json(self.shown_path(), shown)
        return due

    async def notify(self, item, now):
        event = item["event"]
        day = int((event["startDate"] or calmodel.day_key(event["start"]))[8:]) if event["allDay"] else int(calmodel.day_key(event["start"])[8:])
        color = event.get("color") or "#fcb55b"
        icons = private_dir(directory("cache") / "icons")
        icon = icons / ("cal-" + color.lstrip("#").lower()[:6] + "-" + str(day) + ".svg")
        if not icon.exists():
            icon.write_text(calmodel.notification_icon(color, day))
        link = event.get("join") or event.get("link") or ""
        safe_title = html.escape(str(event["title"]), quote=False)
        safe_body = html.escape(calmodel.notification_body(event, now), quote=False)
        choice = await run(
            "notify-send", "--app-name=OmaPill", "--icon=" + str(icon), "--action=default=Open",
            "--", safe_title, safe_body,
            timeout=6 * 3600, check=False,
        )
        if choice.strip() == "default" and link:
            await run("xdg-open", safe_url(link), check=False)

    async def reminder_loop(self):
        while True:
            try:
                now = time.time()
                if self.events:
                    self.modes.on_meeting_proximity(self._nearest_upcoming_meeting_sec(now))
                for item in self.check_reminders(now):
                    self.spawn(self.notify(item, now))
            except Exception as error:
                self.emit({"type": "error", "error": "Reminders: " + str(error)[:200]})
            await asyncio.sleep(15)

    # ---- quick-add shortcut (Hyprland, runtime bind; never over a taken one)
    async def apply_shortcut(self):
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not shutil.which("hyprctl"):
            return
        async with self.shortcut_lock:
            text = await run("hyprctl", "binds", check=False, timeout=5)
            status, code, registered = shortcut.plan(
                text, self.state["settings"].get("quickAddShortcut"),
                self.shortcut_registered, self.shortcut_owner,
            )
            if code:
                answer = await run("hyprctl", "eval", code, check=False, timeout=5)
                if answer.strip() == "ok":
                    self.shortcut_registered = registered
                else:
                    status = "Quick add: could not bind the shortcut. Check your Hyprland configuration."
            self.state["shortcutStatus"] = status
            self.publish()

    async def release_shortcut(self):
        if not self.shortcut_registered:
            return
        try:
            await run("hyprctl", "eval", shortcut.release_code(self.shortcut_registered, self.shortcut_owner), check=False, timeout=3)
        except Exception:
            pass
        self.shortcut_registered = ""

    async def blip_loop(self):
        """Blip message toasts (seen on the session bus) -> state["messages"], newest first."""
        while True:
            if not self.enabled("blipMessages"):
                if self.state["messages"]:
                    self.state["messages"] = []
                    self.publish()
                self.blip_wakeup.clear()
                if not self.enabled("blipMessages"):
                    await self.blip_wakeup.wait()
                continue
            self.blip_wakeup.clear()
            try:
                proc = await asyncio.create_subprocess_exec(
                    *islandfeeds.MONITOR_CMD, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=MAX_MESSAGE,
                )
            except OSError:
                return   # no busctl: the island simply shows no iMessage activity
            self.children.append(proc)
            self.blip_proc = proc
            try:
                while self.enabled("blipMessages"):
                    line = await proc.stdout.readline()
                    if not line or not self.enabled("blipMessages"):
                        break
                    try:
                        toast = self.popups.feed(json.loads(line))
                    except ValueError:
                        continue
                    if not toast or not self.enabled("blipMessages"):
                        continue
                    self.state["messages"] = [toast] + [m for m in self.state["messages"] if m["id"] != toast["id"]][:4]
                    self.publish()
            finally:
                await _terminate_proc(proc, timeout=3.0)
                if proc in self.children:
                    self.children.remove(proc)
                self.blip_proc = None
            if not self.enabled("blipMessages"):
                continue
            try:
                await asyncio.wait_for(self.blip_wakeup.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    def plex(self, server=None):
        if not self.plex_token:
            self.plex_token = plexamp.find_token()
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
        gen = self._settings_gen
        if not self.enabled("plexamp"):
            return False
        info = self.state["plexamp"]
        try:
            tl = await asyncio.to_thread(plexamp.timeline)
        except Exception as error:
            if hasattr(error, "close"):
                try:
                    error.close()
                except Exception:
                    pass
            if not self.enabled("plexamp") or self._settings_gen != gen:
                return False
            if info.get("available"):
                self.state["plexamp"] = {"available": False}
                self.publish()
            return False
        if not self.enabled("plexamp") or self._settings_gen != gen:
            return False
        if not tl:
            return True
        self.plex_server = tl["server"]
        track = tl["track"] or {}
        server_changed = tl["server"].get("machineIdentifier") != info.get("serverId")
        changed = server_changed or track.get("ratingKey") != (info.get("track") or {}).get("ratingKey")
        next_info = dict(
            info, available=True, state=tl["state"], shuffle=tl["shuffle"], repeat=tl["repeat"],
            serverId=tl["server"].get("machineIdentifier"),
            track={k: track.get(k) for k in ("ratingKey", "title", "artist", "album", "year")} if track else None,
        )
        stale = force or changed or time.time() - info.get("extrasAt", 0) > 600
        if stale and track.get("ratingKey"):
            try:
                plex = await asyncio.to_thread(self.plex)
                if not self.enabled("plexamp") or self._settings_gen != gen:
                    return False
                rating = await asyncio.to_thread(plex.rating, track["ratingKey"])
                if not self.enabled("plexamp") or self._settings_gen != gen:
                    return False
                next_info["liked"] = (rating or 0) >= 10
                if force or server_changed or time.time() - info.get("extrasAt", 0) > 600 or track.get("artistKey") != info.get("artistKey"):
                    stations = await asyncio.to_thread(plex.stations, track.get("section"), track.get("artistKey"))
                    if not self.enabled("plexamp") or self._settings_gen != gen:
                        return False
                    playlists = await asyncio.to_thread(plex.playlists)
                    if not self.enabled("plexamp") or self._settings_gen != gen:
                        return False
                    next_info["stations"] = stations
                    next_info["playlists"] = playlists
                    next_info["extrasAt"] = time.time()
                next_info["artistKey"], next_info["error"] = track.get("artistKey"), ""
            except Exception as error:
                code = getattr(error, "code", None)
                if hasattr(error, "close"):
                    try:
                        error.close()
                    except Exception:
                        pass
                if not self.enabled("plexamp") or self._settings_gen != gen:
                    return False
                if code == 401:
                    self.plex_token = ""   # re-read after a sign-in change
                next_info["error"] = "Plex server unavailable" if not isinstance(error, ValueError) else str(error)
        if not self.enabled("plexamp") or self._settings_gen != gen:
            return False
        public = {k: v for k, v in next_info.items()}
        if public != info:
            self.state["plexamp"] = public
            self.publish()
        return True

    async def plexamp_loop(self):
        while True:
            if not self.enabled("plexamp"):
                if self.state["plexamp"].get("available"):
                    self.state["plexamp"] = {"available": False}
                    self.publish()
                self.plex_token = ""
                self.plexamp_wakeup.clear()
                if not self.enabled("plexamp"):
                    await self.plexamp_wakeup.wait()
                continue
            self.plexamp_wakeup.clear()
            try:
                up = await self.plexamp_refresh()
            except Exception:
                up = False
            if not self.enabled("plexamp"):
                continue
            try:
                await asyncio.wait_for(self.plexamp_wakeup.wait(), timeout=3 if up else 15)
            except asyncio.TimeoutError:
                pass

    async def weather_loop(self):
        while True:
            try:
                location = islandfeeds.weather_location()
                if not location:   # no Omarchy weather location set: show no weather, check again later
                    if self.state["weather"]:
                        self.state["weather"] = None
                        self.publish()
                    await asyncio.sleep(60)
                    continue
                unit = islandfeeds.temperature_unit(self.state["settings"])
                weather = await asyncio.to_thread(islandfeeds.fetch_weather, location, unit)
                if not weather:
                    raise ValueError("unexpected weather response")
                weather["updated"] = time.time()
                self.state["weather"], self.state["weatherError"] = weather, ""
                self.publish()
                await asyncio.sleep(900)   # cached 15 min
            except Exception as error:
                if hasattr(error, "close"):
                    try:
                        error.close()
                    except Exception:
                        pass
                self.state["weatherError"] = type(error).__name__ + ": " + str(error)[:120]
                await asyncio.sleep(60)    # keep the last reading; retry soon

    def _watch_screenshots(self) -> None:
        if not self.watcher or not self.watcher.available:
            return
        folder = screenshot_dir(self.state["settings"])
        if self._watched_screenshot_dir and self._watched_screenshot_dir != folder:
            self.watcher.unwatch(self._watched_screenshot_dir)
        self._watched_screenshot_dir = folder
        self.watcher.watch_target(folder, lambda *_: self.mark_dirty("screenshots"), is_dir=True)

    def _setup_watchers(self) -> None:
        try:
            loop = asyncio.get_running_loop()
            self.watcher = InotifyWatcher(
                loop,
                on_overflow=lambda: self.mark_dirty("settings", "system", "usage", "pods", "screenshots", "downloads"),
            )
        except Exception:
            self.watcher = None
            return
        if not self.watcher.available:
            return
        self._watch_screenshots()
        self.watcher.watch_target(self.download_tracker.folder, lambda *_: self.mark_dirty("downloads"), is_dir=True)
        self.watcher.watch_target(usage_dir(), lambda *_: self.mark_dirty("usage"), is_dir=True)
        self.watcher.watch_target(pods_path(), lambda *_: self.mark_dirty("pods"), is_dir=False)
        self.watcher.watch_target(directory("config") / "settings.json", lambda *_: self.mark_dirty("settings"), is_dir=False)
        for backlight in Path("/sys/class/backlight").glob("*/brightness"):
            self.watcher.watch(backlight, lambda *_: self.mark_dirty("system"))

    async def hyprland_event_loop(self):
        """Listen to Hyprland .socket2.sock window events instead of polling hyprctl/ps every 2s."""
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return
        backoff = 1.0
        while True:
            sock = hyprland_socket_path(".socket2.sock")
            if sock is None:
                self._hypr_events_connected = False
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)
                continue
            writer = None
            try:
                reader, writer = await asyncio.open_unix_connection(str(sock))
                self._hypr_events_connected = True
                backoff = 1.0
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    event_name = line.decode("utf-8", errors="replace").split(">>", 1)[0].strip()
                    if event_name in _HYPR_WINDOW_EVENTS:
                        self.mark_dirty("windows")
            except asyncio.CancelledError:
                self._hypr_events_connected = False
                if writer is not None:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except OSError:
                        pass
                raise
            except OSError:
                pass
            finally:
                self._hypr_events_connected = False
                if writer is not None:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except OSError:
                        pass
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2.0)

    async def wl_paste_loop(self, kind: str, mime: str):
        """Supervise wl-paste --watch with capped exponential backoff on exit."""
        script = Path(__file__).resolve().parent.parent / "bin/omapill"
        backoff = 1.0
        while True:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "wl-paste", "--type", kind, "--watch", str(script), "capture", mime,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
            except OSError:
                return
            self.children.append(proc)
            started = time.monotonic()
            try:
                await proc.wait()
            except asyncio.CancelledError:
                await _terminate_proc(proc, timeout=3.0)
                raise
            finally:
                if proc in self.children:
                    self.children.remove(proc)
            if time.monotonic() - started > 30.0:
                backoff = 1.0
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2.0)

    async def _wait_for_poll_tick(self, timeout: float | None = None) -> None:
        wait_timeout = self.poll_interval if timeout is None else max(0.0, float(timeout))
        if self.state_dirty.is_set() or wait_timeout <= 0.0:
            self.state_dirty.clear()
            return
        dirty_task = asyncio.create_task(self.state_dirty.wait())
        sleep_task = asyncio.create_task(asyncio.sleep(wait_timeout))
        try:
            done, pending = await asyncio.wait({dirty_task, sleep_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.result()
        except asyncio.CancelledError:
            dirty_task.cancel()
            sleep_task.cancel()
            await asyncio.gather(dirty_task, sleep_task, return_exceptions=True)
            raise
        finally:
            self.state_dirty.clear()

    async def poll(self):
        loop = asyncio.get_running_loop()
        initial = True
        next_full_refresh = loop.time() + self.poll_interval
        while True:
            try:
                now_mono = loop.time()
                slices = set(self.dirty_slices)
                self.dirty_slices.clear()
                deadline_due = now_mono >= next_full_refresh
                full_tick = initial or deadline_due or not slices
                if full_tick:
                    next_full_refresh = now_mono + self.poll_interval

                if full_tick or "settings" in slices:
                    mtime_ns = self._read_settings_mtime_ns()
                    if not initial and ("settings" in slices or mtime_ns != self._settings_mtime_ns):
                        disk_cfg = load_config_strict()
                        if disk_cfg is not None:
                            self._settings_mtime_ns = mtime_ns
                            self._settings_gen += 1
                            self.state["settings"] = disk_cfg
                            self._normalize_v2_settings(self.state["settings"])
                            self._configure_adapters()
                            self.blip_wakeup.set()
                            self.plexamp_wakeup.set()

                if full_tick or "system" in slices:
                    old = self.state["system"]
                    current = await system_status()
                    if old.get("volume") and current.get("volume") and current["volume"] != old["volume"]:
                        self.state["osd"] = {"label": "Volume", "value": current["volume"]["percent"], "until": time.time() + 2}
                    elif old.get("brightness") is not None and current.get("brightness") != old["brightness"]:
                        self.state["osd"] = {"label": "Brightness", "value": current["brightness"], "until": time.time() + 2}
                    if battery_plug_changed(old.get("battery"), current.get("battery")):
                        self.state["osd"] = {"label": current["battery"]["status"], "value": current["battery"]["percent"], "until": time.time() + 4}
                    self.state["system"] = current

                if full_tick or "usage" in slices:
                    self.state["usage"] = usage_records()

                if full_tick or "pods" in slices:
                    self.state["pods"] = pods_status()

                if initial or "windows" in slices or (full_tick and not self._hypr_events_connected):
                    self.state["agentWindows"] = await agent_windows()

                if full_tick or "screenshots" in slices:
                    folder = screenshot_dir(self.state["settings"])
                    shots = scan_media_captures(folder)
                    if not initial:
                        self.store.add_files(sorted(shots - self.last_shots))
                    self.last_shots = shots

                if full_tick or "downloads" in slices:
                    fallback, completed = self.download_tracker.scan()
                    if completed:
                        self.store.add_files(completed)
                    browser = [e for e in self.state["downloads"] if not e["id"].startswith("file:") and e["updated"] > time.time() - 3600]
                    names = {e["name"] for e in browser if e["updated"] > time.time() - 10}
                    self.state["downloads"] = browser + [e for e in fallback if e["name"] not in names]

                initial = False
                self.publish()
            except Exception as error:
                self.emit({"type": "error", "error": "Desktop refresh: " + str(error)[:200]})
            remaining = max(0.0, next_full_refresh - loop.time())
            await self._wait_for_poll_tick(timeout=remaining)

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
            if op not in SOCKET_ALLOWED_OPS:
                raise ValueError("Action not allowed over Unix socket: " + str(op))
            if op == "status":
                result = self.redacted_status()
            elif op == "approval.wait":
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
                result = await self.dispatch(op, data, trusted=False)
            writer.write((json.dumps({"ok": True, "result": result}) + "\n").encode())
        except Exception as error:
            writer.write((json.dumps({"ok": False, "error": str(error)[:500]}) + "\n").encode())
        finally:
            if disconnect:
                disconnect.cancel()
            if waiting and not waiting.done():
                waiting.cancel()
            try:
                await writer.drain()
            except (ConnectionError, BrokenPipeError):
                pass
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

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
            if not line:
                break
            try:
                self.spawn(action(json.loads(line)))
            except ValueError:
                self.emit({"type": "error", "error": "Invalid UI message"})

    async def start(self, standalone=False):
        os.umask(0o077)
        private_dir(runtime_dir())
        lock = open(runtime_dir() / "bridge.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise RuntimeError("OmaPill bridge already running")
        except Exception:
            lock.close()
            raise
        path = socket_path()
        server = None
        try:
            if path.exists():
                path.unlink()
            server = await asyncio.start_unix_server(self.handle, path=str(path), limit=MAX_MESSAGE)
            path.chmod(0o600)
            self._setup_watchers()
            if shutil.which("wl-paste") and os.environ.get("WAYLAND_DISPLAY"):
                self.spawn(self.wl_paste_loop("text", "text/plain"))
                self.spawn(self.wl_paste_loop("image", "image/png"))
            self.spawn(self._load_pins_async())
            self.spawn(self.hyprland_event_loop())
            self.spawn(self.poll())
            self.spawn(self.calendar_loop())
            self.spawn(self.blip_loop())
            self.spawn(self.weather_loop())
            self.spawn(self.plexamp_loop())
            self.spawn(self.obs.run_forever())
            self.spawn(self.homelab.run_forever())
            self.spawn(self.dictation.run_forever())
            self.spawn(self.reminder_loop())
            self.spawn(self.apply_shortcut())
            self.publish(force_snapshot=True)
            if standalone:
                await asyncio.Event().wait()
            else:
                await self.stdin_loop()
        finally:
            if self.watcher is not None:
                self.watcher.close()
                self.watcher = None
            await self.dictation.stop_audio_meter()
            await self.release_shortcut()
            self.approvals.close()
            if server is not None:
                server.close()
                await server.wait_closed()
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            for proc in list(self.children):
                await _terminate_proc(proc, timeout=3.0)
            self.children.clear()
            path.unlink(missing_ok=True)
            lock.close()
