"""Clean Jarvis step 189: the away pack (JARVIS option "Away pack", jh_opt_away, off by default) and the action
jarvis.notify_admins (always available).

"Someone home" means a resident is home: persons without the not-resident label of step 186 (JARVIS setting, default "Not
resident"). Switching the option on makes three ordinary Home Assistant automations (label "JARVIS away pack"; each one is yours to
read and edit in Settings > Automations, its settings are its variables):

  * "Away: everything off when the last resident leaves" (jarvis_away_all_off): nobody home for away_minutes (5): every room's lamps
    are remembered (light memory, step 188) and switched off, and everything labelled "Off when away" or "Heater" is switched off -
    never anything labelled "Manual heater" (a measuring plug that feeds a heater with its own thermostat stays on). Once per
    absence: something you switch on from afar while away is not switched off again; checked again every 5 minutes, so a restart
    while away is covered.
  * "Away: alert when a door or window opens while nobody is home" (jarvis_away_alerts): a door, window, opening or garage door
    sensor opens (JARVIS reports it as the event jarvis_away_opening; not a sensor coming back from unavailable, not in the first
    3 minutes after a start) while nobody has been home for arm_minutes (2): jarvis.notify_admins with a picture of a camera in the
    same room, once per sensor per 30 minutes.
  * "Away: welcome home" (jarvis_away_welcome_home): the first resident comes home: every room with a light memory (the away rule's
    and Presence lighting's, step 202) comes back as it was, only where it is dark, not in night mode and not where a lamp is on
    or was switched by hand lately; rooms without a memory stay off.

The labels "Off when away", "Heater", "Manual heater" and "Admin alerts" are made when the option is switched on, so they can be
picked in Settings > Labels / on each entity.

jarvis.notify_admins (message, title, tag, camera_entity, url, channel, importance, dedupe_minutes): a push to the phones of every
person that carries the label "Admin alerts" (JARVIS setting jh_admin_alerts_label): person -> the Home Assistant app(s) signed in
with that person's login, and the apps of that person's phone trackers, resolved live. With nobody labelled, the active
administrators' own phones. Android channel "Alerts" (high importance, no expiry, a tag so repeats replace each other). A phone is
only used when Home Assistant ties its notify service to exactly that app (step 159). With no phone at all the alert is held in the
Home Assistant log (administrators only), never broadcast.

Nothing here names a home, a person, a room or a device.
"""
from __future__ import annotations

import logging
import re
import time

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_away"
LABEL_KEY = "jh_admin_alerts_label"
DEFAULT_ADMIN_LABEL = "Admin alerts"
MAX_LABEL = 60
AUTO_LABEL = "JARVIS away pack"
OFF_LABEL, HEATER_LABEL, MANUAL_HEATER_LABEL = "off_when_away", "heater", "manual_heater"   # label ids (names below)
LABELS = (("Off when away", "mdi:power-plug-off", "JARVIS away pack: switched off when the last resident leaves"),
          ("Heater", "mdi:radiator", "JARVIS away pack: a heater, switched off when the last resident leaves"),
          ("Manual heater", "mdi:radiator-disabled", "JARVIS away pack: never switched off by JARVIS (e.g. a heater's measuring plug)"),
          (DEFAULT_ADMIN_LABEL, "mdi:bell-alert", "JARVIS: this person's phones get the admin alerts (jarvis.notify_admins)"))
IDS = ("jarvis_away_all_off", "jarvis_away_alerts", "jarvis_away_welcome_home")
AWAY_REV = 640   # step 640: the revision of "Away: everything off" (an installed one is replaced at the next sync, kit_automations.upgrade; your values stay)
OPENING_EVENT = "jarvis_away_opening"
OPENING_CLASSES = ("door", "window", "opening", "garage_door")
CHANNEL = "Alerts"
START_GRACE = 180
STORE_KEY = "jarvis.away_pack"
_STATE = "jh_away_pack"


def _norm(text) -> str:
    return re.sub(r"[\s_\-]+", "_", str(text or "").strip().casefold()).strip("_")


def clean_label(value) -> str:
    """The admin-alerts label name: plain text, 1-60 characters (empty = the default)."""
    if value is None:
        return DEFAULT_ADMIN_LABEL
    if not isinstance(value, str):
        raise ValueError("A label name (text)")
    value = " ".join(value.split())
    if not value:
        return DEFAULT_ADMIN_LABEL
    if len(value) > MAX_LABEL or any(ord(ch) < 32 for ch in value):
        raise ValueError("A label name of at most %d characters" % MAX_LABEL)
    return value


