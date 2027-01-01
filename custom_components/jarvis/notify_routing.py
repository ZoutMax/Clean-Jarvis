"""Clean Jarvis step 190: notification routing per category.

JARVIS used ONE notify service for everything it pushes. On a household install that is notify.notify (every phone, also
other people's) or, after the owner silenced it, notify.persistent_notification (nothing reaches a phone, not even a real
alert). Pushes are now routed by what they are:

  ALERT    intrusion, hazard, safety, a system failure. To the phones of every RESIDENT (persons without the not-resident
           label, step 186; never the JARVIS user, step 187). A private alert (sentinel, system) goes to the persons who carry
           the "Admin alerts" label instead (a setting, default "Admin alerts"); when nobody carries it, to the
           administrators' own phones as before (jh_notify). Android channel "Alerts", importance/priority high, ttl 0, a tag
           per source (a repeat replaces the old one on the phone) and the same alert is sent at most once per 30 minutes.
  MESSAGE  something a person asked for: JARVIS's send_notification, the answer watcher. Only to the asking login's own
           phones (channel "Messages"); never to anyone else's.
  INFO     briefings, an appliance that finished, observer notes that are not about security, suggestions, routine
           predictions, "I did X". Home Assistant's notifications (the bell) for household info; JARVIS's log (administrators
           only) for private info. A push on channel "Info" (low) is opt-in: "briefings only" (default) or "all info".

A person's phones are found live: the Home Assistant apps signed in with that person's login and the apps whose device carries
one of the person's trackers (a phone is chosen by its own registration, jh_notify.jh_phone_service, never by a name alone).
Per category: push on/off and "quiet in quiet hours" (JARVIS's own quiet hours). Nothing here names a person, room or device.
Settings > Notification routing; jh_notify_routing off = the behaviour before this step.
"""
from __future__ import annotations

import logging
import re
import time

_LOGGER = logging.getLogger(__name__)

ALERT, MESSAGE, INFO = "alert", "message", "info"
CATEGORIES = (ALERT, MESSAGE, INFO)
CHANNELS = {ALERT: "Alerts", MESSAGE: "Messages", INFO: "Info"}

OPT_ON = "jh_notify_routing"
OPT_LABEL = "jh_admin_alerts_label"
DEFAULT_LABEL = "Admin alerts"
OPT_PUSH = {ALERT: "jh_push_alerts", MESSAGE: "jh_push_messages", INFO: "jh_push_info"}
OPT_QUIET = {ALERT: "jh_quiet_alerts", MESSAGE: "jh_quiet_messages", INFO: "jh_quiet_info"}
DEFAULT_QUIET = {ALERT: False, MESSAGE: False, INFO: True}
INFO_CHOICES = ("off", "briefing", "all")
DEFAULT_INFO = "briefing"
DEDUPE_S = 1800
BELL, LOG = "bell", "held:jarvis_log"

BOOL_KEYS = (OPT_ON, OPT_PUSH[ALERT], OPT_PUSH[MESSAGE]) + tuple(OPT_QUIET.values())
_SENT: dict = {}   # (tag, message) -> time sent, for the 30-minute alert dedupe


def _opt(hass, key, default=None):
    try:
        from . import jarvis_config
        from .directive_helper import get_entry
        value = jarvis_config.runtime_get(hass, get_entry(hass), key, default)
    except Exception:  # noqa: BLE001
        return default
    return default if value is None else value


def _bool(hass, key, default) -> bool:
    value = _opt(hass, key, default)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "on", "yes")
    return bool(value)


def routing_on(hass) -> bool:
    """Routing per category is on (default). Off: everything goes where it went before."""
    return _bool(hass, OPT_ON, True)


def clean_info(value) -> str:
    if value in INFO_CHOICES:
        return value
    raise ValueError("Info pushes must be one of: " + ", ".join(INFO_CHOICES))


def info_mode(hass) -> str:
    value = _opt(hass, OPT_PUSH[INFO], DEFAULT_INFO)
    return value if value in INFO_CHOICES else DEFAULT_INFO


