#!/usr/bin/env python3
"""Transactional multi-machine Tailscale deploy & version-skew doctor for OmaPill."""
from __future__ import annotations

import argparse
import compileall
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ID = "io.github.joemc1470.omapill"
PLUGIN_REL = f".config/omarchy/plugins/{ID}"
BACKUPS_REL = ".local/state/omapill/backups"
DEFAULT_KEEP_BACKUPS = 3

USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
HOST_ONLY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MANAGED_BACKUP_RE = re.compile(r"^omapill-backup-\d{8}T\d{6}Z(?:-[A-Za-z0-9]+)?$")
LEGACY_BACKUP_RE = re.compile(r"^(?:\d{8}T\d{6}Z|\d{10,})$")

RSYNC_EXCLUDES: tuple[str, ...] = (
    ".git",
    ".git/",
    "tests",
    "tests/",
    "tools/preview",
    "tools/preview/",
    "preview.png",
    "*.bak*",
    "__pycache__",
    "__pycache__/",
    "*.pyc",
    ".DS_Store",
    "._*",
    ".pytest_cache",
)


def validate_host(raw: str) -> str:
    """Validate optional ``user@`` and hostname independently (rejecting leading hyphens)."""
    if not isinstance(raw, str):
        raise ValueError(f"Invalid target host name: {raw!r}")
    host = raw.strip()
    if not host:
        raise ValueError("Target host name must not be empty")
    if "@" in host:
        user, hostname = host.split("@", 1)
        if not USER_RE.fullmatch(user) or not HOST_ONLY_RE.fullmatch(hostname):
            raise ValueError(f"Invalid target host name: {host!r}")
        return f"{user}@{hostname}"
    if not HOST_ONLY_RE.fullmatch(host):
        raise ValueError(f"Invalid target host name: {host!r}")
    return host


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


def parse_hosts(raw: str) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("At least one target host is required")
    hosts: list[str] = []
    for part in raw.split(","):
        piece = part.strip()
        if not piece:
            continue
        host = validate_host(piece)
        if host not in hosts:
            hosts.append(host)
    if not hosts:
        raise ValueError("At least one target host is required")
    return hosts


def current_git_sha(repo_root: Path = ROOT) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "--short=12", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).strip()
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _backup_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(3).hex()


def stamp_manifest(manifest_path: Path, git_sha: str, deployed_at: str | None = None) -> dict[str, Any]:
    """Stamp ``gitSha`` and ``deployedAt`` into a staged/installed manifest.json."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("manifest.json must be a JSON object")
    data["gitSha"] = str(git_sha)
    data["deployedAt"] = deployed_at or utc_now_iso()
    temp = manifest_path.with_name(manifest_path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, manifest_path)
    return data


def is_managed_backup_dir(path: Path) -> bool:
    """Return True only for directories created by deploy.py or install.py (never unrelated files)."""
    if path.is_symlink() or not path.is_dir():
        return False
    if MANAGED_BACKUP_RE.fullmatch(path.name):
        return True
    if LEGACY_BACKUP_RE.fullmatch(path.name) and (path / "plugin").is_dir() and not (path / "plugin").is_symlink():
        return True
    return False


def prune_backups(backups_dir: Path, keep: int = DEFAULT_KEEP_BACKUPS) -> list[Path]:
    """Keep the ``keep`` newest managed backup directories under ``backups_dir`` and remove older ones."""
    keep_n = validate_keep_backups(keep)
    if not backups_dir.is_dir() or backups_dir.is_symlink():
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


def build_stage(
    repo_root: Path,
    stage_dir: Path,
    *,
    git_sha: str,
    deployed_at: str,
) -> Path:
    """Assemble a clean deployable plugin tree in ``stage_dir`` with stamped manifest."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    ignore = shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".DS_Store", "._*", "*.bak*", "preview.png", "preview",
    )
    items = (
        sorted(p.name for p in repo_root.glob("*.qml") if ".bak" not in p.name)
        + ["manifest.json", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
           "omapill", "bin", "browser", "scripts", "docs"]
    )
    for name in items:
        src = repo_root / name
        if not src.exists():
            continue
        dst = stage_dir / name
        if src.is_dir():
            shutil.copytree(src, dst, ignore=ignore)
        else:
            shutil.copy2(src, dst)

    manifest = stage_dir / "manifest.json"
    if manifest.is_file():
        stamp_manifest(manifest, git_sha=git_sha, deployed_at=deployed_at)
    return stage_dir


