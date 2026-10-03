"""The quick-add shortcut, bound in Hyprland at runtime through `hyprctl eval` (Lua).

Ported from OmaCal's ShortcutModel.js (https://github.com/crmne/omacal, MIT,
Copyright (c) 2026 Carmine Paolino; itself adapted from OmaTasks): the same
parsing, the same conflict check against `hyprctl binds`, and a binding tagged
with its own description so OmaPill only ever unbinds what it bound. A shortcut
already taken by something else is refused, never stolen.
"""
from __future__ import annotations
import json
import re

DEFAULT = "ALT + SHIFT + SPACE"
DESCRIPTION = "OmaPill quick add"
COMMAND = "omarchy-shell shell summon io.github.joemc1470.omapill '{\"mode\":\"quickadd\"}'"
OWNER_GLOBAL = "__omapill_shortcut_owner"
MODIFIERS = {"SUPER": 64, "CTRL": 4, "ALT": 8, "SHIFT": 1}
ORDER = ("SUPER", "CTRL", "ALT", "SHIFT")
KEY_RE = re.compile(r"(?:[A-Z0-9]|F(?:[1-9]|[12][0-9]|3[0-5])|SPACE|RETURN|TAB|INSERT|DELETE|HOME|END|PAGE_UP|PAGE_DOWN)")

def parse(value):
    """"alt+shift+space" -> {"text": "ALT + SHIFT + SPACE", "mask": 9, "key": "SPACE"};
    "" -> an empty shortcut (turned off); None when it is not a usable shortcut."""
    raw = str(value or "").strip()
    if not raw: return {"text": "", "mask": 0, "key": ""}
    tokens = [t for t in re.split(r"\s*\+\s*|\s+", raw.upper()) if t]
    key = tokens.pop()
    if not KEY_RE.fullmatch(key): return None
    seen, mask = set(), 0
    for token in tokens:
        modifier = "CTRL" if token == "CONTROL" else token
        if modifier not in MODIFIERS or modifier in seen: return None
        seen.add(modifier); mask += MODIFIERS[modifier]
    if not mask: return None
    return {"text": " + ".join([m for m in ORDER if m in seen] + [key]), "mask": mask, "key": key}

def bindings(text):
    """`hyprctl binds` output -> [{modmask, key, description, submap, ...}]."""
    out = []
    for block in re.split(r"\n\s*\n", str(text)):
        entry = {}
        for line in block.split("\n"):
            m = re.match(r"^\s*(\w+):\s*(.*?)\s*$", line)
            if m: entry[m.group(1)] = m.group(2)
        entry["key"] = str(entry.get("key", "")).split(" + ")[-1].upper()
        try: entry["modmask"] = int(entry.get("modmask", ""))
        except ValueError: entry["modmask"] = -1
        if entry["key"]: out.append(entry)
    return out

def _same(binding, shortcut):
    return binding["modmask"] == shortcut["mask"] and binding["key"] == shortcut["key"] and not binding.get("submap")

def conflict(binds, shortcut):
    if not shortcut or not shortcut["text"]: return None
    return next((b for b in binds if _same(b, shortcut) and b.get("description") != DESCRIPTION), None)

def _lua(value):
    return json.dumps(value)   # ASCII-only JSON strings are valid Lua string literals

def register_code(binds, previous, nxt, owner):
    """Lua that drops OmaPill's own old binding(s) and binds `nxt` (if any)."""
    code = ""
    owned = [" + ".join([m for m in ORDER if b["modmask"] & MODIFIERS[m]] + [b["key"]])
             for b in binds if b.get("description") == DESCRIPTION and not b.get("submap")]
    done = []
    for value in owned + [previous, nxt]:
        if not value or value in done: continue
        done.append(value)
        shortcut = parse(value)
        if shortcut and shortcut["text"] and not conflict(binds, shortcut) and \
                any(_same(b, shortcut) and b.get("description") == DESCRIPTION for b in binds):
            code += "hl.unbind(" + _lua(shortcut["text"]) + "); "
    if nxt:
        code += ("hl.bind(" + _lua(nxt) + ", hl.dsp.exec_cmd(" + _lua(COMMAND) + "), {description=" + _lua(DESCRIPTION) + "}); ")
    return code + "_G." + OWNER_GLOBAL + " = " + _lua(owner)

def release_code(shortcut, owner):
    return ("if _G." + OWNER_GLOBAL + " == " + _lua(owner) + " then hl.unbind(" + _lua(shortcut) + "); _G."
            + OWNER_GLOBAL + " = nil end")

def plan(binds_text, setting, previous, owner):
    """Decide what to do for a `quickAddShortcut` setting.
    Returns (status, lua_code_or_None, registered_text)."""
    shortcut = parse(DEFAULT if setting is None else setting)
    if shortcut is None:
        return "Quick add: use modifiers and a key, for example ALT + SHIFT + SPACE.", None, previous
    binds = bindings(binds_text)
    if not binds_text.strip():
        return "Quick add: could not read Hyprland's shortcuts.", None, previous
    taken = conflict(binds, shortcut)
    if taken:
        return ("Quick add: " + shortcut["text"] + " is already assigned to " + (taken.get("description") or "another action") + ".",
                None, previous)
    if not shortcut["text"] and not previous and not any(b.get("description") == DESCRIPTION for b in binds):
        return "", None, ""
    return "", register_code(binds, previous, shortcut["text"], owner), shortcut["text"]
