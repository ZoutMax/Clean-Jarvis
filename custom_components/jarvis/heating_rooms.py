"""Clean Jarvis steps 200 + 290: presence heating (JARVIS option "Presence heating", jh_opt_heating, off by default).

Step 290 (2026-11-22, the owner's design, replaces step 200's automation per room): switching the option on makes ONE ordinary
automation, "Room heating (all heater rooms)" (id room_heating, label "JARVIS presence heating"; yours to read and edit in
Settings > Automations, its settings are its variables), that heats EVERY room (area) that has a heater and a presence sensor,
plus the helpers it reads, made the way Settings > Devices & services > Helpers makes them (an existing one is used as it is):

  * "Heating: presence before start (min)" (input_number.heating_presence_before_start_min, 0-30, 5 once): a heater only STARTS
    after someone has been in its room without a break for that long (walking through never starts it); 0 = at once;
  * "Heating on margin" (input_number.heating_on_margin, 0.5 once): ON below target - hysteresis, OFF at the target;
  * "Heating target (default)" (input_number.heating_target_default, 23 once): the target of a heater room without its own slider;
  * "<Room> heating target" (input_number, 15-28, step 0.5, a slider; 23 once) for every heater room that has none: put in the
    room's area with the label "Heating target". The rule finds a room's slider by that label and the area, never by its name or
    entity id, so renaming the room or the slider keeps it. A new heater room gets its slider within 15 minutes;
  * "Heating manual pauses" (input_text.heating_manual_pauses): area=time of the rooms with an active hand pause.

Heater types, found per room (label on the entity, its device or the device's twin = a device that shares an identifier), never
anything labelled "Manual heater":
  A plug heater: a switch labelled "Heater" (the device's main switch or an outlet) - the plug on/off IS the heating;
  B remote-controlled heater: a climate entity labelled "Heater" - heat / off; a select with an "off" option on its device (or
    twin) is its power level: off when stopping, "medium" (else the middle option) when starting from off (a level chosen
    earlier is kept); the room's plugs ("Manual heater" outlets, and plug heaters in a room with a B heater) are only ever
    switched ON, never off; a plug is not required;
  C self-regulating heater: a switch labelled "Self-regulating heater" - it has its own thermostat, so presence alone switches
    it; no temperature sensor needed (with one, the room target is an extra limit).
A presence sensor (binary_sensor occupancy / presence) is always needed, a temperature sensor (heater devices left out) for A and
B. A heater room that lacks one is not heated and is listed in the notification "Heating: rooms that need a sensor".

The rule: OFF when nobody is in the room, a door / window of the room (door / window / opening / garage door sensors of the area,
and those labelled "Affects heating: <room>", by label id affects_heating_<area id> or that name) is open (step 420: for
door_open_seconds, 120; offline at once), or (A/B) the temperature is unknown or at the target; ON below target - hysteresis after the presence time; in
between as it is. Night mode (an on/off helper of the room labelled "Night mode" is on): no heating in that room (step 430;
before, presence gaps were ignored). A room switch: an entity labelled "Room automation: <room>" (label id room_automation_<area id>) that is off makes the
rule leave the room alone. A heater or power level changed by hand pauses the room for pause_minutes (rooms with the area label
"Heating: pause ends when empty": until empty_minutes empty, counted from the hand change, step 633); automations, scripts, the rule's own echo (the state it wants within
echo_seconds of its run) and the first start_grace_seconds after a start are no hand. No command in the first settle_seconds after
a start; commands only for heaters that differ from the rule; re-checked every minute (step 430).

Step 312 (review 1.0.0, major 3) - which temperature sensors count, and a stuck sensor:
  * a room's temperature = the average of its FRESH room sensors. Room sensors: the temperature sensors of the area labelled
    "Room temperature" (on the entity or its device; set it in Settings > Labels / the entity's settings) when the room has any;
    otherwise every temperature sensor of the area (device_class temperature) except the heater's own (device or twin) and
    those whose entity id, name, device name or model contains fridge, freezer, refrigerator, boiler, water or aquarium (a
    fridge or boiler probe in the kitchen never sets the room). A sensor listed in "sensors_not_reliable" never counts.
  * fresh = reported (last_reported, also an unchanged value) within stale_hours (4). A sensor not heard for longer is ignored;
    a room whose room sensors are ALL stale has no temperature, so its plug / remote-controlled heater is OFF (never heats on
    an old low value). Stale sensors are listed in the notification "Heating: temperature sensors not heard" and written to
    the Home Assistant log (warning, once per change), and the notification goes when they report again.

Step 340 - a stuck presence sensor: a presence sensor that has been "on" for more than stuck_minutes (30, a variable of the
automation) with no other activity in its room is stuck, so the room counts as empty and the heater follows (off) until the sensor
changes again. Other activity = another motion / presence sensor of the room that is on or changed within those minutes, a door
or window of the room that changed, a light or switch of the room changed by hand (a login or a device, not an automation).
The hand pauses and a night-mode hold stay as they are.
Also step 340: a heater changed by a login (the app, the dashboard, voice) is always a hand change and pauses the room, also
when it is just what the rule wanted at that moment (before, a turn-off at the target was taken for the rule's own echo and the
heater came back on a few minutes later); a plug / remote-controlled heater is not started again within min_off_minutes (10) of
being switched off, and not switched off at the target within min_on_minutes (10) of being started by the rule, so a small room
never cycles every few minutes (stopping because the room is empty or a door / window is open is never delayed); a heater switched
on by hand is held, but still goes off once the room reaches its target (a hand turn-off keeps holding it off).

Step 420 (2026-11-23/24, from the owner's live use): a door / window counts as open only after door_open_seconds (120) open, an
offline / unknown one still at once, and there is no "not heard for stale_hours = open" rule any more (a contact sensor only
reports changes, so a closed door looked open after 4 h and switched a heater off); a hand change of a room's target slider (a
login) ends that room's hand pause, so the new target applies at once.

Step 430 (2026-11-24, from the owner's daily-life scenario tests on a test home):
  * occupied (rule A) = a presence sensor on AND (a resident - not the not-resident label - is placed in the room by "Where is each
    person", or the sensor changed within stuck_minutes / other activity, or no resident is placed in another room whose presence
    sensor is on); stuck (rule B) = on for stuck_minutes with no other activity AND no resident placed in the room AND a resident placed
    in another occupied room (or nobody home). So someone watching TV for two hours keeps the heat, and a sensor stuck "on" while the
    person is in another room counts as empty. Without "Where is each person" the step 340 rule is unchanged;
  * other activity: a motion sensor counts only when it changed (a camera's motion sensor that stays "on" no longer hides a stuck
    sensor) and camera motion entities never count;
  * night mode (the room's "Night mode" helper on): no heating in that room at all (before: presence gaps were ignored);
  * every presence sensor of a room offline / unknown: the presence state is held (no switching by presence; off at the target);
  * a hand change is recorded also right after the rule's own switch (the hand trigger fires on any change not yet recorded in
    "Heating manual pauses"; before, the rule's own switch kept the trigger true for 20 s or until the next re-render and a hand
    change then was missed), and several rooms changed by hand at once are all recorded;
  * min_on / min_off count for every heater change that no login made (before, only while the rule's run context was the newest),
    also right after a start; re-checked every minute.

Step 440 (2026-11-24, the owner's hand-switch rule): a heater switched OFF by hand stops (the hand pause, as before); a heater
switched ON by hand is no pause - the room follows its temperature goal (target and hysteresis) for pause_minutes, also when the
presence sensor sees nobody (kept in "Heating manual pauses" as a negative time). A hand change of the room's target slider ends its
pause at once and for good (the entry is removed, so a Home Assistant restart - which loses the slider's last change and its login -
cannot bring the pause back).

Step 450 (2026-11-25, the owner's presence audit):
  * a radar (mmWave) presence sensor - one labelled "Presence radar" (entity or device), or whose device model matches
    radar_models - holds "on" for hours while someone sits still, so it is only called stuck after radar_stuck_minutes (180); every
    other sensor (PIR) after stuck_minutes as before;
  * "a resident is placed in another occupied room" only counts once "Where is each person" has not changed for
    elsewhere_seconds (180): a flickering sensor in another room that pulls the person back and forth no longer stops the heat
    of the room where that person sits;
  * a radar that sees through a wall: put the label "Radar sees <Room>" (label id radar_sees_<area id>) on the presence sensor
    (or its device). While that other room is in use (one of its presence / motion sensors is on, or cleared less than
    seen_through_minutes ago) a sensor that turned on after it does not START the heater (a running heater is not stopped).

  * the pause entry really leaves "Heating manual pauses" when the target slider is changed by hand or the room is empty long
    enough (the automation read plan.clear, which Home Assistant's templates take for the dictionary's own "clear" and leave
    empty, so the entry stayed and a restart brought the pause back; now plan['clear']); a heater change older than the slider's
    change is not recorded as a new hand change.

Everything is read live (rooms by area id, labels by id): heaters, sensors, rooms, names added, renamed or removed later are
followed without a new automation. Nothing here names a home, a person, a room or a device.
"""
from __future__ import annotations

import asyncio
import logging
import re

from . import kit_automations as ka

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_heating"
AUTO_ID = "room_heating"
AUTO_ALIAS = "Room heating (all heater rooms)"
AUTO_LABEL = "JARVIS presence heating"
PACK = ka.Pack(KEY, "jarvis.presence_heating", AUTO_LABEL, "mdi:radiator", "jh_presence_heating")

# labels: (name, default id = the id Home Assistant gives that name, icon)
HEATER = ("Heater", "heater", "mdi:radiator")
MANUAL = ("Manual heater", "manual_heater", "mdi:radiator-disabled")
SELF_REG = ("Self-regulating heater", "self_regulating_heater", "mdi:thermostat-auto")
TARGET = ("Heating target", "heating_target", "mdi:thermometer-auto")
PAUSE_EMPTY = ("Heating: pause ends when empty", "heating_pause_ends_when_empty", "mdi:timer-off-outline")
NIGHT = ("Night mode", "night_mode", "mdi:weather-night")
ROOM_TEMP = ("Room temperature", "room_temperature", "mdi:home-thermometer")   # step 312: the sensors that set a room's temperature
RADAR = ("Presence radar", "presence_radar", "mdi:radar")   # step 450: a mmWave presence sensor (stuck only after radar_stuck_minutes)
SWITCH = ("Heater switch", "heater_switch", "mdi:radiator")   # step 545: a room's on/off switch (input_boolean in the room's area)
STATUS = ("Heater status", "heater_status", "mdi:radiator")   # step 545: its status text (input_text in the room's area)
# step 714: what a heater room's status text can say: "On - ..." (switched on) or "Auto - ..." and one of these, or STATUS_OFF. The templates that
# write it and the Rooms page that colours it (rooms_dashboard.heater_tiles) both take the words from here.
STATUS_WORDS = {"heating": "heating", "reached": "target reached", "waiting": "waiting", "door": "door open"}
STATUS_MODES = ("On", "Auto")
STATUS_OFF = "Off"


def status_texts(*what) -> list:
    """Every status text for these keys of STATUS_WORDS, in both modes."""
    return ["%s - %s" % (m, STATUS_WORDS[w]) for w in what for m in STATUS_MODES]


