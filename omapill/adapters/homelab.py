from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import ipaddress
import json
import re
import shutil
import ssl
import subprocess
import urllib.request
from typing import Any, Callable
from urllib.parse import parse_qsl, urlparse
from urllib.request import Request

from ..activities import ActivityManager

ENTITY_ID_RE = re.compile(r"^[a-z0-9_]{1,40}\.[a-z0-9_]{1,120}$")
ALLOWED_SERVICE_DOMAINS = frozenset({"light", "scene", "switch"})
MAX_PRINTERS = 5
MIN_POLL_INTERVAL = 5.0
DEFAULT_POLL_INTERVAL = 15.0

PRINTING_STATES = frozenset({
    "printing", "running", "active", "prepare", "preparing", "pause", "paused", "heating",
})
ERROR_STATES = frozenset({
    "error", "failed", "fault", "offline", "jammed", "filament_runout", "issue",
})


_STALE_REQUEST = object()


@dataclass(frozen=True)
class _HaRequestConfig:
    url: str
    token: str
    gen: int


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            try:
                fp.close()
            except Exception:
                pass
        raise ValueError("Home Assistant redirects are not allowed")


def _is_loopback_host(host: str) -> bool:
    low = host.strip().lower().rstrip(".")
    if low == "localhost":
        return True
    try:
        return ipaddress.ip_address(low).is_loopback
    except ValueError:
        return False


def normalized_origin(url: Any) -> str:
    """Return canonical ``scheme://host:effective_port`` origin, or ``""`` if invalid."""
    if not isinstance(url, str) or not url.strip():
        return ""
    cleaned = url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        return ""
    try:
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            return ""
        host = parsed.hostname
        if not host:
            return ""
        port = parsed.port
        if port is not None and not (1 <= port <= 65535):
            return ""
    except ValueError:
        return ""
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    host_fmt = f"[{host.lower()}]" if ":" in host else host.lower()
    return f"{scheme}://{host_fmt}:{eff_port}"


