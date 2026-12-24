"""Clean Jarvis steps 188-189: JARVIS options that make ordinary Home Assistant automations.

Presence lighting (presence_lighting.py) and the away pack (away_pack.py) are not hidden code: switching them on makes normal
automations in automations.yaml, the same file and format Home Assistant's own automation editor writes, so every rule shows in
Settings > Automations & scenes, can be opened, edited, switched off or deleted there, and carries a label that says JARVIS made
it. JARVIS writes an automation only when its id is not in the file yet: an automation that is already there (one you edited, or
one with that id you made yourself) is never touched again. One JARVIS made and you deleted is not made again (each option keeps
that memory itself).

Nothing here names a home, a person, a room or a device.
"""
from __future__ import annotations

import asyncio
import logging
import os

_LOGGER = logging.getLogger(__name__)

FILE = "automations.yaml"
_LOCK = "jh_kit_automations_lock"


def _lock(hass):
    lock = hass.data.get(_LOCK)
    if lock is None:
        lock = hass.data[_LOCK] = asyncio.Lock()
    return lock


def path(hass) -> str:
    return hass.config.path(FILE)


def read_file(p: str) -> list:
    """The automations in the file (a list), [] when there is no file or it is empty. Raises ValueError when the file is not a
    list (a hand-made layout JARVIS must not rewrite). Runs in the executor."""
    if not os.path.exists(p):
        return []
    from homeassistant.util.yaml import load_yaml
    data = load_yaml(p)
    if data is None:
        return []
    if not isinstance(data, list):
        raise ValueError("%s is not a list of automations" % FILE)
    return data


def write_file(p: str, data: list) -> None:
    """Written the way Home Assistant's automation editor writes it (its yaml dump, atomic). Runs in the executor."""
    from homeassistant.util.file import write_utf8_file_atomic
    from homeassistant.util.yaml import dump
    write_utf8_file_atomic(p, dump(data))


def ids_in(data) -> set:
    return {str(a.get("id")) for a in (data or []) if isinstance(a, dict) and a.get("id") is not None}


def merge(data: list, configs: list) -> tuple:
    """(new list, ids added): configs whose id is not in data yet are appended; the rest of the file stays as it is."""
    have = ids_in(data)
    added = [c for c in configs if str(c.get("id")) not in have]
    return list(data or []) + added, [str(c["id"]) for c in added]


def rename_aliases(data: list, renames: dict) -> list:
    """Step 269b: automations JARVIS made, found by id, whose alias is still the one it gave (old) take the new one; the room
    name in the description follows too. renames: {id: (old alias, new alias, old room, new room)}. Returns the ids changed
    (data is changed in place). An alias you changed yourself stays."""
    done = []
    for a in data or []:
        if not isinstance(a, dict):
            continue
        r = (renames or {}).get(str(a.get("id")))
        if not r or a.get("alias") != r[0]:
            continue
        a["alias"] = r[1]
        d = a.get("description")
        if isinstance(d, str) and r[2] and (" for %s;" % r[2]) in d:
            a["description"] = d.replace(" for %s;" % r[2], " for %s;" % r[3])
        done.append(str(a["id"]))
    return done


async def follow_aliases(hass, renames: dict) -> list:
    """Step 269b: rename_aliases on automations.yaml, then reload automations (as the editor does)."""
    if not renames:
        return []
    async with _lock(hass):
        p = path(hass)
        data = await hass.async_add_executor_job(read_file, p)
        done = rename_aliases(data, renames)
        if not done:
            return []
        await hass.async_add_executor_job(write_file, p, data)
    await hass.services.async_call("automation", "reload", {}, blocking=True)
    return done


REV_KEY = "kit_rev"   # step 602: the revision of an automation JARVIS made (a trigger variable)