def build_rsync_command(
    stage_dir: Path,
    host: str,
    *,
    dry_run: bool = False,
    home: Path | None = None,
    dest_rel: str = PLUGIN_REL,
) -> list[str]:
    clean_host = validate_host(host)
    cmd = ["rsync", "-az", "--delete"]
    if dry_run:
        cmd.append("--dry-run")
    for pattern in RSYNC_EXCLUDES:
        cmd.extend(["--exclude", pattern])
    src = str(stage_dir).rstrip("/") + "/"
    if clean_host == "local":
        base = home or Path.home()
        dest = str((base / dest_rel)).rstrip("/") + "/"
    else:
        dest = f"{clean_host}:~/{dest_rel}/"
    cmd.extend(["--", src, dest])
    return cmd


def _snapshot_plugin_backup(live_dir: Path, backups_dir: Path, stamp: str) -> Path:
    """Snapshot existing live plugin into ``backups_dir/omapill-backup-<stamp>/plugin`` with 0700 perms."""
    os.umask(0o077)
    if backups_dir.is_symlink():
        raise ValueError("Refusing symlink backups directory")
    backups_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(backups_dir, 0o700)
    backup_entry = backups_dir / f"omapill-backup-{stamp}"
    backup_entry.mkdir(mode=0o700, exist_ok=False)
    os.chmod(backup_entry, 0o700)
    backup_plugin = backup_entry / "plugin"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(live_dir, backup_plugin, ignore=ignore)
    return backup_entry


def _verify_live_manifest(dest: Path, expected_sha: str | None = None) -> None:
    manifest = dest / "manifest.json"
    if not manifest.is_file():
        raise RuntimeError("Post-deploy verification failed: manifest.json missing")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("version"):
        raise RuntimeError("Post-deploy verification failed: manifest.json invalid")
    if expected_sha and data.get("gitSha") != expected_sha:
        raise RuntimeError(f"Post-deploy gitSha mismatch: got {data.get('gitSha')!r}, expected {expected_sha!r}")


