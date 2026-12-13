from __future__ import annotations

import asyncio
import errno
import mimetypes
import os
import re
import shutil
import struct
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable

from .common import local_file, run

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
STDLIB_STRIP_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})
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
MAX_ZIP_TOTAL_BYTES = 256 * 1024 * 1024  # 256 MiB aggregate cap
MAX_IMAGE_BYTES = 50 * 1024 * 1024       # 50 MiB per-image cap

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_METADATA_CHUNKS = frozenset({b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME"})
_JPEG_METADATA_MARKERS = frozenset(range(0xE1, 0xF0)) | {0xFE}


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


def _has_external_strip_tool(lookup: Callable[[str], str | None]) -> bool:
    return bool(lookup("magick") or lookup("convert") or lookup("exiftool"))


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
    any_strip_supported = any(ext in STDLIB_STRIP_EXTENSIONS for ext in extensions) or (
        any_image and _has_external_strip_tool(lookup)
    )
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
            "available": bool(any_strip_supported),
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

    # 4. 3D Print files (.stl, .3mf, .obj) -> Open in Slicer + Send to X13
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

    return {
        "paths": [str(p) for p in resolved],
        "mimes": mimes,
        "count": len(resolved),
        "categories": categories,
        "pinnedTargets": targets,
        "actions": actions,
    }


def _publish_exclusive(staged_src: Path, dest_dir: Path, stem: str, ext: str, *, mode: int = 0o600) -> Path:
    """Publish ``staged_src`` into ``dest_dir`` exclusively without overwriting files or following symlinks."""
    if dest_dir.is_symlink():
        raise ValueError("Refusing to write drop output into a symlink directory")
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem).lstrip(".") or "omapill-output"
    os.chmod(staged_src, mode)

    candidates = [f"{safe_stem}{ext}"] + [f"{safe_stem}-{i}{ext}" for i in range(1, 100)]
    candidates.append(f"{safe_stem}-{uuid.uuid4().hex[:8]}{ext}")

    for name in candidates:
        target = dest_dir / name
        try:
            # Hard-link fails with FileExistsError if target exists (including dangling symlinks).
            os.link(staged_src, target)
            return target
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK, errno.ENOTSUP):
                raise
            # Cross-filesystem fallback: open exclusively with O_CREAT | O_EXCL | O_NOFOLLOW.
            try:
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
            except FileExistsError:
                continue
            try:
                with os.fdopen(fd, "wb") as dst_fh, staged_src.open("rb") as src_fh:
                    shutil.copyfileobj(src_fh, dst_fh, 1024 * 1024)
                return target
            except Exception:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
    raise RuntimeError("Could not allocate a unique destination filename")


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
    text = await runner("tesseract", str(resolved), "stdout", timeout=60)
    if lookup("wl-copy"):
        await runner("wl-copy", "--type", "text/plain;charset=utf-8", data=text.encode("utf-8"), timeout=10)
    return {"status": "ok", "path": str(resolved), "text": text, "chars": len(text)}


def _verify_stripped_image_bytes(data: bytes, ext: str) -> None:
    """Parse stripped PNG/JPEG output and confirm structure is valid with zero metadata chunks/segments."""
    if ext == ".png":
        if not data.startswith(_PNG_SIGNATURE):
            raise ValueError("Stripped PNG verification failed: invalid signature")
        pos = 8
        n = len(data)
        saw_ihdr = False
        saw_iend = False
        while pos < n:
            if pos + 12 > n:
                raise ValueError("Stripped PNG verification failed: truncated chunk")
            length = struct.unpack("!I", data[pos:pos + 4])[0]
            ctype = data[pos + 4:pos + 8]
            chunk_end = pos + 12 + length
            if chunk_end > n:
                raise ValueError("Stripped PNG verification failed: chunk exceeds length")
            if ctype in _PNG_METADATA_CHUNKS:
                raise ValueError(f"Stripped PNG verification failed: metadata chunk {ctype!r} remains")
            if ctype == b"IHDR":
                saw_ihdr = True
            elif ctype == b"IEND":
                saw_iend = True
                pos = chunk_end
                break
            pos = chunk_end
        if not saw_ihdr or not saw_iend:
            raise ValueError("Stripped PNG verification failed: missing IHDR or IEND")
        return

    if ext in (".jpg", ".jpeg"):
        if not data.startswith(b"\xff\xd8"):
            raise ValueError("Stripped JPEG verification failed: invalid SOI")
        pos = 2
        n = len(data)
        saw_scan_or_end = False
        while pos + 2 <= n:
            if data[pos] != 0xFF:
                raise ValueError("Stripped JPEG verification failed: unexpected marker byte")
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1
            if marker == 0xDA:  # SOS
                saw_scan_or_end = True
                break
            if marker == 0xD9:  # EOI
                saw_scan_or_end = True
                break
            if 0xD0 <= marker <= 0xD7 or marker == 0x01:
                continue
            if pos + 2 > n:
                raise ValueError("Stripped JPEG verification failed: truncated segment header")
            seg_len = struct.unpack("!H", data[pos:pos + 2])[0]
            if seg_len < 2 or pos + seg_len > n:
                raise ValueError("Stripped JPEG verification failed: invalid segment length")
            if marker in _JPEG_METADATA_MARKERS:
                raise ValueError(f"Stripped JPEG verification failed: metadata marker 0x{marker:02x} remains")
            pos += seg_len
        if not saw_scan_or_end:
            raise ValueError("Stripped JPEG verification failed: truncated JPEG stream")
        return

    raise ValueError(f"Cannot verify stripped metadata for unsupported format: {ext}")