# step 634: an opt-out for a door / window sensor (on the entity or on its device): the room's heater is not stopped by it (an inside door)
IGNORE_DOOR = ("Heating ignores this door", "heating_ignores_this_door", "mdi:door-closed-lock")
LABELS = (HEATER, MANUAL, SELF_REG, TARGET, PAUSE_EMPTY, NIGHT, ROOM_TEMP, RADAR, SWITCH, STATUS, IGNORE_DOOR)
# step 450: device models that are radars without the label (lower case, a regular expression)
RADAR_MODELS = "snzb-06|fp1|fp2|fp300|zy-m100|ld24|mmwave|mm-wave|radar"
SEES_PREFIX, SEES_NAME = "radar_sees_", "radar sees "   # step 450: label "Radar sees <Room>" on a presence sensor
# step 312: a temperature sensor whose entity id, name, device name or model has one of these words is no room sensor (unless it
# carries the "Room temperature" label)
NOT_ROOM_TEMP_WORDS = "fridge|freezer|refrigerator|boiler|water|aquarium"
AFFECTS_PREFIX, ROOM_SWITCH_PREFIX = "affects_heating_", "room_automation_"

DELAY_HELPER = "input_number.heating_presence_before_start_min"
HYST_HELPER = "input_number.heating_on_margin"
MINRUN_HELPER = "input_number.heating_minimum_run_min"     # step 626: minimum run (min) of a heater the controller started for temperature
MINREST_HELPER = "input_number.heating_minimum_rest_min"   # step 626: minimum rest (min) before the controller starts it again for temperature
STARTS_HELPER = "input_text.heating_controller_starts"   # step 629: room=time of the heater starts the controller made for temperature (minimum run)
DEFAULT_MINRUN = 10
DEFAULT_MINREST = 5
DEFAULT_HELPER = "input_number.heating_target_default"
PAUSES_HELPER = "input_text.heating_manual_pauses"
SW_AUTO_ID = "jh_heater_switches"   # step 545
SW_AUTO_ALIAS = "Heater switches"
STARTED_HELPER = "input_datetime.home_assistant_started"   # step 198's helper when it exists; else the automation's own start
PEOPLE_HELPER = "input_text.jarvis_people_in_rooms"           # step 430: Where is each person (step 198), when it is on
UNRELIABLE_HELPER = "input_text.sensors_not_reliable"      # an optional list of entity ids you do not trust (none: nothing)
DEFAULT_DELAY, DEFAULT_HYST, DEFAULT_TARGET = 5, 0.5, 23
TARGET_MIN, TARGET_MAX, TARGET_STEP = 15, 28, 0.5

# Rooms dashboard (step 182 / step 270): a room's target slider (input_number with the label "Heating target") belongs in that room
# tab's "Heaters" section. rooms_dashboard.kind_of asks is_target_slider(); test_step290 checks the generator places it there.
ROOMS_SECTION = "Heaters"

SETTINGS = {"pause_minutes": 120, "empty_minutes": 15, "start_grace_seconds": 180, "settle_seconds": 60, "echo_seconds": 90,
            "stale_hours": 4, "door_open_seconds": 120, "hand_window_seconds": 60, "default_level": "medium", "stuck_minutes": 30, "min_off_minutes": 10, "min_on_minutes": 10,
            "radar_stuck_minutes": 180, "elsewhere_seconds": 180, "seen_through_minutes": 5}
PRESENCE_CLASSES = ("occupancy", "presence")
OPENING_CLASSES = ("door", "window", "opening", "garage_door")


def _norm(text) -> str:
    return re.sub(r"[\s_\-:]+", "_", str(text or "").strip().casefold()).strip("_")


def is_target_slider(entity: dict) -> bool:
    """For the Rooms dashboard: an input_number labelled "Heating target" (label id or name) is a heater room's target slider."""
    eid = str((entity or {}).get("entity_id") or "")
    return eid.startswith("input_number.") and any(_norm(l) == TARGET[1] for l in ((entity or {}).get("labels") or ()))


# ---- the per-room engine (Home Assistant templates; the variables are trigger_variables of the automation)
# step 340: stuck presence sensor (see CORE). Uses aents, nowts, actx and rd.pres; stuck_minutes is a variable of the automation.
# step 430: who is where (Where is each person's helper, when it exists): pn.here = a resident is placed in this room, pn.els = a
# resident is placed in another room whose presence sensor is on (or that has none), pn.some = "_someone" in this room
PEOPLE = "".join([
    # step 632: people_helper is a user variable of the automation (kept by kit_automations.upgrade): a household with its OWN helper of the same
    # format {"<person id>": "<area id>[,<area id>]", "_someone": "<area id>"} points it there. A helper that is missing, unknown / unavailable,
    # not JSON, not an object or holds a non-text value counts as no helper at all (the step 340 rule applies as before)
    "{%- set ph_ok = people_helper is defined and people_helper is string and '.' in people_helper -%}",
    "{%- set prm0 = states(people_helper) | from_json(default=none) if ph_ok else none -%}",
    "{%- set prm_ok = prm0 is mapping and (prm0.values() | reject('string') | list | count == 0) and states(people_helper) not in ['unknown', 'unavailable'] -%}{%- set prm = prm0 if prm_ok else {} -%}",
    "{%- set nrp = label_entities(not_resident_label) | select('match', 'person[.]') | map('replace', 'person.', '') | list -%}",
    "{%- set pn = namespace(here=false, els=false, some=false) -%}",
    "{%- for k, v in prm.items() if v is string -%}{%- set rl = v.split(',') | map('trim') | list -%}",
    "{%- if k == '_someone' -%}{%- if a in rl %}{% set pn.some = true %}{% endif -%}",
    "{%- elif k not in nrp -%}{%- if a in rl %}{% set pn.here = true %}{% else %}",
    "{%- for b in rl -%}{%- set bs = area_entities(b) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'occupancy') | list + area_entities(b) | select('match', 'binary_sensor[.]') | select('is_state_attr', 'device_class', 'presence') | list -%}",
    "{%- if bs | count == 0 or bs | select('is_state', 'on') | list | count > 0 %}{% set pn.els = true %}{% endif -%}{%- endfor -%}",
    "{% endif -%}{%- endif -%}{%- endfor -%}",
    # rule B: a long-"on" sensor is stuck only when no resident is placed in its room and one is placed in another occupied room (or
    # nobody is home); without the people helper (option off) the step 340 rule applies as it was
    # step 450: "placed in another occupied room" counts only once the helper is unchanged for elsewhere_seconds (a flickering
    # sensor elsewhere that pulls the person back and forth is no evidence)
    "{%- set pst = states[people_helper] if ph_ok else none -%}{%- set pn_els = pn.els and pst is not none and nowts - as_timestamp(pst.last_changed) >= elsewhere_seconds -%}",
    "{%- set pn_stuckok = (not pn.here and (pn_els or not home)) if prm_ok else true -%}",
])
# step 450: is presence sensor e a radar (label on the entity or its device, or the device model)?
IS_RADAR = ("{%- set rdv = device_id(e) -%}{%- set isr = e in label_entities(radar_label) or (rdv is not none and (rdv in label_devices(radar_label) "
            "or (device_attr(rdv, 'model') or '') | lower | regex_findall(radar_models) | count > 0)) -%}")
