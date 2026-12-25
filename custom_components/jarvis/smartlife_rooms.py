"""Clean Jarvis step 617: "Rooms follow SmartLife" (JARVIS option jh_opt_smartrooms, off by default; admin only).

The Smart Life / Tuya app is the reference for where a Tuya device lives. Home Assistant's official Tuya integration does not
carry the app's rooms into the device registry, so with this switch on JARVIS reads each device's room from the app and puts the
device in the Home Assistant AREA of the same name. Settings > Optional pages shows what it did: moved (device, from -> to, when),
held back (device, why) and app rooms that have no area.

  * Source: the Tuya integration's own manager inside Home Assistant (its customer_api, the login Home Assistant already holds
    and renews itself). JARVIS never reads, stores, renews or prints a token or key, and makes no second login. No Tuya
    integration (or no manager): the status says so and nothing happens. At most one read every 15 minutes (and when switched on).
  * Matching: the app room's name against the areas' names (also an area's id or alias), case, accents and spacing ignored.
    An area is NEVER created: an app room without an area is listed as "no area", and you decide (make the area, or leave it).
  * Safeguard (the same one the household-side script had): a device is not moved, only listed as held back, when moving it
    would change presence lighting: it has a light that is not labelled "No presence lighting" / "Not on presence" (and is not a
    configuration light, and has no area of its own), or a presence / occupancy / motion binary sensor. The label is the ordinary
    Home Assistant label of presence lighting, yours to put on a lamp; a held-back device moves on its own at a later read
    once it is labelled.
  * Tuya Local twins (same Tuya device id) follow their cloud device's area, with the same safeguard, also checked for the cloud
    device (a cloud device whose twin would join presence lights is held back too).
  * A device that is already in the right area, or whose room the app does not give, is left alone. Entities that have an area
    of their own keep it (they do not move with the device). Moves are ordinary device-registry area changes: undo one in
    Settings > Devices; it moves back at the next read only while the app still says the other room (change the room in the app).

Why code and not an automation: the room lives in the Tuya cloud (not in any Home Assistant entity or template), and the safeguard
needs the registries; Home Assistant has no built-in action for either. Everything it changes is a normal registry area, the
switch, the label and the lists are visible in JARVIS settings, and nothing names one home, room or device.

RETIREMENT of the PC script (do this once 617 is installed and the switch is on): remove `follow_smartlife_rooms` (and its call
in main()) and the twin-rooms step `follow_twin_areas` from C:\\Jarvis-Home\\tuya\\tuya_follow.py, plus the helpers only they use
(smartlife_rooms, tuya_login_entry, smartlife_room_plan, twin_area_plan, join_risk, skip_label_ids, the vendor tuya_sharing_min
client and tests\\test_smartlife_rooms.py); keep the rest of tuya_follow.py (local-or-cloud following).
"""
from __future__ import annotations

import asyncio
import logging
import time

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_smartrooms"
EVERY_S = 900               # at most one read of the app's rooms per 15 minutes
START_S = 90                # first read after JARVIS starts, once Home Assistant's Tuya integration had time to load
READ_BUDGET_S = 100         # one read gives up after this long (a slow cloud must not hold a worker thread for ever)
KEEP_MOVES = 30
STORE_KEY = "jarvis.smartlife_rooms"
ROOM_PATH = "/v1.0/m/thing/ha/%s/room"   # Smart Life's room of a device (the call the household script used; UNVERIFIED inside Home Assistant's own manager)
SKIP_LABELS = ("no presence lighting", "not on presence")   # presence_lighting.SKIP_LABEL / SKIP_LABEL_2, compared by name
PRESENCE_CLASSES = ("occupancy", "presence", "motion")
_STATE = "jh_smartlife_rooms"


def _norm(value) -> str:
    try:
        from .apps_lead import norm
        return norm(value)
    except Exception:  # noqa: BLE001
        return " ".join(str(value or "").replace("_", " ").split()).lower()


def _label_key(value) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


# ---- pure rules (tested without Home Assistant) -------------------------------------------------
def skip_label_ids(labels) -> set:
    """Ids of the labels presence lighting leaves alone ("No presence lighting", "Not on presence"), found by id or name."""
    want = {_label_key(n) for n in SKIP_LABELS}
    return {l["label_id"] for l in labels or [] if _label_key(l.get("name")) in want or _label_key(l.get("label_id")) in want}


def join_risk(device_id, ents, skip_ids):
    """Why moving this device is not safe, or None. A light that is not labelled to be skipped would join that room's presence
    lights; a presence / occupancy / motion sensor would make the room count as occupied. An entity with its own area does not move
    with the device, a disabled one does not matter, a configuration light is no presence lamp."""
    for e in ents:
        if e.get("device_id") != device_id or e.get("disabled_by") or e.get("area_id"):
            continue
        dom = str(e.get("entity_id", "")).split(".")[0]
        if dom == "light" and not (set(e.get("labels") or []) & skip_ids) \
                and str(e.get("entity_category") or "").lower() not in ("config", "diagnostic"):
            return "would join presence lights"
        if dom == "binary_sensor" and (e.get("device_class") or e.get("original_device_class")) in PRESENCE_CLASSES:
            return "has a presence sensor"
    return None


