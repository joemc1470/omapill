"""Conservative fallback for partial downloads and media captures; never invent total size or completion."""
import time
from pathlib import Path

from .drop_actions import is_media_capture_file


def scan_media_captures(folder: Path) -> set[str]:
    """Return paths of auto-captured screenshots and screen recordings inside ``folder``."""
    if not folder or not folder.is_dir():
        return set()
    root = folder.resolve(strict=False)
    found: set[str] = set()
    try:
        for entry in folder.iterdir():
            try:
                if entry.is_symlink():
                    resolved = entry.resolve(strict=True)
                    if not resolved.is_relative_to(root):
                        continue
                if entry.is_file() and is_media_capture_file(entry.name):
                    found.add(str(entry))
            except OSError:
                continue
    except OSError:
        return set()
    return found


class Downloads:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else Path.home() / "Downloads"
        self.previous = {}
        self._seen_captures: set[str] | None = None

    def scan(self):
        now = time.time()
        current, rows, completed = {}, [], []
        if self.folder.is_dir():
            for path in self.folder.glob("*"):
                if path.suffix not in (".crdownload", ".part") or not path.is_file():
                    continue
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                key = str(path)
                old = self.previous.get(key)
                speed = max(0, (size - old[0]) / max(0.001, now - old[1])) if old else None
                current[key] = (size, now)
                rows.append(
                    dict(
                        id="file:" + key,
                        name=path.stem,
                        path="",
                        state="in_progress",
                        received=size,
                        total=None,
                        speed=speed,
                        updated=now,
                    )
                )
        for key, (size, _) in self.previous.items():
            target = Path(key).with_suffix("")
            if key not in current and target.is_file():
                try:
                    st = target.stat()
                except OSError:
                    continue
                # Require a recent final file, so cancellation cannot match an older namesake.
                if st.st_mtime >= now - 5 and st.st_size >= size:
                    completed.append(str(target))
        captures = scan_media_captures(self.folder)
        if self._seen_captures is not None:
            for item in sorted(captures - self._seen_captures):
                if item not in completed:
                    completed.append(item)
        self._seen_captures = captures
        self.previous = current
        return rows, completed
