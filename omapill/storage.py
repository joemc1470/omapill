from __future__ import annotations
import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path
from .common import directory, private_dir, local_file

class SecretStore:
    """Use the desktop Secret Service; never fall back to plaintext secrets."""
    def get(self, name):
        p = subprocess.run(["secret-tool", "lookup", "application", "omapill", "name", name],
            capture_output=True, timeout=10)
        return p.stdout.decode().strip() if p.returncode == 0 else None
    def put(self, name, value):
        p = subprocess.run(["secret-tool", "store", "--label=OmaPill " + name,
            "application", "omapill", "name", name], input=value.encode(), capture_output=True, timeout=20)
        if p.returncode:
            raise RuntimeError("Unlock your desktop keyring to save OmaPill secrets")
    def delete(self, name):
        subprocess.run(["secret-tool", "clear", "application", "omapill", "name", name],
                       capture_output=True, timeout=10, check=True)

class Store:
    def __init__(self, root=None, key=None, secret_store=None):
        self.root = private_dir(Path(root) if root else directory("state"))
        self.secrets = secret_store or SecretStore()
        self.key = key
        self.db = sqlite3.connect(self.root / "store.sqlite3")
        os.chmod(self.root / "store.sqlite3", 0o600)
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS tray(id TEXT PRIMARY KEY, path TEXT UNIQUE, added REAL, pinned INTEGER);
          CREATE TABLE IF NOT EXISTS pins(id TEXT PRIMARY KEY, encrypted BLOB NOT NULL, added REAL);
        ''')
        self.history = []
        self.clipboard_error = ""
        self._load_pins()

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

    def _load_pins(self):
        rows = self.db.execute("SELECT id, encrypted FROM pins ORDER BY added DESC").fetchall()
        if not rows:
            return
        try:
            cipher = self.cipher()
            for identity, blob in rows:
                entry = json.loads(cipher.decrypt(blob[:12], blob[12:], identity.encode()))
                entry["pinned"] = True
                self.history.append(entry)
        except Exception as error:
            self.clipboard_error = "Pinned history locked: " + type(error).__name__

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
        if sensitive or not payload or len(payload) > 4 * 1024 * 1024:
            return False
        if mime not in ("text/plain", "image/png", "image/jpeg"):
            return False
        identity = hashlib.sha256(mime.encode() + b"\0" + payload).hexdigest()
        old = next((e for e in self.history if e["id"] == identity), None)
        if mime == "text/plain":
            text = payload.decode("utf-8", errors="replace")
            preview = text[:1200]
        else:
            preview = "Image · " + str(len(payload) // 1024) + " KB"
        entry = {"id": identity, "mime": mime, "data": base64.b64encode(payload).decode(),
                 "preview": preview, "pinned": bool(old and old["pinned"]), "added": time.time()}
        self.history = [entry] + [e for e in self.history if e["id"] != identity]
        pins = [e for e in self.history if e["pinned"]]
        recent = [e for e in self.history if not e["pinned"]][:100]
        self.history = pins + recent
        return True

    def clipboard(self):
        return [{k: v for k, v in e.items() if k != "data"} for e in self.history]

    def clip(self, identity):
        for entry in self.history:
            if entry["id"] == identity:
                return entry
        raise ValueError("Clipboard item expired")

    def pin(self, identity, pinned):
        entry = self.clip(identity)
        if pinned:
            nonce = os.urandom(12)
            encrypted = nonce + self.cipher().encrypt(nonce, json.dumps(entry).encode(), identity.encode())
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO pins VALUES(?,?,?)", (identity, encrypted, entry["added"]))
        else:
            with self.db:
                self.db.execute("DELETE FROM pins WHERE id=?", (identity,))
        entry["pinned"] = bool(pinned)

    def delete_clip(self, identity):
        with self.db:
            self.db.execute("DELETE FROM pins WHERE id=?", (identity,))
        self.history = [e for e in self.history if e["id"] != identity]
