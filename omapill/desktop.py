from __future__ import annotations
import asyncio
import ipaddress
import json
import os
import re
import time
from pathlib import Path
from .common import run, load_json, config

AGENT_ALIASES = {
    "claude": "claude",
    "claude-code": "claude",
    "codex": "codex",
    "agy": "agy",
    "antigravity": "antigravity",
    "antigravity-cli": "antigravity",
    "juno": "juno",
    "izzy": "izzy",
}

_WRAPPER_BINARIES = frozenset({
    "node", "nodejs", "bun", "deno", "python", "python3", "uv", "npx", "tsx", "env",
})
_WRAPPER_SUBCOMMANDS = frozenset({"run", "exec", "x"})


def validate_screenshot_dir(value) -> str:
    """Validate that screenshotDirectory is an absolute existing directory resolving inside $HOME."""
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Invalid screenshot directory")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 1024:
        raise ValueError("Invalid screenshot directory")
    expanded = Path(cleaned).expanduser()
    if not expanded.is_absolute():
        raise ValueError("Screenshot directory must be an absolute path")
    home = Path(os.environ.get("HOME", str(Path.home()))).resolve(strict=False)
    candidate = expanded.resolve(strict=False)
    if not candidate.is_relative_to(home):
        raise ValueError("Screenshot directory must be inside your home folder")
    if not candidate.is_dir():
        raise ValueError("Screenshot directory must be an existing directory")
    return str(candidate)


async def system_status():
    """Read backlight and battery directly from sysfs (zero subprocess forks; QML PipeWire handles volume)."""
    status = {"volume": None, "brightness": None, "battery": None}
    for path in Path("/sys/class/backlight").glob("*"):
        try:
            status["brightness"] = round(
                100 * int((path / "brightness").read_text()) / int((path / "max_brightness").read_text())
            )
            break
        except (OSError, ValueError, ZeroDivisionError):
            pass
    batteries = []
    for path in Path("/sys/class/power_supply").glob("*"):
        try:
            if (path / "type").read_text().strip() != "Battery":
                continue
            battery = {
                "name": path.name,
                "percent": int((path / "capacity").read_text()),
                "status": (path / "status").read_text().strip(),
                "minutes": None,
            }
            if (path / "energy_now").exists() and (path / "power_now").exists():
                energy, rate = int((path / "energy_now").read_text()), int((path / "power_now").read_text())
                if rate > 0 and battery["status"] == "Discharging":
                    battery["minutes"] = round(60 * energy / rate)
            batteries.append(battery)
        except (OSError, ValueError):
            pass
    status["batteries"] = batteries
    status["battery"] = batteries[0] if batteries else None
    return status


def usage_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "omarchy/agents/usage"


def usage_records():
    root = usage_dir()
    records = []
    for provider, name in (("claude", "claude"), ("codex", "codex"), ("Antigravity", "agy")):
        path = root / (name + ".json")
        value = load_json(path)
        if isinstance(value, dict):
            try:
                updated = path.stat().st_mtime
            except OSError:
                continue
            records.append({"provider": provider, "record": value, "updated": updated})
    return records


def pods_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "librepods/status.json"


def pods_status():
    raw = load_json(pods_path())
    if not isinstance(raw, dict) or raw.get("schema_version") != 1 or not raw.get("connected"):
        return None
    levels = []
    for key, label in (("left", "Left"), ("right", "Right"), ("case", "Case"), ("headset", "Headset")):
        part = raw.get(key, {})
        if part.get("available") and isinstance(part.get("level"), (int, float)):
            levels.append({"name": label, "level": part["level"], "charging": bool(part.get("charging"))})
    return {"name": raw.get("device_name") or raw.get("model_name") or "AirPods", "levels": levels}


def screenshot_dir(settings=None):
    custom = os.environ.get("OMARCHY_SCREENSHOT_DIR") or (
        settings if settings is not None else config()
    ).get("screenshotDirectory")
    if custom:
        try:
            return Path(validate_screenshot_dir(custom))
        except ValueError:
            pass
    return Path(os.environ.get("HOME", str(Path.home()))) / "Pictures"


async def taildrop_targets():
    # Only offer destinations accepted by Taildrop, not every tailnet peer.
    text = await run("tailscale", "file", "cp", "--targets", timeout=10)
    targets = []
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        candidate = fields[0]
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        targets.append({
            "id": candidate,
            "name": fields[1] if len(fields) > 1 else candidate,
            "detail": " ".join(fields[2:]),
        })
    return targets


async def activity():
    text = await run("ps", "-eo", "comm,pcpu", "--sort=-pcpu", timeout=3)
    rows = []
    for line in text.splitlines()[1:7]:
        parts = line.rsplit(None, 1)
        if len(parts) == 2:
            rows.append({"name": parts[0], "cpu": parts[1]})
    return rows


def _is_wrapper(name: str) -> bool:
    base = Path(name).name.lower()
    return base in _WRAPPER_BINARIES or base.startswith("python3.") or base.startswith("python2.")


