"""Clean Jarvis step 188: presence lighting (JARVIS option "Presence lighting", jh_opt_presence, off by default).

Switching it on makes one ordinary Home Assistant automation per room ("Presence lighting: <room>", id
jarvis_presence_lights_<area id>, label "JARVIS presence lighting") for every area that has a presence sensor (a binary_sensor with
device class occupancy, presence or motion that is not part of a camera) and at least one lamp. The rule lives in the automation,
where it can be read and edited in Settings > Automations; its settings are the automation's own variables:

  * someone comes in and every lamp of the room is off: the room comes back exactly as it was left (light memory, below); without
    a memory the lamps go on, but only when it is dark (the sun below the elevation of the helper
    'Lights: dark below sun elevation', or an illuminance sensor of the room
    under lux_below lx, or an "illumination" sensor that says Dark) and only when no lamp of the room was switched by hand in the
    last pause_minutes (a hand change pauses the room: the automation never fights you);
  * the room has been empty for off_minutes (default 5, the panel setting is the default for new rooms) and lamps have been on at
    least that long: JARVIS remembers each lamp (on/off, brightness, colour or white, effect), then they go off. A lamp switched on
    by hand a minute ago in an empty room is not fought. Step 420: after twice off_minutes empty, a lamp with the label "Reconnecting lamp" that is
    still on and was not switched by a login goes off too (its connection blips, so it had a fresh "last changed" and was never switched off);
  * night mode: nothing happens in a room while an input_boolean in that room carrying the label "Night mode" is on, or between
    night_from and night_to (HH:MM, empty = no window);
  * restart-safe: after a Home Assistant start or an automation reload the room is checked again one minute later (someone already
    in the room gets the lamps; an empty room is switched off after off_minutes counted from the start);
  * a room whose area carries the label "Own presence automation" is left to your own automation; lamps with the label "No
    presence lighting" are never switched (a room's configuration lights, such as a heater's backlight, get it when the room's
    automation is made).

Step 450 (2026-11-25, the owner's presence audit): a room whose area has the label "Always dark room" is always dark (a toilet, a
hallway without a window: the lamps also go on by day); an area label "Lights off after N min" sets that room's off delay instead
of off_minutes; a lamp with the label "Presence from <Room>" follows that room's presence instead of its own room's (a lamp in
the hallway that shows the toilet is in use); a radar (mmWave) presence sensor - the label "Presence radar" on it or its device,
or a device model in radar_models - is only called stuck after radar_stuck_minutes (180), and "the resident is in another room"
only counts once "Where is each person" has not changed for elsewhere_seconds (180).

Light memory (services jarvis.light_memory_save / light_memory_restore / light_memory_forget): JARVIS's private store, kept over
restarts, dropped after keep_hours (12; step 556: the memory of a room that emptied after room_keep_hours, 1) or when a lamp of
that room is switched by hand after it was saved. Restored lamps that are
unavailable are skipped. The away pack (step 189) saves every room when the last resident leaves and restores the dark rooms when
someone comes home.

Step 556: a lamp with the label "Stays on when dark" goes on at dusk while someone is home (automation "Lamps that stay on when
dark", made once with the option), is not switched off with its empty room while the sun is down, and is not counted as "a lamp
is already on". Rooms whose automation was made before step 556 keep their rule until that automation is deleted and the option
is switched off and on.

Step 601 (2026-12-10, the owner's lamp rules; the lights controller): the room automations are now "Lights controller: <room>"
(id jarvis_lights_<area>); the step 188 ones (jarvis_presence_lights_<area>) are switched off once and kept in the file. A lamp
switched by hand holds its room until the room has been empty for its off delay (no fixed 30 minutes): someone coming in after
that gets the normal lamps again. An empty room wins over "Stays on when dark". A lamp that comes back ON from unavailable (a
power cut, a reconnect) is no hand change: it goes off when its room is empty. Night mode stays per room (the room's own
"Night mode" helper): rooms without one (living room, hallway, toilet) still light up for someone walking through at night.

Hand changes are told apart here, in one place: a change by a login (app, dashboard, voice, JARVIS on someone's behalf) or one
with no context at all (a device button or a vendor app) is by hand; not by hand are automations and scripts (a parent context),
the echo of such a command (a context-less report of the same lamp within 30 s, as cloud integrations send), a lamp that comes back
from unavailable or reports together with its device's other entities (a reconnect), and anything in the first 3 minutes after Home
Assistant started. Only on/off counts, not attribute updates.

Everything is read live from the registries: rooms, sensors and lamps that are added or removed are followed. JARVIS makes an
automation once per room; one that already exists (edited by you) is never changed again; one you deleted is not made again until
you switch the option off and on. Switching the option off switches JARVIS's automations off (not deleted); on again switches them
back on.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import timedelta

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_presence"
OFF_KEY = "jh_presence_off_minutes"
DEFAULT_OFF = 5
MIN_OFF, MAX_OFF = 1, 240
DEFAULT_PAUSE = 30
KEEP_HOURS = 12
ROOM_KEEP_HOURS = 1        # step 556: a memory saved when a ROOM emptied is only brought back this long (other memories: keep_hours)
STUCK_MINUTES = 30         # step 340: a presence sensor "on" this long with no other activity in its room counts as stuck (room empty)
ARRIVE_SECONDS = 60        # step 340: the light memory is restored only when the presence change is at most this old
SUN_ELEVATION = 3
# the dark threshold is a setting: a normal helper (Settings > Devices & services > Helpers), read live by the automations
DARK_HELPER = "input_number.lights_dark_below_sun_elevation"
DARK_HELPER_DATA = {"name": "Lights: dark below sun elevation", "min": -10, "max": 20, "step": 1, "mode": "box",
                    "unit_of_measurement": "°", "icon": "mdi:weather-sunset"}
LUX_BELOW = 30
START_GRACE = 180          # seconds after Home Assistant started: no change counts as by hand
ECHO_S = 30                # a context-less report this soon after an automation's change of the same lamp is its echo
RECONNECT_S = 3            # another entity of the lamp's device reported this close: a reconnect, not a hand
DROP_AFTER_SAVE = 30       # a hand change this long after a memory was saved drops it
EFFECT_DELAY = 2           # seconds: some lamps only take an effect once they are on

AUTO_LABEL = "JARVIS presence lighting"
OWN_LABEL = "Own presence automation"
SKIP_LABEL = "No presence lighting"
SKIP_LABEL_2 = "Not on presence"           # step 602: a second label with the same meaning (a home that already had one)
SCENE_LABEL = "Always Scene"               # step 602: an area label: arriving switches every lamp on in the effect below, no memory
SCENE_EFFECT = "Scene"
REV = 746                                  # the dark threshold is a helper (DARK_HELPER) / step 627 / 621 / 604 / 602: the revision of the automations made here (kit_automations.upgrade)
RETIRE_WAIT_S = 600                        # step 602: old automations still not loaded this long after the start: go on without them
NIGHT_LABEL = "Night mode"
# step 450 (2026-11-25, the owner's presence audit)
DARK_LABEL = "Always dark room"            # an area with this label is always dark (a toilet, a hallway without a window)
RADAR_LABEL = "Presence radar"             # a mmWave presence sensor (entity or device): stuck only after RADAR_STUCK_MINUTES
RADAR_MODELS = "snzb-06|fp1|fp2|fp300|zy-m100|ld24|mmwave|mm-wave|radar"   # device models that are radars without the label
RADAR_STUCK_MINUTES = 180
ELSEWHERE_SECONDS = 180                    # "the resident is in another room" counts once Where is each person is unchanged this long
OFF_AFTER_RE = r"lights?[ _]off[ _]after[ _]([0-9]+)[ _]min"   # area label "Lights off after 10 min": that room's off_minutes
LINK_PREFIX = "presence from "             # lamp label "Presence from <Room>": the lamp follows that room, not its own
ENTRY_LABEL = "Entry door"                 # step 503: label (entity or area) on the door(s) people leave and enter the home by
LEFT_WINDOW_S = 1800                       # step 503: an entry door moved this long before the last resident's phone left = really left
STAY_LABEL = "Stays on when dark"         # step 556: a lamp with this label stays on while the sun is down and someone is home
STAY_ID = "jarvis_presence_stay_on_dark"   # step 556: the one automation that switches those lamps on
ID_PREFIX = "jarvis_lights_"               # step 601: the lights controller's per-room automations (hand holds until empty)
ALIAS_PREFIX = "Lights controller: "       # step 601: the room automation's name (app_follow renames it with its area)
OLD_PREFIX = "jarvis_presence_lights_"     # step 188 automations: switched off once by step 601 (kept in the file)
RETIRED_KEY = "retired_601"
RECONNECT_CHECK_S = (30, 120)              # step 601: a lamp back from unavailable is checked after these seconds
PRESENCE_CLASSES = ("occupancy", "presence", "motion")
STORE_KEY = "jarvis.presence_lighting"
EVERY = timedelta(minutes=5)
SETTLE = 30
_STATE = "jh_presence_lighting"
NOT_STATES = ("unavailable", "unknown", None)
SAVED_ATTRS = ("brightness", "color_mode", "hs_color", "color_temp_kelvin", "xy_color", "rgb_color", "rgbw_color",
               "rgbww_color", "effect")
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _norm(text) -> str:
    return re.sub(r"[\s_\-]+", "_", str(text or "").strip().casefold()).strip("_")


def clean_minutes(value) -> int:
    """Minutes before an empty room's lamps go off: a whole number 1-240. Raises ValueError otherwise."""
    if isinstance(value, bool) or value is None:
        raise ValueError("Minutes: a whole number from %d to %d" % (MIN_OFF, MAX_OFF))
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("Minutes: a whole number from %d to %d" % (MIN_OFF, MAX_OFF)) from None
    if number != int(number) or not MIN_OFF <= number <= MAX_OFF:
        raise ValueError("Minutes: a whole number from %d to %d" % (MIN_OFF, MAX_OFF))
    return int(number)


def clean_time(value) -> str:
    """'' or HH:MM (a night window end)."""
    value = str(value or "").strip()
    if value and not _TIME_RE.match(value):
        raise ValueError("A time as HH:MM")
    return value


# ---- the home as plain data (read from Home Assistant in read_home; built by hand in tests)
def label_matches(home: dict, label_ids, name) -> bool:
    """True when one of label_ids is the label called name (by id or name, case, spaces and dashes ignored)."""
    want = _norm(name)
    names = home.get("labels") or {}
    return any(_norm(lid) == want or _norm(names.get(lid, "")) == want for lid in (label_ids or ()))


