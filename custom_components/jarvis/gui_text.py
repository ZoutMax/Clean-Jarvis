"""Clean Jarvis steps 243-248 (GUI review 2026-11-22): plain words for the panel. Nothing here names a home, room or device.

  human_lag      a delay in seconds as people say it ("right after", "about 40 s later", "about 4 min later")
  friendly       an entity id as its friendly name (the id itself only when Home Assistant has no name)
  suggestions    learned suggestions without nonsense pairs (the same device on both sides, a switch and its own wrapper, two
                 entities with the same name) or a manual heater, with friendly names and human delays in every text, and chip
                 names for the panel (entity_names)
  is_room        an area that is a room: it holds a presence / motion / occupancy sensor, a light, a climate device or a media
                 player, or the floor plan has it; a helper area such as one for system, weather or energy sensors is no room
"""
from __future__ import annotations

import re

ENTITY_RE = re.compile(r"(?<![\w.])([a-z_]+)\.([a-z0-9_]+)(?![\w.])")
LAG_RE = re.compile(r"~\s*(\d+)\s*s\b(\s+later)?")
KNOWN_DOMAINS = frozenset(("light", "switch", "fan", "climate", "cover", "lock", "media_player", "scene", "script", "automation",
                           "sensor", "binary_sensor", "input_boolean", "input_number", "input_select", "camera", "person",
                           "device_tracker", "vacuum", "humidifier", "water_heater", "button", "number", "select", "alarm_control_panel",
                           "remote", "siren", "valve", "event", "zone", "weather", "calendar", "todo"))


def human_lag(seconds) -> str:
    try:
        s = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "shortly after"
    if s < 10:
        return "right after"
    if s < 60:
        return "about %d s later" % (int(round(s / 5.0)) * 5 or s)
    if s < 3600:
        m = int(round(s / 60.0))
        return "about %d min later" % m
    h = s / 3600.0
    return "about %s h later" % (("%.1f" % h).rstrip("0").rstrip("."))


def friendly(hass, entity_id) -> str:
    eid = str(entity_id or "")
    try:
        st = hass.states.get(eid)
        name = str(st.attributes.get("friendly_name") or "").strip() if st is not None else ""
        if name:
            return name
    except Exception:  # noqa: BLE001
        pass
    try:
        from homeassistant.helpers import entity_registry as er
        ent = er.async_get(hass).async_get(eid)
        name = str(getattr(ent, "name", None) or getattr(ent, "original_name", None) or "") if ent is not None else ""
        if name:
            return name
    except Exception:  # noqa: BLE001
        pass
    return eid


def humanize(hass, text, ids=()) -> str:
    """Entity ids in a text become friendly names (only ids Home Assistant knows, or the given ones); '~234s later' becomes
    'about 4 min later'."""
    if not isinstance(text, str) or not text:
        return text
    known = {str(i) for i in ids or ()}

    def name(m):
        eid = m.group(0)
        if eid in known or (m.group(1) in KNOWN_DOMAINS and _exists(hass, eid)):
            return friendly(hass, eid)
        return eid
    out = ENTITY_RE.sub(name, text)
    return LAG_RE.sub(lambda m: human_lag(m.group(1)), out)


def _exists(hass, eid) -> bool:
    try:
        if hass.states.get(eid) is not None:
            return True
        from homeassistant.helpers import entity_registry as er
        return er.async_get(hass).async_get(eid) is not None
    except Exception:  # noqa: BLE001
        return False


def _norm(name) -> str:
    return re.sub(r"[\W_]+", " ", str(name or "").casefold()).strip()


def _source_of(ent) -> str:
    """The switch a switch_as_x wrapper (or any helper that names one source entity) stands for, else ''."""
    try:
        opts = getattr(ent, "options", None) or {}
        for v in (opts.get("switch_as_x") or {}).values() if isinstance(opts.get("switch_as_x"), dict) else ():
            if isinstance(v, str) and "." in v:
                return v
    except Exception:  # noqa: BLE001
        pass
    return ""


