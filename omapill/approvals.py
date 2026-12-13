from __future__ import annotations
import asyncio
import hashlib
import json
import re
import time
import uuid

KNOWN_PROVIDERS = frozenset({"Claude", "Codex", "AGY", "Juno", "Izzy"})
PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,23}$")
SAFE_TOOL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,31}$")


def sanitize_tool_name(value) -> str:
    if isinstance(value, str):
        cleaned = value.strip()
        if SAFE_TOOL_RE.fullmatch(cleaned):
            return cleaned
    return ""


def validate_provider(provider) -> str:
    if not isinstance(provider, str) or not PROVIDER_RE.fullmatch(provider):
        raise ValueError("Approval must identify its provider and session")
    return provider


class Approvals:
    def __init__(self, changed=lambda: None):
        self.pending = {}
        self.changed = changed

    def create(self, data, timeout=300):
        provider = data.get("provider")
        validate_provider(provider)
        if not data.get("session"):
            raise ValueError("Approval must identify its provider and session")
        details = json.dumps(data.get("details", {}), ensure_ascii=False, indent=2)
        if len(details) > 256 * 1024:
            raise ValueError("Request too large to review in OmaPill; use the agent UI")
        identity = uuid.uuid4().hex
        now = time.time()
        raw_details = data.get("details")
        raw_tool = ""
        if isinstance(raw_details, dict) and isinstance(raw_details.get("tool"), str):
            raw_tool = raw_details["tool"]
        elif isinstance(data.get("tool"), str):
            raw_tool = data["tool"]
        tool_name = sanitize_tool_name(raw_tool)
        record = {
            "id": identity,
            "provider": provider,
            "session": str(data["session"]),
            "title": str(data.get("title", "Permission requested")),
            "tool": tool_name,
            "cwd": str(data.get("cwd", "")),
            "details": details,
            "createdAt": now,
            "expires": now + min(300, max(1, timeout)),
        }
        record["fingerprint"] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        self.pending[identity] = (record, asyncio.get_running_loop().create_future())
        self.changed()
        return identity

    def records(self):
        return [dict(record) for record, _ in self.pending.values()]

    def wait(self, identity):
        # Capture before scheduling: the UI may resolve and remove this entry
        # before the waiter coroutine first runs.
        record, future = self.pending[identity]
        return self._wait(identity, record, future)

    async def _wait(self, identity, record, future):
        try:
            return await asyncio.wait_for(future, max(0, record["expires"] - time.time()))
        except asyncio.TimeoutError:
            return "deny"
        finally:
            self.pending.pop(identity, None)
            self.changed()

    def resolve(self, identity, fingerprint, decision):
        if decision not in ("allow", "deny"):
            raise ValueError("Choose Allow once or Deny")
        entry = self.pending.get(identity)
        if not entry:
            raise ValueError("This request is no longer pending")
        record, future = entry
        if record["fingerprint"] != fingerprint or record["expires"] <= time.time() or future.done():
            raise ValueError("This approval expired or was already answered")
        future.set_result(decision)
        # Remove synchronously so double-clicks cannot answer it twice.
        self.pending.pop(identity, None)
        self.changed()
        return {"decision": decision, "status": "sent"}

    def cancel(self, identity):
        entry = self.pending.pop(identity, None)
        if entry and not entry[1].done():
            entry[1].set_result("deny")
        self.changed()

    def close(self):
        for identity in list(self.pending):
            self.cancel(identity)