def _attrs(home, eid) -> dict:
    st = (home.get("states") or {}).get(eid)
    return dict(st.get("attributes") or {}) if st else {}


def _state(home, eid):
    st = (home.get("states") or {}).get(eid)
    return st.get("state") if st else None


def area_entities(home: dict, area_id) -> list:
    return sorted(eid for eid, e in (home.get("entities") or {}).items() if e.get("area_id") == area_id)


from .kit_automations import CAMERA_ENTITIES, CAMERA_PLATFORMS   # step 603 / 627: the camera integrations are listed in ONE place (kit_automations)


def camera_devices(home: dict) -> set:
    """Devices of a camera: one with a camera entity, an ONVIF device, or (step 621) one that owns ANY camera entity in the registry,
    disabled or not (home["camera_devices"]) or carries the label "Camera" (home["camera_label_devices"])."""
    return ({e.get("device_id") for eid, e in (home.get("entities") or {}).items()
             if e.get("device_id") and (eid.startswith("camera.") or e.get("platform") in CAMERA_PLATFORMS)}
            | set(home.get("camera_devices") or ()) | set(home.get("camera_label_devices") or ()))


def presence_sensors(home: dict, area_id) -> list:
    """binary_sensors of the area with device class occupancy / presence / motion, not part of a camera (camera motion and
    person detection are too noisy for lights)."""
    cams = camera_devices(home)
    ents = home.get("entities") or {}
    return [eid for eid in area_entities(home, area_id) if eid.startswith("binary_sensor.")
            and _attrs(home, eid).get("device_class") in PRESENCE_CLASSES and ents[eid].get("device_id") not in cams]


def is_setting(e: dict) -> bool:
    return str(e.get("category") or "").lower() in ("config", "diagnostic")


def linked_area(home: dict, eid):
    """Step 450: the area a lamp follows instead of its own - the lamp has a label "Presence from <Room>" (the room by its name;
    None: no such label or no such room)."""
    names = home.get("labels") or {}
    areas = home.get("areas") or {}
    for lid in ((home.get("entities") or {}).get(eid) or {}).get("labels") or ():
        name = str(names.get(lid, "")).strip().casefold()
        if name.startswith(LINK_PREFIX):
            want = _norm(name[len(LINK_PREFIX):])
            for aid, a in areas.items():
                if _norm((a or {}).get("name")) == want or _norm(aid) == want:
                    return aid
    return None


def lamps(home: dict, area_id) -> list:
    """The area's lights JARVIS switches: not labelled "No presence lighting", not a device's configuration light. Step 450: a
    lamp labelled "Presence from <Room>" counts for that room and not for its own."""
    ents = home.get("entities") or {}
    out = []
    for eid in sorted(ents):
        labs = ents[eid].get("labels")
        if not eid.startswith("light.") or label_matches(home, labs, SKIP_LABEL) or label_matches(home, labs, SKIP_LABEL_2) \
                or is_setting(ents[eid]):
            continue
        link = linked_area(home, eid)
        if (link or ents[eid].get("area_id")) == area_id:
            out.append(eid)
    return out


def setting_lights(home: dict, area_id) -> list:
    ents = home.get("entities") or {}
    return [eid for eid in area_entities(home, area_id) if eid.startswith("light.") and is_setting(ents[eid])
            and not label_matches(home, ents[eid].get("labels"), SKIP_LABEL)]


def only_stay_lamps(home: dict, entry) -> bool:
    """Step 602: True when every lamp of a saved look is labelled 'Stays on when dark' (or the look has no lamp)."""
    ents = home.get("entities") or {}
    saved = [x.get("entity_id") for x in (entry or {}).get("lamps") or [] if x.get("entity_id")]
    return all(label_matches(home, (ents.get(e) or {}).get("labels"), STAY_LABEL) for e in saved)


def own_area(home: dict, area_id) -> bool:
    return label_matches(home, ((home.get("areas") or {}).get(area_id) or {}).get("labels"), OWN_LABEL)


def qualifies(home: dict, area_id) -> bool:
    return bool(presence_sensors(home, area_id)) and bool(lamps(home, area_id)) and not own_area(home, area_id)


def automation_id(area_id) -> str:
    return ID_PREFIX + re.sub(r"[^a-z0-9_]+", "_", str(area_id).lower()).strip("_")


def plan(home: dict, mem: dict, existing: set) -> list:
    """Areas that get an automation now: they qualify, have none (by id) and JARVIS never made one for them before."""
    done = set((mem or {}).get("created") or {})
    return [aid for aid in sorted(home.get("areas") or {})
            if qualifies(home, aid) and aid not in done and automation_id(aid) not in existing]


def room_off_minutes(home: dict, area_id, default) -> float:
    """Step 601: the room's off delay as the automation computes it: an area label 'Lights off after N min', else default."""
    names = home.get("labels") or {}
    for lid in ((home.get("areas") or {}).get(area_id) or {}).get("labels") or ():
        m = re.findall(OFF_AFTER_RE, ("%s %s" % (lid, names.get(lid, ""))).lower())
        if m:
            return float(m[0])
    return float(default)


def room_presence(home: dict, area_id) -> str:
    """Step 601: 'occupied' (a presence sensor of the room is on), 'empty' (all report off) or 'unknown' (none, or one offline)."""
    sts = [_state(home, e) for e in presence_sensors(home, area_id)]
    if not sts:
        return "unknown"
    if "on" in sts:
        return "occupied"
    if any(x in NOT_STATES for x in sts):
        return "unknown"
    return "empty"


def dark_threshold(hass) -> float:
    """The sun elevation below which it is dark: the helper's value, else SUN_ELEVATION."""
    st = hass.states.get(DARK_HELPER)
    try:
        return float(st.state)
    except (AttributeError, TypeError, ValueError):
        return float(SUN_ELEVATION)


def seed_value(data):
    """The sun_elevation you had changed in the lights automations (the most common one that is not the default), else None."""
    seen = []
    for a in data or []:
        if not isinstance(a, dict) or not (str(a.get("id")).startswith(ID_PREFIX) or a.get("id") == STAY_ID):
            continue
        tv = a.get("trigger_variables")
        try:
            value = float((tv or {}).get("sun_elevation"))
        except (AttributeError, TypeError, ValueError):
            continue
        if value != SUN_ELEVATION and DARK_HELPER_DATA["min"] <= value <= DARK_HELPER_DATA["max"]:
            seen.append(value)
    return max(seen, key=seen.count) if seen else None


async def _dark_helper(hass, mem) -> None:
    """Make the dark threshold helper when it is missing (yours is never changed). Once: a sun_elevation you had changed in an
    automation goes into the helper while that still has the default."""
    from . import kit_automations as ka
    fresh = hass.states.get(DARK_HELPER) is None
    if not await ka.ensure_helper(hass, "input_number", DARK_HELPER.split(".", 1)[1], DARK_HELPER_DATA):
        return
    if not fresh and mem.get("dark_seeded"):
        return
    try:
        # a new helper shows its minimum until a value is set
        value = float(SUN_ELEVATION) if fresh else float(hass.states.get(DARK_HELPER).state)
        if value == SUN_ELEVATION:
            old = None
            if not mem.get("dark_seeded"):
                old = seed_value(await hass.async_add_executor_job(ka.read_file, ka.path(hass)))
            if old is not None:
                value = old
            if fresh or old is not None:
                from .heating_rooms import _set_once   # the one inventoried "set a new helper once" (it swallows errors)
                await _set_once(hass, DARK_HELPER, value)
                if dark_threshold(hass) != value:
                    return   # not set: the next run tries again
    except Exception as exc:  # noqa: BLE001 - tried again at the next run
        _LOGGER.debug("JARVIS lights controller: %s not set: %s", DARK_HELPER, exc)
        return
    mem["dark_seeded"] = True
    await _save(hass)


def is_dark(home: dict, area_id, sun_elevation=SUN_ELEVATION, lux_below=LUX_BELOW) -> bool:
    """The same rule as the automation's: the sun below sun_elevation (no sun entity: dark), or an illuminance sensor of the
    area under lux_below, or an "illumination" sensor of the area that says Dark."""
    if label_matches(home, ((home.get("areas") or {}).get(area_id) or {}).get("labels"), DARK_LABEL):   # step 450
        return True
    sun = (home.get("states") or {}).get("sun.sun")
    try:
        elev = float((sun or {}).get("attributes", {}).get("elevation"))
    except (TypeError, ValueError):
        elev = -90.0
    if elev < float(sun_elevation):
        return True
    for eid in area_entities(home, area_id):
        if not eid.startswith("sensor."):
            continue
        state, attrs = _state(home, eid), _attrs(home, eid)
        if attrs.get("device_class") == "illuminance":
            try:
                if float(state) < float(lux_below):
                    return True
            except (TypeError, ValueError):
                pass
        if "illumination" in eid and str(state).lower() == "dark":
            return True
    return False


def is_night(home: dict, area_id) -> bool:
    """An input_boolean of the area with the label "Night mode" is on (the time window lives in each room's automation)."""
    ents = home.get("entities") or {}
    return any(eid.startswith("input_boolean.") and _state(home, eid) == "on"
               and label_matches(home, ents[eid].get("labels"), NIGHT_LABEL) for eid in area_entities(home, area_id))


# ---- light memory (pure)
def snapshot(attrs: dict) -> dict:
    """What a lamp that is on looks like, for restore()."""
    out = {}
    for k in SAVED_ATTRS:
        v = attrs.get(k)
        if v is not None:
            out[k] = list(v) if isinstance(v, (tuple, list)) else v
    return out


_MODE_ATTR = {"hs": "hs_color", "color_temp": "color_temp_kelvin", "xy": "xy_color", "rgb": "rgb_color",
              "rgbw": "rgbw_color", "rgbww": "rgbww_color"}


def turn_on_data(saved: dict) -> dict:
    """light.turn_on data that brings a saved lamp back: its brightness and its colour in its own colour mode (white mode as
    white). The effect goes in a second call (effect_data)."""
    mode = saved.get("color_mode")
    data = {}
    if mode == "white":
        data["white"] = saved.get("brightness") or 255
        return data
    if saved.get("brightness") is not None and mode not in ("onoff",):
        data["brightness"] = saved["brightness"]
    key = _MODE_ATTR.get(mode)
    if key and saved.get(key) is not None:
        data[key] = saved[key]
    return data


def effect_data(saved: dict):
    eff = saved.get("effect")
    if eff in (None, "", "none", "None", "off", "Off"):
        return None
    return {"effect": eff}


