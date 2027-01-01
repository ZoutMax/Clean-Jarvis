"""Clean Jarvis step 187: JARVIS as a virtual user living in the house. One Home Assistant account is the AI.

Settings > Persona & Core > "JARVIS user" (jh_jarvis_user, empty by default) names the Home Assistant login the AI speaks and acts
as. It may be any active person login, also an administrator. The safety model never lends that login's rights to anyone:

  * rights    every action is checked against the ASKER's own rights (the person who wrote or spoke). A non-admin asker whose
              Home Assistant permissions do not allow control of an entity gets the call under their own login (Home Assistant
              then refuses it as before); the JARVIS user's rights are never used to reach something the asker cannot.
  * scope     administrator-scope services (Home Assistant core, configuration, users and persons, integrations, add-ons,
              backups, updates, logging, zones, dashboards, auth / security) are never run as the JARVIS user, and from a chat or
              AI request they are refused outright while a JARVIS user is set (admin_scope).
  * label     attribution only: the call carries Context(user_id=<JARVIS user>, parent_id=<the asker's context>), so the
              logbook and history say "by <JARVIS user>" while the parent chain keeps who asked.

JARVIS is virtual: a change it made is never read as human presence or activity (observer, the pattern learner); its own person
and phone carry the not-resident label (step 186), so it never counts as someone home and gets no house alerts as a person.

"Count all automations as Jarvis" (jh_automations_as_jarvis, off by default): Home Assistant automations have no user, so what an
automation or script run changes is attributed to JARVIS on the display side (Residence map, room cards), found by the run's
context (automation_triggered / script_started) and the context parent chain.

Presence on the map: for a few minutes after JARVIS (or, with the option, an automation) changed a device in a room, the Residence
map shows JARVIS there with what it did ("turned on Desk lamp"); who asked is shown to administrators and to the asker only.
What JARVIS did (step 253): every change it made (and, with the option, every automation / script run and its changes) is
kept, two weeks at most, across restarts; the AI tool jarvis_recent_actions answers "what was the last thing you did?" from
it (plus the actuation journal), with who asked shown only to administrators and to the asker.

Nothing here names a person, a room or a device.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import sys
import time
from collections import deque

_LOGGER = logging.getLogger(__name__)

OPTION_USER = "jh_jarvis_user"
OPTION_AUTOMATIONS = "jh_automations_as_jarvis"
PRESENCE_SECONDS = 180          # how long JARVIS stays shown in a room after acting there
DATA = "jarvis_identity"
_MAX_CTX = 500
LOG_MAX = 300                   # step 253: what JARVIS (and, with the option, automations) did, kept across restarts
LOG_KEEP_S = 14 * 86400         # step 253: at most two weeks of it
STORE_KEY = "jarvis.jh_actions"

# Home Assistant core services a household member may use; every other homeassistant.* service is administrator scope
_CORE_OK = frozenset(("turn_on", "turn_off", "toggle", "update_entity"))
ADMIN_SCOPE_DOMAINS = frozenset((
    "hassio", "auth", "person", "config", "recorder", "backup", "update", "logger", "cloud", "system_log", "zone", "lovelace",
    "frontend", "repairs", "application_credentials", "homeassistant_alerts", "http", "mqtt", "zha", "zwave_js", "matter",
    "esphome", "shell_command", "python_script", "pyscript", "hacs", "ssh", "command_line"))
# the domains whose changes show JARVIS in a room (things a person switches)
ACT_DOMAINS = frozenset(("light", "switch", "fan", "cover", "climate", "lock", "media_player", "vacuum", "valve", "humidifier",
                         "water_heater", "siren", "scene", "input_boolean", "remote", "lawn_mower"))
_VERBS = {"on": "turned on", "off": "turned off", "locked": "locked", "unlocked": "unlocked", "open": "opened",
          "closed": "closed", "playing": "started", "paused": "paused", "idle": "stopped", "cleaning": "started",
          "docked": "docked", "heat": "set to heat", "cool": "set to cool"}


def _opt(hass, key, default=None):
    try:
        from . import jarvis_config
        from .directive_helper import get_entry
        return jarvis_config.runtime_get(hass, get_entry(hass), key, default)
    except Exception:  # noqa: BLE001
        return default


def configured_user(hass) -> str:
    """The JARVIS user id as set (not checked); "" when none."""
    value = _opt(hass, OPTION_USER, "")
    return value.strip() if isinstance(value, str) else ""


def automations_as_jarvis(hass) -> bool:
    return _opt(hass, OPTION_AUTOMATIONS, False) is True


async def clean_user(hass, value) -> str:
    """The setting as stored: "" (none) or the id of an active, non-system Home Assistant login. Raises ValueError."""
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("A Home Assistant user")
    user = await hass.auth.async_get_user(value.strip())
    if user is None:
        raise ValueError("No such Home Assistant user")
    if not getattr(user, "is_active", False) or getattr(user, "system_generated", False):
        raise ValueError("Choose an active person login (not a system login)")
    return user.id


async def jarvis_user(hass):
    """The JARVIS user object, or None when unset, unknown, inactive or system-generated (fails closed: no attribution)."""
    uid = configured_user(hass)
    if not uid:
        return None
    try:
        user = await hass.auth.async_get_user(uid)
    except Exception:  # noqa: BLE001
        return None
    if user is None or not getattr(user, "is_active", False) or getattr(user, "system_generated", False):
        return None
    return user


def is_jarvis_user(hass, user_id) -> bool:
    uid = configured_user(hass)
    return bool(uid) and user_id == uid


CHANNEL_HOUSEHOLD = "household"   # step 208: the household Chat (messages a human types as the JARVIS login to people)


def ai_answers(hass, user_id, channel="panel") -> bool:
    """Step 208 (2026-11-22, the owner): does the AI answer a message from this login on this channel? Always, except what the
    JARVIS login writes in the household Chat (a human writing to people as Jarvis must never get an AI reply there). The
    JARVIS panel's own chat ("Talk to JARVIS"), voice and every other channel answer the JARVIS login like any administrator;
    administrator-scope services stay unreachable from any chat (refused_for_ai), whoever asks."""
    return not (channel == CHANNEL_HOUSEHOLD and is_jarvis_user(hass, user_id))


def _state(hass):
    st = hass.data.get(DATA) if isinstance(getattr(hass, "data", None), dict) else None
    if st is None:
        st = {"askers": {}, "auto": {}, "auto_names": {}, "recent": deque(maxlen=60), "log": deque(maxlen=LOG_MAX),
              "unsubs": []}
        try:
            hass.data[DATA] = st
        except Exception:  # noqa: BLE001
            pass
    return st


def _remember(table: dict, key, value) -> None:
    table[key] = value
    if len(table) > _MAX_CTX:
        for k in list(table)[: len(table) - _MAX_CTX]:
            table.pop(k, None)


# ---- scope and rights
def _admin_gated(hass, domain: str, service: str) -> bool:
    """A service Home Assistant registered as admin-only (async_register_admin_service). False when it cannot be read."""
    try:
        svc = (getattr(hass.services, "_services", {}) or {}).get(domain, {}).get(service)
        target = getattr(getattr(svc, "job", None), "target", None)
        func = getattr(target, "func", target)
        return "admin" in str(getattr(func, "__name__", "")).lower()
    except Exception:  # noqa: BLE001
        return False


def admin_scope(hass, domain, service) -> bool:
    """Administrator scope: never run as the JARVIS user, never reachable from chat/AI while a JARVIS user is set."""
    d, s = str(domain or "").strip().lower(), str(service or "").strip().lower()
    if d == "homeassistant":
        return s not in _CORE_OK
    if d in ADMIN_SCOPE_DOMAINS:
        return True
    return _admin_gated(hass, d, s)


def refused_for_ai(hass, domain, service) -> bool:
    """A chat / AI / voice request may not run this service: it is administrator scope. Step 313 (review 1.0.0, major 4): always,
    whether or not a JARVIS user is set and whoever asks (before, only with a JARVIS user set)."""
    return admin_scope(hass, domain, service)


# step 313: set for the whole handling of a conversation request (panel chat, household Chat, voice with or without a login,
# conversation.process): the AI / voice path, also when no login is behind it
_AI_REQUEST = contextvars.ContextVar("jarvis_ai_request", default=False)


def mark_ai_request() -> None:
    """Step 313: the request being handled comes through JARVIS's conversation / AI path (called where the asker is set)."""
    _AI_REQUEST.set(True)


