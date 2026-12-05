"""Clean Jarvis step 186: who lives here. A person who carries the "not resident" label (Home Assistant label, its name set in
JARVIS Settings > Persona & Core, default "Not resident") is no resident: a guest login, a shared tablet, or JARVIS's own user.
Such a person and their own phones / tablets (the device trackers linked to that person, and any tracker that carries the label
itself or whose device does) never count as "someone is home" for JARVIS: not for the intrusion and away checks, not for the
observer's "open window while away" reasoning, not for announcements, arrival greetings or package alerts, and they get none of
the house's alert pushes as a person.

Read live from the registries every time, so added, removed and relabelled people follow by themselves. When a registry cannot be
read, nobody is left out (the behaviour before this step). Nothing here names a person, a room or a device.
"""
from __future__ import annotations

import re

OPTION = "jh_not_resident_label"
DEFAULT_LABEL = "Not resident"
LEGACY_ID = "not_resident"    # the label id Home Assistant makes for "Not resident" (and the id step 158 used)
MAX_LABEL = 60


def _norm(text) -> str:
    """Case, spaces, dashes and underscores do not matter: "Not resident" = "not_resident" = "not-resident"."""
    return re.sub(r"[\s_\-]+", "_", str(text or "").strip().casefold()).strip("_")


def clean_label(value) -> str:
    """The label name as stored: plain text, 1-60 characters. Raises ValueError otherwise."""
    if value is None:
        return DEFAULT_LABEL
    if not isinstance(value, str):
        raise ValueError("A label name (text)")
    value = " ".join(value.split())
    if not value:
        return DEFAULT_LABEL
    if len(value) > MAX_LABEL or any(ord(ch) < 32 for ch in value):
        raise ValueError("A label name of at most %d characters" % MAX_LABEL)
    return value


def label_name(hass) -> str:
    """The label name set in JARVIS (default "Not resident")."""
    try:
        from . import jarvis_config
        from .directive_helper import get_entry
        value = jarvis_config.runtime_get(hass, get_entry(hass), OPTION, DEFAULT_LABEL)
        return clean_label(value) if isinstance(value, str) else DEFAULT_LABEL
    except Exception:  # noqa: BLE001
        return DEFAULT_LABEL


def label_ids(hass) -> set:
    """The label ids that mean "not resident": every label whose id or name matches the configured name, plus that name as an
    id itself (and the default id), so an unreadable label registry still sees the usual ids."""
    want = _norm(label_name(hass))
    out = {want} | ({LEGACY_ID} if want == LEGACY_ID else set())
    try:
        from homeassistant.helpers import label_registry as lr
        for lab in list(lr.async_get(hass).async_list_labels()):
            lid = str(getattr(lab, "label_id", "") or "")
            if want in (_norm(lid), _norm(getattr(lab, "name", ""))):
                out.add(lid)
    except Exception:  # noqa: BLE001
        pass
    return {i for i in out if i}


def _labelled(entry, ids) -> bool:
    return entry is not None and bool(set(getattr(entry, "labels", None) or ()) & ids)


def excluded(hass) -> tuple:
    """(person entity ids, device tracker entity ids) that never count as someone home. Never raises: ((), ()) when the
    registries cannot be read."""
    try:
        from homeassistant.helpers import entity_registry as er
        ents = er.async_get(hass)
        ids = label_ids(hass)
        try:
            from homeassistant.helpers import device_registry as dr
            devs = dr.async_get(hass)
        except Exception:  # noqa: BLE001
            devs = None
        persons, trackers = set(), set()
        for st in hass.states.async_all("person"):
            if _labelled(ents.async_get(st.entity_id), ids):
                persons.add(st.entity_id)
                for t in (st.attributes.get("device_trackers") or ()):
                    trackers.add(str(t))
        for st in hass.states.async_all("device_tracker"):
            entry = ents.async_get(st.entity_id)
            if _labelled(entry, ids):
                trackers.add(st.entity_id)
                continue
            dev_id = getattr(entry, "device_id", None) if entry is not None else None
            if dev_id and devs is not None and _labelled(devs.async_get(dev_id), ids):
                trackers.add(st.entity_id)
        return persons, trackers
    except Exception:  # noqa: BLE001
        return set(), set()


def resident_states(hass, domain: str) -> list:
    """The person or device_tracker states that count for "someone is home"."""
    states = list(hass.states.async_all(domain))
    persons, trackers = excluded(hass)
    skip = persons if domain == "person" else trackers if domain == "device_tracker" else set()
    return [s for s in states if s.entity_id not in skip]


def is_resident_entity(hass, entity_id) -> bool:
    persons, trackers = excluded(hass)
    return entity_id not in persons and entity_id not in trackers


def filter_devices(hass, devices, domain: str) -> list:
    """The same filter for WorldModel.devices() rows (dicts with entity_id)."""
    persons, trackers = excluded(hass)
    skip = persons if domain == "person" else trackers
    return [d for d in (devices or []) if (d.get("entity_id") if isinstance(d, dict) else None) not in skip]


def anyone_home(hass) -> bool:
    """A resident person or a resident's tracker reads home (no motion sensors here)."""
    return any(str(s.state).lower() == "home" for s in resident_states(hass, "person")) \
        or any(str(s.state).lower() == "home" for s in resident_states(hass, "device_tracker"))


def excluded_notify_services(hass, extra_users=()) -> set:
    """The phone push services (notify.mobile_app_*) of non-residents: apps whose device carries an excluded tracker, apps
    signed in with an extra login (JARVIS's own user, step 187). House alerts to "every phone" leave these out."""
    out = set()
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from homeassistant.util import slugify
        _persons, trackers = excluded(hass)
        ents = er.async_get(hass)
        tracker_devices = {getattr(ents.async_get(t), "device_id", None) for t in trackers} - {None}
        users = {u for u in (extra_users or ()) if u}
        for entry in hass.config_entries.async_entries("mobile_app"):
            data = getattr(entry, "data", None) or {}
            name = data.get("device_name")
            if not name:
                continue
            mine = data.get("user_id") in users
            if not mine and tracker_devices:
                try:
                    mine = any(d.id in tracker_devices for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id))
                except Exception:  # noqa: BLE001
                    mine = False
            if mine:
                out.add(slugify("mobile_app_" + str(name)))
    except Exception:  # noqa: BLE001
        pass
    return out
