from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import shutil
import subprocess
import time
import uuid
from typing import Any, Callable

from ..activities import ActivityManager, ModeManager
from .ws_client import AsyncWebSocketClient, PONG_SENTINEL, validate_ws_url

DEFAULT_OBS_URL = "ws://127.0.0.1:4455"
# EventSubscriptions bitmask: General(1) | Scenes(4) | Inputs(8) | Outputs(64)
DEFAULT_EVENT_SUBSCRIPTIONS = 1 | 4 | 8 | 64
STABLE_CONNECTION_SECONDS = 10.0


def lookup_obs_password_from_keyring(service: str = "omapill", key: str = "obs_password") -> str:
    """Optional secret-tool lookup for OBS WebSocket password (never logged)."""
    if not shutil.which("secret-tool"):
        return ""
    try:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", service, "key", key],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def compute_obs_auth(password: str, salt: str, challenge: str) -> str:
    """Compute obs-websocket v5 SHA-256 authentication response string."""
    secret = base64.b64encode(
        hashlib.sha256((password + salt).encode("utf-8")).digest()
    ).decode("ascii")
    return base64.b64encode(
        hashlib.sha256((secret + challenge).encode("utf-8")).digest()
    ).decode("ascii")


def build_identify_message(
    hello_data: dict[str, Any],
    password: str = "",
    *,
    event_subscriptions: int = DEFAULT_EVENT_SUBSCRIPTIONS,
) -> dict[str, Any]:
    """Build obs-websocket v5 Op 1 (Identify) message from Op 0 (Hello) payload."""
    payload: dict[str, Any] = {
        "rpcVersion": int(hello_data.get("rpcVersion", 1) or 1),
        "eventSubscriptions": int(event_subscriptions),
    }
    auth_info = hello_data.get("authentication")
    if isinstance(auth_info, dict) and auth_info.get("challenge") and auth_info.get("salt"):
        if not password:
            raise ValueError("OBS WebSocket requires a password")
        payload["authentication"] = compute_obs_auth(
            password, str(auth_info["salt"]), str(auth_info["challenge"])
        )
    return {"op": 1, "d": payload}


