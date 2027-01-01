"""Clean Jarvis steps 262-264, 267 (2026-11-22 dynamic-names audit): Home Assistant's CURRENT names and rooms are followed, by id.

The rule: the app (the integration the device comes from) is the base for device names and rooms; JARVIS follows Home Assistant's
current names and areas live and never freezes or overrides them.

262  Any integration (generic app-follow). Home Assistant reports every change an integration makes to a device (the
     device_registry_updated event, with the old values). JARVIS follows, while "Apps lead names, rooms and devices" is on (on by
     default, apps_lead.py), with the same safeguards:
       * name: when the integration renames a device (its app renamed it) and the device's own name in Home Assistant
         (name_by_user) is only a copy of the OLD integration name, the copy is cleared, so the new app name shows. A name you set
         by hand (anything else) stays;
       * room: when the integration reports another room (suggested_area) and the device is still in the area of the old room (or
         in none), it moves to the area of the new room (matched by name, area id or alias). An area that does not exist is made
         only when "Create rooms" is on, otherwise the administrators get a notification. A device you moved by hand stays;
         entity areas that only copied the device's old area follow the device;
       * the last value each integration gave is kept per device id (private store), so a change made while Home Assistant was
         off is followed at the next start. Devices of integrations with no app (Zigbee sensors, ...) never change by themselves.
     Home Assistant 2026.12 has no suggested_area on a device any more: there this rule finds nothing and does nothing.
     Which integrations report rooms (older versions): those that set a suggested area for their devices, from their app or hub, for example
     Philips Hue, IKEA, SmartThings, Sonos, Google Nest, Z-Wave JS, HomeKit devices and Matter (where the device has a room),
     and the Tuya cloud-project login (apps_lead.py). Tuya / Smart Life (official login), TP-Link / Tapo and Tapo control
     report names only; ONVIF cameras report nothing (the apps lead reads Tapo aliases). An integration that reports nothing
     leaves Home Assistant's own name and area as the base.
263  Linked devices follow their leader's room (voice satellites and speakers that belong to a camera, step 191's speaker
     routing reads the satellite's and speaker's area live): a device follows another device's area when
       * its satellite or media player is routed through that device (the device's via_device is a device with a camera), or
       * a link was set by id: the service jarvis.follow_device_room (Developer tools > Actions; an administrator) or
         jarvis/device_links, kept in JARVIS's settings (jh_device_links, device ids only).
     It follows while it still has the area it last followed (or the leader's old area, or none); an area you set by hand stops
     the following until it is the same as the leader's again. Its entities whose own area was only the old room follow too.
     Step 269: its name follows the leader's current name too ("<camera name> satellite" / "<camera name> speaker"), also on
     every rename of the leader, while its own name is empty or still the one JARVIS last gave it (a name set by hand stays).
269b Area renamed: the automations JARVIS made per room ("Presence lighting: <room>"; heating is one automation since step 290) take the new
     name, unless you changed their name yourself (kit_automations.rename_aliases; found by their id, which holds the area id).
264  Cameras: JARVIS's own camera names (the old camera_names setting) are cleared once; Home Assistant's name, from the app, is
     the one name everywhere (camera.display_name).
265  Area renamed: labels "Affects heating: <old name>" are renamed to the new name (presence heating also matches the label id
     affects_heating_<area id>), so openings in other rooms keep counting.
267  Area renamed: the Residence floor plan's rooms are linked to their area by id (area_id; a room without one is linked once
     by its name or an alias) and always carry the area's current name; camera coverage lists follow the rename.
Nothing names a home, a room or a device; everything is read from Home Assistant's registries at run time.
"""
from __future__ import annotations

import copy
import json
import logging

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "jarvis.app_follow"
LINKS_KEY = "jh_device_links"
AFFECTS_PREFIX = "Affects heating: "
AFFECTS_ID_PREFIX = "affects_heating_"
NOTE_PREFIX = "jarvis_app_follow_"
_STATE = "jh_app_follow"
_NO = object()   # "this value did not change"
FOLLOWER_DOMAINS = ("assist_satellite", "media_player")


