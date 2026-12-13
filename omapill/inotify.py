"""Pure-Python Linux inotify asyncio watcher using ctypes + libc (zero external deps)."""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import errno
import os
import struct
from pathlib import Path
from typing import Callable

# Linux inotify constants (<sys/inotify.h>)
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_IGNORED = 0x00008000
IN_Q_OVERFLOW = 0x00004000

DEFAULT_MASK = (
    IN_MODIFY
    | IN_CLOSE_WRITE
    | IN_MOVED_FROM
    | IN_MOVED_TO
    | IN_CREATE
    | IN_DELETE
    | IN_DELETE_SELF
    | IN_MOVE_SELF
)

IN_NONBLOCK = getattr(os, "O_NONBLOCK", 0x00000800)
IN_CLOEXEC = getattr(os, "O_CLOEXEC", 0x00080000)

_EVENT_HEADER = struct.Struct("=iIII")


def _load_libc():
    for candidate in ("libc.so.6", ctypes.util.find_library("c")):
        if not candidate:
            continue
        try:
            lib = ctypes.CDLL(candidate, use_errno=True)
            if all(hasattr(lib, fn) for fn in ("inotify_init1", "inotify_add_watch", "inotify_rm_watch")):
                lib.inotify_init1.argtypes = [ctypes.c_int]
                lib.inotify_init1.restype = ctypes.c_int
                lib.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
                lib.inotify_add_watch.restype = ctypes.c_int
                lib.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
                lib.inotify_rm_watch.restype = ctypes.c_int
                return lib
        except OSError:
            continue
    return None


class InotifyWatcher:
    """Asyncio-integrated Linux inotify watcher with graceful fallback when unavailable."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None):
        self._libc = _load_libc()
        self._fd = -1
        self._loop = loop
        self._reader_attached = False
        self._wd_to_callbacks: dict[int, list[tuple[Path, Callable[[Path, int, str], None]]]] = {}
        self._path_to_wd: dict[Path, int] = {}
        if self._libc is not None:
            fd = int(self._libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC))
            if fd >= 0:
                self._fd = fd
                if self._loop is None:
                    try:
                        self._loop = asyncio.get_running_loop()
                    except RuntimeError:
                        self._loop = None
                if self._loop is not None:
                    try:
                        self._loop.add_reader(self._fd, self._on_readable)
                        self._reader_attached = True
                    except (NotImplementedError, RuntimeError):
                        self.close()

    @property
    def available(self) -> bool:
        return self._fd >= 0

    def attach(self, loop: asyncio.AbstractEventLoop) -> bool:
        """Attach to an asyncio loop if initialized before the loop started."""
        if not self.available:
            return False
        if self._reader_attached:
            return True
        self._loop = loop
        try:
            self._loop.add_reader(self._fd, self._on_readable)
            self._reader_attached = True
            return True
        except (NotImplementedError, RuntimeError):
            self.close()
            return False

    def watch(self, path: Path | str, callback: Callable[[Path, int, str], None], mask: int = DEFAULT_MASK) -> bool:
        """Watch an existing directory or file. Returns True on success, False otherwise."""
        if not self.available:
            return False
        target = Path(path)
        if not target.exists():
            return False
        raw = os.fsencode(str(target))
        wd = int(self._libc.inotify_add_watch(self._fd, raw, mask))
        if wd < 0:
            return False
        old_wd = self._path_to_wd.get(target)
        if old_wd is not None and old_wd != wd:
            self._drop_path_from_wd(old_wd, target)
        self._path_to_wd[target] = wd
        entries = self._wd_to_callbacks.setdefault(wd, [])
        # Replace any existing callback for the exact same path to keep idempotent.
        entries[:] = [(p, cb) for p, cb in entries if p != target]
        entries.append((target, callback))
        return True

    def watch_target(
        self,
        path: Path | str,
        callback: Callable[[Path, int, str], None],
        mask: int = DEFAULT_MASK,
    ) -> bool:
        """Watch path if it exists, otherwise watch its nearest existing parent directory."""
        target = Path(path)
        if target.exists():
            return self.watch(target, callback, mask=mask)
        parent = target.parent
        while parent != parent.parent and not parent.exists():
            parent = parent.parent
        if parent.exists():
            return self.watch(parent, callback, mask=mask)
        return False

    def _drop_path_from_wd(self, wd: int, target: Path) -> None:
        entries = self._wd_to_callbacks.get(wd)
        if not entries:
            return
        entries[:] = [(p, cb) for p, cb in entries if p != target]
        if not entries:
            self._wd_to_callbacks.pop(wd, None)
            if self.available:
                self._libc.inotify_rm_watch(self._fd, wd)

    def unwatch(self, path: Path | str) -> None:
        target = Path(path)
        wd = self._path_to_wd.pop(target, None)
        if wd is not None:
            self._drop_path_from_wd(wd, target)

    def _on_readable(self) -> None:
        if self._fd < 0:
            return
        chunks: list[bytes] = []
        while True:
            try:
                data = os.read(self._fd, 65536)
                if not data:
                    break
                chunks.append(data)
            except BlockingIOError:
                break
            except OSError as error:
                if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                break
        if not chunks:
            return
        buf = b"".join(chunks)
        offset = 0
        total = len(buf)
        while offset + _EVENT_HEADER.size <= total:
            wd, mask, _cookie, length = _EVENT_HEADER.unpack_from(buf, offset)
            offset += _EVENT_HEADER.size
            if offset + length > total:
                break
            raw_name = buf[offset : offset + length].rstrip(b"\x00")
            offset += length
            name = os.fsdecode(raw_name) if raw_name else ""
            if mask & IN_IGNORED:
                entries = self._wd_to_callbacks.pop(wd, [])
                for p, _ in entries:
                    if self._path_to_wd.get(p) == wd:
                        self._path_to_wd.pop(p, None)
                continue
            for watched_path, callback in list(self._wd_to_callbacks.get(wd, ())):
                try:
                    callback(watched_path, mask, name)
                except Exception:
                    pass

    def close(self) -> None:
        if self._fd >= 0:
            if self._reader_attached and self._loop is not None:
                try:
                    self._loop.remove_reader(self._fd)
                except Exception:
                    pass
            self._reader_attached = False
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = -1
        self._wd_to_callbacks.clear()
        self._path_to_wd.clear()

    def __enter__(self) -> InotifyWatcher:
        return self

    def __exit__(self, *args) -> None:
        self.close()
