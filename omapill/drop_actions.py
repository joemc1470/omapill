from __future__ import annotations

import asyncio
import errno
import mimetypes
import os
import re
import shutil
import struct
import tempfile
import threading
import time
import uuid
import zipfile
import zlib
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
_PNG_METADATA_CHUNKS = frozenset({b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME", b"dSIG"})
_PNG_SAFE_CHUNKS = frozenset({
    b"IHDR", b"PLTE", b"IDAT", b"IEND",
    b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"pHYs", b"sBIT", b"bKGD",
    b"acTL", b"fcTL", b"fdAT",
})
_JPEG_METADATA_MARKERS = frozenset(range(0xE1, 0xF0)) | {0xFE}
_JPEG_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
})
_WEBP_METADATA_CHUNKS = frozenset({b"EXIF", b"XMP "})
_WEBP_IMAGE_CHUNKS = frozenset({b"VP8 ", b"VP8L", b"ANMF"})
_ZIP_STREAM_CHUNK = 256 * 1024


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


def _publish_exclusive(
    staged_src: Path,
    dest_dir: Path,
    stem: str,
    ext: str,
    *,
    mode: int = 0o600,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Publish ``staged_src`` into ``dest_dir`` exclusively without overwriting files or following symlinks.

    Cross-filesystem fallback copies into a hidden private temp file on ``dest_dir``'s
    filesystem, checking ``cancel_event`` on every chunk, then atomically hard-links into the
    unique target filename so a cancelled worker NEVER leaves behind an archive or partial file.
    """
    if dest_dir.is_symlink():
        raise ValueError("Refusing to write drop output into a symlink directory")
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError()
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem).lstrip(".") or "omapill-output"
    os.chmod(staged_src, mode)

    candidates = [f"{safe_stem}{ext}"] + [f"{safe_stem}-{i}{ext}" for i in range(1, 100)]
    candidates.append(f"{safe_stem}-{uuid.uuid4().hex[:8]}{ext}")

    dest_tmp: Path | None = None
    try:
        for name in candidates:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError()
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
                # Cross-filesystem fallback: stage privately on dest_dir's filesystem first,
                # honoring cancel_event per chunk, then atomically link into target.
                if dest_tmp is None:
                    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".omapill-pub-", dir=str(dest_dir))
                    dest_tmp = Path(tmp_name)
                    os.chmod(dest_tmp, mode)
                    with os.fdopen(tmp_fd, "wb") as dst_fh, staged_src.open("rb") as src_fh:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise asyncio.CancelledError()
                            chunk = src_fh.read(256 * 1024)
                            if not chunk:
                                break
                            dst_fh.write(chunk)
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError()
                try:
                    os.link(dest_tmp, target)
                    return target
                except FileExistsError:
                    continue
                except OSError as link_exc:
                    if link_exc.errno not in (errno.EPERM, errno.EACCES, errno.EMLINK, errno.ENOTSUP):
                        raise
                    if cancel_event is not None and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
                    try:
                        with os.fdopen(fd, "wb") as dst_fh, dest_tmp.open("rb") as src_fh:
                            while True:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise asyncio.CancelledError()
                                chunk = src_fh.read(256 * 1024)
                                if not chunk:
                                    break
                                dst_fh.write(chunk)
                        return target
                    except BaseException:
                        try:
                            target.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise
    finally:
        if dest_tmp is not None:
            try:
                dest_tmp.unlink(missing_ok=True)
            except OSError:
                pass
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
    if not lookup("wl-copy"):
        raise RuntimeError("wl-copy is not installed")
    text = await runner("tesseract", str(resolved), "stdout", timeout=60)
    await runner("wl-copy", "--type", "text/plain;charset=utf-8", data=text.encode("utf-8"), timeout=10)
    return {"status": "ok", "path": str(resolved), "text": text, "chars": len(text), "copied": True}


def _parse_png(raw: bytes, *, strip: bool) -> bytes:
    """Strictly validate PNG signature, IHDR, per-chunk IEEE CRC32, IDAT, and IEND.

    When ``strip=True``, drops all ancillary metadata chunks and keeps only critical +
    safe rendering chunks. When ``strip=False``, rejects any remaining metadata chunks.
    """
    if not raw.startswith(_PNG_SIGNATURE):
        raise ValueError("Malformed PNG file: invalid signature")
    out = bytearray(raw[:8]) if strip else None
    pos = 8
    n = len(raw)
    chunk_index = 0
    saw_ihdr = False
    saw_iend = False
    idat_bytes = 0

    while pos < n:
        if pos + 12 > n:
            raise ValueError("Malformed PNG file: truncated chunk header")
        length = struct.unpack("!I", raw[pos:pos + 4])[0]
        ctype = raw[pos + 4:pos + 8]
        chunk_data_start = pos + 8
        chunk_data_end = chunk_data_start + length
        chunk_end = chunk_data_end + 4
        if chunk_end > n:
            raise ValueError("Malformed PNG file: truncated chunk payload")
        chunk_data = raw[chunk_data_start:chunk_data_end]
        stored_crc = struct.unpack("!I", raw[chunk_data_end:chunk_end])[0]
        expected_crc = zlib.crc32(ctype + chunk_data) & 0xFFFFFFFF
        if stored_crc != expected_crc:
            raise ValueError(f"Malformed PNG file: CRC mismatch in {ctype!r} chunk")

        if chunk_index == 0:
            if ctype != b"IHDR":
                raise ValueError("Malformed PNG file: first chunk must be IHDR")
            if length != 13:
                raise ValueError("Malformed PNG file: IHDR chunk must be exactly 13 bytes")
            width, height = struct.unpack("!II", chunk_data[:8])
            if width == 0 or height == 0:
                raise ValueError("Malformed PNG file: IHDR dimensions must be non-zero")
            saw_ihdr = True
        elif ctype == b"IHDR":
            raise ValueError("Malformed PNG file: duplicate IHDR chunk")
        elif ctype == b"IDAT":
            idat_bytes += length
        elif ctype == b"IEND":
            if length != 0:
                raise ValueError("Malformed PNG file: IEND chunk must have zero length")
            saw_iend = True

        is_ancillary = bool(ctype[0] & 0x20)
        is_forbidden_meta = (ctype in _PNG_METADATA_CHUNKS) or (is_ancillary and ctype not in _PNG_SAFE_CHUNKS)
        if strip:
            if not is_forbidden_meta:
                assert out is not None
                out.extend(raw[pos:chunk_end])
        else:
            if is_forbidden_meta:
                raise ValueError(f"Stripped PNG verification failed: metadata chunk {ctype!r} remains")

        pos = chunk_end
        chunk_index += 1
        if saw_iend:
            if pos != n:
                raise ValueError("Malformed PNG file: trailing data after IEND chunk")
            break

    if not saw_ihdr:
        raise ValueError("Malformed PNG file: missing IHDR chunk")
    if idat_bytes <= 0:
        raise ValueError("Malformed PNG file: missing non-empty IDAT image data")
    if not saw_iend:
        raise ValueError("Malformed PNG file: missing IEND chunk")
    return bytes(out) if out is not None else raw


def _parse_jpeg(raw: bytes, *, strip: bool) -> bytes:
    """Strictly parse a JPEG stream through all entropy-coded scans to EOI.

    Requires SOI, at least one SOF frame header, at least one SOS scan, and EOI.
    Strips (or rejects when ``strip=False``) ALL APP1..APP15 and COM segments both
    BEFORE and AFTER SOS (including multi-scan progressive JPEGs).
    """
    if len(raw) < 4 or not raw.startswith(b"\xff\xd8"):
        raise ValueError("Malformed JPEG file: missing SOI marker")
    out = bytearray(b"\xff\xd8") if strip else None
    pos = 2
    n = len(raw)
    saw_sof = False
    saw_sos = False
    saw_eoi = False

    while pos < n:
        if raw[pos] != 0xFF:
            raise ValueError("Malformed JPEG file: expected marker prefix 0xFF")
        while pos < n and raw[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise ValueError("Malformed JPEG file: truncated marker")
        marker = raw[pos]
        pos += 1

        if marker == 0xD9:  # EOI
            saw_eoi = True
            if out is not None:
                out.extend(b"\xff\xd9")
            if not strip and pos != n:
                raise ValueError("Stripped JPEG verification failed: trailing data after EOI")
            break

        if marker == 0xD8:
            raise ValueError("Malformed JPEG file: unexpected nested SOI marker")

        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            if out is not None:
                out.extend(bytes([0xFF, marker]))
            continue

        if pos + 2 > n:
            raise ValueError("Malformed JPEG file: truncated segment length")
        seg_len = struct.unpack("!H", raw[pos:pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise ValueError("Malformed JPEG file: invalid segment length")

        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 8:
                raise ValueError("Malformed JPEG file: invalid SOF frame header")
            saw_sof = True

        if marker == 0xDA:  # SOS: header followed by entropy-coded scan until next real marker
            if not saw_sof:
                raise ValueError("Malformed JPEG file: SOS before SOF frame header")
            if seg_len < 6:
                raise ValueError("Malformed JPEG file: invalid SOS header length")
            saw_sos = True
            header_end = pos + seg_len
            scan_pos = header_end
            next_marker_pos = -1
            while scan_pos < n:
                if raw[scan_pos] != 0xFF:
                    scan_pos += 1
                    continue
                ff_start = scan_pos
                while scan_pos < n and raw[scan_pos] == 0xFF:
                    scan_pos += 1
                if scan_pos >= n:
                    raise ValueError("Malformed JPEG file: truncated entropy-coded scan")
                code = raw[scan_pos]
                if code == 0x00 or (0xD0 <= code <= 0xD7):
                    # Byte-stuffed 0xFF or restart marker RST0..RST7 inside scan data.
                    scan_pos += 1
                    continue
                next_marker_pos = ff_start
                break
            if next_marker_pos < 0:
                raise ValueError("Malformed JPEG file: entropy scan missing terminating marker/EOI")
            if out is not None:
                out.extend(b"\xff\xda")
                out.extend(raw[pos:next_marker_pos])
            pos = next_marker_pos
            continue

        if marker in _JPEG_METADATA_MARKERS:
            if not strip:
                raise ValueError(f"Stripped JPEG verification failed: metadata marker 0x{marker:02x} remains")
        elif out is not None:
            out.extend(bytes([0xFF, marker]))
            out.extend(raw[pos:pos + seg_len])

        pos += seg_len

    if not saw_sof:
        raise ValueError("Malformed JPEG file: missing SOF frame header")
    if not saw_sos:
        raise ValueError("Malformed JPEG file: missing SOS scan")
    if not saw_eoi:
        raise ValueError("Malformed JPEG file: missing EOI marker")
    return bytes(out) if out is not None else raw


def _read_bounded_bytes(path: Path, max_bytes: int, label: str = "File") -> bytes:
    """Read at most ``max_bytes + 1`` bytes from ``path`` and fail closed if exceeded."""
    with path.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"{label} exceeds maximum size ({max_bytes} bytes)")
    return raw


def _verify_vp8_payload(payload: bytes) -> None:
    """Validate VP8 lossy keyframe header (min 10 bytes, keyframe bit, start code, non-zero dims)."""
    if len(payload) < 10:
        raise ValueError("Stripped WebP verification failed: truncated VP8 bitstream")
    if (payload[0] & 0x01) != 0:
        raise ValueError("Stripped WebP verification failed: VP8 frame is not a keyframe")
    if payload[3:6] != b"\x9d\x01\x2a":
        raise ValueError("Stripped WebP verification failed: invalid VP8 start code")
    width = struct.unpack("<H", payload[6:8])[0] & 0x3FFF
    height = struct.unpack("<H", payload[8:10])[0] & 0x3FFF
    if width <= 0 or height <= 0:
        raise ValueError("Stripped WebP verification failed: zero VP8 image dimensions")


def _verify_vp8l_payload(payload: bytes) -> None:
    """Validate VP8L lossless bitstream header (min 5 bytes, 0x2F signature, non-zero dims)."""
    if len(payload) < 5 or payload[0] != 0x2F:
        raise ValueError("Stripped WebP verification failed: invalid VP8L bitstream header")
    bits = struct.unpack("<I", payload[1:5])[0]
    width = (bits & 0x3FFF) + 1
    height = ((bits >> 14) & 0x3FFF) + 1
    if width <= 0 or height <= 0:
        raise ValueError("Stripped WebP verification failed: zero VP8L dimensions")


def _verify_anmf_payload(payload: bytes) -> None:
    """Validate ANMF animation frame header (16 bytes + non-zero dims + valid sub-bitstream)."""
    if len(payload) < 16:
        raise ValueError("Stripped WebP verification failed: truncated ANMF frame")
    w_minus_1 = payload[6] | (payload[7] << 8) | (payload[8] << 16)
    h_minus_1 = payload[9] | (payload[10] << 8) | (payload[11] << 16)
    if (w_minus_1 + 1) <= 0 or (h_minus_1 + 1) <= 0:
        raise ValueError("Stripped WebP verification failed: invalid ANMF dimensions")
    sub = payload[16:]
    pos = 0
    saw_sub = False
    while pos < len(sub):
        if pos + 8 > len(sub):
            raise ValueError("Stripped WebP verification failed: truncated ANMF sub-chunk")
        sfourcc = sub[pos:pos + 4]
        ssize = struct.unpack("<I", sub[pos + 4:pos + 8])[0]
        spadded = ssize + (ssize & 1)
        if pos + 8 + ssize > len(sub) or pos + 8 + spadded > len(sub):
            raise ValueError("Stripped WebP verification failed: truncated ANMF sub-chunk payload")
        spayload = sub[pos + 8:pos + 8 + ssize]
        if sfourcc in _WEBP_METADATA_CHUNKS:
            raise ValueError(f"Stripped WebP verification failed: ANMF metadata chunk {sfourcc!r} remains")
        if sfourcc == b"VP8 ":
            _verify_vp8_payload(spayload)
            saw_sub = True
        elif sfourcc == b"VP8L":
            _verify_vp8l_payload(spayload)
            saw_sub = True
        pos += 8 + spadded
    if not saw_sub:
        raise ValueError("Stripped WebP verification failed: ANMF frame missing VP8/VP8L bitstream")


def _verify_stripped_webp_bytes(data: bytes) -> None:
    """Parse a RIFF/WEBP container and confirm valid image bitstreams with zero EXIF or XMP chunks."""
    if len(data) < 12 or data[0:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("Stripped WebP verification failed: invalid RIFF/WEBP header")
    riff_size = struct.unpack("<I", data[4:8])[0]
    if riff_size + 8 != len(data):
        raise ValueError("Stripped WebP verification failed: RIFF container size mismatch")
    pos = 12
    n = len(data)
    saw_image = False
    while pos < n:
        if pos + 8 > n:
            raise ValueError("Stripped WebP verification failed: truncated RIFF chunk header")
        fourcc = data[pos:pos + 4]
        chunk_size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        padded = chunk_size + (chunk_size & 1)
        if pos + 8 + chunk_size > n or pos + 8 + padded > n:
            raise ValueError("Stripped WebP verification failed: truncated RIFF chunk payload")
        payload = data[pos + 8:pos + 8 + chunk_size]
        if fourcc in _WEBP_METADATA_CHUNKS:
            raise ValueError(f"Stripped WebP verification failed: metadata chunk {fourcc!r} remains")
        if fourcc == b"VP8X":
            if chunk_size < 10:
                raise ValueError("Stripped WebP verification failed: invalid VP8X chunk")
            flags = payload[0]
            if flags & 0x0C:  # bit 2 = XMP (0x04), bit 3 = EXIF (0x08)
                raise ValueError("Stripped WebP verification failed: VP8X EXIF/XMP flag remains set")
        if fourcc == b"VP8 ":
            _verify_vp8_payload(payload)
            saw_image = True
        elif fourcc == b"VP8L":
            _verify_vp8l_payload(payload)
            saw_image = True
        elif fourcc == b"ANMF":
            _verify_anmf_payload(payload)
            saw_image = True
        pos += 8 + padded
    if not saw_image:
        raise ValueError("Stripped WebP verification failed: missing WebP image bitstream chunk")


def _verify_stripped_image_bytes(data: bytes, ext: str) -> None:
    """Parse stripped PNG/JPEG/WebP output and confirm structure is valid with zero metadata."""
    ext_l = ext.lower()
    if ext_l == ".png":
        _parse_png(data, strip=False)
        return
    if ext_l in (".jpg", ".jpeg"):
        _parse_jpeg(data, strip=False)
        return
    if ext_l == ".webp":
        _verify_stripped_webp_bytes(data)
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
        cleaned = _parse_png(raw, strip=True)
        _verify_stripped_image_bytes(cleaned, ".png")
        return cleaned

    if ext in (".jpg", ".jpeg"):
        cleaned = _parse_jpeg(raw, strip=True)
        _verify_stripped_image_bytes(cleaned, ext)
        return cleaned

    raise ValueError(f"Unsupported image format: {ext}")


def _strip_stdlib_file(resolved: Path, staged_out: Path, ext: str) -> None:
    raw = _read_bounded_bytes(resolved, MAX_IMAGE_BYTES, "Image")
    cleaned = strip_image_metadata_bytes(raw, ext)
    staged_out.write_bytes(cleaned)


def _verify_and_publish_stripped_image(
    staged_out: Path,
    dest_dir: Path,
    stem: str,
    ext: str,
    cancel_event: threading.Event | None = None,
) -> tuple[Path, int]:
    """Read (strictly bounded), verify, and exclusively publish stripped image off the event loop."""
    if not staged_out.is_file():
        raise RuntimeError("Metadata stripping produced no output file")
    raw = _read_bounded_bytes(staged_out, MAX_IMAGE_BYTES, "Stripped image")
    if not raw:
        raise RuntimeError("Metadata stripping produced an empty output file")
    _verify_stripped_image_bytes(raw, ext)
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError()
    out_path = _publish_exclusive(staged_out, dest_dir, stem, ext, cancel_event=cancel_event)
    return out_path, len(raw)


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
    bytes_before = await asyncio.to_thread(lambda: resolved.stat().st_size)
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

    cancel_event = threading.Event()
    with tempfile.TemporaryDirectory(prefix="omapill-strip-") as tmp:
        os.chmod(tmp, 0o700)
        staged_out = Path(tmp) / f"clean{ext}"
        try:
            if magick_tool:
                await runner(magick_tool, str(resolved), "-strip", "-quality", str(q), str(staged_out), timeout=60)
                method = magick_tool
            elif exiftool_bin:
                await runner(exiftool_bin, "-all=", "-o", str(staged_out), "--", str(resolved), timeout=60)
                method = exiftool_bin
            else:
                await asyncio.to_thread(_strip_stdlib_file, resolved, staged_out, ext)
                method = "stdlib"

            publish_task = asyncio.create_task(
                asyncio.to_thread(
                    _verify_and_publish_stripped_image,
                    staged_out,
                    dest_dir,
                    f"{resolved.stem}-clean",
                    ext,
                    cancel_event,
                )
            )
            try:
                out_path, bytes_after = await publish_task
            except asyncio.CancelledError:
                cancel_event.set()
                try:
                    published = await asyncio.shield(publish_task)
                    if isinstance(published, tuple) and isinstance(published[0], Path):
                        published[0].unlink(missing_ok=True)
                except BaseException:
                    pass
                raise
        except asyncio.CancelledError:
            cancel_event.set()
            raise

    return {
        "status": "ok",
        "source": str(resolved),
        "output": str(out_path),
        "method": method,
        "bytesBefore": bytes_before,
        "bytesAfter": bytes_after,
    }


def _stage_zip_archive(
    resolved: list[Path],
    staged_zip: Path,
    max_total_bytes: int,
    cancel_event: threading.Event | None = None,
) -> None:
    """Stream validated local files into ``staged_zip``, enforcing actual streamed byte limit."""
    total_stat = sum(src.stat().st_size for src in resolved)
    if total_stat > max_total_bytes:
        raise ValueError(
            f"Selected files exceed maximum ZIP size ({max_total_bytes // (1024 * 1024)} MiB)"
        )

    streamed_bytes = 0
    used_names: dict[str, int] = {}
    with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src in resolved:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError()
            arcname = src.name
            count = used_names.get(arcname, 0)
            used_names[arcname] = count + 1
            if count > 0:
                arcname = f"{src.stem}-{count}{src.suffix}"
            zinfo = zipfile.ZipInfo.from_file(src, arcname=arcname)
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            with src.open("rb") as src_fh, zf.open(zinfo, "w") as dst_fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    chunk = src_fh.read(_ZIP_STREAM_CHUNK)
                    if not chunk:
                        break
                    streamed_bytes += len(chunk)
                    if streamed_bytes > max_total_bytes:
                        raise ValueError(
                            f"Selected files exceed maximum ZIP size ({max_total_bytes // (1024 * 1024)} MiB)"
                        )
                    dst_fh.write(chunk)


def create_zip_bundle(
    paths: list[str],
    *,
    output_dir: Path | None = None,
    archive_name: str | None = None,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Bundle multiple validated local files into an exclusive compressed ZIP archive (pure stdlib)."""
    resolved = validate_dropped_paths(paths)
    if len(resolved) < 2:
        raise ValueError("Zip bundle requires at least 2 files")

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
        _stage_zip_archive(resolved, staged_zip, max_total_bytes, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()
        return _publish_exclusive(staged_zip, target_dir, stem, ".zip", cancel_event=cancel_event)


async def zip_and_copy_paths(
    paths: list[str],
    *,
    output_dir: Path | None = None,
    archive_name: str | None = None,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    runner=run,
    which: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Create a ZIP bundle off the event loop (cancellation-safe) and copy its path to clipboard."""
    lookup = which or shutil.which
    resolved = validate_dropped_paths(paths)
    if len(resolved) < 2:
        raise ValueError("Zip bundle requires at least 2 files")
    if not lookup("wl-copy"):
        raise RuntimeError("wl-copy is not installed")

    if output_dir is not None:
        target_dir = Path(output_dir)
    else:
        downloads = Path.home() / "Downloads"
        target_dir = downloads if downloads.is_dir() else Path(tempfile.gettempdir())

    stamp = time.strftime("%Y%m%d-%H%M%S")
    raw_name = archive_name or f"omapill-bundle-{stamp}.zip"
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name)
    stem = safe_name[:-4] if safe_name.lower().endswith(".zip") else safe_name

    cancel_event = threading.Event()
    with tempfile.TemporaryDirectory(prefix="omapill-zip-") as tmp:
        os.chmod(tmp, 0o700)
        staged_zip = Path(tmp) / "bundle.zip"
        try:
            await asyncio.to_thread(
                _stage_zip_archive, resolved, staged_zip, max_total_bytes, cancel_event
            )
            # Separate guarded publication step: cancelled work NEVER publishes an archive.
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            publish_task = asyncio.create_task(
                asyncio.to_thread(
                    _publish_exclusive,
                    staged_zip,
                    target_dir,
                    stem,
                    ".zip",
                    cancel_event=cancel_event,
                )
            )
            try:
                zip_path = await publish_task
            except asyncio.CancelledError:
                cancel_event.set()
                try:
                    published = await asyncio.shield(publish_task)
                    if isinstance(published, Path):
                        published.unlink(missing_ok=True)
                except BaseException:
                    pass
                raise
        except asyncio.CancelledError:
            cancel_event.set()
            raise

    await runner("wl-copy", "--type", "text/plain;charset=utf-8", data=str(zip_path).encode("utf-8"), timeout=10)
    return {
        "status": "ok",
        "archive": str(zip_path),
        "count": len(resolved),
        "copied": True,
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
    await runner(binary, "--", *[str(p) for p in models], timeout=15, check=True)
    return {
        "status": "ok",
        "slicer": binary,
        "displayName": display,
        "files": [str(p) for p in models],
    }