STUCK = "".join([
    PEOPLE,
    "{%- set sk = namespace(l=[]) -%}{%- set osk = namespace(l=[]) -%}",
    "{%- for e in rd.pres if states[e].state == 'on' and nowts - as_timestamp(states[e].last_changed) > stuck_minutes * 60 -%}",
    "{%- set ac = namespace(v=false) -%}",
    "{%- for o in aents if o != e and states[o] is not none and states[o].state not in ['unavailable', 'unknown'] -%}",
    "{%- set od = o.split('.')[0] -%}{%- set oc = states[o].attributes.device_class -%}{%- set ol = nowts - as_timestamp(states[o].last_changed) -%}",
    "{%- if od == 'binary_sensor' and oc in ['occupancy', 'presence', 'motion'] -%}{%- if ol <= stuck_minutes * 60 and (device_id(o) is none or device_id(o) not in (states.camera | map(attribute='entity_id') | map('device_id') | reject('none') | list)) %}{% set ac.v = true %}{% endif -%}",
    "{%- elif od == 'binary_sensor' and oc in ['door', 'window', 'opening', 'garage_door'] -%}{%- if ol <= stuck_minutes * 60 %}{% set ac.v = true %}{% endif -%}",
    "{%- elif od in ['light', 'switch'] -%}{%- if ol <= stuck_minutes * 60 and states[o].context.parent_id is none and states[o].context.id not in actx %}{% set ac.v = true %}{% endif -%}",
    "{%- endif -%}",
    "{%- endfor -%}",
    IS_RADAR,
    "{%- if not ac.v and (not isr or nowts - as_timestamp(states[e].last_changed) > radar_stuck_minutes * 60) %}{% set osk.l = osk.l + [e] %}{% if pn_stuckok %}{% set sk.l = sk.l + [e] %}{% endif %}{% endif -%}",
    "{%- endfor -%}",
])
# step 450: a radar that sees through a wall. A presence sensor (or its device) labelled "Radar sees <Room>" is doubtful while that
# room is in use and the sensor turned on after it (or that room cleared less than seen_through_minutes ago): it does not START
# the heater. Uses a, rd.pres, nowts.
SEEN = "".join([
    "{%- set dbt = namespace(l=[]) -%}{%- set camd = states.camera | map(attribute='entity_id') | map('device_id') | reject('none') | list -%}",
    "{%- for e in rd.pres if states[e].state == 'on' -%}{%- set eon = as_timestamp(states[e].last_changed) -%}",
    "{%- for l in labels(e) + (labels(device_id(e)) if device_id(e) else []) -%}{%- set ln = (label_name(l) or '') | lower -%}",
    "{%- set xa = l[sees_prefix | length:] if l.startswith(sees_prefix) else (area_id(ln[sees_name | length:]) if ln.startswith(sees_name) else none) -%}",
    "{%- if xa and xa != a -%}",
    "{%- for o in area_entities(xa) | select('match', 'binary_sensor[.]') if states[o] is not none and states[o].attributes.device_class in ['occupancy', 'presence', 'motion'] and states[o].state in ['on', 'off'] and (device_id(o) is none or device_id(o) not in camd) -%}",
    "{%- set xo = as_timestamp(states[o].last_changed) -%}",
    "{%- if e not in dbt.l and ((states[o].state == 'on' and eon >= xo - 10) or (states[o].state == 'off' and eon < xo and nowts - xo < seen_through_minutes * 60)) %}{% set dbt.l = dbt.l + [e] %}{% endif -%}",
    "{%- endfor -%}{%- endif -%}{%- endfor -%}{%- endfor -%}",
])
_ids = "{%- set ids = namespace(v=[]) -%}{%- if d %}{% for i in device_attr(d, 'identifiers') or [] %}{% set ids.v = ids.v + [i[1]] %}{% endfor %}{% endif -%}"
CORE = "".join([
    # heaters by label: entity, device, and the identifiers of labelled devices (a twin of the same device, e.g. local + cloud)
    "{%- set heat_e = label_entities(heater_label) -%}{%- set man_e = label_entities(manual_label) -%}{%- set sr_e = label_entities(sr_label) -%}",
    "{%- set hn = namespace(heat=label_devices(heater_label), man=label_devices(manual_label), sr=label_devices(sr_label), hid=[], mid=[], sid=[]) -%}",
    "{%- for e in heat_e if device_id(e) %}{% set hn.heat = hn.heat + [device_id(e)] %}{% endfor -%}",
    "{%- for e in man_e if device_id(e) %}{% set hn.man = hn.man + [device_id(e)] %}{% endfor -%}",
    "{%- for e in sr_e if device_id(e) %}{% set hn.sr = hn.sr + [device_id(e)] %}{% endfor -%}",
    "{%- for d in hn.heat %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hn.hid = hn.hid + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- for d in hn.man %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hn.mid = hn.mid + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- for d in hn.sr %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hn.sid = hn.sid + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- set sax = integration_entities('switch_as_x') -%}",
    # start time: step 198's helper, or this automation's own start (a reload counts as a start)
    "{%- set tlc = as_timestamp(this.last_changed, 0) if this is defined and this.last_changed is defined else 0 -%}",
    "{%- set hs = states[started_helper] -%}",
    "{%- set started = ([hs.attributes.timestamp | float(0), as_timestamp(hs.last_changed, 0), tlc] | max) if hs is not none else tlc -%}",
    "{%- set actx = (states.automation | map(attribute='context.id') | list) + (states.script | map(attribute='context.id') | list) -%}",
    "{%- set nowts = as_timestamp(now()) -%}",
    "{%- set lt = as_timestamp(this.attributes.get('last_triggered'), 0) if this is defined and this.attributes is defined and this.attributes.get('last_triggered') else 0 -%}",
    "{%- set pdm = states(delay_helper) | float(5) -%}",
    "{%- set hyst = states(hyst_helper) | float(0.5) -%}",
    "{%- set dflt = states(default_helper) | float(23) -%}",
    "{%- set nrl = states(unreliable_helper) | regex_findall('[a-z_]+[.][a-z0-9_]+') -%}",
    "{%- set home = states.person | rejectattr('entity_id', 'in', label_entities(not_resident_label)) | selectattr('state', 'eq', 'home') | list | count > 0 -%}",
    # step 530 (A3): nobody home = residents exist and none is home (the away pack's own test); the rule never STARTS a heater then
    "{%- set away = (states.person | rejectattr('entity_id', 'in', label_entities(not_resident_label)) | list | count > 0) and not home -%}",
    "{%- set settled = nowts > started + settle_seconds -%}",
    "{%- set pz = namespace(d={}) -%}",
    "{%- for p in states(pauses_helper).split(';') if '=' in p and p.split('=')[1] | is_number -%}{%- set pz.d = dict(pz.d, **{p.split('=')[0]: p.split('=')[1] | float(0)}) -%}{%- endfor -%}",
    "{%- set rtl = label_entities(room_temp_label) -%}{%- set rtd = label_devices(room_temp_label) -%}",   # step 312
    "{%- set out = namespace(rooms=[], incomplete=[], stale=[]) -%}",
    "{%- for a in areas() -%}",
    "{%- set aents = area_entities(a) -%}",
    "{%- set rd = namespace(sw=[], swc=[], c=[], cid=[], m=[], lv={}, p=[], pres=[], tents=[], tv=[], stale=[]) -%}",
    # switches: A (main switch labelled Heater), C (Self-regulating heater), plugs (Manual heater outlets / main switches)
    "{%- for e in aents | select('match', 'switch[.]') if e not in sax and states[e] is not none -%}",
    "{%- set d = device_id(e) -%}" + _ids,
    "{%- set main = e in heat_e or e in sr_e or (d and (states[e].name == (device_attr(d, 'name_by_user') or device_attr(d, 'name')) or states[e].attributes.device_class == 'outlet')) -%}",
    "{%- set is_heat = e in heat_e or (d and d in hn.heat) or (ids.v | select('in', hn.hid) | list | count > 0) -%}",
    "{%- set is_sr = e in sr_e or (d and d in hn.sr) or (ids.v | select('in', hn.sid) | list | count > 0) -%}",
    "{%- set is_man = e in man_e or (d and d in hn.man) or (ids.v | select('in', hn.mid) | list | count > 0) -%}",
    "{%- if main and is_sr and not is_man %}{% set rd.swc = rd.swc + [e] %}{% elif main and is_heat and not is_man %}{% set rd.sw = rd.sw + [e] %}{% endif -%}",
    "{%- if is_man and (e in man_e or states[e].attributes.device_class == 'outlet' or (d and states[e].name == (device_attr(d, 'name_by_user') or device_attr(d, 'name')))) %}{% set rd.p = rd.p + [e] %}{% endif -%}",
    "{%- endfor -%}",
    # B: climate labelled Heater; its power level = a select with an 'off' option on the same device / twin
    "{%- for e in aents | select('match', 'climate[.]') if states[e] is not none -%}",
    "{%- set d = device_id(e) -%}" + _ids,
    "{%- set is_heat = e in heat_e or (d and d in hn.heat) or (ids.v | select('in', hn.hid) | list | count > 0) -%}",
    "{%- set is_man = e in man_e or (d and d in hn.man) or (ids.v | select('in', hn.mid) | list | count > 0) -%}",
    "{%- if is_heat and not is_man %}{% set rd.c = rd.c + [e] %}{% set rd.cid = rd.cid + ids.v + ([d] if d else []) %}{% endif -%}",
    "{%- endfor -%}",
    "{%- for e in aents | select('match', 'select[.]') if states[e] is not none and 'off' in (states[e].attributes.options or []) -%}",
    "{%- set d = device_id(e) -%}" + _ids,
    "{%- if rd.c and (ids.v + ([d] if d else [])) | select('in', rd.cid) | list | count > 0 -%}{%- set opts = states[e].attributes.options | reject('eq', 'off') | list -%}{%- set rd.m = rd.m + [e] -%}{%- set rd.lv = dict(rd.lv, **{e: (default_level if default_level in opts else (opts[(opts | count - 1) // 2] if opts else 'off'))}) -%}{%- endif -%}",
    "{%- endfor -%}",
    "{%- if rd.c %}{% set rd.p = rd.p + rd.sw %}{% set rd.sw = [] %}{% endif -%}",   # with a B heater, plug heaters are its plugs (only ON)
    "{%- set rd.p = rd.p | unique | list -%}",
    "{%- for e in aents | select('match', 'binary_sensor[.]') if states[e] is not none and states[e].attributes.device_class in presence_classes -%}{%- set rd.pres = rd.pres + [e] -%}{%- endfor -%}",
    # step 312: room sensors = those labelled Room temperature, else the area's temperature sensors that are no fridge / boiler /
    # water probe (never the heater's own); only readings reported within stale_hours count (a stuck sensor never heats)
    "{%- set tc = namespace(l=[], n=[]) -%}",
    "{%- for e in aents | select('match', 'sensor[.]') if states[e] is not none and states[e].attributes.device_class == 'temperature' -%}",
    "{%- set d = device_id(e) -%}" + _ids,
    "{%- if not (d and (d in hn.heat or d in hn.sr or d in hn.man)) and ids.v | select('in', hn.hid + hn.sid + hn.mid) | list | count == 0 -%}",
    "{%- set words = (e ~ ' ' ~ states[e].name ~ ' ' ~ ((device_attr(d, 'name_by_user') or '') if d else '') ~ ' ' ~ ((device_attr(d, 'name') or '') if d else '') ~ ' ' ~ ((device_attr(d, 'model') or '') if d else '')) | lower -%}",
    "{%- if e in rtl or (d and d in rtd) %}{% set tc.l = tc.l + [e] %}{% elif words | regex_findall(not_room_temp_words) | count == 0 %}{% set tc.n = tc.n + [e] %}{% endif -%}",
    "{%- endif -%}",
    "{%- endfor -%}",
    "{%- set rd.tents = tc.l if tc.l else tc.n -%}",
    "{%- for e in rd.tents if e not in nrl and states[e].state | is_number -%}",
    "{%- if nowts - as_timestamp(states[e].last_reported, 0) <= stale_hours * 3600 %}{% set rd.tv = rd.tv + [states[e].state | float] %}{% else %}{% set rd.stale = rd.stale + [e] %}{% endif -%}",
    "{%- endfor -%}",
    "{%- set has_ab = (rd.sw + rd.c) | count > 0 -%}{%- set has_c = rd.swc | count > 0 -%}",
    "{%- if has_ab or has_c -%}",
    "{%- set miss = ([] if rd.pres else ['a presence sensor']) + ([] if (rd.tents or not has_ab) else ['a temperature sensor']) -%}",
    "{%- if miss -%}{%- set out.incomplete = out.incomplete + [{'a': a, 'name': area_name(a), 'missing': miss}] -%}{%- endif -%}",
    "{%- if rd.stale -%}{%- set out.stale = out.stale + [{'a': a, 'name': area_name(a), 'sensors': rd.stale, 'fresh': rd.tv | count}] -%}{%- endif -%}",
    "{%- set gated = label_entities(room_switch_prefix ~ a) | select('is_state', 'off') | list | count > 0 -%}",
    "{%- if rd.pres and not gated and (has_c or rd.tents) -%}",
    "{%- set ab_ok = has_ab and rd.tents | count > 0 -%}",
    "{%- set temp = ((rd.tv | sum) / (rd.tv | count)) | round(2) if rd.tv | count > 0 else none -%}",
    "{%- set night = aents | select('match', 'input_boolean[.]') | select('in', label_entities(night_label)) | select('is_state', 'on') | list | count > 0 -%}",
    # step 340: a presence sensor that has been "on" for more than stuck_minutes with no other activity in the room is stuck: the
    # room counts as empty until it changes again. Other activity = another motion / presence sensor of the room that is on or
    # changed within stuck_minutes, a door / window that changed in that time, a light or switch changed by hand (no automation /
    # script behind it) in that time.
    STUCK,
    "{%- set present = rd.pres | select('is_state', 'on') | reject('in', sk.l) | list | count > 0 -%}",
    # step 430 rule A: occupied only when a resident is placed here, or the sensor is fresh, or no resident is placed in another occupied room
    "{%- set fresh_on = rd.pres | select('is_state', 'on') | reject('in', osk.l) | list | count > 0 -%}",
    "{%- set present = present and (pn.here or fresh_on or not pn_els) -%}",
    SEEN,
    "{%- set pt = namespace(long=false, empty=true) -%}"
    # 2026-11-25 (live first): an area label 'Heating starts after N min' overrides the presence-before-start helper for that
    # room (0 = at once, e.g. a bathroom)
    "{%- set pdn = namespace(v=pdm) -%}{%- for l in labels(a) -%}{%- set pm = (label_name(l) or '') | lower | regex_findall('heating starts after ([0-9]+) min') -%}{%- if pm %}{% set pdn.v = pm[0] | float(pdm) %}{% endif -%}{%- endfor -%}",
    "{%- for e in rd.pres -%}{%- set s = states[e] -%}{%- if s.state == 'on' and e not in dbt.l and nowts - as_timestamp(s.last_changed) >= pdn.v * 60 - 5 %}{% set pt.long = true %}{% endif -%}{%- if (s.state == 'on' and e not in sk.l) or nowts - as_timestamp(s.last_changed) < empty_minutes * 60 %}{% set pt.empty = false %}{% endif -%}{%- endfor -%}",
    # step 430: night mode = no heating in that room (the owner: the heater stays off until morning)
    # step 440: a heater switched ON by hand = the room follows its temperature goal for pause_minutes, also with nobody seen
    # (stored as a negative time in the pauses helper); a hand OFF stays a pause
    # step 530: at night a heater switched ON by hand since night mode began keeps the room goal until night mode ends (before it was
    # put out again within a minute); the safety stop at the target stays
    "{%- set nsn = namespace(v=0) -%}{%- for e in aents | select('match', 'input_boolean[.]') | select('in', label_entities(night_label)) | select('is_state', 'on') -%}{%- set nsn.v = [nsn.v, as_timestamp(states[e].last_changed, 0)] | max -%}{%- endfor -%}{%- set nstart = nsn.v -%}",
    "{%- set boost = pz.d.get(a, 0) < 0 and (nowts + pz.d.get(a, 0) < pause_minutes * 60 or (night and 0 - pz.d.get(a, 0) > nstart)) -%}",
    "{%- set active = present or boost -%}",
    "{%- set start_ok = pt.long or boost -%}",
    # the room's target: the input_number of the area labelled Heating target, else the default helper
    "{%- set tl = label_entities(target_label) | select('in', aents) | select('match', 'input_number[.]') | list -%}",
    "{%- set target = (states(tl[0]) | float(dflt)) if tl else dflt -%}",
    "{%- set off_from = target -%}{%- set on_below = target - hyst -%}",
    # doors and windows: of the area + labelled affects_heating_<area id> (or named 'Affects heating: <room>'); not heard = open
    "{%- set hop_w = ('affects heating: ' ~ (area_name(a) or a)) | lower -%}{%- set hop = namespace(x=[], o=[]) -%}",
    "{%- for l in labels() if l == affects_prefix ~ a or (label_name(l) or '') | lower == hop_w -%}{%- set hop.x = hop.x + label_entities(l) -%}{%- endfor -%}",
    # step 634: a sensor with the label 'Heating ignores this door' (on the entity or on its device) never counts as open, offline or not
    "{%- set ign = label_entities(ignore_door_label) + (label_devices(ignore_door_label) | map('device_entities') | sum(start=[])) -%}",
    "{%- set hop_in = states.binary_sensor | selectattr('entity_id', 'in', aents + hop.x) | rejectattr('entity_id', 'in', ign) | list -%}",
    "{%- set openings = (hop_in | selectattr('attributes.device_class', 'defined') | selectattr('attributes.device_class', 'in', opening_classes) | list) + (hop_in | selectattr('entity_id', 'in', nrl) | rejectattr('attributes.device_class', 'defined') | list) -%}",
    # step 420: no 'not heard for stale_hours = open' rule (a contact sensor only reports changes, so a door closed for hours
    # looked open); open counts only after door_open_seconds (a door opened and closed again never stops the heater); offline,
    # unknown or a restored (not yet reported) sensor still counts at once
    "{%- for s in openings -%}",
    "{%- if (s.state != 'off' and (s.state != 'on' or nowts - as_timestamp(s.last_changed) >= door_open_seconds)) or s.entity_id in nrl or s.attributes.restored is defined -%}{%- set hop.o = hop.o + [s.entity_id] -%}{%- endif -%}",
    "{%- endfor -%}",
    "{%- set not_closed = hop.o -%}",
    # hand pause
    "{%- set pts = pz.d.get(a, 0) -%}",
    # step 420: a hand change (a login) of the room's target slider after the pause began ends that room's hand pause
    "{%- set tch = tl and states[tl[0]] is not none and states[tl[0]].context.user_id is not none and as_timestamp(states[tl[0]].last_changed) > pts -%}",
    "{%- set paused0 = nowts - pts < pause_minutes * 60 and not tch -%}",
    # step 440: a target change by hand ends the pause for good: the entry is removed from the helper at once (a restart loses the
    # slider's last change and its login, so the pause must not wait for the next look at the slider)
    "{%- set tchc = tch and pts > 0 and nowts - pts < pause_minutes * 60 -%}",
    # step 450: the time of the slider's last change by a login (0: none). A heater change older than that is never recorded as a hand
    # change again (once the target change removed the pause entry, the heater change that made it looked unrecorded)
    "{%- set tcu = as_timestamp(states[tl[0]].last_changed) if (tl and states[tl[0]] is not none and states[tl[0]].context.user_id is not none) else 0 -%}",
    # step 633: the empty time that ends a pause counts from the hand change: empty since the later of the last presence and the hand mark
    "{%- set pclear = paused0 and pt.empty and nowts - (pts | abs) >= empty_minutes * 60 and a in label_areas(pause_empty_label) -%}",
    "{%- set paused = paused0 and not pclear -%}",
    # what the rule wants: A/B by temperature, C by presence (the target an extra limit when a sensor exists)
    # step 340: no restart within min_off_minutes of the rule switching a plug / remote-controlled heater off (a small room with the
    # sensor next to the heater swung 0.6 C in 80 s and the heater cycled every 5 minutes); stopping is never delayed
    "{%- set cool = namespace(v=false) -%}",
    "{%- for e in rd.sw + rd.c if states[e] is not none and states[e].state == 'off' and nowts - as_timestamp(states[e].last_changed) < min_off_minutes * 60 %}{% set cool.v = true %}{% endfor -%}",
    "{%- set warm = namespace(v=false) -%}",
    "{%- for e in rd.sw + rd.c if states[e] is not none and states[e].state in ['on', 'heat'] and nowts - as_timestamp(states[e].last_changed) < min_on_minutes * 60 and states[e].context.user_id is none and (as_timestamp(states[e].last_changed) | int) > (pts | int) %}{% set warm.v = true %}{% endfor -%}",
    "{%- set off_c = not active or temp is none or not_closed | count > 0 or (temp >= off_from and not warm.v) -%}",
    "{%- set want = 'off' if off_c else ('on' if temp < on_below and start_ok and not cool.v and not away else 'keep') -%}",
    "{%- set off_cc = not active or not_closed | count > 0 or (temp is not none and temp >= off_from) -%}",
    "{%- set wantc = 'off' if off_cc else ('on' if start_ok and not away and (temp is none or temp < on_below) else 'keep') -%}",
    # step 430: every presence sensor of the room offline = hold the presence state (no switching by presence; still off at the
    # target); night mode = off
    "{%- set unk = rd.pres | count > 0 and rd.pres | reject('is_state', ['unavailable', 'unknown']) | list | count == 0 -%}",
    "{%- set hold_unk = unk and not present and not_closed | count == 0 -%}",
    "{%- set nh = namespace(v=false) -%}{%- if night and (paused or boost) -%}{%- for e in rd.sw + rd.c if states[e] is not none and (states[e].state in ['on', 'heat'] or states[e].context.user_id is none) %}{% set nh.v = true %}{% endfor -%}{%- endif -%}{%- set want = ('off' if (not_closed | count > 0 or temp is none or temp >= off_from) else ('on' if temp < on_below and not cool.v and not away else 'keep')) if nh.v else 'off' if night else (('off' if (temp is not none and temp >= off_from and not warm.v) else 'keep') if hold_unk else want) -%}",
    "{%- set wantc = ('off' if (not_closed | count > 0 or (temp is not none and temp >= off_from)) else ('on' if (temp is none or temp < on_below) and not away else 'keep')) if nh.v else 'off' if night else (('off' if (temp is not none and temp >= off_from) else 'keep') if hold_unk else wantc) -%}",
    "{%- set want = want if ab_ok else 'none' -%}",
    "{%- set ctrl = (rd.sw + rd.c + rd.m if ab_ok else []) + rd.swc -%}",
    # a change of a controlled heater < hand_window_seconds old that is not ours: hold (never fight a hand change)
    "{%- set hd = namespace(hold=false, mine={}) -%}",
    "{%- for e in ctrl if states[e] is not none -%}",
    "{%- set s = states[e].state -%}{%- set w = wantc if e in rd.swc else want -%}",
    "{%- set match = (w == 'off' and s == 'off') or (w == 'on' and (s == 'on' if e.startswith('switch.') else (s == 'heat' if e.startswith('climate.') else s == rd.lv.get(e)))) -%}",
    "{%- set mine = match and nowts - lt < echo_seconds -%}",
    "{%- set hd.mine = dict(hd.mine, **{e: mine}) -%}",
    "{%- set lc = as_timestamp(states[e].last_changed) -%}",
    "{%- if s not in ['unavailable', 'unknown'] and nowts - lc < hand_window_seconds and lc > started + start_grace_seconds and lc > pts and states[e].context.parent_id is none and states[e].context.id not in actx and (states[e].context.user_id is not none or not mine) %}{% set hd.hold = true %}{% endif -%}",
    "{%- endfor -%}",
    # does any heater differ from the rule?
    "{%- set nd = namespace(n=false) -%}",
    "{%- if ab_ok and rd.sw -%}{%- if (want == 'off' and rd.sw | select('is_state', 'on') | list) or (want == 'on' and rd.sw | select('is_state', 'off') | list) %}{% set nd.n = true %}{% endif -%}{%- endif -%}",
    "{%- if ab_ok and rd.c -%}",
    "{%- set ok = rd.c | reject('is_state', ['heat', 'off']) | list | count == 0 and rd.m | select('is_state', ['unavailable', 'unknown']) | list | count == 0 -%}",
    "{%- if ok and ((want == 'off' and (rd.c | reject('is_state', 'off') | list or rd.m | reject('is_state', 'off') | list)) or (want == 'on' and (rd.c | reject('is_state', 'heat') | list or rd.m | select('is_state', 'off') | list))) %}{% set nd.n = true %}{% endif -%}",
    "{%- if want in ['on', 'off'] and rd.p | select('is_state', 'off') | list %}{% set nd.n = true %}{% endif -%}",
    "{%- endif -%}",
    "{%- if rd.swc -%}{%- if (wantc == 'off' and rd.swc | select('is_state', 'on') | list) or (wantc == 'on' and rd.swc | select('is_state', 'off') | list) %}{% set nd.n = true %}{% endif -%}{%- endif -%}",
    # step 340: a heater switched on by hand is held (the room is paused), but it still goes off once the room reaches its target; a
    # hand turn-off keeps holding it off (the heater is off, so there is nothing for the rule to switch off)
    "{%- set hot = temp is not none and temp >= off_from and (rd.sw + rd.c + rd.swc) | select('is_state', ['on', 'heat']) | list | count > 0 -%}",
    "{%- set need = settled and not hd.hold and (pclear or ((not paused or hot or nh.v) and nd.n)) -%}",
    "{%- set types = (['A'] if ab_ok and rd.sw else []) + (['B'] if ab_ok and rd.c else []) + (['C'] if rd.swc else []) -%}",
    "{%- set out.rooms = out.rooms + [{'a': a, 'name': area_name(a), 'types': types, 'sw': rd.sw if ab_ok else [], 'swc': rd.swc, 'c': rd.c if ab_ok else [], 'm': rd.m if ab_ok else [], 'lv': rd.lv, 'p': rd.p if (ab_ok and rd.c) else [], 'ctrl': ctrl, 'mine': hd.mine, 'temp': temp, 'target': target, 'on_below': on_below, 'want': want, 'wantc': wantc, 'paused': paused, 'pclear': pclear, 'hold': hd.hold, 'need': need, 'night': night, 'not_closed': not_closed, 'present_long': pt.long, 'stuck': sk.l, 'cool': cool.v, 'warm': warm.v, 'hot': hot, 'stale': rd.stale, 'tchc': tchc, 'boost': boost, 'nstart': nstart, 'doubt': dbt.l, 'tcu': tcu}] -%}",
    "{%- endif -%}",
    "{%- endif -%}",
    "{%- endfor -%}",
])