def norm(value) -> str:
    from .apps_lead import norm as _n
    return _n(value)


# ---- pure rules (tested without Home Assistant) ------------------------------------------------
def name_follow(name_by_user, old_name, new_name) -> bool:
    """True when the device's own name is only a copy of the integration's OLD name and the integration now names it
    differently: the copy is cleared so the new app name shows. A hand-set name (anything else) is kept."""
    if not name_by_user or not old_name or norm(old_name) == norm(new_name):
        return False
    return norm(name_by_user) == norm(old_name)


def area_follow(device_area, old_room, new_room, areas, create=False):
    """What a device does when its integration's room changes from old_room to new_room.
    areas: [{area_id, name, aliases}]. Returns None (stay), ("move", area_id), ("create", room) or ("flag", room)."""
    from .apps_lead import area_index
    idx = area_index(areas)
    old_aid = idx.get(norm(old_room)) if old_room else None
    if device_area is not None and device_area != old_aid:
        return None                       # moved by hand: it stays
    new_room = str(new_room or "").strip()
    if not new_room:
        return None                       # the integration dropped its room: the area stays
    new_aid = idx.get(norm(new_room))
    if new_aid is not None:
        return None if new_aid == device_area else ("move", new_aid)
    return ("create", new_room) if create else ("flag", new_room)


def link_follow(follower_area, leader_old, leader_new, last_set=None):
    """The area a linked device takes when its leader is in leader_new (was leader_old), or None to stay. It follows while it
    is in no area, in the leader's old area, or in the area it last followed; an area set by hand stops it."""
    if not leader_new or follower_area == leader_new:
        return None
    if follower_area is None or follower_area == leader_old or (last_set is not None and follower_area == last_set):
        return leader_new
    return None


def link_plan(plan, areas) -> tuple:
    """Floor plan rooms linked to areas by id, with the area's current name. plan: the floor_plan_rooms value
    ({floor: {rooms: [...]}} or {floor: [...]}); areas: {area_id: {"name", "aliases"}}.
    Returns (new plan, changed, {old name: new name})."""
    plan = copy.deepcopy(plan) if isinstance(plan, dict) else {}
    by_name = {}
    for aid, a in (areas or {}).items():
        by_name.setdefault(norm(a.get("name")), aid)
    for aid, a in (areas or {}).items():
        for al in a.get("aliases") or ():
            by_name.setdefault(norm(al), aid)
    changed, renames = False, {}
    for fdata in plan.values():
        rooms = fdata.get("rooms") if isinstance(fdata, dict) else fdata
        for r in rooms or []:
            if not isinstance(r, dict):
                continue
            aid = r.get("area_id")
            if not aid or aid not in (areas or {}):
                if r.get("type") in ("stairs", "door"):
                    continue
                found = by_name.get(norm(r.get("name")))
                if found is None:
                    continue
                r["area_id"], aid, changed = found, found, True
            name = str((areas[aid] or {}).get("name") or "")
            if name and r.get("name") != name:
                if r.get("name"):
                    renames[str(r["name"])] = name
                r["name"], changed = name, True
    return plan, changed, renames


def _plan_rooms(fdata) -> list:
    rooms = fdata.get("rooms") if isinstance(fdata, dict) else fdata
    return rooms if isinstance(rooms, list) else []


