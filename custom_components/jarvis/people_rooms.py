"""Clean Jarvis step 198: where is each person (JARVIS option "Where is each person", jh_opt_whereis, off by default).

Switching it on makes two helpers (Settings > Devices & services > Helpers, normal helpers you can see and change) and six
ordinary automations (step 420: + the camera person sensor clear; step 470: + the self-healing after a start; label "JARVIS where is each person", yours to read and edit in Settings > Automations; their settings are
their variables):

  * helper "JARVIS people in rooms" (input_text.jarvis_people_in_rooms, up to 255 characters): JSON {"<person id>": "<area id>",
    "_someone": "<area id>,<area id>"}, read by the Residence map (which shows each area's CURRENT name) and by automations of your
    own (area_name(...) gives the name). Step 266: rooms are kept by area id, so renaming a room never loses anyone (a name, as
    older versions stored, is still understood by the map);
  * helper "Home Assistant started" (input_datetime.home_assistant_started), set by "Where is each person: start time";
  * "Where is each person" (jarvis_whereis_rooms) keeps JARVIS people in rooms up to date:
      1. only one resident home: they are in the room where presence was last detected (presence / occupancy / motion sensors
         of the room, not a camera's motion; a room without such a sensor counts while its camera's person detection is fresh).
         Sensor first (2026-11-22): a real presence sensor beats a camera's person detection - a camera-only room places the
         person only when no sensor room was newly occupied within camera_window_seconds (60) of the camera pulse, and a person
         left in a camera-only room after its pulse expired is pulled by the most recent sensor-occupied room;
      2. several residents home: a confident face recognition (event jarvis_face_recognized) or the last device / app / voice use
         of a person places them ("from face" / "from last action" below); a room that empties while exactly one other room
         fills within the move window moves its people there; then every sensor-occupied room with nobody in it pulls the most
         recent mover (a resident whose own room is not sensor-occupied), oldest filled room first - so of two rooms filling
         the earlier one pulls and the other is "someone";
      3. an occupied room with nobody identified is stored as "_someone" (no guessed names); a room a resident just left is not
         counted while its sensor times out, and a camera pulse within camera_window_seconds of a resident's newly occupied
         sensor room is that resident passing, not someone else;
      4. persons who are not home are never in a room; persons with the not-resident label (step 186) are never placed by
         presence, only where they acted in the last act_minutes.
    Restart-safe: nothing is written until grace_seconds after a start, moves only use changes after that; debounced.
  * "Where is each person: from face recognition" (jarvis_whereis_face) and "Where is each person: from last action"
    (jarvis_whereis_action, only persons at home, only device kinds people switch).

  * "Where is each person: camera person sensor stuck" (jarvis_whereis_camera_stuck, step 420): every 5 minutes, a camera's person
    sensor (a binary_sensor of a device that has a camera, its id or name containing person / people / human) that has been "on"
    for stuck_minutes (20) while the same device's motion sensors were quiet for those minutes - or no_motion_minutes (60) when the
    device has no motion sensor - is set back to off by the service jarvis.clear_stuck_sensor (it writes "off" with the attribute
    cleared_stuck; the camera sets it again at its next real detection). Step 440: a camera's motion sensor (motion alarm, cell
    motion) "on" for motion_stuck_minutes (30) is cleared too (after a restart they come back "on" and stay); a camera device whose
    camera entity is switched off (an ONVIF control camera) still counts as a camera, so its motion never places anyone. Some cameras never send the "no person" event, and a
    person sensor stuck "on" placed people and kept rooms occupied; a room's presence radar keeps covering people sitting still.

  * "Where is each person: self-healing after a start" (jarvis_whereis_heal, step 470): heal_delay_seconds (150) after Home Assistant
    started, (a) every ZHA presence radar (binary_sensor, device class occupancy / presence, label "Presence radar" on it or its device,
    or a device model matching radar_models) that has reported nothing since the start (or is unavailable / unknown) and whose device
    has no battery sensor is re-configured with jarvis.zha_reconfigure (the ZHA device page's Reconfigure button); (b) a camera
    person / motion sensor that was restored "on" and has not changed since the start is cleared with jarvis.clear_stuck_sensor;
    (c) one log line (logger custom_components.jarvis.heal) and one notification "Self-healing after start" say what was done
    (nothing done: no notification); (d) a room in night mode (an on/off helper of its area labelled "Night mode" is on) is skipped.

Privacy: the Residence map names a person only for administrators and that person themselves (others see SOMEONE), unless
location sharing is "household"; the not-resident label names its persons for everyone. Every login can read every state in
Home Assistant (a Home Assistant limit), so the helper itself is no secret - like a person's home / away state.

Nothing here names a home, a person or a room: rooms are Home Assistant areas, persons are person entities, read live.
"""
from __future__ import annotations

import logging
import types

from . import kit_automations as ka
from .heating_rooms import RADAR_MODELS

_LOGGER = logging.getLogger(__name__)
ZHA_RECONFIGURE = "zha/devices/reconfigure"