T_RULE = CORE + "{{ out.rooms | selectattr('need') | list | count > 0 or out.rooms | selectattr('tchc') | list | count > 0 }}"
# step 430 (F4): true only while an UNRECORDED hand change exists (newer than its room's pause entry); the rule's own switching never
# masks it (before, any heater change in the last 20 s - also the rule's own - kept the trigger true, so a hand change then was missed)
HAND_COND = ("st.state not in ['unavailable', 'unknown'] and nowts - lc < hand_window_seconds and lc > started + start_grace_seconds and lc > (pr0 | abs) + 1 and lc > r.tcu "
             "and st.context.parent_id is none and st.context.id not in actx and (st.context.user_id is not none or not r.mine.get(e, false))")
T_HAND = CORE + ("{%- set h = namespace(r=false) -%}{%- for r in out.rooms -%}{%- set pr0 = pz.d.get(r.a, 0) -%}"
                 "{%- for e in r.ctrl if states[e] is not none -%}{%- set st = states[e] -%}{%- set lc = as_timestamp(st.last_changed) -%}"
                 "{%- if " + HAND_COND + " %}{% set h.r = true %}{% endif -%}{%- endfor -%}{%- endfor -%}{{ h.r }}")
T_INC_ON = CORE + "{{ out.incomplete | count > 0 }}"
T_INC_OFF = CORE + "{{ out.incomplete | count == 0 }}"
T_STALE_ON = CORE + "{{ out.stale | count > 0 }}"     # step 312
T_STALE_OFF = CORE + "{{ out.stale | count == 0 }}"
PLAN = CORE + (
    "{%- set hand = namespace(l=[], d={}) -%}{%- for r in out.rooms -%}{%- set pr0 = pz.d.get(r.a, 0) -%}{%- for e in r.ctrl if states[e] is not none -%}"
    "{%- set st = states[e] -%}{%- set lc = as_timestamp(st.last_changed) -%}"
    "{%- if r.a not in hand.l and " + HAND_COND + " -%}{%- set hand.l = hand.l + [r.a] -%}{%- set hand.d = dict(hand.d, **{r.a: (lc if st.state == 'off' else 0 - lc)}) -%}{%- endif -%}"
    "{%- endfor -%}{%- endfor -%}"
    "{%- set clear = (out.rooms | selectattr('pclear') | map(attribute='a') | list) + (out.rooms | selectattr('tchc') | map(attribute='a') | list) -%}"
    "{%- set np = namespace(l=[]) -%}"
    "{%- for k, v in pz.d.items() if k not in hand.l and k not in clear and (nowts - (v | abs) < pause_minutes * 60 or (v < 0 and out.rooms | selectattr('a', 'eq', k) | selectattr('night') | selectattr('nstart', 'lt', 0 - v) | list | count > 0)) %}{% set np.l = np.l + [k ~ '=' ~ (v | int)] %}{% endfor -%}"
    "{%- for k in hand.l %}{% set np.l = np.l + [k ~ '=' ~ (hand.d[k] | int)] %}{% endfor -%}"
    "{{ {'rooms': out.rooms, 'incomplete': out.incomplete, 'stale': out.stale, 'hand': hand.l, 'clear': clear, 'pauses_new': np.l | join(';')} }}")


