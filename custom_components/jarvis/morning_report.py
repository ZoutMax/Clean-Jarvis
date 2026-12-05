"""Clean Jarvis step 480: Morning report (JARVIS option "Morning report", jh_opt_report, off by default).

Switching it on makes ONE ordinary automation, "Morning report" (id jarvis_morning_report, label "JARVIS morning report"; yours to read
and edit in Settings > Automations; its settings are its variables) and the label "Wake time". Once a day it sends ONE message to the
admin phones on the low-priority Info channel (never the Alerts channel; the same tag every day, so a repeat replaces the old one):

  * when: at the wake time of the day, or at report_time (08:00) when there is none. The wake time is the state of an entity that
    carries the label "Wake time" (a time helper "07:00", or a timestamp sensor whose time is today); with several, the first one that
    gives a time. The automation runs every minute but only does anything in the minute that is the report time, and at most once
    in min_gap_hours (18) hours. It has no start trigger: a Home Assistant start or an automation reload never sends it;
  * what: ONLY what needs attention, at most max_lines (6) lines per section, then "+N more":
      - offline devices: every entity of the device unavailable for offline_minutes (30); entities and devices labelled "Offline is
        normal" and disabled entities (they have no state) never count;
      - integrations failing: configuration entries in a setup error / retry state (a small service, jarvis.failing_integrations,
        gives the list; a Home Assistant that started less than offline_minutes ago says nothing yet);
      - low batteries: a battery sensor (device class battery) under battery_below (20) %, or a battery binary sensor that is on;
      - heaters on for more than heater_hours (6) hours without a break: a switch or climate labelled "Heater", "Self-regulating
        heater" or "Manual heater" (a labelled device counts through its only switch / climate; a climate only while it is heating);
      - watchdog findings: any entity whose id or name matches watchdog_pattern (a regular expression, default "watchdog.*finding")
        with a number above 0 or a text that is not one of watchdog_ignore;
  * nothing to report: the single message "All fine".

Nothing here names a home, a person, a room or a device: everything is read live, so added, renamed or removed devices are followed.
"""
from __future__ import annotations

import logging
import time

from . import kit_automations as ka

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_report"
AUTO_LABEL = "JARVIS morning report"
AUTO_ID = "jarvis_morning_report"
WAKE_LABEL = "Wake time"
OFFLINE_OK_LABEL = "Offline is normal"
HEATER_LABELS = ["Heater", "Self-regulating heater", "Manual heater"]
SERVICE = "failing_integrations"
PACK = ka.Pack(KEY, "jarvis.morning_report", AUTO_LABEL, "mdi:weather-sunset-up", "jh_morning_report")

# The time the report is due now: the wake time of today (the state of an entity labelled wake_label: "07:30" or "07:30:00", or a
# timestamp that is today) else report_time. Variables: wake_label, report_time.
TPL_TARGET = (
    "{%- set ns = namespace(w='') -%}"
    "{%- for e in label_entities(wake_label) -%}"
    "{%- set v = states(e) | string -%}"
    "{%- if ns.w != '' -%}"
    "{%- elif v is match('^[0-9]{1,2}:[0-9]{2}') -%}"
    "{%- set ns.w = '%02d:%s' % (v.split(':')[0] | int, v.split(':')[1][:2]) -%}"
    "{%- elif v is match('^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}') -%}"
    "{%- set d = as_datetime(v) | as_local -%}"
    "{%- if d.strftime('%Y-%m-%d') == now().strftime('%Y-%m-%d') -%}{%- set ns.w = d.strftime('%H:%M') -%}{%- endif -%}"
    "{%- endif -%}{%- endfor -%}"
    "{{ ns.w if ns.w != '' else report_time }}"
)
# True in the minute the report is due, and not again within min_gap_hours of the last run. Variables: target, min_gap_hours; this.
TPL_DUE = (
    "{%- set lt = as_timestamp(this.attributes.get('last_triggered'), 0) if this is defined and this.attributes is defined "
    "and this.attributes.get('last_triggered') else 0 -%}"
    "{{ now().strftime('%H:%M') == target and now().timestamp() - lt >= min_gap_hours * 3600 }}"
)