def strip_image_metadata_bytes(data: bytes, suffix: str) -> bytes:
    """Fail-closed pure-stdlib EXIF/metadata stripper for PNG and JPEG images.

    Raises ``ValueError`` for unsupported formats (such as WebP without external tools)
    or malformed/truncated PNG/JPEG inputs — never silently returns unstripped bytes.
    """
    ext = suffix.lower()
    if ext not in STDLIB_STRIP_EXTENSIONS:
        raise ValueError(
            f"Cannot strip metadata from {ext} without exiftool or ImageMagick (magick/convert)"
        )
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("Image data is empty")
    raw = bytes(data)

    if ext == ".png":
        if not raw.startswith(_PNG_SIGNATURE):
            raise ValueError("Malformed PNG file: missing PNG signature")
        out = bytearray(raw[:8])
        pos = 8
        n = len(raw)
        saw_ihdr = False
        saw_iend = False
        while pos < n:
            if pos + 12 > n:
                raise ValueError("Malformed PNG file: truncated chunk header")
            length = struct.unpack("!I", raw[pos:pos + 4])[0]
            ctype = raw[pos + 4:pos + 8]
            chunk_end = pos + 12 + length
            if chunk_end > n:
                raise ValueError("Malformed PNG file: truncated chunk payload")
            if ctype == b"IHDR":
                saw_ihdr = True
            if ctype not in _PNG_METADATA_CHUNKS:
                out.extend(raw[pos:chunk_end])
            pos = chunk_end
            if ctype == b"IEND":
                saw_iend = True
                break
        if not saw_ihdr or not saw_iend:
            raise ValueError("Malformed PNG file: missing IHDR or IEND chunk")
        cleaned = bytes(out)
        _verify_stripped_image_bytes(cleaned, ".png")
        return cleaned

    if ext in (".jpg", ".jpeg"):
        if not raw.startswith(b"\xff\xd8"):
            raise ValueError("Malformed JPEG file: missing SOI marker")
        out = bytearray(b"\xff\xd8")
        pos = 2
        n = len(raw)
        saw_scan_or_end = False
        while pos + 2 <= n:
            if raw[pos] != 0xFF:
                raise ValueError("Malformed JPEG file: expected marker prefix 0xFF")
            while pos < n and raw[pos] == 0xFF:
                pos += 1
            if pos >= n:
                raise ValueError("Malformed JPEG file: truncated marker")
            marker = raw[pos]
            pos += 1
            if marker == 0xDA:  # SOS: rest of stream is entropy-coded image data through EOI
                out.extend(b"\xff\xda")
                out.extend(raw[pos:])
                saw_scan_or_end = True
                break
            if marker == 0xD9:  # EOI
                out.extend(b"\xff\xd9")
                saw_scan_or_end = True
                break
            if 0xD0 <= marker <= 0xD7 or marker == 0x01:
                out.extend(bytes([0xFF, marker]))
                continue
            if pos + 2 > n:
                raise ValueError("Malformed JPEG file: truncated segment length")
            seg_len = struct.unpack("!H", raw[pos:pos + 2])[0]
            if seg_len < 2 or pos + seg_len > n:
                raise ValueError("Malformed JPEG file: invalid segment length")
            if marker not in _JPEG_METADATA_MARKERS:
                out.extend(bytes([0xFF, marker]))
                out.extend(raw[pos:pos + seg_len])
            pos += seg_len
        if not saw_scan_or_end:
            raise ValueError("Malformed JPEG file: missing SOS or EOI marker")
        cleaned = bytes(out)
        _verify_stripped_image_bytes(cleaned, ext)
        return cleaned

    raise ValueError(f"Unsupported image format: {ext}")


