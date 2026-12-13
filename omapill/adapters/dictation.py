from __future__ import annotations

import array
import asyncio
import copy
import json
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from ..activities import ActivityManager

VALID_DICTATION_STATES = ("idle", "listening", "transcribing", "done")
BAR_COUNT = 5
PCM_RATE = 16000
PCM_CHANNELS = 1
# 50 ms of 16kHz 16-bit mono PCM = 800 samples = 1600 bytes (~20 fps waveform)
PCM_CHUNK_BYTES = 1600


def compute_rms_bars(
    pcm_s16le: bytes,
    bar_count: int = BAR_COUNT,
    *,
    noise_floor: float = 0.012,
    ceiling: float = 0.35,
    previous: list[float] | None = None,
    smoothing: float = 0.35,
) -> list[float]:
    """Compute ``bar_count`` normalized ``[0.0..1.0]`` RMS bars from 16-bit signed LE PCM.

    Pure Python stdlib (uses ``array('h')`` so it works across Python 3.10..3.14+
    without the removed ``audioop`` module).
    """
    if bar_count <= 0:
        raise ValueError("bar_count must be positive")
    usable_len = len(pcm_s16le) - (len(pcm_s16le) % 2)
    if usable_len == 0:
        return [0.0] * bar_count

    samples = array.array("h")
    samples.frombytes(pcm_s16le[:usable_len])
    if sys.byteorder == "big":
        samples.byteswap()

    total = len(samples)
    if total == 0:
        return [0.0] * bar_count

    span = max(ceiling - noise_floor, 1e-6)
    bars: list[float] = []
    for idx in range(bar_count):
        start = (idx * total) // bar_count
        end = ((idx + 1) * total) // bar_count
        if end <= start:
            end = min(total, start + 1)
        window = samples[start:end]
        mean_sq = sum(s * s for s in window) / len(window)
        rms = math.sqrt(mean_sq) / 32768.0
        # Slight perceptual log/gamma lift so conversational speech fills bars cleanly.
        linear = max(0.0, min(1.0, (rms - noise_floor) / span))
        level = round(math.sqrt(linear), 3) if linear > 0.0 else 0.0
        if previous is not None and idx < len(previous):
            prev = max(0.0, min(1.0, float(previous[idx])))
            alpha = max(0.0, min(0.95, float(smoothing)))
            level = round(prev * alpha + level * (1.0 - alpha), 3)
        bars.append(max(0.0, min(1.0, level)))
    return bars


def default_state_paths() -> list[Path]:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return [
        runtime / "superwhisper" / "state.json",
        runtime / "voxtype" / "state.json",
    ]


def build_audio_capture_cmd(which: Callable[[str], str | None] = shutil.which) -> list[str] | None:
    """Return a safe list-args capture command for PipeWire/PulseAudio, or None."""
    if which("pw-record"):
        return [
            "pw-record",
            "--format", "s16",
            "--rate", str(PCM_RATE),
            "--channels", str(PCM_CHANNELS),
            "-",
        ]
    if which("parec"):
        return [
            "parec",
            "--format=s16le",
            f"--rate={PCM_RATE}",
            f"--channels={PCM_CHANNELS}",
        ]
    return None