def _st(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def _opt(hass, key, default=None):
    from .optional_pages import _opt as opt
    return opt(hass, key, default)


def enabled(hass) -> bool:
    return _opt(hass, KEY, False) is True


def admin_label(hass) -> str:
    try:
        return clean_label(_opt(hass, LABEL_KEY, DEFAULT_ADMIN_LABEL))
    except ValueError:
        return DEFAULT_ADMIN_LABEL


def not_resident_label(hass) -> str:
    try:
        from .residents import label_name
        return label_name(hass)
    except Exception:  # noqa: BLE001
        return "Not resident"


def panel_config(hass) -> dict:
    return {LABEL_KEY: admin_label(hass), "jh_away_status": dict(_st(hass).get("status") or {})}


# ---- the automations
def _t_res(var="not_resident_label") -> str:
    return ("{%- set nr = label_entities(" + var + ") -%}"
            "{%- set res = states.person | rejectattr('entity_id', 'in', nr) | list -%}"
            "{%- set home_now = res | selectattr('state', 'eq', 'home') | list | count > 0 -%}"
            "{%- set left = (res | map(attribute='last_changed') | map('as_timestamp') | max) if res else 0 -%}"
            # step 640: a resident whose state is unknown / unavailable (a tracker that dropped out) is not away
            "{%- set unsure = res | selectattr('state', 'in', ['unknown', 'unavailable']) | list | count > 0 -%}")


TPL_NOBODY = _t_res() + "{{ res | count > 0 and not home_now and not unsure }}"
TPL_SOMEONE = _t_res() + "{{ home_now }}"
TPL_ALL_OFF_GATE = (_t_res() +
                    "{%- set lt = as_timestamp(this.attributes.get('last_triggered'), 0) if this is defined and this.attributes is defined else 0 -%}"
                    "{{ res | count > 0 and not home_now and not unsure and as_timestamp(now()) - left >= (away_minutes | float(5)) * 60 and lt < left }}")
TPL_ARMED = (_t_res() +
             "{{ res | count > 0 and not home_now and as_timestamp(now()) - left >= (arm_minutes | float(2)) * 60 }}")
# Step 525: a resident's dead phone (battery 5% or less, silent over 10 minutes) cannot say that its owner came home, so the away
# alert stays quiet while one is dead (it is most likely them walking in). Found the generic way: the person's device trackers ->
# their device -> its battery level sensors. Residents only (the not-resident label).
TPL_PHONE_DEAD = ("{%- set nr = label_entities(not_resident_label) -%}{%- set ns = namespace(dead=false) -%}"
                  "{%- for p in states.person | rejectattr('entity_id', 'in', nr) -%}"
                  "{%- for t in (p.attributes.device_trackers or []) -%}{%- set d = device_id(t) -%}{%- if d -%}"
                  "{%- for b in device_entities(d) | select('match', 'sensor[.].*battery_level$') -%}{%- set s = states[b] -%}"
                  "{%- if s and s.state | is_number and s.state | float(100) <= 5 and (now() - s.last_updated).total_seconds() > 600 -%}"
                  "{%- set ns.dead = true -%}{%- endif -%}{%- endfor -%}{%- endif -%}{%- endfor -%}{%- endfor -%}{{ ns.dead }}")
TPL_NO_PHONE_DEAD = TPL_PHONE_DEAD.replace("{{ ns.dead }}", "{{ not ns.dead }}")
# step 640: a heater is labelled on the entity or on its device (the heating controller reads both); a device labelled 'Manual heater' is never switched
_S_OFF = ("{%- set keep = label_entities(manual_heater_label) + (label_devices(manual_heater_label) | map('device_entities') | sum(start=[])) -%}"
          "{%- set hdev = label_devices(heater_label) | map('device_entities') | sum(start=[]) | select('match', '(switch|climate)[.]') | list -%}"
          "{%- set cand = (label_entities(off_label) + label_entities(heater_label) + hdev) | unique | reject('in', keep) | list -%}"
          "{%- set offl = cand | select('has_value') | reject('is_state', 'off') | list -%}")
_S_LIGHTS = ("{%- set keep = label_entities(manual_heater_label) -%}"
             "{%- set lightl = states.light | selectattr('state', 'eq', 'on') | map(attribute='entity_id') | reject('in', keep) | list -%}")
TPL_OFF_LIST, TPL_OFF_ANY = _S_OFF + "{{ offl }}", _S_OFF + "{{ offl | count > 0 }}"
TPL_LIGHTS_ON, TPL_LIGHTS_ANY = _S_LIGHTS + "{{ lightl }}", _S_LIGHTS + "{{ lightl | count > 0 }}"


def all_off_config(away_minutes=5) -> dict:
    return {
        "id": IDS[0],
        "alias": "Away: everything off when the last resident leaves",
        "description": (
            "Made by JARVIS (Settings > Optional pages > Away pack); yours to edit. Nobody home (persons without the not-resident "
            "label) for away_minutes: every room's lamps are remembered (JARVIS light memory, for Welcome home) and switched off, "
            "and everything labelled '%s' or '%s' that is on is switched off - never anything labelled '%s'. Once per absence: "
            "what you switch on from afar while away stays on. Checked every 5 minutes as well (a restart while away)." %
            (LABELS[0][0], LABELS[1][0], LABELS[2][0])),
        "mode": "single",
        "max_exceeded": "silent",
        "trigger_variables": {"away_minutes": int(away_minutes), "not_resident_label": "Not resident",
                              "off_label": OFF_LABEL, "heater_label": HEATER_LABEL, "manual_heater_label": MANUAL_HEATER_LABEL,
                              "kit_rev": AWAY_REV},
        "triggers": [
            {"alias": "Nobody home", "trigger": "template", "id": "away", "value_template": TPL_NOBODY,
             "for": {"minutes": int(away_minutes)}},
            {"alias": "Every 5 minutes (a restart while away)", "trigger": "time_pattern", "minutes": "/5", "id": "recheck"},
        ],
        "conditions": [
            {"alias": "Nobody home for away_minutes, and not done yet for this absence", "condition": "template",
             "value_template": TPL_ALL_OFF_GATE},
        ],
        "actions": [
            {"alias": "Remember every room's lamps (for Welcome home)", "action": "jarvis.light_memory_save",
             "continue_on_error": True, "data": {"source": "away"}},
            {"alias": "Lamps off", "if": [{"condition": "template", "value_template": TPL_LIGHTS_ANY}],
             "then": [{"action": "light.turn_off", "target": {"entity_id": TPL_LIGHTS_ON}, "continue_on_error": True}]},
            {"alias": "Everything labelled 'Off when away' or 'Heater' off (never 'Manual heater')",
             "if": [{"condition": "template", "value_template": TPL_OFF_ANY}],
             "then": [{"action": "homeassistant.turn_off", "target": {"entity_id": TPL_OFF_LIST}, "continue_on_error": True}]},
        ],
    }


def alerts_config(arm_minutes=2) -> dict:
    return {
        "id": IDS[1],
        "alias": "Away: alert when a door or window opens while nobody is home",
        "description": (
            "Made by JARVIS (Settings > Optional pages > Away pack); yours to edit. A door, window, opening or garage door sensor "
            "opens (JARVIS sends the event %s; not a sensor coming back from unavailable, not in the first minutes after a start) "
            "while nobody has been home for arm_minutes: a push to the admin alerts phones (jarvis.notify_admins, persons with the "
            "label '%s', channel Alerts) with a picture of a camera in the same room, once per sensor per 30 minutes. No alert while a "
            "resident's phone is dead (battery 5%% or less, silent over 10 minutes): that is most likely them coming home." %
            (OPENING_EVENT, DEFAULT_ADMIN_LABEL)),
        "mode": "queued",
        "max": 10,
        "max_exceeded": "silent",
        "trigger_variables": {"arm_minutes": int(arm_minutes), "not_resident_label": "Not resident", "dedupe_minutes": 30},
        "triggers": [{"alias": "A door or window opened (reported by JARVIS)", "trigger": "event", "event_type": OPENING_EVENT,
                      "id": "opened"}],
        "conditions": [{"alias": "Nobody home for arm_minutes", "condition": "template", "value_template": TPL_ARMED},
                       {"alias": "Skip while a resident's phone is dead (likely them coming home)", "condition": "template",
                        "value_template": TPL_NO_PHONE_DEAD}],
        "actions": [
            {"variables": {
                "sensor": "{{ trigger.event.data.entity_id }}",
                "room": "{{ trigger.event.data.area or '' }}",
                "camera": "{{ (area_entities(trigger.event.data.area_id) | select('match', 'camera[.]') | list + [''])[0] if trigger.event.data.area_id else '' }}",
            }},
            {"alias": "Push to the admin alerts phones", "action": "jarvis.notify_admins", "continue_on_error": True,
             "data": {"title": "Nobody is home: {{ trigger.event.data.name }} opened",
                      "message": "{{ trigger.event.data.name }}{{ ' (' ~ room ~ ')' if room else '' }} opened at {{ now().strftime('%H:%M') }} while nobody is home.",
                      "tag": "away_{{ sensor }}", "camera_entity": "{{ camera }}", "dedupe_minutes": "{{ dedupe_minutes }}"}},
        ],
    }


def welcome_config() -> dict:
    return {
        "id": IDS[2],
        "alias": "Away: welcome home",
        "description": (
            "Made by JARVIS (Settings > Optional pages > Away pack); yours to edit. The first resident comes home: every room with a "
            "light memory (the rooms 'Away: everything off when the last resident leaves' switched off, and the rooms Presence "
            "lighting remembered) comes back exactly as it was (JARVIS light memory), only where it is dark, not in night mode, and "
            "not where a lamp is on or was switched by hand in the last pause_minutes. Rooms without a memory stay off."),
        "mode": "single",
        "max_exceeded": "silent",
        "trigger_variables": {"not_resident_label": "Not resident", "pause_minutes": 30},
        "triggers": [{"alias": "Someone (a resident) is home", "trigger": "template", "id": "home", "value_template": TPL_SOMEONE}],
        "conditions": [],
        "actions": [{"alias": "Bring the dark rooms back as they were", "action": "jarvis.light_memory_restore",
                     "continue_on_error": True,
                     "data": {"only_dark": True, "pause_minutes": "{{ pause_minutes }}"}}],   # step 202: every room's memory
    }


def configs(nr_label="Not resident") -> list:
    out = [all_off_config(), alerts_config(), welcome_config()]
    for c in out:
        c["trigger_variables"]["not_resident_label"] = nr_label
    return out


# ---- admin alert phones
def label_ids(hass, name) -> set:
    want = _norm(name)
    out = {want}
    try:
        from homeassistant.helpers import label_registry as lr
        for lab in list(lr.async_get(hass).async_list_labels()):
            if want in (_norm(lab.label_id), _norm(getattr(lab, "name", ""))):
                out.add(lab.label_id)
    except Exception:  # noqa: BLE001
        pass
    return out


def labelled_persons(hass, name) -> list:
    """person states carrying the label (by id or name)."""
    ids = label_ids(hass, name)
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for st in hass.states.async_all("person"):
        entry = reg.async_get(st.entity_id)
        if entry is not None and set(getattr(entry, "labels", None) or ()) & ids:
            out.append(st)
    return out


def _entry_devices(hass, entry) -> set:
    try:
        from homeassistant.helpers import device_registry as dr
        return {d.id for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)}
    except Exception:  # noqa: BLE001
        return set()


