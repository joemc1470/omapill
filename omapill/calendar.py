from __future__ import annotations
import base64
import hashlib
import http.server
import ipaddress
import json
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from .common import config, directory, atomic_json, safe_url
from .storage import SecretStore

READ_SCOPES = ["https://www.googleapis.com/auth/calendar.events.readonly",
               "https://www.googleapis.com/auth/calendar.calendarlist.readonly"]
WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"
SCOPES = " ".join(READ_SCOPES)
API = "https://www.googleapis.com/calendar/v3"
MAX_EVENTS = 2000

class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            try:
                fp.close()
            except Exception:
                pass
        raise ValueError("Calendar redirects are not allowed")


def _validate_calendar_url(url: str, *, has_token: bool) -> str:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https") or not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid calendar request URL")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid calendar request port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Calendar request port out of range")
    if scheme == "http":
        is_loopback = host == "localhost"
        if not is_loopback:
            try:
                is_loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                is_loopback = False
        if not is_loopback:
            raise ValueError("Non-loopback calendar requests require HTTPS")
    return url


def request(url, data=None, token=None, json_body=None, method=None):
    _validate_calendar_url(url, has_token=bool(token))
    headers = {"Authorization": "Bearer " + token} if token else {}
    if json_body is not None:
        body = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    else:
        body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirects(),
    )
    with opener.open(req, timeout=20) as response:
        return json.load(response)

def can_write(record):
    """True when the stored grant includes the full events scope (not just .readonly)."""
    scope = ((record or {}).get("tokens") or {}).get("scope") or ""
    return WRITE_SCOPE in scope.split()

def auth(client_path=None, secrets_store=None, write=False):
    """Google sign-in (PKCE, loopback). write=True also asks for calendar.events so quick
    add can create events; without a client file the client from the stored grant is reused."""
    store = secrets_store or SecretStore()
    if client_path:
        client = json.loads(Path(client_path).read_text()).get("installed")
    else:
        raw = store.get("google-calendar")
        client = json.loads(raw).get("client") if raw else None
        if not client: raise ValueError("Connect Google Calendar first (choose the OAuth client JSON)")
    if not client or not client.get("client_id"):
        raise ValueError("Choose a Google OAuth Desktop application client JSON")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    code = {}
    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            values = urllib.parse.parse_qs(parsed.query)
            valid = parsed.path == "/callback" and values.get("state") == [state]
            if not valid:
                self.send_response(400); self.end_headers(); return
            code["value"] = values.get("code", [None])[0]
            code["error"] = values.get("error", [None])[0]
            self.send_response(200); self.end_headers()
            self.wfile.write(b"OmaPill received the response. Return to your terminal.")
        def log_message(self, *args):
            pass
    with http.server.HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        args = {"client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
                "scope": " ".join(READ_SCOPES + ([WRITE_SCOPE] if write else [])), "access_type": "offline",
                "prompt": "consent", "include_granted_scopes": "true", "state": state,
                "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
                "code_challenge_method": "S256"}
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(args)
        print("Opening Google sign-in. If needed, open this link:\n" + url)
        webbrowser.open(url)
        server.timeout = 1
        deadline = time.monotonic() + 300
        while "value" not in code and time.monotonic() < deadline:
            server.handle_request()
    if not code.get("value"):
        raise RuntimeError("Google sign-in canceled or timed out")
    tokens = request("https://oauth2.googleapis.com/token", {"client_id": client["client_id"],
        "client_secret": client.get("client_secret", ""), "code": code["value"],
        "code_verifier": verifier, "redirect_uri": redirect, "grant_type": "authorization_code"})
    if not tokens.get("refresh_token"):
        raise RuntimeError("Google did not return an offline token; reconnect with consent")
    store.put("google-calendar", json.dumps({"client": client, "tokens": tokens,
                                            "expires": time.time() + tokens.get("expires_in", 3600)}))
    print("Google Calendar connected" + (" with write access." if can_write({"tokens": tokens}) else " (read-only).")
          + " Select calendars in OmaPill → Calendar.")

_TOKEN_LOCK = threading.Lock()