KEY = "jh_opt_whereis"
AUTO_LABEL = "JARVIS where is each person"
ROOMS_HELPER = "input_text.jarvis_people_in_rooms"
STARTED_HELPER = "input_datetime.home_assistant_started"
IDS = ("jarvis_whereis_started", "jarvis_whereis_rooms", "jarvis_whereis_face", "jarvis_whereis_action", "jarvis_whereis_camera_stuck", "jarvis_whereis_heal")
CAMERA_STUCK = {"stuck_minutes": 20, "no_motion_minutes": 60, "motion_stuck_minutes": 30}   # step 420 (+ camera motion, step 440)
SETTINGS = {"grace_seconds": 180, "camera_hold_seconds": 120, "fresh_seconds": 120, "move_before_seconds": 90,
            "move_after_seconds": 60, "act_minutes": 3, "camera_window_seconds": 60, "off_delay_seconds": 45,
            "sealed_seconds": 180}
PACK = ka.Pack(KEY, "jarvis.whereis", AUTO_LABEL, "mdi:account-search", "jh_whereis")
ACTION_DOMAINS = ("light", "switch", "climate", "media_player", "cover", "fan", "scene")

# Step 340: a room counts as empty only after its sensors have been clear for off_delay_seconds (45): a sensor that flickers off and on
# (42 times in 3 hours) no longer rewrites the rooms every minute. The delayed room counts as occupied with timestamp 1 (never as an arrival).
# Step 430: the delayed room keeps its real clear time for rule 3 (a flickering sensor no longer adds / removes "_someone"), and a
# cleared room empties at once (a move) only when the other room filled AFTER the person was placed (a resident who just came from
# the Bedroom is not pulled back and forth by a flickering Hallway sensor).
# The plan: the new value of JARVIS people in rooms (a JSON object, keys sorted), from the live states. Variables: the SETTINGS above and
# not_resident_label.
PLAN = (
    '{%- set t = as_timestamp(now()) -%}\n'
    '{%- set sh = states.input_datetime.home_assistant_started -%}\n'
    '{%- set st = [as_timestamp(sh.state, 0) if sh else 0, as_timestamp(sh.last_changed, 0) if sh else 0] | max -%}\n'
    '{%- set ge = st + grace_seconds -%}\n'
    '{%- set pr = states.input_text.jarvis_people_in_rooms -%}\n'
    "{%- set cur = (pr.state if pr else '{}') | from_json(default={}) -%}\n"
    '{%- set cur = cur if cur is mapping else {} -%}\n'
    '{%- set placed = as_timestamp(pr.last_changed, 0) if pr else 0 -%}\n'
    "{%- set camdevs = " + ka.CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(camera_label | default('Camera')) -%}\n"
    '{%- set ns = namespace(on={}, last={}, cam={}, camlast={}, delayed={}, held={}) -%}\n'
    "{%- for s in states.binary_sensor if s.attributes.device_class in ['presence', 'occupancy', 'motion'] and s.state in ['on', 'off'] and area_id(s.entity_id) -%}\n"
    '{%- set a = area_id(s.entity_id) -%}\n'
    '{%- set lc = as_timestamp(s.last_changed) -%}\n'
    '{%- if device_id(s.entity_id) not in camdevs -%}\n'
    '{%- set ns.last = dict(ns.last, **{a: [ns.last.get(a, 0), lc] | max}) -%}\n'
    "{%- if s.state == 'on' -%}{%- set ns.on = dict(ns.on, **{a: [ns.on.get(a, 0), lc] | max}) -%}{%- elif t - lc < off_delay_seconds -%}{%- set ns.delayed = dict(ns.delayed, **{a: [ns.delayed.get(a, 0), lc] | max}) -%}{%- endif -%}\n"
    "{%- elif 'person' in s.entity_id and lc > ge -%}\n"
    '{%- set ns.camlast = dict(ns.camlast, **{a: [ns.camlast.get(a, 0), lc] | max}) -%}\n'
    '{%- if lc > t - camera_hold_seconds -%}{%- set ns.cam = dict(ns.cam, **{a: [ns.cam.get(a, 0), lc] | max}) -%}{%- endif -%}\n'
    '{%- endif -%}\n'
    '{%- endfor -%}\n'
    # step 340: a room whose sensors went clear less than off_delay_seconds ago still counts as occupied (never as an arrival), unless
    # a sensor of another room turned on shortly before or after that (a move: the emptied room must empty at once)
    '{%- for a, dl in ns.delayed.items() if a not in ns.on -%}\n'
    '{%- set nw = namespace(m=false) -%}{%- for b, ts in ns.on.items() if b != a and ts > dl - move_before_seconds and ts > placed -%}{%- set nw.m = true -%}{%- endfor -%}\n'
    '{%- if not nw.m -%}{%- set ns.on = dict(ns.on, **{a: 1}) -%}{%- set ns.held = dict(ns.held, **{a: dl}) -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{%- set co = namespace(d={}) -%}\n'
    '{%- for a, ts in ns.cam.items() if a not in ns.last -%}{%- set co.d = dict(co.d, **{a: ts}) -%}{%- endfor -%}\n'
    '{%- set occ = namespace(d=dict(ns.on, **co.d)) -%}\n'
    '{%- set nrl = label_entities(not_resident_label) -%}\n'
    '{%- set P = namespace(res=[], act=[]) -%}\n'
    "{%- for p in states.person if p.state == 'home' -%}\n"
    '{%- if p.entity_id in nrl -%}{%- set P.act = P.act + [p.entity_id] -%}{%- else -%}{%- set P.res = P.res + [p.object_id] -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{%- set M = namespace(d={}) -%}\n'
    '{%- for k in P.res if cur.get(k) is string and cur.get(k) | length > 0 -%}{%- set M.d = dict(M.d, **{k: cur[k]}) -%}{%- endfor -%}\n'
    '{%- if P.res | count == 1 -%}\n'
    '{#- 1) only one resident home: the room where presence was last detected; presence sensors first (sensor-first) -#}\n'
    '{%- set k = P.res[0] -%}\n'
    '{%- set c = M.d.get(k) -%}\n'
    '{%- set B = namespace(sa=none, st=0, fs=none, fst=0, ca=none, ct=0, fc=none, fct=0, block=false) -%}\n'
    '{%- for a, ts in ns.on.items() -%}\n'
    '{%- if ts > B.st -%}{%- set B.sa = a -%}{%- set B.st = ts -%}{%- endif -%}\n'
    '{%- if ts > ge and ts > placed and ts > B.fst -%}{%- set B.fs = a -%}{%- set B.fst = ts -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{%- for a, ts in co.d.items() -%}\n'
    '{%- if ts > B.ct -%}{%- set B.ca = a -%}{%- set B.ct = ts -%}{%- endif -%}\n'
    '{%- if ts > ge and ts > placed and ts > B.fct -%}{%- set B.fc = a -%}{%- set B.fct = ts -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{%- for a, ts in ns.on.items() if B.fc and ts > ge and (ts - B.fct) | abs <= camera_window_seconds -%}{%- set B.block = true -%}{%- endfor -%}\n'
    '{%- set cact = ns.camlast.get(c, 0) if c else 0 -%}\n'
    # SEALED ROOM (2026-11-25/26, live first): one resident whose room's own sensor still sees someone, whose room's doors have all
    # been closed for sealed_seconds, and no door anywhere in the home moved in that time, stays in that room: a ghost in another
    # room no longer moves him; walking through any door does (25 Nov: the Hallway's long-closed outer doors kept him 95 s)
    "{%- set S = namespace(v=false) -%}{%- if c and ns.on.get(c, 0) > 1 -%}{%- set ds = states.binary_sensor | selectattr('attributes.device_class', 'defined') | selectattr('attributes.device_class', 'in', ['door', 'opening', 'garage_door']) | selectattr('entity_id', 'in', area_entities(c)) | list -%}"
    "{%- if ds and ds | rejectattr('state', 'eq', 'off') | list | count == 0 and (ds | map(attribute='last_changed') | map('as_timestamp') | max) < t - sealed_seconds"
    " and (states.binary_sensor | selectattr('attributes.device_class', 'defined') | selectattr('attributes.device_class', 'in', ['door', 'opening', 'garage_door']) | map(attribute='last_changed') | map('as_timestamp') | max) < t - sealed_seconds -%}{%- set S.v = true -%}{%- endif -%}{%- endif -%}\n"
    '{%- if S.v -%}{%- elif B.fs -%}{%- set M.d = dict(M.d, **{k: B.fs}) -%}\n'
    '{%- elif B.fc and not B.block -%}{%- set M.d = dict(M.d, **{k: B.fc}) -%}\n'
    '{%- elif not c or c not in occ.d -%}\n'
    '{%- if B.sa and (not c or c in ns.last or B.st >= cact - move_before_seconds) -%}{%- set M.d = dict(M.d, **{k: B.sa}) -%}\n'
    '{%- elif B.ca and (not c or c in ns.last) -%}{%- set M.d = dict(M.d, **{k: B.ca}) -%}\n'
    '{%- endif -%}\n'
    '{%- endif -%}\n'
    '{%- elif P.res | count > 1 -%}\n'
    '{#- 2c) several residents home: a room empties and another fills within the move window -> its people move there -#}\n'
    '{%- for A, offts in ns.last.items() if A not in occ.d and offts > ge and t - offts <= fresh_seconds -%}\n'
    '{%- set W = namespace(k=[], b=[]) -%}\n'
    '{%- for k, v in M.d.items() if v == A -%}{%- set W.k = W.k + [k] -%}{%- endfor -%}\n'
    '{%- for b, ts in ns.on.items() if b != A and ts > ge and ts >= offts - move_before_seconds and ts <= offts + move_after_seconds -%}{%- set W.b = W.b + [b] -%}{%- endfor -%}\n'
    '{%- if W.k and W.b | count == 1 -%}{%- for k in W.k -%}{%- set M.d = dict(M.d, **{k: W.b[0]}) -%}{%- endfor -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{#- 2d) an occupied presence-sensor room with nobody in it pulls the most recent mover (a resident whose own room is not sensor-occupied) -#}\n'
    "{%- for b, ts in ns.on.items() | sort(attribute='1') if ts > ge and b not in (M.d.values() | list) -%}\n"
    '{%- set Q = namespace(k=none, act=0) -%}\n'
    '{%- for k in P.res if M.d.get(k) and M.d.get(k) not in ns.on -%}\n'
    '{%- set act = ns.last.get(M.d[k], 0) if M.d[k] in ns.last else ns.camlast.get(M.d[k], 0) -%}\n'
    '{%- if act > ge and ts >= act - move_before_seconds and act > Q.act -%}{%- set Q.k = k -%}{%- set Q.act = act -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{%- if Q.k -%}{%- set M.d = dict(M.d, **{Q.k: b}) -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    '{%- endif -%}\n'
    '{#- 4) not-resident persons (label not_resident): only where they acted in the last act_minutes -#}\n'
    "{%- for pid in P.act if cur.get(pid.split('.')[1]) -%}\n"
    "{%- set uid = state_attr(pid, 'user_id') -%}\n"
    '{%- set L = namespace(m=0) -%}\n'
    '{%- for s in (states.light | list) + (states.switch | list) + (states.climate | list) + (states.media_player | list) + (states.cover | list) + (states.fan | list) + (states.scene | list) if uid and s.context.user_id == uid -%}{%- set L.m = [L.m, as_timestamp(s.last_changed)] | max -%}{%- endfor -%}\n'
    "{%- if t - L.m <= act_minutes * 60 -%}{%- set M.d = dict(M.d, **{pid.split('.')[1]: cur[pid.split('.')[1]]}) -%}{%- endif -%}\n"
    '{%- endfor -%}\n'
    '{#- 3) occupied rooms with no identified resident -> "someone" (a room a resident just left is not counted while its sensor times out; a camera pulse within camera_window_seconds of a newly occupied sensor room of a resident is that resident passing) -#}\n'
    '{%- set R = namespace(v=[], s=[]) -%}\n'
    '{%- for k in P.res if M.d.get(k) -%}{%- set R.v = R.v + [M.d[k]] -%}{%- endfor -%}\n'
    '{%- for a, ts in occ.d.items() if a not in R.v -%}\n'
    '{%- set tr = namespace(x=false) -%}\n'
    '{%- for b in R.v if b in occ.d and (occ.d[b] if occ.d[b] > 1 else ns.held.get(b, 0)) > ge and t - (occ.d[b] if occ.d[b] > 1 else ns.held.get(b, 0)) <= fresh_seconds and ((occ.d[b] if occ.d[b] > 1 else ns.held.get(b, 0)) > ts or (a not in ns.last and ((occ.d[b] if occ.d[b] > 1 else ns.held.get(b, 0)) - ts) | abs <= camera_window_seconds)) -%}{%- set tr.x = true -%}{%- endfor -%}\n'
    '{%- if not tr.x -%}{%- set R.s = R.s + [a] -%}{%- endif -%}\n'
    '{%- endfor -%}\n'
    "{%- if R.s -%}{%- set M.d = dict(M.d, **{'_someone': R.s | sort | join(',')}) -%}{%- endif -%}\n"
)


