#!/usr/bin/env python3
"""Idempotent opt-in integrations; preserve existing Claude/browser configuration."""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from omapill.common import atomic_json


def merge_claude(value, executable, remove=False):
    hooks = value.setdefault("hooks", {})
    entries = hooks.setdefault("PermissionRequest", [])
    command = shlex.quote(str(executable)) + " claude-hook"
    for entry in entries:
        entry["hooks"] = [h for h in entry.get("hooks", []) if h.get("command") != command]
    entries[:] = [e for e in entries if e.get("hooks")]
    if not remove:
        entries.append({"matcher": "", "hooks": [{"type": "command", "command": command, "timeout": 310}]})
    return value

def backup(path):
    if path.exists():
        target = path.with_name(path.name + ".omapill-backup-" + str(time.time_ns()))
        shutil.copy2(path, target)
        target.chmod(0o600)
        print("Backup:", target)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    claude = sub.add_parser("claude"); claude.add_argument("--remove", action="store_true")
    browser = sub.add_parser("browser"); browser.add_argument("extension_id"); browser.add_argument("--browser", choices=["chromium", "google-chrome", "BraveSoftware/Brave-Browser"], default="chromium")
    args = parser.parse_args()
    if args.action == "claude":
        path = Path.home() / ".claude/settings.json"
        value = json.loads(path.read_text()) if path.exists() else {}
        updated = merge_claude(value, ROOT / "bin/omapill", args.remove)
        backup(path); atomic_json(path, updated)
        print("Claude hook " + ("removed" if args.remove else "configured. Review it in Claude /hooks; restart existing sessions."))
    else:
        if not re.fullmatch("[a-p]{32}", args.extension_id): parser.error("Use the extension ID shown in your browser")
        path = Path.home() / ".config" / args.browser / "NativeMessagingHosts/io.omapill.downloads.json"
        launcher = ROOT / "bin/omapill-native"
        value = {"name": "io.omapill.downloads", "description": "OmaPill local downloads bridge", "path": str(launcher),
                 "type": "stdio", "allowed_origins": ["chrome-extension://" + args.extension_id + "/"]}
        backup(path); atomic_json(path, value)
        print("Native download bridge registered for", args.extension_id)

if __name__ == "__main__": main()