def _sw_block(lst, want, label):
    """A or C: switch only the plugs that differ from what the rule wants."""
    return {"alias": "%s: switch the plug(s) to what the rule wants (only those that differ)" % label,
            "if": [{"condition": "template", "value_template": "{{ repeat.item.%s | count > 0 }}" % lst}],
            "then": [{"choose": [
                {"conditions": [{"condition": "template", "value_template": "{{ repeat.item.%s == 'off' and repeat.item.%s | select('is_state', 'on') | list | count > 0 }}" % (want, lst)}],
                 "sequence": [{"action": "switch.turn_off", "target": {"entity_id": "{{ repeat.item.%s | select('is_state', 'on') | list }}" % lst}, "continue_on_error": True}]},
                {"conditions": [{"condition": "template", "value_template": "{{ repeat.item.%s == 'on' and repeat.item.%s | select('is_state', 'off') | list | count > 0 }}" % (want, lst)}],
                 "sequence": [{"action": "switch.turn_on", "target": {"entity_id": "{{ repeat.item.%s | select('is_state', 'off') | list }}" % lst}, "continue_on_error": True}]}]}]}


_PLUG_ON = {"alias": "The heater's plug(s) on (only ever switched ON, never off)",
            "if": [{"condition": "template", "value_template": "{{ repeat.item.p | select('is_state', 'off') | list | count > 0 }}"}],
            "then": [{"action": "switch.turn_on", "target": {"entity_id": "{{ repeat.item.p | select('is_state', 'off') | list }}"}, "continue_on_error": True},
                     {"delay": {"seconds": 5}}]}
_B_BLOCK = {"alias": "B remote-controlled heater (climate + optional power level; its plug only ever ON)",
            "if": [{"condition": "template", "value_template": "{{ repeat.item.c | count > 0 }}"}],
            "then": [{"choose": [
                {"alias": "OFF: power level off, heater off, the plug stays on",
                 "conditions": [{"condition": "template", "value_template": "{{ repeat.item.want == 'off' }}"}],
                 "sequence": [
                     {"alias": "Power level off (only those not off)", "if": [{"condition": "template", "value_template": "{{ repeat.item.m | reject('is_state', 'off') | list | count > 0 }}"}],
                      "then": [{"action": "select.select_option", "target": {"entity_id": "{{ repeat.item.m | reject('is_state', 'off') | list }}"}, "data": {"option": "off"}, "continue_on_error": True}]},
                     {"alias": "Heater off (only those not off)", "if": [{"condition": "template", "value_template": "{{ repeat.item.c | reject('is_state', 'off') | list | count > 0 }}"}],
                      "then": [{"action": "climate.set_hvac_mode", "target": {"entity_id": "{{ repeat.item.c | reject('is_state', 'off') | list }}"}, "data": {"hvac_mode": "off"}, "continue_on_error": True}]},
                     _PLUG_ON]},
                {"alias": "ON: plug on, heater to heat, the default power level when the level is off (a level chosen earlier is kept)",
                 "conditions": [{"condition": "template", "value_template": "{{ repeat.item.want == 'on' }}"}],
                 "sequence": [
                     _PLUG_ON,
                     {"alias": "Heater to heat (only those not heating)", "if": [{"condition": "template", "value_template": "{{ repeat.item.c | reject('is_state', 'heat') | list | count > 0 }}"}],
                      "then": [{"action": "climate.set_hvac_mode", "target": {"entity_id": "{{ repeat.item.c | reject('is_state', 'heat') | list }}"}, "data": {"hvac_mode": "heat"}, "continue_on_error": True},
                               {"delay": {"seconds": 2}}]},
                     {"alias": "Power level to its default (option 'medium', else the middle option) when it is off",
                      "repeat": {"for_each": "{{ repeat.item.m | select('is_state', 'off') | list }}",
                                 "sequence": [{"action": "select.select_option", "target": {"entity_id": "{{ repeat.item }}"},
                                               "data": {"option": "{{ (plan.rooms | selectattr('m', 'contains', repeat.item) | first).lv[repeat.item] }}"}, "continue_on_error": True}]}}]}]}]}

DESCRIPTION = (
    "Made by JARVIS (Settings > Optional pages > Presence heating); yours to edit. Heats EVERY room (area) that has a heater and a "
    "presence sensor; rooms, heaters and sensors are found live by area and label, so new, renamed or removed rooms and devices "
    "are followed.\n"
    "Heater types per room (label on the entity, its device or the device's twin; never 'Manual heater'): (A) plug heater: a switch "
    "labelled 'Heater' - the plug on/off is the heating; (B) remote-controlled heater: a climate entity labelled 'Heater' - heat/off, "
    "a select with an 'off' option on its device is its power level ('medium' or the middle option when starting from off), the "
    "room's plugs are only ever switched ON; (C) self-regulating heater: a switch labelled 'Self-regulating heater' - switched by "
    "presence only. A and B need a temperature sensor in the room, every type a presence sensor; rooms that lack one are listed in "
    "the notification 'Heating: rooms that need a sensor'.\n"
    "Target: the room's slider '<Room> heating target' (input_number in the room's area with the label 'Heating target'), else "
    "'Heating target (default)'. OFF at the target, ON below target minus 'Heating on margin', in between as it is. A heater only "
    "STARTS after someone has been in the room for 'Heating: presence before start (min)'; OFF at once when the room is empty, a "
    "door/window of the room (or labelled 'Affects heating: <room>') is open for door_open_seconds (offline: at once), or the temperature is "
    "unknown (A/B). The room temperature is the average of the room's sensors labelled 'Room temperature', else of its temperature "
    "sensors that are no fridge / freezer / boiler / water / aquarium probe; a sensor not reported for stale_hours is ignored (all "
    "stale: no temperature, heater OFF) and listed in the notification 'Heating: temperature sensors not heard'. Night mode ('Night mode' on/off helper of the room on): no heating in that room (step 430). An entity "
    "labelled 'Room automation: <room>' that is off makes the rule leave the room alone.\n"
    "A heater changed by hand pauses its room for pause_minutes ('Heating manual pauses'); rooms with the area label 'Heating: "
    "pause ends when empty' end the pause after empty_minutes empty (counted from the hand change: the room is empty since the later of its last presence and the hand change); changing the room's target slider by hand ends its pause. Automations, scripts, the rule's own echo and the first "
    "minutes after a start are no hand. Commands only for heaters that differ from the rule; re-checked every minute.\n"
    "Step 440: a heater switched OFF by hand pauses the room; switched ON by hand, the room follows its temperature goal for "
    "pause_minutes, also with nobody seen; a hand change of the target slider ends the pause for good.\n"
    "Step 430: with 'Where is each person' on, a room is occupied only when its sensor is on AND (a resident is placed there, or the "
    "sensor changed lately, or no resident is placed in another occupied room); a long-'on' sensor is stuck only when no resident is "
    "placed in its room and one is placed elsewhere (or nobody is home) - someone sitting still keeps the heat. Night mode: no heating. "
    "All presence sensors of a room offline: the presence state is held. Every hand change is recorded, also right after the rule's own switch.\n"
    "Step 450: a radar presence sensor (label 'Presence radar' on it or its device, or a device model in radar_models) is only stuck "
    "after radar_stuck_minutes; 'placed in another occupied room' counts once 'Where is each person' is unchanged for "
    "elsewhere_seconds; a presence sensor labelled 'Radar sees <Room>' does not START the heater while that room is in use (or "
    "cleared less than seen_through_minutes ago) and the sensor turned on after it.\n"
    "Night hand-on hold: in night mode a heater switched on by hand (room paused until wake time; heater on, or off because the rule switched it off at the target) keeps being held at the room target until the wake time - the rule switches it off at the target and on again below target minus hysteresis (min_off applies; doors and windows still stop it); then the normal rules resume. A heater switched off by hand at night stays off.")