def _remote_post_sync_script(
    *,
    staging_rel: str,
    stamp: str,
    validate: bool,
    restart: bool,
    require_reload: bool,
    keep_backups: int,
) -> str:
    keep_n = validate_keep_backups(keep_backups)
    dest_expr = f'"$HOME/{PLUGIN_REL}"'
    staging_expr = f'"$HOME/{staging_rel}"'
    prev_expr = f'"$HOME/{PLUGIN_REL}.prev.{stamp}"'
    backups_expr = f'"$HOME/{BACKUPS_REL}"'
    backup_entry_expr = f'"$HOME/{BACKUPS_REL}/omapill-backup-{stamp}"'

    lines = [
        "set -eu",
        "umask 077",
        f"DEST={dest_expr}",
        f"STAGING={staging_expr}",
        f"PREV={prev_expr}",
        f"BACKUPS={backups_expr}",
        f"BACKUP_ENTRY={backup_entry_expr}",
        'SWAPPED=0',
        'rollback() {',
        '  if [ "$SWAPPED" -eq 1 ]; then',
        '    rm -rf "$DEST" || true',
        '    if [ -d "$PREV" ]; then mv "$PREV" "$DEST" || true; fi',
        '  fi',
        '  rm -rf "$STAGING" || true',
        '}',
        'trap rollback EXIT',
        # 1. Compile Python bytecode in staging BEFORE touching live.
        'python3 -c \'import compileall, sys; ok = compileall.compile_dir(sys.argv[1], quiet=1); sys.exit(0 if ok else 1)\' "$STAGING/omapill"',
    ]

    # 2. Validate staging BEFORE swap (fail if --validate requested and omarchy is missing or fails).
    if validate:
        lines.extend([
            'command -v omarchy >/dev/null 2>&1 || { echo "omarchy CLI not found for --validate" >&2; exit 1; }',
            'omarchy plugin validate "$STAGING"',
        ])

    # 3. Backup existing live installation into ~/.local/state/omapill/backups/omapill-backup-<stamp>/plugin (0700).
    lines.extend([
        'mkdir -p "$(dirname "$DEST")"',
        'if [ -d "$DEST" ]; then',
        '  mkdir -p "$BACKUPS" && chmod 700 "$BACKUPS"',
        '  mkdir -p "$BACKUP_ENTRY" && chmod 700 "$BACKUP_ENTRY"',
        (
            '  python3 -c \'import pathlib, shutil, sys; '
            'shutil.copytree(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), '
            'ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))\' '
            '"$DEST" "$BACKUP_ENTRY/plugin"'
        ),
        '  mv "$DEST" "$PREV"',
        'fi',
        # 4. Atomic swap staging -> live.
        'mv "$STAGING" "$DEST"',
        'SWAPPED=1',
        # 5. Verify live manifest parses cleanly.
        'python3 -c \'import json, pathlib, sys; d = json.loads(pathlib.Path(sys.argv[1]).read_text("utf-8")); '
        'assert isinstance(d, dict) and d.get("version")\' "$DEST/manifest.json"',
    ])

    # 6. Reload shell truthfully (never swallow failure as success; rollback if --require-reload).
    if restart:
        lines.extend([
            'RELOAD_OK=0',
            'RELOAD_NOTE=""',
            'if command -v omarchy-shell >/dev/null 2>&1; then',
            '  if OUT=$(omarchy-shell shell reloadPlugins 2>&1); then',
            '    RELOAD_OK=1',
            '  else',
            '    RELOAD_NOTE="omarchy-shell reloadPlugins failed: ${OUT}"',
            '  fi',
            'elif command -v omarchy-restart-shell >/dev/null 2>&1; then',
            '  if OUT=$(omarchy-restart-shell 2>&1); then',
            '    RELOAD_OK=1',
            '  else',
            '    RELOAD_NOTE="omarchy-restart-shell failed: ${OUT}"',
            '  fi',
            'else',
            '  RELOAD_NOTE="no reload command found (omarchy-shell / omarchy-restart-shell)"',
            'fi',
        ])
        if require_reload:
            lines.extend([
                'if [ "$RELOAD_OK" -ne 1 ]; then',
                '  echo "OMAPILL_RELOAD=failed:$RELOAD_NOTE" >&2',
                '  exit 1',
                'fi',
            ])
        lines.extend([
            'if [ "$RELOAD_OK" -eq 1 ]; then',
            '  echo "OMAPILL_RELOAD=ok"',
            'else',
            '  echo "OMAPILL_RELOAD=failed:$RELOAD_NOTE"',
            'fi',
        ])
    else:
        lines.append('echo "OMAPILL_RELOAD=skipped"')

    # 7. Commit: remove previous sibling temp, disarm rollback trap, prune ONLY managed backups.
    lines.extend([
        'rm -rf "$PREV" || true',
        'trap - EXIT',
        'if [ -d "$BACKUPS" ] && [ ! -L "$BACKUPS" ]; then',
        (
            '  python3 -c \'import pathlib, re, shutil, sys; '
            'd=pathlib.Path(sys.argv[1]); k=max(1, int(sys.argv[2])); '
            'm1=re.compile(r"^omapill-backup-\\d{8}T\\d{6}Z(?:-[A-Za-z0-9]+)?$"); '
            'm2=re.compile(r"^(?:\\d{8}T\\d{6}Z|\\d{10,})$"); '
            'ok=lambda p: (not p.is_symlink()) and p.is_dir() and (bool(m1.fullmatch(p.name)) or (bool(m2.fullmatch(p.name)) and (p / "plugin").is_dir() and not (p / "plugin").is_symlink())); '
            'items=sorted([p for p in d.iterdir() if ok(p)], key=lambda p:(p.stat().st_mtime_ns, p.name), reverse=True); '
            '[shutil.rmtree(p) for p in items[k:]]\' '
            f'"$BACKUPS" {keep_n}'
        ),
        'fi',
    ])
    return "\n".join(lines) + "\n"