def person_phones(hass, persons) -> list:
    """notify services (mobile_app_*) of these persons: apps signed in with their login, and the apps of their trackers."""
    from .jh_notify import _jh_phone_targets, jh_phone_service
    try:
        entries = list(hass.config_entries.async_entries("mobile_app"))
    except Exception:  # noqa: BLE001
        return []
    targets = _jh_phone_targets(hass)
    users = {p.attributes.get("user_id") for p in persons} - {None, ""}
    tracker_devs = set()
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        for p in persons:
            for t in p.attributes.get("device_trackers") or ():
                e = reg.async_get(str(t))
                if e is not None and getattr(e, "device_id", None):
                    tracker_devs.add(e.device_id)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for entry in entries:
        data = getattr(entry, "data", None) or {}
        mine = data.get("user_id") in users or bool(tracker_devs & _entry_devices(hass, entry))
        if not mine:
            continue
        svc = jh_phone_service(hass, entry, entries, targets)
        if svc and svc not in out:
            out.append(svc)
    return out


async def alert_phones(hass) -> list:
    persons = labelled_persons(hass, admin_label(hass))
    if persons:
        return person_phones(hass, persons)
    from .jh_notify import admin_phones
    return await admin_phones(hass)


def payload(message, title=None, tag=None, camera=None, url=None, channel=CHANNEL, importance="high") -> dict:
    data = {"channel": channel or CHANNEL, "importance": importance or "high", "priority": "high", "ttl": 0,
            "push": {"interruption-level": "time-sensitive"}}
    if str(importance or "").lower() == "low":   # step 480: a low-importance push (the Info channel) is quiet, not time-sensitive
        data.update({"priority": "low"})
        data.pop("ttl", None)
        data.pop("push", None)
    if tag:
        data["tag"] = str(tag)
    if camera and str(camera).startswith("camera."):
        data["image"] = "/api/camera_proxy/%s" % camera   # the app fetches it with its own login
        data["entity_id"] = str(camera)
    if url:
        data["url"] = data["clickAction"] = str(url)
    out = {"message": str(message), "data": data}
    if title:
        out["title"] = str(title)
    return out