def _norm(text) -> str:
    return re.sub(r"[\s_\-]+", "_", str(text or "").strip().casefold()).strip("_")


def admin_label_ids(hass) -> set:
    """Label ids that mean "Admin alerts" (id or name matches the setting; case, spaces and dashes ignored)."""
    name = _opt(hass, OPT_LABEL, DEFAULT_LABEL)
    want = _norm(name if isinstance(name, str) and name.strip() else DEFAULT_LABEL)
    out = {want}
    try:
        from homeassistant.helpers import label_registry as lr
        for lab in list(lr.async_get(hass).async_list_labels()):
            lid = str(getattr(lab, "label_id", "") or "")
            if want in (_norm(lid), _norm(getattr(lab, "name", ""))):
                out.add(lid)
    except Exception:  # noqa: BLE001
        pass
    return {i for i in out if i}


def _labels_of(hass, entity_id) -> set:
    try:
        from homeassistant.helpers import entity_registry as er
        entry = er.async_get(hass).async_get(entity_id)
        return set(getattr(entry, "labels", None) or ()) if entry is not None else set()
    except Exception:  # noqa: BLE001
        return set()


def _jarvis_user(hass) -> str:
    try:
        from .jarvis_identity import configured_user
        return configured_user(hass) or ""
    except Exception:  # noqa: BLE001
        return ""


def resident_persons(hass) -> list:
    """Person states that get house alerts: not labelled not-resident (step 186), not the JARVIS user (step 187)."""
    try:
        from .residents import resident_states
        persons = resident_states(hass, "person")
    except Exception:  # noqa: BLE001
        persons = list(hass.states.async_all("person"))
    jarvis = _jarvis_user(hass)
    return [p for p in persons if not (jarvis and p.attributes.get("user_id") == jarvis)]


def owner_persons(hass) -> list:
    """Persons carrying the "Admin alerts" label (an explicit choice: it counts even for a non-resident or a non-admin)."""
    ids = admin_label_ids(hass)
    return [p for p in hass.states.async_all("person") if _labels_of(hass, p.entity_id) & ids]


def _mobile_entries(hass) -> list:
    try:
        return list(hass.config_entries.async_entries("mobile_app"))
    except Exception:  # noqa: BLE001
        return []


def person_phones(hass, person, entries=None) -> list:
    """notify service names (mobile_app_<device>) of this person's own phones: apps signed in with the person's login, and apps
    whose device carries one of the person's trackers. A service counts only when it reaches exactly that app."""
    from . import jh_notify
    entries = _mobile_entries(hass) if entries is None else entries
    if not entries:
        return []
    targets = jh_notify._jh_phone_targets(hass)
    uid = (getattr(person, "attributes", None) or {}).get("user_id")
    trackers = [t for t in ((getattr(person, "attributes", None) or {}).get("device_trackers") or []) if isinstance(t, str)]
    devices = set()
    try:
        from homeassistant.helpers import entity_registry as er
        ents = er.async_get(hass)
        for t in trackers:
            entry = ents.async_get(t)
            if entry is not None and getattr(entry, "device_id", None):
                devices.add(entry.device_id)
    except Exception:  # noqa: BLE001
        pass
    dev_entries = set()
    if devices:
        try:
            from homeassistant.helpers import device_registry as dr
            dreg = dr.async_get(hass)
            for dev_id in devices:
                dev = dreg.async_get(dev_id)
                from .integration_sync import jh_entry_ids   # step 571
                dev_entries |= set(jh_entry_ids(dev))
        except Exception:  # noqa: BLE001
            pass
    out = []
    for entry in entries:
        data = getattr(entry, "data", None) or {}
        mine = (uid and data.get("user_id") == uid) or getattr(entry, "entry_id", None) in dev_entries
        if not mine:
            continue
        service = jh_notify.jh_phone_service(hass, entry, entries, targets)
        if service and service not in out:
            out.append(service)
    return out