def is_hand_change(old, new, user_id, parent_id, now, started, last_auto=0.0, sibling=0.0) -> bool:
    """Was this on/off change made by a person? See the module text."""
    if old in NOT_STATES or new in NOT_STATES or old == new:
        return False
    if started is None or now - started < START_GRACE:
        return False
    if user_id:
        return True
    if parent_id:
        return False
    if last_auto and now - last_auto < ECHO_S:
        return False
    if sibling and abs(now - sibling) <= RECONNECT_S:
        return False
    return True


def memory_valid(entry, now, keep_hours=KEEP_HOURS) -> bool:
    return bool(entry) and bool(entry.get("lamps")) and now - float(entry.get("ts") or 0) <= float(keep_hours) * 3600


# ---- step 201: the day look comes back after the night (pure)
DAY_KEY = "jh_presence_day_look"   # the option (off by default)
DAY_KEEP_HOURS = 20                # a day look older than this is dropped
DAY_FALLBACK_HOURS = 6             # a room without a night-mode helper: the night is over this long after the day look was saved


def night_over(helpers, saved_ts, now, fallback_hours=DAY_FALLBACK_HOURS) -> bool:
    """helpers: [(state, last_changed_ts)] of the room's night-mode helpers. The night is over when every one is off and the latest
    change came after the day look was saved; a room without such a helper: fallback_hours after saving."""
    if not helpers:
        return now - float(saved_ts or 0) >= float(fallback_hours) * 3600
    return all(st == "off" for st, _ in helpers) and max(float(t or 0) for _, t in helpers) > float(saved_ts or 0)


def day_entry(lamps_on, memory=None, now=0.0) -> dict:
    """The day look saved before the night: the lamps on now; with every lamp off the room's light memory (if any); else empty."""
    if lamps_on:
        look = [dict(x) for x in lamps_on]
    elif memory and memory.get("lamps"):
        look = [dict(x) for x in memory.get("lamps") or []]
    else:
        look = []
    return {"ts": float(now), "lamps": look, "handed": 0.0}


def extras_off(saved_lamps, on_now) -> list:
    """After a day look is restored: lamps of the room that are on but not part of the day look (the night light's) go off."""
    keep = {str(x.get("entity_id")) for x in saved_lamps or []}
    return sorted(e for e in on_now if e not in keep)


# ---- the automation (one per room)
_T_ENTS = "{%- set ents = area_entities(area) -%}"
_T_OCC = ("{%- set camd = " + CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(camera_label | default('Camera')) -%}"   # step 603: as the heating controller (ONVIF cameras too)
          "{%- set occ = namespace(l=[]) -%}"
          "{%- for s in states.binary_sensor if s.entity_id in ents and s.attributes.device_class in presence_classes -%}"
          "{%- set dv = device_id(s.entity_id) -%}"
          "{%- if not dv or dv not in camd -%}{%- set occ.l = occ.l + [s] -%}{%- endif -%}"
          "{%- endfor -%}"
          # step 340: a sensor "on" for more than stuck_minutes with no other activity in the room (another sensor on / changed in that
          # time, a door or window changed, a lamp or switch changed by hand) is stuck: the room counts as empty
          "{%- set actx = (states.automation | map(attribute='context.id') | list) + (states.script | map(attribute='context.id') | list) -%}"
          "{%- set nowts = as_timestamp(now()) -%}"
          # step 430: who is where (Where is each person's helper, when it is on): a long-"on" sensor is stuck only when no resident is
          # placed in this room and one is placed in another room whose presence sensor is on (or nobody is home); without the helper
          # the step 340 rule applies as it was. Someone sitting still (TV, desk) keeps the lamps.
          # step 632: people_helper is a user variable (kept by upgrade): a household's own helper of the same format; a helper that is missing,
          # unknown / unavailable, not JSON, not an object or holds a non-text value counts as no helper at all
          "{%- set ph = people_helper if people_helper is defined else 'input_text.jarvis_people_in_rooms' -%}"
          "{%- set ph_ok = ph is string and '.' in ph -%}"
          "{%- set prm0 = states(ph) | from_json(default=none) if ph_ok else none -%}"
          "{%- set prm_ok = prm0 is mapping and (prm0.values() | reject('string') | list | count == 0) and states(ph) not in ['unknown', 'unavailable'] -%}{%- set prm = prm0 if prm_ok else {} -%}"
          "{%- set nrl = label_entities(not_resident_label | default('Not resident')) -%}"
          "{%- set nrp = nrl | select('match', 'person[.]') | map('replace', 'person.', '') | list -%}"
          "{%- set pn = namespace(here=false, els=false) -%}"
          "{%- for k, v in prm.items() if v is string and k != '_someone' and k not in nrp -%}{%- set rl = v.split(',') | map('trim') | list -%}"
          "{%- if area in rl %}{% set pn.here = true %}{% else %}{%- for b in rl -%}"
          "{%- set bs = area_entities(b) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'occupancy') | list + area_entities(b) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'presence') | list -%}"
          "{%- if bs | count == 0 or bs | select('is_state', 'on') | list | count > 0 %}{% set pn.els = true %}{% endif -%}{%- endfor -%}{% endif -%}"
          "{%- endfor -%}"
          "{%- set someone_home = states.person | rejectattr('entity_id', 'in', nrl) | selectattr('state', 'eq', 'home') | list | count > 0 -%}"
          # step 450: "in another occupied room" counts only once the helper is unchanged for elsewhere_seconds (a flickering sensor
          # elsewhere that pulls the person back and forth is no evidence)
          "{%- set pst = states[ph] if ph_ok else none -%}"
          "{%- set pn_els = pn.els and pst is not none and nowts - as_timestamp(pst.last_changed) >= (elsewhere_seconds | default(180) | float(180)) -%}"
          "{%- set pn_stuckok = (not pn.here and (pn_els or not someone_home)) if prm_ok else true -%}"
          "{%- set sk = namespace(l=[]) -%}"
          "{%- for p in occ.l if p.state == 'on' and nowts - as_timestamp(p.last_changed) > (stuck_minutes | float(30)) * 60 -%}"
          "{%- set ac = namespace(v=false) -%}"
          "{%- for o in ents if o != p.entity_id and states[o] is not none and states[o].state not in ['unavailable', 'unknown'] -%}"
          "{%- set od = o.split('.')[0] -%}{%- set oc = states[o].attributes.device_class -%}{%- set ol = nowts - as_timestamp(states[o].last_changed) -%}"
          "{%- if od == 'binary_sensor' and oc in ['occupancy', 'presence', 'motion'] -%}{%- if ol <= (stuck_minutes | float(30)) * 60 and (device_id(o) is none or device_id(o) not in camd) %}{% set ac.v = true %}{% endif -%}"
          "{%- elif od == 'binary_sensor' and oc in ['door', 'window', 'opening', 'garage_door'] -%}{%- if ol <= (stuck_minutes | float(30)) * 60 %}{% set ac.v = true %}{% endif -%}"
          "{%- elif od in ['light', 'switch'] -%}{%- if ol <= (stuck_minutes | float(30)) * 60 and states[o].context.parent_id is none and states[o].context.id not in actx %}{% set ac.v = true %}{% endif -%}"
          "{%- endif -%}"
          "{%- endfor -%}"
          # step 450: a radar (label on the entity or its device, or the device model) is only stuck after radar_stuck_minutes
          "{%- set rdv = device_id(p.entity_id) -%}{%- set rlb = radar_label | default('Presence radar') -%}"
          "{%- set isr = p.entity_id in label_entities(rlb) or (rdv is not none and (rdv in label_devices(rlb) or (device_attr(rdv, 'model') or '') | lower | regex_findall(radar_models | default('radar')) | count > 0)) -%}"
          "{%- if not ac.v and pn_stuckok and (not isr or nowts - as_timestamp(p.last_changed) > (radar_stuck_minutes | default(180) | float(180)) * 60) %}{% set sk.l = sk.l + [p.entity_id] %}{% endif -%}"
          "{%- endfor -%}"
          "{%- set occupied = occ.l | selectattr('state', 'eq', 'on') | rejectattr('entity_id', 'in', sk.l) | list | count > 0 -%}"
          # step 340: somebody walked in just now = a presence sensor that turned on within arrive_seconds (not one that has been on for
          # a long time and is counted again because something else changed)
          "{%- set fresh = occ.l | selectattr('state', 'eq', 'on') | rejectattr('entity_id', 'in', sk.l) | selectattr('last_changed', 'gt', now() - timedelta(seconds=arrive_seconds | float(60))) | list | count > 0 -%}")
# step 450: a lamp labelled "Presence from <Room>" follows that room: it is left out of its own room and added to that one
_T_LAMPS = ("{%- set skip = label_entities(lamp_skip_label) + (label_entities(lamp_skip_label_2) if lamp_skip_label_2 | default('') else []) -%}"
            "{%- set lk = namespace(away=[], here=[]) -%}"
            "{%- for l in labels() -%}{%- set ln = (label_name(l) or '') | lower -%}{%- if ln.startswith('presence from ') -%}{%- set la = area_id(ln[14:]) -%}"
            "{%- if la -%}{%- for le in label_entities(l) | select('match', 'light[.]') -%}{%- set lk.away = lk.away + [le] -%}"
            "{%- if la == area %}{% set lk.here = lk.here + [le] %}{% endif -%}{%- endfor -%}{%- endif -%}{%- endif -%}{%- endfor -%}"
            "{%- set lents = (ents | reject('in', lk.away) | list) + lk.here -%}"
            "{%- set lamps = states.light | selectattr('entity_id', 'in', lents) | rejectattr('entity_id', 'in', skip)"
            " | rejectattr('state', 'in', ['unavailable', 'unknown']) | list -%}"
            "{%- set stay = label_entities(stay_label | default('Stays on when dark')) -%}"   # step 556
            "{%- set anyon = lamps | rejectattr('entity_id', 'in', stay) | selectattr('state', 'eq', 'on') | list | count > 0 -%}")
_T_NIGHT = ("{%- set nm = namespace(v=false) -%}"
            "{%- for s in states.input_boolean if s.state == 'on' and s.entity_id in ents and s.entity_id in label_entities(night_label) -%}"
            "{%- set nm.v = true -%}{%- endfor -%}"
            "{%- if night_from and night_to -%}{%- set t = now().strftime('%H:%M') -%}"
            "{%- if (night_from <= night_to and night_from <= t and t < night_to) or (night_from > night_to and (t >= night_from or t < night_to)) -%}"
            "{%- set nm.v = true -%}{%- endif -%}{%- endif -%}"
            "{%- set night = nm.v -%}")