# A voice without a login: somebody who speaks to a satellite or speaker that is nobody's own device. Marked where the request enters;
# an automation, a script or JARVIS's own work has no device that listens and is never one.
VOICE = contextvars.ContextVar("jarvis_voice_without_login", default=False)


def mark_voice(user_input) -> None:
    login = getattr(getattr(user_input, "context", None), "user_id", None)
    VOICE.set(not login and bool(getattr(user_input, "device_id", None) or getattr(user_input, "satellite_id", None)))


@contextlib.contextmanager
def not_a_voice():
    """For work that is not the voice's own but was started while one was answered."""
    token = VOICE.set(False)
    try:
        yield
    finally:
        VOICE.reset(token)


def in_ai_request() -> bool:
    """Step 313: this code runs for a conversation / AI request (with or without a login)."""
    try:
        return bool(_AI_REQUEST.get()) or bool(current_asker())
    except Exception:  # noqa: BLE001
        return True   # fail closed


def _entity_ids(data) -> list:
    ids = (data or {}).get("entity_id") if isinstance(data, dict) else None
    if isinstance(ids, str):
        return [i.strip() for i in ids.split(",") if i.strip()]
    return [str(i) for i in (ids or [])]


async def _asker_may(hass, asker_uid, data) -> bool:
    """The asker's own Home Assistant rights allow controlling every target (an admin may; a non-admin by their permissions)."""
    try:
        user = await hass.auth.async_get_user(asker_uid)
    except Exception:  # noqa: BLE001
        return False
    if user is None or not getattr(user, "is_active", False):
        return False
    if getattr(user, "is_admin", False):
        return True
    perms = getattr(user, "permissions", None)
    if perms is None:
        return False
    try:
        return all(perms.check_entity(eid, "control") for eid in _entity_ids(data))
    except Exception:  # noqa: BLE001
        return False


