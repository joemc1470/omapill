from __future__ import annotations

import mimetypes
import os
import re
import shutil
import struct
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from .common import local_file, run

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
PRINT_3D_EXTENSIONS = frozenset({".stl", ".3mf", ".obj"})
VIDEO_CAPTURE_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm"})

DEFAULT_PINNED_TARGETS = ("x13", "p14", "iphone", "tower")
PEER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

SLICER_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("orca-slicer", "OrcaSlicer"),
    ("bambu-studio", "Bambu Studio"),
    ("prusa-slicer", "PrusaSlicer"),
)

MAX_DROP_FILES = 50


def is_media_capture_file(name: str) -> bool:
    """Match auto-captured screenshots and screen recordings by filename or path."""
    if not isinstance(name, str) or not name.strip():
        return False
    base = Path(name).name.lower()
    if base.startswith("screenshot-") and base.endswith(".png"):
        return True
    if base.startswith("recording-") and any(base.endswith(ext) for ext in VIDEO_CAPTURE_EXTENSIONS):
        return True
    return False


def validate_peer_name(peer: str) -> str:
    if not isinstance(peer, str) or not PEER_RE.fullmatch(peer.strip()):
        raise ValueError(f"Invalid Taildrop target peer: {peer!r}")
    return peer.strip()


def validate_dropped_paths(paths: list[str], *, max_files: int = MAX_DROP_FILES) -> list[Path]:
    """Validate every dropped path as an existing local regular file (no URLs or traversal tricks)."""
    if not isinstance(paths, (list, tuple)) or not paths:
        raise ValueError("At least one local file is required")
    if len(paths) > max_files:
        raise ValueError(f"Too many dropped files (max {max_files})")
    resolved: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Dropped file path must be a non-empty string")
        if "\x00" in raw or "\n" in raw or "\r" in raw:
            raise ValueError("Dropped file path contains forbidden control characters")
        path = local_file(raw.strip())
        if path not in seen:
            seen.add(path)
            resolved.append(path)
    return resolved


def normalize_pinned_targets(raw: Any = None) -> list[str]:
    if raw is None:
        return list(DEFAULT_PINNED_TARGETS)
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_PINNED_TARGETS)
    result: list[str] = []
    for item in raw[:12]:
        if isinstance(item, str) and PEER_RE.fullmatch(item.strip()):
            peer = item.strip()
            if peer not in result:
                result.append(peer)
    return result or list(DEFAULT_PINNED_TARGETS)


def detect_slicer(which: Callable[[str], str | None] | None = None) -> tuple[str, str] | None:
    """Return ``(binary_name, display_name)`` for the first installed 3D slicer, or None."""
    lookup = which or shutil.which
    for binary, display in SLICER_CANDIDATES:
        if lookup(binary):
            return binary, display
    return None