_T_OWN = "{%- set own = area in label_areas(own_label) -%}"
# the helper's value now; the automation's own sun_elevation (and then 3) only while the helper is missing or not a number
_T_ELEV = "(states('" + DARK_HELPER + "') | float(sun_elevation | default(3) | float(3)))"
# step 450: an area labelled "Always dark room" is always dark
_T_DARK = ("{%- set dk = namespace(v=(state_attr('sun.sun', 'elevation') | float(-90)) < " + _T_ELEV + " or area in label_areas(dark_label | default('Always dark room'))) -%}"
           "{%- for s in states.sensor if s.entity_id in ents -%}"
           "{%- if s.attributes.device_class == 'illuminance' and is_number(s.state) and s.state | float(0) < (lux_below | float(30)) -%}{%- set dk.v = true -%}{%- endif -%}"
           "{%- if 'illumination' in s.entity_id and (s.state | lower) == 'dark' -%}{%- set dk.v = true -%}{%- endif -%}"
           "{%- endfor -%}"
           "{%- set dark = dk.v -%}")
# step 420: a lamp that was on before the room emptied also goes off when a connection blip reset its last_changed (a cloud lamp
# that reconnects every few minutes never looked "on for off_minutes"): once the room is empty for twice off_minutes, a lamp with the
# label "Reconnecting lamp" that is on and was not switched by a login (app / dashboard / voice) counts; other lamps keep the room's delay
# step 450: an area label "Lights off after N min" (label id or name) sets that room's off delay; else off_minutes
_T_OFFM = ("{%- set om = namespace(v=off_minutes | float(5)) -%}"
           "{%- for l in labels(area) -%}{%- set mm = (l ~ ' ' ~ (label_name(l) or '')) | lower | regex_findall('" + OFF_AFTER_RE + "') -%}"
           "{%- if mm %}{% set om.v = mm[0] | float(5) %}{% endif -%}{%- endfor -%}{%- set off_m = om.v -%}")
_T_LONG = ("{%- set lo = namespace(l=[]) -%}"
           "{%- set sdark = (state_attr('sun.sun', 'elevation') | float(90)) < " + _T_ELEV + " -%}"   # step 556
           "{%- for l in lamps if l.state == 'on' and (l.last_changed < now() - timedelta(minutes=off_m)"
           " or (as_timestamp(now()) - last >= 2 * off_m * 60 and l.context.user_id is none and l.entity_id in label_entities('Reconnecting lamp'))) -%}"   # 2026-11-25: only a lamp with the label 'Reconnecting lamp' (its connection drops and returns, so it looks just switched on) is put off this early; any other lamp switched on outside Home Assistant keeps its room's delay
           "{%- set lo.l = lo.l + [l] -%}{%- endfor -%}{%- set long_on = lo.l -%}")
# step 430: only the sensors that report count; a room whose sensors are ALL offline is never "empty" (maybe someone is there)
# step 503 (the owner, 2026-11-26: "no presence lights when away"): when every resident is away AND an entry door (label
# ENTRY_LABEL on the entity, or on its area: its door sensors) moved shortly before that (within LEFT_WINDOW_S of the last phone
# leaving) and has not moved since, the residents really left: a presence sensor that turns on now is a ghost and switches nothing
# on. Once an entry door moves again (someone may have come in) or a resident is home, presence counts as before. A phone that
# drops out without an entry door moving (a tracker glitch while someone is home), no residents, or no entry door found: as before.
_T_HOME = ("{%- set hrs = states.person | rejectattr('entity_id', 'in', label_entities(not_resident_label | default('Not resident'))) | list -%}"
           "{%- set hleft = (hrs | map(attribute='last_changed') | map('as_timestamp') | max) if hrs and (hrs | selectattr('state', 'eq', 'home') | list | count) == 0 else none -%}"
           "{%- set hed = namespace(l=[]) -%}"
           "{%- for e in (label_entities(entry_label | default('Entry door')) | select('match', 'binary_sensor[.]') | list)"
           " + (label_areas(entry_label | default('Entry door')) | map('area_entities') | sum(start=[]) | select('match', 'binary_sensor[.]')"
           " | select('is_state_attr', 'device_class', 'door') | list) if states[e] is not none and states[e].state not in ['unavailable', 'unknown'] -%}"
           "{%- set hed.l = hed.l + [as_timestamp(states[e].last_changed)] -%}{%- endfor -%}"
           "{%- set hreally = hleft is not none and hed.l | count > 0 and (hed.l | select('ge', hleft - (left_window | default(1800) | float(1800))) | select('le', hleft + 120) | list | count > 0)"
           " and (hed.l | select('gt', hleft + 120) | list | count == 0) -%}"
           "{%- set home_ok = not hreally -%}")
_T_EMPTY = ("{%- set occa = occ.l | rejectattr('state', 'in', ['unavailable', 'unknown']) | list -%}"
            "{%- set last = (occa | map(attribute='last_changed') | map('as_timestamp') | max) if occa else 0 -%}") + _T_OFFM + _T_LONG

ARRIVE_OK = ("{{ not own and not night and occupied and home_ok and lamps | count > 0 and not anyon"
             " and (trigger is not defined or trigger.id != 'arrive' or fresh) }}")   # step 340: 'arrive' = someone walked in just now
EMPTY_OK = ("{{ not own and not night and occa | count > 0 and not occupied"
            " and as_timestamp(now()) - last >= off_m * 60 and long_on | count > 0 }}")

TPL_ARRIVE_TRIGGER = _T_ENTS + _T_OCC + _T_HOME + "{{ occupied and home_ok }}"
TPL_DARK_TRIGGER = _T_ENTS + _T_DARK + "{{ dark }}"
TPL_ARRIVE = _T_ENTS + _T_OCC + _T_HOME + _T_LAMPS + _T_NIGHT + _T_OWN + ARRIVE_OK
TPL_EMPTY = _T_ENTS + _T_OCC + _T_LAMPS + _T_NIGHT + _T_OWN + _T_EMPTY + EMPTY_OK
TPL_DARK = _T_ENTS + _T_DARK + "{{ dark }}"
TPL_LAMPS = _T_ENTS + _T_LAMPS + "{{ lamps | map(attribute='entity_id') | list }}"
TPL_SCENE_LAMPS = (_T_ENTS + _T_LAMPS + "{{ lamps | selectattr('attributes.effect_list', 'defined') | selectattr('attributes.effect_list', 'contains', "
                   "scene_effect | default('Scene')) | map(attribute='entity_id') | list }}")   # step 602
TPL_LONG_ON = _T_ENTS + _T_OCC + _T_LAMPS + _T_EMPTY + "{{ long_on | map(attribute='entity_id') | list }}"
TPL_GATE = ("{%- if trigger.id == 'start' -%}" + _T_OWN + "{{ not own }}"
            "{%- elif trigger.id in ['arrive', 'dark'] -%}" + _T_ENTS + _T_OCC + _T_HOME + _T_LAMPS + _T_NIGHT + _T_OWN + ARRIVE_OK +
            "{%- else -%}" + _T_ENTS + _T_OCC + _T_LAMPS + _T_NIGHT + _T_OWN + _T_EMPTY + EMPTY_OK + "{%- endif -%}")


