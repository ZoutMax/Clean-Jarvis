"""Clean Jarvis optional "Apps lead names, rooms and devices" (step 185, jh_opt_apps). Admin only.

Step 261 (2026-11-22 dynamic-names audit S8, "the app data is the base"): ON by default (names and rooms follow the apps; the
switch stays in Settings > Optional pages for a home that wants it off). Deleting rooms and removing devices stay off by default.
A device the app moves to another room takes its entities along: an entity whose own area was only the device's old area is set
back to follow the device (an entity area set to anything else is a hand choice and stays).

Every connected phone-app integration that reports names (and rooms) LEADS, for every app account linked in Home Assistant
(every config entry of that integration), continuously: every 5 minutes and 30 s after a device registry change.

  * Names: a device takes its app's name. A rename or a swap between two devices simply follows (device names need not be
    unique, so there is no "name taken" block). The app's name is the device name the integration gave (name_by_user is
    cleared) or, while the integration has not caught up yet, name_by_user. An entity name that only copied the old device
    name is cleared, so the entity follows the device name again. Entity ids never change.
  * Rooms (sub-switches): the app's room is matched to a Home Assistant area by name, area id or one of the area's aliases
    (case and accents ignored). A missing area is created when "Create rooms" is on (default on). An area is DELETED only
    when "Delete rooms" is on (default off) AND an app once had that room AND no connected app has it any more (every app
    that reports rooms was read completely, 2 runs in a row) AND no device or entity is in it AND no automation, script or
    dashboard names it. Otherwise the administrators get a notification instead. Areas no app ever had (rooms made by hand,
    e.g. for Zigbee sensors) are never touched.
  * Devices: a device gone from its app is removed from Home Assistant only when "Remove devices" is on (default off), only
    when that app's list was read completely, only when the device belongs to that app account's config entry ALONE (never
    another integration's device, never one shared with another entry), and only after 2 runs in a row confirm it is gone
    (as Settings > Devices > Delete: the entry is taken off the device). The administrators are told what was removed
    (a notification and a private alert); while the switch is off they are told what WOULD be removed.

Apps read (each defensively; an integration that changes shape is skipped, nothing else changes):
  * Tuya / Smart Life, official integration, every account: names from its live device list (the app's current names),
    rooms where the cloud reports them (the older cloud-project login reads the room of each device). Tuya Local devices
    with the same device id follow the same name and room. A complete list: removals possible.
  * TP-Link / Tapo (tplink integration, plugs and cameras): the alias set in the app. Tapo control (HACS tapo_control):
    the camera alias. Not complete lists: no removals.
  * Tapo cameras added through ONVIF only (port of a PC helper): ONVIF carries no app alias. HA-side the alias can only be
    read over the camera's local API (pytapo) with the TP-Link cloud password, which Home Assistant holds only in a Tapo
    control entry. With one, an ONVIF Tapo camera (matched by MAC) takes its alias as name and moves to the area the alias
    names (an existing area only, never created); a factory alias ("Tapo C100", "C100_9F3E") keeps the model; a refused
    login is tried 3 times, 5 s apart. A camera that is also in the tplink or Tapo control integration (same MAC) takes
    that app name without a login. Without either, ONVIF cameras keep their names: a documented limit, not a guess.
Step 719 (the owner's rule: the Smart Life app leads device names; all of it dynamic): a Tuya device's only switch (light,
climate, fan, cover) is shown as "<device> <generic word>" ("<device> Socket"). Its entity name is set to empty, which Home
Assistant shows as the device name alone, so a rename in the app reaches the entity by itself. Devices with several keep
their suffixes; a name a person typed, and disabled or hidden entities, are never touched. (Verified on Home Assistant core
2026.12.3: an empty entity name shows the device name alone; a non-empty one gets the device name in front.) Each write is
checked on the entity's state: a core that keeps the feature name gets the name taken back and the device listed as held back.
While Rooms follow SmartLife is on and can read the app's rooms, the rooms of Tuya devices are left to it (their names still follow here). Checked on every run and after
device and entity registry changes; each change is a line of the run's notes.
Nothing names one home; everything is read from Home Assistant's registries and the integrations at run time.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_apps"
CREATE_KEY = "jh_apps_rooms_create"
DELETE_KEY = "jh_apps_rooms_delete"
REMOVE_KEY = "jh_apps_remove"
SUB_DEFAULTS = {CREATE_KEY: True, DELETE_KEY: False, REMOVE_KEY: False}
SHOWN_AFTER_S = 1   # step 719: how long the state gets to show a new entity name before it is checked
KEPT_RETRY_S = 3600   # step 719: a name the state did not show is tried again after this long (or when the device is renamed)
DEFAULT_ON = True   # step 261: names and rooms follow the apps unless switched off
STORE_KEY = "jarvis.apps_lead"
EVERY_S = 300
SETTLE_S = 30
CONFIRM_RUNS = 2
TAPO_TRIES = 3
TAPO_RETRY_S = 5
TAPO_TIMEOUT_S = 25
TAPO_FAIL_SKIP_S = 6 * 3600   # a camera that could not be read is left alone this long (repeated wrong logins lock a camera out)
NOTE_PREFIX = "jarvis_apps_lead_"
_STATE = "jh_apps_lead"


def norm(value) -> str:
    """Compare names and rooms without case, accents, underscores or extra spaces."""
    import unicodedata
    v = unicodedata.normalize("NFD", str(value or ""))
    v = "".join(c for c in v if not unicodedata.combining(c))
    return re.sub(r"[_\s]+", " ", v).strip().lower()


def norm_mac(mac) -> str:
    return re.sub(r"[^0-9a-f]", "", str(mac or "").lower())


def area_index(areas) -> dict:
    """{normalised name, area id or alias: area_id}; an area's own name wins over another area's alias."""
    out = {}
    for a in areas:
        out.setdefault(norm(a["name"]), a["area_id"])
    for a in areas:
        for n in [a["area_id"]] + list(a.get("aliases") or ()):
            out.setdefault(norm(n), a["area_id"])
    return out


def is_default_alias(alias, model) -> bool:
    """Empty, or what a camera calls itself out of the box: 'C100', 'Tapo C100', 'Tapo_C100_9F3E'."""
    if not alias:
        return True
    m = re.sub(r"(?i)^tapo[ _-]*", "", str(model or ""))
    if not m:
        return False
    return re.fullmatch(r"(?i)(tapo[ _-]*)?%s([ _-]*[0-9a-f]{2,8})?" % re.escape(m), str(alias).strip()) is not None


TUYA_PLATFORMS = ("tuya", "tuya_local")
GENERIC_SUFFIXES = {"switch": ("switch", "socket", "outlet", "plug", "indexed_switch", "indexed_socket"), "light": ("light",),
                    "climate": ("climate", "thermostat"), "fan": ("fan",), "cover": ("cover", "curtain", "blind")}
ENTITY_CHANGES = {"name", "original_name", "translation_key", "disabled_by", "hidden_by", "device_id", "entity_category"}


def _live(state) -> bool:
    """Step 719: a state whose friendly name says what the registry says. A restored or unavailable one carries the feature
    name alone and is not rewritten on a registry change."""
    return state is not None and not state.attributes.get("restored") and getattr(state, "state", None) != "unavailable"


def plain_names(ents) -> list:
    """Step 719: [(entity id, device id, kind)] of the Tuya entities that are to show their device's name alone: at most one
    per device, and none where another entity (not a setting, not disabled) shows it already, such as a fan's or a lamp's. ents:
    [{entity_id, device_id, platform, name, original_name, translation_key, has_entity_name, disabled_by, hidden_by,
    entity_category}]. The entity is the only one of its kind on its device (settings and diagnostics do not count, disabled
    ones do), has no entity name of its own (None: an empty one is done already, anything else was typed by a person) and its
    suffix is the generic word for the kind: the translation key, or without one the integration's name ("Switch 1")."""
    kinds = {}
    for e in ents:
        if e.get("device_id") and not e.get("entity_category"):
            kinds.setdefault((e["device_id"], str(e.get("entity_id", "")).split(".")[0]), []).append(e)
    out, alone = [], {}     # alone: device id: entities that show the device name already
    for e in ents:
        if e.get("device_id") and not e.get("entity_category") and not e.get("disabled_by") \
                and (e.get("name") == "" or (e.get("name") is None and e.get("has_entity_name") and not e.get("original_name"))):
            alone[e["device_id"]] = alone.get(e["device_id"], 0) + 1
    for (did, kind), group in kinds.items():
        words = GENERIC_SUFFIXES.get(kind)
        if not words or len(group) != 1:
            continue
        e = group[0]
        if e.get("platform") not in TUYA_PLATFORMS or e.get("name") is not None or e.get("disabled_by") or e.get("hidden_by"):
            continue
        if not e.get("has_entity_name") or not e.get("original_name"):
            continue                          # already the device name, or an old-style name that has no device part
        word = e.get("translation_key") or re.sub(r" \d+$", "", norm(e["original_name"]))
        if word in words:
            out.append((e["entity_id"], did, kind))
    wanting = [did for _, did, _ in out]
    return [row for row in out if not alone.get(row[1]) and wanting.count(row[1]) == 1]