_T_DEVS = " + ".join("(states.%s | list)" % d for d in ACTION_DOMAINS)
_T_LAST = ("{%- set users = states.person | map(attribute='attributes.user_id') | select('string') | list -%}"
           "{%- set pn = namespace(m=0, e='') -%}"
           "{%- for s in " + _T_DEVS + " if s.context.user_id is not none and s.context.user_id in users"
           " and as_timestamp(s.last_changed) > pn.m and area_id(s.entity_id) is not none -%}"
           "{%- set pn.m = as_timestamp(s.last_changed) -%}{%- set pn.e = s.entity_id -%}{%- endfor -%}")
TPL_ACTION_TRIGGER = ("{%- set me = this.entity_id if this is defined and this and this.entity_id is defined else '' -%}" + _T_LAST +
                      "{{ pn.m > as_timestamp(state_attr(me, 'last_triggered'), 0) and pn.m > as_timestamp(now()) - 30 }}")
TPL_ACTION_CHANGED = _T_LAST + "{{ pn.e }}"
TPL_PLAN_DIFFERS = PLAN + "{{ (M.d | to_json(sort_keys=True)) != (cur | to_json(sort_keys=True)) and as_timestamp(now()) >= ge }}"
TPL_PLAN_VALUE = PLAN + "{{ M.d | to_json(sort_keys=True) }}"
TPL_SET_ONE = ("{%- set m = states('" + ROOMS_HELPER + "') | from_json(default={}) -%}"
               "{%- set m = m if m is mapping else {} -%}"
               "{{ dict(m, **{pkey: room}) | to_json(sort_keys=True) }}")


