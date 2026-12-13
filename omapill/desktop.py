from __future__ import annotations
import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from .common import run, load_json, config

async def system_status():
    status = {"volume": None, "brightness": None, "battery": None}
    try:
        raw = await run("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@", timeout=3)
        status["volume"] = {"percent": round(float(raw.split()[1]) * 100), "muted": "MUTED" in raw}
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError): pass
    for path in Path("/sys/class/backlight").glob("*"):
        try:
            status["brightness"] = round(100 * int((path / "brightness").read_text()) / int((path / "max_brightness").read_text()))
            break
        except (OSError, ValueError, ZeroDivisionError): pass
    batteries = []
    for path in Path("/sys/class/power_supply").glob("*"):
        try:
            if (path / "type").read_text().strip() != "Battery": continue
            battery = {"name": path.name, "percent": int((path / "capacity").read_text()),
                       "status": (path / "status").read_text().strip(), "minutes": None}
            if (path / "energy_now").exists() and (path / "power_now").exists():
                energy, rate = int((path / "energy_now").read_text()), int((path / "power_now").read_text())
                if rate > 0 and battery["status"] == "Discharging": battery["minutes"] = round(60 * energy / rate)
            batteries.append(battery)
        except (OSError, ValueError): pass
    status["batteries"] = batteries
    status["battery"] = batteries[0] if batteries else None
    return status

def usage_records():
    root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "omarchy/agents/usage"
    records = []
    for provider, name in (("claude", "claude"), ("codex", "codex"), ("Antigravity", "agy")):
        path = root / (name + ".json")
        value = load_json(path)
        if isinstance(value, dict):
            records.append({"provider": provider, "record": value, "updated": path.stat().st_mtime})
    return records

def pods_status():
    root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    raw = load_json(root / "librepods/status.json")
    if not isinstance(raw, dict) or raw.get("schema_version") != 1 or not raw.get("connected"):
        return None
    levels = []
    for key, label in (("left", "Left"), ("right", "Right"), ("case", "Case"), ("headset", "Headset")):
        part = raw.get(key, {})
        if part.get("available") and isinstance(part.get("level"), (int, float)):
            levels.append({"name": label, "level": part["level"], "charging": bool(part.get("charging"))})
    return {"name": raw.get("device_name") or raw.get("model_name") or "AirPods", "levels": levels}

def screenshot_dir():
    custom = os.environ.get("OMARCHY_SCREENSHOT_DIR") or config().get("screenshotDirectory")
    return Path(custom).expanduser() if custom else Path.home() / "Pictures"

async def taildrop_targets():
    # Only offer destinations accepted by Taildrop, not every tailnet peer.
    text = await run("tailscale", "file", "cp", "--targets", timeout=10)
    targets = []
    for line in text.splitlines():
        fields = line.split()
        if not fields: continue
        candidate = fields[0]
        import ipaddress
        try: ipaddress.ip_address(candidate)
        except ValueError: continue
        targets.append({"id": candidate, "name": fields[1] if len(fields) > 1 else candidate,
                        "detail": " ".join(fields[2:])})
    return targets

async def activity():
    text = await run("ps", "-eo", "comm,pcpu", "--sort=-pcpu", timeout=3)
    rows = []
    for line in text.splitlines()[1:7]:
        parts = line.rsplit(None, 1)
        if len(parts) == 2: rows.append({"name": parts[0], "cpu": parts[1]})
    return rows

async def agent_windows():
    """Find terminal windows owning agent processes; no inferred approval state."""
    try:
        clients = json.loads(await run('hyprctl', '-j', 'clients', timeout=3))
        process_text = await run('ps', '-eo', 'pid=,ppid=,comm=', timeout=3)
        parents, agents = {}, []
        for line in process_text.splitlines():
            fields = line.strip().split(None, 2)
            if len(fields) != 3: continue
            pid, parent, name = fields
            parents[int(pid)] = int(parent)
            if Path(name).name in ('codex', 'claude'): agents.append((int(pid), Path(name).name))
        windows = {}
        by_pid = {int(c.get('pid', -1)): c for c in clients}
        for pid, provider in agents:
            seen = set()
            while pid > 1 and pid not in seen:
                seen.add(pid)
                if pid in by_pid:
                    client = by_pid[pid]; address = client.get('address', '')
                    if re.fullmatch(r'0x[0-9a-fA-F]+', address):
                        windows[address] = {'id': address, 'provider': provider, 'title': client.get('title') or provider}
                    break
                pid = parents.get(pid, 0)
        return list(windows.values())
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError): return []
