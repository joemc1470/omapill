"""Plexamp (desktop, Linux) extras for the island's Plexamp card.

Transport, position and artwork come from Plexamp's MPRIS object in QML. This module adds
what MPRIS can't do, through two APIs Plexamp already exposes:

* the local player API on 127.0.0.1:32500 (Plex companion protocol, no auth from localhost):
  the timeline (which track, which server) and `playMedia` to start a play queue;
* the Plex Media Server that timeline points at, with Plexamp's own access token, read
  read-only from Plexamp's Chromium Local Storage (LevelDB). The token never leaves this
  process: it is not published in state, logged, or returned to the UI.
"""
from __future__ import annotations
import glob
import itertools
import json
import os
import re
import ssl
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

LOCAL = "http://127.0.0.1:32500"
CLIENT = {"X-Plex-Client-Identifier": "omapill", "X-Plex-Product": "OmaPill", "X-Plex-Device-Name": "OmaPill"}
LIBRARY = "com.plexapp.plugins.library"
_command_ids = itertools.count(1)


# ---------------------------------------------------------------- LevelDB (read-only)
def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]; i += 1; r |= (c & 0x7f) << s; s += 7
        if c < 0x80: return r, i


def unsnappy(b: bytes) -> bytes:
    """Minimal Snappy block decompressor (LevelDB compresses table blocks with it)."""
    _, i = _varint(b, 0); out = bytearray()
    while i < len(b):
        t = b[i]; kind = t & 3
        if kind == 0:
            n = t >> 2
            if n >= 60:
                extra = n - 59; n = int.from_bytes(b[i + 1:i + 1 + extra], "little"); i += extra
            n += 1; out += b[i + 1:i + 1 + n]; i += 1 + n; continue
        if kind == 1: n = ((t >> 2) & 7) + 4; off = ((t >> 5) << 8) | b[i + 1]; i += 2
        elif kind == 2: n = (t >> 2) + 1; off = int.from_bytes(b[i + 1:i + 3], "little"); i += 3
        else: n = (t >> 2) + 1; off = int.from_bytes(b[i + 1:i + 5], "little"); i += 5
        if off <= 0 or off > len(out): raise ValueError("bad snappy offset")
        for _ in range(n): out.append(out[-off])
    return bytes(out)


def _table_blocks(data: bytes):
    footer = data[-48:]
    _, j = _varint(footer, 0); _, j = _varint(footer, j)
    index_off, j = _varint(footer, j); index_size, j = _varint(footer, j)
    def block(off, size):
        raw = data[off:off + size]
        return unsnappy(raw) if data[off + size] == 1 else raw
    index = block(index_off, index_size)
    restarts = int.from_bytes(index[-4:], "little"); end = len(index) - 4 - 4 * restarts; i = 0
    while i < end:
        _, i = _varint(index, i); unshared, i = _varint(index, i); vlen, i = _varint(index, i); i += unshared
        handle = index[i:i + vlen]; i += vlen
        off, k = _varint(handle, 0); size, _ = _varint(handle, k)
        yield block(off, size)


TOKEN_RE = re.compile(r'"accessToken"\s*:\s*"([A-Za-z0-9_-]{20})"')


