from __future__ import annotations
import argparse
import asyncio
import base64
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
from pathlib import Path
from .common import MAX_MESSAGE, config, rpc

def capture(mime):
    # wl-paste sends selection sensitivity in the watcher environment.
    if os.environ.get("CLIPBOARD_STATE") in ("sensitive", "nil", "clear"): return
    try:
        types = subprocess.run(["wl-paste", "--list-types"], capture_output=True, timeout=3).stdout.decode()
    except (OSError, subprocess.SubprocessError):
        return
    if "x-kde-passwordManagerHint" in types.splitlines(): return
    payload = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
    if not payload or len(payload) > 4 * 1024 * 1024: return
    if mime.startswith("image/"):
        if payload.startswith(b"\x89PNG\r\n\x1a\n"): mime = "image/png"
        elif payload.startswith(b"\xff\xd8\xff"): mime = "image/jpeg"
        else: return
    asyncio.run(rpc("clipboard.capture", {"mime": mime, "data": base64.b64encode(payload).decode()}))

def claude_hook():
    data = json.loads(sys.stdin.buffer.read(256 * 1024))
    if data.get("hook_event_name") != "PermissionRequest":
        print("{}"); return
    try:
        result = asyncio.run(rpc("approval.wait", {"provider": "Claude", "session": data["session_id"],
            "title": data.get("tool_name", "Permission requested"), "cwd": data.get("cwd", ""),
            "details": {"tool": data.get("tool_name"), "input": data.get("tool_input"),
                        "permissionMode": data.get("permission_mode")}}, timeout=305))
    except Exception:
        # Return no decision so Claude retains its normal permission prompt.
        print("{}"); return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "allow" if result == "allow" else "deny"}}}))

def native_host():
    while True:
        header = sys.stdin.buffer.read(4)
        if not header: return
        if len(header) != 4: return
        size = struct.unpack("<I", header)[0]
        if size > 1024 * 1024: return
        payload = sys.stdin.buffer.read(size)
        if len(payload) != size: return
        try:
            data = json.loads(payload)
            result = asyncio.run(rpc("download.update", data))
            response = {"ok": True}
        except Exception:
            response = {"ok": False}
        encoded = json.dumps(response).encode()
        sys.stdout.buffer.write(struct.pack("<I", len(encoded)) + encoded)
        sys.stdout.buffer.flush()

def icon_font_installed():
    """OmaPill's icons are Material Symbols Rounded ligatures (Arch: ttf-material-symbols-variable)."""
    if not shutil.which("fc-list"): return False
    try: out = subprocess.run(["fc-list", ":family=Material Symbols Rounded", "family"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError): return False
    return "Material Symbols Rounded" in out

def doctor():
    checks = {x: bool(shutil.which(x)) for x in ("omarchy", "quickshell", "wpctl", "brightnessctl", "wl-paste", "wl-copy", "tailscale", "secret-tool", "codex", "claude")}
    try: import cryptography; checks["python-cryptography"] = True
    except ImportError: checks["python-cryptography"] = False
    checks["Wayland session"] = bool(os.environ.get("WAYLAND_DISPLAY"))
    checks["Material Symbols Rounded font"] = icon_font_installed()
    print(json.dumps(checks, indent=2))
    return checks

def main():
    parser = argparse.ArgumentParser(description="OmaPill companion")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("serve"); p.add_argument("--standalone", action="store_true")
    p = commands.add_parser("rpc"); p.add_argument("op"); p.add_argument("data", nargs="?", default="{}")
    p = commands.add_parser("capture"); p.add_argument("mime")
    commands.add_parser("claude-hook")
    commands.add_parser("native-host")
    commands.add_parser("doctor")
    p = commands.add_parser("calendar-auth"); p.add_argument("client", nargs="?")
    p.add_argument("--write", action="store_true", help="also grant calendar.events so quick add can create events")
    p = commands.add_parser("codex"); p.add_argument("--cwd", default=os.getcwd()); p.add_argument("--resume")
    args = parser.parse_args()
    try:
        if args.command == "serve":
            from .bridge import Bridge
            async def serve():
                task = asyncio.current_task()
                loop = asyncio.get_running_loop()
                loop.add_signal_handler(signal.SIGTERM, task.cancel)
                try: await Bridge().start(args.standalone)
                except asyncio.CancelledError: pass
            asyncio.run(serve())
        elif args.command == "rpc": print(json.dumps(asyncio.run(rpc(args.op, json.loads(args.data))), indent=2))
        elif args.command == "capture": capture(args.mime)
        elif args.command == "claude-hook": claude_hook()
        elif args.command == "native-host": native_host()
        elif args.command == "doctor": doctor()
        elif args.command == "calendar-auth":
            from .calendar import auth
            if not args.client and not args.write: parser.error("choose the Google OAuth client JSON")
            auth(args.client, write=args.write)
        elif args.command == "codex":
            from .codex import CodexSession
            asyncio.run(CodexSession(str(Path(args.cwd).resolve()), args.resume).run())
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print("OmaPill: " + str(error), file=sys.stderr)
        sys.exit(1)