def upgrade_configs(data: list, configs: list, rev: int, reset=None) -> list:
    """Step 602: automations JARVIS made, found by id, whose trigger variable kit_rev is below rev are replaced by the new config
    (in place in data). The alias stays (yours, or the one the room rename gave it), and every trigger variable you set keeps its
    value, except those in reset ({key: old default}) that still have the old default. Returns [(id, old config)]."""
    new_by_id = {str(c.get("id")): c for c in configs or []}
    done = []
    for i, a in enumerate(data or []):
        if not isinstance(a, dict):
            continue
        c = new_by_id.get(str(a.get("id")))
        if c is None:
            continue
        old_tv = a.get("trigger_variables") if isinstance(a.get("trigger_variables"), dict) else {}
        try:
            have = int(old_tv.get(REV_KEY) or 0)
        except (TypeError, ValueError):
            have = 0
        if have >= int(rev):
            continue
        import copy
        n = copy.deepcopy(c)
        tv = dict(n.get("trigger_variables") or {})
        for k, v in old_tv.items():
            if k == REV_KEY or k not in tv:
                continue
            if reset and k in reset and v == reset[k]:
                continue
            tv[k] = v
        tv[REV_KEY] = int(rev)
        n["trigger_variables"] = tv
        if a.get("alias"):
            n["alias"] = a["alias"]
        data[i] = n
        done.append((str(a.get("id")), a))
    return done


async def upgrade(hass, configs: list, rev: int, reset=None) -> list:
    """Step 602: upgrade_configs on automations.yaml; each replaced automation is kept as it was in
    /config/jarvis/automation_backups/<id>-<time>.json; then automations are reloaded. Returns the ids replaced."""
    if not configs:
        return []
    async with _lock(hass):
        p = path(hass)
        data = await hass.async_add_executor_job(read_file, p)
        done = upgrade_configs(data, configs, rev, reset)
        if not done:
            return []

        def _backup():
            import json
            import time as _t
            d = hass.config.path("jarvis", "automation_backups")
            os.makedirs(d, exist_ok=True)
            for i, old in done:
                with open(os.path.join(d, "%s-%d.json" % (i, int(_t.time()))), "w", encoding="utf-8") as f:
                    json.dump(old, f, indent=1, default=str)
        await hass.async_add_executor_job(_backup)
        await hass.async_add_executor_job(write_file, p, data)
    await hass.services.async_call("automation", "reload", {}, blocking=True)
    _LOGGER.warning("JARVIS: %s updated to revision %s (the old version is in jarvis/automation_backups)",
                    ", ".join(i for i, _ in done), rev)
    return [i for i, _ in done]


def patch_strings(o, pairs):
    """(new object, number of replacements): every string inside o with the exact text old replaced by new (pairs: [(old, new)]).
    A text that already holds new is left as it is."""
    if isinstance(o, str):
        n = 0
        for old, new in pairs:
            if old in o and new not in o:
                n += o.count(old)
                o = o.replace(old, new)
        return o, n
    if isinstance(o, list):
        out, n = [], 0
        for x in o:
            y, k = patch_strings(x, pairs)
            out.append(y)
            n += k
        return out, n
    if isinstance(o, dict):
        out, n = {}, 0
        for key, x in o.items():
            y, k = patch_strings(x, pairs)
            out[key] = y
            n += k
        return out, n
    return o, 0


async def patch_text(hass, automation_ids, pairs) -> list:
    """Step 621: in the automations with these ids (in automations.yaml) replace exact texts (pairs: [(old, new)]), nothing else: for
    an automation that is yours to edit and so is not replaced by a new revision. The automation as it was is kept in
    /config/jarvis/automation_backups/<id>-<time>.json; automations are reloaded when something changed. Returns the ids changed."""
    wanted = {str(i) for i in automation_ids or []}
    async with _lock(hass):
        p = path(hass)
        data = await hass.async_add_executor_job(read_file, p)
        done = []
        for i, a in enumerate(data or []):
            if isinstance(a, dict) and str(a.get("id")) in wanted:
                new, n = patch_strings(a, pairs)
                if n:
                    done.append((str(a.get("id")), a))
                    data[i] = new
        if not done:
            return []

        def _backup():
            import json
            import time as _t
            d = hass.config.path("jarvis", "automation_backups")
            os.makedirs(d, exist_ok=True)
            for i, old in done:
                with open(os.path.join(d, "%s-%d.json" % (i, int(_t.time()))), "w", encoding="utf-8") as f:
                    json.dump(old, f, indent=1, default=str)
        await hass.async_add_executor_job(_backup)
        await hass.async_add_executor_job(write_file, p, data)
    await hass.services.async_call("automation", "reload", {}, blocking=True)
    _LOGGER.warning("JARVIS: %s updated (camera label rule; the old version is in jarvis/automation_backups)", ", ".join(i for i, _ in done))
    return [i for i, _ in done]


async def existing_ids(hass) -> set:
    try:
        return ids_in(await hass.async_add_executor_job(read_file, path(hass)))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: %s not readable: %s", FILE, exc)
        return set()