def started_config() -> dict:
    return {
        "id": IDS[0],
        "alias": "Where is each person: start time",
        "description": ("Made by JARVIS (Settings > Optional pages > Where is each person); yours to edit. Writes when Home Assistant "
                        "started into the helper '%s', so the room rules wait grace_seconds after a start." % STARTED_HELPER),
        "mode": "single",
        "triggers": [{"trigger": "homeassistant", "event": "start"}],
        "conditions": [],
        "actions": [{"action": "input_datetime.set_datetime", "target": {"entity_id": STARTED_HELPER},
                     "data": {"timestamp": "{{ as_timestamp(now()) }}"}}],
    }


def rooms_config(nr_label="Not resident") -> dict:
    tv = dict(SETTINGS)
    tv["not_resident_label"] = nr_label
    return {
        "id": IDS[1],
        "alias": "Where is each person",
        "description": (
            "Made by JARVIS (Settings > Optional pages > Where is each person); yours to edit. Keeps the helper '%s' (JSON person -> "
            "room, read by the Residence map) up to date: (1) only one resident home -> the room where presence was last detected; "
            "(2) several home -> face recognition or the last device / app / voice use places a person, else a room that empties "
            "while exactly one other room fills within the move window moves its people there, and a sensor room with nobody "
            "in it pulls the most recent mover; a presence sensor beats a camera's person detection (camera_window_seconds); (3) an "
            "occupied room with nobody identified is stored as _someone (no guessed names); (4) persons not home are never in a room, persons with the "
            "not-resident label are never placed by presence (only where they acted in the last act_minutes). Rooms are areas; "
            "sensors are presence / occupancy / motion binary sensors (a camera's motion does not count; a room without a sensor "
            "counts while its camera's person detection is fresh). Nothing is written until grace_seconds after a start." % ROOMS_HELPER),
        "mode": "queued",
        "max": 3,
        "trigger_variables": tv,
        "triggers": [
            {"alias": "The rooms differ from what is stored (10 seconds)", "trigger": "template", "id": "plan",
             "value_template": TPL_PLAN_DIFFERS, "for": {"seconds": 10}},
            {"alias": "Every minute (a change that was missed)", "trigger": "time_pattern", "minutes": "/1", "id": "minute"},
        ],
        "conditions": [{"alias": "The rooms differ from what is stored", "condition": "template", "value_template": TPL_PLAN_DIFFERS}],
        "actions": [{"alias": "Store where each person is", "action": "input_text.set_value", "target": {"entity_id": ROOMS_HELPER},
                     "data": {"value": TPL_PLAN_VALUE}}],
    }