def trigger_variables(label_ids=None, nr_label="Not resident") -> dict:
    ids = dict(label_ids or {})
    tv = dict(SETTINGS)
    tv.update({"heater_label": ids.get(HEATER[1], HEATER[1]), "manual_label": ids.get(MANUAL[1], MANUAL[1]),
               "sr_label": ids.get(SELF_REG[1], SELF_REG[1]), "target_label": ids.get(TARGET[1], TARGET[1]),
               "night_label": ids.get(NIGHT[1], NIGHT[1]), "room_temp_label": ids.get(ROOM_TEMP[1], ROOM_TEMP[1]),
               "not_room_temp_words": NOT_ROOM_TEMP_WORDS, "pause_empty_label": ids.get(PAUSE_EMPTY[1], PAUSE_EMPTY[1]), "ignore_door_label": ids.get(IGNORE_DOOR[1], IGNORE_DOOR[1]),
               "not_resident_label": nr_label, "affects_prefix": AFFECTS_PREFIX, "room_switch_prefix": ROOM_SWITCH_PREFIX,
               "presence_classes": list(PRESENCE_CLASSES), "opening_classes": list(OPENING_CLASSES),
               "delay_helper": DELAY_HELPER, "hyst_helper": HYST_HELPER, "default_helper": DEFAULT_HELPER,
               "pauses_helper": PAUSES_HELPER, "started_helper": STARTED_HELPER, "unreliable_helper": UNRELIABLE_HELPER,
               "people_helper": PEOPLE_HELPER, "radar_label": ids.get(RADAR[1], RADAR[1]), "radar_models": RADAR_MODELS,
               "sees_prefix": SEES_PREFIX, "sees_name": SEES_NAME})
    return tv


def config(label_ids=None, nr_label="Not resident") -> dict:
    """The one automation, as Home Assistant's automation editor stores it."""
    return {
        "id": AUTO_ID,
        "alias": AUTO_ALIAS,
        "description": DESCRIPTION,
        "mode": "queued",
        "max": 10,
        "max_exceeded": "silent",
        "trigger_variables": trigger_variables(label_ids, nr_label),
        "triggers": [
            {"alias": "A room's heater differs from the rule (presence, doors/windows, temperature, target, night mode, presence time reached)",
             "trigger": "template", "id": "rule", "value_template": T_RULE},
            {"alias": "A room heater or its power level changed (checked below whether by hand)", "trigger": "template", "id": "hand",
             "value_template": T_HAND},
            {"alias": "Every minute: re-check", "trigger": "time_pattern", "minutes": "/1", "id": "recheck"},
            {"alias": "A heater room lacks a sensor", "trigger": "template", "id": "incomplete", "value_template": T_INC_ON},
            {"alias": "No heater room lacks a sensor any more", "trigger": "template", "id": "incomplete", "value_template": T_INC_OFF},
            {"alias": "A room temperature sensor is not heard for stale_hours", "trigger": "template", "id": "incomplete", "value_template": T_STALE_ON},
            {"alias": "Every room temperature sensor reports again", "trigger": "template", "id": "incomplete", "value_template": T_STALE_OFF},
            {"alias": "Home Assistant started", "trigger": "homeassistant", "event": "start", "id": "restart"},
            {"alias": "Automations reloaded", "trigger": "event", "event_type": "automation_reloaded", "id": "restart"},
        ],
        "variables": {"plan": PLAN},
        "conditions": [{"alias": "Only when there is something to do (a real hand change, a room that differs from the rule, or the sensor notification)",
                        "condition": "template",
                        "value_template": "{{ plan.hand | count > 0 or plan['clear'] | count > 0 or trigger.id in ['restart', 'incomplete'] or plan.rooms | selectattr('need') | list | count > 0 }}"}],
        "actions": [
            {"alias": "Notification: heater rooms that need a sensor (or remove it when none)",
             "if": [{"condition": "template", "value_template": "{{ trigger.id in ['restart', 'incomplete'] }}"}],
             "then": [{"if": [{"condition": "template", "value_template": "{{ plan.incomplete | count > 0 }}"}],
                       "then": [{"action": "persistent_notification.create",
                                 "data": {"notification_id": "heating_rooms_incomplete", "title": "Heating: rooms that need a sensor",
                                          "message": "{% for r in plan.incomplete %}- {{ r.name }}: has a heater but needs {{ r.missing | join(' and ') }} - not heated automatically.\n{% endfor %}"}}],
                       "else": [{"action": "persistent_notification.dismiss", "data": {"notification_id": "heating_rooms_incomplete"}}]}]},
            {"alias": "Notification + log: temperature sensors not heard for stale_hours (an old reading never heats; or remove it when none)",
             "if": [{"condition": "template", "value_template": "{{ trigger.id in ['restart', 'incomplete'] }}"}],
             "then": [{"if": [{"condition": "template", "value_template": "{{ plan.stale | count > 0 }}"}],
                       "then": [{"action": "persistent_notification.create",
                                 "data": {"notification_id": "heating_rooms_stale", "title": "Heating: temperature sensors not heard",
                                          "message": "{% for r in plan.stale %}- {{ r.name }}: {{ r.sensors | join(', ') }} not heard for {{ stale_hours }} h - {{ 'heater off (no current temperature)' if r.fresh == 0 else 'ignored, the other sensor(s) used' }}.\n{% endfor %}"}},
                                {"action": "system_log.write",
                                 "data": {"level": "warning", "logger": "custom_components.jarvis.heating",
                                          "message": "Room heating: temperature sensor(s) not heard for {{ stale_hours }} h: {% for r in plan.stale %}{{ r.name }} ({{ r.sensors | join(', ') }}{{ ', heater off' if r.fresh == 0 else '' }}){{ '; ' if not loop.last }}{% endfor %}"},
                                 "continue_on_error": True}],
                       "else": [{"action": "persistent_notification.dismiss", "data": {"notification_id": "heating_rooms_stale"}}]}]},
            {"alias": "Hand change: remember it (pause for that room) and stop",
             "if": [{"condition": "template", "value_template": "{{ plan.hand | count > 0 }}"}],
             "then": [{"action": "input_text.set_value", "target": {"entity_id": PAUSES_HELPER}, "data": {"value": "{{ plan.pauses_new }}"}},
                      {"stop": "Hand change remembered: manual pause"}]},
            {"alias": "The pause ends early in rooms empty for empty_minutes (area label 'Heating: pause ends when empty')",
             "if": [{"condition": "template", "value_template": "{{ plan['clear'] | count > 0 }}"}],
             "then": [{"action": "input_text.set_value", "target": {"entity_id": PAUSES_HELPER}, "data": {"value": "{{ plan.pauses_new }}"}}]},
            {"alias": "Each room whose heater differs from the rule",
             "repeat": {"for_each": "{{ plan.rooms | selectattr('need') | list }}",
                        "sequence": [_sw_block("sw", "want", "A plug heater"), _B_BLOCK, _sw_block("swc", "wantc", "C self-regulating heater")]}},
        ],
        "trace": {"stored_traces": 30},
    }


# ---- step 545: one on/off switch per heater room, with a status text
# The switch is an input_boolean (label "Heater switch") and the text an input_text (label "Heater status"), both in the room's area,
# so the Rooms page shows them under Heaters. ON = keep the room at its target until the switch is turned OFF (the room's pause entry
# is a negative time, the "switched on by hand" mark Room heating already honours; renewed every 10 minutes). OFF = the heater goes
# off and the usual hand pause (room=time) starts. The room list is read live (every input_boolean with the label); a heater is a
# switch or climate of the room carrying the label Heater or Self-regulating heater (entity or device), never Manual heater.
SW_PLAN = "".join([
    "{%- set hl = namespace(l=label_entities(heater_label) + label_entities(sr_label), all=[]) -%}",
    # of a labelled device (or its twin: the same identifier, e.g. local + cloud) only the main switch is a heater (named like the
    # device, or an outlet) or its climate, as in Room heating: never its child lock or other switches
    "{%- set hd = namespace(dev=label_devices(heater_label) + label_devices(sr_label), ids=[]) -%}",
    "{%- for d in hd.dev %}{% set hl.all = hl.all + device_entities(d) %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hd.ids = hd.ids + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- for s in (states.switch | list) + (states.climate | list) if device_id(s.entity_id) -%}{%- set d = device_id(s.entity_id) -%}",
    "{%- set tw = namespace(v=d in hd.dev) -%}{%- for i in device_attr(d, 'identifiers') or [] if i[1] in hd.ids %}{% set tw.v = true %}{% endfor -%}",
    "{%- if tw.v %}{% set hl.all = hl.all + device_entities(d) %}{% endif -%}",
    "{%- if tw.v and (s.domain == 'climate' or s.name == (device_attr(d, 'name_by_user') or device_attr(d, 'name')) or s.attributes.device_class == 'outlet') %}{% set hl.l = hl.l + [s.entity_id] %}{% endif -%}{%- endfor -%}",
    "{%- set ml = label_entities(manual_label) -%}{%- set rtl = label_entities(room_temp_label) -%}",
    "{%- set dflt = states(default_helper) | float(23) -%}{%- set hyst = states(hyst_helper) | float(0.5) -%}",
    "{%- set out = namespace(l=[]) -%}",
    "{%- for s in label_entities(switch_label) -%}",
    "{%- set a = area_id(s) -%}",
    "{%- if a -%}",
    "{%- set aents = area_entities(a) -%}{%- set son = is_state(s, 'on') -%}",
    "{%- set st = label_entities(status_label) | select('in', aents) | list -%}",
    "{%- set rec = states(st[0]) if st else '' -%}{%- set rec = '' if rec in ['unknown', 'unavailable'] else rec -%}",
    "{%- set hs = namespace(l=[], on=[]) -%}",
    "{%- for e in aents | select('match', '(switch|climate)[.]') if e in hl.l and e not in ml -%}{%- set hs.l = hs.l + [e] -%}",
    "{%- if states(e) in ['on', 'heat'] %}{% set hs.on = hs.on + [e] %}{% endif -%}{%- endfor -%}",
    "{%- set tl = aents | select('match', 'sensor[.]') | select('is_state_attr', 'device_class', 'temperature') | reject('in', hl.l + hl.all) | list -%}",
    "{%- set tc = tl | select('in', rtl) | list -%}{%- set tl = tc if tc else tl -%}",
    "{%- set tv = namespace(l=[]) -%}{%- for e in tl if states(e) | is_number %}{% set tv.l = tv.l + [states(e) | float] %}{% endfor -%}",
    "{%- set temp = (tv.l | sum) / (tv.l | count) if tv.l else none -%}",
    "{%- set tg = label_entities(target_label) | select('in', aents) | select('match', 'input_number[.]') | list -%}",
    "{%- set goal = (states(tg[0]) | float(dflt)) if tg else dflt -%}",
    "{%- set status = '" + STATUS_OFF + "' if not son else ('On - " + STATUS_WORDS["heating"] + "' if hs.on else ('On - " + STATUS_WORDS["reached"]
    + "' if temp is not none and temp >= goal - hyst else 'On - " + STATUS_WORDS["waiting"] + "')) -%}",
    "{%- set out.l = out.l + [{'a': a, 'sw': s, 'on': son, 'st': st[0] if st else '', 'rec': rec, 'heaters': hs.l, 'heating': hs.on, 'status': status, "
    "'flip': rec != '' and rec.startswith('On') != son}] -%}",
    "{%- endif -%}{%- endfor -%}{{ out.l }}",
])
# a switch turned over since the text last said so (an empty text: only written, never acted on, so a new room or a restart does nothing)
T_SW = "".join([
    "{%- set ns = namespace(x=false) -%}",
    "{%- for s in label_entities(switch_label) -%}{%- set a = area_id(s) -%}{%- set son = is_state(s, 'on') -%}",
    "{%- if a -%}{%- for t in label_entities(status_label) if t in area_entities(a) and states(t) not in ['', 'unknown', 'unavailable'] "
    "and states(t).startswith('On') != son -%}{%- set ns.x = true -%}{%- endfor -%}{%- endif -%}{%- endfor -%}{{ ns.x }}",
])


