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
from .activities import VALID_AGENTS, VALID_AGENT_STATES, VALID_MODES
from .common import MAX_MESSAGE, config, load_json, rpc, socket_path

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
    checks = {
        x: bool(shutil.which(x))
        for x in (
            "omarchy", "quickshell", "wpctl", "brightnessctl", "wl-paste", "wl-copy",
            "tailscale", "secret-tool", "codex", "claude",
            "zenity", "kdialog", "tesseract", "magick", "pw-record", "omarchy-dnd", "makoctl", "orca-slicer",
        )
    }
    try:
        import cryptography
        checks["python-cryptography"] = True
    except ImportError:
        checks["python-cryptography"] = False
    checks["Wayland session"] = bool(os.environ.get("WAYLAND_DISPLAY"))
    checks["Material Symbols Rounded font"] = icon_font_installed()
    checks["bridgeSocketPresent"] = socket_path().exists()
    manifest = load_json(Path(__file__).resolve().parent.parent / "manifest.json", {}) or {}
    checks["version"] = manifest.get("version", "unknown")
    if manifest.get("gitSha"):
        checks["gitSha"] = manifest["gitSha"]
    print(json.dumps(checks, indent=2))
    return checks


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OmaPill v2 companion")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("serve")
    p.add_argument("--standalone", action="store_true")

    p = commands.add_parser("rpc")
    p.add_argument("op")
    p.add_argument("data", nargs="?", default="{}")

    p = commands.add_parser("capture")
    p.add_argument("mime")

    commands.add_parser("claude-hook")
    commands.add_parser("native-host")
    commands.add_parser("doctor")

    p = commands.add_parser("calendar-auth")
    p.add_argument("client", nargs="?")
    p.add_argument("--write", action="store_true", help="also grant calendar.events so quick add can create events")

    p = commands.add_parser("codex")
    p.add_argument("--cwd", default=os.getcwd())
    p.add_argument("--resume")

    # v2 Live-Activity CLI: `omapill activity set|clear`
    act = commands.add_parser("activity", help="Push or clear live activities")
    act_sub = act.add_subparsers(dest="activity_cmd", required=True)
    act_set = act_sub.add_parser("set", help="Set or update a live activity")
    act_set.add_argument("id_pos", nargs="?", default=None)
    act_set.add_argument("label_pos", nargs="?", default=None)
    act_set.add_argument("--id", dest="id_opt", default=None)
    act_set.add_argument("--label", dest="label_opt", default=None)
    act_set.add_argument("--source", default="external")
    act_set.add_argument("--icon", default="")
    act_set.add_argument("--sublabel", default="")
    act_set.add_argument("--progress", type=float, default=None)
    act_set.add_argument("--tint", default="accent")
    act_set.add_argument("--priority", type=int, default=50)
    act_set.add_argument("--ttl", dest="ttl_sec", type=float, default=None)
    act_set.add_argument("--click-op", dest="click_op", default=None)
    act_set.add_argument("--click-args", dest="click_args", default=None)

    act_clr = act_sub.add_parser("clear", help="Clear a live activity by id or source")
    act_clr.add_argument("id_pos", nargs="?", default=None)
    act_clr.add_argument("--id", dest="id_opt", default=None)
    act_clr.add_argument("--source", default=None)

    # v2 AI Agent Fleet CLI: `omapill agent status`
    ag = commands.add_parser("agent", help="Update unified AI agent fleet status")
    ag_sub = ag.add_subparsers(dest="agent_cmd", required=True)
    ag_st = ag_sub.add_parser("status", help="Push an agent's live state")
    ag_st.add_argument("agent_pos", nargs="?", choices=VALID_AGENTS, default=None)
    ag_st.add_argument("state_pos", nargs="?", choices=VALID_AGENT_STATES, default=None)
    ag_st.add_argument("--agent", dest="agent_opt", choices=VALID_AGENTS, default=None)
    ag_st.add_argument("--state", dest="state_opt", choices=VALID_AGENT_STATES, default=None)
    ag_st.add_argument("--task", default="")
    ag_st.add_argument("--quota", dest="quota_pct", type=float, default=None)
    ag_st.add_argument("--window", dest="window_addr", default="")
    ag_st.add_argument("--host", default="")
    ag_st.add_argument("--approvals", dest="approvals_pending", type=int, default=0)
    ag_st.add_argument("--clear", action="store_true")

    # v2 Fleet-Mail CLI: `omapill fleet inbox`
    fl = commands.add_parser("fleet", help="Fleet inbox notifications")
    fl_sub = fl.add_subparsers(dest="fleet_cmd", required=True)
    fl_in = fl_sub.add_parser("inbox", help="Push unread fleet-mail status")
    fl_in.add_argument("--unread", type=int, default=0)
    fl_in.add_argument("--sender", "--from", dest="sender", default="")
    fl_in.add_argument("--subject", default="")
    fl_in.add_argument("--agent", default="")
    fl_in.add_argument("--urgent", action="store_true")

    # v2 Mode CLI: `omapill mode <coding|streaming|meeting|focus>`
    md = commands.add_parser("mode", help="Switch active OmaPill mode")
    md.add_argument("mode_name", choices=VALID_MODES)
    md.add_argument("--auto", action="store_true")
    md.add_argument("--source", default=None)

    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            from .bridge import Bridge

            async def serve():
                task = asyncio.current_task()
                loop = asyncio.get_running_loop()
                loop.add_signal_handler(signal.SIGTERM, task.cancel)
                try:
                    await Bridge().start(args.standalone)
                except asyncio.CancelledError:
                    pass

            asyncio.run(serve())
        elif args.command == "rpc":
            print(json.dumps(asyncio.run(rpc(args.op, json.loads(args.data))), indent=2))
        elif args.command == "capture":
            capture(args.mime)
        elif args.command == "claude-hook":
            claude_hook()
        elif args.command == "native-host":
            native_host()
        elif args.command == "doctor":
            doctor()
        elif args.command == "calendar-auth":
            from .calendar import auth
            if not args.client and not args.write:
                parser.error("choose the Google OAuth client JSON")
            auth(args.client, write=args.write)
        elif args.command == "codex":
            from .codex import CodexSession
            asyncio.run(CodexSession(str(Path(args.cwd).resolve()), args.resume).run())
        elif args.command == "activity":
            if args.activity_cmd == "set":
                aid = args.id_opt or args.id_pos
                label = args.label_opt or args.label_pos
                if not aid or not label:
                    parser.error("activity set requires id and label")
                payload = {
                    "id": aid,
                    "label": label,
                    "source": args.source,
                    "icon": args.icon,
                    "sublabel": args.sublabel,
                    "progress": args.progress,
                    "tint": args.tint,
                    "priority": args.priority,
                    "ttl_sec": args.ttl_sec,
                    "click_op": args.click_op,
                    "click_args": json.loads(args.click_args) if args.click_args else None,
                }
                print(json.dumps(asyncio.run(rpc("activity.set", payload)), indent=2))
            elif args.activity_cmd == "clear":
                aid = args.id_opt or args.id_pos
                if not aid and not args.source:
                    parser.error("activity clear requires an id or --source")
                payload = {"id": aid} if aid else {"source": args.source}
                print(json.dumps(asyncio.run(rpc("activity.clear", payload)), indent=2))
        elif args.command == "agent":
            if args.agent_cmd == "status":
                agent_name = args.agent_opt or args.agent_pos
                if not agent_name:
                    parser.error("agent status requires an agent name")
                if args.clear:
                    payload = {"agent": agent_name, "clear": True}
                else:
                    payload = {
                        "agent": agent_name,
                        "state": args.state_opt or args.state_pos or "idle",
                        "task": args.task,
                        "quota_pct": args.quota_pct,
                        "window_addr": args.window_addr,
                        "host": args.host,
                        "approvals_pending": args.approvals_pending,
                    }
                print(json.dumps(asyncio.run(rpc("agent.status", payload)), indent=2))
        elif args.command == "fleet":
            if args.fleet_cmd == "inbox":
                payload = {
                    "unread": args.unread,
                    "sender": args.sender,
                    "subject": args.subject,
                    "agent": args.agent,
                    "urgent": args.urgent,
                }
                print(json.dumps(asyncio.run(rpc("fleet.inbox", payload)), indent=2))
        elif args.command == "mode":
            payload = {"mode": args.mode_name, "auto": args.auto}
            if args.source:
                payload["source"] = args.source
            print(json.dumps(asyncio.run(rpc("mode.set", payload)), indent=2))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print("OmaPill: " + str(error), file=sys.stderr)
        sys.exit(1)