# Offline devices: lines "<device name> - offline <n> min". Variables: skip_label, offline_minutes.
TPL_OFFLINE = (
    "{%- set t = as_timestamp(now()) -%}"
    "{%- set skip = label_entities(skip_label) -%}{%- set skipd = label_devices(skip_label) -%}"
    "{%- set dv = namespace(l=[]) -%}"
    "{%- for s in states if s.state == 'unavailable' -%}{%- set d = device_id(s.entity_id) -%}"
    "{%- if d and d not in skipd -%}{%- set dv.l = dv.l + [d] -%}{%- endif -%}{%- endfor -%}"
    "{%- set out = namespace(l=[]) -%}"
    "{%- for d in dv.l | unique | sort -%}"
    "{%- set ns = namespace(n=0, unav=0, since=0) -%}"
    "{%- for e in device_entities(d) | reject('in', skip) if states[e] is not none -%}"
    "{%- set s = states[e] -%}{%- set ns.n = ns.n + 1 -%}"
    "{%- if s.state == 'unavailable' -%}{%- set ns.unav = ns.unav + 1 -%}"
    "{%- set ns.since = [ns.since, as_timestamp(s.last_changed, 0)] | max -%}{%- endif -%}"
    "{%- endfor -%}"
    "{%- if ns.n > 0 and ns.unav == ns.n and t - ns.since >= offline_minutes * 60 -%}"
    "{%- set out.l = out.l + [(device_attr(d, 'name_by_user') or device_attr(d, 'name') or d) ~ ' - offline ' "
    "~ ((t - ns.since) / 60) | int ~ ' min'] -%}"
    "{%- endif -%}{%- endfor -%}"
    "{{ out.l | sort }}"
)

# Low batteries: "<name> - <n> %" (a level under battery_below) or "<name> - low" (a battery binary sensor that is on).
# Variables: skip_label (an entity labelled Offline is normal is left out), battery_below.
TPL_BATTERY = (
    "{%- set skip = label_entities(skip_label) -%}"
    "{%- set out = namespace(l=[]) -%}"
    "{%- for s in states.sensor if s.attributes.device_class == 'battery' and s.entity_id not in skip "
    "and s.state | is_number and s.state | float(0) < battery_below -%}"
    "{%- set out.l = out.l + [s.name ~ ' - ' ~ (s.state | float(0) | round(0) | int) ~ ' %'] -%}{%- endfor -%}"
    "{%- for s in states.binary_sensor if s.attributes.device_class == 'battery' and s.state == 'on' "
    "and s.entity_id not in skip -%}"
    "{%- set out.l = out.l + [s.name ~ ' - low'] -%}{%- endfor -%}"
    "{{ out.l | sort }}"
)

# Heaters on for heater_hours without a break: "<name> - on for <n> h". Variables: heater_labels, heater_hours.
TPL_HEATERS = (
    "{%- set t = as_timestamp(now()) -%}"
    "{%- set cand = namespace(l=[]) -%}"
    "{%- for lab in heater_labels -%}"
    "{%- for e in label_entities(lab) if e is match('(switch|climate)[.]') -%}{%- set cand.l = cand.l + [e] -%}{%- endfor -%}"
    "{%- for d in label_devices(lab) -%}{%- set de = device_entities(d) | select('match', '(switch|climate)[.]') | list -%}"
    "{%- if de | count == 1 -%}{%- set cand.l = cand.l + de -%}{%- endif -%}{%- endfor -%}"
    "{%- endfor -%}"
    "{%- set out = namespace(l=[]) -%}"
    "{%- for e in cand.l | unique | sort -%}{%- set s = states[e] -%}"
    "{%- if s is not none and s.state not in ['off', 'unavailable', 'unknown'] "
    "and (not e.startswith('climate.') or state_attr(e, 'hvac_action') in [none, 'heating']) "
    "and t - as_timestamp(s.last_changed, 0) >= heater_hours * 3600 -%}"
    "{%- set out.l = out.l + [s.name ~ ' - on for ' ~ (((t - as_timestamp(s.last_changed, 0)) / 3600) | round(1)) ~ ' h'] -%}"
    "{%- endif -%}{%- endfor -%}"
    "{{ out.l | sort }}"
)