def _match_agent_token(token: str) -> str | None:
    if not token:
        return None
    base = Path(token).name.lower()
    if base in AGENT_ALIASES:
        return AGENT_ALIASES[base]
    stem = Path(base).stem
    if base.endswith((".js", ".mjs", ".cjs", ".py", ".sh", ".bin")) and stem in AGENT_ALIASES:
        return AGENT_ALIASES[stem]
    # Check path components for packaged Node/Python CLIs (e.g. .../@anthropic-ai/claude-code/cli.js)
    parts = [p.lower() for p in Path(token).parts]
    for part in reversed(parts[:-1]):
        if part in AGENT_ALIASES:
            return AGENT_ALIASES[part]
        if part.startswith("@") and "/" in part:
            sub = part.split("/", 1)[1]
            if sub in AGENT_ALIASES:
                return AGENT_ALIASES[sub]
    return None


def classify_agent_process(comm: str, argv: list[str]) -> str | None:
    """Identify an AI agent CLI process from /proc/<pid>/stat comm + /proc/<pid>/cmdline argv."""
    hit = _match_agent_token(comm)
    if hit:
        return hit
    if not argv:
        return None
    hit = _match_agent_token(argv[0])
    if hit:
        return hit
    if not (_is_wrapper(comm) or _is_wrapper(argv[0])):
        return None
    # Walk past chained wrappers (env, uv run, npx, node, python3) to inspect the script/module arg.
    idx = 1
    while idx < len(argv):
        arg = argv[idx]
        if not arg:
            idx += 1
            continue
        if arg.startswith("-"):
            # Skip option; for -m <module> the next token is the module itself.
            idx += 1
            continue
        low = Path(arg).name.lower()
        if _is_wrapper(arg) or low in _WRAPPER_SUBCOMMANDS:
            idx += 1
            continue
        return _match_agent_token(arg)
    return None


def scan_proc_agents(proc_root: str | Path = "/proc") -> tuple[dict[int, int], list[tuple[int, str]]]:
    """Scan /proc/<pid>/stat and /proc/<pid>/cmdline in pure Python (zero `ps` forks)."""
    root = Path(proc_root)
    parents: dict[int, int] = {}
    agents: list[tuple[int, str]] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return parents, agents
    for entry in entries:
        name = entry.name
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            stat_text = (entry / "stat").read_text(errors="replace")
        except OSError:
            continue
        lparen = stat_text.find("(")
        rparen = stat_text.rfind(")")
        if lparen < 0 or rparen <= lparen:
            continue
        comm = stat_text[lparen + 1 : rparen]
        fields = stat_text[rparen + 2 :].split()
        if len(fields) < 2:
            continue
        try:
            ppid = int(fields[1])
        except ValueError:
            continue
        parents[pid] = ppid
        argv: list[str] = []
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
            if raw_cmd:
                argv = [part.decode("utf-8", errors="replace") for part in raw_cmd.split(b"\x00") if part]
        except OSError:
            pass
        provider = classify_agent_process(comm, argv)
        if provider:
            agents.append((pid, provider))
    return parents, agents


def hyprland_socket_path(name: str = ".socket.sock") -> Path | None:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    candidates = []
    if xdg:
        candidates.append(Path(xdg) / "hypr" / sig / name)
    candidates.append(Path("/tmp/hypr") / sig / name)
    for path in candidates:
        if path.exists():
            return path
    return None


async def hyprland_clients(timeout: float = 3.0) -> list[dict]:
    """Fetch Hyprland client list directly over .socket.sock (zero `hyprctl` forks when available)."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not sig:
        return []
    sock = hyprland_socket_path(".socket.sock")
    if sock is not None:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(sock)), timeout=timeout)
            try:
                writer.write(b"j/clients")
                await writer.drain()
                raw = await asyncio.wait_for(reader.read(4 * 1024 * 1024), timeout=timeout)
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
            data = json.loads(raw.decode("utf-8", errors="replace"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError, asyncio.TimeoutError):
            pass
    try:
        data = json.loads(await run("hyprctl", "-j", "clients", timeout=timeout))
        return data if isinstance(data, list) else []
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
        return []


async def agent_windows(proc_root: str | Path = "/proc"):
    """Find terminal windows owning agent processes; no inferred approval state."""
    try:
        clients = await hyprland_clients()
        if not clients:
            return []
        parents, agents = scan_proc_agents(proc_root)
        windows = {}
        by_pid = {int(c.get("pid", -1)): c for c in clients if isinstance(c, dict)}
        for pid, provider in agents:
            seen = set()
            while pid > 1 and pid not in seen:
                seen.add(pid)
                if pid in by_pid:
                    client = by_pid[pid]
                    address = str(client.get("address", ""))
                    if re.fullmatch(r"0x[0-9a-fA-F]+", address):
                        windows[address] = {
                            "id": address,
                            "provider": provider,
                            "title": client.get("title") or provider,
                        }
                    break
                pid = parents.get(pid, 0)
        return list(windows.values())
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
        return []