async def ensure(hass, configs: list) -> list:
    """Append the automations whose id is missing, then reload automations (as the editor does). Returns the ids added."""
    if not configs:
        return []
    async with _lock(hass):
        p = path(hass)
        data = await hass.async_add_executor_job(read_file, p)
        new, added = merge(data, configs)
        if not added:
            return []
        await hass.async_add_executor_job(write_file, p, new)
    await hass.services.async_call("automation", "reload", {}, blocking=True)
    return added


def entity_id_for(hass, automation_id: str):
    """The automation entity of an automation id (its unique id), or None (not loaded yet, or deleted)."""
    try:
        from homeassistant.helpers import entity_registry as er
        return er.async_get(hass).async_get_entity_id("automation", "automation", str(automation_id))
    except Exception:  # noqa: BLE001
        return None


def ensure_label(hass, name: str, icon: str | None = None, color: str | None = None, description: str | None = None):
    """The id of the label called name (matched case-insensitively), made when missing. None when labels cannot be read."""
    try:
        from homeassistant.helpers import label_registry as lr
        reg = lr.async_get(hass)
        want = str(name).strip().casefold()
        for lab in list(reg.async_list_labels()):
            if str(getattr(lab, "name", "")).strip().casefold() == want or str(getattr(lab, "label_id", "")) == want:
                return lab.label_id
        kw = {k: v for k, v in (("icon", icon), ("color", color), ("description", description)) if v}
        return reg.async_create(name, **kw).label_id
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: label %r not made: %s", name, exc)
        return None


# ---- step 627: the integrations whose devices are cameras, in ONE place. A template cannot see a disabled camera entity, so every room
# rule skips the sensors of a device that integration_entities() lists for one of these platforms (next to states.camera and the label
# "Camera" below). A camera brand that is not listed here still works through the label; to list one more, add its platform name.
CAMERA_PLATFORMS = ("onvif", "tapo_control")
CAMERA_ENTITIES = ("(states.camera | map(attribute='entity_id') | list" + "".join(" + integration_entities('%s')" % p for p in CAMERA_PLATFORMS) + ")")
CAMERA_ENTITIES_ONVIF = "(states.camera | map(attribute='entity_id') | list + integration_entities('onvif'))"   # before step 627


# ---- step 621: the label "Camera" on every device that owns a camera entity (disabled or not)
CAMERA_LABEL = "Camera"
_CAM_KEY = "jh_camera_label"


def camera_device_ids(hass) -> set:
    """Devices that own ANY camera entity in the entity registry, user-disabled ones too (a Jinja template cannot see a disabled
    entity, so a camera whose camera entities are all switched off would not look like a camera)."""
    from homeassistant.helpers import entity_registry as er
    return {e.device_id for e in list(er.async_get(hass).entities.values())
            if str(e.entity_id).startswith("camera.") and getattr(e, "device_id", None)}


def sync_camera_label(hass, remembered=None) -> list:
    """Put the label "Camera" on the devices that own a camera entity (any brand, nothing named). The label is what the room
    logic reads (label_devices): a camera's motion / person / sound sensors never count as someone in the room. You can take the
    label off a device or put it on another one in Settings > Devices; a device JARVIS labelled once (remembered) is never labelled
    again. Returns the device ids labelled now."""
    ids = camera_device_ids(hass)
    done = []
    if not ids:
        return done
    lab = ensure_label(hass, CAMERA_LABEL, icon="mdi:cctv",
                       description="Made by JARVIS: motion, person and sound sensors of a camera are not someone in the room")
    if not lab:
        return done
    from homeassistant.helpers import device_registry as dr
    reg = dr.async_get(hass)
    seen = remembered if remembered is not None else set()
    for did in sorted(ids):
        dev = reg.async_get(did)
        if dev is None or did in seen:
            continue
        seen.add(did)
        if lab in (getattr(dev, "labels", None) or ()):
            continue
        reg.async_update_device(did, labels=set(getattr(dev, "labels", None) or ()) | {lab})
        done.append(did)
    return done