def user_phones(hass, user_id) -> list:
    """The phones of one login: its person's phones, plus apps signed in with that login when no person links it."""
    if not user_id:
        return []
    entries = _mobile_entries(hass)
    out = []
    for p in hass.states.async_all("person"):
        if p.attributes.get("user_id") == user_id:
            out += [s for s in person_phones(hass, p, entries) if s not in out]
    if not out:
        from . import jh_notify
        targets = jh_notify._jh_phone_targets(hass)
        for entry in entries:
            if (getattr(entry, "data", None) or {}).get("user_id") == user_id:
                service = jh_notify.jh_phone_service(hass, entry, entries, targets)
                if service and service not in out:
                    out.append(service)
    return out


def owner_phones(hass):
    """Phones of the "Admin alerts" persons, or None when nobody carries the label (callers then use the administrators'
    phones, the behaviour before this step)."""
    persons = owner_persons(hass)
    if not persons:
        return None
    entries = _mobile_entries(hass)
    out = []
    for p in persons:
        out += [s for s in person_phones(hass, p, entries) if s not in out]
    return out


def resident_phones(hass):
    """Phones of every resident, or None when no resident has a phone that can be found (callers then keep the old way)."""
    entries = _mobile_entries(hass)
    out = []
    for p in resident_persons(hass):
        out += [s for s in person_phones(hass, p, entries) if s not in out]
    try:
        from .residents import excluded_notify_services
        skip = excluded_notify_services(hass, [_jarvis_user(hass)])
    except Exception:  # noqa: BLE001
        skip = set()
    out = [s for s in out if s not in skip]
    return out or None


def in_quiet_hours(hass) -> bool:
    try:
        from . import sleep_detection
        return sleep_detection._in_quiet_hours(str(_opt(hass, "observer_quiet_start", "22:00") or "22:00"),
                                               str(_opt(hass, "observer_quiet_end", "07:00") or "07:00"))
    except Exception:  # noqa: BLE001
        return False


def push_allowed(hass, category, kind=None) -> bool:
    """May this category push to a phone right now (its switch, and quiet hours when that category keeps them)?"""
    if category == INFO:
        mode = info_mode(hass)
        if mode == "off" or (mode == "briefing" and kind != "briefing"):
            return False
    elif not _bool(hass, OPT_PUSH.get(category, ""), True):
        return False
    if _bool(hass, OPT_QUIET.get(category, ""), DEFAULT_QUIET.get(category, False)) and in_quiet_hours(hass):
        return False
    return True


def channel_data(category, tag=None) -> dict:
    """The companion-app data for a category: the Android channel, its importance, a tag so a repeat replaces the old one."""
    out = {"channel": CHANNELS.get(category, "Info")}
    if category == ALERT:
        out.update({"importance": "high", "priority": "high", "ttl": 0,
                    "push": {"interruption-level": "time-sensitive"}})
    elif category == INFO:
        out.update({"importance": "low", "priority": "low"})
    if tag:
        out["tag"] = "jarvis_" + re.sub(r"[^a-z0-9_]+", "_", str(tag).casefold()).strip("_")[:60]
    return out


def silent_data() -> dict:
    """Companion-app data for a message that arrives without sound: the quiet Info channel on Android, passive on iOS."""
    return {"channel": CHANNELS[INFO], "importance": "low", "push": {"sound": "none", "interruption-level": "passive"}}


def with_channel(payload: dict, category, tag=None) -> dict:
    """A copy of the notify payload with the category's data merged in (what the caller set, e.g. an image, is kept)."""
    out = dict(payload or {})
    data = dict(out.get("data") or {})
    for k, v in channel_data(category, tag).items():
        data.setdefault(k, v)
    out["data"] = data
    return out


def alert_repeat(tag, message, now=None) -> bool:
    """True when the same alert (tag + text) already went out in the last 30 minutes; remembers it otherwise."""
    now = time.time() if now is None else now
    for k, t in list(_SENT.items()):
        if now - t > DEDUPE_S:
            _SENT.pop(k, None)
    key = (str(tag or ""), str(message or ""))
    if key in _SENT:
        return True
    _SENT[key] = now
    return False