def _log_records(data):
    """LevelDB physical records (32 KiB blocks), reassembling fragmented batches."""
    offset, fragments = 0, None
    while offset + 7 <= len(data):
        block_end = (offset // 32768 + 1) * 32768
        if block_end - offset < 7:
            offset = block_end
            continue
        size = int.from_bytes(data[offset + 4:offset + 6], "little")
        kind = data[offset + 6]
        if size == 0 and kind == 0:
            offset = block_end
            continue
        end = offset + 7 + size
        if end > len(data): break  # incomplete write
        if end > block_end:
            fragments, offset = None, block_end
            continue
        chunk, offset = data[offset + 7:end], end
        if kind == 1:
            fragments = None
            yield chunk
        elif kind == 2: fragments = chunk
        elif kind == 3 and fragments is not None: fragments += chunk
        elif kind == 4 and fragments is not None:
            yield fragments + chunk
            fragments = None
        else: fragments = None


def _blob(data, offset):
    size, offset = _varint(data, offset)
    end = offset + size
    if end > len(data): raise ValueError("Incomplete LevelDB entry")
    return data[offset:end], end


def _batch_records(data):
    if len(data) < 12: raise ValueError("Incomplete LevelDB batch")
    sequence = int.from_bytes(data[:8], "little")
    count = int.from_bytes(data[8:12], "little")
    offset, records = 12, []
    for index in range(count):
        kind = data[offset]; offset += 1
        if kind not in (0, 1): raise ValueError("Invalid LevelDB value type")
        key, offset = _blob(data, offset)
        value = None
        if kind == 1: value, offset = _blob(data, offset)
        records.append((sequence + index, key, value))
    if offset != len(data): raise ValueError("Invalid LevelDB batch length")
    return records


def _table_records(block):
    restarts = int.from_bytes(block[-4:], "little")
    end = len(block) - 4 - 4 * restarts
    offset, previous = 0, b""
    while offset < end:
        shared, offset = _varint(block, offset)
        unshared, offset = _varint(block, offset)
        size, offset = _varint(block, offset)
        if shared > len(previous) or offset + unshared + size > end:
            raise ValueError("Invalid LevelDB table entry")
        key = previous[:shared] + block[offset:offset + unshared]
        offset += unshared
        value = block[offset:offset + size]; offset += size
        previous = key
        if len(key) < 8: raise ValueError("Invalid LevelDB internal key")
        tag = int.from_bytes(key[-8:], "little")
        if tag & 255 in (0, 1):
            yield tag >> 8, key[:-8], value if tag & 255 else None


def _token(value):
    if value is None: return ""
    for text in (value.decode("latin-1"), value[1:].decode("utf-16-le", "ignore") if value[:1] == b"\x00" else value.decode("utf-16-le", "ignore")):
        match = TOKEN_RE.search(text)
        if match: return match.group(1)
    return ""


def find_token(folder: str | None = None) -> str:
    """Select the latest account value by LevelDB sequence, respecting tombstones."""
    folder = folder or os.path.expanduser("~/.config/Plexamp/Local Storage/leveldb")
    latest, account_keys = {}, set()
    for suffix in ("log", "ldb"):
        for path in glob.glob(folder + "/*." + suffix):
            try:
                data = Path(path).read_bytes()
                blocks = _log_records(data) if suffix == "log" else _table_blocks(data)
                for block in blocks:
                    try:
                        records = _batch_records(block) if suffix == "log" else list(_table_records(block))
                        for sequence, key, value in records:
                            if _token(value): account_keys.add(key)
                            if key not in latest or sequence > latest[key][0]: latest[key] = (sequence, value)
                    except (ValueError, IndexError): continue
            except (OSError, ValueError, IndexError): continue
    newest = max((latest[key] for key in account_keys), key=lambda item: item[0], default=(0, None))
    return _token(newest[1])


# ---------------------------------------------------------------- local player API
def parse_timeline(xml_text: str) -> dict | None:
    root = ET.fromstring(xml_text)
    music = next((t for t in root.findall("Timeline") if t.get("type") == "music"), None)
    if music is None: return None
    track = music.find("Track")
    info = {"state": music.get("state", "stopped"), "time": int(music.get("time") or 0), "duration": int(music.get("duration") or 0),
            "shuffle": music.get("shuffle") == "1", "repeat": int(music.get("repeat") or 0),
            "server": {k: music.get(k) for k in ("machineIdentifier", "address", "port", "protocol")}, "track": None}
    if track is not None:
        info["track"] = {"ratingKey": track.get("ratingKey"), "title": track.get("title") or "", "artist": track.get("grandparentTitle") or "",
                         "album": track.get("parentTitle") or "", "year": track.get("parentYear") or "",
                         "artistKey": track.get("grandparentRatingKey"), "section": track.get("librarySectionID"),
                         "userRating": float(track.get("userRating")) if track.get("userRating") else None}
    return info


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Plex redirects are not allowed")


def _open(request, timeout=6):
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()), _NoRedirects())
    return opener.open(request, timeout=timeout)


def local(path: str, params: dict | None = None, timeout=4) -> str:
    query = dict(params or {}); query["commandID"] = next(_command_ids)
    with _open(urllib.request.Request(LOCAL + path + "?" + urllib.parse.urlencode(query), headers=CLIENT), timeout) as r:
        return r.read(1_000_000).decode("utf-8", "replace")