# Watchdog findings: "<name> - <state>". Variables: watchdog_pattern (regular expression, case ignored), watchdog_ignore.
TPL_WATCHDOG = (
    "{%- set pat = watchdog_pattern | lower -%}"
    "{%- set out = namespace(l=[]) -%}"
    "{%- for s in states if (s.entity_id ~ ' ' ~ s.name) | lower is search(pat) -%}"
    "{%- set v = s.state | string -%}"
    "{%- if v | is_number -%}{%- if v | float(0) > 0 -%}{%- set out.l = out.l + [s.name ~ ' - ' ~ v] -%}{%- endif -%}"
    "{%- elif (v | trim | lower) not in watchdog_ignore -%}{%- set out.l = out.l + [s.name ~ ' - ' ~ v[:80]] -%}{%- endif -%}"
    "{%- endfor -%}"
    "{{ out.l | sort }}"
)

# The message: only the sections that have lines, each at most max_lines lines then "+N more"; "All fine" when there are none.
# Variables: offline, failing, batteries, heaters, watchdog (lists of lines), max_lines.
TPL_MESSAGE = (
    "{%- set secs = [['Offline devices', offline], ['Integrations failing', failing], ['Low batteries', batteries], "
    "['Heaters on a long time', heaters], ['Watchdog findings', watchdog]] -%}"
    "{%- set ns = namespace(parts=[]) -%}"
    "{%- for sec in secs if sec[1] | count > 0 -%}"
    "{%- set lines = namespace(t=sec[0] ~ ' (' ~ (sec[1] | count) ~ '):') -%}"
    "{%- for i in sec[1][:max_lines] -%}{%- set lines.t = lines.t ~ '\\n- ' ~ i -%}{%- endfor -%}"
    "{%- if sec[1] | count > max_lines -%}{%- set lines.t = lines.t ~ '\\n+' ~ (sec[1] | count - max_lines) ~ ' more' -%}{%- endif -%}"
    "{%- set ns.parts = ns.parts + [lines.t] -%}"
    "{%- endfor -%}"
    "{{ ns.parts | join('\\n\\n') if ns.parts | count > 0 else 'All fine' }}"
)

DEFAULTS = {
    "report_time": "08:00", "offline_minutes": 30, "battery_below": 20, "heater_hours": 6, "max_lines": 6, "min_gap_hours": 18,
    "watchdog_pattern": "watchdog.*finding",
    "watchdog_ignore": ["", "unavailable", "unknown", "none", "off", "ok", "false", "no", "clear", "0"],
    "wake_label": WAKE_LABEL, "skip_label": OFFLINE_OK_LABEL, "heater_labels": list(HEATER_LABELS),
}


def config() -> dict:
    return {
        "id": AUTO_ID,
        "alias": "Morning report",
        "description": (
            "Made by JARVIS (Settings > Optional pages > Morning report); yours to edit. Once a day, at the wake time (the entity "
            "labelled '%s') or at report_time when there is none, ONE low-priority message (channel Info, always the same tag) to "
            "the admin phones with only what needs attention: devices offline for offline_minutes (not those labelled '%s'), "
            "integrations failing, batteries under battery_below %%, heaters on for heater_hours without a break, and watchdog "
            "findings (entities matching watchdog_pattern). Nothing to report: 'All fine'. Each section shows max_lines lines, "
            "then '+N more'. It has no start trigger, so a Home Assistant start or an automation reload never sends it."
            % (WAKE_LABEL, OFFLINE_OK_LABEL)),
        "mode": "single",
        "max_exceeded": "silent",
        "trigger_variables": dict(DEFAULTS),
        "variables": {"target": TPL_TARGET},
        "triggers": [{"alias": "Every minute (it only acts in the minute the report is due)", "trigger": "time_pattern", "minutes": "/1"}],
        "conditions": [{"alias": "Only in the minute the report is due, once a day", "condition": "template", "value_template": TPL_DUE}],
        "actions": [
            {"alias": "Integrations that failed to start (a small JARVIS service)", "action": "jarvis." + SERVICE,
             "continue_on_error": True, "data": {"minutes": "{{ offline_minutes }}"}, "response_variable": "failing_resp"},
            {"variables": {
                "offline": TPL_OFFLINE, "batteries": TPL_BATTERY, "heaters": TPL_HEATERS, "watchdog": TPL_WATCHDOG,
                "failing": "{{ failing_resp.entries if failing_resp is defined and failing_resp is mapping and failing_resp.entries is defined else [] }}"}},
            {"variables": {"report": TPL_MESSAGE}},
            {"alias": "ONE low-priority message to the admin phones (the Info channel, the same tag replaces yesterday's)",
             "action": "jarvis.notify_admins", "continue_on_error": True,
             "data": {"title": "Morning report", "message": "{{ report }}", "tag": "morning-report", "channel": "Info",
                      "importance": "low", "dedupe_minutes": 0}},
        ],
    }


