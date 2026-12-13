"""Conservative fallback for partial downloads; never invent total size or completion."""
import time
from pathlib import Path


class Downloads:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else Path.home() / "Downloads"
        self.previous = {}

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
        self.previous = current
        return rows, completed
