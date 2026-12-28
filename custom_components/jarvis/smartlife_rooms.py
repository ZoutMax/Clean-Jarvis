"""Clean Jarvis step 617: "Rooms follow SmartLife" (JARVIS option jh_opt_smartrooms, off by default; admin only).

The Smart Life / Tuya app is the reference for where a Tuya device lives. Home Assistant's official Tuya integration does not
carry the app's rooms into the device registry, so with this switch on JARVIS reads each device's room from the app and puts the
device in the Home Assistant AREA of the same name. Settings > Optional pages shows what it did: moved (device, from -> to, when),
held back (device, why) and app rooms that have no area.

  * Source: the Tuya integration's own manager inside Home Assistant (its customer_api, the login Home Assistant already holds
    and renews itself). JARVIS never reads, stores, renews or prints a token or key, and makes no second login. No Tuya
    integration (or no manager): the status says so and nothing happens. At most one read every 15 minutes (and when switched on).
  * Matching: the app room's name against the areas' names (also an area's id or alias), case, accents and spacing ignored.
  * Step 719: every rename is listed and told to the administrators. Renaming the area back in Home Assistant is the undo: the
    app's name is then an ordinary room (new area, devices moved). Apps lead's "Create rooms" off: no area is made here either.
  * Step 719: while this switch is on and the app's rooms can be read, the rooms of Tuya and Tuya Local devices are this module's alone (Apps lead and
    app_follow keep following their names, and leave their rooms). A new Tuya device brings one extra read about a minute later.
  * Step 719: an app room without an area gets one, while this switch is on and at least one of its devices moves there at
    once (all held back by the safeguard: it stays listed as "no area"). An area is never deleted.
  * Step 719: a room renamed in the app renames its area, and the old name stays as an alias of it. The app's answer normally
    gives only the name, so each read keeps which devices every room holds: a name that is gone while all the devices it had
    (two or more, each answering this read) are under one new name is a rename; anything less is an ordinary move. An answer with a
    room id is followed by the id. The area that matched the old name is renamed once the Tuya devices of the room sit in it
    (those the safeguard holds back elsewhere do not count; app_follow then keeps aliases, labels and the floor plan). While one
    sits elsewhere the rename is listed as held back and the devices are moved into the old name's area, to be renamed at the
    next read. Ambiguous: listed, nothing made or moved. One device alone, a read that missed a device, another app room still with
    the old name, a split or a merge of rooms,
    or another area with the new name already: ordinary rooms, the devices go to the area of their room's name.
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
NEW_DEVICE_S = 60           # step 719: the extra read after a new Tuya device (each further one starts the wait again)
STORE_KEY = "jarvis.smartlife_rooms"
ID_KEYS = ("room_id", "roomId", "id")     # step 719: where the app's room answer may carry the room's id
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


class Room(str):
    """The app's name of a room, with the room's id when the app gave one (step 719)."""

    room_id = None


class Rooms(dict):
    """{tuya id: Room} of one read, with the devices that answered and those whose call failed (step 719)."""

    answered = None
    failed = None


# ---- pure rules (tested without Home Assistant) -------------------------------------------------
def skip_label_ids(labels) -> set:
    """Ids of the labels presence lighting leaves alone ("No presence lighting", "Not on presence"), found by id or name."""
    want = {_label_key(n) for n in SKIP_LABELS}
    return {l["label_id"] for l in labels or [] if _label_key(l.get("name")) in want or _label_key(l.get("label_id")) in want}


def join_risk(device_id, ents, skip_ids, device_area=None):
    """Why moving this device is not safe, or None. A light that is not labelled to be skipped would join that room's presence
    lights; a presence / occupancy / motion sensor would make the room count as occupied. An entity with its own area does not move
    with the device (one set to the device's present area does: step 719 sets it back after the move), a disabled one does not matter, a configuration light is no presence lamp."""
    for e in ents:
        if e.get("device_id") != device_id or e.get("disabled_by") or (e.get("area_id") and e.get("area_id") != device_area):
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
    with action "ok", "move", "held" (why says why) or "unknown" (the app room has no area yet)."""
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
            why = next((w for w in (join_risk(g["id"], ents, skip, g["area_id"]) for g in [d] + twins) if w), None)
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
        why = join_risk(d["id"], ents, skip, d["area_id"])
        rows.append({"id": d["id"], "device": d["name"], "room": names.get(area) or "", "from": names.get(d["area_id"]) or "",
                     "to": names.get(area), "area": area, "twin": True, "why": why or "",
                     "action": "held" if why else "move"})
    return rows


def area_renames(devs, areas, rooms, known, members, ents=(), labels=()) -> tuple:
    """Step 719. Which areas follow a room renamed in the app. rooms: {tuya id: Room} (a Rooms also says which devices answered
    and which failed); known: {room id: last name}; members: {last name: [tuya ids]} of the rooms whose answer carries no id (the
    normal case: only the name). With an id, the same id under a new name is a rename; without one, a name that is gone while
    every device it had (two or more, each answering this read) is now under one new name, with or without further devices.
    Returns (renames {area id: (old, new)}, blocked [{room, to, why, ids, follow}], known, members). A blocked rename is
    remembered under its old name, so the next read tries again; with follow its devices go to the old name's area first."""
    from .apps_lead import area_index
    now, names, held = {}, {}, {}
    for tid, room in (rooms or {}).items():
        name = " ".join(str(room).split())
        rid = getattr(room, "room_id", None)
        if rid:
            names[rid] = name
            held.setdefault(rid, set()).add(tid)
        else:
            now.setdefault(_norm(name), (name, set()))[1].add(tid)
    answered = getattr(rooms, "answered", None)
    answered = set(rooms or {}) if answered is None else answered
    failed = set(getattr(rooms, "failed", None) or ())
    in_app = {_norm(r) for r in (rooms or {}).values()}
    known = dict(known or {})
    before = {_norm(n): (n, set(ids)) for n, ids in (members or {}).items() if ids}
    keep = {name: set(ids) for name, ids in now.values()}
    for key, (n, was) in before.items():         # a device that did not answer stays under the name it was last seen in
        if was & failed:
            keep.setdefault(now[key][0] if key in now else n, set()).update(was & failed)
    by_name = area_index([dict(a, aliases=[]) for a in areas])
    index = area_index(areas)
    found = []                                   # (old, new, tuya ids, room id or None, why not or "", old entries)
    for rid, new in names.items():
        old = known.get(rid)
        known[rid] = new
        # another app room still has the old name: not a rename of the area, the new name is an ordinary room
        if old and _norm(old) != _norm(new) and _norm(old) not in in_app:
            found.append((old, new, held[rid], rid, "", []))
    fresh = {k: v for k, v in now.items() if k not in before or not before[k][1] & answered}
    pairs = {}                                   # new name: [(old name, the same devices exactly)]
    for key, (old, was) in before.items():
        # a rename never rests on one device: at least two were known, each answered this read and all carry the one new name
        if key in in_app or len(was) < 2 or not was <= answered:
            continue
        aid = by_name.get(key) or index.get(key)
        match = [k for k, v in fresh.items() if was <= v[1] and index.get(k, aid) == aid]   # a name of another area is none
        if match:
            pairs.setdefault(match[0], []).append((old, fresh[match[0]][1] == was))
    for key, olds in pairs.items():
        new, ids = fresh[key]
        exact = sorted(o for o, same in olds if same)
        if len(exact) > 1:
            found.append((exact[0], new, ids, None, "ambiguous: %s had the same devices" % ", ".join(exact), exact))
        elif exact or len(olds) == 1:            # several that only overlap: rooms were merged
            old = exact[0] if exact else olds[0][0]
            found.append((old, new, ids, None, "", [old]))
    skip = skip_label_ids(labels)
    renames, blocked = {}, []
    for old, new, ids, rid, why, olds in found:
        aid = by_name.get(_norm(old)) or index.get(_norm(old))
        if not aid or aid in renames or index.get(_norm(new), aid) != aid:
            continue                             # no area of the old name, or one of the new name already: an ordinary room
        follow = False
        if not why:
            for tid in ids:                      # a device the safeguard holds back elsewhere does not stop the rename
                group = [d for d in devs if d.get("tuya_id") == tid or d.get("local_id") == tid]
                if any(d["area_id"] != aid for d in group) and not any(join_risk(d["id"], ents, skip, d["area_id"]) for d in group):
                    why, follow = "a device of the room is in another area", True
        if not why:
            renames[aid] = (old, new)
            if not rid:
                keep[new] |= keep.pop(old, set())
            continue
        blocked.append({"room": old, "to": new, "why": why, "ids": set(ids), "follow": follow})
        if rid:
            known[rid] = old
        else:
            keep.pop(new, None)
            for o in olds:
                was = before[_norm(o)][1]
                keep[o] = set(ids) | (was & failed) if follow else was
    return renames, blocked, known, {n: sorted(v) for n, v in keep.items()}


# ---- Home Assistant side --------------------------------------------------------------------------
def _state(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def enabled(hass) -> bool:
    try:
        from .optional_pages import _opt
        return _opt(hass, KEY, False) is True
    except Exception:  # noqa: BLE001
        return False


def is_tuya(dev) -> bool:
    return any(len(i) > 1 and str(i[0]) in ("tuya", "tuya_local") for i in getattr(dev, "identifiers", None) or ())


def owns_room(hass, dev) -> bool:
    """Step 719: with the switch on and the rooms readable, this module alone moves a Tuya device (the others leave its room)."""
    return is_tuya(dev) and enabled(hass) and can_read(hass)


def can_read(hass) -> bool:
    """Step 719: this module can actually read rooms: a Smart Life app login now, or a read that worked (kept while the Tuya
    integration is still loading). Without it (the older cloud-project login) the others follow Tuya rooms as before."""
    try:
        if _apis(hass)[0]:
            return True
    except Exception:  # noqa: BLE001
        pass
    return bool(_state(hass).get("read_ok"))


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


def _ent_reg(hass):
    from homeassistant.helpers import entity_registry as er
    return er.async_get(hass)


def _area_reg(hass):
    from homeassistant.helpers import area_registry as ar
    return ar.async_get(hass)


def _read_rooms(apis, ids) -> tuple:
    """Runs in a worker thread. apis: [(customer api of one Tuya login, the device ids that login holds)]. Returns
    (Rooms, error text or None). A device the app gives no room (or refuses) is left out."""
    rooms, started = Rooms(), time.time()
    rooms.answered, rooms.failed = set(), set()
    for api, held in apis:
        for tid in sorted(ids & held):
            if time.time() - started > READ_BUDGET_S:
                return rooms, "the app answered too slowly, read again later"
            try:
                r = api.get(ROOM_PATH % tid)
            except Exception:  # noqa: BLE001 - e.g. permission denied for a device the account no longer holds: no room
                rooms.failed.add(tid)
                continue
            rooms.answered.add(tid)
            room = (r or {}).get("result") if isinstance(r, dict) else None
            name = str(room.get("name") or "").strip() if isinstance(room, dict) else ""
            if name:
                rooms[tid] = Room(name)
                rid = next((room[k] for k in ID_KEYS if room.get(k) not in (None, "")), None)
                rooms[tid].room_id = None if rid is None else str(rid)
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


def _create_rooms(hass) -> bool:
    try:
        from .apps_lead import lead_options, CREATE_KEY
        return bool(lead_options(hass).get(CREATE_KEY))
    except Exception:  # noqa: BLE001
        return False


async def _announce(hass, area_id, old, new) -> None:
    """Step 719: a rename is said to the administrators, with the way to undo it when a move was meant."""
    try:
        from .apps_lead import _tell
        await _tell(hass, "room_renamed_" + str(area_id), "JARVIS: room renamed",
                    "Room %s is now %s, after the Smart Life app. Meant to move the devices instead? Rename the area back; the "
                    "devices then move to a new %s area at the next read." % (old, new, new), private=True)
    except Exception:  # noqa: BLE001
        pass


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
        known = dict(mem.get("rooms") or {})
        members = dict(mem.get("members") or {})
        renamed = list(mem.get("renamed") or [])
        status = {"state": "on", "read_at": int(time.time()), "moved": moved[-KEEP_MOVES:], "held": [], "unknown": [],
                  "made": [], "renamed": renamed[-KEEP_MOVES:], "room_ids": None, "note": ""}
        try:
            apis, why = _apis(hass)
            if why:
                if why.startswith("this Tuya login"):   # loaded, and no app account: nothing to read here
                    st["read_ok"] = False
                status["note"] = why
                st["status"] = status
                return status
            devs, ents, areas, labels = _snapshot(hass)
            ids = {d["tuya_id"] for d in devs if d.get("tuya_id")}
            rooms, err = await hass.async_add_executor_job(_read_rooms, apis, ids)
            if err:
                status["note"] = err
            if rooms:   # step 719: does the app's answer carry room ids?
                status["room_ids"] = any(getattr(r, "room_id", None) for r in rooms.values())
            stay, missing, follow = set(), {}, {}
            if not err and rooms:   # half a read says nothing about a whole room: no rename and no new area from it
                renames, blocked, seen_ids, seen = area_renames(devs, areas, rooms, known, members, ents, labels)
                for aid, (old, new) in renames.items():
                    area = next(a for a in areas if a["area_id"] == aid)
                    # the old name stays as an alias: an app that still says it (Apps lead) finds this area, makes no second one
                    aliases = {a for a in set(area["aliases"]) | {area["name"]} if _norm(a) != _norm(new)}
                    try:
                        _area_reg(hass).async_update(aid, name=new, aliases=aliases)
                    except Exception as exc:  # noqa: BLE001 - nothing remembered: tried again at the next read
                        _LOGGER.warning("JARVIS Rooms follow SmartLife: area not renamed: %s", type(exc).__name__)
                        blocked.append({"room": old, "to": new, "why": "the area could not be renamed", "follow": False,
                                        "ids": {t for t, r in rooms.items() if _norm(r) == _norm(new)}})
                        seen_ids, seen = known, members
                        continue
                    renamed.append({"from": area["name"], "to": new})
                    await _announce(hass, aid, area["name"], new)
                    _LOGGER.info("JARVIS Rooms follow SmartLife: area %s renamed to %s", area["name"], new)
                    area["name"], area["aliases"] = new, sorted(aliases)
                known, members = seen_ids, seen
                for b in blocked:
                    ids_of = b.pop("ids")
                    if b.pop("follow"):   # its devices are gathered in the old name's area now, renamed at the next read
                        follow.update({t: b["room"] for t in ids_of})
                    else:
                        stay |= ids_of
                    status["held"].append(b)
                    _LOGGER.info("JARVIS Rooms follow SmartLife: held back: %s -> %s, %s", b["room"], b["to"], b["why"])
                free = {t: follow.get(t, r) for t, r in rooms.items() if t not in stay}
                # step 719: a missing area is made only when a device moves there now (tried on stand-in areas first)
                wanted = {}
                for r in free.values():
                    wanted.setdefault(_norm(r), " ".join(r.split()))
                trial = areas + [{"area_id": "new:" + k, "name": n, "aliases": []} for k, n in wanted.items()
                                 if k not in {_norm(x) for a in areas for x in [a["name"], a["area_id"]] + a["aliases"]}]
                for r in plan(devs, ents, trial, labels, free):
                    if r["action"] == "move" and r["area"].startswith("new:"):
                        missing[r["area"][4:]] = wanted[r["area"][4:]]
            if not _create_rooms(hass):   # Apps lead's "Create rooms" off: listed as "no area", as before
                missing = {}
            for name in missing.values():   # never deleted
                try:
                    area = _area_reg(hass).async_create(name)
                except Exception as exc:  # noqa: BLE001 - stays listed as "no area"
                    _LOGGER.warning("JARVIS Rooms follow SmartLife: area not made: %s", type(exc).__name__)
                    continue
                areas.append({"area_id": area.id, "name": name, "aliases": []})
                status["made"].append(name)
                _LOGGER.info("JARVIS Rooms follow SmartLife: area %s made", name)
            rows = plan(devs, ents, areas, labels, {t: follow.get(t, r) for t, r in rooms.items() if t not in stay})
            held_back = {d["id"] for d in devs if d.get("tuya_id") in stay or d.get("local_id") in stay}
            rows = [r for r in rows if r["id"] not in held_back]
            dev_reg = _dev_reg(hass)
            now = int(time.time())
            for r in rows:
                if r["action"] == "move":
                    try:
                        dev_reg.async_update_device(r["id"], area_id=r["area"])
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.warning("JARVIS Rooms follow SmartLife: %s not moved: %s", r["device"], type(exc).__name__)
                        continue
                    try:   # entity areas that only copied the device's old area follow the device (as in Apps lead)
                        from .app_follow import _entity_areas_follow
                        _entity_areas_follow(_ent_reg(hass), r["id"], next(d["area_id"] for d in devs if d["id"] == r["id"]))
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.warning("JARVIS Rooms follow SmartLife: entity areas not reset: %s", type(exc).__name__)
                    moved.append({"device": r["device"], "from": r["from"] or "-", "to": r["to"], "at": now,
                                  "twin": r["twin"]})
                    _LOGGER.info("JARVIS Rooms follow SmartLife: %s %s -> %s", r["device"], r["from"] or "-", r["to"])
                elif r["action"] == "held":
                    status["held"].append({"device": r["device"], "why": r["why"], "room": r["to"] or r["room"]})
                elif r["action"] == "unknown" and not any(u["room"] == r["room"] for u in status["unknown"]):
                    status["unknown"].append({"room": r["room"], "device": r["device"]})
            moved, renamed = moved[-KEEP_MOVES:], renamed[-KEEP_MOVES:]
            status["moved"], status["renamed"] = moved, renamed
            st["read_ok"] = st.get("read_ok") or bool(rooms)
            st["read_at"] = time.time()
            if (moved, known, members, renamed) != (mem.get("moved") or [], mem.get("rooms") or {}, mem.get("members") or {},
                                                   mem.get("renamed") or []):
                await store.async_save({"moved": moved, "rooms": known, "members": members, "renamed": renamed})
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
        if mem.get("rooms") or mem.get("members"):
            _state(hass)["read_ok"] = True
        if mem.get("moved"):
            _state(hass)["status"] = {"state": "on" if enabled(hass) else "off", "moved": list(mem["moved"])[-KEEP_MOVES:],
                                      "held": [], "unknown": [], "renamed": list(mem.get("renamed") or []), "note": ""}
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

    # step 719: a new Tuya device reaches its room without waiting for the 15-minute read
    from homeassistant.core import callback
    st = _state(hass)

    async def extra(_n):
        st["wait"] = None
        try:
            await async_run(hass, force=True)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS Rooms follow SmartLife: not run: %s", type(exc).__name__)

    def cancel():
        wait = st.pop("wait", None)
        if wait:
            wait()

    @callback
    def device_changed(event):
        if event.data.get("action") != "create" or not enabled(hass):
            return
        dev = _dev_reg(hass).async_get(event.data.get("device_id"))
        if dev is not None and is_tuya(dev):
            cancel()
            st["wait"] = async_call_later(hass, NEW_DEVICE_S, extra)

    entry.async_on_unload(hass.bus.async_listen("device_registry_updated", device_changed))
    entry.async_on_unload(cancel)