def automation_config(area_id, area_name, off_minutes=DEFAULT_OFF, pause_minutes=DEFAULT_PAUSE) -> dict:
    """The automation for one room, as Home Assistant's editor stores it."""
    name = str(area_name or area_id)
    return {
        "id": automation_id(area_id),
        "alias": ALIAS_PREFIX + name,
        "description": (
            "Made by JARVIS (Settings > Optional pages > Presence lighting, step 601) for %s; yours to edit. Someone comes in and every lamp "
            "is off: the room comes back exactly as it was left (JARVIS's light memory), otherwise the lamps go on when it is dark "
            "(sun below the helper 'Lights: dark below sun elevation', or a room light sensor under lux_below lx or saying Dark). A lamp switched by hand "
            "holds the room until it has been empty for off_minutes (step 601). Empty for off_minutes: the lamps that were on that "
            "long are remembered and switched off (also lamps with the label 'Stays on when dark'). "
            "Nothing happens in night mode (an input_boolean in this room with the label '%s' is on, or between night_from and "
            "night_to, HH:MM) or when the room has the label '%s'. Lamps with the label '%s' (or '%s') are left alone. Step 602: a "
            "room with the area label '%s' gets every lamp on in the effect scene_effect when someone comes in, and no memory. After a restart the room "
            "is checked again one minute later. The settings are the variables below. Step 450: a room with the area label '%s' "
            "is always dark; an area label 'Lights off after N min' sets this room's off delay instead of off_minutes; a lamp "
            "with the label 'Presence from <Room>' follows that room instead of its own; a radar presence sensor (label '%s', or a "
            "device model in radar_models) is only called stuck after radar_stuck_minutes. Step 556: the memory of an emptied room is "
            "only brought back for room_keep_hours (1); a lamp with the label '%s' stays on in the empty room while the sun is "
            "down and does not count as a lamp that is already on."
            % (name, NIGHT_LABEL, OWN_LABEL, SKIP_LABEL, SKIP_LABEL_2, SCENE_LABEL, DARK_LABEL, RADAR_LABEL, STAY_LABEL)),
        "mode": "queued",
        "max": 10,
        "max_exceeded": "silent",
        "trigger_variables": {
            "area": str(area_id),
            "off_minutes": int(off_minutes),
            "pause_minutes": int(pause_minutes),
            "hand_until_empty": True,                     # step 601: a hand change holds until the room was empty off_minutes
            "keep_hours": KEEP_HOURS,
            "room_keep_hours": ROOM_KEEP_HOURS,          # step 556
            "stay_label": STAY_LABEL,
            "sun_elevation": SUN_ELEVATION,
            "lux_below": LUX_BELOW,
            "stuck_minutes": STUCK_MINUTES,
            "arrive_seconds": ARRIVE_SECONDS,
            "night_from": "",
            "night_to": "",
            "presence_classes": list(PRESENCE_CLASSES),
            "lamp_skip_label": SKIP_LABEL,
            "lamp_skip_label_2": SKIP_LABEL_2,            # step 602
            "scene_label": SCENE_LABEL,                   # step 602
            "scene_effect": SCENE_EFFECT,
            "kit_rev": REV,
            "own_label": OWN_LABEL,
            "night_label": NIGHT_LABEL,
            "people_helper": "input_text.jarvis_people_in_rooms",   # step 430: Where is each person (when it is on)
            "not_resident_label": "Not resident",
            "dark_label": DARK_LABEL,                     # step 450
            "radar_label": RADAR_LABEL,
            "radar_models": RADAR_MODELS,
            "radar_stuck_minutes": RADAR_STUCK_MINUTES,
            "elsewhere_seconds": ELSEWHERE_SECONDS,
            "entry_label": ENTRY_LABEL,                   # step 503
            "left_window": LEFT_WINDOW_S,
        },
        "triggers": [
            {"alias": "Someone is in the room (a presence, occupancy or motion sensor of the room, not a camera's)",
             "trigger": "template", "id": "arrive", "value_template": TPL_ARRIVE_TRIGGER},
            {"alias": "It becomes dark (sun or the room's light sensor)", "trigger": "template", "id": "dark",
             "value_template": TPL_DARK_TRIGGER},
            {"alias": "Every minute: is the room empty long enough?", "trigger": "time_pattern", "minutes": "/1", "id": "tick"},
            {"alias": "Home Assistant started", "trigger": "homeassistant", "event": "start", "id": "start"},
            {"alias": "Automations reloaded", "trigger": "event", "event_type": "automation_reloaded", "id": "start"},
        ],
        "conditions": [
            {"alias": "Something to do: someone here with every lamp off, or the room empty long enough with lamps on "
                      "(never in night mode or in a room with its own presence automation)",
             "condition": "template", "value_template": TPL_GATE},
        ],
        "actions": [
            {"alias": "After a start or reload: wait one minute for the sensors, then check again",
             "if": [{"condition": "trigger", "id": "start"}], "then": [{"delay": {"minutes": 1}}]},
            {"choose": [
                {"alias": "Someone is here and every lamp is off",
                 "conditions": [{"condition": "trigger", "id": ["arrive", "dark", "start"]},
                                {"condition": "template", "value_template": TPL_ARRIVE}],
                 "sequence": [
                     {"alias": "Step 602: a room with the area label 'Always Scene': every lamp on, then the effect (no memory)",
                      "if": [{"condition": "template", "value_template": "{{ area in label_areas(scene_label | default('Always Scene')) }}"},
                             {"condition": "template", "value_template": TPL_DARK}],
                      "then": [{"action": "light.turn_on", "target": {"entity_id": TPL_LAMPS}},
                               {"delay": {"seconds": EFFECT_DELAY}},
                               {"action": "light.turn_on", "continue_on_error": True,
                                "target": {"entity_id": TPL_SCENE_LAMPS}, "data": {"effect": "{{ scene_effect | default('Scene') }}"}},
                               {"stop": "Always Scene"}]},
                     {"alias": "Bring the room back as it was left (JARVIS's light memory), if it has one",
                      "action": "jarvis.light_memory_restore", "continue_on_error": True,
                      "data": {"area_id": "{{ area }}", "pause_minutes": "{{ pause_minutes }}", "keep_hours": "{{ keep_hours }}",
                               "room_keep_hours": "{{ room_keep_hours | default(1) }}",
                               "hand_until_empty": "{{ hand_until_empty | default(false) }}",
                               "dark_only": True, "sun_elevation": "{{ " + _T_ELEV + " }}", "lux_below": "{{ lux_below }}"},   # step 604
                      "response_variable": "memory"},
                     {"alias": "No memory: the lamps go on when it is dark and no lamp was switched by hand lately",
                      "if": [{"condition": "template",
                              "value_template": "{{ memory is not defined or (not memory.restored and not memory.paused) }}"},
                             {"condition": "template", "value_template": TPL_DARK}],
                      "then": [{"action": "light.turn_on", "target": {"entity_id": TPL_LAMPS}}]},
                 ]},
                {"alias": "Nobody here for off_minutes and lamps are on",
                 "conditions": [{"condition": "trigger", "id": ["tick", "start"]},
                                {"condition": "template", "value_template": TPL_EMPTY}],
                 "sequence": [
                     {"alias": "Remember the lamps (on, brightness, colour, effect); never in a room labelled 'Always Scene'",
                      "if": [{"condition": "template", "value_template": "{{ area not in label_areas(scene_label | default('Always Scene')) }}"}],
                      "then": [{"action": "jarvis.light_memory_save",
                                "continue_on_error": True, "data": {"area_id": "{{ area }}", "entity_id": TPL_LONG_ON}}]},
                     {"alias": "Switch them off", "action": "light.turn_off", "target": {"entity_id": TPL_LONG_ON}},
                 ]},
            ]},
        ],
    }


# ---- Home Assistant side
# step 602: only the labelled lamps of a room where someone is (a room without presence sensors counts as someone there), never
# in a night room or a room with its own presence automation: an empty room wins (the room's lights controller switches them off)
_T_STAY = ("{%- set sq = namespace(l=[]) -%}"
           "{%- for l in label_entities(stay_label | default('Stays on when dark')) | select('match', 'light[.]') | select('is_state', 'off') -%}"
           "{%- set la = area_id(l) -%}"
           "{%- if la -%}"
           "{%- set occ = area_entities(la) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'occupancy') | list"
           " + area_entities(la) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'presence') | list"
           " + area_entities(la) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'motion') | list -%}"
           "{%- set occ = occ | reject('in', (" + CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(camera_label | default('Camera'))) | map('device_entities') | sum(start=[])) | list -%}"
           "{%- set nt = area_entities(la) | select('match', 'input_boolean[.]') | select('in', label_entities(night_label | default('Night mode'))) | select('is_state', 'on') | list | count > 0 -%}"
           "{%- set ow = la in label_areas(own_label | default('Own presence automation')) -%}"
           "{%- if not nt and not ow and (occ | count == 0 or occ | select('is_state', 'on') | list | count > 0) %}{% set sq.l = sq.l + [l] %}{% endif -%}"
           "{%- else %}{% set sq.l = sq.l + [l] %}{% endif -%}"
           "{%- endfor -%}{%- set stay = sq.l -%}")
_T_STAY_HOME = ("{%- set hrs = states.person | rejectattr('entity_id', 'in', label_entities(not_resident_label | default('Not resident'))) | list -%}"
                "{%- set someone = hrs | count == 0 or hrs | selectattr('state', 'eq', 'home') | list | count > 0 -%}")
_T_STAY_DARK = "{%- set sdark = (state_attr('sun.sun', 'elevation') | float(90)) < " + _T_ELEV + " -%}"
TPL_STAY_HOME = _T_STAY_HOME + "{{ someone }}"
TPL_STAY_DARK = _T_STAY_DARK + "{{ sdark }}"
TPL_STAY_OK = _T_STAY + _T_STAY_HOME + _T_STAY_DARK + "{{ sdark and someone and stay | count > 0 }}"
TPL_STAY_LAMPS = _T_STAY + "{{ stay }}"


def stay_config() -> dict:
    """Step 556: the automation for the lamps labelled STAY_LABEL, as Home Assistant's editor stores it."""
    return {
        "id": STAY_ID,
        "alias": "Lamps that stay on when dark",
        "description": (
            "Made by JARVIS (Presence lighting); yours to edit. Lamps with the label '%s' go on when it gets dark (the sun below "
            "the helper 'Lights: dark below sun elevation') while someone is home, and when someone comes home or Home Assistant starts in the dark, but "
            "only in a room where someone is (or a room without presence sensors), never in a night room (step 602). An empty "
            "room wins: its lights controller switches them off after the room's off delay. Switched off by hand: off until the next dusk or homecoming. Give the label to "
            "any lamp in Settings > Entities > the lamp > Labels. People with the label 'Not resident' do not count as someone "
            "home." % STAY_LABEL),
        "mode": "single",
        "max_exceeded": "silent",
        "trigger_variables": {"stay_label": STAY_LABEL, "sun_elevation": SUN_ELEVATION, "not_resident_label": "Not resident",
                              "night_label": NIGHT_LABEL, "own_label": OWN_LABEL, "kit_rev": REV},
        "triggers": [
            {"alias": "It gets dark", "trigger": "template", "value_template": TPL_STAY_DARK},
            {"alias": "Someone comes home", "trigger": "template", "value_template": TPL_STAY_HOME},
            {"alias": "Home Assistant started", "trigger": "homeassistant", "event": "start"},
        ],
        "conditions": [
            {"alias": "It is dark, someone is home and a labelled lamp is off", "condition": "template", "value_template": TPL_STAY_OK},
        ],
        "actions": [
            {"alias": "Switch them on", "action": "light.turn_on", "target": {"entity_id": TPL_STAY_LAMPS}},
        ],
    }