async def act_context(hass, domain, service, data=None, asker_uid=None, fallback=None):
    """The Context a JARVIS service call runs with. fallback is what the caller used before this step (the asker's own context
    or None); it is returned whenever JARVIS may not act as its user: no (valid) JARVIS user, administrator scope, or the asker's
    own rights do not reach the target. Otherwise Context(user_id=<JARVIS user>, parent_id=<asker's context>). Never raises."""
    try:
        juser = await jarvis_user(hass)
        if juser is None or admin_scope(hass, domain, service) or str(domain or "").lower() == "jarvis":
            return fallback   # JARVIS's own services check the caller's login themselves (step 67): always the asker's
        if asker_uid is None and fallback is not None:
            asker_uid = getattr(fallback, "user_id", None)
        if asker_uid and asker_uid != juser.id and not await _asker_may(hass, asker_uid, data):
            return fallback
        from homeassistant.core import Context
        parent = fallback if fallback is not None else (Context(user_id=asker_uid) if asker_uid else None)
        ctx = Context(user_id=juser.id, parent_id=getattr(parent, "id", None))
        _remember(_state(hass)["askers"], ctx.id, asker_uid or "")
        return ctx
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS identity: no attribution: %s", type(exc).__name__)
        return fallback


def current_asker() -> str | None:
    """The login behind the request being handled (the AI's caller or the instant path's asker), or None."""
    for mod, var in (("agent", "_JH_CALLER"), ("local_engine", "_JH_ASKER")):
        try:   # only a module that is already loaded can hold an asker (no import while a request is handled)
            value = getattr(sys.modules[__package__ + "." + mod], var).get()
            if value:
                return value
        except Exception:  # noqa: BLE001
            continue
    return None


def made_by_jarvis(hass, context) -> bool:
    """A change the JARVIS user made (the AI, or the JARVIS login itself): never human presence or activity."""
    if context is None:
        return False
    uid = configured_user(hass)
    if not uid:
        return False
    if getattr(context, "user_id", None) == uid:
        return True
    return getattr(context, "parent_id", None) in _state(hass)["askers"] or getattr(context, "id", None) in _state(hass)["askers"]