def alert_forget(tag, message) -> None:
    """Take an alert back out of the 30-minute table when no phone took it, so the next one is not held back."""
    _SENT.pop((str(tag or ""), str(message or "")), None)


_PICTURE_KEYS = ("image", "attachment", "video", "entity_id")   # entity_id: the live camera an iPhone opens in the message


async def without_pictures(hass, services, payload) -> dict:
    """{notify service: its payload}. With the switch "Cameras for everyone" off, a phone that is not surely an administrator's gets
    the alert without the camera picture and without a link to it; the text and everything else stay. Never raises."""
    data = (payload or {}).get("data")
    linked = [k for k in ("url", "clickAction") if str((data or {}).get(k) or "").startswith(("/api/camera_proxy", "/api/jarvis/"))]
    if not isinstance(data, dict) or not (linked or any(data.get(k) for k in _PICTURE_KEYS)):
        return {s: payload for s in services}
    if _opt(hass, "jh_overview_cams_all", False) is True:
        return {s: payload for s in services}
    try:
        from .jh_notify import admin_phones
        admins = set(await admin_phones(hass))
    except Exception:  # noqa: BLE001 - then every phone gets the text only
        admins = set()
    plain = dict(payload, data={k: v for k, v in data.items() if k not in _PICTURE_KEYS and k not in linked})
    if not plain["data"]:
        del plain["data"]
    return {s: payload if str(s).split(".", 1)[-1] in admins else plain for s in services}


async def _push(hass, services, payload, blocking=False) -> list:
    sent = []
    each = await without_pictures(hass, services, payload)
    for service in services:
        try:
            await hass.services.async_call("notify", service, dict(each[service]), blocking=blocking)
            sent.append("notify." + service)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: a push to notify.%s failed: %s", service, type(exc).__name__)
    return sent


async def to_bell(hass, payload, tag=None) -> list:
    """Home Assistant's notifications (the bell). Every login sees those, so only household info goes here."""
    try:
        data = {"title": str((payload or {}).get("title") or "JARVIS"), "message": str((payload or {}).get("message") or "")}
        if tag:
            data["notification_id"] = channel_data(INFO, tag)["tag"]
        await hass.services.async_call("persistent_notification", "create", data, blocking=False)
        return [BELL]
    except Exception:  # noqa: BLE001
        return []


def log_private(payload, why) -> list:
    """Private info that is not pushed: JARVIS's log (Settings > Logs, administrators only)."""
    title = str((payload or {}).get("title") or "JARVIS")
    message = str((payload or {}).get("message") or "")
    _LOGGER.info("JARVIS: kept for administrators (%s). %s: %s", why, title, message[:500])
    try:
        from .websocket import jarvis_log
        jarvis_log("NOTIFY", "%s (%s): %s" % (title, why, message[:300]))
    except Exception:  # noqa: BLE001
        pass
    return [LOG]


async def alert_all(hass, payload, tag=None, blocking=False, spaced=False):
    """A household ALERT to every resident's phone. None when routing is off or no resident phone is known (the caller then
    keeps its old way); [] when it was a repeat within 30 minutes or alert pushes are off. spaced: the
    caller spaces its alerts itself (a safety sensor), none of them is a repeat."""
    if not routing_on(hass):
        return None
    phones = resident_phones(hass)
    if phones is None:
        return None
    if not push_allowed(hass, ALERT):
        return []
    if not spaced and alert_repeat(tag, (payload or {}).get("message")):
        _LOGGER.debug("JARVIS: alert %s repeated within 30 minutes, not pushed again", tag)
        return []
    sent = await _push(hass, phones, with_channel(payload, ALERT, tag), blocking)
    if not sent:
        alert_forget(tag, (payload or {}).get("message"))
    return sent