def classify_dropped_files(
    paths: list[str],
    *,
    pinned_targets: list[str] | tuple[str, ...] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Inspect dropped local files and return contextual smart DropZones actions."""
    lookup = which or shutil.which
    resolved = validate_dropped_paths(paths)
    targets = normalize_pinned_targets(pinned_targets)

    extensions = [p.suffix.lower() for p in resolved]
    mimes = [mimetypes.guess_type(p.name)[0] or "application/octet-stream" for p in resolved]

    all_images = all(ext in IMAGE_EXTENSIONS for ext in extensions)
    any_image = any(ext in IMAGE_EXTENSIONS for ext in extensions)
    any_3d = any(ext in PRINT_3D_EXTENSIONS for ext in extensions)
    all_3d = all(ext in PRINT_3D_EXTENSIONS for ext in extensions)
    multi = len(resolved) >= 2

    categories: list[str] = []
    if all_images:
        categories.append("image")
    elif any_image:
        categories.append("mixed-image")
    if all_3d or any_3d:
        categories.append("print3d")
    if multi:
        categories.append("multi")
    if not categories:
        categories.append("generic")

    actions: list[dict[str, Any]] = []

    # 1. Always: Multi-file Taildrop + pinned quick-targets
    actions.append({
        "id": "taildrop.send",
        "op": "drop.taildrop",
        "label": f"Taildrop ({len(resolved)} files)" if multi else "Taildrop",
        "icon": "send",
        "category": "taildrop",
        "multi": True,
        "args": {"peers": targets},
    })
    for peer in targets:
        actions.append({
            "id": f"taildrop.quick.{peer}",
            "op": "drop.taildrop",
            "label": f"Send to {peer.upper() if len(peer) <= 3 else peer.title()}",
            "icon": "devices",
            "category": "taildrop-quick",
            "multi": True,
            "args": {"peer": peer},
        })

    # 2. Images / Screenshots -> OCR + Strip EXIF & Compress
    if any_image:
        actions.append({
            "id": "image.ocr",
            "op": "drop.ocr",
            "label": "OCR to Clipboard",
            "icon": "document_scanner",
            "category": "image",
            "available": bool(lookup("tesseract")),
            "args": {},
        })
        actions.append({
            "id": "image.strip_compress",
            "op": "drop.strip_compress",
            "label": "Strip EXIF & Compress",
            "icon": "compress",
            "category": "image",
            "available": True,  # Pure-Python metadata stripper fallback always available
            "args": {},
        })

    # 3. Multiple files (len >= 2) -> Zip & Copy Path
    if multi:
        actions.append({
            "id": "multi.zip_copy",
            "op": "drop.zip_and_copy",
            "label": f"Zip {len(resolved)} Files & Copy Path",
            "icon": "folder_zip",
            "category": "multi",
            "available": True,
            "args": {},
        })

    # 4. 3D Print files (.stl, .3mf, .obj) -> Open in Slicer + Send to X13 + Upload to Printer
    if any_3d:
        slicer = detect_slicer(lookup)
        actions.append({
            "id": "print3d.open_slicer",
            "op": "drop.open_slicer",
            "label": f"Open in {slicer[1]}" if slicer else "Open in Slicer",
            "icon": "view_in_ar",
            "category": "print3d",
            "available": slicer is not None,
            "args": {"slicer": slicer[0] if slicer else ""},
        })
        actions.append({
            "id": "print3d.send_x13",
            "op": "drop.taildrop",
            "label": "Send to X13",
            "icon": "laptop",
            "category": "print3d",
            "available": True,
            "args": {"peer": "x13"},
        })
        actions.append({
            "id": "print3d.upload_printer",
            "op": "drop.upload_printer",
            "label": "Upload to Printer",
            "icon": "print",
            "category": "print3d",
            "available": True,
            "args": {},
        })

    return {
        "paths": [str(p) for p in resolved],
        "mimes": mimes,
        "count": len(resolved),
        "categories": categories,
        "pinnedTargets": targets,
        "actions": actions,
    }


async def send_taildrop_many(
    paths: list[str],
    peer: str,
    *,
    allowed_targets: set[str] | list[str] | None = None,
    runner=run,
    timeout: float = 600,
) -> dict[str, Any]:
    """Send ALL dropped files via ``tailscale file cp`` in one invocation."""
    resolved = validate_dropped_paths(paths)
    clean_peer = validate_peer_name(peer)
    if allowed_targets is not None and clean_peer not in set(allowed_targets):
        raise ValueError(f"Taildrop destination {clean_peer!r} is not available")
    args = ["tailscale", "file", "cp", "--", *[str(p) for p in resolved], f"{clean_peer}:"]
    await runner(*args, timeout=timeout)
    return {
        "status": "ok",
        "peer": clean_peer,
        "sent": [str(p) for p in resolved],
        "count": len(resolved),
    }


async def ocr_image_to_clipboard(
    path: str,
    *,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Run ``tesseract`` on a validated local image and copy recognized text via ``wl-copy``."""
    lookup = which or shutil.which
    resolved = validate_dropped_paths([path])[0]
    if resolved.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError("OCR requires an image file (.png, .jpg, .jpeg, .webp)")
    if not lookup("tesseract"):
        raise RuntimeError("tesseract is not installed")
    # Pass resolved absolute path (starts with '/') and '--' safety guard where supported.
    text = await runner("tesseract", str(resolved), "stdout", timeout=60)
    if lookup("wl-copy"):
        await runner("wl-copy", "--type", "text/plain;charset=utf-8", data=text.encode("utf-8"), timeout=10)
    return {"status": "ok", "path": str(resolved), "text": text, "chars": len(text)}


def strip_image_metadata_bytes(data: bytes, suffix: str) -> bytes:
    """Pure-stdlib EXIF/metadata stripper fallback for PNG and JPEG images."""
    ext = suffix.lower()
    if ext == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        # Strip ancillary metadata chunks (eXIf, tEXt, zTXt, iTXt, tIME) while preserving image chunks.
        strip_types = {b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME"}
        out = bytearray(data[:8])
        pos = 8
        n = len(data)
        while pos + 12 <= n:
            length = struct.unpack("!I", data[pos:pos + 4])[0]
            ctype = data[pos + 4:pos + 8]
            chunk_end = pos + 12 + length
            if chunk_end > n:
                return data
            if ctype not in strip_types:
                out.extend(data[pos:chunk_end])
            pos = chunk_end
            if ctype == b"IEND":
                break
        return bytes(out)

    if ext in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8"):
        # Strip APP1..APP15 (EXIF/XMP/IPTC/ICC) and COM segments while keeping SOS payload intact.
        out = bytearray(b"\xff\xd8")
        pos = 2
        n = len(data)
        while pos + 2 <= n:
            if data[pos] != 0xFF:
                return data
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1
            if marker == 0xDA:  # SOS: rest of stream is entropy-coded image data through EOI
                out.extend(b"\xff\xda")
                out.extend(data[pos:])
                return bytes(out)
            if marker == 0xD9:  # EOI
                out.extend(b"\xff\xd9")
                return bytes(out)
            if 0xD0 <= marker <= 0xD7 or marker == 0x01:
                out.extend(bytes([0xFF, marker]))
                continue
            if pos + 2 > n:
                return data
            seg_len = struct.unpack("!H", data[pos:pos + 2])[0]
            if seg_len < 2 or pos + seg_len > n:
                return data
            # Keep APP0 (JFIF, 0xE0); drop APP1..APP15 (0xE1..0xEF) and COM (0xFE)
            if not ((0xE1 <= marker <= 0xEF) or marker == 0xFE):
                out.extend(bytes([0xFF, marker]))
                out.extend(data[pos:pos + seg_len])
            pos += seg_len
        return bytes(out)

    return data


async def strip_exif_and_compress(
    path: str,
    *,
    output_dir: Path | None = None,
    quality: int = 85,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Strip EXIF/metadata and compress an image into a new clean sibling/output file."""
    lookup = which or shutil.which
    resolved = validate_dropped_paths([path])[0]
    ext = resolved.suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        raise ValueError("Strip EXIF & Compress requires an image file (.png, .jpg, .jpeg, .webp)")
    q = max(30, min(98, int(quality)))
    dest_dir = Path(output_dir) if output_dir is not None else resolved.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / f"{resolved.stem}-clean{ext}"

    tool = "magick" if lookup("magick") else ("convert" if lookup("convert") else None)
    if tool:
        await runner(tool, str(resolved), "-strip", "-quality", str(q), str(out_path), timeout=60)
        method = tool
    else:
        cleaned = strip_image_metadata_bytes(resolved.read_bytes(), ext)
        out_path.write_bytes(cleaned)
        method = "stdlib"

    return {
        "status": "ok",
        "source": str(resolved),
        "output": str(out_path),
        "method": method,
        "bytesBefore": resolved.stat().st_size,
        "bytesAfter": out_path.stat().st_size,
    }


def create_zip_bundle(
    paths: list[str],
    *,
    output_dir: Path | None = None,
    archive_name: str | None = None,
) -> Path:
    """Bundle multiple validated local files into a compressed ZIP archive (pure stdlib)."""
    resolved = validate_dropped_paths(paths)
    if len(resolved) < 2:
        raise ValueError("Zip bundle requires at least 2 files")

    if output_dir is not None:
        target_dir = Path(output_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
    else:
        downloads = Path.home() / "Downloads"
        target_dir = downloads if downloads.is_dir() else Path(tempfile.gettempdir())

    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", archive_name or f"omapill-bundle-{stamp}.zip")
    if not safe_name.endswith(".zip"):
        safe_name += ".zip"
    zip_path = target_dir / safe_name

    used_names: dict[str, int] = {}
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src in resolved:
            arcname = src.name
            count = used_names.get(arcname, 0)
            used_names[arcname] = count + 1
            if count > 0:
                arcname = f"{src.stem}-{count}{src.suffix}"
            zf.write(src, arcname=arcname)
    return zip_path


async def zip_and_copy_paths(
    paths: list[str],
    *,
    output_dir: Path | None = None,
    archive_name: str | None = None,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Create a ZIP bundle of dropped files and copy its path to the Wayland clipboard."""
    lookup = which or shutil.which
    zip_path = create_zip_bundle(paths, output_dir=output_dir, archive_name=archive_name)
    copied = False
    if lookup("wl-copy"):
        await runner("wl-copy", "--type", "text/plain;charset=utf-8", data=str(zip_path).encode("utf-8"), timeout=10)
        copied = True
    return {
        "status": "ok",
        "archive": str(zip_path),
        "count": len(paths),
        "copied": copied,
    }


async def open_in_slicer(
    paths: list[str],
    *,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Open 3D print model(s) in the first installed slicer (OrcaSlicer / Bambu Studio / PrusaSlicer)."""
    lookup = which or shutil.which
    resolved = validate_dropped_paths(paths)
    models = [p for p in resolved if p.suffix.lower() in PRINT_3D_EXTENSIONS]
    if not models:
        raise ValueError("No 3D print files (.stl, .3mf, .obj) found")
    slicer = detect_slicer(lookup)
    if slicer is None:
        raise RuntimeError("No supported slicer found (orca-slicer, bambu-studio, prusa-slicer)")
    binary, display = slicer
    await runner(binary, "--", *[str(p) for p in models], timeout=15, check=False)
    return {
        "status": "ok",
        "slicer": binary,
        "displayName": display,
        "files": [str(p) for p in models],
    }