def face_config(nr_label="Not resident") -> dict:
    return {
        "id": IDS[2],
        "alias": "Where is each person: from face recognition",
        "description": ("Made by JARVIS (Settings > Optional pages > Where is each person); yours to edit. A confident face "
                        "recognition of a resident at home (event jarvis_face_recognized; the name is matched to a person's name or "
                        "id) places that person in the camera's room. Never persons with the not-resident label."),
        "mode": "queued",
        "max": 10,
        "trigger_variables": {"not_resident_label": nr_label},
        "triggers": [{"alias": "JARVIS recognised a face", "trigger": "event", "event_type": "jarvis_face_recognized"}],
        "conditions": [],
        "actions": [
            {"variables": {
                "pid": ("{%- set n = (trigger.event.data.name | default('') | string | lower | trim) -%}"
                        "{%- set nrl = label_entities(not_resident_label) -%}{%- set ns = namespace(p='') -%}"
                        "{%- for p in states.person if n and p.state == 'home' and p.entity_id not in nrl"
                        " and ((p.name | lower) == n or p.object_id == (n | slugify)) -%}{%- set ns.p = p.entity_id -%}{%- endfor -%}"
                        "{{ ns.p }}"),
                "room": ("{%- set c = trigger.event.data.camera_entity | default('') | string -%}"
                         "{{ (area_id(c) if c.startswith('camera.') and states[c] is not none else '') or '' }}"),
            }},
            {"alias": "A confident recognition of a resident at home, on a camera with a room", "condition": "template",
             "value_template": ("{{ trigger.event.data.is_confident | default(false) and not (trigger.event.data.is_unknown | "
                                "default(true)) and pid | length > 0 and room | length > 0 }}")},
            {"variables": {"pkey": "{{ pid.split('.')[1] }}"}},
            {"alias": "Place the person in the camera's room", "action": "input_text.set_value", "target": {"entity_id": ROOMS_HELPER},
             "data": {"value": TPL_SET_ONE}},
        ],
    }


def action_config() -> dict:
    return {
        "id": IDS[3],
        "alias": "Where is each person: from last action",
        "description": ("Made by JARVIS (Settings > Optional pages > Where is each person); yours to edit. A person with a login "
                        "switches a lamp, switch, heater, media player, cover, fan or scene that has a room (app, dashboard, JARVIS): "
                        "that person is placed in the device's room, only while they are home. A switch pressed on the device itself "
                        "carries no login and is ignored. Only these device kinds are watched; new devices and people by themselves."),
        "mode": "queued",
        "max": 10,
        "triggers": [{"alias": "A person with a login switched a device with a room", "trigger": "template",
                      "value_template": TPL_ACTION_TRIGGER}],
        "conditions": [],
        "actions": [
            {"variables": {"changed": TPL_ACTION_CHANGED}},
            {"variables": {"uid": "{{ states[changed].context.user_id if changed and states[changed] is not none else none }}"}},
            {"alias": "The person is at home and the device has a room", "condition": "template",
             "value_template": ("{{ uid is not none and area_id(changed) is not none and (states.person | "
                                "selectattr('attributes.user_id', 'eq', uid) | map(attribute='state') | first | default('')) == 'home' }}")},
            {"variables": {"pkey": "{{ (states.person | selectattr('attributes.user_id', 'eq', uid) | first).object_id }}",
                           "room": "{{ area_id(changed) }}"}},
            {"action": "input_text.set_value", "target": {"entity_id": ROOMS_HELPER}, "data": {"value": TPL_SET_ONE}},
        ],
    }