def verify_local_plexamp(port: int = 32500, proc_root: str | Path = "/proc", uid: int | None = None) -> int:
    """Verify current UID owns a local Plexamp process listening on 127.0.0.1:<port> before sending tokens."""
    current_uid = os.getuid() if uid is None else int(uid)
    root = Path(proc_root)
    port_hex = f"{port:04X}"
    loopback_v4 = {"0100007F", "00000000"}
    loopback_v6 = {"00000000000000000000000001000000", "00000000000000000000000000000000", "0000000000000000FFFF00000100007F"}
    inodes: set[str] = set()
    for table, allowed_addrs in (("net/tcp", loopback_v4), ("net/tcp6", loopback_v6)):
        path = root / table
        try:
            lines = path.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 10:
                continue
            local_addr, state, sock_uid, inode = fields[1], fields[3], fields[7], fields[9]
            if state != "0A" or ":" not in local_addr:
                continue
            addr_hex, p_hex = local_addr.rsplit(":", 1)
            if p_hex.upper() != port_hex or addr_hex.upper() not in allowed_addrs:
                continue
            try:
                if int(sock_uid) != current_uid:
                    continue
            except ValueError:
                continue
            if inode and inode != "0":
                inodes.add(inode)
    if not inodes:
        raise PermissionError(f"Local Plexamp listener on :{port} is not owned by current user")
    wanted_targets = {f"socket:[{ino}]" for ino in inodes}
    matched_non_plexamp = False
    try:
        entries = list(root.iterdir())
    except OSError:
        raise PermissionError("Cannot inspect /proc to verify Plexamp process ownership") from None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            status_text = (entry / "status").read_text(errors="replace")
        except OSError:
            continue
        uid_match = False
        for sline in status_text.splitlines():
            if sline.startswith("Uid:"):
                parts = sline.split()
                if len(parts) >= 3:
                    try:
                        uid_match = int(parts[1]) == current_uid and int(parts[2]) == current_uid
                    except ValueError:
                        uid_match = False
                break
        if not uid_match:
            continue
        fd_dir = entry / "fd"
        try:
            fd_entries = list(fd_dir.iterdir())
        except OSError:
            continue
        owns_socket = False
        for fd_link in fd_entries:
            try:
                if os.readlink(fd_link) in wanted_targets:
                    owns_socket = True
                    break
            except OSError:
                continue
        if not owns_socket:
            continue
        comm = ""
        cmdline = ""
        try:
            comm = (entry / "comm").read_text(errors="replace").strip().lower()
        except OSError:
            pass
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").lower()
        except OSError:
            pass
        if "plexamp" in comm or "plexamp" in cmdline:
            return pid
        matched_non_plexamp = True
    if matched_non_plexamp:
        raise PermissionError(f"Process listening on :{port} is not Plexamp")
    raise PermissionError(f"Could not verify Plexamp process ownership on :{port}")


def timeline() -> dict | None:
    return parse_timeline(local("/player/timeline/poll", {"wait": 0, "includeMetadata": 1, "type": "music"}))


# ---------------------------------------------------------------- server API
def _endpoint(url):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("Invalid Plex server endpoint")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host = parsed.hostname
    return parsed.scheme, host, port


def _server_url(server):
    host = server["address"]
    if ":" in host and not host.startswith("["): host = "[" + host + "]"
    return "{}://{}:{}".format(server.get("protocol") or "https", host, server.get("port") or 32400)


def trusted_server(server, token):
    """Match the local timeline against independently authenticated account resources."""
    if not token or not server.get("address") or not server.get("machineIdentifier"):
        raise ValueError("Plexamp has no server yet")
    endpoint = _endpoint(_server_url(server))
    request = urllib.request.Request("https://plex.tv/api/resources?includeHttps=1",
                                     headers=dict(CLIENT, **{"X-Plex-Token": token}))
    with _open(request, 8) as result:
        resources = ET.fromstring(result.read(4_000_000))
    for device in resources.findall("Device"):
        if device.get("clientIdentifier") != server["machineIdentifier"] or "server" not in device.get("provides", "").split(","):
            continue
        endpoints, matching = [], []
        for connection in device.findall("Connection"):
            try:
                advertised = _endpoint(connection.get("uri", ""))
                address = connection.get("address", "").lower()
                port = int(connection.get("port") or advertised[2])
            except ValueError: continue
            endpoints.append(advertised)
            # plex.direct certificate names alias the address in this authenticated resource.
            if endpoint == advertised or endpoint[1:] == (address, port):
                matching.append(advertised)
        if not matching: continue
        secure = next((e for e in matching + endpoints if e[0] == "https"), None)
        if secure:
            return {"machineIdentifier": server["machineIdentifier"], "protocol": secure[0], "address": secure[1], "port": secure[2]}
    raise ValueError("Plex server has no trusted HTTPS connection")