async def show_device_names(hass, dev_reg, ent_reg) -> list:
    """Step 719: write the empty entity names plain_names asks for and check what the state then shows; one line per change.
    A name the state does not show is taken back (None) and nothing is claimed."""
    fields = ("entity_id", "device_id", "platform", "name", "original_name", "translation_key", "has_entity_name",
              "disabled_by", "hidden_by", "entity_category")
    lines, written = [], []
    kept = _state(hass).setdefault("suffix_kept", {})   # entity id: (line, device name, when), where the state kept the word
    for eid, did, kind in plain_names([{f: getattr(e, f, None) for f in fields} for e in list(ent_reg.entities.values())]):
        d = _jh_dev_get(dev_reg, did)
        was = kept.get(eid)
        if was and was[1] == str((d.name_by_user or d.name) if d is not None else did) and time.time() - was[2] < KEPT_RETRY_S:
            lines.append(was[0])
            continue
        kept.pop(eid, None)
        if not _live(hass.states.get(eid)):
            continue                                  # nothing to check against: nothing written, next run
        try:
            ent_reg.async_update_entity(eid, name="")
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS apps lead: an entity name was not set: %s", type(exc).__name__)
            continue
        written.append((eid, did, kind))
    if written:
        await asyncio.sleep(SHOWN_AFTER_S)
    for eid, did, kind in written:
        d = _jh_dev_get(dev_reg, did)
        name = str((d.name_by_user or d.name) if d is not None else did)
        state = hass.states.get(eid)
        shown = state.attributes.get("friendly_name") if _live(state) else None
        if shown is not None and shown.strip() == name.strip():
            lines.append("%s: %s now shows the device name" % (name, kind))
            continue
        try:
            ent_reg.async_update_entity(eid, name=None)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS apps lead: an entity name was not taken back: %s", type(exc).__name__)
        if shown is not None:      # no live state: nothing to check, tried again at the next run
            line = "%s: %s held back, this Home Assistant version keeps the feature name" % (name, kind)
            kept[eid] = (line, name, time.time())
            lines.append(line)
    return lines