# Step 420: the camera person sensors stuck "on" now (variables stuck_minutes, no_motion_minutes): a binary_sensor whose id or name has
# person / people / human, of a device that has a camera entity; on for stuck_minutes while the device's motion sensors were quiet as
# long (no motion sensor on the device: no_motion_minutes).
TPL_CAMERA_STUCK = (
    "{%- set nowts = as_timestamp(now()) -%}{%- set out = namespace(l=[]) -%}"
    "{%- set camdevs = " + ka.CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(camera_label | default('Camera')) -%}"
    "{%- for d in camdevs -%}{%- set ents = device_entities(d) | select('match', 'binary_sensor[.]') | list -%}"
    "{%- set motion = ents | select('is_state_attr', 'device_class', 'motion') | list -%}"
    "{%- for e in ents if states[e] is not none and states[e].state == 'on' and e not in motion"
    " and (e ~ ' ' ~ (states[e].name | lower)) is search('person|people|human') -%}"
    "{%- set q = namespace(t=0, any=false) -%}"
    "{%- for o in motion if states[o] is not none and states[o].state in ['on', 'off'] -%}{%- set q.any = true -%}"
    "{%- set q.t = nowts if states[o].state == 'on' else [q.t, as_timestamp(states[o].last_changed)] | max -%}{%- endfor -%}"
    "{%- set onfor = nowts - as_timestamp(states[e].last_changed) -%}"
    "{%- if (q.any and onfor >= stuck_minutes * 60 and nowts - q.t >= stuck_minutes * 60) or (not q.any and onfor >= no_motion_minutes * 60) -%}"
    "{%- set out.l = out.l + [e] -%}{%- endif -%}{%- endfor -%}"
    "{%- for o in motion if states[o] is not none and states[o].state == 'on' and nowts - as_timestamp(states[o].last_changed) >= motion_stuck_minutes * 60 -%}"
    "{%- set out.l = out.l + [o] -%}{%- endfor -%}{%- endfor -%}{{ out.l }}")


def camera_stuck_config() -> dict:
    return {
        "id": IDS[4],
        "alias": "Where is each person: camera person sensor stuck",
        "description": ("Made by JARVIS (Settings > Optional pages > Where is each person); yours to edit. Every 5 minutes: a camera's "
                        "person sensor that is 'on' for stuck_minutes while the camera's motion sensors were quiet as long (a camera "
                        "without motion sensors: no_motion_minutes) is set back to off with jarvis.clear_stuck_sensor; the camera sets "
                        "it again at its next real detection."),
        "mode": "single",
        "trigger_variables": dict(CAMERA_STUCK),
        "triggers": [{"alias": "Every 5 minutes", "trigger": "time_pattern", "minutes": "/5"}],
        "conditions": [],
        "actions": [
            {"variables": {"stuck": TPL_CAMERA_STUCK}},
            {"alias": "Set each stuck person sensor back to off", "repeat": {"for_each": "{{ stuck }}", "sequence": [
                {"action": "jarvis.clear_stuck_sensor", "data": {"entity_id": "{{ repeat.item }}"}}]}},
        ],
    }


# Step 470: self-healing after a start. Variables: heal_delay_seconds (150), radar_label (label id of "Presence radar"), radar_models
# (a regular expression on the lower-cased device model), night_label (label id of "Night mode"). started_ts is the moment the
# automation began (before its delay), so "reported nothing since the start" is measured against it.
HEAL = {"heal_delay_seconds": 150, "radar_label": "presence_radar", "radar_models": RADAR_MODELS, "night_label": "night_mode"}
HEAL_LOG = "custom_components.jarvis.heal"
# a room is in night mode when an on/off helper of its area carries the night label and is on (the rule of presence lighting / heating)
_NIGHT_ROOM = ("{%- macro night(e) -%}{%- set a = area_id(e) -%}"
               "{{ 'y' if a and (area_entities(a) | select('match', 'input_boolean[.]') | select('in', label_entities(night_label))"
               " | select('is_state', 'on') | list | count > 0) else '' }}{%- endmacro -%}")
TPL_HEAL_RADARS = (
    _NIGHT_ROOM +
    "{%- set out = namespace(l=[], seen=[]) -%}"
    "{%- for e in integration_entities('zha') | select('match', 'binary_sensor[.]') | list if states[e] is not none"
    " and states[e].attributes.device_class in ['occupancy', 'presence'] -%}"
    "{%- set d = device_id(e) -%}"
    "{%- set isr = e in label_entities(radar_label) or (d is not none and (d in label_devices(radar_label)"
    " or (device_attr(d, 'model') or '') | lower | regex_findall(radar_models) | count > 0)) -%}"
    "{%- set bat = d is not none and (device_entities(d) | select('match', 'sensor[.]') | select('is_state_attr', 'device_class', 'battery') | list | count > 0) -%}"
    "{%- set quiet = states[e].state in ['unavailable', 'unknown'] or states[e].attributes.restored"
    " or as_timestamp(states[e].last_reported or states[e].last_updated) <= started_ts -%}"
    "{%- if isr and d is not none and not bat and quiet and not night(e) and d not in out.seen -%}"
    "{%- set out.seen = out.seen + [d] -%}{%- set out.l = out.l + [e] -%}{%- endif -%}{%- endfor -%}{{ out.l }}")
TPL_HEAL_CAMERAS = (
    _NIGHT_ROOM +
    "{%- set out = namespace(l=[]) -%}"
    "{%- set camdevs = " + ka.CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(camera_label | default('Camera')) -%}"
    "{%- for d in camdevs -%}{%- for e in device_entities(d) | select('match', 'binary_sensor[.]') | list"
    " if states[e] is not none and states[e].state == 'on' and as_timestamp(states[e].last_changed) <= started_ts"
    " and (states[e].attributes.device_class == 'motion' or (e ~ ' ' ~ (states[e].name | lower)) is search('person|people|human'))"
    " and not night(e) -%}{%- set out.l = out.l + [e] -%}{%- endfor -%}{%- endfor -%}{{ out.l }}")
