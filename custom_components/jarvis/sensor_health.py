"""Clean Jarvis step 199: sensor health alerts (JARVIS option "Sensor health alerts", jh_opt_health, off by default).

Switching it on makes one helper ("Sensor health alerted", input_text.sensor_health_alerted: the devices already reported) and one
ordinary automation, "Sensor health alerts" (jarvis_sensor_health, label "JARVIS sensor health", yours to read and edit in Settings >
Automations; its settings are its variables):

  * every 10 minutes, every sensor device is checked: a device of the integrations in `integrations` (default: zha, zwave_js,
    deconz, zigbee2mqtt's mqtt devices are not included on purpose - too broad) or any device that reports a battery level;
  * a problem is: every entity of the device's own integration unavailable for unavailable_minutes (15; what another integration adds
    to the same device does not count), or a battery device that sent nothing at all
    (no state report of any of its entities) for silent_hours (4). Both clocks start again at a Home Assistant start, so a restart
    never alerts by itself;
  * a new problem is pushed once through jarvis.notify_admins (channel Alerts, tag sensor-health) and listed in a notification in
    Home Assistant's bell; a device that recovers is forgotten (it alerts again if it fails again); when all are fine the bell
    notification goes;
  * the label "No health alerts" on a device's entity leaves that entity out (all entities labelled = the device is left out).

The heating rules of step 200 treat such sensors as "not reliable" (no heating on a sensor that is not heard). Nothing here names
a home, a room or a device: everything is read live.
"""
from __future__ import annotations

import logging

from . import kit_automations as ka

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_health"
AUTO_LABEL = "JARVIS sensor health"
HELPER = "input_text.sensor_health_alerted"
AUTO_ID = "jarvis_sensor_health"
SKIP_LABEL = "No health alerts"
INTEGRATIONS = ["zha", "zwave_js", "deconz"]
PACK = ka.Pack(KEY, "jarvis.sensor_health", AUTO_LABEL, "mdi:heart-pulse", "jh_sensor_health")

# The problems now: a list of "<device id, 8 characters>|<device name>|<what>", sorted. Variables: integrations, skip_label,
# unavailable_minutes, silent_hours. Offline goes by the entities of the device's primary config entry; without any, by all of them.
_OWN = ("{%- set prim = device_attr(d, 'primary_config_entry') -%}{%- set guests = integration_entities('battery_notes') -%}"
        "{%- set mine = namespace(l=[]) -%}"
        "{%- for e in ents if states[e] is not none and e not in guests and (not prim or config_entry_id(e) == prim) -%}"
        "{%- set mine.l = mine.l + [e] -%}{%- endfor -%}{%- set mine.l = mine.l or ents -%}")
TPL_PROBLEMS = (
    "{%- set t = as_timestamp(now()) -%}"
    "{%- set skip = label_entities(skip_label) -%}"
    "{%- set dv = namespace(l=[], bat=[]) -%}"
    "{%- for s in states.sensor if s.attributes.device_class == 'battery' -%}"
    "{%- set d = device_id(s.entity_id) -%}{%- if d -%}{%- set dv.bat = dv.bat + [d] -%}{%- endif -%}{%- endfor -%}"
    "{%- for i in integrations -%}{%- for e in integration_entities(i) -%}"
    "{%- set d = device_id(e) -%}{%- if d -%}{%- set dv.l = dv.l + [d] -%}{%- endif -%}{%- endfor -%}{%- endfor -%}"
    "{%- set out = namespace(l=[]) -%}"
    "{%- for d in (dv.l + dv.bat) | unique | sort -%}"
    "{%- set ents = device_entities(d) | reject('in', skip) | list -%}" + _OWN +
    "{%- set ns = namespace(n=0, own=0, unav=0, since=0, heard=0) -%}"
    "{%- for e in ents if states[e] is not none -%}"
    "{%- set s = states[e] -%}{%- set ns.n = ns.n + 1 -%}"
    "{%- set ns.heard = [ns.heard, as_timestamp(s.last_reported, 0)] | max -%}"
    "{%- if e in mine.l -%}{%- set ns.own = ns.own + 1 -%}{%- endif -%}"
    "{%- if e in mine.l and s.state == 'unavailable' -%}{%- set ns.unav = ns.unav + 1 -%}"
    "{%- set ns.since = [ns.since, as_timestamp(s.last_changed, 0)] | max -%}{%- endif -%}"
    "{%- endfor -%}"
    "{%- set name = device_attr(d, 'name_by_user') or device_attr(d, 'name') or d -%}"
    "{%- if ns.own > 0 and ns.unav == ns.own and t - ns.since >= unavailable_minutes * 60 -%}"
    "{%- set out.l = out.l + [d[:8] ~ '|' ~ name ~ '|offline'] -%}"
    "{%- elif ns.n > 0 and d in dv.bat and t - ns.heard >= silent_hours * 3600 -%}"
    "{%- set out.l = out.l + [d[:8] ~ '|' ~ name ~ '|silent'] -%}"
    "{%- endif -%}"
    "{%- endfor -%}"
    "{{ out.l }}"
)
# The helper holds the reported ids. When they do not fit in its 255 characters it starts with "*<number of problems>": then
# something is new only when there are more problems than that.
TPL_NEW = ("{%- set had = (states('" + HELPER + "') | string).split(',') -%}"
           "{%- set over = had[0][1:] | int(0) if had[0].startswith('*') else none -%}"
           "{{ [] if over is not none and problems | count <= over else "
           "problems | reject('match', '^(' ~ (had | reject('match', '\\\\*') | select | join('|') or 'x^') ~ ')\\\\|') | list }}")
