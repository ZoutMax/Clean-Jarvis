"""Clean Jarvis step 600: ONE heating controller (part of the option "Presence heating", jh_opt_heating).

Before this step the heating was spread over several automations that each patched the heaters: "Room heating (all heater rooms)"
(step 290, id room_heating), "Heater switches" (step 545, id jh_heater_switches) and the heater part of the "Good night" script
(step 547). On a real home they fought each other (a keep-warm mark renewed after a hand OFF, a night hold that switched a heater
on again, Good night's "deliberate off" pause that kept the room from heating the next evening). Step 600 puts every heating
decision in ONE ordinary automation, "Heating controller (all heater rooms)" (id heating_controller), with one decision per room
that its trace shows as text ("why").

Rules (all rooms, heaters and sensors found live by area and label, so a new room works by itself):
  1  keep-warm switch ON (an input_boolean labelled "Heater switch" in the room): the room is kept at its target until the switch
     is turned off;
  2  a heater switched ON by hand: with someone in the room it may run up to target + hand_on_margin (0 C since 2026-12-11: the target) for at most
     pause_minutes (2 h); without presence the normal target is its limit. Switched OFF by hand: never started again by JARVIS
     until a person turns it on again (since 2026-12-14 the pause has no end time: an empty room no longer cancels it; Good night
     resets it); the room's keep-warm switch goes off with it (and a keep-warm switch turned off by hand puts the room's heaters
     off and starts the same pause). At night a hand-on heater with someone in the room keeps its hold (and its keep-warm switch)
     until the room is empty;
  3  a room empty for N minutes (every presence / occupancy / motion sensor of the room clear, camera sensors never count; N from
     the area label "Heater off after N min empty", else empty_off_minutes, 10): heater off, keep-warm switch off, the room's pause
     entry cleared. At night too. The empty time counts from the later of the last presence and the room's hand mark (step 633: a heater
     switched on by hand in a room already empty runs; the mark is cleared only once it is N min old and the room still empty); step 639:
     a heater switched on by hand in a room nobody entered since runs for pause_minutes (120), not N min, and is then handled as usual;
  4  night (a "Night mode" helper of the room or of the home is on, or the time is between night_from and night_to when both are
     set): JARVIS never switches a heater ON. A heater that is on (switched on by hand, or the keep-warm switch) is kept until the
     target or until a door / window opens;
  5  Good night (the script labelled "JARVIS good night", or script.good_night): when it has finished, every heater (switch or
     climate) is off, every keep-warm switch is off and every pause entry is gone;
  6  a door or window of the room open (for door_open_seconds; offline at once) turns the room's heater off; a sensor labelled "Heating ignores this door" (entity or device) is left out (step 634);
  7  "Manual heater" plugs and heaters are never switched (their own thermostat); a remote-controlled heater's plug is only ever
     switched ON (as since step 290);
  8  nobody home: no heater is started (the away pack switches them off, as before).
Kept from steps 290-530: heater types A / B / C, the room temperature (fresh room sensors), the start delay ("Heating: presence
before start (min)" and the area label "Heating starts after N min"), the area label "Heating keeps N min after leaving", the
stuck-sensor and radar rules, "Radar sees <Room>" (trusted again after seen_through_trust_seconds), the radar ghost guard
(a room watched only by radars starts only after an entry signal), the heater blip guard (a sensor that turns on just after a heater
changed is no presence), min on / min off, the room switch "Room automation: <room>" (off = only the target limit), the target
slider change that ends a pause, the notifications for rooms that need a sensor and for stale temperature sensors.

Only rooms that have a heater are scanned (a registry check first), so the trigger does not re-render on every other entity.

Existing installs: JARVIS makes this automation at the next sync (its own id) and then switches the old "Room heating" and "Heater
switches" automations OFF once (they stay in the file, untouched, so a hand-edited copy is not lost; turn one back on in Settings >
Automations to roll back, after turning the controller off). JARVIS never switches them on again.
Nothing here names a home, a person, a room or a device.
"""
from __future__ import annotations

from . import heating_rooms as hr
from . import kit_automations as ka

AUTO_ID = "heating_controller"
AUTO_ALIAS = "Heating controller (all heater rooms)"
RETIRED = (hr.AUTO_ID, hr.SW_AUTO_ID)   # the automations this one replaces (switched off once, never deleted)
GN_LABEL = ("JARVIS good night", "jarvis_good_night")
GN_SCRIPT = "good_night"
REV = 714   # step 714: a hand change writes the room's status text in the same run; step 690: a reconnect is known also when the controller runs before JARVIS noted the return; step 641: the two 255-character helper texts drop rooms that no longer exist and never go over 255; step 639: a hand switch-on in an empty room holds for pause_minutes (120), then as usual; step 638: a thermometer without a number keeps the heater as it is for blind_off_minutes, then off; step 637: a heater back from unavailable (JARVIS records the heater's own drop-outs) is no hand change; step 636: the controller's own start is never a hand switch-on (its start record counts); step 634: label 'Heating ignores this door' (inside doors never stop a heater), status 'On/Auto - door open'; step 633: a hand mark (on or off) ends by an empty room only when the mark itself is N min old (empty counts from the hand change); step 632: people_helper robustness (a user variable); step 630: "Heater on after N min present" (area label) = the per-room stay before an automatic start; step 629: the minimum-run hold reads the controller's own start record (helper "Heating controller starts"); step 627: camera platforms list (tapo_control); step 626: minimum run / rest helpers; step 602: the revision of this automation (kit_automations.upgrade); 625: empty delay 5 min for radar rooms; 624: ONE plan template per run (Good night reuses it); 622: the live rules of 10-20 Dec 2026 (hand OFF holds until a person turns it on, night hand-on hold, 'Auto - ...' status)

SETTINGS = dict(hr.SETTINGS)
SETTINGS.update({"hand_on_margin": 0, "empty_off_minutes": 10, "seen_through_trust_seconds": 60, "entry_seconds": 120,
                 "heater_blip_seconds": 60, "night_from": "23:30", "night_to": "07:00",
                 "blind_off_minutes": 120, "hand_on_hours": 12,
                 "empty_off_radar_minutes": 5})   # step 602; 625
SETTINGS.pop("min_off_minutes", None)   # step 626: the rest time is the number helper "Heating minimum rest (min)"
SETTINGS.pop("empty_minutes", None)   # step 450's pause-ends-when-empty time: rule 3 (empty N min) replaces it


def _reconnect() -> str:
    """step 637: sets rc.v when the heater `e` (change time `lc`) itself was unavailable / unknown and this change is its return or follows
    the return within RECON_AFTER_S seconds (hr.DROPS_ENTITY: what JARVIS saw of the heater's own states). No such record = never a reconnect.
    A record still open (return 0) while the heater has a state again = this very change is the return: Home Assistant may run the controller a
    millisecond before JARVIS notes it (seen on a test home). - 1: the noted times are rounded and a moment later than the change."""
    d = hr.DROPS_ENTITY
    return ("{%- set rc = namespace(v=false) -%}{%- set dre = (states['" + d + "'].attributes.get('drops') or {}).get(e) if states['" + d + "'] is not none else none -%}"
            "{%- if dre and lc >= dre[0] - 1 and (dre[1] == 0 or lc <= dre[1] + " + str(RECON_AFTER_S) + ") %}{% set rc.v = true %}{% endif -%}")