def _format_timecode(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    # OBS often returns "HH:MM:SS.mmm"; trim sub-second noise for compact pill.
    text = raw.strip()
    if "." in text:
        text = text.split(".", 1)[0]
    return text[:16]


class ObsAdapter:
    """Strictly opt-in obs-websocket v5 adapter (pure stdlib asyncio).

    Zero idle cost when disabled: ``run_forever()`` sleeps on ``asyncio.Event``.
    """

    def __init__(
        self,
        activities: ActivityManager | None = None,
        modes: ModeManager | None = None,
        *,
        on_change: Callable[[dict[str, Any]], Any] | None = None,
        ws_factory: Callable[..., AsyncWebSocketClient] = AsyncWebSocketClient,
    ) -> None:
        self.activities = activities
        self.modes = modes
        self._on_change = on_change
        self._ws_factory = ws_factory

        self._enabled: bool = False
        self._url: str = DEFAULT_OBS_URL
        self._password: str = ""
        self._use_keyring: bool = False
        self._password_loaded: bool = False
        self._auto_mode: bool = True
        self._mic_input: str = ""
        self._heartbeat_interval: float = 30.0
        self._pong_timeout: float = 10.0
        self._config_gen: int = 0

        self._enabled_event = asyncio.Event()
        self._ws: AsyncWebSocketClient | None = None
        self._conn_task: asyncio.Task[float] | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

        self.state: dict[str, Any] = self._blank_state()

    def _blank_state(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "connected": False,
            "streaming": False,
            "recording": False,
            "timecode": "",
            "currentScene": "",
            "scenes": [],
            "micMuted": False,
            "error": "",
        }

    def configure(self, settings: dict[str, Any]) -> None:
        """Apply settings; immediately wakes or puts the adapter to sleep."""
        if not isinstance(settings, dict):
            raise ValueError("OBS settings must be a dict")
        enabled = bool(settings.get("obs", settings.get("obsEnabled", settings.get("enabled", False))))
        raw_url = str(settings.get("obsUrl", settings.get("url", DEFAULT_OBS_URL)) or DEFAULT_OBS_URL).strip()
        validate_ws_url(raw_url)

        password = str(settings.get("obsPassword", settings.get("password", "")) or "")
        use_keyring = bool(settings.get("obsUseKeyring", False))
        auto_mode = bool(settings.get("obsAutoMode", settings.get("autoMode", True)))
        mic_input = str(settings.get("obsMicInput", settings.get("micInput", "")) or "").strip()

        url_or_auth_changed = (
            (raw_url != self._url)
            or (password != self._password)
            or (use_keyring != self._use_keyring)
        )
        self._config_gen += 1
        self._url = raw_url
        self._password = password
        self._use_keyring = use_keyring
        self._password_loaded = bool(password)
        self._auto_mode = auto_mode
        self._mic_input = mic_input
        self._enabled = enabled
        self.state["enabled"] = enabled

        if enabled:
            self._enabled_event.set()
            if url_or_auth_changed:
                if self._conn_task is not None and not self._conn_task.done():
                    self._conn_task.cancel()
                if self._ws is not None and not self._ws.closed:
                    try:
                        asyncio.get_running_loop().create_task(self._ws.close())
                    except RuntimeError:
                        pass
        else:
            self._enabled_event.clear()
            if self._conn_task is not None and not self._conn_task.done():
                self._conn_task.cancel()
            self._reset_disconnected(clear_error=True)
            if self._ws is not None and not self._ws.closed:
                try:
                    asyncio.get_running_loop().create_task(self._ws.close())
                except RuntimeError:
                    pass
        self._notify()

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change(self.snapshot())

    def snapshot(self) -> dict[str, Any]:
        """Return public OBS state (never includes password/tokens)."""
        return copy.deepcopy(self.state)

    def _reset_disconnected(self, *, clear_error: bool = False) -> None:
        err = "" if clear_error else self.state.get("error", "")
        self.state = self._blank_state()
        self.state["error"] = err
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("OBS disconnected"))
        self._pending.clear()
        self._sync_live_activity()

    def _sync_live_activity(self) -> None:
        streaming = bool(self.state.get("streaming"))
        recording = bool(self.state.get("recording"))
        live = streaming or recording
        tc = self.state.get("timecode", "")
        scene = self.state.get("currentScene", "")
        mic_muted = bool(self.state.get("micMuted"))

        if self.activities is not None:
            if live:
                if streaming and recording:
                    label = f"LIVE · REC {tc}".strip()
                elif streaming:
                    label = f"LIVE {tc}".strip()
                else:
                    label = f"REC {tc}".strip()
                sublabel = "MIC MUTED" if mic_muted else scene
                self.activities.set_activity({
                    "id": "obs.live",
                    "source": "obs",
                    "icon": "radio_button_checked",
                    "label": label,
                    "sublabel": sublabel,
                    "progress": None,
                    "tint": "red",
                    "priority": 90,
                    "click_op": "obs.toggle_record" if (recording and not streaming) else "obs.toggle_stream",
                    "click_args": {},
                }, trusted=True)
                if mic_muted:
                    self.activities.set_activity({
                        "id": "obs.mic_muted",
                        "source": "obs",
                        "icon": "mic_off",
                        "label": "OBS Mic Muted",
                        "sublabel": scene or "Click to unmute",
                        "progress": None,
                        "tint": "amber",
                        "priority": 95,
                        "click_op": "obs.toggle_mic_mute",
                        "click_args": {"input": self._mic_input} if self._mic_input else {},
                    }, trusted=True)
                else:
                    self.activities.clear_activity("obs.mic_muted", trusted=True)
            else:
                self.activities.clear_source("obs", trusted=True)

        if self.modes is not None and self._auto_mode:
            self.modes.on_obs_state(live)

    def handle_message(self, message: dict[str, Any]) -> None:
        """Process a decoded obs-websocket v5 JSON message (Op 5 Event or Op 7 Response)."""
        if not isinstance(message, dict):
            return
        op = message.get("op")
        data = message.get("d")
        if not isinstance(data, dict):
            return

        if op == 5:
            self._handle_event(str(data.get("eventType", "")), data.get("eventData") or {})
        elif op == 7:
            req_id = str(data.get("requestId", ""))
            req_type = str(data.get("requestType", ""))
            resp_data = data.get("responseData") or {}
            status = data.get("requestStatus") or {}
            ok = bool(status.get("result", False))

            if ok:
                self._apply_response_data(req_type, resp_data)

            fut = self._pending.pop(req_id, None)
            if fut is not None and not fut.done():
                if ok:
                    fut.set_result(resp_data)
                else:
                    comment = str(status.get("comment") or f"OBS request {req_type} failed")
                    fut.set_exception(RuntimeError(comment[:200]))

    def _apply_response_data(self, req_type: str, resp: dict[str, Any]) -> None:
        changed = False
        if req_type == "GetStreamStatus":
            self.state["streaming"] = bool(resp.get("outputActive", False))
            if resp.get("outputTimecode"):
                self.state["timecode"] = _format_timecode(resp["outputTimecode"])
            changed = True
        elif req_type == "GetRecordStatus":
            self.state["recording"] = bool(resp.get("outputActive", False))
            if resp.get("outputTimecode"):
                self.state["timecode"] = _format_timecode(resp["outputTimecode"])
            changed = True
        elif req_type == "GetSceneList":
            self.state["currentScene"] = str(resp.get("currentProgramSceneName", "") or "")
            raw_scenes = resp.get("scenes") or []
            names = [
                str(item["sceneName"])
                for item in raw_scenes
                if isinstance(item, dict) and item.get("sceneName")
            ]
            # OBS returns scenes bottom-to-top; preserve order or reverse cleanly
            self.state["scenes"] = names
            changed = True
        elif req_type == "GetInputMute":
            self.state["micMuted"] = bool(resp.get("inputMuted", False))
            changed = True
        elif req_type == "ToggleInputMute" and "inputMuted" in resp:
            self.state["micMuted"] = bool(resp["inputMuted"])
            changed = True

        if changed:
            self._sync_live_activity()
            self._notify()

    def _handle_event(self, event_type: str, event_data: dict[str, Any]) -> None:
        if not isinstance(event_data, dict):
            return
        changed = False
        if event_type == "StreamStateChanged":
            self.state["streaming"] = bool(event_data.get("outputActive", False))
            if not self.state["streaming"] and not self.state["recording"]:
                self.state["timecode"] = ""
            changed = True
        elif event_type == "RecordStateChanged":
            self.state["recording"] = bool(event_data.get("outputActive", False))
            if event_data.get("outputTimecode"):
                self.state["timecode"] = _format_timecode(event_data["outputTimecode"])
            if not self.state["recording"] and not self.state["streaming"]:
                self.state["timecode"] = ""
            changed = True
        elif event_type == "CurrentProgramSceneChanged":
            self.state["currentScene"] = str(event_data.get("sceneName", "") or "")
            changed = True
        elif event_type == "SceneListChanged":
            raw_scenes = event_data.get("scenes") or []
            self.state["scenes"] = [
                str(item["sceneName"])
                for item in raw_scenes
                if isinstance(item, dict) and item.get("sceneName")
            ]
            changed = True
        elif event_type == "InputMuteStateChanged":
            name = str(event_data.get("inputName", "") or "")
            if not self._mic_input or name == self._mic_input or "mic" in name.lower():
                self.state["micMuted"] = bool(event_data.get("inputMuted", False))
                changed = True

        if changed:
            self._sync_live_activity()
            self._notify()

    async def send_request(
        self,
        request_type: str,
        request_data: dict[str, Any] | None = None,
        *,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        if not self._enabled:
            raise ValueError("OBS integration is disabled")
        if self._ws is None or self._ws.closed:
            raise ConnectionError("OBS is not connected")
        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        body: dict[str, Any] = {
            "op": 6,
            "d": {
                "requestType": request_type,
                "requestId": req_id,
            },
        }
        if request_data:
            body["d"]["requestData"] = request_data
        try:
            await self._ws.send_json(body)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    # ------------------------------------------------------------------
    # 1-Click Actions
    # ------------------------------------------------------------------
    async def toggle_record(self) -> dict[str, Any]:
        return await self.send_request("ToggleRecord")

    async def toggle_stream(self) -> dict[str, Any]:
        return await self.send_request("ToggleStream")

    async def set_scene(self, scene_name: str) -> dict[str, Any]:
        if not isinstance(scene_name, str) or not scene_name.strip():
            raise ValueError("scene_name must be a non-empty string")
        clean = scene_name.strip()[:128]
        return await self.send_request("SetCurrentProgramScene", {"sceneName": clean})

    async def toggle_mic_mute(self, input_name: str | None = None) -> dict[str, Any]:
        target = (input_name or self._mic_input or "Mic/Aux").strip()[:128]
        if not target:
            raise ValueError("OBS mic input name is required")
        return await self.send_request("ToggleInputMute", {"inputName": target})

    # ------------------------------------------------------------------
    # Event-Driven Connection Loop (0 idle cost when disabled)
    # ------------------------------------------------------------------
    async def _resolve_password(self, gen: int) -> str | None:
        """Resolve OBS password off the event loop when keyring lookup is enabled."""
        if not self._enabled or self._config_gen != gen:
            return None
        password = self._password
        if not password and self._use_keyring and not self._password_loaded:
            looked = await asyncio.to_thread(lookup_obs_password_from_keyring)
            if not self._enabled or self._config_gen != gen:
                return None
            if looked:
                self._password = looked
                self._password_loaded = True
                password = looked
        return password

    async def _connect_and_listen(self, gen: int | None = None) -> float:
        expected_gen = self._config_gen if gen is None else gen
        if not self._enabled or self._config_gen != expected_gen:
            return 0.0
        url = self._url
        mic_input = self._mic_input
        password = await self._resolve_password(expected_gen)
        if password is None or not self._enabled or self._config_gen != expected_gen:
            return 0.0

        ws = self._ws_factory(url, timeout=10.0)
        self._ws = ws
        connected_at: float | None = None
        try:
            await ws.connect()
            if not self._enabled or self._config_gen != expected_gen:
                return 0.0
            hello = await ws.recv_json(timeout=10.0)
            if not self._enabled or self._config_gen != expected_gen:
                return 0.0
            if not isinstance(hello, dict) or hello.get("op") != 0:
                raise RuntimeError("OBS did not send Hello frame")
            identify = build_identify_message(hello.get("d") or {}, password)
            await ws.send_json(identify)
            if not self._enabled or self._config_gen != expected_gen:
                return 0.0
            identified = await ws.recv_json(timeout=10.0)
            if not self._enabled or self._config_gen != expected_gen:
                return 0.0
            if not isinstance(identified, dict) or identified.get("op") != 2:
                raise RuntimeError("OBS authentication or identification failed")

            connected_at = time.monotonic()
            self.state["connected"] = True
            self.state["error"] = ""
            self._notify()

            # Fire initial state requests (non-blocking; responses arrive on receive loop).
            for req_type, req_data in (
                ("GetStreamStatus", None),
                ("GetRecordStatus", None),
                ("GetSceneList", None),
                *(
                    (("GetInputMute", {"inputName": mic_input}),)
                    if mic_input
                    else ()
                ),
            ):
                if not self._enabled or self._config_gen != expected_gen or ws.closed:
                    return (time.monotonic() - connected_at) if connected_at is not None else 0.0
                req_id = uuid.uuid4().hex
                payload: dict[str, Any] = {"op": 6, "d": {"requestType": req_type, "requestId": req_id}}
                if req_data:
                    payload["d"]["requestData"] = req_data
                await ws.send_json(payload)

            while self._enabled and self._config_gen == expected_gen and not ws.closed:
                try:
                    msg = await ws.recv_json(timeout=self._heartbeat_interval)
                except asyncio.TimeoutError:
                    # Quiet connection: probe liveness with a WebSocket Ping instead of disconnecting.
                    if not self._enabled or self._config_gen != expected_gen or ws.closed:
                        break
                    await ws.send_ping(b"omapill")
                    if not self._enabled or self._config_gen != expected_gen or ws.closed:
                        break
                    reply = await ws.recv_json(timeout=self._pong_timeout, return_on_pong=True)
                    if not self._enabled or self._config_gen != expected_gen:
                        break
                    if reply is PONG_SENTINEL:
                        continue
                    if reply is None:
                        break
                    self.handle_message(reply)
                    continue
                if not self._enabled or self._config_gen != expected_gen:
                    break
                if msg is None:
                    break
                self.handle_message(msg)
            return (time.monotonic() - connected_at) if connected_at is not None else 0.0
        finally:
            await ws.close()
            if self._ws is ws:
                self._ws = None
                if self._config_gen == expected_gen or not self._enabled:
                    self._reset_disconnected()
                    self._notify()

    async def run_forever(self) -> None:
        """Main background task: sleeps completely on ``_enabled_event`` when disabled."""
        backoff = 1.0
        while True:
            if not self._enabled:
                backoff = 1.0
                await self._enabled_event.wait()
                continue
            gen = self._config_gen
            conn_task = asyncio.create_task(self._connect_and_listen())
            self._conn_task = conn_task
            try:
                uptime = await conn_task
                if uptime >= STABLE_CONNECTION_SECONDS:
                    backoff = 1.0
                elif self._enabled and self._config_gen == gen:
                    # Premature clean EOF: apply capped exponential backoff instead of tight-loop reconnecting.
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 2.0)
            except asyncio.CancelledError:
                if not conn_task.done():
                    conn_task.cancel()
                    try:
                        await conn_task
                    except asyncio.CancelledError:
                        pass
                # Distinguish reconfiguration cancellation from outer task cancellation.
                cur = asyncio.current_task()
                if self._config_gen != gen and not (cur is not None and cur.cancelling()):
                    backoff = 1.0
                    continue
                if self._ws is not None:
                    await self._ws.close()
                raise
            except Exception as exc:
                # Never include OBS password in error messages.
                if self._enabled and self._config_gen == gen:
                    self.state["connected"] = False
                    self.state["error"] = type(exc).__name__
                    self._notify()
                if not self._enabled or self._config_gen != gen:
                    continue
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)
            finally:
                if self._conn_task is conn_task:
                    self._conn_task = None