def setup_camera_label(hass, entry) -> None:
    """Step 621: the camera label is kept up to date: once Home Assistant runs, and 20 s after a camera entity or a new device is
    added to the registry. Safe to call from every option's setup (it sets itself up once)."""
    st = hass.data.setdefault(_CAM_KEY, {})
    if st.get("on"):
        return
    st["on"] = True
    from homeassistant.core import callback
    from homeassistant.helpers.event import async_call_later

    async def run(_now=None):
        st["wait"] = None
        try:
            from homeassistant.helpers.storage import Store
            if st.get("store") is None:
                st["store"] = Store(hass, 1, "jarvis_camera_label", private=True)
                st["seen"] = set((await st["store"].async_load() or {}).get("devices") or [])
            done = sync_camera_label(hass, st["seen"])
            await st["store"].async_save({"devices": sorted(st["seen"])})
            if done:
                _LOGGER.info("JARVIS: label %s put on %d camera device(s)", CAMERA_LABEL, len(done))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: camera label not synced: %s", exc)

    @callback
    def changed(event=None):
        data = getattr(event, "data", None) or {}
        eid = str(data.get("entity_id") or "")
        if eid and not eid.startswith("camera."):
            return
        if st.get("wait"):
            st["wait"]()
        st["wait"] = async_call_later(hass, 20, run)

    for ev in ("entity_registry_updated", "device_registry_updated"):
        entry.async_on_unload(hass.bus.async_listen(ev, changed))

    def cancel():
        w = st.pop("wait", None)
        if w:
            w()
    entry.async_on_unload(cancel)
    if getattr(hass, "is_running", True):
        hass.async_create_background_task(run(), "jarvis camera label")
    else:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED

        fired = []

        @callback
        def _started(_e=None):
            fired.append(1)
            hass.async_create_task(run())
        unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)

        def _drop():
            if fired:   # step 697: a one-time listener that ran is gone already
                return
            try:
                unsub()
            except Exception:  # noqa: BLE001 - already fired
                pass
        entry.async_on_unload(_drop)


def add_label(hass, entity_id: str, label_id: str) -> bool:
    """Put a label on an entity (kept with its other labels). False when the entity is not in the registry."""
    if not entity_id or not label_id:
        return False
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        entry = reg.async_get(entity_id)
        if entry is None:
            return False
        labels = set(getattr(entry, "labels", None) or ())
        if label_id not in labels:
            reg.async_update_entity(entity_id, labels=labels | {label_id})
        return True
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: label not set on %s: %s", entity_id, exc)
        return False


async def set_on(hass, automation_ids, on: bool) -> list:
    """Switch these automations on or off with Home Assistant's own automation.turn_on / turn_off (what the toggle in Settings
    does). Returns the entity ids switched; ids that are not loaded are skipped."""
    done = []
    for aid in automation_ids or ():
        eid = entity_id_for(hass, aid)
        if not eid:
            continue
        st = hass.states.get(eid)
        if st is not None and st.state == ("on" if on else "off"):
            continue
        try:
            await hass.services.async_call("automation", "turn_on" if on else "turn_off", {"entity_id": eid}, blocking=True)
            done.append(eid)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: %s not switched: %s", eid, exc)
    return done


async def check_admin(hass, call) -> None:
    """JARVIS's action services for automations: an automation or script (no login) and administrators may call them; another
    login gets Home Assistant's Unauthorized (they reach other people's lamps and phones). Step 313 (review 1.0.0, major 4): a
    call with no login that comes from JARVIS's conversation / AI path (voice with no login, the AI's own tools) is refused too;
    only automations and scripts call with no login."""
    from homeassistant.exceptions import Unauthorized
    uid = getattr(getattr(call, "context", None), "user_id", None)
    if not uid:
        try:
            from .jarvis_identity import in_ai_request
            ai = in_ai_request()
        except Exception:  # noqa: BLE001
            ai = True   # fail closed
        if ai:
            raise Unauthorized(context=call.context)
        return
    user = await hass.auth.async_get_user(uid)
    if user is None or not getattr(user, "is_admin", False):
        raise Unauthorized(context=call.context)