def _parse_remote_reload_status(stdout: str) -> tuple[bool, str]:
    for line in (stdout or "").splitlines():
        if line.startswith("OMAPILL_RELOAD="):
            payload = line.split("=", 1)[1].strip()
            if payload == "ok":
                return True, ""
            if payload == "skipped":
                return False, "skipped (--no-restart)"
            if payload.startswith("failed:"):
                return False, payload[len("failed:"):].strip()[:200]
            return False, payload[:200]
    return False, "reload status unknown"


def deploy_host(
    host: str,
    stage_dir: Path,
    *,
    dry_run: bool = False,
    validate: bool = False,
    restart: bool = True,
    require_reload: bool = False,
    keep_backups: int = DEFAULT_KEEP_BACKUPS,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Transactionally deploy staged plugin to one host (``local`` or Tailscale SSH host)."""
    clean_host = validate_host(host)
    keep_n = validate_keep_backups(keep_backups)
    base_home = home or Path.home()
    stamp = _backup_stamp()
    staging_rel = f"{PLUGIN_REL}.staging.{stamp}"

    rsync_cmd = build_rsync_command(stage_dir, clean_host, dry_run=dry_run, home=base_home, dest_rel=staging_rel)
    commands: list[list[str]] = [rsync_cmd]

    if clean_host == "local":
        dest = base_home / PLUGIN_REL
        staging = base_home / staging_rel
        prev_sibling = base_home / f"{PLUGIN_REL}.prev.{stamp}"
        backups_dir = base_home / BACKUPS_REL

        if dry_run:
            if validate:
                commands.append(["omarchy", "plugin", "validate", str(staging)])
            if restart:
                commands.append(["omarchy-shell", "shell", "reloadPlugins"])
            return {
                "host": clean_host,
                "dryRun": True,
                "status": "planned",
                "reloaded": False,
                "reload_note": "dry-run",
                "backup": None,
                "commands": commands,
            }

        expected_sha: str | None = None
        stage_manifest = stage_dir / "manifest.json"
        if stage_manifest.is_file():
            try:
                expected_sha = json.loads(stage_manifest.read_text(encoding="utf-8")).get("gitSha")
            except (OSError, ValueError):
                expected_sha = None

        swapped = False
        had_existing = dest.exists()
        backup_entry: Path | None = None
        reloaded = False
        reload_note = ""
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            staging.mkdir(parents=True, exist_ok=True)
            runner(rsync_cmd, check=True)

            # 1. Precompile Python bytecode in staging and check Boolean result.
            if not compileall.compile_dir(str(staging / "omapill"), quiet=1):
                raise RuntimeError("Python bytecode compilation failed in staging directory")

            # 2. Validate staging BEFORE touching live installation.
            if validate:
                if not shutil.which("omarchy"):
                    raise RuntimeError("omarchy CLI not found; cannot satisfy --validate")
                val_cmd = ["omarchy", "plugin", "validate", str(staging)]
                commands.append(val_cmd)
                runner(val_cmd, check=True)

            # 3. Backup existing live plugin and move live -> sibling prev atomically.
            if had_existing:
                backup_entry = _snapshot_plugin_backup(dest, backups_dir, stamp)
                dest.rename(prev_sibling)

            # 4. Atomically swap staging -> live.
            staging.rename(dest)
            swapped = True

            # 5. Verify live manifest is intact.
            _verify_live_manifest(dest, expected_sha=expected_sha)

            # 6. Reload shell truthfully; roll back if --require-reload fails.
            if restart:
                reload_cmd: list[str] | None = None
                if shutil.which("omarchy-shell"):
                    reload_cmd = ["omarchy-shell", "shell", "reloadPlugins"]
                elif shutil.which("omarchy-restart-shell"):
                    reload_cmd = ["omarchy-restart-shell"]

                if reload_cmd is None:
                    reload_note = "no reload command found (omarchy-shell / omarchy-restart-shell)"
                    if require_reload:
                        raise RuntimeError(reload_note)
                else:
                    commands.append(reload_cmd)
                    proc = runner(reload_cmd, capture_output=True, text=True, check=False)
                    rc = getattr(proc, "returncode", 0)
                    if rc == 0:
                        reloaded = True
                    else:
                        detail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or f"exit {rc}").strip()[:200]
                        reload_note = f"{reload_cmd[0]} failed: {detail}"
                        if require_reload:
                            raise RuntimeError(reload_note)
            else:
                reload_note = "skipped (--no-restart)"

            # 7. Commit: remove sibling temp prev and prune ONLY managed backups.
            if prev_sibling.exists():
                shutil.rmtree(prev_sibling)
            prune_backups(backups_dir, keep=keep_n)
        except Exception:
            if swapped:
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                if prev_sibling.exists():
                    prev_sibling.rename(dest)
            elif prev_sibling.exists() and not dest.exists():
                prev_sibling.rename(dest)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise

        return {
            "host": clean_host,
            "dryRun": False,
            "status": "deployed",
            "reloaded": reloaded,
            "reload_note": reload_note,
            "backup": str(backup_entry) if backup_entry else None,
            "commands": commands,
        }

    # Remote SSH host: ALWAYS place "--" before destination host.
    mkdir_cmd = ["ssh", "--", clean_host, f"mkdir -p ~/{staging_rel}"]
    post_cmd = ["ssh", "--", clean_host, "sh", "-s"]
    post_script = _remote_post_sync_script(
        staging_rel=staging_rel,
        stamp=stamp,
        validate=validate,
        restart=restart,
        require_reload=require_reload,
        keep_backups=keep_n,
    )
    commands = [mkdir_cmd, rsync_cmd, post_cmd]
    reloaded = False
    reload_note = "dry-run" if dry_run else ""
    if not dry_run:
        runner(mkdir_cmd, check=True)
        runner(rsync_cmd, check=True)
        proc = runner(post_cmd, input=post_script, text=True, capture_output=True, check=True)
        reloaded, reload_note = _parse_remote_reload_status(getattr(proc, "stdout", "") or "")

    return {
        "host": clean_host,
        "dryRun": dry_run,
        "status": "planned" if dry_run else "deployed",
        "reloaded": reloaded,
        "reload_note": reload_note,
        "backup": f"~/{BACKUPS_REL}/omapill-backup-{stamp}" if not dry_run else None,
        "commands": commands,
    }


def read_host_manifest(
    host: str,
    *,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Read installed manifest.json from ``local`` or a remote SSH host."""
    clean_host = validate_host(host)
    if clean_host == "local":
        manifest = (home or Path.home()) / PLUGIN_REL / "manifest.json"
        if not manifest.is_file():
            return {"host": clean_host, "installed": False, "gitSha": None, "deployedAt": None, "error": "not installed"}
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            return {
                "host": clean_host,
                "installed": True,
                "gitSha": data.get("gitSha"),
                "deployedAt": data.get("deployedAt"),
                "version": data.get("version"),
                "error": "",
            }
        except (OSError, ValueError) as exc:
            return {"host": clean_host, "installed": False, "gitSha": None, "deployedAt": None, "error": str(exc)}

    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", clean_host, f"cat ~/{PLUGIN_REL}/manifest.json"]
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode != 0:
            return {
                "host": clean_host,
                "installed": False,
                "gitSha": None,
                "deployedAt": None,
                "error": (proc.stderr or "unreachable or not installed").strip()[:200],
            }
        data = json.loads(proc.stdout)
        return {
            "host": clean_host,
            "installed": True,
            "gitSha": data.get("gitSha"),
            "deployedAt": data.get("deployedAt"),
            "version": data.get("version"),
            "error": "",
        }
    except Exception as exc:
        return {"host": clean_host, "installed": False, "gitSha": None, "deployedAt": None, "error": str(exc)[:200]}


def run_doctor(
    hosts: list[str],
    *,
    repo_root: Path = ROOT,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Compare installed ``gitSha`` across all hosts against local repo HEAD."""
    validated_hosts = [validate_host(h) for h in hosts]
    expected_sha = current_git_sha(repo_root)
    results = [read_host_manifest(h, home=home, runner=runner) for h in validated_hosts]
    shas = {r["gitSha"] for r in results if r.get("installed") and r.get("gitSha")}
    skewed = [
        r["host"]
        for r in results
        if not r.get("installed") or not r.get("gitSha") or (expected_sha != "unknown" and r["gitSha"] != expected_sha)
    ]
    in_sync = (len(skewed) == 0) and (len(shas) <= 1)
    return {
        "expectedSha": expected_sha,
        "inSync": in_sync,
        "skewedHosts": skewed,
        "hosts": results,
    }


def _positive_int(raw: str) -> int:
    try:
        return validate_keep_backups(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hosts", default="local", help="Comma-separated hosts, e.g. local,x13,p14")
    parser.add_argument("--dry-run", action="store_true", help="Print planned actions without modifying targets or creating temp dirs")
    parser.add_argument("--validate", action="store_true", help="Run omarchy plugin validate on staged plugin before swap")
    parser.add_argument("--no-restart", "--no-reload", action="store_true", dest="no_restart", help="Skip shell plugin reload / restart")
    parser.add_argument("--require-reload", action="store_true", help="Fail and roll back if shell reload fails or is unavailable")
    parser.add_argument("--doctor", action="store_true", help="Compare gitSha across hosts to detect version skew")
    parser.add_argument("--keep-backups", type=_positive_int, default=DEFAULT_KEEP_BACKUPS, help="Number of managed backups to keep (>= 1)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)

    hosts = parse_hosts(args.hosts)

    if args.doctor:
        report = run_doctor(hosts)
        if args.as_json:
            print(json.dumps(report, indent=2))
        else:
            print(f"Expected gitSha: {report['expectedSha']}")
            for row in report["hosts"]:
                status = f"sha={row['gitSha']} deployed={row['deployedAt']}" if row["installed"] else f"ERROR: {row['error']}"
                print(f"  {row['host']}: {status}")
            if report["inSync"]:
                print("All hosts in sync.")
            else:
                print("Version skew detected on:", ", ".join(report["skewedHosts"]))
        return 0 if report["inSync"] else 1

    git_sha = current_git_sha(ROOT)
    deployed_at = utc_now_iso()
    results: list[dict[str, Any]] = []

    if args.dry_run:
        # Zero temp-dir creation on --dry-run (works even with read-only /tmp).
        for host in hosts:
            res = deploy_host(
                host,
                ROOT,
                dry_run=True,
                validate=args.validate,
                restart=not args.no_restart,
                require_reload=args.require_reload,
                keep_backups=args.keep_backups,
            )
            results.append(res)
    else:
        with tempfile.TemporaryDirectory(prefix="omapill-deploy-") as tmp:
            stage = build_stage(ROOT, Path(tmp) / ID, git_sha=git_sha, deployed_at=deployed_at)
            for host in hosts:
                res = deploy_host(
                    host,
                    stage,
                    dry_run=False,
                    validate=args.validate,
                    restart=not args.no_restart,
                    require_reload=args.require_reload,
                    keep_backups=args.keep_backups,
                )
                results.append(res)

    summary = {"gitSha": git_sha, "deployedAt": deployed_at, "dryRun": args.dry_run, "results": results}
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        for res in results:
            extra = ""
            if not args.dry_run:
                extra = f" reloaded={res['reloaded']}" + (f" ({res['reload_note']})" if res.get("reload_note") else "")
            print(f"[{res['status']}] {res['host']} (gitSha={git_sha}{extra})")
            if args.dry_run:
                for cmd in res["commands"]:
                    print("  $", " ".join(shlex.quote(c) for c in cmd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