# ---- the failing integrations list (the one thing templates cannot read)
def select_failing(rows: list, ok_ids: set, up_seconds: float, minutes: float) -> list:
    """The "<title> (<domain>)" lines of configuration entries in a setup error / retry state. rows: {title, domain, labels (those
    of its devices, a list of sets)}; an entry whose every device carries a label in ok_ids ("Offline is normal") is left out; a
    Home Assistant that started less than `minutes` ago says nothing (integrations are still starting)."""
    if up_seconds < float(minutes or 0) * 60:
        return []
    out = []
    for r in rows:
        devs = r.get("labels") or []
        if devs and all(set(d) & ok_ids for d in devs):
            continue
        out.append("%s (%s)" % (r.get("title") or r.get("domain"), r.get("domain")))
    return sorted(set(out))


def failing_entries(hass, minutes) -> list:
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import device_registry as dr
    try:
        from .login_screen import _offline_ok_ids
        ok_ids = _offline_ok_ids(hass)
    except Exception:  # noqa: BLE001
        ok_ids = set()
    devices = dr.async_get(hass)
    rows = []
    for e in hass.config_entries.async_entries():
        if e.state not in (ConfigEntryState.SETUP_ERROR, ConfigEntryState.SETUP_RETRY):
            continue
        labs = [set(getattr(d, "labels", None) or ()) for d in dr.async_entries_for_config_entry(devices, e.entry_id)]
        rows.append({"title": getattr(e, "title", None), "domain": e.domain, "labels": labs})
    started = hass.data.get("jh_morning_report_started") or time.time()
    return select_failing(rows, ok_ids, time.time() - started, minutes)


async def _svc_failing(hass, call) -> dict:
    await ka.check_admin(hass, call)
    try:
        minutes = float(call.data.get("minutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    return {"entries": failing_entries(hass, minutes)}


async def _configs(hass) -> list:
    return [config()]


async def _helpers(hass) -> None:
    ka.ensure_label(hass, WAKE_LABEL, icon="mdi:alarm", description="JARVIS: the state of this entity (a time) is when the morning report is sent")
    ka.ensure_label(hass, OFFLINE_OK_LABEL, icon="mdi:power-plug-off", description="JARVIS: this device may be offline")


def panel_config(hass) -> dict:
    return {"jh_report_status": dict(PACK.st(hass).get("status") or {})}


async def async_sync(hass) -> dict:
    return await PACK.sync(hass, _configs, _helpers)


async def async_switch(hass, on: bool) -> None:
    await PACK.switch(hass, on, _configs, _helpers)


async def async_setup(hass, entry) -> None:
    import voluptuous as vol
    from homeassistant.core import SupportsResponse
    hass.data.setdefault("jh_morning_report_started", time.time())
    if not hass.services.has_service("jarvis", SERVICE):
        async def handler(call):
            return await _svc_failing(hass, call)
        hass.services.async_register("jarvis", SERVICE, handler, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA),
                                     supports_response=SupportsResponse.ONLY)

        def _gone():
            try:
                hass.services.async_remove("jarvis", SERVICE)
            except Exception:  # noqa: BLE001
                pass
        entry.async_on_unload(_gone)
    await PACK.setup(hass, entry, _configs, _helpers)