def validate_http_url(
    url: str,
    *,
    has_credentials: bool = False,
) -> str:
    """Validate an ``http://`` or ``https://`` URL with no embedded credentials or query/fragment.

    When ``has_credentials=True``, plain ``http://`` is strictly restricted to loopback hosts
    (``localhost``, ``127.0.0.1``/loopback IPv4, ``::1``). All non-loopback authenticated hosts
    MUST use ``https://``.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Home Assistant URL is required")
    if any(ch in url for ch in ("\r", "\n", "\x00")):
        raise ValueError("Home Assistant URL contains forbidden control characters")
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("Home Assistant URL must use http:// or https://")
    host = parsed.hostname
    if not host:
        raise ValueError("Home Assistant URL must include a hostname")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Home Assistant URL has an invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Home Assistant URL port out of range")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Home Assistant URL must not embed credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Home Assistant URL must not include query or fragment components")
    if has_credentials and scheme == "http" and not _is_loopback_host(host):
        raise ValueError("Authenticated non-loopback Home Assistant URL requires https://")
    return cleaned


def validate_entity_id(entity_id: str, expected_domain: str | None = None) -> str:
    if not isinstance(entity_id, str) or not ENTITY_ID_RE.fullmatch(entity_id.strip()):
        raise ValueError(f"Invalid Home Assistant entity_id: {entity_id!r}")
    cleaned = entity_id.strip()
    if expected_domain is not None and not cleaned.startswith(expected_domain + "."):
        raise ValueError(f"Expected {expected_domain}.* entity_id")
    return cleaned


def lookup_ha_token_from_keyring(
    service: str = "omapill",
    key: str = "ha_token",
    *,
    origin: str = "",
) -> str:
    """Optional secret-tool lookup for Home Assistant Bearer token bound to an origin (never logged)."""
    if not shutil.which("secret-tool"):
        return ""
    scoped_key = f"{key}:{origin}" if origin else key
    try:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", service, "key", scoped_key],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN check
        return None
    return num


def _format_eta(minutes: float | None) -> str:
    if minutes is None or minutes < 0:
        return ""
    total = int(round(minutes))
    if total >= 60:
        hours, mins = divmod(total, 60)
        return f"{hours}h{mins:02d}m" if mins else f"{hours}h"
    return f"{total}m"


def _printer_label(name: str, progress: float | None, eta_min: float | None, state: str, error: bool) -> str:
    if error:
        return f"{name} Error"
    if progress is not None:
        pct = max(0, min(100, int(round(progress))))
        eta_str = _format_eta(eta_min)
        if eta_str:
            return f"{name} {pct}% · {eta_str}"
        return f"{name} {pct}%"
    return f"{name} · {state}"


_ALLOWED_PRINTER_CFG_KEYS = (
    "id",
    "name",
    "state_entity",
    "progress_entity",
    "eta_entity",
    "error_entity",
    "stateEntity",
    "progressEntity",
    "etaEntity",
    "errorEntity",
)


def _sanitize_configured_printers(raw_printers: Any) -> list[dict[str, str]]:
    """Canonical strict-string printer config schema (rejects nested dicts/lists)."""
    if not isinstance(raw_printers, list):
        return []
    out: list[dict[str, str]] = []
    for cfg in raw_printers[:MAX_PRINTERS]:
        if not isinstance(cfg, dict):
            continue
        clean: dict[str, str] = {}
        for k in _ALLOWED_PRINTER_CFG_KEYS:
            v = cfg.get(k)
            if isinstance(v, str):
                text = v.strip()[:160]
                if text:
                    clean[k] = text
        if clean:
            out.append(clean)
    return out


def parse_ha_states(
    states: list[dict[str, Any]],
    *,
    configured_printers: list[dict[str, Any]] | None = None,
    configured_lights: list[str] | None = None,
    health_entities: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse Home Assistant ``/api/states`` JSON into printers, lights, and homelab health."""
    by_id: dict[str, dict[str, Any]] = {}
    for row in states:
        if isinstance(row, dict) and isinstance(row.get("entity_id"), str):
            by_id[row["entity_id"]] = row

    printers: list[dict[str, Any]] = []
    if configured_printers:
        for idx, cfg in enumerate(configured_printers[:MAX_PRINTERS]):
            if not isinstance(cfg, dict):
                continue
            raw_pid = cfg.get("id")
            pid = raw_pid.strip()[:40] if isinstance(raw_pid, str) and raw_pid.strip() else f"printer_{idx + 1}"
            raw_name = cfg.get("name")
            name = raw_name.strip()[:40] if isinstance(raw_name, str) and raw_name.strip() else pid
            state_ent = cfg.get("state_entity") if isinstance(cfg.get("state_entity"), str) else (
                cfg.get("stateEntity") if isinstance(cfg.get("stateEntity"), str) else ""
            )
            prog_ent = cfg.get("progress_entity") if isinstance(cfg.get("progress_entity"), str) else (
                cfg.get("progressEntity") if isinstance(cfg.get("progressEntity"), str) else ""
            )
            eta_ent = cfg.get("eta_entity") if isinstance(cfg.get("eta_entity"), str) else (
                cfg.get("etaEntity") if isinstance(cfg.get("etaEntity"), str) else ""
            )
            err_ent = cfg.get("error_entity") if isinstance(cfg.get("error_entity"), str) else (
                cfg.get("errorEntity") if isinstance(cfg.get("errorEntity"), str) else ""
            )
            state_row = by_id.get(state_ent) or {}
            prog_row = by_id.get(prog_ent) or {}
            eta_row = by_id.get(eta_ent) or {}
            err_row = by_id.get(err_ent) or {}

            raw_state = str(state_row.get("state", "unknown") or "unknown").strip()
            lower_state = raw_state.lower()
            progress = _parse_float(prog_row.get("state"))
            eta_min = _parse_float(eta_row.get("state"))

            err_state = str(err_row.get("state", "") or "").strip().lower()
            has_error = (
                lower_state in ERROR_STATES
                or err_state in ("on", "true", "error", "problem", "detected")
                or (err_state.isdigit() and int(err_state) > 0)
            )
            error_msg = ""
            if has_error:
                attrs = err_row.get("attributes") or {}
                error_msg = str(
                    attrs.get("message")
                    or attrs.get("friendly_name")
                    or (raw_state if lower_state in ERROR_STATES else "Printer error")
                )[:120]

            printing = (lower_state in PRINTING_STATES) and not has_error
            printers.append({
                "id": pid,
                "name": name,
                "state": raw_state,
                "printing": printing,
                "error": has_error,
                "error_message": error_msg,
                "progress": max(0.0, min(100.0, progress)) if progress is not None else None,
                "eta_minutes": int(round(eta_min)) if eta_min is not None and eta_min >= 0 else None,
                "label": _printer_label(name, progress, eta_min, raw_state, has_error),
            })
    else:
        # Auto-discover up to 5 printers by common HA sensor naming conventions
        # (Bambu Lab, OctoPrint, Klipper/Moonraker).
        discovered: dict[str, dict[str, str]] = {}
        suffix_map = (
            ("_print_status", "state"),
            ("_current_stage", "state"),
            ("_printer_state", "state"),
            ("_print_progress", "progress"),
            ("_job_percentage", "progress"),
            ("_remaining_time", "eta"),
            ("_time_remaining", "eta"),
            ("_print_error", "error"),
            ("_hms_errors", "error"),
            ("_filament_runout", "error"),
        )
        for eid in sorted(by_id):
            if not (eid.startswith("sensor.") or eid.startswith("binary_sensor.")):
                continue
            obj_id = eid.split(".", 1)[1]
            for suffix, role in suffix_map:
                if obj_id.endswith(suffix):
                    prefix = obj_id[: -len(suffix)]
                    if prefix:
                        slot = discovered.setdefault(prefix, {})
                        slot.setdefault(role, eid)
                    break

        for prefix in sorted(discovered)[:MAX_PRINTERS]:
            slot = discovered[prefix]
            state_row = by_id.get(slot.get("state", "")) or {}
            prog_row = by_id.get(slot.get("progress", "")) or {}
            eta_row = by_id.get(slot.get("eta", "")) or {}
            err_row = by_id.get(slot.get("error", "")) or {}

            attrs = state_row.get("attributes") or prog_row.get("attributes") or {}
            friendly = str(attrs.get("friendly_name", "") or "")
            name = (
                friendly.replace("Print Status", "")
                .replace("Print Progress", "")
                .replace("Current Stage", "")
                .strip(" -_")
                or prefix.replace("_", " ").upper()
            )[:40]

            raw_state = str(state_row.get("state", "unknown") or "unknown").strip()
            lower_state = raw_state.lower()
            progress = _parse_float(prog_row.get("state"))
            eta_min = _parse_float(eta_row.get("state"))
            err_state = str(err_row.get("state", "") or "").strip().lower()
            has_error = (
                lower_state in ERROR_STATES
                or err_state in ("on", "true", "error", "problem", "detected")
                or (err_state.isdigit() and int(err_state) > 0)
            )
            error_msg = ""
            if has_error:
                eattrs = err_row.get("attributes") or {}
                error_msg = str(eattrs.get("message") or raw_state or "Printer error")[:120]
            printing = (lower_state in PRINTING_STATES) and not has_error
            printers.append({
                "id": prefix,
                "name": name,
                "state": raw_state,
                "printing": printing,
                "error": has_error,
                "error_message": error_msg,
                "progress": max(0.0, min(100.0, progress)) if progress is not None else None,
                "eta_minutes": int(round(eta_min)) if eta_min is not None and eta_min >= 0 else None,
                "label": _printer_label(name, progress, eta_min, raw_state, has_error),
            })

    # Lights & scenes
    lights: list[dict[str, Any]] = []
    if configured_lights:
        light_ids = [eid for eid in configured_lights if eid in by_id]
    else:
        light_ids = [
            eid
            for eid in sorted(by_id)
            if (eid.startswith("light.") or eid.startswith("scene."))
            and any(tag in eid for tag in ("studio", "desk", "office", "bar", "key_light", "stream"))
        ][:12]
    for eid in light_ids:
        row = by_id[eid]
        attrs = row.get("attributes") or {}
        domain = eid.split(".", 1)[0]
        raw_state = str(row.get("state", "") or "")
        lights.append({
            "entity_id": eid,
            "domain": domain,
            "name": str(attrs.get("friendly_name") or eid.split(".", 1)[1].replace("_", " ").title())[:60],
            "state": raw_state,
            "on": raw_state.lower() == "on",
        })

    # Homelab health (Unraid, OPNsense, Tailscale)
    hmap = health_entities or {}

    def _find_health(explicit_key: str, keywords: tuple[str, ...]) -> dict[str, Any]:
        eid = hmap.get(explicit_key)
        row = by_id.get(eid) if eid else None
        if row is None:
            for candidate_id in sorted(by_id):
                low = candidate_id.lower()
                if any(kw in low for kw in keywords):
                    row = by_id[candidate_id]
                    eid = candidate_id
                    break
        if not row:
            return {"entity_id": eid or "", "state": "unknown", "healthy": True}
        st = str(row.get("state", "unknown") or "unknown").strip()
        bad = st.lower() in ("off", "down", "error", "degraded", "unavailable", "disconnected", "stopped")
        return {
            "entity_id": eid or "",
            "state": st,
            "healthy": not bad,
            "name": str((row.get("attributes") or {}).get("friendly_name") or explicit_key),
        }

    unraid = _find_health("unraid", ("unraid_array", "unraid_status", "unraid_health"))
    opnsense = _find_health("opnsense", ("opnsense_wan", "opnsense_gateway", "opnsense_status"))
    tailscale = _find_health("tailscale", ("tailscale_status", "tailscale_connected", "tailscale_state"))
    health = {
        "unraid": unraid,
        "opnsense": opnsense,
        "tailscale": tailscale,
        "healthy": bool(unraid["healthy"] and opnsense["healthy"] and tailscale["healthy"]),
    }

    return {"printers": printers, "lights": lights, "health": health}