def _deduped(hass, tag, minutes, now) -> bool:
    if not tag or not minutes:
        return False
    seen = _st(hass).setdefault("sent", {})
    if now - seen.get(tag, 0) < float(minutes) * 60:
        return True
    seen[tag] = now   # recorded now so a second alert arriving while this one is sent is held back; taken out again if no phone took it
    return False


async def notify_admins(hass, message, title=None, tag=None, camera=None, url=None, channel=CHANNEL, importance="high",
                        dedupe_minutes=0) -> dict:
    now = time.time()
    try:
        dedupe = float(dedupe_minutes or 0)
    except (TypeError, ValueError):
        dedupe = 0
    if _deduped(hass, tag, dedupe, now):
        return {"sent": [], "deduped": True, "held": False}
    phones = await alert_phones(hass)
    body = payload(message, title, tag, camera, url, channel, importance)
    sent = []
    from .notify_routing import without_pictures   # the "Admin alerts" label can be on somebody who is no administrator
    each = await without_pictures(hass, phones, body)
    for svc in phones:
        try:
            await hass.services.async_call("notify", svc, dict(each[svc]), blocking=True)
            sent.append(svc)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS notify_admins: notify.%s failed: %s", svc, exc)
    if not sent:
        if tag and dedupe:   # only an alert a phone took holds back the next one (a held one must be retried)
            _st(hass).setdefault("sent", {}).pop(tag, None)
        _LOGGER.warning("JARVIS admin alert held (no admin alerts phone reachable): %s", str(title or message)[:120])
    return {"sent": sent, "deduped": False, "held": not sent}