class DictationAdapter:
    """Opt-in Superwhisper / Voxtype state watcher + on-demand PipeWire RMS bars.

    Zero idle cost when disabled: sleeps on ``_enabled_event`` with 0 polls and
    0 subprocesses. Even when enabled, ``pw-record``/``parec`` ONLY runs while
    ``state == "listening"``.
    """

    def __init__(
        self,
        activities: ActivityManager | None = None,
        *,
        on_change: Callable[[dict[str, Any]], Any] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self.activities = activities
        self._on_change = on_change
        self._which = which

        self._enabled: bool = False
        self._audio_meter: bool = True
        self._state_paths: list[Path] = default_state_paths()
        self._poll_interval: float = 0.5

        self._enabled_event = asyncio.Event()
        self._meter_lock = asyncio.Lock()
        self._meter_proc: asyncio.subprocess.Process | None = None
        self._audio_task: asyncio.Task[None] | None = None
        self._reap_task: asyncio.Task[None] | None = None
        self._reap_timeout: float = 2.0

        self.state: dict[str, Any] = self._blank_state()

    @property
    def _audio_proc(self) -> asyncio.subprocess.Process | None:
        return self._meter_proc

    @_audio_proc.setter
    def _audio_proc(self, proc: asyncio.subprocess.Process | None) -> None:
        self._meter_proc = proc

    def _should_run_meter(self) -> bool:
        return bool(self._enabled and self._audio_meter and self.state["state"] == "listening")

    def _blank_state(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "state": "idle",
            "bars": [0.0] * BAR_COUNT,
            "snippet": "",
            "backend": "",
            "recording": False,
        }

    def configure(self, settings: dict[str, Any]) -> None:
        if not isinstance(settings, dict):
            raise ValueError("Dictation settings must be a dict")
        enabled = bool(settings.get("dictation", settings.get("dictationEnabled", settings.get("enabled", False))))
        self._audio_meter = bool(settings.get("dictationAudioMeter", settings.get("audioMeter", True)))
        custom_path = settings.get("dictationStateFile", settings.get("stateFile"))
        if isinstance(custom_path, str) and custom_path.strip():
            self._state_paths = [Path(custom_path.strip()).expanduser()]
        else:
            self._state_paths = default_state_paths()

        self._enabled = enabled
        self.state["enabled"] = enabled
        if enabled:
            self._enabled_event.set()
            if not self._audio_meter:
                self._stop_audio_meter_nowait()
                self.state["bars"] = [0.0] * BAR_COUNT
            elif self.state["state"] == "listening":
                self._ensure_audio_meter()
        else:
            self._enabled_event.clear()
            self._stop_audio_meter_nowait()
            self.state = self._blank_state()
            if self.activities is not None:
                self.activities.clear_source("dictation", trusted=True)
        self._notify()

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change(self.snapshot())

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self.state)

    def update_state(
        self,
        state: str,
        *,
        snippet: str | None = None,
        backend: str | None = None,
    ) -> dict[str, Any]:
        """Update dictation state (callable from RPC push or state-file watcher)."""
        if not isinstance(state, str) or state.strip().lower() not in VALID_DICTATION_STATES:
            raise ValueError(f"Unsupported dictation state: {state!r}")
        normalized = state.strip().lower()
        prev_state = self.state["state"]
        self.state["state"] = normalized
        self.state["recording"] = normalized == "listening"
        if snippet is not None:
            self.state["snippet"] = str(snippet).strip()[:200]
        if backend is not None:
            self.state["backend"] = str(backend).strip()[:40]
        if normalized != "listening":
            self.state["bars"] = [0.0] * BAR_COUNT
            self._stop_audio_meter_nowait()
        elif self._enabled and self._audio_meter and prev_state != "listening":
            self._ensure_audio_meter()

        self._sync_activity()
        self._notify()
        return self.snapshot()

    def feed_pcm_chunk(self, pcm_s16le: bytes) -> list[float]:
        """Feed raw 16-bit LE PCM bytes to update the 5 live waveform bars."""
        bars = compute_rms_bars(pcm_s16le, previous=self.state.get("bars"))
        self.state["bars"] = bars
        self._notify()
        return list(bars)

    def _sync_activity(self) -> None:
        if self.activities is None:
            return
        st = self.state["state"]
        if st == "listening":
            self.activities.set_activity({
                "id": "dictation.live",
                "source": "dictation",
                "icon": "mic",
                "label": "Listening",
                "sublabel": self.state.get("backend") or "Dictation",
                "progress": None,
                "tint": "red",
                "priority": 88,
                "click_op": "dictation.toggle",
                "click_args": {},
            }, trusted=True)
        elif st == "transcribing":
            self.activities.set_activity({
                "id": "dictation.live",
                "source": "dictation",
                "icon": "graphic_eq",
                "label": "Transcribing",
                "sublabel": self.state.get("backend") or "Dictation",
                "progress": None,
                "tint": "amber",
                "priority": 86,
                "click_op": None,
                "click_args": None,
            }, trusted=True)
        elif st == "done":
            self.activities.set_activity({
                "id": "dictation.live",
                "source": "dictation",
                "icon": "check_circle",
                "label": "Dictated",
                "sublabel": self.state.get("snippet", "")[:120],
                "progress": None,
                "tint": "green",
                "priority": 70,
                "ttl_sec": 4.0,
                "click_op": None,
                "click_args": None,
            }, trusted=True)
        else:
            self.activities.clear_source("dictation", trusted=True)

    def read_state_file(self) -> dict[str, Any] | None:
        """Read the first existing Superwhisper / Voxtype state JSON file."""
        for path in self._state_paths:
            try:
                if not path.is_file():
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                continue
        return None

    @staticmethod
    async def _reap_proc(
        proc: asyncio.subprocess.Process,
        timeout: float = 2.0,
        *,
        already_terminated: bool = False,
    ) -> None:
        if not already_terminated and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                return
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    return
            try:
                await proc.wait()
            except Exception:
                pass
        except Exception:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    return
            try:
                await proc.wait()
            except Exception:
                pass

    async def _teardown_proc_locked(
        self,
        proc: asyncio.subprocess.Process | None = None,
        *,
        already_terminated: bool = False,
    ) -> None:
        """Terminate, kill if needed, and reap the active meter subprocess under ``_meter_lock``."""
        async with self._meter_lock:
            target = proc if proc is not None else self._meter_proc
            if target is None:
                return
            await self._reap_proc(target, timeout=self._reap_timeout, already_terminated=already_terminated)
            if self._meter_proc is target:
                self._meter_proc = None

    def _schedule_reap(
        self,
        proc: asyncio.subprocess.Process | None = None,
        *,
        already_terminated: bool = False,
    ) -> asyncio.Task[None] | None:
        """Schedule a standalone, non-cancelled reaper task for the active meter subprocess."""
        target = proc if proc is not None else self._meter_proc
        if target is None:
            return self._reap_task if (self._reap_task is not None and not self._reap_task.done()) else None
        if self._reap_task is not None and not self._reap_task.done():
            return self._reap_task
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(self._teardown_proc_locked(target, already_terminated=already_terminated))
        self._reap_task = task
        return task

    def _ensure_audio_meter(self) -> None:
        if not self._should_run_meter():
            return
        if self._audio_task is not None and not self._audio_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._audio_task = loop.create_task(self._audio_meter_loop())

    def _stop_audio_meter_nowait(self) -> None:
        proc = self._meter_proc
        task = self._audio_task
        self._audio_task = None
        if task is not None and not task.done():
            task.cancel()
        if proc is not None:
            terminated = False
            if proc.returncode is None and (self._reap_task is None or self._reap_task.done()):
                try:
                    proc.terminate()
                    terminated = True
                except ProcessLookupError:
                    pass
            # Schedule a standalone shielded reaper under _meter_lock so rapid
            # off/on/off/on toggles can NEVER cancel reaping or spawn a second process.
            self._schedule_reap(proc, already_terminated=terminated)

    async def stop_audio_meter(self) -> None:
        task = self._audio_task
        self._audio_task = None
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        reap = self._reap_task
        if reap is not None and not reap.done():
            await asyncio.shield(reap)
        if self._meter_proc is not None:
            reap2 = self._schedule_reap(self._meter_proc)
            if reap2 is not None:
                await asyncio.shield(reap2)
            else:
                await self._teardown_proc_locked()
        if self._reap_task is not None and self._reap_task.done():
            self._reap_task = None

    async def _audio_meter_loop(self) -> None:
        my_task = asyncio.current_task()
        proc: asyncio.subprocess.Process | None = None
        try:
            # Wait for any in-flight shielded reaper to finish before trying to spawn a new process.
            while self._reap_task is not None and not self._reap_task.done():
                await asyncio.shield(self._reap_task)
            async with self._meter_lock:
                # Re-check under the lock so no second process can ever be spawned while one is alive.
                if self._meter_proc is not None:
                    await self._reap_proc(self._meter_proc, timeout=self._reap_timeout)
                    self._meter_proc = None
                if not self._should_run_meter() or self._audio_task is not my_task:
                    return
                cmd = build_audio_capture_cmd(self._which)
                if not cmd:
                    return
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                self._meter_proc = proc

            assert proc.stdout is not None
            while self._should_run_meter() and self._audio_task is my_task:
                chunk = await proc.stdout.readexactly(PCM_CHUNK_BYTES)
                self.feed_pcm_chunk(chunk)
        except (asyncio.IncompleteReadError, asyncio.CancelledError):
            pass
        finally:
            if self._audio_task is my_task:
                self._audio_task = None
            if proc is not None and self._meter_proc is proc:
                reap = self._schedule_reap(proc)
                if reap is not None:
                    try:
                        await asyncio.shield(reap)
                    except asyncio.CancelledError:
                        # Standalone reap task continues to completion under _meter_lock.
                        pass
            if not self._should_run_meter():
                self.state["bars"] = [0.0] * BAR_COUNT

    async def run_forever(self) -> None:
        """Watch dictation state files ONLY when enabled; sleeps on ``_enabled_event`` otherwise."""
        last_signature: tuple[str, str, str] | None = None
        while True:
            if not self._enabled:
                last_signature = None
                await self._enabled_event.wait()
                continue
            try:
                raw = self.read_state_file()
                if isinstance(raw, dict):
                    st = str(raw.get("state", "idle") or "idle").strip().lower()
                    if st in VALID_DICTATION_STATES:
                        snippet = str(raw.get("snippet", raw.get("text", "")) or "").strip()[:200]
                        backend = str(raw.get("backend", raw.get("provider", "")) or "").strip()[:40]
                        sig = (st, snippet, backend)
                        if sig != last_signature:
                            last_signature = sig
                            self.update_state(st, snippet=snippet, backend=backend)
                    elif self.state["state"] == "listening":
                        # Fail closed on unrecognized state while mic capture is active.
                        last_signature = None
                        self.update_state("idle")
                elif self.state["state"] == "listening":
                    # Fail closed immediately if state file vanishes or becomes unreadable.
                    last_signature = None
                    self.update_state("idle")
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                await self.stop_audio_meter()
                raise
            except Exception:
                if self.state["state"] == "listening":
                    last_signature = None
                    self.update_state("idle")
                await asyncio.sleep(1.0)