class Calendar:
    def __init__(self, secret_store=None, http=None, token_lock=None):
        self.secrets = secret_store or SecretStore()
        self.http = http or request
        self._token_lock = token_lock or _TOKEN_LOCK
    def _invalidate_secret(self):
        if hasattr(self.secrets, "invalidate"):
            self.secrets.invalidate("google-calendar")
    def record(self):
        raw = self.secrets.get("google-calendar")
        if not raw:
            raise RuntimeError("Connect Google Calendar: omapill calendar-auth CLIENT.json")
        return json.loads(raw)
    def can_write(self):
        try: return can_write(self.record())
        except (RuntimeError, ValueError): return False
    def token(self):
        with self._token_lock:
            record = self.record()
            if record["expires"] < time.time() + 60:
                client = record["client"]
                try:
                    tokens = self.http("https://oauth2.googleapis.com/token", {
                        "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
                        "refresh_token": record["tokens"]["refresh_token"], "grant_type": "refresh_token"})
                except Exception as error:
                    if getattr(error, "code", None) in (400, 401):
                        self._invalidate_secret()
                    if hasattr(error, "close"):
                        try: error.close()
                        except Exception: pass
                    raise
                record["tokens"].update(tokens)
                record["expires"] = time.time() + tokens.get("expires_in", 3600)
                self.secrets.put("google-calendar", json.dumps(record))
            return record["tokens"]["access_token"]
    def calendars(self):
        token = self.token()
        result, page = [], None
        while True:
            query = {"maxResults": 250}
            if page: query["pageToken"] = page
            try:
                response = self.http(API + "/users/me/calendarList?" + urllib.parse.urlencode(query), token=token)
            except urllib.error.HTTPError as error:
                code = error.code
                error.close()
                if code == 401:
                    self._invalidate_secret()
                raise RuntimeError("Google calendar list failed (HTTP " + str(code) + ")") from None
            for e in response.get("items", []):
                color = str(e.get("backgroundColor") or "")
                result.append({"id": e["id"], "name": str(e.get("summaryOverride") or e.get("summary") or e["id"])[:128],
                               "primary": bool(e.get("primary")), "color": color if len(color) == 7 and color.startswith("#") else "",
                               "writable": e.get("accessRole") in ("owner", "writer"),
                               "reminders": [int(r["minutes"]) for r in e.get("defaultReminders", [])
                                             if r.get("method") == "popup" and isinstance(r.get("minutes"), int)][:5]})
            page = response.get("nextPageToken")
            if not page: return result
    def events(self, ids, time_min=None, time_max=None, calendars=None):
        """Occurrences in [time_min, time_max) (epoch seconds) across `ids`. Google expands
        recurring series itself (singleEvents=true): no local recurrence rules."""
        now = time.time()
        time_min = now if time_min is None else time_min
        time_max = now + 2 * 86400 if time_max is None else time_max
        if ids == []: return []
        token, found = self.token(), []
        info = {c["id"]: c for c in (calendars or [])}
        primary = next((c for c in info.values() if c.get("primary")), None)
        for identity in ids if ids is not None else ["primary"]:
            meta = (primary if identity == "primary" else info.get(identity)) or {"id": identity, "name": "", "color": "", "reminders": []}
            args = {"timeMin": _rfc3339(time_min), "timeMax": _rfc3339(time_max), "singleEvents": "true",
                    "orderBy": "startTime", "maxResults": 250}
            while len(found) < MAX_EVENTS:
                url = API + "/calendars/" + urllib.parse.quote(identity, safe="") + "/events?" + urllib.parse.urlencode(args)
                try:
                    response = self.http(url, token=token)
                except urllib.error.HTTPError as error:
                    code = error.code
                    error.close()
                    if code == 401:
                        self._invalidate_secret()
                    raise RuntimeError("Google events failed (HTTP " + str(code) + ")") from None
                found.extend((meta, e) for e in response.get("items", []))
                if not response.get("nextPageToken"): break
                args["pageToken"] = response["nextPageToken"]
        return normalize_events(found[:MAX_EVENTS])
    def create(self, calendar_id, body):
        """events.insert. Needs the calendar.events grant; the caller builds `body` with
        calmodel.google_event_body."""
        if not self.can_write():
            raise PermissionError("Grant write access to add events")
        url = API + "/calendars/" + urllib.parse.quote(calendar_id or "primary", safe="") + "/events"
        try:
            created = self.http(url, token=self.token(), json_body=body, method="POST")
        except urllib.error.HTTPError as error:
            # Never surface a response body; the status is enough to act on.
            code = error.code
            error.close()
            if code == 401:
                self._invalidate_secret()
            if code in (401, 403): raise PermissionError("Grant write access to add events") from None
            raise RuntimeError("Google refused the event (HTTP " + str(code) + ")") from None
        return {"id": str(created.get("id", "")), "link": _https(created.get("htmlLink", ""))}

