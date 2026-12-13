"""Pure-Python Linux inotify asyncio watcher using ctypes + libc (zero external deps)."""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import dataclasses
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


@dataclasses.dataclass
class _TargetSpec:
    target: Path
    callback: Callable[[Path, int, str], None]
    mask: int
    is_dir: bool
    watched_path: Path | None = None
    watched_inode: tuple[int, int] | None = None
    filter_name: str | None = None
    wd: int | None = None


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


def _nearest_existing_dir(path: Path) -> Path | None:
    cur = path
    while True:
        if cur.is_dir():
            return cur
        if cur == cur.parent:
            return None
        cur = cur.parent


class InotifyWatcher:
    """Asyncio-integrated Linux inotify watcher with parent-directory file watching,
    ancestor watch promotion, IN_IGNORED re-arming, and IN_Q_OVERFLOW recovery."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop | None = None,
        *,
        on_overflow: Callable[[], None] | None = None,
    ):
        self._libc = _load_libc()
        self._fd = -1
        self._loop = loop
        self._on_overflow = on_overflow
        self._reader_attached = False
        # Direct watches registered via watch() (e.g. sysfs files or dirs)
        self._wd_to_callbacks: dict[int, list[tuple[Path, Callable[[Path, int, str], None], str | None]]] = {}
        self._path_to_wd: dict[Path, int] = {}
        # Managed logical targets registered via watch_target()
        self._targets: dict[Path, _TargetSpec] = {}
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

    def _add_raw_watch(
        self,
        key_path: Path,
        watch_path: Path,
        callback: Callable[[Path, int, str], None],
        mask: int,
        filter_name: str | None = None,
    ) -> int:
        if not self.available or not watch_path.exists():
            return -1
        raw = os.fsencode(str(watch_path))
        wd = int(self._libc.inotify_add_watch(self._fd, raw, mask))
        if wd < 0:
            return -1
        old_wd = self._path_to_wd.get(key_path)
        if old_wd is not None and old_wd != wd:
            self._drop_path_from_wd(old_wd, key_path)
        self._path_to_wd[key_path] = wd
        entries = self._wd_to_callbacks.setdefault(wd, [])
        entries[:] = [(p, cb, fn) for p, cb, fn in entries if p != key_path]
        entries.append((key_path, callback, filter_name))
        return wd

    def watch(self, path: Path | str, callback: Callable[[Path, int, str], None], mask: int = DEFAULT_MASK) -> bool:
        """Watch an existing directory or file directly. Returns True on success."""
        if not self.available:
            return False
        target = Path(path)
        if not target.exists():
            return False
        wd = self._add_raw_watch(target, target, callback, mask, filter_name=None)
        return wd >= 0

    def _arm_target(self, spec: _TargetSpec, *, force: bool = False) -> bool:
        """Attach or promote a managed target watch.

        - File targets watch their parent directory (filtering events by filename) so atomic
          ``os.replace()`` never loses the watch on ``IN_IGNORED``.
        - Directory targets watch the directory directly once it exists.
        - Missing directories fall back to the nearest existing ancestor and auto-promote
          when child directories appear.
        - Detects inode replacement (e.g. moved/replaced directories) and re-arms on the new inode.
        """
        if not self.available:
            return False
        desired_dir = spec.target if spec.is_dir else spec.target.parent
        if desired_dir.is_dir():
            watch_dir = desired_dir
            filter_name = None if spec.is_dir else spec.target.name
        else:
            watch_dir = _nearest_existing_dir(desired_dir)
            if watch_dir is None:
                return False
            filter_name = None  # ancestor watch needs create/move events to promote

        try:
            st = watch_dir.stat()
            cur_inode: tuple[int, int] | None = (st.st_dev, st.st_ino)
        except OSError:
            return False

        if (
            not force
            and spec.wd is not None
            and spec.watched_path == watch_dir
            and spec.filter_name == filter_name
            and spec.watched_inode == cur_inode
        ):
            return True

        old_wd = spec.wd
        if old_wd is not None and (force or spec.watched_inode != cur_inode):
            spec.wd = None
            spec.watched_path = None
            spec.watched_inode = None
            if self._path_to_wd.get(spec.target) == old_wd:
                self._path_to_wd.pop(spec.target, None)
            self._drop_path_from_wd(old_wd, spec.target)

        wd = self._add_raw_watch(spec.target, watch_dir, spec.callback, spec.mask, filter_name=filter_name)
        if wd < 0:
            return False
        spec.watched_path = watch_dir
        spec.watched_inode = cur_inode
        spec.filter_name = filter_name
        spec.wd = wd
        return True

    def rebuild_all_watches(self) -> None:
        """Rebuild all managed target watches (used after IN_Q_OVERFLOW or directory moves)."""
        if not self.available:
            return
        for spec in list(self._targets.values()):
            self._arm_target(spec, force=True)

    def watch_target(
        self,
        path: Path | str,
        callback: Callable[[Path, int, str], None],
        mask: int = DEFAULT_MASK,
        *,
        is_dir: bool | None = None,
    ) -> bool:
        """Watch a target directory or file resiliently across atomic replace and creation."""
        if not self.available:
            return False
        target = Path(path)
        if is_dir is None:
            if target.is_dir():
                target_is_dir = True
            elif target.is_file():
                target_is_dir = False
            else:
                target_is_dir = not bool(target.suffix)
        else:
            target_is_dir = bool(is_dir)

        spec = _TargetSpec(target=target, callback=callback, mask=mask, is_dir=target_is_dir)
        self._targets[target] = spec
        return self._arm_target(spec)

    def _drop_path_from_wd(self, wd: int, target: Path) -> None:
        entries = self._wd_to_callbacks.get(wd)
        if not entries:
            return
        entries[:] = [(p, cb, fn) for p, cb, fn in entries if p != target]
        if not entries:
            self._wd_to_callbacks.pop(wd, None)
            if self.available:
                self._libc.inotify_rm_watch(self._fd, wd)

    def unwatch(self, path: Path | str) -> None:
        target = Path(path)
        self._targets.pop(target, None)
        wd = self._path_to_wd.pop(target, None)
        if wd is not None:
            self._drop_path_from_wd(wd, target)

    def _promote_ancestors(self) -> list[_TargetSpec]:
        promoted: list[_TargetSpec] = []
        for spec in list(self._targets.values()):
            desired_dir = spec.target if spec.is_dir else spec.target.parent
            if spec.watched_path != desired_dir and desired_dir.is_dir():
                if self._arm_target(spec):
                    promoted.append(spec)
        return promoted

    def _handle_overflow(self) -> None:
        # Rebuild all managed watches FIRST so any invalidated/replaced inodes are re-armed.
        self.rebuild_all_watches()
        if self._on_overflow is not None:
            try:
                self._on_overflow()
            except Exception:
                pass
        seen: set[int] = set()
        for entries in list(self._wd_to_callbacks.values()):
            for target_path, callback, _filter_name in list(entries):
                key = id(callback)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    callback(target_path, IN_Q_OVERFLOW, "")
                except Exception:
                    pass

    def _dispatch_events(self, buf: bytes) -> None:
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

            if mask & IN_Q_OVERFLOW:
                self._handle_overflow()
                continue

            if mask & IN_IGNORED:
                entries = self._wd_to_callbacks.pop(wd, [])
                rearm_specs: list[_TargetSpec] = []
                for p, _cb, _fn in entries:
                    if self._path_to_wd.get(p) == wd:
                        self._path_to_wd.pop(p, None)
                    spec = self._targets.get(p)
                    if spec is not None and spec.wd == wd:
                        spec.wd = None
                        spec.watched_path = None
                        spec.watched_inode = None
                        rearm_specs.append(spec)
                for spec in rearm_specs:
                    self._arm_target(spec, force=True)
                continue

            rebuilt_entries: list[tuple[Path, Callable[[Path, int, str], None], str | None]] = []
            if mask & (IN_MOVE_SELF | IN_DELETE_SELF):
                # Watched directory moved away or was removed: rebuild all managed watches on this wd.
                rebuilt_entries = list(self._wd_to_callbacks.get(wd, ()))
                for target_path, _cb, _fn in rebuilt_entries:
                    spec = self._targets.get(target_path)
                    if spec is not None:
                        self._arm_target(spec, force=True)

            promoted = self._promote_ancestors() if (mask & (IN_CREATE | IN_MOVED_TO)) else []
            fired_specs: set[Path] = set()
            for target_path, callback, filter_name in list(self._wd_to_callbacks.get(wd, ())) + rebuilt_entries:
                if target_path in fired_specs:
                    continue
                if filter_name is not None and name and name != filter_name:
                    continue
                fired_specs.add(target_path)
                try:
                    callback(target_path, mask, name)
                except Exception:
                    pass
            for spec in promoted:
                if spec.target not in fired_specs:
                    try:
                        spec.callback(spec.target, mask, name)
                    except Exception:
                        pass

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
        self._dispatch_events(b"".join(chunks))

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
        self._targets.clear()

    def __enter__(self) -> InotifyWatcher:
        return self

    def __exit__(self, *args) -> None:
        self.close()
