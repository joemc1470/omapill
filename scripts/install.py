#!/usr/bin/env python3
"""Install a local checkout with a timestamped rollback copy."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
ID = "io.github.joemc1470.omapill"

def shell_call(*args):
    return subprocess.check_output(["omarchy-shell", "shell", *args], text=True).strip()

def await_discovery():
    for attempt in range(20):
        try:
            rows = json.loads(shell_call("listPlugins"))
            if any(row.get("id") == ID for row in rows): return
        except (ValueError, subprocess.SubprocessError): pass
        time.sleep(0.5)
    raise RuntimeError("Shell did not discover OmaPill; no enable/configuration change was made")

def validate_staged_qml(stage):
    # Root QML types import each other implicitly; stage the complete local module.
    required = {source.name for source in ROOT.glob("*.qml")}
    required.update(json.loads((stage / "manifest.json").read_text())["entryPoints"].values())
    missing = sorted(name for name in required if not (stage / name).is_file())
    if missing: raise RuntimeError("Missing staged QML: " + ", ".join(missing))

def icon_font_installed():
    """True unless fontconfig positively reports the icon font missing."""
    if not shutil.which("fc-list"): return True
    try:
        out = subprocess.run(["fc-list", ":family=Material Symbols Rounded", "family"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError): return True
    return not isinstance(out, str) or "Material Symbols Rounded" in out

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--center", action="store_true", help="Anchor the center section on OmaPill")
    args = parser.parse_args()
    if sys.platform != "linux": parser.error("Install from your Omarchy desktop")
    os.environ.setdefault("OMARCHY_PATH", "/usr/share/omarchy")
    os.environ.setdefault("OMARCHY_SHELL_IPC_TIMEOUT", "30s")
    os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))
    dest = Path.home() / ".config/omarchy/plugins" / ID
    backup_root = Path.home() / ".local/state/omapill/backups" / str(time.time_ns())
    backup_root.mkdir(parents=True, mode=0o700)
    shell = Path.home() / ".config/omarchy/shell.json"
    if shell.exists(): shutil.copy2(shell, backup_root / "shell.json")
    if ROOT != dest.resolve():
        stage = backup_root / "staged-plugin"
        stage.mkdir()
        # Every QML file ships (cards, island modes, components), plus the bridge and docs.
        names = sorted(p.name for p in ROOT.glob("*.qml")) + ["manifest.json", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
                                                              "omapill", "bin", "browser", "scripts", "docs"]
        for name in names:
            source = ROOT / name
            if not source.exists(): continue
            if source.is_dir(): shutil.copytree(source, stage / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "._*"))
            else: shutil.copy2(source, stage / name)
        validate_staged_qml(stage)
        subprocess.run(["omarchy", "plugin", "validate", str(stage)], check=True)
        if dest.exists(): dest.rename(backup_root / "plugin")
        dest.parent.mkdir(parents=True, exist_ok=True)
        stage.rename(dest)
    subprocess.run(["omarchy", "plugin", "validate", str(dest)], check=True)
    # Existing layout entries already enable all of this plugin's kinds.
    # Avoid redundant enable/rescan operations: large plugin collections can reload slowly.
    value = json.loads(shell.read_text()) if shell.exists() else {}
    enabled = any(row.get("id") == ID for rows in value.get("bar", {}).get("layout", {}).values()
                  if isinstance(rows, list) for row in rows if isinstance(row, dict))
    if args.enable and not enabled:
        subprocess.run(["omarchy-shell", "shell", "rescanPlugins"], check=False)
        await_discovery()
        subprocess.run(["omarchy", "plugin", "enable", ID], check=True)
    if args.center and value.get("bar", {}).get("centerAnchor") != ID:
        value = json.loads(shell.read_text())
        value.setdefault("bar", {})["centerAnchor"] = ID
        temp = shell.with_name("shell.json.omapill-tmp")
        temp.write_text(json.dumps(value, indent=2) + "\n")
        os.replace(temp, shell)
        subprocess.run(["omarchy-shell", "shell", "reloadConfig"], check=True)
    launcher = Path.home() / ".local/bin/omapill"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    if not launcher.exists(): launcher.symlink_to(dest / "bin/omapill")
    print("Installed", dest, "\nRollback copy:", backup_root)
    print("After an update, run omarchy-restart-shell if the shell keeps old QML cached.")
    if not icon_font_installed():
        print("Warning: the Material Symbols Rounded font was not found, so OmaPill's icons will not show. "
              "Install it with: omarchy pkg add ttf-material-symbols-variable")

if __name__ == "__main__": main()