# ---- steps 198-200: helpers made the way Settings > Devices & services > Helpers makes them, and one switch routine
async def ensure_helper(hass, domain: str, object_id: str, data: dict):
    """The entity id of a UI helper (input_text, input_number, input_datetime, ...). An existing one with that entity id (yours,
    or made before) is used as it is and never changed; else it is made through Home Assistant's own helper collection, the one
    behind the Helpers page (a normal helper: rename, change or delete it there). None when it cannot be made."""
    eid = "%s.%s" % (domain, object_id)
    if hass.states.get(eid) is not None:
        return eid
    try:
        from homeassistant.helpers import entity_registry as er
        if er.async_get(hass).async_get(eid) is not None:
            return eid
    except Exception:  # noqa: BLE001
        pass
    try:
        from .optional_cleanup import _from_ws
        coll = _from_ws(hass, domain + "/create")
        if coll is None:
            _LOGGER.warning("JARVIS: the %s helpers were not found, so %s was not made; make it in Settings > Helpers", domain, eid)
            return None
        await coll.async_create_item(dict(data))
        return eid
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS: helper %s not made: %s", eid, exc)
        return None


class Pack:
    """One JARVIS option that makes a set of automations (steps 198-200, like the away pack of step 189): made once by id, labelled,
    switched off (not deleted) with the option, switched back on with it; what you deleted is made again only after off and on."""

    def __init__(self, key: str, store_key: str, label: str, icon: str, state_key: str):
        self.key, self.store_key, self.label, self.icon, self.state_key = key, store_key, label, icon, state_key

    def st(self, hass) -> dict:
        return hass.data.setdefault(self.state_key, {})

    def enabled(self, hass) -> bool:
        try:
            from .optional_pages import _opt
            return _opt(hass, self.key, False) is True
        except Exception:  # noqa: BLE001
            return False

    async def mem(self, hass) -> dict:
        st = self.st(hass)
        if st.get("mem") is None:
            from homeassistant.helpers.storage import Store
            st["store"] = Store(hass, 1, self.store_key, private=True)
            try:
                st["mem"] = dict(await st["store"].async_load() or {})
            except Exception:  # noqa: BLE001
                st["mem"] = {}
            st["mem"].setdefault("created", [])
            st["mem"].setdefault("disabled", [])
        return st["mem"]

    async def save(self, hass) -> None:
        st = self.st(hass)
        try:
            await st["store"].async_save(st["mem"])
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS %s: memory not saved: %s", self.key, exc)

    async def sync(self, hass, make_configs, before=None) -> dict:
        """make_configs(hass) -> the automations wanted now (a coroutine function); before(hass): helpers/labels first."""
        mem = await self.mem(hass)
        if not self.enabled(hass):
            switched = await set_on(hass, mem["created"], False)
            if switched:
                mem["disabled"] = sorted(set(mem["disabled"]) | set(mem["created"]))
                await self.save(hass)
            status = {"state": "off"}
        else:
            if mem["disabled"]:
                await set_on(hass, mem["disabled"], True)
                mem["disabled"] = []
            if before is not None:
                await before(hass)
            existing = await existing_ids(hass)
            todo = [c for c in await make_configs(hass) if c["id"] not in existing and c["id"] not in mem["created"]]
            added = await ensure(hass, todo) if todo else []
            if added:
                label = ensure_label(hass, self.label, icon=self.icon, description="Made by JARVIS: " + self.label)
                for aid in added:
                    add_label(hass, entity_id_for(hass, aid), label)
                mem["created"] = sorted(set(mem["created"]) | set(added))
            await self.save(hass)
            status = {"state": "on", "made": added, "count": len(mem["created"])}
        self.st(hass)["status"] = status
        return status

    async def switch(self, hass, on: bool, make_configs, before=None) -> None:
        if on:
            mem = await self.mem(hass)
            existing = await existing_ids(hass)
            mem["created"] = [i for i in mem["created"] if i in existing]
            await self.save(hass)
        hass.async_create_task(self.sync(hass, make_configs, before))

    async def setup(self, hass, entry, make_configs, before=None) -> None:
        """At JARVIS start: a run once Home Assistant is running (nothing while the option is off)."""
        await self.mem(hass)
        if not self.enabled(hass):
            return
        if getattr(hass, "is_running", True):
            hass.async_create_background_task(self.sync(hass, make_configs, before), "jarvis " + self.key)
            return
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
        from homeassistant.core import callback

        fired = []

        @callback
        def _started(_e=None):   # jh-listener-536: a @callback runs in the event loop (a plain lambda ran in a worker thread, where
            fired.append(1)
            hass.async_create_task(self.sync(hass, make_configs, before))   # hass.async_create_task is an error since 2026.12)

        unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)

        def _safe():
            if fired:   # step 697: a one-time listener that ran is gone already
                return
            try:
                unsub()
            except Exception:  # noqa: BLE001 - already fired
                pass
        entry.async_on_unload(_safe)