def _st(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def _opt(hass, key, default=None):
    from .optional_pages import _opt as opt
    return opt(hass, key, default)


def enabled(hass) -> bool:
    return _opt(hass, KEY, False) is True


def off_minutes(hass) -> int:
    try:
        return clean_minutes(_opt(hass, OFF_KEY, DEFAULT_OFF))
    except ValueError:
        return DEFAULT_OFF


def panel_config(hass) -> dict:
    return {OFF_KEY: off_minutes(hass), "jh_presence_status": dict(_st(hass).get("status") or {}),
            DAY_KEY: _opt(hass, DAY_KEY, False) is True}   # step 201


def _store(hass):
    st = _st(hass)
    if st.get("store") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
    return st["store"]


async def _mem(hass) -> dict:
    st = _st(hass)
    if st.get("mem") is None:
        try:
            st["mem"] = dict(await _store(hass).async_load() or {})
        except Exception:  # noqa: BLE001
            st["mem"] = {}
        for k in ("memory", "hand", "created", "day"):   # step 201: + day looks
            st["mem"].setdefault(k, {})
        st["mem"].setdefault("disabled", [])
    return st["mem"]


async def _save(hass) -> None:
    mem = await _mem(hass)
    try:
        await _store(hass).async_save(mem)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS presence lighting: memory not saved: %s", exc)


def _lock(hass):
    st = _st(hass)
    if st.get("lock") is None:
        st["lock"] = asyncio.Lock()
    return st["lock"]


def _cat(entry):
    cat = getattr(entry, "entity_category", None)
    return str(getattr(cat, "value", cat) or "")


def read_home(hass) -> dict:
    """The live picture: areas (name, labels), entities (effective area, device, labels, category), labels, states."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    areas = {}
    for a in list(ar.async_get(hass).async_list_areas()):
        aid = getattr(a, "id", None) or getattr(a, "area_id", None)
        if aid:
            areas[aid] = {"name": getattr(a, "name", aid), "labels": set(getattr(a, "labels", None) or ())}
    labels = {}
    try:
        from homeassistant.helpers import label_registry as lr
        labels = {lab.label_id: lab.name for lab in list(lr.async_get(hass).async_list_labels())}
    except Exception:  # noqa: BLE001
        pass
    devs = dr.async_get(hass)
    ents = {}
    for e in list(er.async_get(hass).entities.values()):
        if getattr(e, "disabled_by", None):
            continue
        dev = devs.async_get(e.device_id) if getattr(e, "device_id", None) else None
        ents[e.entity_id] = {"device_id": getattr(e, "device_id", None),
                             "area_id": getattr(e, "area_id", None) or (getattr(dev, "area_id", None) if dev else None),
                             "labels": set(getattr(e, "labels", None) or ()), "category": _cat(e),
                             "platform": getattr(e, "platform", None)}
    states = {}
    for s in hass.states.async_all():
        if s.entity_id in ents or s.entity_id == "sun.sun":
            states[s.entity_id] = {"state": s.state, "attributes": dict(s.attributes)}
    cam_devs, lab_devs = set(), set()   # step 621: camera devices from the registry, disabled camera entities included
    try:
        from .kit_automations import camera_device_ids, CAMERA_LABEL
        cam_devs = set(camera_device_ids(hass))
        cam_label = next((i for i, n in labels.items() if str(n).strip().casefold() == CAMERA_LABEL.casefold()), None)
        from .integration_sync import jh_devices
        lab_devs = {d.id for d in jh_devices(devs) if cam_label and cam_label in (getattr(d, "labels", None) or ())}
    except Exception:  # noqa: BLE001
        pass
    return {"areas": areas, "entities": ents, "labels": labels, "states": states, "camera_devices": cam_devs, "camera_label_devices": lab_devs}


async def async_sync(hass) -> dict:
    """One run: on = make the automations of rooms that have none yet; off = JARVIS's automations are switched off."""
    if getattr(hass, "is_running", True) is False:
        return {"state": "waiting"}
    async with _lock(hass):
        status = await _sync(hass)
    _st(hass)["status"] = status
    return status


async def retire(hass, mem: dict) -> list:
    """Step 601, once: the step 188 room automations (id jarvis_presence_lights_<area>) are switched off and taken out of the
    option's lists, so the lights controller's automations (jarvis_lights_<area>) replace them. They stay in automations.yaml as
    they are (switch one on again in Settings > Automations to undo). Returns the entities switched off."""
    from . import kit_automations as ka
    if mem.get(RETIRED_KEY) is not None:
        return []
    have = await ka.existing_ids(hass)
    old = sorted(i for i in have if str(i).startswith(OLD_PREFIX))
    missing = [i for i in old if ka.entity_id_for(hass, i) is None]
    if missing:
        st = _st(hass)
        first = st.setdefault("retire_wait", time.time())
        if time.time() - first < RETIRE_WAIT_S:
            return []   # not loaded yet (Home Assistant still starting): the next run tries again
        # step 602: still not loaded after RETIRE_WAIT_S (a broken or hand-removed automation): go on, and say so
        _LOGGER.warning("JARVIS lights controller: %s not loaded (no automation entity) after %d s; the lights controller goes on "
                        "without switching them off - check them in Settings > Automations", ", ".join(missing), RETIRE_WAIT_S)
    done = await ka.set_on(hass, [i for i in old if i not in missing], False)
    mem["created"] = {a: i for a, i in (mem.get("created") or {}).items() if not str(i).startswith(OLD_PREFIX)}
    mem["disabled"] = [i for i in mem.get("disabled") or [] if not str(i).startswith(OLD_PREFIX)]
    mem[RETIRED_KEY] = old
    await _save(hass)
    if old:
        _LOGGER.warning("JARVIS lights controller: %d presence lighting automations switched off (replaced, kept in the file)",
                        len(old))
    return done


async def _upgrade(hass, home, mem) -> list:
    """Step 602: the room automations and the 'stays on when dark' automation made by an earlier JARVIS get this version's rules
    (your variable values and names stay; the old version is kept in jarvis/automation_backups)."""
    from . import kit_automations as ka
    try:
        minutes = off_minutes(hass)
        configs = [automation_config(aid, ((home.get("areas") or {}).get(aid) or {}).get("name") or aid, minutes)
                   for aid in sorted(mem.get("created") or {})]
        if mem.get("stay_made"):
            configs.append(stay_config())
        return await ka.upgrade(hass, configs, REV)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS lights controller: the automations were not updated: %s", exc)
        return []


async def _sync(hass) -> dict:
    from . import kit_automations as ka
    mem = await _mem(hass)
    await retire(hass, mem)
    if mem.get(RETIRED_KEY) is None:
        return {"state": "waiting"}   # step 601: the old room automations are not loaded yet; never both at once
    ids = list((mem.get("created") or {}).values()) + ([STAY_ID] if mem.get("stay_made") else [])
    if not enabled(hass):
        switched = await ka.set_on(hass, ids, False)
        if switched:
            mem["disabled"] = sorted(set(mem.get("disabled") or []) | set(ids))
            await _save(hass)
        return {"state": "off", "rooms": len(ids)}
    if mem.get("disabled"):
        await ka.set_on(hass, mem["disabled"], True)
        mem["disabled"] = []
        await _save(hass)
    home = read_home(hass)
    await _dark_helper(hass, mem)
    await _upgrade(hass, home, mem)
    existing = await ka.existing_ids(hass)
    if not mem.get("stay_made"):   # step 556: once; deleted by the user = not made again until the option is switched off and on
        ka.ensure_label(hass, STAY_LABEL, icon="mdi:weather-night", description="This lamp stays on while it is dark and someone is home")
        if STAY_ID in existing or STAY_ID in await ka.ensure(hass, [stay_config()]):
            mem["stay_made"] = True
            await _save(hass)
            _aut = ka.entity_id_for(hass, STAY_ID)
            if _aut:
                ka.add_label(hass, _aut, ka.ensure_label(hass, AUTO_LABEL, icon="mdi:motion-sensor", description="Made by JARVIS: Presence lighting"))
            existing = await ka.existing_ids(hass)
    todo = plan(home, mem, existing)
    notes = []
    if todo:
        minutes = off_minutes(hass)
        configs = [automation_config(aid, home["areas"][aid]["name"], minutes) for aid in todo]
        added = await ka.ensure(hass, configs)
        label = ka.ensure_label(hass, AUTO_LABEL, icon="mdi:motion-sensor", description="Made by JARVIS: Presence lighting")
        skip = None
        for aid in todo:
            aut = automation_id(aid)
            if aut not in added:
                continue
            mem["created"][aid] = aut
            ka.add_label(hass, ka.entity_id_for(hass, aut), label)
            extra = setting_lights(home, aid)
            if extra:
                skip = skip or ka.ensure_label(hass, SKIP_LABEL, icon="mdi:lightbulb-off-outline",
                                               description="Presence lighting and JARVIS's light memory leave this lamp alone")
                for eid in extra:
                    ka.add_label(hass, eid, skip)
            notes.append(home["areas"][aid]["name"])
        await _save(hass)
    rooms = [a for a in home["areas"] if automation_id(a) in existing or a in mem["created"]]
    if notes:
        _LOGGER.info("JARVIS presence lighting: automations made for %s", ", ".join(notes))
    return {"state": "on", "rooms": len(rooms), "made": notes[-5:]}


async def async_switch(hass, on: bool) -> None:
    """The panel switch: on forgets the rooms whose automation was deleted (they are made again), then a run."""
    if on:
        from . import kit_automations as ka
        mem = await _mem(hass)
        existing = await ka.existing_ids(hass)
        mem["created"] = {a: i for a, i in (mem.get("created") or {}).items() if i in existing}
        if STAY_ID not in existing:   # step 556
            mem["stay_made"] = False
        await _save(hass)
    hass.async_create_task(async_sync(hass))


# ---- light memory services
def _area_of(hass, entity_id):
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        e = er.async_get(hass).async_get(entity_id)
        if e is None:
            return None
        if getattr(e, "area_id", None):
            return e.area_id
        dev = dr.async_get(hass).async_get(e.device_id) if getattr(e, "device_id", None) else None
        return getattr(dev, "area_id", None) if dev else None
    except Exception:  # noqa: BLE001
        return None


def _room_of(hass, entity_id):
    """The room a lamp counts for: the one its "Presence from <Room>" label names (as in lamps()), else its own area."""
    try:
        from homeassistant.helpers import area_registry as ar, entity_registry as er, label_registry as lr
        e = er.async_get(hass).async_get(entity_id)
        if e is not None and getattr(e, "labels", None):
            home = {"labels": {x.label_id: x.name for x in lr.async_get(hass).async_list_labels()},
                    "areas": {getattr(a, "id", None) or getattr(a, "area_id", None): {"name": a.name}
                              for a in ar.async_get(hass).async_list_areas()},
                    "entities": {entity_id: {"labels": set(e.labels)}}}
            linked = linked_area(home, entity_id)
            if linked:
                return linked
    except Exception:  # noqa: BLE001
        pass
    return _area_of(hass, entity_id)


def _as_list(value) -> list:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v) for v in value]


async def save_memory(hass, area_ids=None, entity_ids=None, source="room") -> dict:
    """Remember the lamps that are on: per area, the given lamps (or all of the area's lamps). Areas with no lamp on keep what
    they had. Returns {area: [entity ids saved]}."""
    home = read_home(hass)
    mem = await _mem(hass)
    wanted = _as_list(area_ids) or [a for a in home["areas"]]
    only = set(_as_list(entity_ids))
    out, now = {}, time.time()
    if source == "day":   # step 201: a Bedtime of your own saves the day look before its night light
        for aid in wanted:
            out[aid] = day_arm(hass, home, mem, aid, now)
        await _save(hass)
        return out
    for aid in wanted:
        if source == "room" and _day_ready(hass, mem, aid, now):   # step 201: after the night the day look is remembered
            day = mem["day"][aid]
            if day.get("lamps"):
                mem["memory"][aid] = {"ts": now, "source": "day", "lamps": [dict(x) for x in day["lamps"]]}
                day["handed"] = day.get("handed") or now
                out[aid] = [x.get("entity_id") for x in day["lamps"]]
            else:
                mem["memory"].pop(aid, None)
                mem["day"].pop(aid, None)
                out[aid] = []
            continue
        cand = [e for e in lamps(home, aid) if not only or e in only]
        on = [e for e in cand if _state(home, e) == "on"]
        if not on:
            continue
        mem["memory"][aid] = {"ts": now, "source": source,
                              "lamps": [{"entity_id": e, **snapshot(_attrs(home, e))} for e in on]}
        out[aid] = on
    if out or (mem.get("day") and source == "room"):
        await _save(hass)
    return out


def _paused(mem, aid, pause_minutes, now, until_empty=False) -> bool:
    """A hand change pauses the room: for pause_minutes, or (step 601, until_empty) until the room was empty for its off delay
    after it (the mark is dropped by hand_released; KEEP_HOURS at most)."""
    ts = float((mem.get("hand") or {}).get(aid) or 0)
    if until_empty:
        return bool(ts) and now - ts < KEEP_HOURS * 3600
    return now - ts < float(pause_minutes) * 60