TPL_IDS = ("{%- set ids = problems | map('regex_replace', '\\\\|.*$', '') | join(',') -%}"
           "{{ ids if ids | length <= 255 else ('*' ~ (problems | count) ~ ',' ~ ids)[:255] }}")
# the texts before, replaced in an automation that was made earlier (the rest of it is yours and stays)
OLD_TPL_NEW = ("{%- set had = (states('" + HELPER + "') | string).split(',') -%}"
               "{{ problems | reject('match', '^(' ~ (had | select | join('|') or 'x^') ~ ')\\\\|') | list }}")
OLD_TPL_PROBLEMS = (TPL_PROBLEMS.replace(_OWN, "").replace("namespace(n=0, own=0, unav=0", "namespace(n=0, unav=0")
                    .replace("{%- if e in mine.l -%}{%- set ns.own = ns.own + 1 -%}{%- endif -%}", "").replace("e in mine.l and ", "")
                    .replace("ns.own > 0 and ns.unav == ns.own", "ns.n > 0 and ns.unav == ns.n"))
OLD_TPL_IDS = "{{ (problems | map('regex_replace', '\\\\|.*$', '') | join(','))[:255] }}"
TPL_LINES = ("{%- set ns = namespace(l=[]) -%}{%- for p in problems -%}{%- set x = p.split('|') -%}"
             "{%- set ns.l = ns.l + [x[1] ~ (' - offline for ' ~ unavailable_minutes ~ '+ min' if x[2] == 'offline' "
             "else ' - no report for ' ~ silent_hours ~ '+ h')] -%}{%- endfor -%}{{ ns.l | join('\\n') }}")


def config() -> dict:
    return {
        "id": AUTO_ID,
        "alias": "Sensor health alerts",
        "description": (
            "Made by JARVIS (Settings > Optional pages > Sensor health alerts); yours to edit. Every 10 minutes: a sensor device (of the "
            "integrations listed in the variables, or with a battery level) whose own entities are all unavailable for unavailable_minutes, "
            "or a battery device that reported nothing for silent_hours, is pushed once to the admin alerts phones "
            "(jarvis.notify_admins) and listed in the bell; recovered devices are forgotten. The label '%s' leaves an entity out. "
            "A Home Assistant start restarts both clocks." % SKIP_LABEL),
        "mode": "single",
        "max_exceeded": "silent",
        "trigger_variables": {"integrations": list(INTEGRATIONS), "skip_label": SKIP_LABEL, "unavailable_minutes": 15,
                              "silent_hours": 4},
        "triggers": [{"alias": "Every 10 minutes", "trigger": "time_pattern", "minutes": "/10"}],
        "conditions": [],
        "actions": [
            {"variables": {"problems": TPL_PROBLEMS}},
            {"variables": {"new": TPL_NEW, "ids": TPL_IDS, "lines": TPL_LINES}},
            {"if": [{"condition": "template", "value_template": "{{ new | count > 0 }}"}],
             "then": [{"alias": "Push the new problems to the admin alerts phones", "action": "jarvis.notify_admins",
                       "continue_on_error": True,
                       "data": {"title": "Sensor problem", "tag": "sensor-health", "dedupe_minutes": 0,
                                "message": ("{%- set ns = namespace(l=[]) -%}{%- for p in new -%}{%- set ns.l = ns.l + [p.split('|')[1]] -%}"
                                            "{%- endfor -%}{{ ns.l | join(', ') }}: not heard - check its battery or its connection")}}]},
            {"if": [{"condition": "template", "value_template": "{{ problems | count > 0 }}"}],
             "then": [{"action": "persistent_notification.create",
                       "data": {"notification_id": "jarvis-sensor-health", "title": "Sensor problems", "message": "{{ lines }}"}}],
             "else": [{"action": "persistent_notification.dismiss", "data": {"notification_id": "jarvis-sensor-health"}}]},
            {"if": [{"condition": "template", "value_template": "{{ states('" + HELPER + "') != ids }}"}],
             "then": [{"alias": "Remember what was reported (recovered devices are forgotten)", "action": "input_text.set_value",
                       "target": {"entity_id": HELPER}, "data": {"value": "{{ ids }}"}}]},
        ],
    }


async def _configs(hass) -> list:
    return [config()]


async def _helpers(hass) -> None:
    await ka.ensure_helper(hass, "input_text", "sensor_health_alerted",
                           {"name": "Sensor health alerted", "min": 0, "max": 255, "mode": "text", "icon": "mdi:heart-pulse"})
    ka.ensure_label(hass, SKIP_LABEL, icon="mdi:heart-off", description="JARVIS: no health alerts for this entity or device")
    try:
        await ka.patch_text(hass, [AUTO_ID], [(OLD_TPL_NEW, TPL_NEW), (OLD_TPL_IDS, TPL_IDS),
                                            (OLD_TPL_PROBLEMS, TPL_PROBLEMS)])
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: the sensor health automation was not updated: %s", type(exc).__name__)


def panel_config(hass) -> dict:
    return {"jh_health_status": dict(PACK.st(hass).get("status") or {})}


async def async_sync(hass) -> dict:
    return await PACK.sync(hass, _configs, _helpers)


async def async_switch(hass, on: bool) -> None:
    await PACK.switch(hass, on, _configs, _helpers)


async def async_setup(hass, entry) -> None:
    await PACK.setup(hass, entry, _configs, _helpers)