def follow_elements(elements, old_plan, new_plan) -> tuple:
    """Step 692: floor_plan_elements (windows, doors ...) tied to their room. An opening is saved with its room's NAME; when the room is
    renamed (link_plan renamed it in the saved plan) the opening is found by the name it was saved under (in old_plan) or by its area
    id, and now carries the room's current name and area id. new_plan is link_plan's result for old_plan (same rooms, same order).
    An opening whose name matches no room of the old plan is left as it is (nothing links it). Returns (new elements, changed)."""
    if not isinstance(elements, dict) or not isinstance(old_plan, dict) or not isinstance(new_plan, dict):
        return elements, False
    out, changed = copy.deepcopy(elements), False
    for fk, els in out.items():
        if not isinstance(els, list):
            continue
        olds, news = _plan_rooms(old_plan.get(fk)), _plan_rooms(new_plan.get(fk))
        if len(olds) != len(news):
            continue
        for e in els:
            if not isinstance(e, dict) or not e.get("room"):
                continue
            idx = next((i for i, r in enumerate(news) if isinstance(r, dict) and e.get("area_id") and r.get("area_id") == e.get("area_id")), None)
            if idx is None:
                idx = next((i for i, r in enumerate(olds) if isinstance(r, dict) and norm(r.get("name")) == norm(e.get("room"))), None)
            nr = news[idx] if idx is not None else None
            if not isinstance(nr, dict) or not nr.get("area_id") or not nr.get("name"):
                continue
            if e.get("room") != nr["name"] or e.get("area_id") != nr["area_id"]:
                e["room"], e["area_id"], changed = nr["name"], nr["area_id"], True
    return out, changed


def rename_covered(cameras, renames) -> tuple:
    """floor_plan_cameras with the camera coverage lists ("covered" room names) renamed. Returns (new value, changed)."""
    if not renames or not isinstance(cameras, dict):
        return cameras, False
    low = {norm(k): v for k, v in renames.items()}
    out, changed = copy.deepcopy(cameras), False
    for cams in out.values():
        for cam in cams if isinstance(cams, list) else []:
            cov = cam.get("coverage") if isinstance(cam, dict) else None
            if not isinstance(cov, dict) or not isinstance(cov.get("covered"), list):
                continue
            new = [low.get(norm(c), c) for c in cov["covered"]]
            if new != cov["covered"]:
                cov["covered"], changed = new, True
    return out, changed


def follower_name(leader_name, domains) -> str:
    """269: the name a linked device takes from its leader: "<leader> satellite" for a voice satellite, "<leader> speaker" for a
    media player, else the leader's name."""
    leader_name = str(leader_name or "").strip()
    if not leader_name:
        return ""
    if "assist_satellite" in domains:
        return leader_name + " satellite"
    if "media_player" in domains:
        return leader_name + " speaker"
    return leader_name


def name_take(current_nbu, last_given, want):
    """269: the name_by_user to set (or None to leave it): only while the follower's own name is empty or the one JARVIS last
    gave it, and it differs from what it should be now."""
    if not want or (current_nbu or None) == want:
        return None
    if current_nbu and current_nbu != last_given:
        return None                     # set by hand: stays
    return want


def alias_renames(old_names: dict, areas: dict) -> dict:
    """269b: {automation id: (old alias, new alias, old name, new name)} for the per-room automations JARVIS makes, of the areas
    renamed since (old_names: {area_id: name before})."""
    out = {}
    try:
        from .presence_lighting import automation_id as pl_id, ALIAS_PREFIX as pl_prefix   # step 601: "Lights controller: "
    except Exception:  # noqa: BLE001
        pl_id, pl_prefix = None, ""
    for aid, old in (old_names or {}).items():
        new = ((areas or {}).get(aid) or {}).get("name")
        if not new or new == old:
            continue
        for fn, prefix in ((pl_id, pl_prefix),):   # step 290: heating is one automation for every room
            if fn is not None:
                out[fn(aid)] = (prefix + str(old), prefix + str(new), str(old), str(new))
    return out


def label_renames(labels, old_names: dict, areas: dict) -> list:
    """[(label_id, new name)] for labels named "Affects heating: <old area name>" of areas renamed since (old_names: {area_id:
    the name before}). labels: [(label_id, name)]."""
    out = []
    for aid, old in (old_names or {}).items():
        new = ((areas or {}).get(aid) or {}).get("name")
        if not new or norm(new) == norm(old):
            continue
        for lid, lname in labels or ():
            if norm(lname) == norm(AFFECTS_PREFIX + str(old)):
                out.append((lid, AFFECTS_PREFIX + new))
    return out