def by_automation(hass, context) -> bool:
    if context is None:
        return False
    auto = _state(hass)["auto"]
    return getattr(context, "id", None) in auto or getattr(context, "parent_id", None) in auto


# ---- presence on the map
def _area_of(hass, entity_id):
    try:
        from homeassistant.helpers import entity_registry as er, device_registry as dr
        entry = er.async_get(hass).async_get(entity_id)
        if entry is None:
            return None, None
        cat = getattr(entry, "entity_category", None)
        if str(getattr(cat, "value", cat) or "").lower() in ("config", "diagnostic"):
            return None, None
        area = getattr(entry, "area_id", None)
        if not area and getattr(entry, "device_id", None):
            dev = dr.async_get(hass).async_get(entry.device_id)
            area = getattr(dev, "area_id", None) if dev is not None else None
        return area, entry
    except Exception:  # noqa: BLE001
        return None, None


def _area_name(hass, area_id) -> str:
    try:
        from homeassistant.helpers import area_registry as ar
        a = ar.async_get(hass).async_get_area(area_id)
        return str(getattr(a, "name", "") or area_id)
    except Exception:  # noqa: BLE001
        return str(area_id)


def action_text(entity_name: str, new_state: str) -> str:
    verb = _VERBS.get(str(new_state).lower())
    return ("%s %s" % (verb, entity_name)) if verb else ("set %s to %s" % (entity_name, new_state))


def note_change(hass, entity_id, old_state, new_state, context, now=None) -> dict | None:
    """Record a change JARVIS (or, with the option, an automation) made in a room. Returns the record or None."""
    if new_state is None or old_state is None:
        return None
    new, old = str(getattr(new_state, "state", "")), str(getattr(old_state, "state", ""))
    if new == old or new in ("unavailable", "unknown") or old in ("unavailable", "unknown"):
        return None
    if str(entity_id).split(".", 1)[0] not in ACT_DOMAINS:
        return None
    if made_by_jarvis(hass, context):
        by = "jarvis"
    elif automations_as_jarvis(hass) and by_automation(hass, context):
        by = "automation"
    else:
        return None
    area, _entry = _area_of(hass, entity_id)
    name = str((getattr(new_state, "attributes", None) or {}).get("friendly_name") or entity_id)
    st = _state(hass)
    asker = st["askers"].get(getattr(context, "id", None)) or st["askers"].get(getattr(context, "parent_id", None)) or ""
    rec = {"area_id": area, "area": _area_name(hass, area) if area else "", "entity_id": entity_id,
           "text": action_text(name, new), "ts": now if now is not None else time.time(), "by": by,
           "asker": asker if by == "jarvis" else ""}
    if by == "automation":   # step 253: which automation or script did it
        auto = st["auto_names"].get(getattr(context, "id", None)) or st["auto_names"].get(getattr(context, "parent_id", None))
        if auto:
            rec["automation"] = auto
    _log(hass, rec)
    if not area:
        return None
    st["recent"].append(rec)
    return rec


# ---- step 253: what JARVIS really did ("what was the last thing you did?"), kept across restarts
def _log(hass, rec) -> None:
    st = _state(hass)
    st["log"].append(dict(rec))
    _save_soon(hass)


def _save_soon(hass) -> None:
    st = _state(hass)
    store = st.get("store")
    if store is None:
        return
    try:
        store.async_delay_save(lambda: {"log": list(st["log"])[-LOG_MAX:]}, 30)
    except Exception:  # noqa: BLE001 - kept in memory only
        pass


async def async_load(hass) -> None:
    """Read the kept actions (dropping those older than LOG_KEEP_S) and keep saving them. Never raises."""
    st = _state(hass)
    try:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY)
        data = await st["store"].async_load()
    except Exception as exc:  # noqa: BLE001
        st["store"] = None
        _LOGGER.debug("JARVIS identity: no saved actions: %s", type(exc).__name__)
        return
    rows = data.get("log") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return
    cut = time.time() - LOG_KEEP_S
    old = [r for r in rows if isinstance(r, dict) and isinstance(r.get("ts"), (int, float)) and r["ts"] >= cut]
    known = {(r.get("ts"), r.get("entity_id"), r.get("text")) for r in st["log"]}
    merged = [r for r in old if (r.get("ts"), r.get("entity_id"), r.get("text")) not in known] + list(st["log"])
    st["log"].clear()
    st["log"].extend(sorted(merged, key=lambda r: r.get("ts") or 0)[-LOG_MAX:])