def plan(devs, ents, areas, labels, rooms) -> list:
    """One row per Tuya device (cloud) whose app room is known, and per Tuya Local twin whose area differs from its cloud device's.

    devs: [{id, name, area_id, tuya_id, local_id}] (tuya_id: the Tuya integration's id of the device, local_id: Tuya Local's);
    ents: [{entity_id, device_id, labels, area_id, disabled_by, device_class, entity_category}]; areas: [{area_id, name, aliases}];
    labels: [{label_id, name}]; rooms: {tuya id: the app's room name}. Row: {id, device, room, from, to, action, why, twin}
    with action "ok", "move", "held" (why says why) or "unknown" (the app room has no area; never created)."""
    from .apps_lead import area_index
    idx = area_index(areas)
    names = {a["area_id"]: a["name"] for a in areas}
    skip = skip_label_ids(labels)
    cloud = [d for d in devs if d.get("tuya_id")]
    local = [d for d in devs if d.get("local_id")]
    rows = []
    for d in cloud:
        room = str((rooms or {}).get(d["tuya_id"]) or "").strip()
        if not room:
            continue
        row = {"id": d["id"], "device": d["name"], "room": room, "from": names.get(d["area_id"]) or "", "to": None,
               "twin": False, "why": "", "area": None}
        target = idx.get(_norm(room))
        if not target:
            row["action"] = "unknown"
        elif d["area_id"] == target:
            row["action"], row["to"] = "ok", names.get(target)
        else:
            row["to"], row["area"] = names.get(target), target
            twins = [x for x in local if x["local_id"] == d["tuya_id"] and x["id"] != d["id"]]
            why = next((w for w in (join_risk(g["id"], ents, skip) for g in [d] + twins) if w), None)
            row["action"], row["why"] = ("held", why) if why else ("move", "")
        rows.append(row)
    effective = {r["id"]: (r["area"] if r["action"] == "move" else None) for r in rows}
    for d in local:   # a Tuya Local device follows the area of its cloud device (after this plan)
        cd = next((c for c in cloud if c["tuya_id"] == d["local_id"] and c["id"] != d["id"]), None)
        if cd is None:
            continue
        area = effective.get(cd["id"]) or cd["area_id"]
        if not area or d["area_id"] == area:
            continue
        why = join_risk(d["id"], ents, skip)
        rows.append({"id": d["id"], "device": d["name"], "room": names.get(area) or "", "from": names.get(d["area_id"]) or "",
                     "to": names.get(area), "area": area, "twin": True, "why": why or "",
                     "action": "held" if why else "move"})
    return rows


