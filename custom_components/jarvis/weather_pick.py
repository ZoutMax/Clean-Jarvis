"""Clean Jarvis (step 196): which weather service and which outdoor sensors JARVIS reads.

Upstream JARVIS took the FIRST weather.* entity everywhere (quick answers, briefings, the live context, the forecast tool, the
freeze check), so a home with two weather services could get the one it does not want, and a measured outdoor sensor was only
found by an "outdoor" in its entity id.

  * Preferred weather service (jh_weather_entity, Settings > Persona & Core): empty = automatic (the first weather entity that
    is available). A chosen one that is gone or unavailable falls back to automatic, so JARVIS never goes quiet.
  * Outdoor temperature and humidity, found dynamically: an available numeric sensor with device class temperature or
    humidity that is labelled "Outdoor" (the entity, its device or its area carries a label named Outdoor / Outside /
    Outdoors, any case) or that sits in an outdoor-type area (area or floor name such as Balcony, Garden, Terrace, Patio,
    Yard, Porch, Outside ...; the word list the panel uses for cameras, plus outdoor.py's area names). Labelled sensors win
    over area ones. JARVIS's own outdoor settings count as well: outdoor_areas (extra area names), outdoor_entities (forced
    outdoor, like a label) and indoor_entities (never outdoor, the owner's word is final). Water, soil, fridge and device
    temperatures are never outdoor air. A sensor added later is found at once.
    Upstream's last resort (an "outdoor" / "outside" in the entity id or name) stays as the final fallback.
Quick answers ("what's it like outside"), the briefings, the live context and the freeze check say the measured outdoor
value next to the weather service's; the freeze check prefers the measured one.
"""
from __future__ import annotations

import re

KEY = "jh_weather_entity"
_EID = re.compile(r"^weather\.[a-z0-9_]{1,200}$")
OUT_LABELS = ("outdoor", "outdoors", "outside")
OUTDOOR = re.compile(r"(?:^|[^a-z])(?:balcon(?:y|ies)|garden|terrace|patio|yard|backyard|porch|deck|driveway|outdoors?|outside|"
                     r"exterior|veranda|carport|rooftop|roof terrace|balkon|tuin|terras|oprit|buiten|garten|terrasse|einfahrt|"
                     r"aussen|außen|jardin|jardín|terraza|exterieur|extérieur)(?![a-z])", re.I)
BAD = ("unavailable", "unknown", "", "none")
NOT_AIR = re.compile(r"(?:^|[^a-z])(?:water|pool|soil|fridge|freezer|probe|cpu|battery|device|chip|internal|boiler|tank|"
                     r"aquarium|meat|oven)(?![a-z])", re.I)


def clean_entity(value) -> str:
    """"" (automatic) or a weather entity id. A ValueError carries a message for the panel."""
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not _EID.match(value.strip().lower()):
        raise ValueError("Choose a weather entity (weather.*) or Automatic")
    return value.strip().lower()


def _setting(hass) -> str:
    try:
        from . import jarvis_config
        entry = None
        try:
            from .optional_pages import _entry
            entry = _entry(hass)
        except Exception:  # noqa: BLE001
            pass
        return clean_entity(jarvis_config.runtime_get(hass, entry, KEY, "") or "")
    except Exception:  # noqa: BLE001 - unreadable or invalid: automatic
        return ""


def _ok(st) -> bool:
    return st is not None and str(getattr(st, "state", "") or "").lower() not in BAD


def weather_state(hass):
    """The weather entity JARVIS reads: the preferred one while it is available, else the first available one (else the first
    one at all, as upstream did). None when the home has none."""
    try:
        all_w = list(hass.states.async_all("weather"))
    except Exception:  # noqa: BLE001
        return None
    want = _setting(hass)
    if want:
        st = hass.states.get(want)
        if _ok(st):
            return st
    for st in all_w:
        if _ok(st):
            return st
    return all_w[0] if all_w else None


def weather_entity_id(hass) -> str | None:
    st = weather_state(hass)
    return st.entity_id if st is not None else None


def weather_list(hass) -> list:
    """The ones to choose from, for the panel: [{entity_id, name, state}]."""
    out = []
    try:
        for st in hass.states.async_all("weather"):
            out.append({"entity_id": st.entity_id, "name": str(st.attributes.get("friendly_name") or st.entity_id),
                        "state": str(st.state)})
    except Exception:  # noqa: BLE001
        pass
    return sorted(out, key=lambda x: x["name"].casefold())


# ---- outdoor sensors
def _norm(x) -> str:
    return re.sub(r"[\s_\-]+", "_", str(x or "").strip().casefold())


def _label_ids(hass) -> set:
    ids = set(OUT_LABELS)
    try:
        from homeassistant.helpers import label_registry as lr
        for lab in lr.async_get(hass).async_list_labels():
            if _norm(getattr(lab, "name", "")) in OUT_LABELS or _norm(getattr(lab, "label_id", "")) in OUT_LABELS:
                ids.add(lab.label_id)
    except Exception:  # noqa: BLE001
        pass
    return ids


def _cfg(key: str) -> list:
    """JARVIS's own outdoor settings (outdoor.py): outdoor_areas, outdoor_entities, indoor_entities."""
    try:
        from .outdoor import _cfg_list
        return list(_cfg_list(key))
    except Exception:  # noqa: BLE001
        return []