TPL_HEAL_MESSAGE = (
    "{%- set o = namespace(t=[]) -%}"
    "{%- if radars | count > 0 -%}{%- set n = namespace(l=[]) -%}{%- for e in radars -%}{%- set n.l = n.l + [state_attr(e, 'friendly_name') or e] -%}{%- endfor -%}"
    "{%- set o.t = o.t + ['Presence radar(s) re-configured through ZHA: ' ~ (n.l | join(', '))] -%}{%- endif -%}"
    "{%- if cams | count > 0 -%}{%- set n = namespace(l=[]) -%}{%- for e in cams -%}{%- set n.l = n.l + [state_attr(e, 'friendly_name') or e] -%}{%- endfor -%}"
    "{%- set o.t = o.t + ['Stuck camera sensor(s) cleared: ' ~ (n.l | join(', '))] -%}{%- endif -%}"
    "{{ o.t | join('. ') }}")


def heal_config() -> dict:
    return {
        "id": IDS[5],
        "alias": "Where is each person: self-healing after a start",
        "description": ("Made by JARVIS (Settings > Optional pages > Where is each person); yours to edit. heal_delay_seconds after Home "
                        "Assistant started: a ZHA presence radar (label 'Presence radar' or a device model in radar_models, mains "
                        "powered) that reported nothing since the start is re-configured (jarvis.zha_reconfigure, the device page's "
                        "Reconfigure button), a camera person / motion sensor restored 'on' and unchanged since is set back to off "
                        "(jarvis.clear_stuck_sensor); one log line and one notification say what was done. A room in night mode is skipped."),
        "mode": "single",
        "trigger_variables": dict(HEAL),
        "triggers": [{"trigger": "homeassistant", "event": "start"}],
        "conditions": [],
        "actions": [
            {"variables": {"started_ts": "{{ as_timestamp(now()) }}"}},
            {"alias": "Wait for the devices to report", "delay": {"seconds": "{{ heal_delay_seconds }}"}},
            {"variables": {"radars": TPL_HEAL_RADARS, "cams": TPL_HEAL_CAMERAS}},
            {"alias": "Nothing to heal: stop", "condition": "template", "value_template": "{{ radars | count + cams | count > 0 }}"},
            {"alias": "Re-configure each silent radar", "repeat": {"for_each": "{{ radars }}", "sequence": [
                {"action": "jarvis.zha_reconfigure", "data": {"entity_id": "{{ repeat.item }}"}}]}},
            {"alias": "Set each stuck camera sensor back to off", "repeat": {"for_each": "{{ cams }}", "sequence": [
                {"action": "jarvis.clear_stuck_sensor", "data": {"entity_id": "{{ repeat.item }}"}}]}},
            {"variables": {"healed": TPL_HEAL_MESSAGE}},
            {"action": "system_log.write", "data": {"message": "Self-healing after start: {{ healed }}", "level": "info", "logger": HEAL_LOG}},
            {"action": "persistent_notification.create", "data": {"title": "Self-healing after start", "message": "{{ healed }}",
                                                                    "notification_id": "jarvis_self_heal"}},
        ],
    }


def configs(nr_label="Not resident") -> list:
    return [started_config(), rooms_config(nr_label), face_config(nr_label), action_config(), camera_stuck_config(), heal_config()]


def _may_clear(eid, st) -> bool:
    """Step 645: only a motion, occupancy or presence sensor may be set back to off; a camera's person sensor that has no device class
    counts when its id or name says person / people / human (what the stuck-sensor rule looks for)."""
    cls = (getattr(st, "attributes", None) or {}).get("device_class")
    if cls in ("motion", "occupancy", "presence"):
        return True
    name = ("%s %s" % (eid, (getattr(st, "attributes", None) or {}).get("friendly_name") or "")).lower()
    return not cls and any(w in name for w in ("person", "people", "human"))


def clear_stuck(hass, entity_ids, context=None) -> list:
    """Step 420: write 'off' for each binary_sensor in entity_ids that is 'on' now (its attributes kept, plus cleared_stuck: true).
    The integration overwrites it at its next real update. Returns the entity ids that were cleared."""
    done = []
    for eid in ([entity_ids] if isinstance(entity_ids, str) else list(entity_ids or [])):
        eid = str(eid).strip()
        if not eid.startswith("binary_sensor."):
            continue
        st = hass.states.get(eid)
        if st is None or st.state != "on":
            continue
        if not _may_clear(eid, st):   # step 645: never a smoke, leak, door or alarm sensor
            _LOGGER.info("JARVIS: %s is no motion / occupancy / presence sensor: not cleared", eid)
            continue
        attrs = dict(st.attributes)
        attrs["cleared_stuck"] = True
        hass.states.async_set(eid, "off", attrs, context=context)
        done.append(eid)
    if done:
        _LOGGER.info("JARVIS: stuck sensor(s) set back to off: %s", ", ".join(done))
    return done