def _strip_stdlib_file(resolved: Path, staged_out: Path, ext: str) -> None:
    raw = resolved.read_bytes()
    cleaned = strip_image_metadata_bytes(raw, ext)
    staged_out.write_bytes(cleaned)


async def strip_exif_and_compress(
    path: str,
    *,
    output_dir: Path | None = None,
    quality: int = 85,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Strip EXIF/metadata and compress an image into an exclusive, non-overwriting output file."""
    lookup = which or shutil.which
    resolved = validate_dropped_paths([path])[0]
    ext = resolved.suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        raise ValueError("Strip EXIF & Compress requires an image file (.png, .jpg, .jpeg, .webp)")
    bytes_before = resolved.stat().st_size
    if bytes_before > MAX_IMAGE_BYTES:
        raise ValueError(f"Image exceeds maximum size ({MAX_IMAGE_BYTES // (1024 * 1024)} MiB)")
    q = max(30, min(98, int(quality)))
    dest_dir = Path(output_dir) if output_dir is not None else resolved.parent

    magick_tool = "magick" if lookup("magick") else ("convert" if lookup("convert") else None)
    exiftool_bin = "exiftool" if (not magick_tool and lookup("exiftool")) else None

    if not magick_tool and not exiftool_bin and ext not in STDLIB_STRIP_EXTENSIONS:
        raise ValueError(
            f"Cannot strip metadata from {ext} without exiftool or ImageMagick (magick/convert)"
        )

    with tempfile.TemporaryDirectory(prefix="omapill-strip-") as tmp:
        os.chmod(tmp, 0o700)
        staged_out = Path(tmp) / f"clean{ext}"
        if magick_tool:
            await runner(magick_tool, str(resolved), "-strip", "-quality", str(q), str(staged_out), timeout=60)
            method = magick_tool
        elif exiftool_bin:
            await runner(exiftool_bin, "-all=", "-o", str(staged_out), "--", str(resolved), timeout=60)
            method = exiftool_bin
        else:
            await asyncio.to_thread(_strip_stdlib_file, resolved, staged_out, ext)
            method = "stdlib"

        if not staged_out.is_file() or staged_out.stat().st_size == 0:
            raise RuntimeError("Metadata stripping produced no output file")
        if ext in STDLIB_STRIP_EXTENSIONS:
            await asyncio.to_thread(_verify_stripped_image_bytes, staged_out.read_bytes(), ext)

        out_path = await asyncio.to_thread(
            _publish_exclusive, staged_out, dest_dir, f"{resolved.stem}-clean", ext
        )

    return {
        "status": "ok",
        "source": str(resolved),
        "output": str(out_path),
        "method": method,
        "bytesBefore": bytes_before,
        "bytesAfter": out_path.stat().st_size,
    }


def create_zip_bundle(
    paths: list[str],
    *,
    output_dir: Path | None = None,
    archive_name: str | None = None,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
) -> Path:
    """Bundle multiple validated local files into an exclusive compressed ZIP archive (pure stdlib)."""
    resolved = validate_dropped_paths(paths)
    if len(resolved) < 2:
        raise ValueError("Zip bundle requires at least 2 files")

    total_bytes = sum(src.stat().st_size for src in resolved)
    if total_bytes > max_total_bytes:
        raise ValueError(
            f"Selected files exceed maximum ZIP size ({max_total_bytes // (1024 * 1024)} MiB)"
        )

    if output_dir is not None:
        target_dir = Path(output_dir)
    else:
        downloads = Path.home() / "Downloads"
        target_dir = downloads if downloads.is_dir() else Path(tempfile.gettempdir())

    stamp = time.strftime("%Y%m%d-%H%M%S")
    raw_name = archive_name or f"omapill-bundle-{stamp}.zip"
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name)
    stem = safe_name[:-4] if safe_name.lower().endswith(".zip") else safe_name

    with tempfile.TemporaryDirectory(prefix="omapill-zip-") as tmp:
        os.chmod(tmp, 0o700)
        staged_zip = Path(tmp) / "bundle.zip"
        used_names: dict[str, int] = {}
        with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for src in resolved:
                arcname = src.name
                count = used_names.get(arcname, 0)
                used_names[arcname] = count + 1
                if count > 0:
                    arcname = f"{src.stem}-{count}{src.suffix}"
                zf.write(src, arcname=arcname)
        return _publish_exclusive(staged_zip, target_dir, stem, ".zip")


async def zip_and_copy_paths(
    paths: list[str],
    *,
    output_dir: Path | None = None,
    archive_name: str | None = None,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Create a ZIP bundle off the event loop and copy its path to the Wayland clipboard."""
    lookup = which or shutil.which
    zip_path = await asyncio.to_thread(
        create_zip_bundle, paths, output_dir=output_dir, archive_name=archive_name
    )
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
