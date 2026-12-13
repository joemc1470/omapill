from __future__ import annotations

import asyncio
import copy
import math
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from .common import run

VALID_AGENTS = ("claude", "codex", "agy", "juno", "izzy")
VALID_AGENT_STATES = ("idle", "working", "waiting", "alert")
VALID_MODES = ("coding", "streaming", "meeting", "focus")

RESERVED_INTERNAL_SOURCES = frozenset({
    "obs", "homelab", "dictation", "fleet", "mode", "downloads", "calendar", "system", "internal",
})
EXTERNAL_ALLOWED_CLICK_OPS = frozenset({"shelf.open", "window.focus"})
_SAFE_WINDOW_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{1,16}$")

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
SAFE_OP_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SAFE_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
SAFE_TINTS = frozenset({
    "accent", "purple", "amber", "red", "green", "blue", "cyan", "neutral", "orange", "pink",
})

MAX_ACTIVITIES = 64
MAX_TTL_SEC = 86400.0
HIGH_QUOTA_THRESHOLD = 80.0
MEETING_LEAD_SECONDS = 120.0

MODE_PRESETS: dict[str, dict[str, Any]] = {
    "coding": {
        "label": "Coding",
        "icon": "code",
        "cards": ["agents", "files", "clipboard", "nowplaying"],
        "dnd": False,
        "suppressPopups": False,
        "dimNonUrgent": False,
    },
    "streaming": {
        "label": "Streaming",
        "icon": "sensors",
        "cards": ["obs", "teleprompter", "homelab", "nowplaying"],
        "dnd": True,
        "suppressPopups": True,
        "dimNonUrgent": False,
    },
    "meeting": {
        "label": "Meeting",
        "icon": "videocam",
        "cards": ["meetings", "nowplaying"],
        "dnd": True,
        "suppressPopups": True,
        "dimNonUrgent": True,
    },
    "focus": {
        "label": "Focus",
        "icon": "timer",
        "cards": ["focus", "nowplaying"],
        "dnd": True,
        "suppressPopups": True,
        "dimNonUrgent": True,
    },
}


def _clean_text(value: Any, max_len: int, field: str, required: bool = False) -> str:
    if value is None:
        if required:
            raise ValueError(f"{field} is required")
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if required and not text:
        raise ValueError(f"{field} must not be empty")
    return text[:max_len]


def _validate_tint(value: Any) -> str:
    if value is None or value == "":
        return "accent"
    if not isinstance(value, str):
        raise ValueError("tint must be a string")
    tint = value.strip()
    lower = tint.lower()
    if lower in SAFE_TINTS:
        return lower
    if SAFE_HEX_RE.fullmatch(tint):
        return tint
    raise ValueError(f"Unsupported tint: {tint!r}")