# ---- Home Assistant side ----------------------------------------------------------------------
def _state(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def _leader_on(hass) -> bool:
    try:
        from .apps_lead import leader_on
        return leader_on(hass)
    except Exception:  # noqa: BLE001
        return False


def _create_rooms(hass) -> bool:
    try:
        from .apps_lead import lead_options, CREATE_KEY
        return bool(lead_options(hass).get(CREATE_KEY))
    except Exception:  # noqa: BLE001
        return False


def _cfg_get(hass, key, default=None):
    try:
        from . import jarvis_config
        from .directive_helper import get_entry
        value = jarvis_config.runtime_get(hass, get_entry(hass), key, default)
    except Exception:  # noqa: BLE001
        return default
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except Exception:  # noqa: BLE001
            return default
    return default if value is None else value


async def _cfg_set(hass, key, value) -> None:
    """Saved the way the panel saves a setting: the live copy and the settings file."""
    try:
        from .const import DOMAIN
        from .directive_helper import get_entry
        entry = get_entry(hass)
        data = hass.data.get(DOMAIN, {}).get(getattr(entry, "entry_id", None), {}) if entry is not None else {}
        if isinstance(data, dict):
            data.setdefault("runtime_config", {})[key] = value
    except Exception:  # noqa: BLE001
        pass
    from . import jarvis_config
    await hass.async_add_executor_job(jarvis_config.set_many, {key: value})


def _regs(hass):
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    return dr.async_get(hass), er.async_get(hass), ar.async_get(hass)


def _areas(area_reg) -> list:
    return [{"area_id": a.id, "name": a.name, "aliases": sorted(getattr(a, "aliases", None) or ())}
            for a in area_reg.async_list_areas()]


def _devs(dev_reg) -> list:
    from .integration_sync import jh_devices
    return jh_devices(dev_reg)


def _dev(dev_reg, did):
    get = getattr(dev_reg, "async_get", None)
    return get(did) if callable(get) and did else None


def _sa(dev) -> str | None:
    try:
        v = getattr(dev, "suggested_area", None)
    except Exception:  # noqa: BLE001 - a core that deprecated it
        return None
    return str(v).strip() or None if v else None


async def _mem(hass) -> dict:
    st = _state(hass)
    if st.get("mem") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
        st["mem"] = (await st["store"].async_load()) or {}
        st["mem"].setdefault("devices", {})
        st["mem"].setdefault("links", {})
        st["mem"].setdefault("areas", {})
    return st["mem"]


def _save_later(hass) -> None:
    st = _state(hass)
    if st.get("store") is not None:
        st["store"].async_delay_save(lambda: st["mem"], 10)


def _entity_areas_follow(ent_reg, device_id, old_area) -> None:
    if not old_area:
        return
    for e in list(ent_reg.entities.values()):
        if getattr(e, "device_id", None) == device_id and getattr(e, "area_id", None) == old_area:
            try:
                ent_reg.async_update_entity(e.entity_id, area_id=None)
            except Exception:  # noqa: BLE001
                pass


async def _tell(hass, key, text) -> None:
    try:
        await hass.services.async_call("persistent_notification", "create", {
            "title": "JARVIS: rooms from your apps", "message": text, "notification_id": NOTE_PREFIX + key})
    except Exception:  # noqa: BLE001
        pass


def _smartlife_room(hass, dev) -> bool:
    """Step 719: Rooms follow SmartLife alone moves this device."""
    try:
        from .smartlife_rooms import owns_room
        return owns_room(hass, dev)
    except Exception:  # noqa: BLE001
        return False


async def follow_device(hass, dev, old_name=_NO, old_room=_NO) -> list:
    """262: one device whose integration changed its name (old_name) and / or room (old_room; None = it had none). Returns
    what was done."""
    if dev is None or not _leader_on(hass):
        return []
    dev_reg, ent_reg, area_reg = _regs(hass)
    done = []
    if old_name is not _NO and name_follow(dev.name_by_user, old_name, dev.name):
        dev_reg.async_update_device(dev.id, name_by_user=None)
        done.append("name")
    if old_room is not _NO and old_room != _sa(dev) and not _smartlife_room(hass, dev):
        act = area_follow(dev.area_id, old_room, _sa(dev), _areas(area_reg), _create_rooms(hass))
        if act and act[0] == "create":
            try:
                aid = area_reg.async_create(act[1]).id
                act = ("move", aid)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS app follow: area not made: %s", type(exc).__name__)
                act = None
        if act and act[0] == "move":
            old_area = dev.area_id
            dev_reg.async_update_device(dev.id, area_id=act[1])
            _entity_areas_follow(ent_reg, dev.id, old_area)
            done.append("room")
        elif act and act[0] == "flag":
            await _tell(hass, "room_" + norm(act[1]).replace(" ", "_"),
                        "An integration put \"%s\" in the room \"%s\", which has no area in Home Assistant. Switch on \"Create "
                        "rooms\" (Settings > Optional pages > Apps lead) or make the area in Settings > Areas."
                        % (dev.name_by_user or dev.name or dev.id, act[1]))
    return done


def links(hass) -> dict:
    """{follower device id: leader device id}: the links set by id, plus satellites and speakers routed through a camera's
    device (via_device). Only devices that exist."""
    dev_reg, ent_reg, _ = _regs(hass)
    out = {}
    try:
        by_dev = {}
        for e in list(ent_reg.entities.values()):
            if getattr(e, "device_id", None):
                by_dev.setdefault(e.device_id, []).append(e.entity_id)
        for d in _devs(dev_reg):
            via = getattr(d, "via_device_id", None)
            if not via or via == d.id:
                continue
            mine = by_dev.get(d.id) or []
            if any(x.split(".", 1)[0] in FOLLOWER_DOMAINS for x in mine) and any(
                    x.startswith("camera.") for x in by_dev.get(via) or []):
                out[d.id] = via
    except Exception:  # noqa: BLE001
        pass
    explicit = _cfg_get(hass, LINKS_KEY, {}) or {}
    for f, l in (explicit.items() if isinstance(explicit, dict) else ()):
        if isinstance(f, str) and isinstance(l, str) and f != l:
            out[f] = l
    return drop_cycles({f: l for f, l in out.items() if _dev(dev_reg, f) is not None and _dev(dev_reg, l) is not None})


def leads_to(links: dict, start, target, limit: int = 256) -> bool:
    """Step 314: following the leaders from start (start, its leader, that one's leader ...) reaches target."""
    seen, cur = set(), start
    while cur is not None and cur not in seen and len(seen) < limit:
        if cur == target:
            return True
        seen.add(cur)
        cur = links.get(cur)
    return False


def drop_cycles(links: dict) -> dict:
    """Step 314: a device that (through others) follows itself follows nobody (A follows B and B follows A would rename and move
    them back and forth for ever); every other link stays."""
    return {f: l for f, l in links.items() if not leads_to(links, l, f)}


async def follow_links(hass, leader_id=None, leader_old=None) -> list:
    """263: linked devices take their leader's area (only those still following). Returns the devices moved."""
    dev_reg, ent_reg, _ = _regs(hass)
    mem = await _mem(hass)
    moved = []
    for f, l in links(hass).items():
        if leader_id is not None and l != leader_id:
            continue
        fd, ld = _dev(dev_reg, f), _dev(dev_reg, l)
        rec = mem["links"].get(f) if isinstance(mem["links"].get(f), dict) else {}
        last = rec.get("area")
        old = leader_old if leader_id is not None else rec.get("leader_area")
        target = link_follow(fd.area_id, old, ld.area_id, last)
        if target:
            prev = fd.area_id
            try:
                dev_reg.async_update_device(f, area_id=target)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS app follow: a linked device was not moved: %s", type(exc).__name__)
                continue
            _entity_areas_follow(ent_reg, f, prev)
            mem["links"].setdefault(f, {}).update({"area": target, "leader_area": ld.area_id})
            moved.append(f)
        elif fd.area_id == ld.area_id:
            mem["links"].setdefault(f, {}).update({"area": ld.area_id, "leader_area": ld.area_id})
        elif isinstance(mem["links"].get(f), dict):
            mem["links"][f]["leader_area"] = ld.area_id
    await _follow_names(hass, leader_id)
    _save_later(hass)
    return moved


def _domains(ent_reg, device_id) -> set:
    return {e.entity_id.split(".", 1)[0] for e in list(ent_reg.entities.values()) if getattr(e, "device_id", None) == device_id}


async def _follow_names(hass, leader_id=None) -> list:
    """269: linked devices take their leader's current name (while their own name is not set by hand)."""
    dev_reg, ent_reg, _ = _regs(hass)
    mem = await _mem(hass)
    named = []
    for f, l in links(hass).items():
        if leader_id is not None and l != leader_id:
            continue
        fd, ld = _dev(dev_reg, f), _dev(dev_reg, l)
        rec = mem["links"].setdefault(f, {}) if isinstance(mem["links"].get(f, {}), dict) else {}
        want = follower_name(ld.name_by_user or ld.name, _domains(ent_reg, f))
        new = name_take(fd.name_by_user, rec.get("name"), want)
        if new is not None:
            try:
                dev_reg.async_update_device(f, name_by_user=new)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS app follow: a linked device was not renamed: %s", type(exc).__name__)
                continue
            named.append(f)
        if (fd.name_by_user or None) in (None, rec.get("name"), want):
            rec["name"] = want
    return named


async def areas_renamed(hass) -> dict:
    """265 + 267: the names of areas renamed since the last look ({area_id: old name}); labels, the floor plan and camera
    coverage follow."""
    _, _, area_reg = _regs(hass)
    mem = await _mem(hass)
    now = {a.id: {"name": a.name, "aliases": sorted(getattr(a, "aliases", None) or ())} for a in area_reg.async_list_areas()}
    old = {aid: n for aid, n in (mem.get("areas") or {}).items() if aid in now and n != now[aid]["name"]}
    if old:
        try:
            from homeassistant.helpers import label_registry as lr
            reg = lr.async_get(hass)
            pairs = [(lab.label_id, lab.name) for lab in list(reg.async_list_labels())]
            for lid, new in label_renames(pairs, old, now):
                try:
                    reg.async_update(lid, name=new)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("JARVIS app follow: label not renamed: %s", type(exc).__name__)
        except Exception:  # noqa: BLE001
            pass
    if old:
        try:   # 269b: the per-room automations JARVIS made take the new room name (unless renamed by hand)
            from .kit_automations import follow_aliases
            await follow_aliases(hass, alias_renames(old, now))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS app follow: automation names not followed: %s", type(exc).__name__)
    await sync_floor_plan(hass, now)
    mem["areas"] = {aid: a["name"] for aid, a in now.items()}
    _save_later(hass)
    return old


async def sync_floor_plan(hass, areas=None) -> bool:
    """267: the saved floor plan's rooms carry their area's id and current name; coverage lists follow renames."""
    if areas is None:
        _, _, area_reg = _regs(hass)
        areas = {a.id: {"name": a.name, "aliases": sorted(getattr(a, "aliases", None) or ())} for a in area_reg.async_list_areas()}
    plan = _cfg_get(hass, "floor_plan_rooms", {})
    if not isinstance(plan, dict) or not plan:
        return False
    new, changed, renames = link_plan(plan, areas)
    # 692: the openings (windows, doors) follow their room's new name / get its area id, also when the plan itself did not change
    els = _cfg_get(hass, "floor_plan_elements", {})
    els2, echanged = follow_elements(els, plan, new)
    if echanged:
        await _cfg_set(hass, "floor_plan_elements", json.dumps(els2))
    if not changed:
        return echanged
    await _cfg_set(hass, "floor_plan_rooms", json.dumps(new))
    cams = _cfg_get(hass, "floor_plan_cameras", {})
    cams2, cchanged = rename_covered(cams, renames)
    if cchanged:
        await _cfg_set(hass, "floor_plan_cameras", json.dumps(cams2))
    return True


async def clear_camera_names(hass) -> bool:
    """264: JARVIS's own camera names (camera_names) are cleared once; Home Assistant's name is the one name. Step 314: a copy
    is kept first under camera_names_backup (merged with an earlier copy), so nothing a user typed is lost."""
    try:
        from . import jarvis_config
        names = await hass.async_add_executor_job(jarvis_config.get, "camera_names", {})
        if names:
            old = await hass.async_add_executor_job(jarvis_config.get, "camera_names_backup", {})
            keep = dict(old) if isinstance(old, dict) else {}
            keep.update(names if isinstance(names, dict) else {"value": names})
            await hass.async_add_executor_job(jarvis_config.set, "camera_names_backup", keep)
            await hass.async_add_executor_job(jarvis_config.set, "camera_names", {})
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def reconcile(hass) -> dict:
    """At a start: changes made while Home Assistant was off are followed (by the values kept per device id)."""
    dev_reg, _, _ = _regs(hass)
    mem = await _mem(hass)
    seen = mem["devices"]
    done = {"names": 0, "rooms": 0}
    for d in _devs(dev_reg):
        prev = seen.get(d.id)
        if isinstance(prev, dict):
            on = prev.get("name") if "name" in prev and prev.get("name") != d.name else _NO
            orm = prev.get("room") if "room" in prev and prev.get("room") != _sa(d) else _NO
            if on is not _NO or orm is not _NO:
                try:
                    did = await follow_device(hass, d, on, orm)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("JARVIS app follow: %s", type(exc).__name__)
                    did = []
                done["names"] += "name" in did
                done["rooms"] += "room" in did
        seen[d.id] = {"name": d.name, "room": _sa(d)}
    for gone in [k for k in seen if _dev(dev_reg, k) is None]:
        seen.pop(gone, None)
    done["linked"] = len(await follow_links(hass))
    done["renamed_areas"] = len(await areas_renamed(hass))
    done["camera_names_cleared"] = await clear_camera_names(hass)
    _save_later(hass)
    return done


async def on_device_event(hass, data) -> None:
    dev_reg, _, _ = _regs(hass)
    mem = await _mem(hass)
    did, action = data.get("device_id"), data.get("action")
    if action == "remove":
        mem["devices"].pop(did, None)
        mem["links"].pop(did, None)
        _save_later(hass)
        return
    dev = _dev(dev_reg, did)
    if dev is None:
        return
    changes = data.get("changes") or {}
    prev = mem["devices"].get(did) if isinstance(mem["devices"].get(did), dict) else {}
    old_name = changes["name"] if "name" in changes else (
        prev["name"] if "name" in prev and prev.get("name") != dev.name else _NO)
    old_room = changes["suggested_area"] if "suggested_area" in changes else (
        prev["room"] if "room" in prev and prev.get("room") != _sa(dev) else _NO)
    if action == "update" and (old_name is not _NO or old_room is not _NO):
        await follow_device(hass, dev, old_name, old_room)
    mem["devices"][did] = {"name": dev.name, "room": _sa(dev)}
    if action == "update" and "area_id" in changes:
        await follow_links(hass, did, changes.get("area_id"))
    elif action == "update" and ("name" in changes or "name_by_user" in changes):
        await _follow_names(hass, did)   # 269: the leader was renamed
    _save_later(hass)


async def set_link(hass, follower, leader) -> dict:
    """Set (or with no leader, remove) one link by device ids; the follower moves at once when it follows."""
    dev_reg, _, _ = _regs(hass)
    if _dev(dev_reg, follower) is None or (leader and _dev(dev_reg, leader) is None):
        raise ValueError("Unknown device")
    if leader == follower:
        raise ValueError("A device cannot follow itself")
    if leader:   # step 314: no loops - the leader may not (through others) follow this device already
        now = {f: l for f, l in links(hass).items() if f != follower}
        if leads_to(now, leader, follower):
            raise ValueError("That would be a loop: the chosen device already follows this one")
    cur = dict(_cfg_get(hass, LINKS_KEY, {}) or {})
    if leader:
        cur[follower] = leader
    else:
        cur.pop(follower, None)
    await _cfg_set(hass, LINKS_KEY, cur)
    if leader:
        mem = await _mem(hass)
        mem["links"].pop(follower, None)
        fd, ld = _dev(dev_reg, follower), _dev(dev_reg, leader)
        if fd.area_id != ld.area_id:   # linking is the choice to follow: it moves now
            prev = fd.area_id
            dev_reg.async_update_device(follower, area_id=ld.area_id)
            _entity_areas_follow(_regs(hass)[1], follower, prev)
        mem["links"][follower] = {"area": ld.area_id, "leader_area": ld.area_id}
        await _follow_names(hass, leader)
        _save_later(hass)
    return {"links": cur}


async def async_setup(hass, entry) -> None:
    """Listens to device and area registry changes; a reconcile at the start (after Home Assistant started)."""
    import voluptuous as vol
    from homeassistant.core import callback
    from homeassistant.components import websocket_api
    st = _state(hass)
    await _mem(hass)

    @callback
    def dev_changed(event):
        hass.async_create_task(_safe(on_device_event(hass, dict(event.data))))

    @callback
    def area_changed(_event):
        hass.async_create_task(_safe(areas_renamed(hass)))

    async def _safe(coro):
        try:
            await coro
        except Exception as exc:  # noqa: BLE001 - never break JARVIS
            _LOGGER.debug("JARVIS app follow: %s", type(exc).__name__)

    entry.async_on_unload(hass.bus.async_listen("device_registry_updated", dev_changed))
    entry.async_on_unload(hass.bus.async_listen("area_registry_updated", area_changed))

    fired = []

    async def start(_event=None):
        fired.append(1)
        await _safe(reconcile(hass))

    if getattr(hass, "is_running", True):
        hass.async_create_task(start())
    else:
        unsub = hass.bus.async_listen_once("homeassistant_started", start)
        entry.async_on_unload(lambda: None if fired else unsub())   # step 696: a one-time listener that ran is gone already

    if not st.get("ws"):
        st["ws"] = True

        @websocket_api.websocket_command({vol.Required("type"): "jarvis/device_links",
                                          vol.Optional("follower"): str, vol.Optional("leader"): vol.Any(str, None)})
        @websocket_api.require_admin
        @websocket_api.async_response
        async def ws_links(hass_, connection, msg):
            try:
                if "follower" in msg:
                    await set_link(hass_, msg["follower"], msg.get("leader") or None)
                connection.send_result(msg["id"], {"links": links(hass_)})
            except ValueError as exc:
                connection.send_error(msg["id"], "invalid", str(exc))
        websocket_api.async_register_command(hass, ws_links)

    if not hass.services.has_service("jarvis", "follow_device_room"):
        async def svc(call):
            from .kit_automations import check_admin
            await check_admin(hass, call)
            try:
                await set_link(hass, str(call.data.get("device_id") or ""), str(call.data.get("leader_device_id") or "") or None)
            except ValueError as exc:
                from homeassistant.exceptions import HomeAssistantError
                raise HomeAssistantError(str(exc)) from exc
        hass.services.async_register("jarvis", "follow_device_room", svc, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA))

        def _gone():
            try:
                hass.services.async_remove("jarvis", "follow_device_room")
            except Exception:  # noqa: BLE001
                pass
        entry.async_on_unload(_gone)