def flag(value) -> bool:
    """A service field that may come as a bool or as the text of a rendered template."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


def hand_released(hand_ts, empty_from, now, off_minutes) -> bool:
    """Step 601: the room was empty from empty_from until now (someone just came in); the hand mark set at hand_ts ends when the
    room was empty for off_minutes after the hand change."""
    if not hand_ts:
        return False
    return now - max(float(hand_ts), float(empty_from or 0)) >= float(off_minutes) * 60


def reconnect_off(room) -> bool:
    """Step 601 (the owner: a power cut or a reconnect is no hand change): a lamp that came back ON from unavailable goes off when
    its room is empty. room: 'empty', 'occupied' or 'unknown' (sensors offline or none)."""
    return room == "empty"


async def restore_memory(hass, area_ids=None, pause_minutes=DEFAULT_PAUSE, keep_hours=KEEP_HOURS, only_dark=False,
                         source=None, sun_elevation=SUN_ELEVATION, lux_below=LUX_BELOW, context=None,
                         room_keep_hours=ROOM_KEEP_HOURS, hand_until_empty=False, dark_only=False) -> dict:
    """Bring rooms back from their memory. only_dark (welcome home): only rooms where it is dark, no night mode, no lamp on and
    no hand change within pause_minutes. Returns {restored: [entity ids], memory: bool, paused: bool, areas: {area: what}}."""
    home = read_home(hass)
    mem = await _mem(hass)
    now = time.time()
    wanted = _as_list(area_ids) or sorted(mem["memory"])
    out = {"restored": [], "memory": False, "paused": False, "areas": {}}
    effects, changed = [], False
    for aid in wanted:
        if hand_until_empty and release_hand(hass, home, mem, aid, now):   # step 601
            changed = True
        paused = _paused(mem, aid, pause_minutes, now, hand_until_empty)
        out["paused"] = out["paused"] or paused
        entry = mem["memory"].get(aid)
        if entry is None:
            continue
        if source and entry.get("source") != source:
            continue
        # step 556: a room that emptied more than room_keep_hours ago gets its normal lamps, not an old look
        if not memory_valid(entry, now, min(float(keep_hours), float(room_keep_hours))
                            if entry.get("source", "room") == "room" else keep_hours):
            mem["memory"].pop(aid, None)
            changed = True
            out["areas"][aid] = "expired"
            continue
        if entry.get("source", "room") == "room" and only_stay_lamps(home, entry):
            # step 602 (the owner 2026-12-10): a room memory of only 'Stays on when dark' lamps is no look of the room: the next
            # dark visit switches every presence lamp on, as on a first visit
            mem["memory"].pop(aid, None)
            changed = True
            out["areas"][aid] = "stay only"
            continue
        if dark_only and not is_dark(home, aid, sun_elevation, lux_below):
            # step 604 (the owner 2026-12-11): a room's look comes back only when it is dark (sun, room light sensor, or an
            # 'Always dark room'), the same rule as switching on; by day nothing goes on. The memory is kept.
            out["areas"][aid] = "not dark"
            continue
        if only_dark:
            if is_night(home, aid) or not is_dark(home, aid, sun_elevation, lux_below) or paused \
                    or any(_state(home, e) == "on" for e in lamps(home, aid)):
                out["areas"][aid] = "left"
                continue
        out["memory"] = True
        done = []
        for saved in entry.get("lamps") or []:
            eid = saved.get("entity_id")
            if _state(home, eid) in NOT_STATES:
                continue
            try:
                await hass.services.async_call("light", "turn_on", {"entity_id": eid, **turn_on_data(saved)},
                                               blocking=True, context=context)
                done.append(eid)
                eff = effect_data(saved)
                if eff:
                    effects.append((eid, eff))
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS light memory: %s not restored: %s", eid, exc)
        mem["memory"].pop(aid, None)
        changed = True
        out["restored"] += done
        out["areas"][aid] = "restored"
        if entry.get("source") == "day":   # step 201: the night light's lamps that were off before the night go off again
            extra = extras_off(entry.get("lamps"), [e for e in lamps(home, aid) if _state(home, e) == "on"])
            if extra:
                try:
                    await hass.services.async_call("light", "turn_off", {"entity_id": extra}, blocking=True, context=context)
                    out.setdefault("off", []).extend(extra)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("JARVIS light memory: night lamps not switched off: %s", exc)
            mem["day"].pop(aid, None)
    if effects:
        await asyncio.sleep(EFFECT_DELAY)
        for eid, eff in effects:
            try:
                await hass.services.async_call("light", "turn_on", {"entity_id": eid, **eff}, blocking=True, context=context)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS light memory: effect of %s not set: %s", eid, exc)
    if changed:
        await _save(hass)
    return out


async def forget_memory(hass, area_ids=None) -> list:
    mem = await _mem(hass)
    gone = [a for a in (_as_list(area_ids) or list(mem["memory"])) if mem["memory"].pop(a, None) is not None]
    if gone:
        await _save(hass)
    return gone


# ---- step 201: the day look (HA side)
def day_on(hass) -> bool:
    return _opt(hass, DAY_KEY, False) is True


def _night_helpers(hass, home, aid) -> list:
    ents = home.get("entities") or {}
    out = []
    for eid in area_entities(home, aid):
        if eid.startswith("input_boolean.") and label_matches(home, ents[eid].get("labels"), NIGHT_LABEL):
            s = hass.states.get(eid)
            if s is not None:
                lc = getattr(s, "last_changed", None)
                out.append((s.state, lc.timestamp() if hasattr(lc, "timestamp") else float(lc or 0)))
    return out


def day_arm(hass, home, mem, aid, now) -> list:
    """Save the room's day look (before the night light). Returns the lamps saved."""
    on = [{"entity_id": e, **snapshot(_attrs(home, e))} for e in lamps(home, aid) if _state(home, e) == "on"]
    mem.setdefault("day", {})[aid] = day_entry(on, (mem.get("memory") or {}).get(aid), now)
    return [x["entity_id"] for x in mem["day"][aid]["lamps"]]


def _day_ready(hass, mem, aid, now) -> bool:
    """A day look that was handed over, or whose night is over."""
    day = (mem.get("day") or {}).get(aid)
    if not day:
        return False
    if day.get("handed"):
        return True
    try:
        return night_over(_night_helpers(hass, read_home(hass), aid), day.get("ts"), now)
    except Exception:  # noqa: BLE001
        return False


async def day_tick(hass) -> list:
    """Hand-over: an armed day look whose night is over becomes the room's light memory (an empty one removes the memory, so the
    room's normal rule applies); day looks older than DAY_KEEP_HOURS are dropped. Returns the rooms handed over."""
    mem = await _mem(hass)
    days = mem.get("day") or {}
    if not days:
        return []
    now, home, done, changed = time.time(), read_home(hass), [], False
    for aid in list(days):
        day = days[aid]
        if now - float(day.get("ts") or 0) > DAY_KEEP_HOURS * 3600:
            days.pop(aid, None)
            changed = True
            continue
        if day.get("handed") or not night_over(_night_helpers(hass, home, aid), day.get("ts"), now):
            continue
        if day.get("lamps"):
            mem["memory"][aid] = {"ts": now, "source": "day", "lamps": [dict(x) for x in day["lamps"]]}
            day["handed"] = now
        else:
            mem["memory"].pop(aid, None)
            days.pop(aid, None)
        done.append(aid)
        changed = True
    if changed:
        await _save(hass)
    return done


async def night_started(hass, entity_id) -> list:
    """A night-mode helper went on: its room's day look is saved first (option on, the room has lamps)."""
    if not day_on(hass):
        return []
    aid = _area_of(hass, entity_id)
    if not aid:
        return []
    home = read_home(hass)
    if not label_matches(home, ((home.get("entities") or {}).get(entity_id) or {}).get("labels"), NIGHT_LABEL) or not lamps(home, aid):
        return []
    mem = await _mem(hass)
    saved = day_arm(hass, home, mem, aid, time.time())
    await _save(hass)
    return saved


def _child(call):
    try:
        from homeassistant.core import Context
        return Context(parent_id=call.context.id)
    except Exception:  # noqa: BLE001
        return None


async def _svc_save(hass, call):
    from .kit_automations import check_admin
    await check_admin(hass, call)
    d = call.data
    saved = await save_memory(hass, d.get("area_id"), d.get("entity_id"), str(d.get("source") or "room"))
    return {"saved": saved}


async def _svc_restore(hass, call):
    from .kit_automations import check_admin
    await check_admin(hass, call)
    d = call.data

    def num(k, default):
        try:
            return float(d.get(k, default))
        except (TypeError, ValueError):
            return default
    return await restore_memory(hass, d.get("area_id"), num("pause_minutes", DEFAULT_PAUSE), num("keep_hours", KEEP_HOURS),
                                bool(d.get("only_dark", False)), d.get("source") or None, num("sun_elevation", dark_threshold(hass)),
                                num("lux_below", LUX_BELOW), context=_child(call),
                                room_keep_hours=num("room_keep_hours", ROOM_KEEP_HOURS),
                                hand_until_empty=flag(d.get("hand_until_empty", False)),
                                dark_only=flag(d.get("dark_only", False)))


async def _svc_forget(hass, call):
    from .kit_automations import check_admin
    await check_admin(hass, call)
    return {"forgotten": await forget_memory(hass, call.data.get("area_id"))}


SERVICES = ("light_memory_save", "light_memory_restore", "light_memory_forget")


def _register(hass, entry) -> None:
    import voluptuous as vol
    from homeassistant.core import SupportsResponse
    handlers = {"light_memory_save": _svc_save, "light_memory_restore": _svc_restore, "light_memory_forget": _svc_forget}
    for name in SERVICES:
        if hass.services.has_service("jarvis", name):
            continue

        async def handler(call, _f=handlers[name]):
            return await _f(hass, call)
        hass.services.async_register("jarvis", name, handler, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA),
                                     supports_response=SupportsResponse.OPTIONAL)

    def _gone():
        for name in SERVICES:
            try:
                hass.services.async_remove("jarvis", name)
            except Exception:  # noqa: BLE001
                pass
    entry.async_on_unload(_gone)


