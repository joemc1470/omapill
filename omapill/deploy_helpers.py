"""Shared safe backup-management helpers for scripts/deploy.py and scripts/install.py."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

PLUGIN_ID = "io.github.joemc1470.omapill"
DEFAULT_KEEP_BACKUPS = 3
MANAGED_BACKUP_RE = re.compile(r"^omapill-backup-\d{8}T\d{6}Z(?:-[A-Za-z0-9]+)?$")
LEGACY_BACKUP_RE = re.compile(r"^\d{10,20}$")


def validate_keep_backups(value: int | str) -> int:
    if isinstance(value, bool):
        raise ValueError("--keep-backups must be an integer >= 1")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("--keep-backups must be an integer >= 1") from exc
    if n < 1:
        raise ValueError("--keep-backups must be >= 1")
    return n


def ensure_safe_backups_root(backups_dir: Path) -> Path:
    """Ensure ``backups_dir`` exists with 0700 permissions and is NOT a symlink."""
    os.umask(0o077)
    if backups_dir.is_symlink():
        raise ValueError(f"Refusing symlink backups directory: {backups_dir}")
    if backups_dir.exists() and not backups_dir.is_dir():
        raise ValueError(f"Backups path is not a directory: {backups_dir}")
    backups_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(backups_dir, 0o700)
    return backups_dir


def is_managed_backup_dir(path: Path) -> bool:
    """Return True ONLY for OmaPill-managed backup directories containing ``plugin/manifest.json``."""
    if path.is_symlink() or not path.is_dir():
        return False
    if not (MANAGED_BACKUP_RE.fullmatch(path.name) or LEGACY_BACKUP_RE.fullmatch(path.name)):
        return False
    plugin_dir = path / "plugin"
    if plugin_dir.is_symlink() or not plugin_dir.is_dir():
        return False
    manifest = plugin_dir / "manifest.json"
    if not (manifest.is_file() and not manifest.is_symlink()):
        return False
    try:
        data = json.loads(manifest.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("id") == PLUGIN_ID


def prune_backups(backups_dir: Path, keep: int = DEFAULT_KEEP_BACKUPS) -> list[Path]:
    """Keep the ``keep`` newest managed backup directories under ``backups_dir`` and remove older ones.

    Refuses symlinked backup roots and NEVER touches unrelated files or directories.
    """
    keep_n = validate_keep_backups(keep)
    if backups_dir.is_symlink():
        raise ValueError(f"Refusing symlink backups directory: {backups_dir}")
    if not backups_dir.is_dir():
        return []
    entries = sorted(
        (p for p in backups_dir.iterdir() if is_managed_backup_dir(p)),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    removed: list[Path] = []
    for stale in entries[keep_n:]:
        shutil.rmtree(stale)
        removed.append(stale)
    return removed
