#!/usr/bin/env python3
"""Install a local checkout with a timestamped rollback copy."""
import argparse
import compileall
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omapill.deploy_helpers import (  # noqa: E402
    DEFAULT_KEEP_BACKUPS as MAX_BACKUPS,
    ensure_safe_backups_root,
    is_managed_backup_dir,
    prune_backups,
)

ID = "io.github.joemc1470.omapill"


def shell_call(*args):
    return subprocess.check_output(["omarchy-shell", "shell", *args], text=True).strip()


def await_discovery():
    for attempt in range(20):
        try:
            rows = json.loads(shell_call("listPlugins"))
            if any(row.get("id") == ID for row in rows):
                return
        except (ValueError, subprocess.SubprocessError):
            pass
        time.sleep(0.5)
    raise RuntimeError("Shell did not discover OmaPill; no enable/configuration change was made")


def validate_staged_qml(stage):
    # Root QML types import each other implicitly; stage the complete local module.
    required = {source.name for source in ROOT.glob("*.qml") if ".bak" not in source.name}
    required.update(json.loads((stage / "manifest.json").read_text())["entryPoints"].values())
    missing = sorted(name for name in required if not (stage / name).is_file())
    if missing:
        raise RuntimeError("Missing staged QML: " + ", ".join(missing))


def icon_font_installed():
    """True unless fontconfig positively reports the icon font missing."""
    if not shutil.which("fc-list"):
        return True
    try:
        out = subprocess.run(
            ["fc-list", ":family=Material Symbols Rounded", "family"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return not isinstance(out, str) or "Material Symbols Rounded" in out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--center", action="store_true", help="Anchor the center section on OmaPill")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Install from your Omarchy desktop")
    os.environ.setdefault("OMARCHY_PATH", "/usr/share/omarchy")
    os.environ.setdefault("OMARCHY_SHELL_IPC_TIMEOUT", "30s")
    os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))
    dest = Path.home() / ".config/omarchy/plugins" / ID
    backups_parent = Path.home() / ".local/state/omapill/backups"
    ensure_safe_backups_root(backups_parent)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(3).hex()
    backup_root = backups_parent / f"omapill-backup-{stamp}"
    backup_root.mkdir(mode=0o700, exist_ok=False)
    os.chmod(backup_root, 0o700)
    shell = Path.home() / ".config/omarchy/shell.json"
    if shell.exists():
        shutil.copy2(shell, backup_root / "shell.json")
    if ROOT != dest.resolve():
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Hidden dot-prefixed sibling is ignored by PluginRegistry.qml and stays on the same filesystem.
        stage = dest.parent / f".omapill-staging.{stamp}"
        prev_sibling = dest.parent / f".omapill-prev.{stamp}"
        stage.mkdir(mode=0o700)
        moved_old = False
        swapped = False
        try:
            # Every QML file ships (cards, island modes, components), plus the bridge and docs.
            # Dev/preview artifacts and *.bak* files are excluded cleanly.
            names = (
                sorted(p.name for p in ROOT.glob("*.qml") if ".bak" not in p.name)
                + ["manifest.json", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
                   "omapill", "bin", "browser", "scripts", "docs"]
            )
            ignore = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".DS_Store", "._*", "*.bak*", "preview.png", "preview",
            )
            for name in names:
                source = ROOT / name
                if not source.exists():
                    continue
                if source.is_dir():
                    shutil.copytree(source, stage / name, ignore=ignore)
                else:
                    shutil.copy2(source, stage / name)
            validate_staged_qml(stage)
            if (stage / "omapill").is_dir() and not compileall.compile_dir(str(stage / "omapill"), quiet=1):
                raise RuntimeError("Python bytecode compilation failed in staging directory")
            subprocess.run(["omarchy", "plugin", "validate", str(stage)], check=True)
            if dest.exists():
                shutil.copytree(dest, backup_root / "plugin", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                dest.rename(prev_sibling)
                moved_old = True
            stage.rename(dest)
            swapped = True
            subprocess.run(["omarchy", "plugin", "validate", str(dest)], check=True)
        except Exception:
            if swapped or moved_old:
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                if prev_sibling.exists():
                    prev_sibling.rename(dest)
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
            raise
        if prev_sibling.exists():
            shutil.rmtree(prev_sibling, ignore_errors=True)
    else:
        subprocess.run(["omarchy", "plugin", "validate", str(dest)], check=True)
        if (dest / "omapill").is_dir() and not compileall.compile_dir(str(dest / "omapill"), quiet=1):
            raise RuntimeError("Python bytecode compilation failed in plugin directory")
    # Existing layout entries already enable all of this plugin's kinds.
    # Avoid redundant enable/rescan operations: large plugin collections can reload slowly.
    value = json.loads(shell.read_text()) if shell.exists() else {}
    enabled = any(
        row.get("id") == ID
        for rows in value.get("bar", {}).get("layout", {}).values()
        if isinstance(rows, list)
        for row in rows
        if isinstance(row, dict)
    )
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
    if not launcher.exists():
        launcher.symlink_to(dest / "bin/omapill")
    # Prune managed backups strictly AFTER all requested installation steps succeed.
    try:
        prune_backups(backups_parent, keep=MAX_BACKUPS)
    except Exception as exc:
        print(f"Warning: backup pruning failed: {exc}", file=sys.stderr)
    print("Installed", dest, "\nRollback copy:", backup_root)
    print("After an update, run omarchy-restart-shell if the shell keeps old QML cached.")
    if not icon_font_installed():
        print("Warning: the Material Symbols Rounded font was not found, so OmaPill's icons will not show. "
              "Install it with: omarchy pkg add ttf-material-symbols-variable")


if __name__ == "__main__":
    main()