async def _svc_notify(hass, call):
    from .kit_automations import check_admin
    await check_admin(hass, call)
    d = call.data
    if not str(d.get("message") or "").strip():
        from homeassistant.exceptions import HomeAssistantError
        raise HomeAssistantError("message is required")
    return await notify_admins(hass, d.get("message"), d.get("title"), d.get("tag"), d.get("camera_entity"), d.get("url"),
                               d.get("channel") or CHANNEL, d.get("importance") or "high", d.get("dedupe_minutes") or 0)


# ---- openings while away (the event the alert automation listens to)
def opening_event(hass, old, new, now, started) -> dict | None:
    """The jarvis_away_opening event data for a door/window state change, or None (not an opening, from unavailable, start)."""
    if new is None or old is None or new.state != "on" or old.state != "off":
        return None
    if new.attributes.get("device_class") not in OPENING_CLASSES:
        return None
    if started is None or now - started < START_GRACE:
        return None
    from .presence_lighting import _area_of
    area_id = _area_of(hass, new.entity_id)
    area = None
    if area_id:
        try:
            from homeassistant.helpers import area_registry as ar
            a = ar.async_get(hass).async_get_area(area_id)
            area = getattr(a, "name", None)
        except Exception:  # noqa: BLE001
            area = None
    return {"entity_id": new.entity_id, "name": new.attributes.get("friendly_name") or new.entity_id,
            "area_id": area_id, "area": area, "device_class": new.attributes.get("device_class")}


