"""Clean Jarvis step 547: a "Good night" script.

One ordinary Home Assistant script (scripts.yaml, the file and format the script editor writes, label "JARVIS good night"):
Night mode on in the sleeping rooms (every switch or helper labelled "Night mode"), every lamp off (except lamps labelled
"No presence lighting"), every heater labelled "Heater" off (never "Manual heater"; a thermostat that cannot switch off goes to 16),
and, when the presence-heating helper exists, those rooms count as a deliberate off so the heater stays off. Everything is read
from Home Assistant when the script runs; nothing names a home, a person, a room or a device.

Made once, by id, at JARVIS start. A script with that id (yours, or one you changed) is never rewritten; one you deleted is not made
again. Open, edit, rename or delete it in Settings > Automations & scenes > Scripts; put it on a dashboard as you like.
"""
from __future__ import annotations

import asyncio
import logging
import os

_LOGGER = logging.getLogger(__name__)

SCRIPT_ID = "good_night"
LABEL_NAME = "JARVIS good night"
STORE_KEY = "jarvis.good_night"
PAUSES = "input_text.heating_manual_pauses"

_ENTS = ("{%- set ns = namespace(out=[], dev=label_devices('LBL'), ids=[]) -%}"
         "{%- for e in label_entities('LBL') if e.split('.')[0] in DOMAINS %}{% set ns.out = ns.out + [e] %}{% endfor -%}"
         "{%- for d in ns.dev %}{% for i in device_attr(d, 'identifiers') or [] %}{% set ns.ids = ns.ids + [i[1]] %}{% endfor %}{% endfor -%}"
         # of a labelled device (or its twin: the same identifier, e.g. local + cloud) only the main switch, named like the device
         # or an outlet, or its climate: never its child lock or other switches. The same reading as Room heating.
         "{%- for s in states if s.domain in DOMAINS and device_id(s.entity_id) -%}{%- set d = device_id(s.entity_id) -%}"
         "{%- set tw = namespace(v=d in ns.dev) -%}"
         "{%- for i in device_attr(d, 'identifiers') or [] if i[1] in ns.ids %}{% set tw.v = true %}{% endfor -%}"
         "{%- if tw.v and (s.domain == 'climate' or s.name == (device_attr(d, 'name_by_user') or device_attr(d, 'name')) or s.attributes.device_class == 'outlet') %}{% set ns.out = ns.out + [s.entity_id] %}{% endif -%}"
         "{%- endfor -%}{{ ns.out | unique | list }}")


def _ents(label: str, domains: str) -> str:
    return _ENTS.replace("LBL", label).replace("DOMAINS", domains)