def _extra_outdoor_areas(hass) -> set:
    try:
        from .outdoor import DEFAULT_OUTDOOR_AREAS
        base = set(DEFAULT_OUTDOOR_AREAS) - {"pool", "shed", "front_door"}   # a pool's water, a shed's air, a door: not outside air
    except Exception:  # noqa: BLE001
        base = set()
    return {_norm(x) for x in base | set(_cfg("outdoor_areas"))}


def outdoor_area_ids(hass) -> set:
    """Areas that are outdoors: by name, id or alias, by their floor's name, by JARVIS's outdoor_areas setting, or labelled."""
    out = set()
    labels = _label_ids(hass)
    extra = _extra_outdoor_areas(hass)
    try:
        from homeassistant.helpers import area_registry as ar
        areas = ar.async_get(hass).async_list_areas()
    except Exception:  # noqa: BLE001
        return out
    floors = {}
    try:
        from homeassistant.helpers import floor_registry as fr
        floors = {f.floor_id: f for f in fr.async_get(hass).async_list_floors()}
    except Exception:  # noqa: BLE001
        pass
    for a in areas:
        aid = getattr(a, "id", None) or getattr(a, "area_id", None)
        if not aid:
            continue
        names = [str(getattr(a, "name", "") or ""), str(aid)] + [str(x) for x in (getattr(a, "aliases", None) or [])]
        fl = floors.get(getattr(a, "floor_id", None))
        if fl is not None:
            names.append(str(getattr(fl, "name", "") or ""))
        if (any(OUTDOOR.search(n) for n in names) or any(_norm(n) in extra for n in names)
                or set(getattr(a, "labels", None) or ()) & labels):
            out.add(aid)
    return out


def _num(st):
    try:
        return float(st.state)
    except (TypeError, ValueError):
        return None


def outdoor_sensors(hass) -> dict:
    """{"temperature": state or None, "humidity": state or None}: the measured outdoor values (see the module text)."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    try:
        ents, devs = er.async_get(hass), dr.async_get(hass)
    except Exception:  # noqa: BLE001
        ents = devs = None
    import fnmatch
    labels = _label_ids(hass)
    outdoor = outdoor_area_ids(hass)
    indoor_globs, outdoor_globs = _cfg("indoor_entities"), _cfg("outdoor_entities")
    found = {"temperature": [], "humidity": []}
    for st in hass.states.async_all("sensor"):
        dc = st.attributes.get("device_class")
        if dc not in found or not _ok(st) or _num(st) is None:
            continue
        eid, fname = st.entity_id.lower(), str(st.attributes.get("friendly_name") or "").lower()
        if any(fnmatch.fnmatch(eid, p) or fnmatch.fnmatch(fname, p) for p in indoor_globs):
            continue   # the owner's word is final (JARVIS setting indoor_entities)
        if NOT_AIR.search(eid + " " + fname):
            continue   # a water, soil, fridge or device temperature is no outdoor air
        ent = ents.async_get(st.entity_id) if ents is not None else None
        dev = devs.async_get(ent.device_id) if (devs is not None and ent is not None and getattr(ent, "device_id", None)) else None
        area = (getattr(ent, "area_id", None) if ent is not None else None) or (getattr(dev, "area_id", None) if dev is not None else None)
        own = set(getattr(ent, "labels", None) or ()) | set(getattr(dev, "labels", None) or ())
        if own & labels or any(fnmatch.fnmatch(eid, p) or fnmatch.fnmatch(fname, p) for p in outdoor_globs):
            rank = 0
        elif area and area in outdoor:
            rank = 1
        else:
            name = (st.entity_id + " " + str(st.attributes.get("friendly_name") or "")).lower()
            if not ("outdoor" in name or "outside" in name):
                continue
            rank = 2
        found[dc].append((rank, st.entity_id, st))
    return {k: (sorted(v, key=lambda x: (x[0], x[1]))[0][2] if v else None) for k, v in found.items()}


def _val(st) -> str:
    v = _num(st)
    return ("%g" % round(v, 1)) if v is not None else str(st.state)


def outdoor_text(hass, lang: str = "en") -> str:
    """'Measured outside: 4.2 °C, humidity 81 %' (or the German words), or '' without an outdoor sensor."""
    try:
        s = outdoor_sensors(hass)
    except Exception:  # noqa: BLE001
        return ""
    parts = []
    t, h = s.get("temperature"), s.get("humidity")
    if t is not None:
        parts.append("%s %s" % (_val(t), t.attributes.get("unit_of_measurement") or "°"))
    if h is not None:
        parts.append(("Luftfeuchte %s %s" if lang == "de" else "humidity %s %s") % (_val(h), h.attributes.get("unit_of_measurement") or "%"))
    if not parts:
        return ""
    return ("Draußen gemessen: " if lang == "de" else "Measured outside: ") + ", ".join(parts)


def outdoor_temperature(hass):
    """(value, unit, entity_id) of the measured outdoor temperature, or None."""
    try:
        t = outdoor_sensors(hass).get("temperature")
    except Exception:  # noqa: BLE001
        return None
    if t is None:
        return None
    return _num(t), t.attributes.get("unit_of_measurement"), t.entity_id


def panel_info(hass) -> dict:
    """For Settings: the weather entities, the one in use and the outdoor sensors found."""
    out = {"jh_weather_list": weather_list(hass), "jh_weather_used": weather_entity_id(hass)}
    try:
        s = outdoor_sensors(hass)
        out["jh_outdoor_sensors"] = {k: (v.entity_id if v is not None else None) for k, v in s.items()}
    except Exception:  # noqa: BLE001
        out["jh_outdoor_sensors"] = {"temperature": None, "humidity": None}
    return out
