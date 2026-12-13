from __future__ import annotations
import asyncio
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from urllib.parse import urlparse, unquote

MAX_MESSAGE = 8 * 1024 * 1024
ID = "io.github.joemc1470.omapill"

def directory(kind: str) -> Path:
    defaults = {"state": ".local/state", "config": ".config", "cache": ".cache"}
    base = Path(os.environ.get("XDG_" + kind.upper() + "_HOME", str(Path.home() / defaults[kind])))
    return base / "omapill"

def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    # macOS/test fallback remains owner-only; Linux uses its login runtime directory.
    return (Path(base) if base else directory("cache")) / "omapill-runtime"

def private_dir(path: Path) -> Path:
    os.umask(0o077)
    if path.is_symlink():
        raise ValueError("Refusing a symlink for private storage")
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.stat().st_uid != os.getuid():
        raise ValueError("Private directory belongs to another user")
    path.chmod(0o700)
    return path

def socket_path() -> Path:
    return runtime_dir() / "bridge.sock"

def load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default

def atomic_json(path: Path, value):
    private_dir(path.parent)
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, ensure_ascii=False)
    os.replace(temporary, path)

def config():
    value = load_json(directory("config") / "settings.json", {})
    return value if isinstance(value, dict) else {}

def local_file(value: str) -> Path:
    if value.startswith("file:"):
        uri = urlparse(value)
        if uri.netloc not in ("", "localhost"):
            raise ValueError("Only local files can enter the tray")
        raw_path = uri.path + ("#" + uri.fragment if uri.fragment else "")
        value = unquote(raw_path)
    elif "://" in value:
        raise ValueError("Only local files can enter the tray")
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("Choose a regular file")
    return path

def safe_url(value: str) -> str:
    uri = urlparse(value)
    if uri.scheme != "https" or not uri.hostname or uri.username or uri.password:
        raise ValueError("A valid HTTPS link is required")
    return value

class CommandError(RuntimeError):
    """Subprocess failure carrying returncode, stdout, and stderr."""

    def __init__(self, message: str, *, returncode: int, stdout: str = "", stderr: str = ""):
        super().__init__(message)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


async def run(*args, data=None, timeout=15, check=True):
    process = await asyncio.create_subprocess_exec(*[str(a) for a in args],
        stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(process.communicate(data), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    out_text = out.decode(errors="replace").strip()
    err_text = err.decode(errors="replace").strip()
    if check and process.returncode:
        raise CommandError(
            err_text[:400] or f"{args[0]} failed",
            returncode=process.returncode,
            stdout=out_text,
            stderr=err_text,
        )
    return out_text

async def rpc(op, data=None, timeout=20):
    reader, writer = await asyncio.open_unix_connection(str(socket_path()), limit=MAX_MESSAGE)
    try:
        writer.write((json.dumps({"op": op, "data": data or {}}) + "\n").encode())
        await writer.drain()
        result = json.loads(await asyncio.wait_for(reader.readline(), timeout))
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "Bridge request failed"))
        return result.get("result")
    finally:
        writer.close()
        await writer.wait_closed()