def script_config() -> dict:
    heat_sw = _ents("heater", "['switch', 'fan']")
    heat_cl = _ents("heater", "['climate']")
    man = _ents("manual_heater", "['switch', 'fan', 'climate']")
    return {
        "alias": "Good night",
        "icon": "mdi:weather-night",
        "mode": "single",
        "description": "Night mode on in the sleeping rooms, lights off, heaters off. Made by JARVIS; edit or delete it here.",
        "sequence": [
            {"alias": "Sleeping rooms: the switches and helpers labelled Night mode",
             "variables": {"night_off": "{{ (label_entities('night_mode') | select('match', '^(input_boolean|switch)[.]') | list)"
                                        " | reject('is_state', 'on') | list }}"}},
            {"alias": "Night mode on", "if": [{"condition": "template", "value_template": "{{ night_off | count > 0 }}"}],
             "then": [{"action": "homeassistant.turn_on", "target": {"entity_id": "{{ night_off }}"}, "continue_on_error": True},
                      {"delay": {"seconds": 6}}]},
            {"alias": "Every lamp that is on (not labelled No presence lighting)",
             "variables": {"lights_off": "{{ states.light | selectattr('state', 'eq', 'on') | map(attribute='entity_id')"
                                         " | reject('in', label_entities('no_presence_lighting')) | list }}"}},
            {"alias": "All lamps off", "if": [{"condition": "template", "value_template": "{{ lights_off | count > 0 }}"}],
             "then": [{"action": "light.turn_off", "target": {"entity_id": "{{ lights_off }}"}, "continue_on_error": True}]},
            {"alias": "Heaters that are on (label Heater, not Manual heater)",
             "variables": {"manual": man, "heat_switches": heat_sw, "heat_climates": heat_cl,   # each list is its own template
                           "off_switches": "{{ heat_switches | reject('in', manual) | select('is_state', 'on') | list }}",
                           "off_climates": "{{ heat_climates | reject('in', manual) | reject('is_state', 'off')"
                                           " | reject('is_state', 'unavailable') | list }}",
                           "off_areas": "{{ (off_switches + off_climates) | map('area_id') | reject('none') | unique | list }}"}},
            {"alias": "Heater switches off", "if": [{"condition": "template", "value_template": "{{ off_switches | count > 0 }}"}],
             "then": [{"action": "homeassistant.turn_off", "target": {"entity_id": "{{ off_switches }}"}, "continue_on_error": True}]},
            {"action": "climate.turn_off",
             "target": {"entity_id": "{% set ns = namespace(e=[]) %}{% for s in states.climate if s.entity_id in off_climates %}"
                                     "{% if s.attributes.supported_features | int(0) | bitwise_and(128) %}{% set ns.e = ns.e + [s.entity_id] %}"
                                     "{% endif %}{% endfor %}{{ ns.e }}"},
             "continue_on_error": True},
            {"action": "climate.set_temperature",
             "target": {"entity_id": "{% set ns = namespace(e=[]) %}{% for s in states.climate if s.entity_id in off_climates %}"
                                     "{% if not (s.attributes.supported_features | int(0) | bitwise_and(128)) and "
                                     "s.attributes.supported_features | int(0) | bitwise_and(1) %}{% set ns.e = ns.e + [s.entity_id] %}"
                                     "{% endif %}{% endfor %}{{ ns.e }}"},
             "data": {"temperature": 16}, "continue_on_error": True},
            {"alias": "Presence heating: count it as a deliberate off, so the heater stays off",
             "if": [{"condition": "template", "value_template": "{{ off_areas | count > 0 and states." + PAUSES + " is defined }}"}],
             "then": [{"action": "input_text.set_value", "target": {"entity_id": PAUSES},
                       "data": {"value": "{% set ns = namespace(l=[]) %}{% for p in states('" + PAUSES + "').split(';') "
                                         "if '=' in p and p.split('=')[0] not in off_areas %}{% set ns.l = ns.l + [p] %}{% endfor %}"
                                         "{% for a in off_areas %}{% set ns.l = ns.l + [a ~ '=' ~ (now().timestamp() | int)] %}{% endfor %}"
                                         "{{ ns.l | join(';') }}"},
                       "continue_on_error": True}]},
        ],
    }


def path(hass) -> str:
    return hass.config.path("scripts.yaml")


def read_file(p: str) -> dict:
    """The scripts in the file (a dict), {} when there is no file or it is empty. ValueError for any other layout."""
    if not os.path.exists(p):
        return {}
    from homeassistant.util.yaml import load_yaml
    data = load_yaml(p)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("scripts.yaml is not a dictionary of scripts")
    return data


def write_file(p: str, data: dict) -> None:
    from homeassistant.util.file import write_utf8_file_atomic
    from homeassistant.util.yaml import dump
    write_utf8_file_atomic(p, dump(data))


async def ensure(hass) -> bool:
    """Make the script once. True when it was added now."""
    from homeassistant.helpers.storage import Store
    store = Store(hass, 1, STORE_KEY, private=True)
    mem = dict(await store.async_load() or {})
    if mem.get("made"):
        return False
    data = await hass.async_add_executor_job(read_file, path(hass))
    if SCRIPT_ID not in data:
        data = dict(data)
        data[SCRIPT_ID] = script_config()
        await hass.async_add_executor_job(write_file, path(hass), data)
        await hass.services.async_call("script", "reload", {}, blocking=True)
        added = True
    else:
        added = False
    mem["made"] = True
    await store.async_save(mem)
    if added:
        try:
            from . import kit_automations as ka
            from homeassistant.helpers import entity_registry as er
            eid = er.async_get(hass).async_get_entity_id("script", "script", SCRIPT_ID)
            lab = ka.ensure_label(hass, LABEL_NAME, icon="mdi:weather-night", description="Made by JARVIS: Good night")
            if eid:
                ka.add_label(hass, eid, lab)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS good night: label not set: %s", exc)
    return added


async def async_setup(hass, entry) -> None:
    async def run(_e=None):
        try:
            await ensure(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS good night: script not made: %s", exc)

    if getattr(hass, "is_running", True):
        hass.async_create_background_task(run(), "jarvis good night")
        return
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.core import callback

    @callback
    def _started(_e=None):
        hass.async_create_task(run())

    unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)

    def _safe():
        try:
            unsub()
        except Exception:  # noqa: BLE001
            pass
    entry.async_on_unload(_safe)