def _pause_value(room, stamp) -> str:
    """The pauses helper with the room's entry replaced by room=stamp (a Jinja template; room, stamp are Jinja expressions)."""
    return ("{%% set ns = namespace(l=[]) %%}{%% for p in states('%s').split(';') if '=' in p and p.split('=')[0] != %s %%}"
            "{%% set ns.l = ns.l + [p] %%}{%% endfor %%}{{ (ns.l + [%s ~ '=' ~ (%s)]) | join(';') }}") % (PAUSES_HELPER, room, room, stamp)


def switches_config(label_ids=None) -> dict:
    """Step 545: the one automation behind the heater switches, as Home Assistant's automation editor stores it."""
    ids = dict(label_ids or {})
    tv = {"heater_label": ids.get(HEATER[1], HEATER[1]), "sr_label": ids.get(SELF_REG[1], SELF_REG[1]),
          "manual_label": ids.get(MANUAL[1], MANUAL[1]), "target_label": ids.get(TARGET[1], TARGET[1]),
          "room_temp_label": ids.get(ROOM_TEMP[1], ROOM_TEMP[1]), "switch_label": ids.get(SWITCH[1], SWITCH[1]),
          "status_label": ids.get(STATUS[1], STATUS[1]), "default_helper": DEFAULT_HELPER, "hyst_helper": HYST_HELPER}
    pauses = {"action": "input_text.set_value", "target": {"entity_id": PAUSES_HELPER}}
    return {
        "id": SW_AUTO_ID,
        "alias": SW_AUTO_ALIAS,
        "description": "Made by JARVIS (Settings > Optional pages > Presence heating); yours to edit. Every heater room has an on/off switch "
                       "(input_boolean with the label 'Heater switch') and a status text (input_text with the label 'Heater status': On - heating / "
                       "On - target reached / On - waiting / Off). Switch ON: the room is marked 'switched on by hand' in 'Heating manual pauses' "
                       "(room=-time), which makes 'Room heating (all heater rooms)' hold the room at its target, also with nobody in it; the mark "
                       "is renewed every 10 minutes while the switch is on. Switch OFF: the room's heaters go off and the usual hand pause starts "
                       "(room=time). Rooms are found live by label and area.",
        "mode": "queued",
        "max": 10,
        "max_exceeded": "silent",
        "trigger_variables": tv,
        "triggers": [
            {"alias": "A heater switch was turned over since its status text said so", "trigger": "template", "id": "switch", "value_template": T_SW},
            {"alias": "Every minute: renew the marks and refresh the status texts", "trigger": "time_pattern", "minutes": "/1", "id": "tick"},
        ],
        "variables": {"plan": SW_PLAN},
        "actions": [
            {"alias": "Each switch turned over by hand",
             "repeat": {"for_each": "{{ plan | selectattr('flip') | list }}",
                        "sequence": [{"choose": [
                            {"alias": "ON: the room holds its target", "conditions": [{"condition": "template", "value_template": "{{ repeat.item.on }}"}],
                             "sequence": [dict(pauses, data={"value": _pause_value("repeat.item.a", "0 - (now().timestamp() | int)")})]}],
                            "default": [
                                dict(pauses, data={"value": _pause_value("repeat.item.a", "now().timestamp() | int")}),
                                {"alias": "OFF: the room's heaters off (only those on)",
                                 "if": [{"condition": "template", "value_template": "{{ repeat.item.heating | count > 0 }}"}],
                                 "then": [{"action": "homeassistant.turn_off", "target": {"entity_id": "{{ repeat.item.heating }}"}}]},
                                {"delay": {"seconds": 5}},
                                dict(pauses, data={"value": _pause_value("repeat.item.a", "now().timestamp() | int")})]}]}},
            {"alias": "Every 10 minutes: renew the mark of each room switched on",
             "if": [{"condition": "template", "value_template": "{{ trigger.id == 'tick' and now().minute % 10 == 0 and plan | selectattr('on') | list | count > 0 }}"}],
             "then": [dict(pauses, data={"value": "{% set on = plan | selectattr('on') | map(attribute='a') | list %}{% set ns = namespace(l=[]) %}"
                                         "{% for p in states('" + PAUSES_HELPER + "').split(';') if '=' in p and p.split('=')[0] not in on %}{% set ns.l = ns.l + [p] %}{% endfor %}"
                                         "{% for a in on %}{% set ns.l = ns.l + [a ~ '=' ~ (0 - (now().timestamp() | int))] %}{% endfor %}{{ ns.l | join(';') }}"})]},
            {"alias": "Status text of each room (only when it changed)",
             "repeat": {"for_each": "{{ plan | selectattr('st', 'ne', '') | list }}",
                        "sequence": [{"if": [{"condition": "template", "value_template": "{{ repeat.item.status != repeat.item.rec }}"}],
                                      "then": [{"action": "input_text.set_value", "target": {"entity_id": "{{ repeat.item.st }}"},
                                                "data": {"value": "{{ repeat.item.status }}"}}]}]}},
        ],
        "trace": {"stored_traces": 30},
    }


# ---- which rooms get a target slider (pure; home = read_home(hass))
def _labelled(home, label_ids, label) -> bool:
    names = home.get("labels") or {}
    return any(_norm(l) in (label[1], _norm(label[0])) or _norm(names.get(l, "")) == _norm(label[0]) for l in (label_ids or ()))


def _flags(home, eid) -> tuple:
    """(heater, self-regulating, manual) for an entity: its labels, its device's, or a twin device's (a shared identifier)."""
    ents, devs = home.get("entities") or {}, home.get("devices") or {}
    e = ents.get(eid) or {}
    dev = devs.get(e.get("device_id")) or {}
    idents = set(dev.get("identifiers") or ())
    out = []
    for label in (HEATER, SELF_REG, MANUAL):
        hit = _labelled(home, e.get("labels"), label) or _labelled(home, dev.get("labels"), label)
        if not hit and idents:
            hit = any(_labelled(home, d.get("labels"), label) or any(_labelled(home, (ents.get(x) or {}).get("labels"), label)
                                                                   for x in d.get("entities") or ())
                      for k, d in devs.items() if k != e.get("device_id") and idents & set(d.get("identifiers") or ()))
        out.append(bool(hit))
    return tuple(out)


def heater_rooms(home, temperature_needed=False) -> list:
    """The areas with a heater the rule may switch: a switch or climate labelled Heater / Self-regulating heater (entity, device or
    twin), not Manual heater. Step 539: temperature_needed=True leaves out the self-regulating heaters (they need no temperature
    sensor), so the Doctor asks for a sensor only in a room whose heater the rule drives by temperature."""
    out = set()
    for eid, e in (home.get("entities") or {}).items():
        if eid.split(".")[0] not in ("switch", "climate") or not e.get("area_id") or e.get("category"):
            continue
        heat, sr, man = _flags(home, eid)
        if (heat or (sr and eid.startswith("switch.") and not temperature_needed)) and not man:
            out.add(e["area_id"])
    return sorted(a for a in out if a in (home.get("areas") or {}))


def rooms_without_slider(home) -> list:
    """Heater rooms that have no input_number labelled Heating target in their area (they get one)."""
    have = {e.get("area_id") for eid, e in (home.get("entities") or {}).items()
            if eid.startswith("input_number.") and _labelled(home, e.get("labels"), TARGET)}
    return [a for a in heater_rooms(home) if a not in have]


def rooms_without(home, domain, label) -> list:
    """Step 545: heater rooms that have no <domain> entity carrying `label` in their area (they get one)."""
    have = {e.get("area_id") for eid, e in (home.get("entities") or {}).items()
            if eid.startswith(domain + ".") and _labelled(home, e.get("labels"), label)}
    return [a for a in heater_rooms(home) if a not in have]


def switch_data(area_name) -> dict:
    return {"name": "%s heater switch" % area_name, "icon": SWITCH[2]}


def status_data(area_name) -> dict:
    return {"name": "%s heater status" % area_name, "min": 0, "max": 40, "mode": "text", "icon": STATUS[2]}


def slider_data(area_name) -> dict:
    return {"name": "%s heating target" % area_name, "min": TARGET_MIN, "max": TARGET_MAX, "step": TARGET_STEP, "mode": "slider",
            "unit_of_measurement": "°C", "icon": TARGET[2]}


# ---- Home Assistant side
def read_home(hass) -> dict:
    """presence_lighting.read_home + devices {id: {labels, identifiers, entities}} (for the twin of a labelled heater)."""
    from .presence_lighting import read_home as base
    home = base(hass)
    devices = {}
    try:
        from homeassistant.helpers import device_registry as dr
        for d in __import__(__package__ + ".integration_sync", fromlist=["jh_devices"]).jh_devices(dr.async_get(hass)):   # step 536: supported iteration
            devices[d.id] = {"labels": set(getattr(d, "labels", None) or ()),
                             "identifiers": sorted(str(i[1]) for i in (getattr(d, "identifiers", None) or ()) if len(i) > 1),
                             "entities": []}
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS presence heating: devices not read: %s", exc)
    for eid, e in (home.get("entities") or {}).items():
        if e.get("device_id") in devices:
            devices[e["device_id"]]["entities"].append(eid)
    home["devices"] = devices
    return home


def _nr_label(hass) -> str:
    try:
        from .residents import label_name
        return label_name(hass)
    except Exception:  # noqa: BLE001
        return "Not resident"


def _label_ids(hass) -> dict:
    return {lab[1]: (ka.ensure_label(hass, lab[0], icon=lab[2], description="JARVIS presence heating") or lab[1]) for lab in LABELS}


async def _configs(hass) -> list:
    # step 600: ONE heating controller replaces Room heating (step 290) and Heater switches (step 545); config() and
    # switches_config() stay here for reference and the older steps' tests, but JARVIS no longer makes them
    from . import heating_controller as hc
    return [hc.config(_label_ids(hass), _nr_label(hass))]