_ids = hr._ids
_CAMD = "camd"
RECON_AFTER_S = 10   # step 637: a change of the heater this many seconds after its own return from unavailable is still the reconnect (it may differ from the state before)
TEXT_MAX = 255   # step 641: the longest text of the two helpers "Heating manual pauses" / "Heating controller starts" (input_text)
OWN_START_S = 120   # step 636: seconds after the controller's start record in which a heater that came on is the controller's own start
# step 621: an installed controller (yours to edit, so it is not replaced by a new revision) gets the camera label rule by an exact text
# replacement of its camera expression (kit_automations.patch_text); the rest of it stays as it is
_CAM_OLD = "(states.camera | map(attribute='entity_id') | list + integration_entities('onvif')) | map('device_id') | reject('none') | unique | list -%}"
CAMERA_PATCH = [("{%- set camd = " + _CAM_OLD, "{%- set camd = " + _CAM_OLD.replace(" -%}", " + label_devices(camera_label | default('Camera')) -%}")),
                ("{%- set camd = " + ka.CAMERA_ENTITIES_ONVIF + " | map('device_id') | reject('none') | unique | list + label_devices(",
                 "{%- set camd = " + ka.CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(")]   # step 627: tapo_control too

# ---- the template: global part
HEAD = "".join([
    "{%- set heat_e = label_entities(heater_label) -%}{%- set man_e = label_entities(manual_label) -%}{%- set sr_e = label_entities(sr_label) -%}",
    "{%- set hn = namespace(heat=label_devices(heater_label), man=label_devices(manual_label), sr=label_devices(sr_label), hid=[], mid=[], sid=[]) -%}",
    "{%- for e in heat_e if device_id(e) %}{% set hn.heat = hn.heat + [device_id(e)] %}{% endfor -%}",
    "{%- for e in man_e if device_id(e) %}{% set hn.man = hn.man + [device_id(e)] %}{% endfor -%}",
    "{%- for e in sr_e if device_id(e) %}{% set hn.sr = hn.sr + [device_id(e)] %}{% endfor -%}",
    "{%- for d in hn.heat %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hn.hid = hn.hid + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- for d in hn.man %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hn.mid = hn.mid + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- for d in hn.sr %}{% for i in device_attr(d, 'identifiers') or [] %}{% set hn.sid = hn.sid + [i[1]] %}{% endfor %}{% endfor -%}",
    "{%- set sax = integration_entities('switch_as_x') -%}",
    "{%- set tlc = as_timestamp(this.last_changed, 0) if this is defined and this.last_changed is defined else 0 -%}",
    "{%- set hs = states[started_helper] -%}",
    "{%- set started = ([hs.attributes.timestamp | float(0), as_timestamp(hs.last_changed, 0), tlc] | max) if hs is not none else tlc -%}",
    "{%- set actx = (states.automation | map(attribute='context.id') | list) + (states.script | map(attribute='context.id') | list) -%}",
    "{%- set nowts = as_timestamp(now()) -%}",
    "{%- set lt = as_timestamp(this.attributes.get('last_triggered'), 0) if this is defined and this.attributes is defined and this.attributes.get('last_triggered') else 0 -%}",
    "{%- set pdm = states(delay_helper) | float(5) -%}{%- set hyst = states(hyst_helper) | float(0.5) -%}{%- set dflt = states(default_helper) | float(23) -%}",
    # step 626: minimum run / rest time of the thermostat cycle (global number helpers; the values below are used when a helper is missing)
    "{%- set mrun = states(minrun_helper) | float(10) -%}{%- set mrest = states(minrest_helper) | float(5) -%}",
    "{%- set nrl = states(unreliable_helper) | regex_findall('[a-z_]+[.][a-z0-9_]+') -%}",
    "{%- set home = states.person | rejectattr('entity_id', 'in', label_entities(not_resident_label)) | selectattr('state', 'eq', 'home') | list | count > 0 -%}",
    "{%- set away = (states.person | rejectattr('entity_id', 'in', label_entities(not_resident_label)) | list | count > 0) and not home -%}",
    "{%- set settled = nowts > started + settle_seconds -%}",
    "{%- set pz = namespace(d={}) -%}",
    "{%- for p in states(pauses_helper).split(';') if '=' in p and p.split('=')[1] | is_number -%}{%- set pz.d = dict(pz.d, **{p.split('=')[0]: p.split('=')[1] | float(0)}) -%}{%- endfor -%}",
    # step 629: the controller's own starts for temperature (room=time), written by the plan when it starts a heater
    "{%- set sz = namespace(d={}) -%}{%- set sz_ok = states[starts_helper] is not none and states(starts_helper) != 'unavailable' -%}",
    "{%- for p in states(starts_helper).split(';') if '=' in p and p.split('=')[1] | is_number -%}{%- set sz.d = dict(sz.d, **{p.split('=')[0]: p.split('=')[1] | float(0)}) -%}{%- endfor -%}",
    "{%- set rtl = label_entities(room_temp_label) -%}{%- set rtd = label_devices(room_temp_label) -%}",
    # camera devices: their motion / person sensors never count as presence (rule 3)
    "{%- set camd = " + ka.CAMERA_ENTITIES + " | map('device_id') | reject('none') | unique | list + label_devices(camera_label | default('Camera')) -%}",
    # keep-warm switches and status texts (step 545 helpers), night helpers
    "{%- set kwall = label_entities(switch_label) | select('match', 'input_boolean[.]') | list -%}",
    "{%- set stall = label_entities(status_label) | select('match', 'input_text[.]') | list -%}",
    "{%- set nall = label_entities(night_label) | select('match', '(input_boolean|switch)[.]') | list -%}",
    # rule 4: night of the home = a Night mode helper anywhere on, or the night_from-night_to window (both set)
    "{%- set gnh = nall | select('is_state', 'on') | list -%}",
    "{%- set hm = now().strftime('%H:%M') -%}",
    "{%- set win = (night_from | string | length == 5 and night_to | string | length == 5) and (((hm >= night_from or hm < night_to) if night_from > night_to else (hm >= night_from and hm < night_to))) -%}",
    "{%- set wst = namespace(v=0) -%}{%- if win -%}{%- set w0 = as_timestamp(now().replace(hour=night_from[:2] | int, minute=night_from[3:] | int, second=0, microsecond=0)) -%}{%- set wst.v = w0 if hm >= night_from else w0 - 86400 -%}{%- endif -%}",
    "{%- set gn0 = namespace(v=0) -%}{%- for e in gnh %}{% set t0 = as_timestamp(states[e].last_changed, 0) %}{% set gn0.v = t0 if gn0.v == 0 else [gn0.v, t0] | min %}{% endfor -%}",
    "{%- set gnight = gnh | count > 0 or win -%}{%- set gnstart = ([gn0.v, wst.v] | select('gt', 0) | list | min) if gnight and ([gn0.v, wst.v] | select('gt', 0) | list) else 0 -%}",
    # the last Good night run (its start .. its end + 5 s): heater / switch changes in it are the script's, never a hand change
    "{%- set gw = namespace(s=0, e=0) -%}{%- for x in (label_entities(gn_label) | select('match', 'script[.]') | list + [gn_script]) | unique if states[x] is not none -%}",
    "{%- set xs = as_timestamp(states[x].attributes.get('last_triggered'), 0) -%}{%- if xs > gw.s %}{% set gw.s = xs %}{% set gw.e = (nowts if states[x].state == 'on' else as_timestamp(states[x].last_changed, 0)) + 5 %}{% endif -%}{%- endfor -%}",
    "{%- set out = namespace(rooms=[], incomplete=[], stale=[], allsw=[], allc=[], allm=[]) -%}",
    # only rooms that have a heater (registry reads only, no state is read for the others: no re-render on their changes)
    "{%- set hra = namespace(l=[]) -%}",
    "{%- for a in areas() -%}{%- set hok = namespace(v=false) -%}",
    "{%- for e in area_entities(a) if not hok.v and ((e.startswith('switch.') and e not in sax) or e.startswith('climate.')) -%}{%- set d = device_id(e) -%}",
    "{%- if e in heat_e or e in sr_e or (d and (d in hn.heat or d in hn.sr)) %}{% set hok.v = true %}"
    "{%- elif d %}{% for i in device_attr(d, 'identifiers') or [] if i[1] in hn.hid or i[1] in hn.sid %}{% set hok.v = true %}{% endfor %}{% endif -%}",
    "{%- endfor -%}{%- if hok.v %}{% set hra.l = hra.l + [a] %}{% endif -%}{%- endfor -%}",
])

# ---- per room: heaters, sensors, temperature (as in step 290-312; presence now also non-camera motion sensors)
DETECT = "".join([
    "{%- for a in hra.l -%}",
    "{%- set aents = area_entities(a) -%}",
    "{%- set rd = namespace(sw=[], swc=[], c=[], cid=[], m=[], lv={}, p=[], pres=[], tents=[], tv=[], stale=[]) -%}",
    "{%- for e in aents | select('match', 'switch[.]') if e not in sax and states[e] is not none -%}",
    "{%- set d = device_id(e) -%}" + _ids,
    "{%- set main = e in heat_e or e in sr_e or (d and (states[e].name == (device_attr(d, 'name_by_user') or device_attr(d, 'name')) or states[e].attributes.device_class == 'outlet')) -%}",
    "{%- set is_heat = e in heat_e or (d and d in hn.heat) or (ids.v | select('in', hn.hid) | list | count > 0) -%}",
    "{%- set is_sr = e in sr_e or (d and d in hn.sr) or (ids.v | select('in', hn.sid) | list | count > 0) -%}",
    "{%- set is_man = e in man_e or (d and d in hn.man) or (ids.v | select('in', hn.mid) | list | count > 0) -%}",
    "{%- if main and is_sr and not is_man %}{% set rd.swc = rd.swc + [e] %}{% elif main and is_heat and not is_man %}{% set rd.sw = rd.sw + [e] %}{% endif -%}",
    "{%- if is_man and (e in man_e or states[e].attributes.device_class == 'outlet' or (d and states[e].name == (device_attr(d, 'name_by_user') or device_attr(d, 'name')))) %}{% set rd.p = rd.p + [e] %}{% endif -%}",
    "{%- endfor -%}",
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
    "{%- set rd.mp = rd.p -%}{%- if rd.c %}{% set rd.p = rd.sw %}{% set rd.sw = [] %}{% else %}{% set rd.p = [] %}{% endif -%}",   # step 602: a Manual heater plug is never switched
    "{%- set rd.p = rd.p | unique | list -%}",
    "{%- set out.allsw = out.allsw + rd.sw + rd.swc -%}{%- set out.allc = out.allc + rd.c -%}{%- set out.allm = out.allm + rd.m -%}",
    # presence = occupancy / presence / motion sensors of the room that are not part of a camera
    "{%- for e in aents | select('match', 'binary_sensor[.]') if (device_id(e) is none or device_id(e) not in camd) and states[e] is not none and states[e].attributes.device_class in presence_classes -%}{%- set rd.pres = rd.pres + [e] -%}{%- endfor -%}",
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
    # step 638: thermometers that are there but give no number (unavailable / unknown / text): how many, and since when the last one died
    "{%- set tdn = namespace(n=0, since=0) -%}{%- for e in rd.tents if e not in nrl and not (states[e].state | is_number) -%}{%- set tdn.n = tdn.n + 1 -%}{%- set tdn.since = [tdn.since, as_timestamp(states[e].last_changed, 0)] | max -%}{%- endfor -%}",
    "{%- set has_ab = (rd.sw + rd.c) | count > 0 -%}{%- set has_c = rd.swc | count > 0 -%}",
    "{%- if has_ab or has_c -%}",
    "{%- set miss = ([] if rd.pres else ['a presence sensor']) + ([] if (rd.tents or not has_ab) else ['a temperature sensor']) -%}",
    "{%- if miss -%}{%- set out.incomplete = out.incomplete + [{'a': a, 'name': area_name(a), 'missing': miss}] -%}{%- endif -%}",
    "{%- if rd.stale -%}{%- set out.stale = out.stale + [{'a': a, 'name': area_name(a), 'sensors': rd.stale, 'fresh': rd.tv | count}] -%}{%- endif -%}",
    "{%- set gated = label_entities(room_switch_prefix ~ a) | select('is_state', 'off') | list | count > 0 -%}",
    "{%- if rd.pres and (has_c or rd.tents) -%}",
    "{%- set ab_ok = has_ab and rd.tents | count > 0 -%}",
    "{%- set temp = ((rd.tv | sum) / (rd.tv | count)) | round(2) if rd.tv | count > 0 else none -%}",
    "{%- set nrh = aents | select('in', nall) | select('is_state', 'on') | list -%}",
    "{%- set night = nrh | count > 0 or gnight -%}",
])

# ---- presence: people, stuck, blip, seen-through, ghost (steps 340-450 + the owner's live audit, read only in heater rooms)
STUCK = hr.STUCK.replace(
    "for o in aents if o != e and states[o] is not none",
    "for o in aents if o != e and o.split('.')[0] in ['binary_sensor', 'light', 'switch'] and states[o] is not none").replace(
    "(states.camera | map(attribute='entity_id') | map('device_id') | reject('none') | list)", _CAMD)
SEEN = hr.SEEN.replace(
    "{%- set camd = states.camera | map(attribute='entity_id') | map('device_id') | reject('none') | list -%}", "").replace(
    "{%- if e not in dbt.l and (", "{%- if e not in dbt.l and nowts - eon < seen_through_trust_seconds and (")
# step 608 (2026-12-12, live): a presence sensor that came on in the restart itself is not a heater blip (every entity changes then)
BLIP = ("{%- set bq = namespace(l=[]) -%}{%- for e in rd.pres if states[e].state == 'on' and as_timestamp(states[e].last_changed) > started + start_grace_seconds -%}{%- set ebl = as_timestamp(states[e].last_changed) -%}"
        "{%- for h in (rd.sw + rd.swc + rd.c + rd.p + rd.mp) | unique if states[h] is not none -%}{%- set dbl = ebl - as_timestamp(states[h].last_changed) -%}"
        "{%- if dbl >= 0 and dbl <= heater_blip_seconds and e not in bq.l %}{% set bq.l = bq.l + [e] %}{% endif -%}{%- endfor -%}{%- endfor -%}")
GHOST = "".join([
    "{%- set gq = namespace(l=[], allr=true) -%}",
    "{%- for e in rd.pres -%}" + hr.IS_RADAR + "{%- if not isr %}{% set gq.allr = false %}{% endif -%}{%- endfor -%}",
    "{%- if gq.allr -%}{%- for e in rd.pres if states[e].state == 'on' -%}{%- set gon = as_timestamp(states[e].last_changed) -%}",
    "{%- set en = namespace(ok=(gon <= started + start_grace_seconds) or (pn.here and pst is not none and as_timestamp(pst.last_changed) <= gon)) -%}",
    "{%- if not en.ok -%}{%- for b in areas() -%}{%- for o in area_entities(b) | select('match', 'binary_sensor[.]') if not en.ok and o != e and (device_id(o) is none or device_id(o) not in camd) and states[o] is not none and states[o].state in ['on', 'off'] -%}",
    "{%- set oc = states[o].attributes.device_class -%}{%- set gsl = as_timestamp(states[o].last_changed) -%}",
    "{%- if oc in opening_classes and b == a and gsl >= gon - entry_seconds and gsl <= gon + 600 %}{% set en.ok = true %}",
    "{%- elif oc in presence_classes and b != a and gsl >= gon - entry_seconds and gsl <= gon + (30 if states[o].state == 'on' else 600) %}{% set en.ok = true %}{% endif -%}",
    "{%- endfor -%}{%- endfor -%}{%- endif -%}",
    "{%- if not en.ok %}{% set gq.l = gq.l + [e] %}{% endif -%}{%- endfor -%}{%- endif -%}",
])
PRESENCE = "".join([
    STUCK, BLIP,
    "{%- set present = rd.pres | select('is_state', 'on') | reject('in', sk.l + bq.l) | list | count > 0 -%}",
    "{%- set fresh_on = rd.pres | select('is_state', 'on') | reject('in', osk.l + bq.l) | list | count > 0 -%}",
    "{%- set present = present and (pn.here or fresh_on or not pn_els) -%}",
    SEEN, GHOST,
    # start delay: the helper, or the area label 'Heating starts after N min'
    # step 630: the same delay, also by the area label 'Heater on after N min present' (a person must stay N min before a heater is STARTED
    # for them; a pass-by starts nothing). Default = the helper (so a home without the label does not change); the new label wins.
    "{%- set pdn = namespace(v=pdm) -%}{%- for l in labels(a) -%}{%- set pm = (label_name(l) or '') | lower | regex_findall('heating starts after ([0-9]+) min') -%}{%- if pm %}{% set pdn.v = pm[0] | float(pdm) %}{% endif -%}{%- endfor -%}",
    "{%- for l in labels(a) -%}{%- set pm = (label_name(l) or '') | lower | regex_findall('heater on after ([0-9]+) min present') -%}{%- if pm %}{% set pdn.v = pm[0] | float(pdn.v) %}{% endif -%}{%- endfor -%}",
    "{%- set pt = namespace(long=false) -%}",
    "{%- for e in rd.pres -%}{%- set s = states[e] -%}{%- if s.state == 'on' and e not in dbt.l and e not in bq.l and e not in gq.l and e not in sk.l and nowts - as_timestamp(s.last_changed) >= pdn.v * 60 - 5 %}{% set pt.long = true %}{% endif -%}{%- endfor -%}",
    "{%- set pt.long = pt.long and present -%}",
    # rule 3: empty = every presence sensor clear (a stuck or blip sensor counts as clear) for N min (area label 'Heater off after N min empty')
    "{%- set unk = rd.pres | reject('is_state', ['unavailable', 'unknown']) | list | count == 0 -%}",
    # step 625: a room whose presence comes from a radar (mmWave) sensor waits empty_off_radar_minutes (5) instead of empty_off_minutes: a radar
    # drops out for 1-5 minutes while someone sits still; the area label below still wins for a room
    "{%- set rk = namespace(r=false) -%}{%- for e in rd.pres -%}" + hr.IS_RADAR + "{%- if isr %}{% set rk.r = true %}{% endif -%}{%- endfor -%}",
    "{%- set em = namespace(v=(empty_off_radar_minutes if rk.r else empty_off_minutes) | float(10), since=0, on=false) -%}",
    "{%- for l in labels(a) -%}{%- set km = (label_name(l) or '') | lower | regex_findall('heater off after ([0-9]+) min empty') -%}{%- if km %}{% set em.v = km[0] | float(em.v) %}{% endif -%}{%- endfor -%}",
    "{%- for e in rd.pres -%}{%- set lc = as_timestamp(states[e].last_changed) -%}",
    "{%- if states[e].state == 'on' and e not in sk.l and e not in bq.l %}{% set em.on = true %}",
    "{%- elif states[e].state == 'on' and e in sk.l %}{% set em.since = [em.since, lc + stuck_minutes * 60] | max %}",
    "{%- else %}{% set em.since = [em.since, lc] | max %}{% endif -%}{%- endfor -%}",
    "{%- set empty_for = (nowts - em.since) if not em.on else 0 -%}",
    "{%- set empty_long = not unk and not em.on and empty_for >= em.v * 60 -%}",
    # the area label 'Heating keeps N min after leaving': after the room cleared the heater is kept as it is (no new start) N min
    "{%- set khn = namespace(v=0) -%}{%- for l in labels(a) -%}{%- set km = (label_name(l) or '') | lower | regex_findall('heating keeps ([0-9]+) min') -%}{%- if km %}{% set khn.v = km[0] | float(0) %}{% endif -%}{%- endfor -%}",
    "{%- set khold = khn.v > 0 and not present and not em.on and empty_for < khn.v * 60 and em.since > started + start_grace_seconds -%}",
])

# ---- the one decision per room
DECIDE = "".join([
    "{%- set nstart = gnstart -%}",
    "{%- set tl = label_entities(target_label) | select('in', aents) | select('match', 'input_number[.]') | list -%}",
    "{%- set target = (states(tl[0]) | float(dflt)) if tl else dflt -%}",
    # doors / windows of the room and those labelled 'Affects heating: <room>' (open for door_open_seconds; offline at once)
    "{%- set hop_w = ('affects heating: ' ~ (area_name(a) or a)) | lower -%}{%- set hop = namespace(x=[], o=[]) -%}",
    "{%- for l in labels() if l == affects_prefix ~ a or (label_name(l) or '') | lower == hop_w -%}{%- set hop.x = hop.x + label_entities(l) -%}{%- endfor -%}",
    # step 634: a sensor with the label 'Heating ignores this door' (on the entity or on its device) never counts as open, offline or not
    "{%- set ign = label_entities(ignore_door_label) + (label_devices(ignore_door_label) | map('device_entities') | sum(start=[])) -%}",
    "{%- for e in (aents + hop.x) | select('match', 'binary_sensor[.]') | reject('in', ign) | unique if states[e] is not none -%}{%- set s = states[e] -%}",
    "{%- if (s.attributes.device_class in opening_classes or (e in nrl and s.attributes.device_class is not defined)) and ((s.state != 'off' and (s.state != 'on' or nowts - as_timestamp(s.last_changed) >= door_open_seconds)) or e in nrl or s.attributes.restored is defined) and (s.state == 'on' or nowts >= started + start_grace_seconds) %}{% set hop.o = hop.o + [e] %}{% endif -%}",   # step 604: after a start, a door sensor not back yet is no open door
    "{%- endfor -%}",
    "{%- set not_closed = hop.o -%}",
    # hand marks in 'Heating manual pauses': room=time (switched OFF by hand) / room=-time (switched ON by hand)
    "{%- set pts = pz.d.get(a, 0) -%}",
    "{%- set tch = tl and states[tl[0]] is not none and states[tl[0]].context.user_id is not none and as_timestamp(states[tl[0]].last_changed) > (pts | abs) -%}",
    "{%- set tchc = tch and pts != 0 -%}",
    "{%- set tcu = as_timestamp(states[tl[0]].last_changed) if (tl and states[tl[0]] is not none and states[tl[0]].context.user_id is not none) else 0 -%}",
    "{%- set hand_on = pts < 0 and not tch and nowts + pts < hand_on_hours * 3600 -%}",   # step 602: until target + margin or empty, also at night
    "{%- set hand_off = pts > 0 and not tch -%}",
    # step 633 (live: a heater switched ON by hand in a room already empty was put out again at once, so pre-heating was impossible): with a hand mark
    # (on or off) the room counts as empty only since the later of the last presence and the hand mark, i.e. the mark must be N min old too
    # step 639 (the household rule): a hand-ON mark in a room nobody entered since (the last presence is older than the mark) holds for pause_minutes
    # (120) and is handled as usual after that; somebody who came in after the switch-on and left again = the normal empty delay from then on.
    # Night, nobody home (and an open door / window, target reached, hand off, Good night, decided before) never wait for it.
    "{%- set hold_on = pts < 0 and not night and not away and em.since <= (pts | abs) and nowts - (pts | abs) < pause_minutes * 60 -%}",
    "{%- set empty_long = empty_long and (pts == 0 or (nowts - (pts | abs) >= em.v * 60 and not hold_on)) -%}",
    "{%- set kwl = kwall | select('in', aents) | list -%}{%- set kw = kwl | select('is_state', 'on') | list | count > 0 -%}",
    "{%- set stl = stall | select('in', aents) | list -%}",
    "{%- set limit = target + (hand_on_margin if hand_on else 0) -%}{%- set on_below = target - hyst -%}",
    "{%- set cool = namespace(v=false) -%}",
    # min off; the owner's live fix (2026-12-09): a target raised by hand after the heater went off skips it
    # step 603: an off seen at the restart (last_changed reset) is no real off, and a keep-warm switch turned on by a person after the off skips it
    "{%- set kwu = namespace(v=0) -%}{%- for k in kwl if states[k] is not none and states[k].state == 'on' and states[k].context.user_id is not none %}{% set kwu.v = [kwu.v, as_timestamp(states[k].last_changed)] | max %}{% endfor -%}",
    "{%- for e in rd.sw + rd.c if states[e] is not none and states[e].state == 'off' and nowts - as_timestamp(states[e].last_changed) < mrest * 60 and as_timestamp(states[e].last_changed) > started + start_grace_seconds and not tcu > as_timestamp(states[e].last_changed) and not kwu.v > as_timestamp(states[e].last_changed) %}{% set cool.v = true %}{% endfor -%}",
    "{%- set warm = namespace(v=false) -%}",
    "{%- for e in rd.sw + rd.c if states[e] is not none and states[e].state in ['on', 'heat'] and nowts - as_timestamp(states[e].last_changed) < min_on_minutes * 60 and states[e].context.user_id is none and (as_timestamp(states[e].last_changed) | int) > ((pts | abs) | int) and not hand_on and not kw %}{% set warm.v = true %}{% endfor -%}",
    # step 626/629: a heater the controller started for temperature (its own start record, not the heater's context: a climate entity gets a fresh context
    # at every attribute change; not a hand change, not the keep-warm hold of a night) may be switched off at
    # the target only after it ran mrun minutes; this only holds the 'target reached' off: door open, empty room, hand off, Good night,
    # the room switch off and a night room are decided by the branches before it and never wait
    "{%- set young = namespace(v=false) -%}",
    "{%- for e in rd.sw + rd.c + rd.swc if states[e] is not none and states[e].state in ['on', 'heat'] and nowts - as_timestamp(states[e].last_changed) < mrun * 60 and as_timestamp(states[e].last_changed) > started + start_grace_seconds and (as_timestamp(states[e].last_changed) | int) > ((pts | abs) | int) and ((sz_ok and sz.d.get(a, 0) > 0 and nowts - sz.d.get(a, 0) < mrun * 60 + 60 and as_timestamp(states[e].last_changed) >= sz.d.get(a, 0) - 2) or (not sz_ok and states[e].context.user_id is none and (states[e].context.parent_id is not none or states[e].context.id in actx))) and not hand_on %}{% set young.v = true %}{% endfor -%}",
    "{%- set can = settled and not away -%}",
    "{%- set hot = temp is not none and temp >= limit -%}",
    "{%- set run_hold = young.v and not night and hot -%}",
    "{%- set dv = namespace(w='keep', c='keep', why='') -%}",
    "{%- if gated -%}{%- set dv.w = 'off' if hot else 'none' -%}{%- set dv.c = dv.w -%}{%- set dv.why = 'room automation off: only the target limit' -%}",
    "{%- elif not_closed -%}{%- set dv.w = 'off' -%}{%- set dv.c = 'off' -%}{%- set dv.why = 'door or window open' -%}",
    "{%- elif empty_long -%}{%- set dv.w = 'off' -%}{%- set dv.c = 'off' -%}{%- set dv.why = 'room empty ' ~ (em.v | int) ~ ' min' -%}",
    "{%- elif hand_off and not kw -%}{%- set dv.why = 'switched off by hand: no start until the pause ends' -%}",
    # step 604 (2026-12-11): the target ends the minimum on-time, so the heater stops at the set temperature
    "{%- elif hot and not run_hold -%}{%- set dv.w = 'off' -%}{%- set dv.c = 'off' -%}{%- set dv.why = 'target reached' -%}",
    "{%- elif unk -%}{%- set blong = namespace(v=false) -%}{%- for e in rd.sw + rd.c + rd.swc if states[e] is not none and states[e].state in ['on', 'heat'] and nowts - as_timestamp(states[e].last_changed) >= blind_off_minutes * 60 %}{% set blong.v = true %}{% endfor -%}"
    "{%- if blong.v -%}{%- set dv.w = 'off' -%}{%- set dv.c = 'off' -%}{%- set dv.why = 'presence sensors offline: on ' ~ (blind_off_minutes | int) ~ ' min, off for safety' -%}{%- else -%}{%- set dv.why = 'presence sensors offline: kept as it is' -%}{%- endif -%}",
    # step 606 (2026-12-12): a Heater switch a person turned on DURING the night is a hand request: it starts and runs to the target;
    # one turned on in the evening and left on does not start a heater at night
    "{%- elif night and not (kwu.v > 0 and kwu.v >= nstart) and not (hand_on and nrh | count > 0 and (pts | abs) >= nstart) -%}{%- set ki = hand_on or kw or present or khold -%}{%- set dv.w = 'keep' -%}{%- set dv.c = dv.w -%}{%- set dv.why = 'night: never started, a heater that is on runs to the target' if ki else 'night: nobody in the room, off after ' ~ (em.v | int) ~ ' min empty' -%}",
    "{%- elif kw or hand_on -%}{%- set dv.w = 'on' if (temp is not none and temp < on_below and can and not cool.v) else 'keep' -%}{%- set dv.c = 'on' if can else 'keep' -%}{%- set dv.why = 'keep-warm switch on' if kw else 'switched on by hand' -%}",
    "{%- elif present or khold -%}{%- set dv.w = 'on' if (temp is not none and temp < on_below and pt.long and can and not cool.v) else 'keep' -%}{%- set dv.c = 'on' if (pt.long and can) else 'keep' -%}{%- set dv.why = ('someone in the room' if (pt.long or not (temp is not none and temp < on_below)) else 'someone just came in: starts after ' ~ (pdn.v | int) ~ ' min present') if present else 'kept after leaving' -%}",
    # step 603 (agreed 2026-12-10): an emptied room is switched off after 'Heater off after N min empty' (default empty_off_minutes, 10), not at once; never started meanwhile
    "{%- else -%}{%- set dv.w = 'keep' -%}{%- set dv.c = 'keep' -%}{%- set dv.why = 'nobody in the room: off after ' ~ (em.v | int) ~ ' min empty' -%}{%- endif -%}",
    # step 638: a thermometer without a number keeps the heater as it is (never started) for blind_off_minutes, counted from the last one that died;
    # then it goes off, as before (a thermometer that is numeric but not heard for stale_hours: off at once, as before)
    "{%- if ab_ok and temp is none and dv.w != 'none' -%}",
    "{%- if tdn.n > 0 and rd.stale | count == 0 and nowts - tdn.since < blind_off_minutes * 60 -%}{%- if dv.w == 'keep' %}{% set dv.why = dv.why ~ ' (no current temperature: kept as it is, off after ' ~ (blind_off_minutes | int) ~ ' min)' %}{% endif -%}",
    "{%- else -%}{%- set dv.w = 'off' -%}{%- set dv.why = dv.why ~ ' (no current temperature: off)' -%}{%- endif -%}{%- endif -%}",
    "{%- set want = dv.w if ab_ok else 'none' -%}{%- set wantc = dv.c -%}",
    "{%- set ctrl = (rd.sw + rd.c + rd.m if ab_ok else []) + rd.swc -%}",
    # a change of a controlled heater < hand_window_seconds old that is not ours: hold (never fight a hand change before it is recorded)
    "{%- set hd = namespace(hold=false, mine={}) -%}",
    "{%- for e in ctrl if states[e] is not none -%}",
    "{%- set s = states[e].state -%}{%- set w = wantc if e in rd.swc else want -%}",
    "{%- set match = (w == 'off' and s == 'off') or (w == 'on' and (s == 'on' if e.startswith('switch.') else (s == 'heat' if e.startswith('climate.') else s == rd.lv.get(e)))) -%}",
    "{%- set lc = as_timestamp(states[e].last_changed) -%}",
    # step 636: a heater that came on within OWN_START_S seconds (a slow cloud device reports late) after the room's own start record (written by the plan just before it switches) is ours,
    # whatever the decision of this run is: a presence sensor that cleared or a target that was reached in the minute after the start no
    # longer turns the controller's own start into a 'switched on by hand' mark. A person's context (user_id) still counts as a hand.
    "{%- set own = s in ['on', 'heat'] and sz.d.get(a, 0) > 0 and lc >= sz.d.get(a, 0) - 1 and lc - sz.d.get(a, 0) <= " + str(OWN_START_S) + " -%}",
    "{%- set mine = (match or own) and nowts - lt < echo_seconds -%}",
    "{%- set hd.mine = dict(hd.mine, **{e: mine}) -%}",
    _reconnect(),
    # step 637: a change that is the heater's own return from unavailable (no person's context) is a reconnect, never a hand change or a hold
    "{%- if s not in ['unavailable', 'unknown'] and not (rc.v and states[e].context.user_id is none) and nowts - lc < hand_window_seconds and lc > started + start_grace_seconds and lc > (pts | abs) and states[e].context.parent_id is none and states[e].context.id not in actx and (states[e].context.user_id is not none or not mine) %}{% set hd.hold = true %}{% endif -%}",
    "{%- endfor -%}",
    "{%- set nd = namespace(n=false) -%}",
    "{%- if ab_ok and rd.sw -%}{%- if (want == 'off' and rd.sw | select('is_state', 'on') | list) or (want == 'on' and rd.sw | select('is_state', 'off') | list) %}{% set nd.n = true %}{% endif -%}{%- endif -%}",
    "{%- if ab_ok and rd.c -%}",
    "{%- set ok = rd.c | reject('is_state', ['heat', 'off']) | list | count == 0 and rd.m | select('is_state', ['unavailable', 'unknown']) | list | count == 0 -%}",
    "{%- if ok and ((want == 'off' and (rd.c | reject('is_state', 'off') | list or rd.m | reject('is_state', 'off') | list)) or (want == 'on' and (rd.c | reject('is_state', 'heat') | list or rd.m | select('is_state', 'off') | list))) %}{% set nd.n = true %}{% endif -%}",
    "{%- if want in ['on', 'off'] and rd.p | select('is_state', 'off') | list %}{% set nd.n = true %}{% endif -%}",
    "{%- endif -%}",
    "{%- if rd.swc and wantc != 'none' -%}{%- if (wantc == 'off' and rd.swc | select('is_state', 'on') | list) or (wantc == 'on' and rd.swc | select('is_state', 'off') | list) %}{% set nd.n = true %}{% endif -%}{%- endif -%}",
    "{%- set need = settled and not hd.hold and nd.n -%}",
    # the keep-warm switch goes off with an empty room; the room's mark is cleared (rule 3) or ended by a target change by hand
    "{%- set kwemp = kwl | select('is_state', 'on') | list if (empty_long and not (night and nrh | count > 0 and kwu.v > 0 and kwu.v >= nstart)) else [] -%}",
    "{%- set clr = (empty_long and pts < 0 and not (night and nrh | count > 0 and (pts | abs) >= nstart)) or (empty_long and pts > 0) or tchc or (hand_on and hot and not (night and nrh | count > 0 and (pts | abs) >= nstart)) or (pts > 0 and kwu.v > pts) -%}",   # step 602: the hand-on hold ends at target + margin
    # the status text: On - heating / On - target reached / On - waiting / On - door open / Off
    "{%- set hon = (rd.sw + rd.c + rd.swc) | select('is_state', ['on', 'heat']) | list | count > 0 -%}",
    "{%- set autoh = dv.why in ['someone in the room', 'kept after leaving', 'switched on by hand', 'target reached'] -%}",
    "{%- set near = temp is not none and temp >= target - hyst -%}",
        # step 634: a heater held off by an open door / window says so (never 'waiting' or 'target reached')
    "{%- set dopen = not_closed | count > 0 and not gated -%}",
    # step 714: the words come from heating_rooms.STATUS_WORDS (the Rooms page colours the tile by them)
    (("{%- set status = ('On - @door' if dopen else 'On - @heating' if hon else ('On - @reached' if near else 'On - @waiting')) if kw else ('Auto - @door' if (dopen and (present or hand_on or khold)) else 'Auto - @heating' if hon else (('Auto - @reached' if near else 'Auto - @waiting') if autoh else '" + hr.STATUS_OFF + "')) -%}")
     .replace("@door", hr.STATUS_WORDS["door"]).replace("@heating", hr.STATUS_WORDS["heating"]).replace("@reached", hr.STATUS_WORDS["reached"])
     .replace("@waiting", hr.STATUS_WORDS["waiting"])),
    "{%- set types = (['A'] if ab_ok and rd.sw else []) + (['B'] if ab_ok and rd.c else []) + (['C'] if rd.swc else []) -%}",
    "{%- set out.rooms = out.rooms + [{'a': a, 'name': area_name(a), 'types': types, 'sw': rd.sw if ab_ok else [], 'swc': rd.swc, 'c': rd.c if ab_ok else [], 'm': rd.m if ab_ok else [], 'lv': rd.lv, 'p': rd.p if (ab_ok and rd.c) else [], 'ctrl': ctrl, 'mine': hd.mine, 'temp': temp, 'target': target, 'limit': limit, 'on_below': on_below, 'want': want, 'wantc': wantc, 'why': dv.why, 'need': need, 'hold': hd.hold, 'night': night, 'nstart': nstart, 'present': present, 'present_long': pt.long, 'start_min': pdn.v, 'empty_for': empty_for | int, 'empty_min': em.v, 'empty_long': empty_long, 'khold': khold, 'not_closed': not_closed, 'hand_on': hand_on, 'hand_off': hand_off, 'kw': kw, 'kwl': kwl, 'kwemp': kwemp, 'clr': clr, 'tchc': tchc, 'tcu': tcu, 'gated': gated, 'stuck': sk.l, 'blip': bq.l, 'ghost': gq.l, 'doubt': dbt.l, 'cool': cool.v, 'warm': warm.v, 'run_hold': run_hold, 'stale': rd.stale, 'st': stl[0] if stl else '', 'status': status}] -%}",
    # step 602: a heater room without a presence or temperature sensor gets no decision; a heater on there (by hand) for
    # blind_off_minutes goes off for safety (never a Manual heater)
    "{%- else -%}",
    "{%- set bl = namespace(sw=[], c=[], swc=[]) -%}",
    "{%- for e in rd.sw + rd.c + rd.swc if states[e] is not none and states[e].state in ['on', 'heat'] and nowts - as_timestamp(states[e].last_changed) >= blind_off_minutes * 60 -%}",
    "{%- if e in rd.swc %}{% set bl.swc = bl.swc + [e] %}{% elif e.startswith('climate.') %}{% set bl.c = bl.c + [e] %}{% else %}{% set bl.sw = bl.sw + [e] %}{% endif -%}",
    "{%- endfor -%}",
    "{%- set blm = rd.m if bl.c else [] -%}",
    "{%- if (bl.sw + bl.c + bl.swc) | count > 0 -%}",
    "{%- set out.rooms = out.rooms + [{'a': a, 'name': area_name(a), 'types': [], 'sw': bl.sw, 'swc': bl.swc, 'c': bl.c, 'm': blm, 'lv': rd.lv, 'p': [], 'ctrl': [], 'mine': {}, 'temp': none, 'target': none, 'limit': none, 'on_below': none, 'want': 'off', 'wantc': 'off', 'why': 'no presence or temperature sensor: on ' ~ (blind_off_minutes | int) ~ ' min, off for safety', 'need': settled, 'hold': false, 'night': false, 'nstart': 0, 'present': false, 'present_long': false, 'empty_for': 0, 'empty_min': 0, 'empty_long': false, 'khold': false, 'not_closed': [], 'hand_on': false, 'hand_off': false, 'kw': false, 'kwl': [], 'kwemp': [], 'clr': false, 'tchc': false, 'tcu': 0, 'gated': false, 'stuck': [], 'blip': [], 'ghost': [], 'doubt': [], 'cool': false, 'warm': false, 'stale': [], 'st': '', 'status': 'Off', 'blind': true}] -%}",
    "{%- endif -%}",
    "{%- endif -%}",
    "{%- endif -%}",
    "{%- endfor -%}",
])

# hand changes not yet recorded: a heater (step 430 rule) and a keep-warm switch turned OFF by hand
HAND_COND = hr.HAND_COND + " and not (lc >= gw.s - 1 and lc <= gw.e) and not (rc.v and st.context.user_id is none)"   # step 637: a reconnect is no hand
HANDS = "".join([
    "{%- set hand = namespace(l=[], d={}, kwoff=[], hoff=[], kwx=[]) -%}",
    "{%- for r in out.rooms -%}{%- set pr0 = pz.d.get(r.a, 0) -%}",
    "{%- for e in r.ctrl if states[e] is not none -%}{%- set st = states[e] -%}{%- set lc = as_timestamp(st.last_changed) -%}",
    _reconnect(),
    "{%- if r.a not in hand.l and " + HAND_COND + " -%}{%- set hand.l = hand.l + [r.a] -%}{%- set hand.d = dict(hand.d, **{r.a: (lc if st.state == 'off' else 0 - lc)}) -%}",
    # rule 2: a heater switched OFF by hand puts the room's keep-warm switch off too
    "{%- if st.state == 'off' %}{% set hand.kwx = hand.kwx + (r.kwl | select('is_state', 'on') | list) %}{% endif -%}{%- endif -%}",
    "{%- endfor -%}",
    "{%- for e in r.kwl if states[e] is not none and r.a not in hand.l -%}{%- set st = states[e] -%}{%- set lc = as_timestamp(st.last_changed) -%}",
    "{%- if st.state == 'off' and nowts - lc < hand_window_seconds and lc > started + start_grace_seconds and lc > (pr0 | abs) + 1 and st.context.parent_id is none and st.context.id not in actx and not (lc >= gw.s - 1 and lc <= gw.e) -%}",
    "{%- set hand.l = hand.l + [r.a] -%}{%- set hand.kwoff = hand.kwoff + [r.a] -%}{%- set hand.d = dict(hand.d, **{r.a: lc}) -%}",
    "{%- set hand.hoff = hand.hoff + ((r.sw + r.swc + r.c) | select('is_state', ['on', 'heat']) | list) -%}",
    "{%- endif -%}{%- endfor -%}",
    "{%- endfor -%}",
])

CTRL = HEAD + DETECT + PRESENCE + DECIDE + HANDS

T_RULE = CTRL + ("{{ out.rooms | selectattr('need') | list | count > 0 or hand.l | count > 0 or out.rooms | selectattr('clr') | list | count > 0 "
                 "or out.rooms | map(attribute='kwemp') | sum(start=[]) | count > 0 }}")
PLAN = CTRL + (
    "{%- set clear = out.rooms | selectattr('clr') | map(attribute='a') | list -%}"
    # step 641: the text of a helper is at most TEXT_MAX characters (input_text): marks of rooms that no longer exist are dropped; this run's new hand
    # changes come first, then the newest marks while they fit; the entries keep their order (a short value is written exactly as before)
    "{%- set bud = namespace(n=0, keep=[], hl=[]) -%}"
    "{%- for k in hand.l %}{% set t = k ~ '=' ~ (hand.d[k] | int) %}{% if bud.n + (t | length) + (1 if bud.n > 0 else 0) <= " + str(TEXT_MAX) + " %}{% set bud.n = bud.n + (t | length) + (1 if bud.n > 0 else 0) %}{% set bud.hl = bud.hl + [t] %}{% endif %}{% endfor -%}"
    "{%- set cand = namespace(l=[]) -%}"
    "{%- for k, v in pz.d.items() if k not in hand.l and k not in clear and k in areas() and ((v > 0) or (v < 0 and nowts + v < hand_on_hours * 3600)) %}{% set cand.l = cand.l + [[v | abs, k, k ~ '=' ~ (v | int)]] %}{% endfor -%}"
    "{%- for c in cand.l | sort(attribute='0', reverse=true) %}{% if bud.n + (c[2] | length) + (1 if bud.n > 0 else 0) <= " + str(TEXT_MAX) + " %}{% set bud.n = bud.n + (c[2] | length) + (1 if bud.n > 0 else 0) %}{% set bud.keep = bud.keep + [c[1]] %}{% endif %}{% endfor -%}"
    "{%- set np = namespace(l=[]) -%}"
    "{%- for k, v in pz.d.items() if k in bud.keep %}{% set np.l = np.l + [k ~ '=' ~ (v | int)] %}{% endfor -%}"
    "{%- for t in bud.hl %}{% set np.l = np.l + [t] %}{% endfor -%}"
    # step 629: the record of the controller's own starts: kept while the room's heater is on, set when this run starts it, gone when the
    # heater is off, on a hand change, a cleared room or a hand-on room (step 641: at most TEXT_MAX characters)
    "{%- set snp = namespace(l=[], n=0) -%}{%- for r in out.rooms if r.a not in hand.l and r.a not in clear and not r.hand_on -%}"
    "{%- set son = (r.sw + r.swc + r.c) | select('is_state', ['on', 'heat']) | list | count > 0 -%}{%- set sold = sz.d.get(r.a, 0) -%}"
    "{%- set sv = sold if (sold > 0 and son) else (nowts if (r.need and (r.want == 'on' or r.wantc == 'on')) else 0) -%}"
    "{%- set st1 = r.a ~ '=' ~ (sv | int) -%}"
    "{%- if sv > 0 and snp.n + (st1 | length) + (1 if snp.n > 0 else 0) <= " + str(TEXT_MAX) + " %}{% set snp.n = snp.n + (st1 | length) + (1 if snp.n > 0 else 0) %}{% set snp.l = snp.l + [st1] %}{% endif -%}{%- endfor -%}"
    # step 714: a room this run switches off (switched off by hand, or its keep-warm switch goes off with the empty room) gets the text it has
    # after that: r.status was worked out before it and would say "On - ..." until the next minute
    "{%- set sts = namespace(l=[]) -%}{%- for r in out.rooms if r.st -%}"
    "{%- set sv = r.status if not (hand.d.get(r.a, 0) > 0 or r.kwemp) else ('Auto - " + hr.STATUS_WORDS["door"] + "' if (r.not_closed and not r.gated and (r.present or r.khold)) else '" + hr.STATUS_OFF + "') -%}"
    "{%- if states(r.st) != sv %}{% set sts.l = sts.l + [{'e': r.st, 'v': sv}] %}{% endif -%}{%- endfor -%}"
    "{{ {'rooms': out.rooms, 'incomplete': out.incomplete, 'stale': out.stale, 'hand': hand.l, 'kwoff': hand.kwoff, 'hoff': hand.hoff | unique | list, "
    "'kwx': hand.kwx | unique | list, 'clear': clear, 'pauses_new': np.l | join(';'), 'pauses_changed': (np.l | join(';')) != states(pauses_helper), 'starts_new': snp.l | join(';'), 'starts_changed': sz_ok and (snp.l | join(';')) != states(starts_helper), "
    "'kwemp': out.rooms | map(attribute='kwemp') | sum(start=[]) | unique | list, 'status': sts.l, "
    "'allsw': out.allsw | unique | list, 'allc': out.allc | unique | list, 'allm': out.allm | unique | list, 'kwall': kwall, 'stall': stall} }}")


DESCRIPTION = (
    "Made by JARVIS (Settings > Optional pages > Presence heating); yours to edit. ONE automation decides every heater of every room "
    "(area) with a heater and a presence sensor; rooms, heaters and sensors are found live by area and label. Each room gets one "
    "decision, shown in the trace as 'why'. In order:\n"
    "1. 'Room automation: <room>' off: only the target limit. 2. A door / window of the room (or labelled 'Affects heating: <room>') "
    "open for door_open_seconds: off (not a sensor with the label 'Heating ignores this door', on the entity or its device: an inside door; the status then reads 'On - door open' / 'Auto - door open'). 3. Room empty for N minutes (every presence / occupancy / motion sensor clear, camera sensors "
    "never count; N = area label 'Heater off after N min empty', else empty_off_radar_minutes for a room with a radar presence sensor, else empty_off_minutes): heater off, keep-warm switch off (counted from the later of the last presence and the hand mark, step 633; a heater switched on by hand in a room nobody entered since holds for pause_minutes, 120, step 639), the "
    "room's pause entry cleared - at night too. 4. Switched OFF by hand (heater, or the keep-warm switch): no start until a person turns it on again "
    "(an empty room no longer cancels it; Good night resets); the keep-warm switch goes off with the heater. 5. Target reached: off, also for a heater switched ON by hand "
    "(held until target + hand_on_margin, 0 by default, also at night, until the room is empty; then the hand hold ends; at most "
    "hand_on_hours). 6. Night (a 'Night mode' helper of the room or the home on, or between night_from and night_to, 23:30 to "
    "07:00 unless you change them): never started; a heater that is on runs to the target. 7. Keep-warm switch ('Heater switch' "
    "helper) on, or switched ON by hand: held at the target. 8. Someone in the room (after 'Heating: presence before start (min)' "
    "or the area label 'Heating starts after N min' / 'Heater on after N min present' (a pass-by shorter than that starts nothing); kept N min after leaving with the area label 'Heating keeps N min after "
    "leaving'): heated to the target. 9. Nobody in the room: never started; off after N empty minutes (3).\n"
    "Good night (the script labelled 'JARVIS good night' or script.good_night): when it has finished, every heater, every keep-warm "
    "switch and every pause entry is off. Nobody home: no start. Presence sensors all offline, or a heater room without a presence or temperature sensor: a heater that has been on for blind_off_minutes goes off for safety. 'Manual heater' plugs and heaters are never switched (also not as a remote-controlled heater's plug); a "
    "remote-controlled heater's plug only ever ON. Heater types A plug, B remote-controlled (climate + power level), C "
    "self-regulating; room temperature, stale sensors, stuck / radar / ghost / blip presence rules, min on / off and the hand "
    "detection are those of steps 290-530. Replaces 'Room heating (all heater rooms)' and 'Heater switches' (switched off once, "
    "kept in the file).")


def trigger_variables(label_ids=None, nr_label="Not resident") -> dict:
    ids = dict(label_ids or {})
    tv = hr.trigger_variables(label_ids, nr_label)
    tv.pop("empty_minutes", None)
    tv.pop("pause_empty_label", None)
    tv.pop("min_off_minutes", None)   # step 626: the rest time is a number helper
    tv.update(SETTINGS)
    tv["kit_rev"] = REV
    tv.update({"minrun_helper": hr.MINRUN_HELPER, "minrest_helper": hr.MINREST_HELPER, "starts_helper": hr.STARTS_HELPER})
    tv.update({"presence_classes": ["occupancy", "presence", "motion"],
               "switch_label": ids.get(hr.SWITCH[1], hr.SWITCH[1]), "status_label": ids.get(hr.STATUS[1], hr.STATUS[1]),
               "gn_label": ids.get(GN_LABEL[1], GN_LABEL[1]), "gn_script": "script." + GN_SCRIPT})
    return tv


def _sw(lst, want, label):
    return hr._sw_block(lst, want, label)


def _set_text(entity_tpl, value_tpl):
    return {"action": "input_text.set_value", "target": {"entity_id": entity_tpl}, "data": {"value": value_tpl}, "continue_on_error": True}


PAUSES = hr.PAUSES_HELPER
STARTS = hr.STARTS_HELPER   # step 629

# step 624: Good night no longer computes its own copy of the plan: the wait comes first, then the ONE plan of this run is made, then
# this list runs (it reads `plan`); the template text is the same, so the decisions are the same
GOOD_NIGHT_WAIT = {"alias": "Rule 5: wait until the Good night script has finished (it may still be switching)",
                   "if": [{"condition": "trigger", "id": "good_night"}],
                   "then": [{"wait_template": "{{ is_state(trigger.event.data.entity_id, 'off') }}",
                             "timeout": "00:02:00", "continue_on_timeout": True}]}
GOOD_NIGHT = [
    {"alias": "Every heater switch off (never a Manual heater)",
     "if": [{"condition": "template", "value_template": "{{ plan.allsw | select('is_state', 'on') | list | count > 0 }}"}],
     "then": [{"action": "switch.turn_off", "target": {"entity_id": "{{ plan.allsw | select('is_state', 'on') | list }}"}, "continue_on_error": True}]},
    {"alias": "Every power level off",
     "if": [{"condition": "template", "value_template": "{{ plan.allm | reject('is_state', ['off', 'unavailable', 'unknown']) | list | count > 0 }}"}],
     "then": [{"action": "select.select_option", "target": {"entity_id": "{{ plan.allm | reject('is_state', ['off', 'unavailable', 'unknown']) | list }}"}, "data": {"option": "off"}, "continue_on_error": True}]},
    {"alias": "Every remote-controlled heater off",
     "if": [{"condition": "template", "value_template": "{{ plan.allc | reject('is_state', ['off', 'unavailable', 'unknown']) | list | count > 0 }}"}],
     "then": [{"action": "climate.set_hvac_mode", "target": {"entity_id": "{{ plan.allc | reject('is_state', ['off', 'unavailable', 'unknown']) | list }}"}, "data": {"hvac_mode": "off"}, "continue_on_error": True}]},
    {"alias": "Every keep-warm switch off",
     "if": [{"condition": "template", "value_template": "{{ plan.kwall | select('is_state', 'on') | list | count > 0 }}"}],
     "then": [{"action": "input_boolean.turn_off", "target": {"entity_id": "{{ plan.kwall | select('is_state', 'on') | list }}"}, "continue_on_error": True}]},
    {"alias": "Every status text says Off",
     "repeat": {"for_each": "{{ plan.stall | reject('is_state', 'Off') | list }}", "sequence": [_set_text("{{ repeat.item }}", "Off")]}},
    {"alias": "Every pause entry gone",
     "if": [{"condition": "template", "value_template": "{{ states('" + PAUSES + "') not in ['', 'unknown', 'unavailable'] }}"}],
     "then": [_set_text(PAUSES, "")]},
    {"stop": "Good night: every heater, keep-warm switch and pause entry off"},
]


STATUS_WRITE = {"alias": "Status texts (only those that changed)",
                "repeat": {"for_each": "{{ plan.status }}", "sequence": [_set_text("{{ repeat.item.e }}", "{{ repeat.item.v }}")]}}


def config(label_ids=None, nr_label="Not resident") -> dict:
    """The heating controller, as Home Assistant's automation editor stores it."""
    return {
        "id": AUTO_ID,
        "alias": AUTO_ALIAS,
        "description": DESCRIPTION,
        "mode": "queued",
        "max": 10,
        "max_exceeded": "silent",
        "trigger_variables": trigger_variables(label_ids, nr_label),
        "triggers": [
            {"alias": "A room's heater differs from its decision, a hand change, an empty room to clear",
             "trigger": "template", "id": "rule", "value_template": T_RULE},
            {"alias": "Every minute: re-check (and the status texts)", "trigger": "time_pattern", "minutes": "/1", "id": "recheck"},
            {"alias": "Good night was run", "trigger": "event", "event_type": "script_started", "id": "good_night"},
            {"alias": "Every day: the sensor notifications", "trigger": "time", "at": "09:00:00", "id": "notify"},
            {"alias": "Home Assistant started", "trigger": "homeassistant", "event": "start", "id": "restart"},
            {"alias": "Automations reloaded", "trigger": "event", "event_type": "automation_reloaded", "id": "restart"},
        ],
        "conditions": [{"alias": "Good night only for the Good night script",
                        "condition": "template",
                        "value_template": "{{ trigger.id != 'good_night' or trigger.event.data.entity_id in label_entities(gn_label) "
                                          "or trigger.event.data.entity_id == gn_script }}"}],
        "actions": [
            GOOD_NIGHT_WAIT,
            {"alias": "The plan of this run: one decision per room (made once; Good night and the steps below read it)",
             "variables": {"plan": PLAN}},
            {"alias": "Good night", "if": [{"condition": "trigger", "id": "good_night"}], "then": GOOD_NIGHT},
            {"alias": "Only when there is something to do",
             "condition": "template",
             "value_template": "{{ trigger.id in ['restart', 'notify'] or plan.hand | count > 0 or plan.pauses_changed or plan.starts_changed or plan.kwemp | count > 0 "
                               "or plan.status | count > 0 or plan.rooms | selectattr('need') | list | count > 0 }}"},
            {"alias": "Notification: heater rooms that need a sensor (or remove it when none)",
             "if": [{"condition": "template", "value_template": "{{ trigger.id in ['restart', 'notify'] }}"}],
             "then": [{"if": [{"condition": "template", "value_template": "{{ plan.incomplete | count > 0 }}"}],
                       "then": [{"action": "persistent_notification.create",
                                 "data": {"notification_id": "heating_rooms_incomplete", "title": "Heating: rooms that need a sensor",
                                          "message": "{% for r in plan.incomplete %}- {{ r.name }}: has a heater but needs {{ r.missing | join(' and ') }} - not heated automatically.\n{% endfor %}"}}],
                       "else": [{"action": "persistent_notification.dismiss", "data": {"notification_id": "heating_rooms_incomplete"}}]},
                      {"if": [{"condition": "template", "value_template": "{{ plan.stale | count > 0 }}"}],
                       "then": [{"action": "persistent_notification.create",
                                 "data": {"notification_id": "heating_rooms_stale", "title": "Heating: temperature sensors not heard",
                                          "message": "{% for r in plan.stale %}- {{ r.name }}: {{ r.sensors | join(', ') }} not heard for {{ stale_hours }} h - {{ 'heater off (no current temperature)' if r.fresh == 0 else 'ignored, the other sensor(s) used' }}.\n{% endfor %}"}}],
                       "else": [{"action": "persistent_notification.dismiss", "data": {"notification_id": "heating_rooms_stale"}}]}]},
            {"alias": "A keep-warm switch turned off by hand: the room's heaters off",
             "if": [{"condition": "template", "value_template": "{{ plan.hoff | count > 0 }}"}],
             "then": [{"action": "homeassistant.turn_off", "target": {"entity_id": "{{ plan.hoff }}"}, "continue_on_error": True}]},
            {"alias": "A heater switched off by hand: the room's keep-warm switch off",
             "if": [{"condition": "template", "value_template": "{{ plan.kwx | count > 0 }}"}],
             "then": [{"action": "input_boolean.turn_off", "target": {"entity_id": "{{ plan.kwx }}"}, "continue_on_error": True}]},
            {"alias": "Rule 3: the keep-warm switch of a room empty for N minutes off",
             "if": [{"condition": "template", "value_template": "{{ plan.kwemp | count > 0 }}"}],
             "then": [{"action": "input_boolean.turn_off", "target": {"entity_id": "{{ plan.kwemp }}"}, "continue_on_error": True}]},
            {"alias": "The hand marks: new hand changes recorded, cleared rooms and old entries removed",
             "if": [{"condition": "template", "value_template": "{{ plan.pauses_changed }}"}],
             "then": [_set_text(PAUSES, "{{ plan.pauses_new }}")]},
            {"alias": "Step 629: the controller's own starts recorded (minimum run), before the heaters are switched",
             "if": [{"condition": "template", "value_template": "{{ plan.starts_changed }}"}],
             "then": [_set_text(STARTS, "{{ plan.starts_new }}")]},
            {"alias": "A hand change was just recorded: the next run decides with it",
             "if": [{"condition": "template", "value_template": "{{ plan.hand | count > 0 }}"}],
             "then": [STATUS_WRITE, {"stop": "Hand change recorded"}]},   # step 714: the status text is not left for the next minute
            {"alias": "Each room whose heater differs from its decision",
             "repeat": {"for_each": "{{ plan.rooms | selectattr('need') | list }}",
                        "sequence": [_sw("sw", "want", "A plug heater"), hr._B_BLOCK, _sw("swc", "wantc", "C self-regulating heater")]}},
            STATUS_WRITE,
        ],
        "trace": {"stored_traces": 30},
    }


# ---- existing installs: switch the replaced automations off once
async def retire(hass, mem: dict) -> list:
    """Once, when the controller is in automations.yaml: the replaced automations (RETIRED) are switched off and taken out of the
    option's own lists (so switching the option off and on never brings them back). They stay in the file as they are."""
    from . import kit_automations as ka
    if mem.get("retired_600") is not None:
        return []
    have = await ka.existing_ids(hass)
    if AUTO_ID not in have:
        return []
    old = [i for i in RETIRED if i in have]
    if any(ka.entity_id_for(hass, i) is None for i in old + [AUTO_ID]):
        return []   # not loaded yet (Home Assistant still starting): the next sync tries again
    done = await ka.set_on(hass, old, False)
    mem["created"] = [i for i in mem.get("created", []) if i not in RETIRED]
    mem["disabled"] = [i for i in mem.get("disabled", []) if i not in RETIRED]
    mem["retired_600"] = sorted(old)
    return done
