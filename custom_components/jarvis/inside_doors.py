"""Clean Jarvis step 695: doors between rooms are not a way into the house.

The Core setting intrusion_inside_doors is a list of door / opening entity ids. A listed entity is never an entry point for the
intrusion rules: an open one starts no alert and no investigation, and counts for nothing in the two-signal rule. Doors to the
outside, windows and a person on an indoor camera behave as before. An empty list (the default) changes nothing.
Nothing here names a door: the choices are read live from the existing door / opening sensors.
"""
from __future__ import annotations

import re

KEY = "intrusion_inside_doors"
MAX = 200
_ID = re.compile(r"^(binary_sensor|cover)\.[a-z0-9_]+$")
_BS_CLASSES = ("door", "window", "garage_door", "opening")
_COVER_CLASSES = ("door", "garage", "garage_door", "gate")


def clean(value, strict: bool = True) -> list:
    """A list of entity ids (lower case, no duplicates). strict: a bad value raises ValueError (panel / server save); not strict:
    bad entries are dropped (a form that already offered only valid choices)."""
    if value is None or value == "":
        return []
    if not isinstance(value, (list, tuple)):
        if strict:
            raise ValueError("A list of door entities is needed")
        return []
    out: list = []
    for item in value:
        eid = item.strip().lower() if isinstance(item, str) else ""
        if not _ID.match(eid) or len(eid) > 255:
            if strict:
                raise ValueError("Not a door or opening entity: %s" % str(item)[:60])
            continue
        if eid not in out:
            out.append(eid)
    if len(out) > MAX:
        if strict:
            raise ValueError("At most %d doors" % MAX)
        out = out[:MAX]
    return out


def ids(hass, config=None) -> frozenset:
    """The listed inside doors now (the settings are read each time, so a change counts at once)."""
    raw = None
    try:
        from .directive_helper import get_entry
        from .jarvis_config import runtime_get
        raw = runtime_get(hass, get_entry(hass), KEY, None)
    except Exception:  # noqa: BLE001 - unreadable settings = none listed
        raw = None
    if raw is None and config is not None:
        try:
            raw = config.get(KEY)
        except Exception:  # noqa: BLE001
            raw = None
    return frozenset(clean(raw, strict=False))


def door_options(hass, current=None) -> list:
    """Dropdown choices read live: every door / opening sensor and door cover, by name; a stored id that is gone stays in the list
    (marked) so it can be removed."""
    found = {}
    for dom, classes in (("binary_sensor", _BS_CLASSES), ("cover", _COVER_CLASSES)):
        try:
            states = hass.states.async_all(dom)
        except Exception:  # noqa: BLE001
            states = []
        for st in states:
            if st.attributes.get("device_class") in classes:
                found[st.entity_id] = str(st.attributes.get("friendly_name") or st.entity_id)
    opts = [{"value": e, "label": "%s (%s)" % (n, e)} for e, n in sorted(found.items(), key=lambda t: t[1].lower())]
    for eid in clean(current, strict=False):
        if eid not in found:
            opts.append({"value": eid, "label": "%s (not found)" % eid})
    return opts