_JOURNAL_VERBS = {"turn_on": "turned on", "turn_off": "turned off", "toggle": "toggled", "lock": "locked", "unlock": "unlocked",
                  "open_cover": "opened", "close_cover": "closed"}


def _journal_rows(hass, since) -> list:
    """JARVIS's own switching from the actuation journal (also without a JARVIS user set), as log records."""
    out = []
    try:
        from . import actuation
        rows = list(getattr(actuation, "_JH_JOURNAL", []))
    except Exception:  # noqa: BLE001
        return out
    for ts, cap, eid in rows:
        if ts < since or not eid:
            continue
        service = cap.split(".", 1)[1] if "." in cap else cap
        st = hass.states.get(eid)
        name = str((getattr(st, "attributes", None) or {}).get("friendly_name") or eid) if st is not None else eid
        verb = _JOURNAL_VERBS.get(service, service.replace("_", " "))
        area, _e = _area_of(hass, eid)
        out.append({"ts": ts, "entity_id": eid, "text": "%s %s" % (verb, name), "by": "jarvis", "asker": "",
                    "area_id": area, "area": _area_name(hass, area) if area else ""})
    return out


def recent_actions(hass, user, limit=10, hours=48, now=None) -> list:
    """What JARVIS did lately, newest first: its own device changes (asked by someone or on its own), and, with "count all
    automations as Jarvis", the automation and script runs and what they changed. Who asked goes only to an administrator and
    to the asker themselves (the same rule as the map). Step 315 (review 1.0.0, minor 10): administrators see every row; any
    other login (and voice with no login) sees only what JARVIS did for THEM (rows they asked for) - what was switched where,
    for whom, is household activity and private like the rest (admin + self)."""
    now = now if now is not None else time.time()
    try:
        hours = float(hours or 48)
    except (TypeError, ValueError):
        hours = 48.0
    since = now - max(0.1, min(hours, LOG_KEEP_S / 3600.0)) * 3600
    try:
        limit = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        limit = 10
    uid, admin = getattr(user, "id", None), bool(getattr(user, "is_admin", False))
    rows = [r for r in list(_state(hass)["log"]) if (r.get("ts") or 0) >= since]
    for j in _journal_rows(hass, since):   # the journal fills in what the log missed (no JARVIS user set)
        if not any(r.get("entity_id") == j["entity_id"] and abs((r.get("ts") or 0) - j["ts"]) < 10 for r in rows):
            rows.append(j)
    rows.sort(key=lambda r: r.get("ts") or 0, reverse=True)
    if not admin:   # step 315: admin + self only
        rows = [r for r in rows if uid and r.get("asker") == uid]
    out = []
    for r in rows[:limit]:
        item = {"when": _hhmm(r.get("ts")), "minutes_ago": max(0, int((now - (r.get("ts") or now)) // 60)),
                "did": r.get("text"), "by": "automation" if r.get("by") == "automation" else "jarvis"}
        if r.get("area"):
            item["room"] = r["area"]
        if r.get("automation"):
            item["automation"] = r["automation"]
        if r.get("asker") and (admin or r["asker"] == uid):
            item["asked_by"] = "you" if r["asker"] == uid else (_person_of(hass, r["asker"]).get("name") or "someone")
        out.append(item)
    return out


def _hhmm(ts) -> str:
    try:
        from homeassistant.util import dt as dt_util
        from datetime import datetime, timezone
        v = dt_util.as_local(datetime.fromtimestamp(float(ts), timezone.utc)).strftime("%H:%M")
        if isinstance(v, str):
            return v
    except Exception:  # noqa: BLE001
        pass
    try:
        return time.strftime("%H:%M", time.localtime(float(ts)))
    except Exception:  # noqa: BLE001
        return ""


def note_run(hass, event, now=None) -> dict | None:
    """Step 253: an automation or script run, logged as JARVIS's action when "count all automations as Jarvis" is on."""
    ctx = getattr(event, "context", None)
    data = getattr(event, "data", None) or {}
    name = str(data.get("name") or data.get("entity_id") or "")
    if ctx is None or not getattr(ctx, "id", None) or not name:
        return None
    st = _state(hass)
    _remember(st["auto_names"], ctx.id, name)
    if not automations_as_jarvis(hass):
        return None
    eid = str(data.get("entity_id") or "")
    kind = "script" if eid.startswith("script.") or getattr(event, "event_type", "") == "script_started" else "automation"
    rec = {"area_id": None, "area": "", "entity_id": eid, "text": "ran the %s %s" % (kind, name),
           "ts": now if now is not None else time.time(), "by": "automation", "asker": "", "automation": name}
    _log(hass, rec)
    return rec


def _person_of(hass, user_id) -> dict:
    for st in hass.states.async_all("person"):
        if user_id and st.attributes.get("user_id") == user_id:
            return {"name": st.attributes.get("friendly_name") or st.entity_id, "picture": st.attributes.get("entity_picture"),
                    "person": st.entity_id}
    return {}


def identity(hass) -> dict:
    """How JARVIS shows: the JARVIS user's person name and picture ({} when no JARVIS user is set)."""
    uid = configured_user(hass)
    if not uid:
        return {}
    p = _person_of(hass, uid)
    return {"user_id": uid, "name": p.get("name") or "JARVIS", "picture": p.get("picture"), "person": p.get("person")}


def recent_for(hass, user, now=None) -> list:
    """Where JARVIS is now: per room the newest action of the last PRESENCE_SECONDS, newest first. Who asked goes only to an
    administrator and to the asker themselves."""
    now = now if now is not None else time.time()
    uid, admin = getattr(user, "id", None), bool(getattr(user, "is_admin", False))
    seen, out = set(), []
    for rec in reversed(list(_state(hass)["recent"])):
        if now - rec["ts"] > PRESENCE_SECONDS or rec["area_id"] in seen:
            continue
        seen.add(rec["area_id"])
        item = {k: rec[k] for k in ("area_id", "area", "entity_id", "text", "ts", "by")}
        item["ago_s"] = max(0, int(now - rec["ts"]))
        if rec.get("asker") and (admin or rec["asker"] == uid):
            item["asked_by"] = _person_of(hass, rec["asker"]).get("name") or ("you" if rec["asker"] == uid else "")
        out.append(item)
    return out


def async_setup(hass) -> None:
    """Listeners: automation and script runs (their contexts), and state changes JARVIS or an automation made."""
    st = _state(hass)
    for unsub in st["unsubs"]:
        try:
            unsub()
        except Exception:  # noqa: BLE001
            pass
    st["unsubs"] = []
    try:
        from homeassistant.core import callback
    except Exception:  # noqa: BLE001
        def callback(fn):
            return fn

    @callback
    def _run(event) -> None:
        ctx = getattr(event, "context", None)
        if ctx is not None and getattr(ctx, "id", None):
            _remember(st["auto"], ctx.id, time.time())
            try:
                note_run(hass, event)   # step 253
            except Exception:  # noqa: BLE001
                pass

    @callback
    def _changed(event) -> None:
        try:
            data = event.data or {}
            note_change(hass, data.get("entity_id"), data.get("old_state"), data.get("new_state"), getattr(event, "context", None))
        except Exception:  # noqa: BLE001
            pass

    try:
        st["unsubs"].append(hass.bus.async_listen("automation_triggered", _run))
        st["unsubs"].append(hass.bus.async_listen("script_started", _run))
        st["unsubs"].append(hass.bus.async_listen("state_changed", _changed))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS identity listeners not set up: %s", exc)


def async_unload(hass) -> None:
    st = hass.data.pop(DATA, None) if isinstance(getattr(hass, "data", None), dict) else None
    for unsub in (st or {}).get("unsubs", []):
        try:
            unsub()
        except Exception:  # noqa: BLE001
            pass