def same_thing(hass, a, b) -> bool:
    """True when two entities are one device: the same device (or its twin of another integration), a switch and its own
    wrapper (switch_as_x, by the wrapper's config entry or its source option), or the same friendly name."""
    if not a or not b:
        return False
    if a == b or _norm(friendly(hass, a)) == _norm(friendly(hass, b)):
        return True
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        ea, eb = reg.async_get(a), reg.async_get(b)
    except Exception:  # noqa: BLE001
        return False
    if ea is None or eb is None:
        return False
    da, db = getattr(ea, "device_id", None), getattr(eb, "device_id", None)
    if da and da == db:
        return True
    try:
        from .local_engine import _jh_device_twins
        twins = _jh_device_twins(hass)
        if da and db and (db in (twins.get(da) or ()) or da in (twins.get(db) or ())):
            return True
    except Exception:  # noqa: BLE001
        pass
    for x, y in ((ea, b), (eb, a)):
        if _source_of(x) == y:
            return True
        if getattr(x, "platform", None) == "switch_as_x":
            try:
                entry = hass.config_entries.async_get_entry(getattr(x, "config_entry_id", None))
                if entry is not None and (entry.options or {}).get("entity_id") in (y, getattr(reg.async_get(y), "id", None)):
                    return True
            except Exception:  # noqa: BLE001
                pass
    return False


def _manual(hass, eid) -> bool:
    try:
        from .local_engine import _jh_is_manual
        return bool(_jh_is_manual(hass, eid))
    except Exception:  # noqa: BLE001
        return False


def suggestions(hass, items) -> list:
    """The panel's learned suggestions, cleaned (see the module text). A broken item is kept as it was."""
    out = []
    for s in items or []:
        if not isinstance(s, dict):
            out.append(s)
            continue
        try:
            ents = [e for e in (s.get("entities") or []) if isinstance(e, str)]
            if any(_manual(hass, e) for e in ents):
                continue
            if len(ents) >= 2 and any(same_thing(hass, x, y) for i, x in enumerate(ents) for y in ents[i + 1:]):
                continue
            c = dict(s)
            for k in ("description", "why_headline", "title"):
                if isinstance(c.get(k), str):
                    c[k] = humanize(hass, c[k], ents)
            if isinstance(c.get("evidence"), list):
                c["evidence"] = [humanize(hass, e, ents) if isinstance(e, str) else e for e in c["evidence"]]
            c["entity_names"] = [{"id": e, "name": friendly(hass, e)} for e in ents]
            out.append(c)
        except Exception:  # noqa: BLE001
            out.append(s)
    return out


# ---------------------------------------------------------------------------------------------------- rooms (step 247)
ROOM_DOMAINS = ("light", "climate", "media_player", "fan", "cover", "vacuum", "humidifier")
PRESENCE_CLASSES = ("occupancy", "presence", "motion")


def room_area_ids(hass) -> set | None:
    """The areas that are rooms: they hold a presence / motion / occupancy sensor, a light, a climate device, a media player,
    a fan, a cover, a vacuum or a humidifier (by entity or by its device), or a camera. None when the registries cannot be
    read (then every area counts, as before)."""
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        ereg, dreg = er.async_get(hass), dr.async_get(hass)
        devs = getattr(dreg, "devices", {}) or {}
        out = set()
        for ent in list((getattr(ereg, "entities", {}) or {}).values()):
            if getattr(ent, "disabled_by", None) or getattr(ent, "entity_category", None):
                continue
            eid = str(getattr(ent, "entity_id", "") or "")
            dom = eid.split(".", 1)[0]
            area = getattr(ent, "area_id", None)
            if not area and getattr(ent, "device_id", None):
                dev = devs.get(ent.device_id) if hasattr(devs, "get") else None
                area = getattr(dev, "area_id", None)
            if not area:
                continue
            if dom in ROOM_DOMAINS or dom == "camera":
                out.add(area)
                continue
            if dom == "binary_sensor":
                st = hass.states.get(eid)
                dc = (st.attributes.get("device_class") if st is not None else None) or getattr(ent, "device_class", None) \
                    or getattr(ent, "original_device_class", None)
                if dc in PRESENCE_CLASSES:
                    out.add(area)
        return out
    except Exception:  # noqa: BLE001
        return None