# ---- switching on / off
async def _mem(hass) -> dict:
    st = _st(hass)
    if st.get("mem") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
        try:
            st["mem"] = dict(await st["store"].async_load() or {})
        except Exception:  # noqa: BLE001
            st["mem"] = {}
        st["mem"].setdefault("created", [])
        st["mem"].setdefault("disabled", [])
    return st["mem"]


async def _save(hass) -> None:
    st = _st(hass)
    try:
        await st["store"].async_save(st["mem"])
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS away pack: memory not saved: %s", exc)


async def async_sync(hass) -> dict:
    from . import kit_automations as ka
    mem = await _mem(hass)
    if not enabled(hass):
        switched = await ka.set_on(hass, mem["created"], False)
        if switched:
            mem["disabled"] = sorted(set(mem["disabled"]) | set(mem["created"]))
            await _save(hass)
        status = {"state": "off"}
    else:
        if mem["disabled"]:
            await ka.set_on(hass, mem["disabled"], True)
            mem["disabled"] = []
        existing = await ka.existing_ids(hass)
        todo = [c for c in configs(not_resident_label(hass)) if c["id"] not in existing and c["id"] not in mem["created"]]
        added = await ka.ensure(hass, todo) if todo else []
        try:   # step 640: "Away: everything off" made before this revision gets the new rules (the old one is kept in jarvis/automation_backups)
            await ka.upgrade(hass, [c for c in configs(not_resident_label(hass)) if c["id"] == IDS[0]], AWAY_REV)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS away pack: the automation was not updated: %s", exc)
        if added:
            label = ka.ensure_label(hass, AUTO_LABEL, icon="mdi:home-export-outline", description="Made by JARVIS: Away pack")
            for aid in added:
                ka.add_label(hass, ka.entity_id_for(hass, aid), label)
            mem["created"] = sorted(set(mem["created"]) | set(added))
        for name, icon, desc in LABELS:
            ka.ensure_label(hass, admin_label(hass) if name == DEFAULT_ADMIN_LABEL else name, icon=icon, description=desc)
        await _save(hass)
        status = {"state": "on", "made": added, "phones": len(await alert_phones(hass))}
    _st(hass)["status"] = status
    return status


async def async_switch(hass, on: bool) -> None:
    """The panel switch: on makes again what you deleted (forgets it), then a run."""
    if on:
        from . import kit_automations as ka
        mem = await _mem(hass)
        existing = await ka.existing_ids(hass)
        mem["created"] = [i for i in mem["created"] if i in existing]
        await _save(hass)
    hass.async_create_task(async_sync(hass))


async def async_setup(hass, entry) -> None:
    """jarvis.notify_admins, the opening reporter (only while the option is on) and a first run."""
    import voluptuous as vol
    from homeassistant.core import SupportsResponse, callback
    st = _st(hass)
    await _mem(hass)
    if not hass.services.has_service("jarvis", "notify_admins"):
        async def handler(call):
            return await _svc_notify(hass, call)
        hass.services.async_register("jarvis", "notify_admins", handler, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA),
                                     supports_response=SupportsResponse.OPTIONAL)

        def _gone():
            try:
                hass.services.async_remove("jarvis", "notify_admins")
            except Exception:  # noqa: BLE001
                pass
        entry.async_on_unload(_gone)
    if getattr(hass, "is_running", True):
        st.setdefault("started", time.time())
    else:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED

        fired = []

        @callback
        def _started(_e=None):
            fired.append(1)
            st["started"] = time.time()
            if enabled(hass):
                hass.async_create_task(async_sync(hass))
        unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)

        def _safe():
            if fired:   # step 697: a one-time listener that ran is gone already
                return
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        entry.async_on_unload(_safe)

    @callback
    def _filter(event_data) -> bool:
        return str(event_data.get("entity_id") or "").startswith("binary_sensor.")

    @callback
    def _changed(event):
        if not enabled(hass):
            return
        try:
            data = opening_event(hass, event.data.get("old_state"), event.data.get("new_state"), time.time(), st.get("started"))
        except Exception:  # noqa: BLE001
            data = None
        if data:
            hass.bus.async_fire(OPENING_EVENT, data)
    entry.async_on_unload(hass.bus.async_listen("state_changed", _changed, event_filter=_filter))
    if enabled(hass) and getattr(hass, "is_running", True):
        hass.async_create_background_task(async_sync(hass), "jarvis away pack")