class HomelabAdapter:
    """Strictly opt-in Home Assistant REST adapter (printers, studio lights, homelab health).

    Zero idle cost when disabled: sleeps on an ``asyncio.Event`` with zero polls or sockets.
    """

    def __init__(
        self,
        activities: ActivityManager | None = None,
        *,
        on_change: Callable[[dict[str, Any]], Any] | None = None,
        http_fetch: Callable[[str, str, str, dict[str, Any] | None], Any] | None = None,
    ) -> None:
        self.activities = activities
        self._on_change = on_change
        self._http_fetch = http_fetch or self._default_http_request

        self._enabled: bool = False
        self._url: str = ""
        self._origin: str = ""
        self._token: str = ""
        self._token_origin: str = ""
        self._use_keyring: bool = True
        self._token_loaded: bool = False
        self._poll_interval: float = DEFAULT_POLL_INTERVAL
        self._configured_printers: list[dict[str, Any]] = []
        self._configured_lights: list[str] = []
        self._health_entities: dict[str, str] = {}
        self._config_gen: int = 0

        self._enabled_event = asyncio.Event()
        self._wakeup_event = asyncio.Event()
        self.state: dict[str, Any] = self._blank_state()

    def _blank_state(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "connected": False,
            "printers": [],
            "lights": [],
            "health": {
                "unraid": {"entity_id": "", "state": "unknown", "healthy": True},
                "opnsense": {"entity_id": "", "state": "unknown", "healthy": True},
                "tailscale": {"entity_id": "", "state": "unknown", "healthy": True},
                "healthy": True,
            },
            "error": "",
        }

    def configure(self, settings: dict[str, Any]) -> None:
        if not isinstance(settings, dict):
            raise ValueError("Homelab settings must be a dict")
        enabled = bool(settings.get("homelab", settings.get("homelabEnabled", settings.get("enabled", False))))
        raw_url_val = settings.get("haUrl", settings.get("url", ""))
        raw_url = raw_url_val.strip() if isinstance(raw_url_val, str) else ""
        raw_tok_val = settings.get("haToken", settings.get("token", ""))
        token = raw_tok_val.strip() if isinstance(raw_tok_val, str) else ""
        use_keyring = bool(settings.get("haUseKeyring", True))

        new_origin = normalized_origin(raw_url) if raw_url else ""
        explicit_tok_origin = normalized_origin(settings.get("haTokenOrigin"))
        # Bind inline credentials strictly to their origin: if the server origin changed without
        # an explicit token update for the new origin, discard the previous server's token.
        if token:
            if explicit_tok_origin and new_origin and explicit_tok_origin != new_origin:
                token = ""
            elif (
                self._origin
                and new_origin
                and new_origin != self._origin
                and self._token
                and token == self._token
                and explicit_tok_origin != new_origin
            ):
                token = ""

        if enabled or raw_url:
            if raw_url:
                raw_url = validate_http_url(
                    raw_url,
                    has_credentials=bool(token),
                )
            elif enabled:
                raise ValueError("haUrl is required when homelab adapter is enabled")

        raw_interval = settings.get("haPollInterval", settings.get("pollInterval", DEFAULT_POLL_INTERVAL))
        if isinstance(raw_interval, bool) or not isinstance(raw_interval, (int, float)):
            poll_interval = DEFAULT_POLL_INTERVAL
        else:
            poll_interval = max(MIN_POLL_INTERVAL, min(300.0, float(raw_interval)))

        printers = _sanitize_configured_printers(settings.get("haPrinters", settings.get("printers", [])))
        lights = settings.get("haLights", settings.get("lights", []))
        health_map = settings.get("haHealthEntities", settings.get("healthEntities", {}))

        self._config_gen += 1
        self._enabled = enabled
        self._url = raw_url
        self._origin = new_origin
        self._token = token
        self._token_origin = new_origin if token else ""
        self._use_keyring = use_keyring
        self._token_loaded = bool(token)
        self._poll_interval = poll_interval
        self._configured_printers = printers
        self._configured_lights = [x.strip() for x in lights if isinstance(x, str) and x.strip()][:20] if isinstance(lights, list) else []
        self._health_entities = {
            k: v.strip()
            for k, v in health_map.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        } if isinstance(health_map, dict) else {}

        self.state["enabled"] = enabled
        if enabled:
            self._enabled_event.set()
            self._wakeup_event.set()
        else:
            self._enabled_event.clear()
            self._wakeup_event.set()
            self.state = self._blank_state()
            if self.activities is not None:
                self.activities.clear_source("homelab", trusted=True)
        self._notify()

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change(self.snapshot())

    def snapshot(self) -> dict[str, Any]:
        """Return public homelab state (never exposes HA token)."""
        return copy.deepcopy(self.state)

    async def _capture_request_config(self) -> _HaRequestConfig | None:
        """Capture an immutable request snapshot before dispatching any worker.

        Keyring lookup (if enabled and no inline token is set) runs off the event loop
        and is guarded by ``_config_gen``.
        """
        if not self._enabled:
            raise ValueError("Homelab integration is disabled")
        gen = self._config_gen
        url = self._url
        origin = self._origin or normalized_origin(url)
        token = self._token if (self._token and self._token_origin == origin) else ""
        use_keyring = self._use_keyring
        token_loaded = self._token_loaded

        if not token and use_keyring and not token_loaded and origin:
            looked_up = await asyncio.to_thread(lookup_ha_token_from_keyring, origin=origin)
            if not self._enabled or self._config_gen != gen or (self._origin or normalized_origin(self._url)) != origin:
                return None
            if looked_up:
                token = looked_up
                self._token = looked_up
                self._token_origin = origin
                self._token_loaded = True
        validate_http_url(url, has_credentials=bool(token))
        if not self._enabled or self._config_gen != gen:
            return None
        return _HaRequestConfig(url=url, token=token, gen=gen)

    def _http_request_with_config(
        self,
        cfg: _HaRequestConfig,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self._enabled or self._config_gen != cfg.gen:
            return _STALE_REQUEST
        url = cfg.url + path
        validate_http_url(url, has_credentials=bool(cfg.token))
        headers = {
            "Accept": "application/json",
            "User-Agent": "OmaPill/2.0",
        }
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = Request(url, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            _NoRedirects(),
        )
        # Re-check generation immediately before opening the network connection.
        if not self._enabled or self._config_gen != cfg.gen:
            return _STALE_REQUEST
        with opener.open(req, timeout=8) as resp:
            raw = resp.read(4 * 1024 * 1024)
            return json.loads(raw.decode("utf-8")) if raw else {}

    def _run_request_worker(
        self,
        cfg: _HaRequestConfig,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self._enabled or self._config_gen != cfg.gen:
            return _STALE_REQUEST
        if self._http_fetch == self._default_http_request:
            return self._http_request_with_config(cfg, method, path, body)
        return self._http_fetch(method, path, cfg.token, body)

    def _default_http_request(
        self,
        method: str,
        path: str,
        token: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        cfg = _HaRequestConfig(url=self._url, token=token, gen=self._config_gen)
        return self._http_request_with_config(cfg, method, path, body)

    def apply_states(self, states: list[dict[str, Any]]) -> dict[str, Any]:
        """Parse raw HA states, update snapshot, and sync printer Live Activities."""
        parsed = parse_ha_states(
            states,
            configured_printers=self._configured_printers or None,
            configured_lights=self._configured_lights or None,
            health_entities=self._health_entities or None,
        )
        self.state.update(
            connected=True,
            printers=parsed["printers"],
            lights=parsed["lights"],
            health=parsed["health"],
            error="",
        )
        self._sync_activities()
        self._notify()
        return self.snapshot()

    def _sync_activities(self) -> None:
        if self.activities is None:
            return
        active_ids: set[str] = set()
        for printer in self.state.get("printers", []):
            aid = f"homelab.printer.{printer['id']}"
            if printer.get("error"):
                active_ids.add(aid)
                self.activities.set_activity({
                    "id": aid,
                    "source": "homelab",
                    "icon": "warning",
                    "label": printer["label"],
                    "sublabel": printer.get("error_message") or "Printer error",
                    "progress": None,
                    "tint": "red",
                    "priority": 85,
                    "click_op": "homelab.open",
                    "click_args": {"printer": printer["id"]},
                }, trusted=True)
            elif printer.get("printing"):
                active_ids.add(aid)
                pct = printer.get("progress")
                self.activities.set_activity({
                    "id": aid,
                    "source": "homelab",
                    "icon": "print",
                    "label": printer["label"],
                    "sublabel": printer.get("state", "printing"),
                    "progress": (pct / 100.0) if pct is not None else None,
                    "tint": "cyan",
                    "priority": 60,
                    "click_op": "homelab.open",
                    "click_args": {"printer": printer["id"]},
                }, trusted=True)
        # Clear any previously active homelab printer activity no longer printing/errored
        for existing in list(self.activities.snapshot()):
            if existing.get("source") == "homelab" and existing["id"] not in active_ids:
                self.activities.clear_activity(existing["id"], trusted=True)

    async def poll_once(self) -> dict[str, Any]:
        cfg = await self._capture_request_config()
        if cfg is None:
            return self.snapshot()
        states = await asyncio.to_thread(self._run_request_worker, cfg, "GET", "/api/states", None)
        if states is _STALE_REQUEST or not self._enabled or self._config_gen != cfg.gen:
            return self.snapshot()
        if not isinstance(states, list):
            raise ValueError("Unexpected Home Assistant /api/states response")
        return self.apply_states(states)

    async def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._enabled:
            raise ValueError("Homelab integration is disabled")
        if domain not in ALLOWED_SERVICE_DOMAINS:
            raise ValueError(f"Unsupported Home Assistant domain: {domain!r}")
        if not re.fullmatch(r"[a-z0-9_]{1,40}", service):
            raise ValueError(f"Invalid Home Assistant service: {service!r}")
        clean_entity = validate_entity_id(entity_id, expected_domain=domain)
        payload = {"entity_id": clean_entity}
        if isinstance(extra, dict):
            for k, v in extra.items():
                if isinstance(k, str) and k != "entity_id":
                    payload[k] = v
        cfg = await self._capture_request_config()
        if cfg is None:
            raise ValueError("Homelab configuration changed during request")
        path = f"/api/services/{domain}/{service}"
        res = await asyncio.to_thread(self._run_request_worker, cfg, "POST", path, payload)
        if res is _STALE_REQUEST or not self._enabled or self._config_gen != cfg.gen:
            raise ValueError("Homelab configuration changed during request")
        return {"status": "ok", "domain": domain, "service": service, "entity_id": clean_entity}

    async def toggle_light(self, entity_id: str) -> dict[str, Any]:
        return await self.call_service("light", "toggle", entity_id)

    async def activate_scene(self, entity_id: str) -> dict[str, Any]:
        return await self.call_service("scene", "turn_on", entity_id)

    async def run_forever(self) -> None:
        """Main background loop: sleeps completely on ``_enabled_event`` when disabled."""
        while True:
            if not self._enabled:
                await self._enabled_event.wait()
                continue
            self._wakeup_event.clear()
            gen = self._config_gen
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Never leak HA token in errors; ignore stale failures if reconfigured/disabled.
                if self._enabled and self._config_gen == gen:
                    self.state["connected"] = False
                    self.state["error"] = type(exc).__name__
                    self._notify()
            if not self._enabled:
                continue
            try:
                await asyncio.wait_for(self._wakeup_event.wait(), timeout=self._poll_interval)
            except asyncio.TimeoutError:
                pass