class Plex:
    def __init__(self, server: dict, token: str):
        if not server.get("address") or not token: raise ValueError("Plexamp has no server yet")
        self.server, self.token = server, token
        self.base = _server_url(server)
        if _endpoint(self.base)[0] != "https": raise ValueError("Plex credentials require HTTPS")

    def call(self, path, params=None, method="GET"):
        url = self.base + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        headers = dict(CLIENT, **{"X-Plex-Token": self.token, "Accept": "application/json"})
        with _open(urllib.request.Request(url, headers=headers, method=method), 8) as r:
            body = r.read(4_000_000)
        return json.loads(body).get("MediaContainer", {}) if body.strip().startswith(b"{") else {}

    def stations(self, section, artist_key=None) -> list[dict]:
        out = []
        if artist_key:
            meta = (self.call("/library/metadata/" + str(artist_key), {"includeStations": 1}).get("Metadata") or [{}])[0]
            for s in (meta.get("Stations") or {}).get("Metadata", [])[:1]:
                out.append({"title": s.get("title") or "Artist Radio", "key": s["key"], "kind": "station", "icon": "person"})
        if section:
            for hub in self.call("/hubs/sections/" + str(section), {"includeStations": 1, "count": 8}).get("Hub", []):
                if hub.get("hubIdentifier", "").startswith("music.stations"):
                    for s in hub.get("Metadata", [])[:4]:
                        out.append({"title": s.get("title"), "key": s["key"], "kind": "station", "icon": "radio"})
        return out

    def playlists(self, limit=8) -> list[dict]:
        items = self.call("/playlists", {"playlistType": "audio"}).get("Metadata", [])
        items = [p for p in items if (p.get("leafCount") or 0) > 0]
        items.sort(key=lambda p: -(p.get("lastViewedAt") or p.get("updatedAt") or 0))
        return [{"title": p.get("title"), "key": str(p.get("ratingKey")), "kind": "playlist", "icon": "queue_music", "count": p.get("leafCount")} for p in items[:limit]]

    def rating(self, rating_key) -> float | None:
        meta = (self.call("/library/metadata/" + str(rating_key)).get("Metadata") or [{}])[0]
        return meta.get("userRating")

    def rate(self, rating_key, liked: bool):
        self.call("/:/rate", {"key": rating_key, "identifier": LIBRARY, "rating": 10 if liked else -1}, method="PUT")

    def play(self, kind: str, key: str):
        """Build a play queue on the server, then hand it to Plexamp through its local API."""
        mid = self.server["machineIdentifier"]
        if kind == "playlist":
            params = {"type": "audio", "playlistID": key, "shuffle": 0, "repeat": 0, "continuous": 0}
        elif kind == "station" and (key.startswith("/library/sections/") or "/station/" in key):
            params = {"type": "audio", "uri": "server://{}/{}{}".format(mid, LIBRARY, key), "shuffle": 0, "repeat": 0, "continuous": 0}
        else:
            raise ValueError("Unknown Plexamp item")
        queue = self.call("/playQueues", params, method="POST")
        items = queue.get("Metadata") or []
        if not items: raise RuntimeError("Plex returned an empty play queue")
        selected = next((m for m in items if m.get("playQueueItemID") == queue.get("playQueueSelectedItemID")), items[0])
        verify_local_plexamp()
        local("/player/playback/playMedia", {
            "key": selected["key"], "offset": 0, "type": "music",
            "containerKey": "/playQueues/{}?own=1&window=200".format(queue.get("playQueueID")),
            "machineIdentifier": mid, "address": self.server["address"], "port": self.server.get("port") or 32400,
            "protocol": self.server.get("protocol") or "https", "token": self.token}, timeout=8)
