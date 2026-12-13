from __future__ import annotations
import base64
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
import uuid
from pathlib import Path
from .common import directory, private_dir, local_file

_LOG = logging.getLogger(__name__)
_SECRET_MISS_TTL = 30.0
_KEYRING_TRANSIENT_HINTS = ("locked", "autolaunch", "timeout", "timed out", "connection", "no such interface", "dbus")

CLIPBOARD_INLINE_MAX = 4096
CLIPBOARD_BLOB_LIMIT = 50 * 1024 * 1024
CLIPBOARD_PREVIEW_MAX = 200
CLIPBOARD_MAX_PAYLOAD = 4 * 1024 * 1024


class SecretStore:
    """Use the desktop Secret Service with an in-memory cache; never fall back to plaintext secrets."""

    def __init__(self, *, miss_ttl: float = _SECRET_MISS_TTL):
        # Maps name -> (value_or_None, expiry_monotonic_or_None).
        # Definite misses expire after miss_ttl; temporary errors/timeouts are NEVER cached.
        self._cache: dict[str, tuple[str | None, float | None]] = {}
        self._miss_ttl = max(0.0, float(miss_ttl))
        self._lock = threading.Lock()

    def get(self, name):
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(name)
            if cached is not None:
                val, expires_at = cached
                if expires_at is None or now < expires_at:
                    return val
                self._cache.pop(name, None)
        try:
            p = subprocess.run(
                ["secret-tool", "lookup", "application", "omapill", "name", name],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            # Temporary failure/timeout: do NOT cache so subsequent retries recover once keyring unlocks.
            return None
        if p.returncode != 0:
            raw_err = getattr(p, "stderr", b"")
            err_text = (
                raw_err.decode("utf-8", errors="replace")
                if isinstance(raw_err, (bytes, bytearray))
                else str(raw_err or "")
            ).strip().lower()
            is_transient = (p.returncode != 1) or any(hint in err_text for hint in _KEYRING_TRANSIENT_HINTS)
            if not is_transient and self._miss_ttl > 0.0:
                with self._lock:
                    self._cache[name] = (None, time.monotonic() + self._miss_ttl)
            return None
        value = p.stdout.decode().strip()
        with self._lock:
            self._cache[name] = (value, None)
        return value

    def put(self, name, value):
        p = subprocess.run(
            ["secret-tool", "store", "--label=OmaPill " + name, "application", "omapill", "name", name],
            input=value.encode(),
            capture_output=True,
            timeout=20,
        )
        if p.returncode:
            raise RuntimeError("Unlock your desktop keyring to save OmaPill secrets")
        with self._lock:
            self._cache[name] = (value, None)

    def delete(self, name):
        subprocess.run(
            ["secret-tool", "clear", "application", "omapill", "name", name],
            capture_output=True,
            timeout=10,
            check=True,
        )
        self.invalidate(name)

    def invalidate(self, name=None):
        with self._lock:
            if name is None:
                self._cache.clear()
            else:
                self._cache.pop(name, None)


class Store:
    def __init__(self, root=None, key=None, secret_store=None, blob_limit=CLIPBOARD_BLOB_LIMIT, defer_pins=False):
        os.umask(0o077)
        self.root = private_dir(Path(root) if root else directory("state"))
        self.blob_dir = private_dir(self.root / "blobs")
        self.blob_limit = max(0, int(blob_limit))
        self.secrets = secret_store or SecretStore()
        self.key = key
        db_path = self.root / "store.sqlite3"
        self.db = sqlite3.connect(db_path)
        os.chmod(db_path, 0o600)
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS tray(id TEXT PRIMARY KEY, path TEXT UNIQUE, added REAL, pinned INTEGER);
          CREATE TABLE IF NOT EXISTS pins(id TEXT PRIMARY KEY, encrypted BLOB NOT NULL, added REAL);
        ''')
        self.history: list[dict] = []
        self._inline_payloads: dict[str, bytes] = {}
        self._pin_payloads: dict[str, bytes] = {}
        self.clipboard_error = ""
        self._pins_loaded = False
        self._lru_ns = 0
        if not defer_pins:
            self.load_pins()

    def unlock_key(self, has_pins):
        encoded = self.secrets.get("clipboard-key")
        if not encoded:
            if has_pins:
                raise RuntimeError("Clipboard encryption key is unavailable; unlock your keyring")
            encoded = base64.b64encode(os.urandom(32)).decode()
            self.secrets.put("clipboard-key", encoded)
        return base64.b64decode(encoded, validate=True)

    def cipher(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if self.key is None:
            encoded = self.secrets.get("clipboard-key")
            if not encoded:
                # Existing ciphertext must not be orphaned by silently minting a new key.
                if self.db.execute("SELECT count(*) FROM pins").fetchone()[0]:
                    raise RuntimeError("Clipboard encryption key is unavailable; unlock your keyring")
                encoded = base64.b64encode(os.urandom(32)).decode()
                self.secrets.put("clipboard-key", encoded)
            self.key = base64.b64decode(encoded, validate=True)
        return AESGCM(self.key)

    def _next_lru_ns(self) -> int:
        now_ns = time.time_ns()
        self._lru_ns = max(now_ns, self._lru_ns + 1_000_000)
        return self._lru_ns

    def _touch_blob(self, path: Path) -> None:
        ts = self._next_lru_ns()
        try:
            os.utime(path, ns=(ts, ts))
        except OSError:
            pass

    def _write_blob(self, payload: bytes) -> str:
        blob_hash = hashlib.sha256(payload).hexdigest()
        target = self.blob_dir / blob_hash
        if not target.is_file():
            tmp = self.blob_dir / f"{blob_hash}.{uuid.uuid4().hex[:8]}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                os.replace(tmp, target)
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        self._touch_blob(target)
        return blob_hash

    def _store_payload(self, identity: str, mime: str, payload: bytes) -> str:
        if mime.startswith("image/") or len(payload) > CLIPBOARD_INLINE_MAX:
            blob_hash = self._write_blob(payload)
            self._inline_payloads.pop(identity, None)
            return blob_hash
        self._inline_payloads[identity] = bytes(payload)
        return ""

    def _enforce_blob_cap(self, protected_hashes: set[str] | None = None) -> None:
        protected = set(protected_hashes or ())
        pinned_hashes = {e["blobHash"] for e in self.history if e.get("pinned") and e.get("blobHash")}
        items: list[tuple[int, int, Path, str]] = []
        total = 0
        try:
            for entry in self.blob_dir.iterdir():
                if entry.name.endswith(".tmp") or not entry.is_file():
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                items.append((st.st_mtime_ns, st.st_size, entry, entry.name))
                total += st.st_size
        except OSError:
            return
        if total <= self.blob_limit:
            return
        items.sort(key=lambda item: item[0])
        evicted: set[str] = set()
        # First pass: evict oldest non-pinned, non-protected blobs.
        for _mtime, size, path, name in items:
            if total <= self.blob_limit:
                break
            if name in protected or name in pinned_hashes:
                continue
            try:
                path.unlink()
            except OSError:
                continue
            total -= size
            evicted.add(name)
        # Second pass: if still over limit, evict oldest non-protected blobs.
        if total > self.blob_limit:
            for _mtime, size, path, name in items:
                if total <= self.blob_limit:
                    break
                if name in protected or name in evicted:
                    continue
                try:
                    path.unlink()
                except OSError:
                    continue
                total -= size
                evicted.add(name)
        if evicted:
            self.history = [e for e in self.history if e.get("pinned") or e.get("blobHash") not in evicted]

    def _preview_for(self, mime: str, payload: bytes) -> str:
        if mime == "text/plain":
            return payload.decode("utf-8", errors="replace")[:CLIPBOARD_PREVIEW_MAX]
        return "Image · " + str(len(payload) // 1024) + " KB"

    def read_pin_rows(self) -> list[tuple[str, bytes]]:
        """Read encrypted pin rows from SQLite (must run on the owning thread)."""
        return list(self.db.execute("SELECT id, encrypted FROM pins ORDER BY added DESC").fetchall())

    def decrypt_pin_rows(self, rows: list[tuple[str, bytes]]) -> tuple[bytes, list[tuple[dict, bytes]]]:
        """Unlock keyring key and decrypt pin rows without touching SQLite or writing disk blobs."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = self.key if self.key is not None else self.unlock_key(has_pins=bool(rows))
        cipher = AESGCM(key)
        decrypted: list[tuple[dict, bytes]] = []
        for identity, blob in rows:
            entry = json.loads(cipher.decrypt(blob[:12], blob[12:], identity.encode()))
            raw = base64.b64decode(entry["data"])
            mime = str(entry.get("mime", "text/plain"))
            ts = float(entry.get("ts") or entry.get("added") or time.time())
            meta = {
                "id": identity,
                "mime": mime,
                "preview": self._preview_for(mime, raw),
                "sizeBytes": len(raw),
                "blobHash": "",
                "pinned": True,
                "ts": ts,
                "added": ts,
            }
            decrypted.append((meta, raw))
        return key, decrypted

    def apply_loaded_pins(self, key: bytes, decrypted: list[tuple[dict, bytes]]) -> None:
        """Merge decrypted pin records into in-memory history on the owning thread (zero disk blobs).

        If a freshly captured unpinned item overlaps a loaded pin ID, it is merged into
        the pinned record and any plaintext blob (including orphaned blobs left by prior
        versions) is purged from disk.
        """
        self.key = key
        # Re-verify which pins still exist in SQLite on the owning thread so any concurrent
        # deletion while decryption ran on a worker thread can NEVER resurrect a deleted pin.
        live_pin_ids = {row[0] for row in self.db.execute("SELECT id FROM pins").fetchall()}
        existing_by_id = {e["id"]: e for e in self.history}
        loaded_ids: set[str] = set()
        obsolete_blobs: set[str] = set()
        merged_loaded: list[dict] = []

        for meta, raw in decrypted:
            identity = meta["id"]
            if identity not in live_pin_ids:
                continue
            loaded_ids.add(identity)
            self._pin_payloads[identity] = raw
            self._inline_payloads.pop(identity, None)
            # Track both any overlapping captured blobHash AND any legacy plaintext blob matching this pin payload.
            obsolete_blobs.add(hashlib.sha256(raw).hexdigest())
            overlap = existing_by_id.get(identity)
            merged_entry = dict(meta)
            merged_entry["pinned"] = True
            merged_entry["blobHash"] = ""
            if overlap is not None:
                if overlap.get("blobHash"):
                    obsolete_blobs.add(overlap["blobHash"])
                merged_entry["ts"] = max(float(merged_entry.get("ts") or 0.0), float(overlap.get("ts") or 0.0))
            merged_loaded.append(merged_entry)

        existing_pins = [e for e in self.history if e["pinned"] and e["id"] not in loaded_ids]
        recent = [e for e in self.history if not e["pinned"] and e["id"] not in loaded_ids][:100]
        self.history = existing_pins + merged_loaded + recent

        cleanup_errors: list[str] = []
        for blob_hash in obsolete_blobs:
            err = self._unlink_blob_if_unused(blob_hash, raise_on_error=False)
            if err:
                cleanup_errors.append(err)

        self.clipboard_error = (
            f"Plaintext blob cleanup failed: {cleanup_errors[0]}" if cleanup_errors else ""
        )
        self._pins_loaded = True

    def load_pins(self):
        if self._pins_loaded:
            return
        rows = self.read_pin_rows()
        if not rows:
            self.clipboard_error = ""
            self._pins_loaded = True
            return
        try:
            key, decrypted = self.decrypt_pin_rows(rows)
            self.apply_loaded_pins(key, decrypted)
        except Exception as error:
            self.clipboard_error = "Pinned history locked: " + type(error).__name__

    _load_pins = load_pins

    def add_files(self, values):
        paths = [local_file(str(value)) for value in values]
        with self.db:
            for path in paths:
                self.db.execute("INSERT OR IGNORE INTO tray VALUES(?,?,?,0)",
                                (uuid.uuid4().hex, str(path), time.time()))
        return self.files()

    def files(self):
        return [{"id": i, "path": p, "name": Path(p).name, "exists": Path(p).is_file(), "pinned": bool(pin)}
                for i, p, _, pin in self.db.execute("SELECT * FROM tray ORDER BY pinned DESC, added DESC")]

    def file(self, identity):
        row = self.db.execute("SELECT path FROM tray WHERE id=?", (identity,)).fetchone()
        if not row:
            raise ValueError("File no longer in tray")
        return local_file(row[0])

    def remove_file(self, identity):
        with self.db:
            self.db.execute("DELETE FROM tray WHERE id=?", (identity,))

    def pin_file(self, identity, pinned):
        with self.db:
            self.db.execute("UPDATE tray SET pinned=? WHERE id=?", (int(bool(pinned)), identity))

    def capture(self, mime, payload, sensitive=False):
        if sensitive or not payload or len(payload) > CLIPBOARD_MAX_PAYLOAD:
            return False
        if mime not in ("text/plain", "image/png", "image/jpeg"):
            return False
        identity = hashlib.sha256(mime.encode() + b"\0" + payload).hexdigest()
        old = next((e for e in self.history if e["id"] == identity), None)
        is_pinned = bool(old and old["pinned"])
        if is_pinned:
            # Keep pinned payloads strictly encrypted in SQLite + RAM; never write plaintext blobs.
            self._pin_payloads[identity] = bytes(payload)
            self._inline_payloads.pop(identity, None)
            blob_hash = ""
        else:
            blob_hash = self._store_payload(identity, mime, payload)
        now = time.time()
        entry = {
            "id": identity,
            "mime": mime,
            "preview": self._preview_for(mime, payload),
            "sizeBytes": len(payload),
            "blobHash": blob_hash,
            "pinned": is_pinned,
            "ts": now,
            "added": now,
        }
        self.history = [entry] + [e for e in self.history if e["id"] != identity]
        pins = [e for e in self.history if e["pinned"]]
        recent = [e for e in self.history if not e["pinned"]][:100]
        kept = pins + recent
        kept_ids = {e["id"] for e in kept}
        for stale_id in list(self._inline_payloads):
            if stale_id not in kept_ids:
                self._inline_payloads.pop(stale_id, None)
        self.history = kept
        if blob_hash:
            self._enforce_blob_cap(protected_hashes={blob_hash})
        return True

    def clipboard(self):
        return [dict(e) for e in self.history]

    def _decrypt_pin_payload(self, identity: str) -> bytes | None:
        row = self.db.execute("SELECT encrypted FROM pins WHERE id=?", (identity,)).fetchone()
        if not row:
            return None
        blob = row[0]
        obj = json.loads(self.cipher().decrypt(blob[:12], blob[12:], identity.encode()))
        raw = base64.b64decode(obj["data"])
        self._pin_payloads[identity] = raw
        return raw

    def clip_bytes(self, identity) -> tuple[dict, bytes]:
        entry = next((e for e in self.history if e["id"] == identity), None)
        if not entry:
            raise ValueError("Clipboard item expired")
        if entry.get("pinned"):
            raw = self._pin_payloads.get(identity)
            if raw is not None:
                return entry, raw
            try:
                raw = self._decrypt_pin_payload(identity)
            except Exception:
                raw = None
            if raw is not None:
                return entry, raw
        blob_hash = entry.get("blobHash") or ""
        if blob_hash:
            path = self.blob_dir / blob_hash
            try:
                raw = path.read_bytes()
            except OSError:
                raise ValueError("Clipboard item expired") from None
            self._touch_blob(path)
            return entry, raw
        raw = self._inline_payloads.get(identity)
        if raw is None:
            raise ValueError("Clipboard item expired")
        return entry, raw

    def clip(self, identity):
        entry, raw = self.clip_bytes(identity)
        return {**entry, "data": base64.b64encode(raw).decode()}

    def _unlink_blob_if_unused(self, blob_hash: str, *, raise_on_error: bool = False) -> str | None:
        if not blob_hash:
            return None
        still_used = {
            e.get("blobHash")
            for e in self.history
            if not e.get("pinned") and e.get("blobHash")
        }
        if blob_hash in still_used:
            return None
        target = self.blob_dir / blob_hash
        try:
            target.unlink()
        except FileNotFoundError:
            return None
        except OSError as exc:
            _LOG.warning("Failed to unlink obsolete clipboard blob %s: %s", blob_hash, exc)
            self.clipboard_error = f"Plaintext blob cleanup failed: {exc}"
            if raise_on_error:
                raise RuntimeError(f"Failed to remove plaintext clipboard blob: {exc}") from exc
            return str(exc)
        return None

    def pin(self, identity, pinned):
        entry, raw = self.clip_bytes(identity)
        if pinned:
            old_blob = entry.get("blobHash") or ""
            payload_blob_hash = hashlib.sha256(raw).hexdigest()
            payload = {**entry, "pinned": True, "blobHash": "", "data": base64.b64encode(raw).decode()}
            nonce = os.urandom(12)
            encrypted = nonce + self.cipher().encrypt(nonce, json.dumps(payload).encode(), identity.encode())
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO pins VALUES(?,?,?)", (identity, encrypted, entry["added"]))
            entry["pinned"] = True
            entry["blobHash"] = ""
            self._pin_payloads[identity] = bytes(raw)
            self._inline_payloads.pop(identity, None)
            self._unlink_blob_if_unused(old_blob, raise_on_error=True)
            if payload_blob_hash != old_blob:
                self._unlink_blob_if_unused(payload_blob_hash, raise_on_error=True)
        else:
            # Non-destructive unpin: prepare and verify replacement storage FIRST before
            # deleting the encrypted SQLite pin row or releasing the in-memory pin payload.
            needs_blob = entry["mime"].startswith("image/") or len(raw) > CLIPBOARD_INLINE_MAX
            blob_hash = ""
            if needs_blob:
                blob_hash = self._write_blob(raw)
                target = self.blob_dir / blob_hash
                if not target.is_file() or target.stat().st_size != len(raw):
                    raise OSError("Failed to verify replacement clipboard blob before unpin")
            try:
                with self.db:
                    self.db.execute("DELETE FROM pins WHERE id=?", (identity,))
            except Exception:
                if blob_hash:
                    self._unlink_blob_if_unused(blob_hash, raise_on_error=False)
                raise
            entry["pinned"] = False
            entry["blobHash"] = blob_hash
            if not needs_blob:
                self._inline_payloads[identity] = bytes(raw)
            else:
                self._inline_payloads.pop(identity, None)
            self._pin_payloads.pop(identity, None)
            if blob_hash:
                self._enforce_blob_cap(protected_hashes={blob_hash})

    def delete_clip(self, identity):
        removed = [e for e in self.history if e["id"] == identity]
        with self.db:
            self.db.execute("DELETE FROM pins WHERE id=?", (identity,))
        self.history = [e for e in self.history if e["id"] != identity]
        self._inline_payloads.pop(identity, None)
        self._pin_payloads.pop(identity, None)
        still_used = {e.get("blobHash") for e in self.history if e.get("blobHash")}
        for item in removed:
            blob_hash = item.get("blobHash")
            if blob_hash and blob_hash not in still_used:
                try:
                    (self.blob_dir / blob_hash).unlink(missing_ok=True)
                except OSError:
                    pass