def plan(snap: dict, reports: list, mem: dict, opts: dict) -> dict:
    """What the apps want changed, from plain data (tested without Home Assistant).

    snap: {"devices": {id: {name, name_by_user, area_id, config_entries}}, "entities": [{entity_id, device_id, area_id,
           name}], "areas": [{area_id, name, aliases}], "area_refs": {area_id: references in automations/scripts/dashboards}}
    reports: [{"source", "entry_id", "complete": bool, "rooms": bool (this app reports rooms), "owned": device ids this app
               account alone owns, "items": [{"device_id", "name", "room", "room_create": bool}]}]
    mem: {"app_rooms": [rooms an app once had, normalised], "missing": {device_id: runs}, "area_missing": {area_id: runs},
          "flags": {key: text}}
    opts: {CREATE_KEY, DELETE_KEY, REMOVE_KEY}
    Returns {"devices": {id: {name_by_user?, area_id? | area_name?}}, "entities": {entity_id: None}, "entity_areas": {entity_id:
             None} (step 261: entity areas that only copied the device's old area), "create": [names],
             "delete": [area_ids], "remove": [(device_id, entry_id)], "flags", "new_flags", "gone_flags", "notes", "mem"}"""
    devices, areas = snap.get("devices") or {}, snap.get("areas") or []
    mem = copy.deepcopy(mem or {})
    idx = area_index(areas)
    out = {"devices": {}, "entities": {}, "entity_areas": {}, "create": [], "delete": [], "remove": [], "flags": {}, "notes": []}
    seen, now_rooms = set(), set()
    room_apps, room_apps_complete = 0, True
    for rep in reports:
        if rep.get("rooms") or any(it.get("room") and it.get("room_create", True) for it in rep.get("items") or ()):
            room_apps += 1
            room_apps_complete = room_apps_complete and bool(rep.get("complete"))
        for it in rep.get("items") or ():
            did = it.get("device_id")
            d = devices.get(did)
            if d is None or did in seen:
                continue                      # the first app wins for a device (two accounts sharing it say the same)
            seen.add(did)
            upd = {}
            name = str(it.get("name") or "").strip()
            label = name or d.get("name_by_user") or d.get("name") or did
            if name:
                want = None if name == (d.get("name") or "") else name
                if (d.get("name_by_user") or None) != want:
                    upd["name_by_user"] = want
                    old = d.get("name_by_user") or d.get("name") or ""
                    out["notes"].append("name: %s -> %s" % (old or did, name))
                    for e in snap.get("entities") or ():   # an entity name that copied the old device name follows again
                        if e.get("device_id") == did and e.get("name") and old and norm(e["name"]) == norm(old):
                            out["entities"][e["entity_id"]] = None
            room = str(it.get("room") or "").strip()
            if room and it.get("room_elsewhere"):   # step 719: Rooms follow SmartLife moves it; the app still has the room
                now_rooms.add(norm(room))
            elif room:
                creatable = it.get("room_create", True)   # a camera alias may name a room; it never makes one
                aid = idx.get(norm(room))
                if creatable:
                    now_rooms.add(norm(room))
                if aid is None and creatable:
                    if opts.get(CREATE_KEY, True):
                        if norm(room) not in {norm(n) for n in out["create"]}:
                            out["create"].append(room)
                            out["notes"].append("new room: %s" % room)
                        upd["area_name"] = room
                    else:
                        out["flags"]["room:" + norm(room)] = (
                            "The app room \"%s\" has no area in Home Assistant. Switch on \"Create rooms\" or make the area in "
                            "Settings > Areas." % room)
                elif aid is not None and d.get("area_id") != aid:
                    upd["area_id"] = aid
                    out["notes"].append("room: %s -> %s" % (label, room))
            if ("area_id" in upd or "area_name" in upd) and d.get("area_id"):
                for e in snap.get("entities") or ():   # step 261: an entity area that copied the old room follows the device again
                    if e.get("device_id") == did and e.get("area_id") == d.get("area_id"):
                        out["entity_areas"][e["entity_id"]] = None
            if upd:
                out["devices"][did] = upd
    # ---- rooms no app has any more (only areas an app once had; only when every room app was read completely)
    known_rooms = set(mem.get("app_rooms") or ()) | now_rooms
    area_missing = dict(mem.get("area_missing") or {})
    if room_apps and room_apps_complete:
        names = {a["area_id"]: a["name"] for a in areas}
        for a in areas:
            aid, n = a["area_id"], norm(a["name"])
            if n not in known_rooms or n in now_rooms:
                area_missing.pop(aid, None)
                continue
            devs = sum(1 for d in devices.values() if d.get("area_id") == aid)
            ents = sum(1 for e in snap.get("entities") or () if e.get("area_id") == aid)
            refs = int((snap.get("area_refs") or {}).get(aid, 1))   # not counted: treated as used
            if devs or ents or refs:
                area_missing.pop(aid, None)
                out["flags"]["area:" + aid] = (
                    "The room \"%s\" is in no connected app any more, but it still has %d device(s), %d entity(s) and %d "
                    "automation, script or dashboard reference(s): it is kept. Move or remove those, or delete the area in "
                    "Settings > Areas." % (names[aid], devs, ents, refs))
                continue
            area_missing[aid] = area_missing.get(aid, 0) + 1
            if area_missing[aid] < CONFIRM_RUNS:
                continue
            if opts.get(DELETE_KEY):
                out["delete"].append(aid)
                out["notes"].append("room deleted: %s" % names[aid])
                known_rooms.discard(n)
                area_missing.pop(aid, None)
            else:
                out["flags"]["area:" + aid] = ("The room \"%s\" is in no connected app any more and is empty. Switch on "
                                               "\"Delete rooms\" or delete it in Settings > Areas." % names[aid])
    area_missing = {k: v for k, v in area_missing.items() if k in {a["area_id"] for a in areas}}
    # ---- devices gone from their app
    # step 550: an app's scenes are shown by some integrations as devices that hold nothing but a scene. They are not in the
    # app's device list, so they looked gone: removed, made again at the next start, removed again, with a notice each time.
    domains = {}
    for e in snap.get("entities") or ():
        if e.get("device_id"):
            domains.setdefault(e["device_id"], set()).add(str(e.get("entity_id") or "").split(".", 1)[0])
    scene_only = {did for did, doms in domains.items() if doms == {"scene"}}
    missing = dict(mem.get("missing") or {})
    for rep in reports:
        if not rep.get("complete"):
            continue
        present = {it.get("device_id") for it in rep.get("items") or ()}
        entry = rep.get("entry_id")
        for did in sorted(set(rep.get("owned") or ()) - present):
            if did in scene_only:
                missing.pop(did, None)
                continue
            d = devices.get(did)
            if d is None or set(d.get("config_entries") or ()) != {entry}:
                missing.pop(did, None)        # another integration or account has it too: never removed
                continue
            missing[did] = missing.get(did, 0) + 1
            if missing[did] < CONFIRM_RUNS:
                continue
            label = d.get("name_by_user") or d.get("name") or did
            if opts.get(REMOVE_KEY):
                out["remove"].append((did, entry))
                out["notes"].append("device removed: %s (gone from %s)" % (label, rep.get("source")))
                missing.pop(did, None)
            else:
                out["flags"]["device:" + did] = ("\"%s\" is gone from the %s app. Switch on \"Remove devices\" or delete it "
                                                 "in Settings > Devices." % (label, rep.get("source")))
        for did in present:
            missing.pop(did, None)
    missing = {k: v for k, v in missing.items() if k in devices}
    old_flags = mem.get("flags") or {}
    out["mem"] = {"app_rooms": sorted(known_rooms), "missing": missing, "area_missing": area_missing,
                  "flags": dict(out["flags"])}
    out["new_flags"] = {k: v for k, v in out["flags"].items() if old_flags.get(k) != v}
    out["gone_flags"] = sorted(set(old_flags) - set(out["flags"]))
    return out