async def _create(hass, domain: str, data: dict):
    """Make a UI helper through Home Assistant's own helper collection; its entity id, or None."""
    from .optional_cleanup import _from_ws
    coll = _from_ws(hass, domain + "/create")
    if coll is None:
        _LOGGER.warning("JARVIS presence heating: the %s helpers were not found; make '%s' in Settings > Helpers", domain, data.get("name"))
        return None
    item = await coll.async_create_item(dict(data))
    from homeassistant.helpers import entity_registry as er
    reg = er.async_get(hass)
    for _ in range(20):   # the entity is added right after the item
        eid = reg.async_get_entity_id(domain, domain, str(item.get("id")))
        if eid:
            return eid
        await asyncio.sleep(0.25)
    return None


async def _set_once(hass, eid, value) -> None:
    try:
        await hass.services.async_call("input_number", "set_value", {"entity_id": eid, "value": value}, blocking=True)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS presence heating: %s not set: %s", eid, exc)


async def _helpers(hass) -> None:
    """The labels and helpers the rule reads (each made once; an existing one is used as it is), and a target slider for every
    heater room that has none. Values are set once, when JARVIS made the helper (no initial value, so yours survive restarts)."""
    ids = _label_ids(hass)
    for eid, data, value in (
            (DELAY_HELPER, {"name": "Heating: presence before start (min)", "min": 0, "max": 30, "step": 1, "mode": "box",
                            "unit_of_measurement": "min", "icon": "mdi:timer-sand"}, DEFAULT_DELAY),
            (HYST_HELPER, {"name": "Heating on margin", "min": 0.1, "max": 3, "step": 0.1, "mode": "box",
                           "unit_of_measurement": "°C", "icon": "mdi:arrow-expand-vertical"}, DEFAULT_HYST),
            (MINRUN_HELPER, {"name": "Heating minimum run (min)", "min": 0, "max": 60, "step": 1, "mode": "box",
                             "unit_of_measurement": "min", "icon": "mdi:timer-play-outline"}, DEFAULT_MINRUN),
            (MINREST_HELPER, {"name": "Heating minimum rest (min)", "min": 0, "max": 60, "step": 1, "mode": "box",
                              "unit_of_measurement": "min", "icon": "mdi:timer-pause-outline"}, DEFAULT_MINREST),
            (DEFAULT_HELPER, {"name": "Heating target (default)", "min": TARGET_MIN, "max": TARGET_MAX, "step": TARGET_STEP,
                              "mode": "slider", "unit_of_measurement": "°C", "icon": TARGET[2]}, DEFAULT_TARGET)):
        fresh = hass.states.get(eid) is None
        made = await ka.ensure_helper(hass, "input_number", eid.split(".", 1)[1], data)
        if made and fresh:
            await _set_once(hass, made, value)
    await ka.ensure_helper(hass, "input_text", PAUSES_HELPER.split(".", 1)[1],
                           {"name": "Heating manual pauses", "min": 0, "max": 255, "mode": "text", "icon": "mdi:hand-back-right"})
    await ka.ensure_helper(hass, "input_text", STARTS_HELPER.split(".", 1)[1],
                           {"name": "Heating controller starts", "min": 0, "max": 255, "mode": "text", "icon": "mdi:timer-play-outline"})
    home = read_home(hass)
    for area in rooms_without_slider(home):
        name = (home["areas"].get(area) or {}).get("name") or area
        try:
            eid = await _create(hass, "input_number", slider_data(name))
            if not eid:
                continue
            from homeassistant.helpers import entity_registry as er
            reg = er.async_get(hass)
            entry = reg.async_get(eid)
            labels = set(getattr(entry, "labels", None) or ()) | {ids.get(TARGET[1]) or TARGET[1]}
            reg.async_update_entity(eid, area_id=area, labels=labels)
            await _set_once(hass, eid, DEFAULT_TARGET)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS presence heating: no target slider for %s: %s", name, exc)
    # step 545: one on/off switch and its status text per heater room (found by label + area id, so a renamed room keeps them)
    for domain, label, data_of in (("input_boolean", SWITCH, switch_data), ("input_text", STATUS, status_data)):
        for area in rooms_without(home, domain, label):
            name = (home["areas"].get(area) or {}).get("name") or area
            try:
                eid = await _create(hass, domain, data_of(name))
                if not eid:
                    continue
                from homeassistant.helpers import entity_registry as er
                reg = er.async_get(hass)
                entry = reg.async_get(eid)
                labels = set(getattr(entry, "labels", None) or ()) | {ids.get(label[1]) or label[1]}
                reg.async_update_entity(eid, area_id=area, labels=labels)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("JARVIS presence heating: no %s for %s: %s", label[0].lower(), name, exc)


def panel_config(hass) -> dict:
    return {"jh_heating_status": dict(PACK.st(hass).get("status") or {})}


async def _retire(hass) -> None:
    """Step 600: once the controller is there, the automations it replaces are switched off once (kept in the file)."""
    if not PACK.enabled(hass):
        return
    try:
        from . import heating_controller as hc
        mem = await PACK.mem(hass)
        if mem.get("retired_600") is None:
            done = await hc.retire(hass, mem)
            if mem.get("retired_600") is not None:
                await PACK.save(hass)
            if done:
                _LOGGER.warning("JARVIS presence heating: the heating controller replaces %s (switched off, kept in automations.yaml)",
                                ", ".join(done))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS presence heating: the replaced automations were not switched off: %s", exc)


async def _upgrade(hass) -> None:
    """Step 602: the heating controller made by an earlier JARVIS gets this version's rules (your variable values stay; the old
    night window "" becomes 23:30 to 07:00). The old version is kept in jarvis/automation_backups."""
    if not PACK.enabled(hass):
        return
    try:
        from . import heating_controller as hc
        await ka.upgrade(hass, await _configs(hass), hc.REV, reset={"night_from": "", "night_to": "", "hand_on_margin": 2})
        await ka.patch_text(hass, [hc.AUTO_ID], hc.CAMERA_PATCH)   # step 621: camera label rule, the rest of an edited controller kept
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS presence heating: the heating controller was not updated: %s", exc)


async def _tiles(hass) -> None:
    """Step 622: one switch per heater room with a status text (heater_tiles.py), only while the option is on."""
    if not PACK.enabled(hass):
        return
    try:
        from . import heater_tiles
        await heater_tiles.async_sync(hass, read_home(hass))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS presence heating: the heater switches were not updated: %s", exc)


async def async_sync(hass) -> dict:
    status = await PACK.sync(hass, _configs, _helpers)
    await _retire(hass)
    await _upgrade(hass)
    await _tiles(hass)
    return status


async def async_switch(hass, on: bool) -> None:
    await PACK.switch(hass, on, _configs, _helpers)
    if on:
        hass.async_create_background_task(_retire_later(hass), "jarvis heating retire")


async def _retire_later(hass) -> None:
    """The sync runs in its own task (and only once Home Assistant has started): try every 10 s for 10 minutes."""
    for _ in range(60):
        await asyncio.sleep(10)
        await _retire(hass)
        mem = await PACK.mem(hass)
        if not PACK.enabled(hass):
            return
        if mem.get("retired_600") is not None and getattr(hass, "is_running", True):
            await _upgrade(hass)   # step 602: the controller made by an earlier JARVIS gets this version's rules at once
            return


DROPS_ENTITY = "sensor.heating_dropouts"   # step 637: the heaters' own drop-outs, attribute drops = {entity: [gone, back]} (memory only, not a helper)
_NOT_STATES = ("unavailable", "unknown")
DROPS_KEEP_S = 3600
DROPS_MAX = 200   # an integration reload drops every switch of the home at once: the heater must still be in the list (about 13 kB, under the 16 kB of the recorder)


def note_dropout(drops: dict, eid: str, old, new, now: float) -> bool:
    """step 637 (pure): update `drops` for one state change of a switch / climate entity; True when it changed. A drop-out is recorded when the
    entity becomes unavailable / unknown (gone = that time, back = 0), its return sets back; entries older than an hour and all but the
    newest DROPS_MAX are dropped. Only the entity's own states count, never another entity of its device."""
    o, n = (old.state if old is not None else None), (new.state if new is not None else None)
    changed = False
    if n in _NOT_STATES and o not in _NOT_STATES:   # also a heater that first appears as unavailable (its device was off at the start)
        drops[eid] = [now, 0]
        changed = True
    elif o in _NOT_STATES and n is not None and n not in _NOT_STATES:
        rec = drops.get(eid)
        drops[eid] = [rec[0] if rec and rec[1] == 0 else now - 1, now]   # - 1: the change itself is a moment older than this note
        changed = True
    if changed:
        for k in [k for k, v in drops.items() if v[1] and now - v[1] > DROPS_KEEP_S]:
            drops.pop(k, None)
        for k in sorted(drops, key=lambda k: drops[k][1] or drops[k][0])[:max(0, len(drops) - DROPS_MAX)]:
            drops.pop(k, None)
    return changed


async def async_setup(hass, entry) -> None:
    await PACK.setup(hass, entry, _configs, _helpers)
    from homeassistant.core import callback
    import time as _time
    drops = {}

    def _write():
        hass.states.async_set(DROPS_ENTITY, str(len(drops)), {"drops": {k: [round(x, 1) for x in v] for k, v in drops.items()}})

    @callback   # Home Assistant refuses an event filter without it (and then this whole option would not start)
    def _drop_filter(data) -> bool:
        return str(data.get("entity_id") or "").startswith(("switch.", "climate."))

    @callback
    def _drop_changed(event):   # the controller may run a moment before this for the same event: its rule also knows the return of a record still open
        try:
            if not PACK.enabled(hass):
                return
            if note_dropout(drops, event.data.get("entity_id"), event.data.get("old_state"), event.data.get("new_state"), _time.time()):
                _write()
        except Exception as exc:  # noqa: BLE001 - never break the event bus
            _LOGGER.debug("JARVIS presence heating: %s", exc)
    entry.async_on_unload(hass.bus.async_listen("state_changed", _drop_changed, event_filter=_drop_filter))
    try:   # what is away right now (a reload of this entry forgets the list), so its return is known too
        if PACK.enabled(hass):
            for st in hass.states.async_all(("switch", "climate")):
                if st.state in _NOT_STATES:
                    note_dropout(drops, st.entity_id, None, st, st.last_changed.timestamp())
        _write()   # also empties a list left by an earlier run
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS presence heating: %s", exc)

    def _drops_gone() -> None:   # step 696: returns nothing. Home Assistant runs a returned value as a task, and async_remove's True broke the reload
        hass.states.async_remove(DROPS_ENTITY)
    entry.async_on_unload(_drops_gone)   # nobody notes a return any more: no open record may stay
    # step 600: an existing install gets the controller at start, then the old ones go off; step 602: a background task (the
    # start never waits for it) that also updates the controller once Home Assistant runs
    entry.async_create_background_task(hass, _retire_later(hass), "jarvis heating retire")   # step 641: ended with the entry (unload / reload)
    from homeassistant.helpers.event import async_track_time_interval
    from datetime import timedelta

    async def run(_now=None):   # a new heater room gets its target slider within 15 minutes (the rule follows it at once)
        if PACK.enabled(hass):
            try:
                await async_sync(hass)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS presence heating not updated: %s", exc)
    entry.async_on_unload(async_track_time_interval(hass, run, timedelta(minutes=15)))