def is_room(hass, area_id, rooms=None) -> bool:
    rooms = room_area_ids(hass) if rooms is None else rooms
    return True if rooms is None else area_id in rooms


# ---------------------------------------------------------------------------------------------------- activity feed (step 243)
NOISE_PLATFORMS = ("mobile_app",)


def _device_name(hass, device_id) -> str:
    try:
        from homeassistant.helpers import device_registry as dr
        dev = dr.async_get(hass).async_get(device_id)
        return str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or "") if dev is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def tidy_feed(hass, entries) -> list:
    """The activity feed without noise and repeats: rows about a phone or app sensor (the companion app's mic, speakerphone,
    charging, ...) or a diagnostic / configuration entity are left out; rows of ONE device in the same minute with the same
    change (a camera's motion, cell motion and person sensors) become one line named after the device. Rows without an entity
    stay as they are. Order kept (the first row of a group stands for it)."""
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
    except Exception:  # noqa: BLE001
        reg = None
    out, groups = [], {}
    for e in entries or []:
        if not isinstance(e, dict):
            out.append(e)
            continue
        eid = str(e.get("entity_id") or "")
        ent = reg.async_get(eid) if (reg is not None and eid) else None
        if ent is not None and (getattr(ent, "platform", None) in NOISE_PLATFORMS or getattr(ent, "entity_category", None)):
            continue
        dev = getattr(ent, "device_id", None) if ent is not None else None
        msg = str(e.get("message") or "")
        tail = msg.split(": ", 1)[1] if ": " in msg else ""
        if not dev or not tail:
            out.append(e)
            continue
        key = (dev, str(e.get("timestamp") or "")[:16], tail)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"row": dict(e), "names": []}
            out.append(g["row"])
        g["names"].append(friendly(hass, eid))
    for g in groups.values():
        names = list(dict.fromkeys(g["names"]))
        if len(names) < 2:
            continue
        dname = _device_name(hass, g["row"].get("_jh_dev") or "") or ""
        if not dname:
            try:
                dname = _device_name(hass, reg.async_get(g["row"]["entity_id"]).device_id)
            except Exception:  # noqa: BLE001
                dname = ""
        dname = dname or names[0]
        low = dname.casefold()
        parts = [n[len(dname):].strip(" -:") if n.casefold().startswith(low) and len(n) > len(dname) else n for n in names]
        tail = str(g["row"].get("message") or "").split(": ", 1)[1]
        g["row"]["message"] = "%s: %s: %s" % (dname, ", ".join(parts), tail)
        g["row"]["jh_name"] = dname
    return out


# ---------------------------------------------------------------------------------------------------- rooms (step 246)
ROOM_CAPS = frozenset(("mmwave", "light", "climate", "door", "lock", "sat"))
NOT_A_ROOM = "not_a_room"


def _label_ids_named(hass, wanted) -> set:
    try:
        from homeassistant.helpers import label_registry as lr
        out = set()
        for lab in list(lr.async_get(hass).async_list_labels()):
            lid = str(getattr(lab, "label_id", "") or "")
            name = re.sub(r"[\s-]+", "_", str(getattr(lab, "name", "") or "").strip().casefold())
            if wanted in (lid.casefold(), name):
                out.add(lid)
        return out | {wanted}
    except Exception:  # noqa: BLE001
        return {wanted}


def room_ok(hass, area_id, caps) -> bool:
    """An area counts as a room when it holds a presence / motion sensor, a light, a climate device, a door or window sensor,
    a lock or a voice satellite (a speaker, a camera or plugs alone do not make a room: an area for system, weather or energy
    devices is no room), and it does not carry the label "Not a room" (Settings > Areas, labels and zones), which always wins."""
    try:
        from homeassistant.helpers import area_registry as ar
        area = ar.async_get(hass).async_get_area(area_id)
        labels = set(getattr(area, "labels", None) or ())
        if labels & _label_ids_named(hass, NOT_A_ROOM):
            return False
    except Exception:  # noqa: BLE001
        pass
    return bool(set(caps or ()) & ROOM_CAPS)