# ---- Home Assistant side --------------------------------------------------------------------------
def _state(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def enabled(hass) -> bool:
    try:
        from .optional_pages import _opt
        return _opt(hass, KEY, False) is True
    except Exception:  # noqa: BLE001
        return False


def panel_config(hass) -> dict:
    return {"jh_smartrooms_status": dict(_state(hass).get("status") or {})}


def _store(hass):
    st = _state(hass)
    if st.get("store") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
    return st["store"]


def _snapshot(hass):
    """The registries as plain dicts (see plan)."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, label_registry as lr
    from .integration_sync import jh_devices
    dev_reg, ent_reg = dr.async_get(hass), er.async_get(hass)
    devs = []
    for d in jh_devices(dev_reg):
        ids = {str(i[0]): str(i[1]) for i in getattr(d, "identifiers", None) or () if len(i) > 1}
        if "tuya" in ids or "tuya_local" in ids:
            devs.append({"id": d.id, "name": d.name_by_user or d.name or d.id, "area_id": d.area_id,
                         "tuya_id": ids.get("tuya"), "local_id": ids.get("tuya_local")})
    dev_ids = {d["id"] for d in devs}
    ents = [{"entity_id": e.entity_id, "device_id": e.device_id, "labels": list(e.labels or ()), "area_id": e.area_id,
             "disabled_by": e.disabled_by, "device_class": e.device_class, "original_device_class": e.original_device_class,
             "entity_category": getattr(e, "entity_category", None)}
            for e in ent_reg.entities.values() if e.device_id in dev_ids]
    areas = [{"area_id": a.id, "name": a.name, "aliases": sorted(a.aliases or ())} for a in ar.async_get(hass).async_list_areas()]
    labels = [{"label_id": l.label_id, "name": l.name} for l in lr.async_get(hass).async_list_labels()]
    return devs, ents, areas, labels


def _dev_reg(hass):
    from homeassistant.helpers import device_registry as dr
    return dr.async_get(hass)


def _read_rooms(apis, ids) -> tuple:
    """Runs in a worker thread. apis: [(customer api of one Tuya login, the device ids that login holds)]. Returns
    ({tuya id: room name}, error text or None). A device the app gives no room (or refuses) is left out."""
    rooms, started = {}, time.time()
    for api, held in apis:
        for tid in sorted(ids & held):
            if time.time() - started > READ_BUDGET_S:
                return rooms, "the app answered too slowly, read again later"
            try:
                r = api.get(ROOM_PATH % tid)
            except Exception:  # noqa: BLE001 - e.g. permission denied for a device the account no longer holds: no room
                continue
            room = (r or {}).get("result") if isinstance(r, dict) else None
            name = str(room.get("name") or "").strip() if isinstance(room, dict) else ""
            if name:
                rooms[tid] = name
    return rooms, None


def _apis(hass) -> tuple:
    """([(customer api, {device ids}) per Tuya login], why not). Only Home Assistant's own manager objects are used."""
    out, found = [], False
    for entry in hass.config_entries.async_entries("tuya"):
        manager = getattr(getattr(entry, "runtime_data", None), "manager", None)
        if manager is None:
            continue
        found = True
        api = getattr(manager, "customer_api", None)
        held = getattr(manager, "device_map", None)
        if api is not None and isinstance(held, dict):
            out.append((api, {str(k) for k in held}))
    if out:
        return out, None
    return [], ("the Tuya integration is not loaded yet" if not found else "this Tuya login has no Smart Life app account (rooms come from the app)")


async def async_run(hass, force: bool = False) -> dict:
    """One read and the moves it allows. Does nothing while the switch is off; at most one read per EVERY_S unless forced."""
    st = _state(hass)
    if not enabled(hass):
        st["status"] = {"state": "off", "moved": [], "held": [], "unknown": []}
        return st["status"]
    if st.get("lock") is None:
        st["lock"] = asyncio.Lock()
    async with st["lock"]:
        if not force and time.time() - st.get("read_at", 0) < EVERY_S - 60:   # the 15-minute timer itself is not early
            return st.get("status") or {}
        store = _store(hass)
        mem = (await store.async_load()) or {}
        moved = list(mem.get("moved") or [])
        status = {"state": "on", "read_at": int(time.time()), "moved": moved[-KEEP_MOVES:], "held": [], "unknown": [],
                  "note": ""}
        try:
            apis, why = _apis(hass)
            if why:
                status["note"] = why
                st["status"] = status
                return status
            devs, ents, areas, labels = _snapshot(hass)
            ids = {d["tuya_id"] for d in devs if d.get("tuya_id")}
            rooms, err = await hass.async_add_executor_job(_read_rooms, apis, ids)
            if err:
                status["note"] = err
            rows = plan(devs, ents, areas, labels, rooms)
            dev_reg = _dev_reg(hass)
            now = int(time.time())
            for r in rows:
                if r["action"] == "move":
                    try:
                        dev_reg.async_update_device(r["id"], area_id=r["area"])
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.warning("JARVIS Rooms follow SmartLife: %s not moved: %s", r["device"], type(exc).__name__)
                        continue
                    moved.append({"device": r["device"], "from": r["from"] or "-", "to": r["to"], "at": now,
                                  "twin": r["twin"]})
                    _LOGGER.info("JARVIS Rooms follow SmartLife: %s %s -> %s", r["device"], r["from"] or "-", r["to"])
                elif r["action"] == "held":
                    status["held"].append({"device": r["device"], "why": r["why"], "room": r["to"] or r["room"]})
                elif r["action"] == "unknown" and not any(u["room"] == r["room"] for u in status["unknown"]):
                    status["unknown"].append({"room": r["room"], "device": r["device"]})
            moved = moved[-KEEP_MOVES:]
            status["moved"] = moved
            st["read_at"] = time.time()
            if moved != (mem.get("moved") or []):
                await store.async_save({"moved": moved})
        except Exception as exc:  # noqa: BLE001 - never break JARVIS
            _LOGGER.warning("JARVIS Rooms follow SmartLife: not read: %s", type(exc).__name__)
            status["note"] = "reading the app's rooms failed (%s)" % type(exc).__name__
        st["status"] = status
        return status


async def async_switch(hass, on: bool) -> None:
    """The panel's switch: on reads at once; off only stops (moves already made stay: they are ordinary device areas)."""
    if on:
        hass.async_create_task(async_run(hass, force=True))
    else:
        _state(hass)["status"] = {"state": "off", "moved": [], "held": [], "unknown": []}


async def async_setup(hass, entry) -> None:
    """A read shortly after the start and then every 15 minutes (each does nothing while the switch is off)."""
    from datetime import timedelta
    from homeassistant.helpers.event import async_call_later, async_track_time_interval
    try:   # the last moves stay visible after a restart
        mem = (await _store(hass).async_load()) or {}
        if mem.get("moved"):
            _state(hass)["status"] = {"state": "on" if enabled(hass) else "off", "moved": list(mem["moved"])[-KEEP_MOVES:],
                                      "held": [], "unknown": [], "note": ""}
    except Exception:  # noqa: BLE001
        pass

    async def run(_now=None):
        try:
            await async_run(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS Rooms follow SmartLife: not run: %s", type(exc).__name__)

    entry.async_on_unload(async_track_time_interval(hass, run, timedelta(seconds=EVERY_S)))
    async def first(_n):
        await async_run(hass, force=True)

    entry.async_on_unload(async_call_later(hass, START_S, first))