async def route_private(hass, payload, category=ALERT, kind=None, tag=None, blocking=False):
    """A private alert, message or info for the "Admin alerts" persons. None when routing is off or nobody carries the label
    (jh_notify then uses the administrators' phones); otherwise where it went ([LOG] when not pushed)."""
    if not routing_on(hass):
        return None
    phones = owner_phones(hass)
    if phones is None:
        return None
    if category == INFO:   # jh-quiet-533: a private info topic the household asked for less of
        try:
            from . import quiet_learn as _jh_ql
            if _jh_ql.gate(kind=kind, tag=tag, urgency="low"):
                return log_private(payload, "quiet topic")
            _jh_ql.note_notice(kind=kind, tag=tag)
        except Exception:  # noqa: BLE001
            pass
    if not push_allowed(hass, category, kind):
        return log_private(payload, "%s push off or quiet hours" % category)
    if category == ALERT and alert_repeat(tag, (payload or {}).get("message")):
        return log_private(payload, "repeat within 30 minutes")
    sent = await _push(hass, phones, with_channel(payload, category, tag), blocking)
    if not sent and category == ALERT:
        alert_forget(tag, (payload or {}).get("message"))
    return sent or log_private(payload, "no phone of an Admin alerts person took it")


async def route_message(hass, user_id, payload, blocking=False):
    """A MESSAGE for the login that asked: only its own phones. None when routing is off or that login has no phone."""
    if not routing_on(hass) or not user_id:
        return None
    phones = user_phones(hass, user_id)
    if not phones:
        return None
    if not push_allowed(hass, MESSAGE):
        return log_private(payload, "message push off or quiet hours")
    return await _push(hass, phones, with_channel(payload, MESSAGE), blocking)


async def to_asker(hass, user_id, payload) -> list:
    """The result of something one person asked JARVIS to do later (a follow-up, a goal): to that login's own phones, also with
    routing off. Without such a phone (or with message pushes off): in their private chat with JARVIS. Never to anyone else and
    never spoken; [] when neither took it, the text is then only in the activity log, under their name."""
    sent = []
    if not routing_on(hass) or push_allowed(hass, MESSAGE):
        sent = await _push(hass, user_phones(hass, user_id), with_channel(payload, MESSAGE))
    if sent:
        return sent
    try:
        from .household_chat.const import DATA as CHAT
        hub = hass.data.get(CHAT)
        mine = [p.entity_id for p in hass.states.async_all("person") if p.attributes.get("user_id") == user_id]
        if hub is not None and mine and await hub.post(str(payload.get("message") or ""), str(payload.get("title") or ""), "persons", mine):
            return ["chat"]
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: a personal result was not written in the chat: %s", type(exc).__name__)
    return []


async def route_info(hass, payload, kind=None, tag=None, household=True):
    """Household INFO: the residents' phones on the Info channel when that is on, else the bell. None when routing is off."""
    if not routing_on(hass):
        return None
    try:   # jh-quiet-533: an info topic the household asked for less of is not pushed (the bell still gets it)
        from . import quiet_learn as _jh_ql
        _jh_quiet = bool(_jh_ql.gate(kind=kind, tag=tag, urgency="low"))
        if not _jh_quiet:
            _jh_ql.note_notice(kind=kind, tag=tag)
    except Exception:  # noqa: BLE001
        _jh_quiet = False
    if push_allowed(hass, INFO, kind) and not _jh_quiet:
        phones = resident_phones(hass) if household else owner_phones(hass)
        if phones:
            sent = await _push(hass, phones, with_channel(payload, INFO, tag))
            if sent:
                return sent
    if not household:
        return log_private(payload, "info push off or quiet hours")
    return await to_bell(hass, payload, tag)


_ALERT_WORDS = ("intrusion", "hazard", "lockdown", "smoke", "leak", "flood", "gas", "fire", "carbon", "security", "alarm",
                "break", "safety", "quake", "storm", "failure", "forced", "tamper")


def classify_action(action_type) -> str:
    """A cognitive-core action: intrusion, hazard, safety and failures are ALERTs; routine predictions and the rest INFO."""
    low = str(action_type or "").lower()
    return ALERT if any(w in low for w in _ALERT_WORDS) else INFO


def classify_observer(urgency, category=None) -> str:
    """An observer note: critical, or anything about security, is an ALERT; the rest is INFO."""
    return ALERT if urgency == "critical" or str(category or "").lower() in ("security", "safety", "hazard", "intrusion") \
        else INFO