# ---- Home Assistant side ---------------------------------------------------
def _state(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def _opt(hass, key, default=None):
    try:
        from .optional_pages import _opt as opt
        return opt(hass, key, default)
    except Exception:  # noqa: BLE001
        return default


def leader_on(hass) -> bool:
    return _opt(hass, KEY, DEFAULT_ON) is True   # step 261: on unless switched off


def lead_options(hass) -> dict:
    out = {}
    for k, d in SUB_DEFAULTS.items():
        v = _opt(hass, k, d)
        out[k] = v if isinstance(v, bool) else d
    return out


def panel_config(hass) -> dict:
    out = dict(lead_options(hass))
    out[KEY] = leader_on(hass)   # step 261: the panel shows the effective switch (on by default)
    out["jh_apps_status"] = dict(_state(hass).get("status") or {})
    return out


def _jh_devs(dev_reg) -> list:
    """Step 206: the supported device iteration (registry.devices as a mapping is deprecated, removed in Home Assistant 2027.9)."""
    from .integration_sync import jh_devices
    return jh_devices(dev_reg)


def _jh_dev_get(dev_reg, device_id):
    """Step 206: one device by id (async_get; a plain mapping only where the registry has no async_get)."""
    get = getattr(dev_reg, "async_get", None)
    return get(device_id) if callable(get) else (getattr(dev_reg, "devices", None) or {}).get(device_id)


_ECACHE: dict = {}   # step 539: while a run is going, the config entries of every device, read once (id(device) -> (device, entries))


def _jh_entry_ids(d) -> list:
    """Step 571: DeviceEntry.config_entry_id on current cores (config_entries is deprecated), the set on an older core."""
    from .integration_sync import jh_entry_ids
    return jh_entry_ids(d)


def _entries(d) -> set:
    """The config entry ids of a device. Step 539: on the live home the loop watch caught this read blocking the event loop for 2.2 s,
    nine times (it ran per device in every pass over the registry: snapshot, owned devices, each account); during a run the entries
    of all devices are now read once, in a worker thread, and every pass uses that copy."""
    cache = _ECACHE.get("c")
    if cache is None:
        return set(_jh_entry_ids(d))
    hit = cache.get(id(d))
    if hit is None or hit[0] is not d:
        hit = (d, frozenset(_jh_entry_ids(d)))
        cache[id(d)] = hit
    return set(hit[1])


def _prime(devices) -> dict:
    """Runs in a worker thread: {id(device): (device, entries)} for the devices taken on the loop (immutable entries)."""
    return {id(d): (d, frozenset(_jh_entry_ids(d))) for d in devices}


def _by_identifier(dev_reg, domain) -> dict:
    out = {}
    for d in _jh_devs(dev_reg):
        for dom, ident in getattr(d, "identifiers", None) or ():
            if dom == domain:
                out.setdefault(str(ident), []).append(d)
    return out


def _owned(ids: dict, entry_id) -> set:
    return {d.id for ds in ids.values() for d in ds if _entries(d) == {entry_id}}


def tuya_reports(hass, dev_reg) -> list:
    """Every Tuya / Smart Life account (official integration): its live device list with the app's names, and rooms where
    the cloud gives them. Tuya Local twins (same device id) follow."""
    reports = []
    tuya_ids, local_ids = _by_identifier(dev_reg, "tuya"), _by_identifier(dev_reg, "tuya_local")
    for entry in hass.config_entries.async_entries("tuya"):
        manager = getattr(getattr(entry, "runtime_data", None), "manager", None)
        device_map = getattr(manager, "device_map", None) if manager is not None else None
        if not isinstance(device_map, dict):
            continue
        items, rooms = [], False
        for tid, dev in device_map.items():
            name = str(getattr(dev, "name", "") or "").strip()
            room = str(getattr(dev, "room_name", "") or "").strip() or None
            rooms = rooms or room is not None
            for d in tuya_ids.get(str(tid), []) + local_ids.get(str(tid), []):
                items.append({"device_id": d.id, "name": name, "room": room, "room_create": True})
        reports.append({"source": "Tuya / Smart Life", "entry_id": entry.entry_id, "complete": bool(device_map),
                        "rooms": rooms, "owned": _owned(tuya_ids, entry.entry_id), "items": items})
    return reports


async def tuya_cloud_reports(hass, dev_reg) -> list:
    """The older Tuya cloud-project login (access id + secret): names and the room per device from the Tuya OpenAPI
    (step 176's reader)."""
    from .integration_sync import TUYA_ENDPOINT_MAP, _tuya_get_token, _tuya_list_devices
    reports = []
    tuya_ids, local_ids = _by_identifier(dev_reg, "tuya"), _by_identifier(dev_reg, "tuya_local")
    for entry in hass.config_entries.async_entries("tuya"):
        if getattr(getattr(entry, "runtime_data", None), "manager", None) is not None:
            continue
        data = getattr(entry, "data", None) or {}
        access_id, secret = str(data.get("access_id") or "").strip(), str(data.get("access_secret") or "").strip()
        if not access_id or not secret:
            continue
        base = TUYA_ENDPOINT_MAP.get(str(data.get("region") or "eu").lower(), TUYA_ENDPOINT_MAP["eu"])
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                token = await _tuya_get_token(session, base, access_id, secret)
                if not token:
                    continue
                raw, failed, complete = await _tuya_list_devices(session, base, access_id, secret, token)   # step 654: all pages
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS apps lead: Tuya cloud not read: %s", type(exc).__name__)
            continue
        if failed is not None:
            continue
        items = []
        for info in raw:
            tid = str(info.get("id") or info.get("device_id") or "").strip()
            name = str(info.get("name") or info.get("custom_name") or "").strip()
            room = str(info.get("room_name") or info.get("space_name") or "").strip() or None
            for d in tuya_ids.get(tid, []) + local_ids.get(tid, []):
                items.append({"device_id": d.id, "name": name, "room": room, "room_create": True})
        reports.append({"source": "Tuya / Smart Life", "entry_id": entry.entry_id, "rooms": True,
                        "complete": complete,   # step 654: false when the pages stopped early (an error, the page limit): no removals then
                        "owned": _owned(tuya_ids, entry.entry_id), "items": items})
    return reports


def tplink_reports(hass, dev_reg) -> list:
    """TP-Link / Tapo plugs and cameras in the tplink integration: the alias set in the app."""
    reports = []
    by_id = _by_identifier(dev_reg, "tplink")
    for entry in hass.config_entries.async_entries("tplink"):
        coord = getattr(getattr(entry, "runtime_data", None), "parent_coordinator", None)
        root = getattr(coord, "device", None)
        if root is None:
            continue
        items = []
        for dev in [root] + list(getattr(root, "children", None) or ()):
            alias = str(getattr(dev, "alias", "") or "").strip()
            for d in by_id.get(str(getattr(dev, "device_id", "") or ""), []):
                if alias and entry.entry_id in _entries(d):
                    items.append({"device_id": d.id, "name": alias, "room": None})
        reports.append({"source": "Tapo", "entry_id": entry.entry_id, "complete": False, "owned": set(), "items": items})
    return reports


def tapo_control_reports(hass, dev_reg) -> tuple:
    """Tapo control (HACS tapo_control) cameras: the alias per entry; and the cloud passwords (never logged or stored) for
    reading ONVIF-only Tapo cameras."""
    reports, logins = [], []
    data = hass.data.get("tapo_control") or {}
    for entry in hass.config_entries.async_entries("tapo_control"):
        ed = getattr(entry, "data", None) or {}
        if ed.get("cloud_password"):
            logins.append(str(ed["cloud_password"]))
        info = data.get(entry.entry_id) if isinstance(data, dict) else None
        basic = ((info.get("camData") or {}).get("basic_info") or {}) if isinstance(info, dict) else {}
        alias = str(basic.get("device_alias") or "").strip()
        if is_default_alias(alias, basic.get("device_model")):
            continue
        items = [{"device_id": d.id, "name": alias, "room": alias, "room_create": False}
                 for d in _jh_devs(dev_reg) if entry.entry_id in _entries(d)]
        reports.append({"source": "Tapo", "entry_id": entry.entry_id, "complete": False, "owned": set(), "items": items})
    return reports, logins


def read_tapo_alias(host, cloud_password, tries=TAPO_TRIES, wait=TAPO_RETRY_S, tapo_cls=None, sleep=None):
    """{'mac', 'alias', 'model'} of a Tapo camera over its local API (pytapo; user admin + the TP-Link cloud password).
    A camera often refuses one login right after a rename in the app (a swap would stay half done), so a failure is tried
    again: `tries` in all, `wait` seconds apart. Raises the last error. Runs in an executor; never logs the password."""
    import time as _time
    if tapo_cls is None:
        from pytapo import Tapo as tapo_cls
    sleep = sleep or _time.sleep
    last = None
    for n in range(max(1, tries)):
        try:
            t = tapo_cls(host, "admin", cloud_password, cloud_password, printWarnInformation=False)
            b = (t.getBasicInfo().get("device_info") or {}).get("basic_info") or {}
            return {"mac": norm_mac(b.get("mac")), "alias": str(b.get("device_alias") or "").strip(),
                    "model": str(b.get("device_model") or "").strip()}
        except Exception as exc:  # noqa: BLE001
            last = exc
            if n + 1 < tries:
                sleep(wait)
    raise last


def camera_name(info, model) -> str:
    """The name a Tapo camera's app alias gives: the alias, or the model for a factory alias."""
    alias = (info or {}).get("alias") or ""
    return (model or alias) if is_default_alias(alias, (info or {}).get("model") or model) else alias


async def tapo_onvif_reports(hass, dev_reg, logins, other_reports, reader=None) -> list:
    """Tapo cameras added through ONVIF: matched by MAC to an app name another Tapo integration already read, else read
    over the camera's local API when a Tapo control login exists. Room = the alias, only when it names an existing area."""
    import asyncio
    onvif = {e.entry_id: e for e in hass.config_entries.async_entries("onvif")}
    if not onvif:
        return []
    reader = reader or read_tapo_alias
    named = {}
    for rep in other_reports:
        for it in rep.get("items") or ():
            d = _jh_dev_get(dev_reg, it["device_id"])
            for kind, value in getattr(d, "connections", None) or ():
                if kind == "mac" and it.get("name"):
                    named.setdefault(norm_mac(value), it["name"])
    items = []
    for d in _jh_devs(dev_reg):
        mine = [onvif[c] for c in _entries(d) if c in onvif]
        if not mine:
            continue
        if "tp-link" not in str(getattr(d, "manufacturer", "") or "").lower() and "tapo" not in str(getattr(d, "model", "") or "").lower():
            continue
        mac = next((norm_mac(v) for k, v in getattr(d, "connections", None) or () if k == "mac"), "")
        name = named.get(mac) if mac else None
        host = str((getattr(mine[0], "data", None) or {}).get("host") or "")
        failed = _state(hass).setdefault("tapo_failed", {})
        if name is None and logins and time.monotonic() - failed.get((d.id, host), -TAPO_FAIL_SKIP_S) >= TAPO_FAIL_SKIP_S:
            for pw in logins:
                try:
                    info = await asyncio.wait_for(hass.async_add_executor_job(reader, host, pw),
                                                  (TAPO_TIMEOUT_S + TAPO_RETRY_S) * TAPO_TRIES)
                except Exception as exc:  # noqa: BLE001 - offline, third-party access off, another account: names stay
                    _LOGGER.debug("JARVIS apps lead: a Tapo camera was not read: %s", type(exc).__name__)
                    continue
                if not mac or not info.get("mac") or info["mac"] == mac:
                    name = camera_name(info, getattr(d, "model", None))
                break
            if name is None:
                failed[(d.id, host)] = time.monotonic()
        if name:
            items.append({"device_id": d.id, "name": name, "room": name, "room_create": False})
    return [{"source": "Tapo", "entry_id": "onvif", "complete": False, "owned": set(), "items": items}] if items else []


async def area_refs(hass, area_ids) -> dict:
    """How many automations, scripts and dashboards name each area (a dashboard counts when the area id is a whole JSON
    string anywhere in it). Unreadable counts as used: never delete on a guess."""
    refs = {a: 0 for a in area_ids}
    try:
        from homeassistant.components.automation import automations_with_area
        from homeassistant.components.script import scripts_with_area
        for a in area_ids:
            refs[a] += len(list(automations_with_area(hass, a))) + len(list(scripts_with_area(hass, a)))
    except Exception:  # noqa: BLE001
        for a in area_ids:
            refs[a] += 1
    try:
        from .optional_extras import _lovelace_dashboards
        for store in list(_lovelace_dashboards(hass).values()):
            try:
                text = json.dumps(await store.async_load(False))
            except Exception:  # noqa: BLE001 - never saved, or a YAML dashboard
                continue
            for a in area_ids:
                if '"%s"' % a in text:
                    refs[a] += 1
    except Exception:  # noqa: BLE001
        for a in area_ids:
            refs[a] += 1
    return refs


def snapshot(dev_reg, ent_reg, area_reg) -> dict:
    return {"devices": {d.id: {"name": d.name, "name_by_user": d.name_by_user, "area_id": d.area_id,
                               "config_entries": _entries(d)} for d in _jh_devs(dev_reg)},
            "entities": [{"entity_id": e.entity_id, "device_id": e.device_id, "area_id": e.area_id, "name": e.name}
                         for e in ent_reg.entities.values()],
            "areas": [{"area_id": a.id, "name": a.name, "aliases": sorted(getattr(a, "aliases", None) or ())}
                      for a in area_reg.async_list_areas()]}


def _store(hass):
    st = _state(hass)
    if st.get("store") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
    return st["store"]


def _note_id(key) -> str:
    return NOTE_PREFIX + re.sub(r"\W+", "_", key)


async def _tell(hass, key, title, text, private=False) -> None:
    try:
        await hass.services.async_call("persistent_notification", "create",
                                       {"title": title, "message": text, "notification_id": _note_id(key)})
    except Exception:  # noqa: BLE001
        pass
    if private:
        try:
            from . import jarvis_config, jh_notify
            await jh_notify.send_private(hass, str(jarvis_config.get("notify_service", "") or ""),
                                         {"title": title, "message": text}, category="info", tag="apps_lead")   # jh-route-190
        except Exception:  # noqa: BLE001
            pass


async def _untell(hass, key) -> None:
    try:
        await hass.services.async_call("persistent_notification", "dismiss", {"notification_id": _note_id(key)})
    except Exception:  # noqa: BLE001
        pass


async def read_reports(hass, dev_reg) -> list:
    reports = []
    for read in (tuya_reports, tplink_reports):
        try:
            reports += read(hass, dev_reg)
        except Exception as exc:  # noqa: BLE001 - an integration that changed shape is skipped
            _LOGGER.debug("JARVIS apps lead: %s skipped: %s", read.__name__, type(exc).__name__)
    try:
        reports += await tuya_cloud_reports(hass, dev_reg)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS apps lead: Tuya cloud skipped: %s", type(exc).__name__)
    logins = []
    try:
        more, logins = tapo_control_reports(hass, dev_reg)
        reports += more
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS apps lead: Tapo control skipped: %s", type(exc).__name__)
    try:
        reports += await tapo_onvif_reports(hass, dev_reg, logins, reports)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS apps lead: ONVIF Tapo cameras skipped: %s", type(exc).__name__)
    return reports


def leave_tuya_rooms(hass, dev_reg, reports) -> None:
    """Step 719: with Rooms follow SmartLife on, the Tuya devices' rooms are marked as that option's (names still follow)."""
    from .smartlife_rooms import owns_room
    theirs = {d.id for d in _jh_devs(dev_reg) if owns_room(hass, d)}
    for rep in reports:
        for it in rep.get("items") or ():
            if it.get("device_id") in theirs:
                it["room_elsewhere"] = True


async def async_apps_lead(hass, reports=None) -> dict:
    """One run (does nothing while the option is off). Returns the status shown in Settings."""
    if not leader_on(hass):
        return {"state": "off"}
    import asyncio
    st = _state(hass)
    if st.get("lock") is None:
        st["lock"] = asyncio.Lock()
    async with st["lock"]:
        status = await _run(hass, reports)
    st["status"] = status
    return status


async def _run(hass, reports=None) -> dict:
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    dev_reg, ent_reg, area_reg = dr.async_get(hass), er.async_get(hass), ar.async_get(hass)
    try:   # step 539: the config entries of all devices are read once, off the event loop (see _entries)
        _ECACHE["c"] = await hass.async_add_executor_job(_prime, _jh_devs(dev_reg))
    except Exception as exc:  # noqa: BLE001 - without the cache _entries reads them one by one, as before
        _ECACHE.pop("c", None)
        _LOGGER.debug("JARVIS apps lead: device entries not primed: %s", type(exc).__name__)
    try:
        if reports is None:
            reports = await read_reports(hass, dev_reg)
        snap = snapshot(dev_reg, ent_reg, area_reg)
        leave_tuya_rooms(hass, dev_reg, reports)
    finally:
        _ECACHE.pop("c", None)
    store = _store(hass)
    mem = (await store.async_load()) or {}
    known = {norm(n) for n in mem.get("app_rooms") or ()}
    candidates = [a["area_id"] for a in snap["areas"] if norm(a["name"]) in known]
    snap["area_refs"] = await area_refs(hass, candidates) if candidates else {}
    result = plan(snap, reports, mem, lead_options(hass))
    made = {}
    for name in result["create"]:
        try:
            made[norm(name)] = area_reg.async_create(name).id
        except Exception as exc:  # noqa: BLE001 - made meanwhile: found by name
            found = next((a.id for a in area_reg.async_list_areas() if norm(a.name) == norm(name)), None)
            if found:
                made[norm(name)] = found
            else:
                _LOGGER.debug("JARVIS apps lead: area not made: %s", type(exc).__name__)
    for did, upd in result["devices"].items():
        upd = dict(upd)
        room = upd.pop("area_name", None)
        if room is not None and made.get(norm(room)):
            upd["area_id"] = made[norm(room)]
        if upd:
            try:
                dev_reg.async_update_device(did, **upd)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS apps lead: a device was not updated: %s", type(exc).__name__)
    for eid in result["entities"]:
        try:
            ent_reg.async_update_entity(eid, name=None)
        except Exception:  # noqa: BLE001
            pass
    for eid in result.get("entity_areas") or {}:   # step 261
        try:
            ent_reg.async_update_entity(eid, area_id=None)
        except Exception:  # noqa: BLE001
            pass
    result["notes"] += await show_device_names(hass, dev_reg, ent_reg)   # step 719, after the names above were written
    renamed = {did for did, upd in result["devices"].items() if "name_by_user" in upd}
    if renamed:   # a camera renamed by its app shows that name in JARVIS too: its JARVIS-only display name goes
        try:
            from . import jarvis_config
            names = dict(jarvis_config.get("camera_names", {}) or {})
            drop = [e.entity_id for e in ent_reg.entities.values() if e.device_id in renamed and e.entity_id in names]
            if drop:
                for eid in drop:
                    names.pop(eid, None)
                await hass.async_add_executor_job(jarvis_config.set, "camera_names", names)
        except Exception:  # noqa: BLE001
            pass
    removed = []
    for did, entry_id in result["remove"]:
        d = _jh_dev_get(dev_reg, did)
        label = (d.name_by_user or d.name) if d is not None else did
        try:
            dev_reg.async_update_device(did, remove_config_entry_id=entry_id)   # as Settings > Devices > Delete
            removed.append(label)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS apps lead: a device was not removed: %s", type(exc).__name__)
    for aid in result["delete"]:
        try:
            area_reg.async_delete(aid)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS apps lead: an area was not deleted: %s", type(exc).__name__)
    if removed:
        await _tell(hass, "removed", "JARVIS: devices removed",
                    "Gone from their app, so removed from Home Assistant: " + ", ".join(sorted(map(str, removed))), private=True)
    for key, text in result["new_flags"].items():
        await _tell(hass, key, "JARVIS: apps lead names, rooms and devices", text)
    for key in result["gone_flags"]:
        await _untell(hass, key)
    if result["mem"] != mem:
        await store.async_save(result["mem"])
    if result["notes"]:
        _LOGGER.info("JARVIS apps lead: %s", "; ".join(result["notes"][:20]))
    return {"state": "on", "apps": len(reports), "notes": result["notes"][-8:], "flags": len(result["flags"])}


async def async_setup(hass, entry) -> None:
    """Every 5 minutes and 30 s after a device registry change (each run does nothing while the option is off)."""
    from datetime import timedelta
    from homeassistant.core import callback
    from homeassistant.helpers.event import async_call_later, async_track_time_interval
    st = _state(hass)

    async def run(_now=None):
        st["wait"] = None
        try:
            from .optional_pages import _entry
            if _entry(hass) is None or not leader_on(hass):
                return
            await async_apps_lead(hass)
        except Exception as exc:  # noqa: BLE001 - never break JARVIS
            _LOGGER.warning("JARVIS apps lead: not run: %s", type(exc).__name__)

    @callback
    def changed(_event=None):
        if not leader_on(hass) or (st.get("lock") is not None and st["lock"].locked()):
            return                       # JARVIS's own updates during a run start no new run
        if st.get("wait"):
            st["wait"]()
        st["wait"] = async_call_later(hass, SETTLE_S, run)

    @callback
    def entity_changed(event):   # step 719: a new entity, or one whose name parts changed
        data = event.data
        if data.get("action") == "create" or ENTITY_CHANGES & set(data.get("changes") or ()):
            changed()

    entry.async_on_unload(async_track_time_interval(hass, run, timedelta(seconds=EVERY_S)))
    entry.async_on_unload(hass.bus.async_listen("device_registry_updated", changed))
    entry.async_on_unload(hass.bus.async_listen("entity_registry_updated", entity_changed))

    def cancel_wait():
        wait = st.pop("wait", None)
        if wait:
            wait()
    entry.async_on_unload(cancel_wait)
