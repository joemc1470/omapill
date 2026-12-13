#!/usr/bin/env python3
"""1-command multi-machine Tailscale deploy & version-skew doctor for OmaPill."""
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

HOST_RE = re.compile(r"^(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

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


def parse_hosts(raw: str) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("At least one target host is required")
    hosts: list[str] = []
    for part in raw.split(","):
        host = part.strip()
        if not host:
            continue
        if not HOST_RE.fullmatch(host):
            raise ValueError(f"Invalid target host name: {host!r}")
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


def prune_backups(backups_dir: Path, keep: int = DEFAULT_KEEP_BACKUPS) -> list[Path]:
    """Keep the ``keep`` newest backup entries under ``backups_dir`` and remove older ones."""
    keep_n = max(1, int(keep))
    if not backups_dir.is_dir():
        return []
    entries = sorted(
        (p for p in backups_dir.iterdir()),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    removed: list[Path] = []
    for stale in entries[keep_n:]:
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
        else:
            stale.unlink(missing_ok=True)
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
) -> list[str]:
    cmd = ["rsync", "-az", "--delete"]
    if dry_run:
        cmd.append("--dry-run")
    for pattern in RSYNC_EXCLUDES:
        cmd.extend(["--exclude", pattern])
    src = str(stage_dir).rstrip("/") + "/"
    if host == "local":
        base = home or Path.home()
        dest = str((base / PLUGIN_REL)).rstrip("/") + "/"
    else:
        dest = f"{host}:~/{PLUGIN_REL}/"
    cmd.extend(["--", src, dest])
    return cmd


def _remote_post_sync_script(*, validate: bool, restart: bool, keep_backups: int) -> str:
    dest_expr = f'"$HOME/{PLUGIN_REL}"'
    backups_expr = f'"$HOME/{BACKUPS_REL}"'
    lines = [
        "set -eu",
        f"mkdir -p {dest_expr}",
        f"python3 -m compileall -q {dest_expr}/omapill",
        (
            f"if [ -d {backups_expr} ]; then "
            f"python3 -c 'import pathlib, shutil, sys; "
            f"d=pathlib.Path(sys.argv[1]); k=int(sys.argv[2]); "
            f"items=sorted(d.iterdir(), key=lambda p:(p.stat().st_mtime_ns, p.name), reverse=True); "
            f"[shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True) for p in items[k:]]' "
            f"{backups_expr} {int(keep_backups)}; fi"
        ),
    ]
    if validate:
        lines.append(
            f"if command -v omarchy >/dev/null 2>&1; then omarchy plugin validate {dest_expr}; fi"
        )
    if restart:
        lines.append(
            "if command -v omarchy-shell >/dev/null 2>&1; then "
            "omarchy-shell shell reloadPlugins || true; "
            "elif command -v omarchy-restart-shell >/dev/null 2>&1; then "
            "omarchy-restart-shell || true; fi"
        )
    return "\n".join(lines)


def deploy_host(
    host: str,
    stage_dir: Path,
    *,
    dry_run: bool = False,
    validate: bool = False,
    restart: bool = True,
    keep_backups: int = DEFAULT_KEEP_BACKUPS,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Deploy staged plugin to one host (``local`` or Tailscale SSH host)."""
    base_home = home or Path.home()
    rsync_cmd = build_rsync_command(stage_dir, host, dry_run=dry_run, home=base_home)
    commands: list[list[str]] = [rsync_cmd]

    if host == "local":
        dest = base_home / PLUGIN_REL
        if not dry_run:
            dest.mkdir(parents=True, exist_ok=True)
            runner(rsync_cmd, check=True)
            compileall.compile_dir(str(dest / "omapill"), quiet=1)
            prune_backups(base_home / BACKUPS_REL, keep=keep_backups)
            if validate and shutil.which("omarchy"):
                val_cmd = ["omarchy", "plugin", "validate", str(dest)]
                commands.append(val_cmd)
                runner(val_cmd, check=True)
            if restart:
                if shutil.which("omarchy-shell"):
                    reload_cmd = ["omarchy-shell", "shell", "reloadPlugins"]
                    commands.append(reload_cmd)
                    runner(reload_cmd, check=False)
                elif shutil.which("omarchy-restart-shell"):
                    reload_cmd = ["omarchy-restart-shell"]
                    commands.append(reload_cmd)
                    runner(reload_cmd, check=False)
        else:
            if validate:
                commands.append(["omarchy", "plugin", "validate", str(dest)])
            if restart:
                commands.append(["omarchy-shell", "shell", "reloadPlugins"])
    else:
        mkdir_cmd = ["ssh", host, "--", f"mkdir -p ~/{PLUGIN_REL}"]
        post_cmd = ["ssh", host, "--", "sh", "-s"]
        post_script = _remote_post_sync_script(
            validate=validate, restart=restart, keep_backups=keep_backups
        )
        commands = [mkdir_cmd, rsync_cmd, post_cmd]
        if not dry_run:
            runner(mkdir_cmd, check=True)
            runner(rsync_cmd, check=True)
            runner(post_cmd, input=post_script, text=True, check=True)

    return {
        "host": host,
        "dryRun": dry_run,
        "status": "planned" if dry_run else "deployed",
        "commands": commands,
    }


def read_host_manifest(
    host: str,
    *,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Read installed manifest.json from ``local`` or a remote SSH host."""
    if host == "local":
        manifest = (home or Path.home()) / PLUGIN_REL / "manifest.json"
        if not manifest.is_file():
            return {"host": host, "installed": False, "gitSha": None, "deployedAt": None, "error": "not installed"}
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            return {
                "host": host,
                "installed": True,
                "gitSha": data.get("gitSha"),
                "deployedAt": data.get("deployedAt"),
                "version": data.get("version"),
                "error": "",
            }
        except (OSError, ValueError) as exc:
            return {"host": host, "installed": False, "gitSha": None, "deployedAt": None, "error": str(exc)}

    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, "--", f"cat ~/{PLUGIN_REL}/manifest.json"]
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode != 0:
            return {
                "host": host,
                "installed": False,
                "gitSha": None,
                "deployedAt": None,
                "error": (proc.stderr or "unreachable or not installed").strip()[:200],
            }
        data = json.loads(proc.stdout)
        return {
            "host": host,
            "installed": True,
            "gitSha": data.get("gitSha"),
            "deployedAt": data.get("deployedAt"),
            "version": data.get("version"),
            "error": "",
        }
    except Exception as exc:
        return {"host": host, "installed": False, "gitSha": None, "deployedAt": None, "error": str(exc)[:200]}


def run_doctor(
    hosts: list[str],
    *,
    repo_root: Path = ROOT,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Compare installed ``gitSha`` across all hosts against local repo HEAD."""
    expected_sha = current_git_sha(repo_root)
    results = [read_host_manifest(h, home=home, runner=runner) for h in hosts]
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hosts", default="local", help="Comma-separated hosts, e.g. local,x13,p14")
    parser.add_argument("--dry-run", action="store_true", help="Print planned actions without modifying targets")
    parser.add_argument("--validate", action="store_true", help="Run omarchy plugin validate on each host")
    parser.add_argument("--no-restart", action="store_true", help="Skip shell plugin reload / restart")
    parser.add_argument("--doctor", action="store_true", help="Compare gitSha across hosts to detect version skew")
    parser.add_argument("--keep-backups", type=int, default=DEFAULT_KEEP_BACKUPS, help="Number of backups to keep")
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
    with tempfile.TemporaryDirectory(prefix="omapill-deploy-") as tmp:
        stage = build_stage(ROOT, Path(tmp) / ID, git_sha=git_sha, deployed_at=deployed_at)
        for host in hosts:
            res = deploy_host(
                host,
                stage,
                dry_run=args.dry_run,
                validate=args.validate,
                restart=not args.no_restart,
                keep_backups=args.keep_backups,
            )
            results.append(res)

    summary = {"gitSha": git_sha, "deployedAt": deployed_at, "dryRun": args.dry_run, "results": results}
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        for res in results:
            print(f"[{res['status']}] {res['host']} (gitSha={git_sha})")
            if args.dry_run:
                for cmd in res["commands"]:
                    print("  $", " ".join(shlex.quote(c) for c in cmd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