# ---- hand changes
def _note_change(hass, event) -> None:
    """state_changed listener (lights and the other entities of lamp devices): records hand changes per room, drops a memory
    a hand change made stale, and remembers when automations changed a lamp (for the echo rule)."""
    st = _st(hass)
    data = event.data
    eid = data.get("entity_id") or ""
    new, old = data.get("new_state"), data.get("old_state")
    now = time.time()
    if eid.startswith("input_boolean."):   # step 201: night mode on saves the day look, off hands it over
        if new is not None and old is not None and old.state in ("on", "off") and new.state != old.state and day_on(hass):
            hass.async_create_task(night_started(hass, eid) if new.state == "on" else day_tick(hass))
        return
    dev = (st.get("devices") or {}).get(eid)
    if not eid.startswith("light."):
        if dev:
            st.setdefault("sibling", {})[dev] = now
        if eid.startswith("binary_sensor.") and new is not None and old is not None and old.state == "on" \
                and new.state == "off" and (getattr(new, "attributes", None) or {}).get("device_class") in PRESENCE_CLASSES:
            st.setdefault("off_at", {})[eid] = now   # step 601: when the room may have become empty (see release_hand)
            m = st.get("mem")
            if m is not None:   # step 602: kept in the store, so a restart does not forget it
                m.setdefault("off_at", {})[eid] = now
                try:
                    _save_later(hass)
                except Exception:  # noqa: BLE001
                    pass
        return
    if new is None or old is None:
        return
    if old.state in NOT_STATES and new.state == "on" and enabled(hass):   # step 601: a power cut or reconnect, not a hand
        hass.async_create_background_task(_reconnect_wait(hass, eid), "jarvis lights reconnect")
    ctx = getattr(new, "context", None)
    uid, parent = getattr(ctx, "user_id", None), getattr(ctx, "parent_id", None)
    if parent and not uid:
        st.setdefault("auto", {})[eid] = now
    if not is_hand_change(old.state, new.state, uid, parent, now, st.get("started"), (st.get("auto") or {}).get(eid, 0.0),
                          (st.get("sibling") or {}).get(dev, 0.0) if dev else 0.0):
        return
    if _run_context(hass, getattr(ctx, "id", None)):   # step 601: a run of an automation or script (also one started by a login)
        st.setdefault("auto", {})[eid] = now
        return
    mem = st.get("mem")
    if mem is None or not (mem.get("memory") or mem.get("created")):   # nothing to pause or drop: no store writes
        return
    area = _room_of(hass, eid)
    if not area:
        return
    mem["hand"][area] = now
    entry = mem["memory"].get(area)
    if entry and now - float(entry.get("ts") or 0) > DROP_AFTER_SAVE:
        mem["memory"].pop(area, None)
        if ((mem.get("day") or {}).get(area) or {}).get("handed"):   # step 201: a handed-over day look goes with it (armed ones stay)
            mem["day"].pop(area, None)
    _save_later(hass)


def _ts(value) -> float:
    return value.timestamp() if hasattr(value, "timestamp") else float(value or 0)


def _run_context(hass, ctx_id) -> bool:
    """Step 601: the change was made by an automation or script run (its context is the one the automation or script entity shows
    since it was triggered): a minute-tick run has no parent context and would otherwise look like a hand."""
    if not ctx_id:
        return False
    try:
        return any(getattr(getattr(x, "context", None), "id", None) == ctx_id
                   for x in list(hass.states.async_all("automation")) + list(hass.states.async_all("script")))
    except Exception:  # noqa: BLE001
        return False


def release_hand(hass, home, mem, aid, now) -> bool:
    """Step 601: someone is in the room again; its hand mark ends when the room had been empty for its off delay after the hand
    change: from the last time one of its presence sensors switched off (recorded by the listener) or, for a sensor that is off
    now, its last change. Called by the restore service, so it never races the presence event. True when the mark was dropped."""
    ts = (mem.get("hand") or {}).get(aid)
    if not ts:
        return False
    off_at = dict(mem.get("off_at") or {})   # step 602: from the store (survives a restart), newer ones from this run
    off_at.update(_st(hass).get("off_at") or {})
    times = []
    for e in presence_sensors(home, aid):
        s = hass.states.get(e)
        if s is not None and s.state == "on" and now - _ts(getattr(s, "last_changed", now)) > ARRIVE_SECONDS:
            return False   # another sensor has been on all along: the room was never empty
        if e in off_at:
            times.append(float(off_at[e]))
        elif s is not None and s.state == "off":
            times.append(_ts(getattr(s, "last_changed", 0)))
        elif _st(hass).get("started"):
            times.append(float(_st(hass)["started"]))   # not seen switching off since the start: off at least since then
    if not times:
        return False
    if hand_released(ts, max(times), now, room_off_minutes(home, aid, off_minutes(hass))):
        mem["hand"].pop(aid, None)
        return True
    return False


async def _reconnect_wait(hass, eid) -> None:
    """Step 601: a lamp came back ON from unavailable (a power cut, a reconnect). Not a hand change: once its room's sensors
    report, the lamp goes off when the room is empty (checked after 30 s, again after 2 min while the sensors are offline).
    Step 602: never when it came back by a login (the app, a dashboard), never in a night room or a room with its own presence
    automation, and never when the lamp or its room was switched by hand after it came back."""
    began = time.time()
    s0 = hass.states.get(eid)
    if s0 is not None and getattr(getattr(s0, "context", None), "user_id", None):
        return   # switched on by someone (it came back with their command): a hand change
    waited = 0
    for i, at in enumerate(RECONNECT_CHECK_S):
        await asyncio.sleep(at - waited)
        waited = at
        s = hass.states.get(eid)
        if s is None or s.state != "on" or not enabled(hass):
            return
        home = read_home(hass)
        mem = await _mem(hass)
        aid = next((a for a in sorted(mem.get("created") or {}) if eid in lamps(home, a)), None)
        if not aid:
            return
        from . import kit_automations as ka
        aut = ka.entity_id_for(hass, mem["created"][aid])
        if not aut or getattr(hass.states.get(aut), "state", "off") != "on":
            return   # the room's automation is switched off: leave the room alone
        if own_area(home, aid) or is_night(home, aid):
            return   # step 602: nothing automatic in a night room; a room with its own automation is left alone
        if float((mem.get("hand") or {}).get(aid) or 0) >= began - 1:
            return   # step 602: the room was switched by hand after the lamp came back
        lc = getattr(s, "last_changed", None)
        if lc is not None and _ts(lc) > began + 1 and getattr(getattr(s, "context", None), "user_id", None):
            return
        room = room_presence(home, aid)
        if room == "unknown" and i + 1 < len(RECONNECT_CHECK_S):
            continue
        if not reconnect_off(room):
            return
        try:
            from homeassistant.core import Context
            ctx = Context(parent_id=Context().id)
        except Exception:  # noqa: BLE001
            ctx = None
        _st(hass).setdefault("auto", {})[eid] = time.time()
        try:
            await hass.services.async_call("light", "turn_off", {"entity_id": eid}, blocking=True, context=ctx)
            _LOGGER.info("JARVIS lights controller: %s came back on in the empty %s, switched off", eid, aid)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS lights controller: %s not switched off: %s", eid, exc)
        return


def _save_later(hass) -> None:
    """Hand changes are written a few seconds later, together (Home Assistant's delayed store save)."""
    store = _store(hass)
    if hasattr(store, "async_delay_save"):
        store.async_delay_save(lambda: _st(hass).get("mem") or {}, 10)
    else:
        hass.async_create_task(_save(hass))


def _index_devices(hass) -> None:
    """entity -> device for the entities of devices that have a light (the reconnect rule)."""
    try:
        from homeassistant.helpers import entity_registry as er
        rows = list(er.async_get(hass).entities.values())
    except Exception:  # noqa: BLE001
        return
    lamp_devs = {e.device_id for e in rows if e.entity_id.startswith("light.") and getattr(e, "device_id", None)}
    _st(hass)["devices"] = {e.entity_id: e.device_id for e in rows if getattr(e, "device_id", None) in lamp_devs}


async def async_setup(hass, entry) -> None:
    """Services, the hand-change listener, the 5-minute run and the registry listeners (a run does nothing while off)."""
    from homeassistant.core import callback
    from homeassistant.helpers.event import async_call_later, async_track_time_interval
    st = _st(hass)
    _register(hass, entry)
    try:
        from .kit_automations import setup_camera_label   # step 621: label "Camera" on every camera device
        setup_camera_label(hass, entry)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS: camera label not set up: %s", exc)
    await _mem(hass)
    _index_devices(hass)
    if getattr(hass, "is_running", True):
        st.setdefault("started", time.time())
    else:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED

        fired = []

        @callback
        def _started(_e=None):
            fired.append(1)
            st["started"] = time.time()
        unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)
        entry.async_on_unload(lambda: None if fired else _safe(unsub))   # step 697: a one-time listener that ran is gone already

    @callback
    def _filter(event_data) -> bool:
        eid = str(event_data.get("entity_id") or "")
        return eid.startswith(("light.", "input_boolean.", "binary_sensor.")) or eid in (st.get("devices") or {})   # 201 / 601

    @callback
    def _changed(event):
        try:
            _note_change(hass, event)
        except Exception as exc:  # noqa: BLE001 - never break the event bus
            _LOGGER.debug("JARVIS presence lighting: %s", exc)
    entry.async_on_unload(hass.bus.async_listen("state_changed", _changed, event_filter=_filter))

    async def run(_now=None):
        st["wait"] = None
        _index_devices(hass)
        try:
            from .optional_pages import _entry
            if _entry(hass) is None:
                return
            if day_on(hass):   # step 201: hand over day looks whose night is over (no night helper: after 6 hours)
                await day_tick(hass)
            if not enabled(hass) and not (await _mem(hass)).get("created"):
                return
            await async_sync(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS presence lighting not updated: %s", type(exc).__name__)

    @callback
    def registry(_event=None):
        if st.get("wait"):
            st["wait"]()
        st["wait"] = async_call_later(hass, SETTLE, run)

    entry.async_on_unload(async_track_time_interval(hass, run, EVERY))

    def cancel_wait():
        wait = st.pop("wait", None)
        if wait:
            wait()
    entry.async_on_unload(cancel_wait)
    for ev in ("entity_registry_updated", "device_registry_updated", "area_registry_updated", "label_registry_updated"):
        entry.async_on_unload(hass.bus.async_listen(ev, registry))
    if enabled(hass):
        if getattr(hass, "is_running", True):
            hass.async_create_background_task(run(), "jarvis presence lighting")
        else:
            from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
            fired2 = []

            async def run_started(_e=None):
                fired2.append(1)
                await run()
            unsub2 = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, run_started)
            entry.async_on_unload(lambda: None if fired2 else _safe(unsub2))   # step 697: a one-time listener that ran is gone already


def _safe(unsub) -> None:
    try:
        unsub()
    except Exception:  # noqa: BLE001 - already fired
        pass