class _QuietConnection:
    """Stands in for a websocket connection when a handler is called from inside the integration: an administrator, and every
    message it would send to a browser is dropped."""
    def __init__(self):
        self.user = types.SimpleNamespace(is_admin=True, id="jarvis", name="JARVIS")
        self.supported_features = {}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


def _zha_ieee(hass, entity_id=None, device_id=None):
    """The ZHA address (IEEE) of an entity's or a device's device, from the device registry's ("zha", <ieee>) identifier."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    if not device_id and entity_id:
        ent = er.async_get(hass).async_get(str(entity_id))
        device_id = ent.device_id if ent else None
    dev = dr.async_get(hass).async_get(device_id) if device_id else None
    for dom, ident in (dev.identifiers if dev else ()):
        if dom == "zha":
            return str(ident)
    return None


def zha_reconfigure(hass, entity_id=None, device_id=None):
    """Step 470: what the ZHA device page's Reconfigure button does, for one entity or device. It calls ZHA's own websocket command
    handler (zha/devices/reconfigure with the device's IEEE) found in Home Assistant's websocket registry, so nothing of ZHA is
    copied here. It never raises: with ZHA not loaded, a device that is not a ZHA device, or a Home Assistant without that command it
    writes one log line and returns None. Returns the IEEE it asked ZHA to reconfigure. (UNVERIFIED against a real ZHA: there is no
    Home Assistant on the build machine.)"""
    try:
        ieee = _zha_ieee(hass, entity_id, device_id)
        if not ieee:
            _LOGGER.info("JARVIS: zha_reconfigure: %s is not a ZHA device", entity_id or device_id)
            return None
        entry = (hass.data.get("websocket_api") or {}).get(ZHA_RECONFIGURE)
        if not entry:
            _LOGGER.info("JARVIS: zha_reconfigure: ZHA is not loaded (no %s command)", ZHA_RECONFIGURE)
            return None
        handler, schema = (entry[0], entry[1]) if isinstance(entry, (tuple, list)) else (entry, None)
        msg = {"id": 1, "type": ZHA_RECONFIGURE, "ieee": ieee}
        if callable(schema):
            msg = schema(msg)   # ZHA's schema turns the text into its own address type
        handler(hass, _QuietConnection(), msg)
        _LOGGER.info("JARVIS: zha_reconfigure: asked ZHA to reconfigure %s (%s)", entity_id or device_id, ieee)
        return ieee
    except Exception as exc:  # noqa: BLE001
        _LOGGER.info("JARVIS: zha_reconfigure failed for %s: %s", entity_id or device_id, exc)
        return None


def _register_service(hass) -> None:
    import voluptuous as vol
    if not hass.services.has_service("jarvis", "clear_stuck_sensor"):
        async def handler(call):
            await ka.check_admin(hass, call)   # step 645: administrators and automations (no login) only
            clear_stuck(hass, call.data.get("entity_id"), call.context)

        hass.services.async_register("jarvis", "clear_stuck_sensor", handler, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA))
    if not hass.services.has_service("jarvis", "zha_reconfigure"):   # step 470
        async def heal_handler(call):
            await ka.check_admin(hass, call)   # step 645
            for key in ("entity_id", "device_id"):
                v = call.data.get(key)
                for one in ([v] if isinstance(v, str) else list(v or [])):
                    zha_reconfigure(hass, **{key: one})

        hass.services.async_register("jarvis", "zha_reconfigure", heal_handler, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA))


def _nr_label(hass) -> str:
    try:
        from .residents import label_name
        return label_name(hass)
    except Exception:  # noqa: BLE001
        return "Not resident"


async def _configs(hass) -> list:
    return configs(_nr_label(hass))


async def _helpers(hass) -> None:
    await ka.ensure_helper(hass, "input_text", "jarvis_people_in_rooms",
                           {"name": "JARVIS people in rooms", "min": 0, "max": 255, "mode": "text", "icon": "mdi:account-search"})
    await ka.ensure_helper(hass, "input_datetime", "home_assistant_started",
                           {"name": "Home Assistant started", "has_date": True, "has_time": True, "icon": "mdi:restart"})


def panel_config(hass) -> dict:
    return {"jh_whereis_status": dict(PACK.st(hass).get("status") or {})}


PEOPLE_REV = 627   # step 627 (tapo_control cameras); step 621: the automations that use the camera expression carry this revision (kit_automations.upgrade)


async def _before(hass) -> None:
    await _helpers(hass)
    try:   # step 621: automations made before this revision get the camera label rule (the old one is kept in jarvis/automation_backups)
        cfgs = [c for c in await _configs(hass) if c["id"] in (IDS[1], IDS[4], IDS[5])]
        await ka.upgrade(hass, cfgs, PEOPLE_REV)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS where is each person: the automations were not updated: %s", exc)


async def async_sync(hass) -> dict:
    return await PACK.sync(hass, _configs, _before)


async def async_switch(hass, on: bool) -> None:
    await PACK.switch(hass, on, _configs, _before)


async def async_setup(hass, entry) -> None:
    try:
        _register_service(hass)   # step 420: jarvis.clear_stuck_sensor (always there; the automation needs the option)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS: clear_stuck_sensor service not registered: %s", exc)
    try:
        ka.setup_camera_label(hass, entry)   # step 621: label "Camera" on every camera device
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS: camera label not set up: %s", exc)
    await PACK.setup(hass, entry, _configs, _before)