def _rfc3339(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")

def _https(link):
    try: return safe_url(str(link or ""))[:2048]
    except ValueError: return ""

def _parse_instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()

def normalize_events(items, now=None):
    """Google events (optionally as (calendar meta, event) pairs) -> calmodel events.
    Cancelled and declined occurrences are dropped; one meeting on two selected calendars
    shows once. `now` (legacy) drops events that have already ended."""
    result, seen = [], set()
    for item in items:
        meta, event = item if isinstance(item, tuple) else ({}, item)
        if event.get("status") == "cancelled":
            continue
        if any(a.get("self") and a.get("responseStatus") == "declined" for a in event.get("attendees", [])):
            continue
        start, end = event.get("start", {}), event.get("end", {})
        all_day = "date" in start and "dateTime" not in start
        try:
            if all_day:
                start_date = date.fromisoformat(start["date"]).isoformat()
                end_date = date.fromisoformat(end.get("date") or start["date"]).isoformat()
                start_ts = end_ts = None
            else:
                start_ts = _parse_instant(start["dateTime"])
                end_ts = _parse_instant(end.get("dateTime") or start["dateTime"])
                start_date = end_date = None
        except (KeyError, ValueError, TypeError):
            continue
        if now is not None and end_ts is not None and end_ts <= now:
            continue
        cal_id = str(meta.get("id", ""))[:256]
        ident = str(event.get("id", ""))[:256]
        start_part = start_ts if not all_day else start_date
        ical_uid = event.get("iCalUID")
        identity = ("uid", ical_uid, start_part) if ical_uid else ("id", cal_id, ident, start_part)
        if identity in seen: continue
        seen.add(identity)
        links = [e.get("uri", "") for e in event.get("conferenceData", {}).get("entryPoints", []) if e.get("entryPointType") == "video"]
        links.append(event.get("hangoutLink", ""))
        join = next((j for j in (_https(link) for link in links) if j), "")
        reminders = event.get("reminders") or {}
        if reminders.get("useDefault", True) is not False:
            minutes = list(meta.get("reminders") or [])
        else:
            minutes = [int(r["minutes"]) for r in reminders.get("overrides", [])
                       if r.get("method") == "popup" and isinstance(r.get("minutes"), int)]
        result.append({"key": f"{cal_id}:{ident}@{start_part}", "id": ident,
                       "title": str(event.get("summary") or "(untitled)")[:256],
                       "allDay": all_day, "start": start_ts, "end": end_ts, "startDate": start_date, "endDate": end_date,
                       "calendarId": cal_id, "calendar": str(meta.get("name", ""))[:128],
                       "color": meta.get("color", ""), "location": str(event.get("location") or "")[:256],
                       "join": join, "link": _https(event.get("htmlLink", "")),
                       "reminders": sorted(set(m for m in minutes if 0 <= m <= 40320))[:8],
                       "recurring": bool(event.get("recurringEventId"))})
    return sorted(result, key=lambda e: (e["start"] if e["start"] is not None else
                                         datetime.fromisoformat(e["startDate"]).timestamp(), e["title"]))

def upcoming_meetings(events, now, days=2):
    """The legacy `meetings` list: timed events not yet ended, starting within `days`."""
    return [{"id": e["id"], "key": e["key"], "title": e["title"], "start": e["start"], "end": e["end"], "join": e["join"]}
            for e in events if not e["allDay"] and e["end"] > now and e["start"] < now + days * 86400]