def _validate_progress(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("progress must be a number or None")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError("progress must be finite")
    return max(0.0, min(1.0, num))


def _validate_priority(value: Any) -> int:
    if value is None:
        return 50
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("priority must be an integer")
    return max(0, min(1000, value))


def _validate_ttl(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("ttl_sec must be a number or None")
    num = float(value)
    if not math.isfinite(num) or num < 0:
        raise ValueError("ttl_sec must be a non-negative finite number")
    if num == 0:
        return None
    return min(num, MAX_TTL_SEC)


def _validate_quota(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("quota_pct must be a number or None")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError("quota_pct must be finite")
    return max(0.0, min(100.0, num))


class ActivityManager:
    """Generic Live-Activity push bus + unified AI agent fleet & inbox tracker.

    Pure in-memory, stdlib-only, deterministic with an injectable clock so
    Bridge can integrate it with zero background timers when idle.
    """

    def __init__(
        self,
        on_change: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._on_change = on_change
        self._clock = clock
        self._activities: dict[str, dict[str, Any]] = {}
        self._agents: dict[str, dict[str, Any]] = {}
        self._pending_approvals: int = 0
        self._fleet_inbox: dict[str, Any] = {
            "unread": 0,
            "sender": "",
            "subject": "",
            "agent": "",
            "urgent": False,
            "updated_at": 0.0,
            "messages": [],
        }

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _now(self, now: float | None = None) -> float:
        return self._clock() if now is None else float(now)

    def _is_reserved_name(self, value: str) -> bool:
        low = value.strip().lower()
        if low in RESERVED_INTERNAL_SOURCES:
            return True
        for prefix in RESERVED_INTERNAL_SOURCES:
            if low.startswith((prefix + ".", prefix + ":", prefix + "/", prefix + "-", prefix + "_")):
                return True
        return False

    # ------------------------------------------------------------------
    # Generic Live Activities
    # ------------------------------------------------------------------
    def set_activity(
        self,
        payload: dict[str, Any],
        now: float | None = None,
        *,
        trusted: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Activity payload must be a dict")
        activity_id = _clean_text(payload.get("id"), 128, "id", required=True)
        if not SAFE_ID_RE.fullmatch(activity_id):
            raise ValueError("Invalid activity id")

        source = _clean_text(payload.get("source", "external"), 64, "source") or "external"
        if not trusted:
            if self._is_reserved_name(source):
                raise ValueError(f"Reserved internal activity source: {source!r}")
            if self._is_reserved_name(activity_id):
                raise ValueError(f"Reserved internal activity id: {activity_id!r}")
            existing = self._activities.get(activity_id)
            if existing is not None and existing.get("trusted"):
                raise ValueError(f"Cannot overwrite internal activity: {activity_id!r}")

        icon = _clean_text(payload.get("icon", ""), 64, "icon")
        label = _clean_text(payload.get("label"), 120, "label", required=True)
        sublabel = _clean_text(payload.get("sublabel", ""), 200, "sublabel")
        progress = _validate_progress(payload.get("progress"))
        tint = _validate_tint(payload.get("tint", "accent"))
        priority = _validate_priority(payload.get("priority", 50))

        raw_ttl = payload.get("ttl_sec", payload.get("ttlSec"))
        ttl_sec = _validate_ttl(raw_ttl)

        raw_click_op = payload.get("click_op", payload.get("clickOp"))
        click_op: str | None = None
        if raw_click_op is not None and raw_click_op != "":
            if not isinstance(raw_click_op, str) or not SAFE_OP_RE.fullmatch(raw_click_op.strip()):
                raise ValueError("Invalid click_op")
            click_op = raw_click_op.strip()

        raw_click_args = payload.get("click_args", payload.get("clickArgs"))
        click_args: dict[str, Any] | None = None
        if raw_click_args is not None:
            if not isinstance(raw_click_args, dict):
                raise ValueError("click_args must be a dict or None")
            click_args = copy.deepcopy(raw_click_args)

        if not trusted and click_op is not None:
            if click_op not in EXTERNAL_ALLOWED_CLICK_OPS:
                raise ValueError(f"External activity click_op is not permitted: {click_op!r}")
            if click_op == "window.focus":
                addr = str((click_args or {}).get("address") or (click_args or {}).get("windowAddr") or "").strip()
                if not _SAFE_WINDOW_ADDR_RE.fullmatch(addr):
                    raise ValueError("External window.focus activity requires a valid hex address")
                click_args = {"address": addr}
            elif click_op == "shelf.open":
                card = _clean_text((click_args or {}).get("card", ""), 40, "card")
                click_args = {"card": card} if card else {}

        ts = self._now(now)
        self.prune_expired(now=ts, _notify=False)

        if activity_id not in self._activities and len(self._activities) >= MAX_ACTIVITIES:
            # Evict lowest-priority oldest entry; untrusted callers cannot evict trusted entries.
            pool = (
                list(self._activities.values())
                if trusted
                else [item for item in self._activities.values() if not item.get("trusted")]
            )
            if not pool:
                raise ValueError("Activity queue full")
            victim = min(pool, key=lambda item: (item["priority"], item["updated_at"]))
            self._activities.pop(victim["id"], None)

        record = {
            "id": activity_id,
            "source": source,
            "trusted": bool(trusted),
            "icon": icon,
            "label": label,
            "sublabel": sublabel,
            "progress": progress,
            "tint": tint,
            "priority": priority,
            "ttl_sec": ttl_sec,
            "expires_at": (ts + ttl_sec) if ttl_sec is not None else None,
            "updated_at": ts,
            "click_op": click_op,
            "click_args": click_args,
        }
        self._activities[activity_id] = record
        self._notify()
        return copy.deepcopy(record)

    def get_activity(self, activity_id: str, now: float | None = None) -> dict[str, Any] | None:
        if not isinstance(activity_id, str) or not activity_id.strip():
            return None
        ts = self._now(now)
        self.prune_expired(now=ts, _notify=False)
        item = self._activities.get(activity_id.strip())
        return copy.deepcopy(item) if item is not None else None

    def clear_activity(self, activity_id: str, *, trusted: bool = True) -> bool:
        if not isinstance(activity_id, str):
            return False
        key = activity_id.strip()
        existing = self._activities.get(key)
        if existing is None:
            return False
        if not trusted and existing.get("trusted"):
            raise ValueError(f"Cannot clear internal activity: {key!r}")
        removed = self._activities.pop(key, None) is not None
        if removed:
            self._notify()
        return removed

    def clear_source(self, source: str, *, trusted: bool = True) -> int:
        if not isinstance(source, str):
            return 0
        target = source.strip()
        if not trusted and self._is_reserved_name(target):
            raise ValueError(f"Cannot clear internal activity source: {target!r}")
        ids = [
            aid for aid, item in self._activities.items()
            if item.get("source") == target and (trusted or not item.get("trusted"))
        ]
        for aid in ids:
            self._activities.pop(aid, None)
        if ids:
            self._notify()
        return len(ids)

    def prune_expired(self, now: float | None = None, *, _notify: bool = True) -> list[str]:
        ts = self._now(now)
        expired = [
            aid
            for aid, item in self._activities.items()
            if item["expires_at"] is not None and item["expires_at"] <= ts
        ]
        for aid in expired:
            self._activities.pop(aid, None)
        if expired and _notify:
            self._notify()
        return expired

    def next_expiry(self, now: float | None = None) -> float | None:
        """Seconds until the soonest activity expires, or None if none have a TTL."""
        ts = self._now(now)
        expiries = [
            item["expires_at"] - ts
            for item in self._activities.values()
            if item["expires_at"] is not None
        ]
        if not expiries:
            return None
        return max(0.0, min(expiries))

    def snapshot(self, now: float | None = None) -> list[dict[str, Any]]:
        """Return prioritized list of active live activities (highest priority first)."""
        ts = self._now(now)
        self.prune_expired(now=ts, _notify=False)
        ordered = sorted(
            self._activities.values(),
            key=lambda item: (-item["priority"], -item["updated_at"], item["id"]),
        )
        return [copy.deepcopy(item) for item in ordered]

    def top_activity(self, now: float | None = None) -> dict[str, Any] | None:
        items = self.snapshot(now=now)
        return items[0] if items else None

    # ------------------------------------------------------------------
    # Unified AI Agent Fleet & Fleet-Mail Inbox
    # ------------------------------------------------------------------
    def set_agent_status(self, payload: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Agent status payload must be a dict")
        raw_agent = _clean_text(payload.get("agent"), 32, "agent", required=True).lower()
        if raw_agent not in VALID_AGENTS:
            raise ValueError(f"Unsupported agent: {raw_agent!r}")

        raw_state = _clean_text(payload.get("state", "idle"), 32, "state").lower()
        if raw_state not in VALID_AGENT_STATES:
            raise ValueError(f"Unsupported agent state: {raw_state!r}")

        task = _clean_text(payload.get("task", ""), 200, "task")
        raw_quota = payload.get("quota_pct", payload.get("quotaPct"))
        quota_pct = _validate_quota(raw_quota)
        window_addr = _clean_text(
            payload.get("window_addr", payload.get("windowAddr", "")), 128, "window_addr"
        )
        host = _clean_text(payload.get("host", ""), 64, "host")
        raw_pending = payload.get("approvals_pending", payload.get("approvalsPending", 0))
        if isinstance(raw_pending, bool) or not isinstance(raw_pending, int) or raw_pending < 0:
            raise ValueError("approvals_pending must be a non-negative int")

        ts = self._now(now)
        record = {
            "agent": raw_agent,
            "state": raw_state,
            "task": task,
            "quota_pct": quota_pct,
            "window_addr": window_addr,
            "host": host,
            "approvals_pending": raw_pending,
            "updated_at": ts,
        }
        self._agents[raw_agent] = record
        self._notify()
        return copy.deepcopy(record)

    def clear_agent_status(self, agent: str) -> bool:
        if not isinstance(agent, str):
            return False
        removed = self._agents.pop(agent.strip().lower(), None) is not None
        if removed:
            self._notify()
        return removed

    def set_pending_approvals(self, count: int) -> None:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("pending approvals count must be a non-negative int")
        if self._pending_approvals != count:
            self._pending_approvals = count
            self._notify()

    def push_fleet_inbox(self, payload: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Fleet inbox payload must be a dict")
        raw_unread = payload.get("unread", payload.get("unread_count", 0))
        if isinstance(raw_unread, bool) or not isinstance(raw_unread, int) or raw_unread < 0:
            raise ValueError("unread count must be a non-negative integer")

        sender = _clean_text(
            payload.get("sender", payload.get("latest_sender", payload.get("from", ""))), 80, "sender"
        )
        subject = _clean_text(
            payload.get("subject", payload.get("latest_subject", "")), 200, "subject"
        )
        agent = _clean_text(payload.get("agent", ""), 32, "agent").lower()
        if agent and agent not in VALID_AGENTS:
            raise ValueError(f"Unsupported fleet inbox agent: {agent!r}")
        urgent = bool(payload.get("urgent", False))

        messages: list[dict[str, str]] = []
        raw_messages = payload.get("messages")
        if isinstance(raw_messages, list):
            for entry in raw_messages[:10]:
                if isinstance(entry, dict):
                    messages.append({
                        "sender": _clean_text(entry.get("sender", ""), 80, "message.sender"),
                        "subject": _clean_text(entry.get("subject", ""), 200, "message.subject"),
                    })

        ts = self._now(now)
        self._fleet_inbox = {
            "unread": raw_unread,
            "sender": sender,
            "subject": subject,
            "agent": agent,
            "urgent": urgent,
            "updated_at": ts,
            "messages": messages,
        }
        self._notify()
        return copy.deepcopy(self._fleet_inbox)

    def fleet_snapshot(
        self,
        now: float | None = None,
        pending_approvals: int | None = None,
    ) -> dict[str, Any]:
        """Return unified AI agent fleet status and ambient pill pulse state.

        Pulse precedence:
        - ``red``: pending approval, unread fleet-mail, or an agent in ``alert`` state
        - ``amber``: any agent quota strictly above 80%
        - ``purple``: any agent actively ``working`` or ``waiting``
        - ``idle``: otherwise
        """
        _ = self._now(now)
        state_rank = {"alert": 0, "waiting": 1, "working": 2, "idle": 3}
        agent_rank = {name: idx for idx, name in enumerate(VALID_AGENTS)}
        agents = sorted(
            (copy.deepcopy(a) for a in self._agents.values()),
            key=lambda a: (state_rank.get(a["state"], 9), agent_rank.get(a["agent"], 99)),
        )

        working_count = sum(1 for a in agents if a["state"] == "working")
        waiting_count = sum(1 for a in agents if a["state"] == "waiting")
        alert_count = sum(1 for a in agents if a["state"] == "alert")
        active_count = working_count + waiting_count + alert_count

        quotas = [a["quota_pct"] for a in agents if a["quota_pct"] is not None]
        max_quota_pct = max(quotas) if quotas else 0.0
        high_quota_agents = [
            a["agent"] for a in agents
            if a["quota_pct"] is not None and a["quota_pct"] > HIGH_QUOTA_THRESHOLD
        ]

        agent_approvals = sum(int(a.get("approvals_pending", 0)) for a in agents)
        total_approvals = (
            self._pending_approvals if pending_approvals is None else max(0, int(pending_approvals))
        ) + agent_approvals

        unread = int(self._fleet_inbox.get("unread", 0))

        pulse = "idle"
        pulse_reason = ""
        summary = ""
        if total_approvals > 0:
            pulse = "red"
            pulse_reason = "approval"
            summary = f"{total_approvals} approval" + ("s" if total_approvals != 1 else "")
        elif unread > 0:
            pulse = "red"
            pulse_reason = "fleet-mail"
            sender = self._fleet_inbox.get("sender") or "fleet"
            summary = f"{unread} mail · {sender}"
        elif alert_count > 0:
            pulse = "red"
            pulse_reason = "agent-alert"
            summary = f"{alert_count} alert" + ("s" if alert_count != 1 else "")
        elif high_quota_agents:
            pulse = "amber"
            pulse_reason = "quota"
            summary = f"Quota {round(max_quota_pct)}%"
        elif working_count > 0 or waiting_count > 0:
            pulse = "purple"
            pulse_reason = "active"
            summary = f"{working_count or waiting_count} active"

        return {
            "agents": agents,
            "active_count": active_count,
            "working_count": working_count,
            "waiting_count": waiting_count,
            "alert_count": alert_count,
            "pending_approvals": total_approvals,
            "max_quota_pct": max_quota_pct,
            "high_quota_agents": high_quota_agents,
            "inbox": copy.deepcopy(self._fleet_inbox),
            "pulse": pulse,
            "pulse_active": pulse != "idle",
            "pulse_reason": pulse_reason,
            "summary": summary,
        }

    def full_snapshot(
        self,
        now: float | None = None,
        pending_approvals: int | None = None,
    ) -> dict[str, Any]:
        ts = self._now(now)
        items = self.snapshot(now=ts)
        return {
            "activities": items,
            "top": items[0] if items else None,
            "fleet": self.fleet_snapshot(now=ts, pending_approvals=pending_approvals),
        }


async def apply_system_dnd(
    enabled: bool,
    *,
    runner=run,
    which: Callable[[str], str | None] = shutil.which,
    shell_path: str | Path | None = None,
) -> bool:
    """Safely toggle system Do-Not-Disturb via Omarchy notifications IPC, ``omarchy-dnd``, or ``makoctl``.

    Never uses shell strings and returns ``False`` cleanly when no DND tool succeeds.
    """
    flag = bool(enabled)
    desired = "on" if flag else "off"

    # 1. Native Omarchy shell notifications IPC (qs -p <omarchy>/shell ipc call notifications setDnd on/off)
    if which("qs"):
        shell = Path(shell_path) if shell_path is not None else (
            Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy")) / "shell"
        )
        if (shell / "plugins" / "notifications" / "Service.qml").is_file():
            try:
                out = await runner(
                    "qs", "-p", str(shell), "ipc", "call", "notifications", "setDnd", desired,
                    timeout=5, check=False,
                )
                if isinstance(out, str) and out.strip().lower() == desired:
                    return True
            except Exception:
                pass

    # 2. Standalone omarchy-dnd wrapper if present (require zero exit status)
    if which("omarchy-dnd"):
        try:
            await runner("omarchy-dnd", desired, timeout=5, check=True)
            return True
        except Exception:
            return False

    # 3. Legacy makoctl fallback (require zero exit status)
    if which("makoctl"):
        args = ("makoctl", "mode", "-a", "do-not-disturb") if flag else (
            "makoctl", "mode", "-r", "do-not-disturb"
        )
        try:
            await runner(*args, timeout=5, check=True)
            return True
        except Exception:
            return False

    return False


class ModeManager:
    """Context-aware shelf mode controller (coding, streaming, meeting, focus)."""

    def __init__(
        self,
        initial_mode: str = "coding",
        *,
        auto_switch_enabled: bool = True,
        custom_presets: dict[str, dict[str, Any]] | None = None,
        on_change: Callable[[dict[str, Any]], Any] | None = None,
        dnd_handler: Callable[[bool], Any] | None = None,
    ) -> None:
        if initial_mode not in VALID_MODES:
            raise ValueError(f"Unknown mode: {initial_mode!r}")
        self._presets = copy.deepcopy(MODE_PRESETS)
        if custom_presets:
            self.update_presets(custom_presets)
        self.current: str = initial_mode
        self.previous: str | None = None
        self.auto_active: bool = False
        self.auto_source: str | None = None
        self.auto_switch_enabled: bool = bool(auto_switch_enabled)
        self.dnd_active: bool = bool(self._presets[initial_mode]["dnd"])
        self.dnd_applied: bool = False
        self._on_change = on_change
        self._dnd_handler = dnd_handler
        self._dnd_lock = asyncio.Lock()
        # Track active automatic-mode inputs so all triggers evaluate through centralized precedence.
        self._obs_live: bool = False
        self._meeting_in_sec: float | None = None
        self._focus_active: bool = False

    def update_presets(self, custom_presets: dict[str, dict[str, Any]]) -> None:
        if not isinstance(custom_presets, dict):
            raise ValueError("custom_presets must be a dict")
        for mode, overrides in custom_presets.items():
            if mode not in VALID_MODES or not isinstance(overrides, dict):
                continue
            preset = self._presets[mode]
            if isinstance(overrides.get("cards"), list) and all(isinstance(c, str) for c in overrides["cards"]):
                preset["cards"] = list(dict.fromkeys(overrides["cards"]))
            for key in ("dnd", "suppressPopups", "dimNonUrgent"):
                if isinstance(overrides.get(key), bool):
                    preset[key] = overrides[key]

    def set_auto_switch_enabled(self, enabled: bool) -> None:
        self.auto_switch_enabled = bool(enabled)

    def _emit_change(self) -> None:
        if self._on_change is not None:
            self._on_change(self.snapshot())

    def set_mode(self, mode: str, auto: bool = False, source: str | None = None) -> dict[str, Any]:
        if not isinstance(mode, str) or mode not in VALID_MODES:
            raise ValueError(f"Unknown mode: {mode!r}")
        if auto and not self.auto_switch_enabled:
            return self.snapshot()

        if mode == self.current:
            if not auto and self.auto_active:
                # User manually confirmed/pinned the current mode.
                self.auto_active = False
                self.auto_source = None
                self._emit_change()
            return self.snapshot()

        if not (auto and self.auto_active):
            self.previous = self.current
        self.current = mode
        self.auto_active = bool(auto)
        self.auto_source = (source or mode) if auto else None
        self.dnd_active = bool(self._presets[mode]["dnd"])
        self._emit_change()
        return self.snapshot()

    def restore_previous_mode(self, source: str | None = None) -> dict[str, Any]:
        """Restore the mode active before an automatic (or explicit) switch.

        When ``source`` is provided, restoration only happens if the current mode
        was entered automatically by that same source, avoiding clobbering manual
        user choices or another higher-priority automatic mode.
        """
        if source is not None and (not self.auto_active or self.auto_source != source):
            return self.snapshot()
        target = self.previous if self.previous in VALID_MODES else "coding"
        if target == self.current and not self.auto_active:
            return self.snapshot()
        self.current = target
        self.previous = None
        self.auto_active = False
        self.auto_source = None
        self.dnd_active = bool(self._presets[target]["dnd"])
        self._emit_change()
        return self.snapshot()

    # ------------------------------------------------------------------
    # Auto-switch rules (always evaluated via centralized precedence)
    # ------------------------------------------------------------------
    def on_obs_state(self, live_or_recording: bool) -> dict[str, Any]:
        self._obs_live = bool(live_or_recording)
        return self.evaluate_auto_rules(
            obs_live=self._obs_live,
            meeting_in_sec=self._meeting_in_sec,
            focus_active=self._focus_active,
        )

    def on_meeting_proximity(self, seconds_until_start: float | None) -> dict[str, Any]:
        self._meeting_in_sec = seconds_until_start
        return self.evaluate_auto_rules(
            obs_live=self._obs_live,
            meeting_in_sec=self._meeting_in_sec,
            focus_active=self._focus_active,
        )

    def on_focus_state(self, active: bool) -> dict[str, Any]:
        self._focus_active = bool(active)
        return self.evaluate_auto_rules(
            obs_live=self._obs_live,
            meeting_in_sec=self._meeting_in_sec,
            focus_active=self._focus_active,
        )

    def evaluate_auto_rules(
        self,
        *,
        obs_live: bool = False,
        meeting_in_sec: float | None = None,
        focus_active: bool = False,
    ) -> dict[str, Any]:
        """Evaluate all auto-switch triggers by precedence: OBS > Meeting > Focus."""
        self._obs_live = bool(obs_live)
        self._meeting_in_sec = meeting_in_sec
        self._focus_active = bool(focus_active)
        if self._obs_live:
            return self.set_mode("streaming", auto=True, source="obs")
        if self._meeting_in_sec is not None and 0.0 <= self._meeting_in_sec <= MEETING_LEAD_SECONDS:
            return self.set_mode("meeting", auto=True, source="calendar")
        if self._focus_active:
            return self.set_mode("focus", auto=True, source="focus")
        if self.auto_active:
            return self.restore_previous_mode()
        return self.snapshot()

    async def sync_dnd(self, *, runner=run, which=shutil.which) -> bool:
        """Apply current mode's DND preference to the desktop notification daemon (serialized)."""
        async with self._dnd_lock:
            desired = self.dnd_active
            if self._dnd_handler is not None:
                result = self._dnd_handler(desired)
                if hasattr(result, "__await__"):
                    applied = bool(await result)
                else:
                    applied = bool(result)
                self.dnd_applied = applied
                return applied
            applied = await apply_system_dnd(desired, runner=runner, which=which)
            self.dnd_applied = bool(applied)
            return self.dnd_applied

    def snapshot(self) -> dict[str, Any]:
        preset = copy.deepcopy(self._presets[self.current])
        return {
            "mode": self.current,
            "previous": self.previous,
            "auto": self.auto_active,
            "autoSource": self.auto_source,
            "autoSwitchEnabled": self.auto_switch_enabled,
            "dnd": self.dnd_active,
            "dndApplied": self.dnd_applied,
            "preset": preset,
            "availableModes": list(VALID_MODES),
        }
