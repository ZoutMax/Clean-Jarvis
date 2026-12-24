"""Clean Jarvis step 519: the personal morning briefing.

For each person who has it switched on (Settings > Home & Extras > Morning briefing, administrators set it; off for everybody by default),
on the chosen days (default Monday to Friday, or only when an entity labelled "Office day" is on) at their wake time (the state of an entity
labelled "Wake time" that carries their first name, a time like "07:00" or a timestamp of today; else the fixed time of their setting), once a
day and only when they are home, JARVIS gives ONE short briefing (at most 6 sentences):

  * a greeting, the weather (the kit's briefing.py and weather_pick.py: the chosen weather service and the measured outdoor sensor);
  * an ICE WARNING from the sensor labelled outdoor (weather_pick.outdoor_temperature): under 0 degrees "ice", under 1 degree "close to
    freezing, watch for ice";
  * today's items of THEIR calendars only (calendars named for them, and the ones named for nobody; never one named for another person);
  * administrators only: sensors that need a look (the Sensor watch of step 518: unavailable, low battery) and what was notable overnight
    (doors or windows opened between 22:00 and the briefing, the sentinel's night events).

Delivered two ways: spoken on the speaker (or voice satellite) of the room they are in (where is each person, the same speaker routing:
jarvis.speak into that area; nothing is spoken when they are in no known room), and written in THEIR private chat with JARVIS (step 510 post,
target persons: nobody else can read it). Administrators can press "Send now" to try it. English or French (Home Assistant's language).
Nothing here names a home, a person, a room or a device: everything is read live.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import timedelta

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "jarvis.morning_briefing"
DATA = "jh_morning_briefing"
WAKE_LABEL = "wake time"
OFFICE_LABEL = "office day"
ROOMS_HELPER = "input_text.jarvis_people_in_rooms"
MAX_SENTENCES = 6
RETRY_S = 600                   # a briefing whose delivery failed is tried again after this many seconds (inside LATE_MIN)
LATE_MIN = 120                  # a briefing is still given up to this many minutes after its time (a restart in between)
DEFAULT_PERSON = {"enabled": False, "days": [0, 1, 2, 3, 4], "mode": "wake", "time": "07:30"}
TEXT = {
    "en": {"title": "Morning briefing", "morning": "Good morning, %(name)s.", "weather": "Weather: %(w)s.",
           "ice": "Ice warning: it is %(t)s degrees outside.", "near": "It is close to freezing outside (%(t)s degrees), watch for ice.",
           "cal": "Today: %(items)s.", "nocal": "", "warn": "%(items)s need a look.", "night": "Overnight: %(items)s.",
           "allday": "all day", "and": "and", "more": "+%(n)d more", "opened": "%(d)s opened at %(h)s"},
    "fr": {"title": "Briefing du matin", "morning": "Bonjour %(name)s.", "weather": "Météo : %(w)s.",
           "ice": "Alerte verglas : il fait %(t)s degrés dehors.", "near": "Il fait presque zéro dehors (%(t)s degrés), attention au verglas.",
           "cal": "Aujourd'hui : %(items)s.", "nocal": "", "warn": "%(items)s demandent un coup d'œil.", "night": "Cette nuit : %(items)s.",
           "allday": "toute la journée", "and": "et", "more": "+%(n)d de plus", "opened": "%(d)s ouvert à %(h)s"},
}


def _t(lang):
    return TEXT["fr" if str(lang or "").lower().startswith("fr") else "en"]


# ---- rules (pure) ---------------------------------------------------------------------------------------------------------------------
def clean_person(current: dict | None, values: dict) -> dict:
    out = dict(DEFAULT_PERSON, **(current or {}))
    out["days"] = list(out["days"])
    if "enabled" in values:
        if not isinstance(values["enabled"], bool):
            raise ValueError("enabled: on or off only")
        out["enabled"] = values["enabled"]
    if "days" in values:
        d = values["days"]
        if not isinstance(d, list) or not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 6 for x in d):
            raise ValueError("days: numbers 0 (Monday) to 6 (Sunday)")
        out["days"] = sorted(set(d))
    if "mode" in values:
        if values["mode"] not in ("wake", "fixed"):
            raise ValueError("mode: wake or fixed")
        out["mode"] = values["mode"]
    if "time" in values:
        if not isinstance(values["time"], str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", values["time"]):
            raise ValueError("time: HH:MM")
        out["time"] = values["time"]
    return out


def minutes_of(text: str) -> int:
    h, m = text.split(":")[:2]
    return int(h) * 60 + int(m)


def is_due(person: dict, weekday: int, now_min: int, wake_min: int | None, sent_today: bool, home: bool, office_ok: bool = True) -> bool:
    """True when this person's briefing is to be given now: on, a chosen day, at (or up to LATE_MIN minutes after) the wake time or the fixed
    time, not yet today, at home, and not a day an "Office day" entity says is off."""
    if not person.get("enabled") or sent_today or not home or not office_ok or weekday not in person.get("days", []):
        return False
    at = wake_min if person.get("mode") == "wake" and wake_min is not None else minutes_of(person.get("time", "07:30"))
    return at <= now_min < at + LATE_MIN


def wake_minutes(value: str | None, today_local) -> int | None:
    """Minute of the day from a wake entity's state: "07:00", "07:00:00" or a timestamp of today (None for anything else)."""
    s = str(value or "").strip()
    if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", s):
        return minutes_of(s)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", s)
    if not m:
        return None
    y, mo, d, hh, mi = (int(m.group(i)) for i in range(1, 6))
    tz = getattr(today_local, "tzinfo", None)
    if m.group(8) and tz is not None:   # jh-brief-663: Home Assistant keeps timestamps in UTC: shown in the local time zone, as the morning report does
        from datetime import datetime, timezone as _tz
        off = m.group(8)
        stamp = datetime(y, mo, d, hh, mi, int(m.group(6) or 0), tzinfo=_tz.utc if off == "Z" else _tz(timedelta(minutes=(1 if off[0] != "-" else -1) * (int(off[1:3]) * 60 + int(off[-2:])))))
        loc = stamp.astimezone(tz)
        y, mo, d, hh, mi = loc.year, loc.month, loc.day, loc.hour, loc.minute
    if (y, mo, d) == (today_local.year, today_local.month, today_local.day):
        return hh * 60 + mi
    return None


def to_celsius(value: float, unit: str | None) -> float:
    return (value - 32) * 5 / 9 if unit and "f" in str(unit).lower() else value


def ice_level(temp_c: float | None) -> str | None:
    """"ice" under 0, "near" under 1 degree, else None."""
    if temp_c is None:
        return None
    return "ice" if temp_c < 0 else "near" if temp_c < 1 else None


def compose(name: str, parts: dict, lang: str = "en") -> str:
    """At most MAX_SENTENCES sentences: greeting, ice, weather, calendar, sensors, overnight (in that order of importance; the last ones go
    first when it would be longer). parts: {"weather": str, "ice": (level, temp text) or None, "calendar": [str], "warnings": [str],
    "overnight": [str]}."""
    t = _t(lang)
    s = [t["morning"] % {"name": name}]
    ice = parts.get("ice")
    if ice:
        s.append((t["ice"] if ice[0] == "ice" else t["near"]) % {"t": ice[1]})
    if parts.get("weather"):
        s.append(t["weather"] % {"w": parts["weather"].rstrip(". ")})
    cal = [c for c in parts.get("calendar") or [] if c]
    if cal:
        shown = cal[:4]
        extra = len(cal) - len(shown)
        s.append(t["cal"] % {"items": "; ".join(shown) + (" (%s)" % (t["more"] % {"n": extra}) if extra else "")})
    if parts.get("warnings"):
        s.append(t["warn"] % {"items": ", ".join(parts["warnings"][:3])})
    if parts.get("overnight"):
        s.append(t["night"] % {"items": "; ".join(parts["overnight"][:2])})
    return " ".join(s[:MAX_SENTENCES])


def calendar_is_mine(cal_text: str, my_first: str, other_firsts) -> bool:
    """A calendar is the person's own when its name mentions them, shared when it mentions nobody; never when it names another person."""
    words = set(re.findall(r"[^\W_]+", cal_text.casefold()))
    if my_first and my_first.casefold() in words:
        return True
    return not (words & {o.casefold() for o in other_firsts if o})


def name_matches(text: str, first: str) -> bool:
    return bool(first) and first.casefold() in set(re.findall(r"[^\W_]+", str(text).casefold()))


# ---- Home Assistant side ---------------------------------------------------------------------------------------------------------------
def _local(ts):
    from homeassistant.util import dt as dt_util
    return dt_util.as_local(dt_util.utc_from_timestamp(ts))


def _lang(hass) -> str:
    return str(getattr(getattr(hass, "config", None), "language", "") or "en")


def _not_residents(hass) -> tuple:
    """Step 522: (person entity ids with the "not resident" label, the JARVIS login's user id). Read live; nothing on an error."""
    persons, jarvis_uid = set(), ""
    try:
        from . import residents
        persons = set(residents.excluded(hass)[0])
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import jarvis_identity
        jarvis_uid = str(jarvis_identity.configured_user(hass) or "")
    except Exception:  # noqa: BLE001
        pass
    return persons, jarvis_uid


def people(hass) -> list:
    """[{"id": person entity id, "name", "first", "user_id"}] of the residents that have a Home Assistant login. Read live.
    Step 522: never a person labelled "not resident" (residents.py) nor the person of the JARVIS login (jarvis_identity)."""
    out = []
    skip, jarvis_uid = _not_residents(hass)
    for st in hass.states.async_all("person"):
        uid = st.attributes.get("user_id")
        if not uid or st.entity_id in skip or (jarvis_uid and uid == jarvis_uid):
            continue
        name = st.attributes.get("friendly_name") or st.entity_id
        out.append({"id": st.entity_id, "name": name, "first": (name.split() or [""])[0], "user_id": uid, "state": st.state})
    out.sort(key=lambda p: p["name"].casefold())
    return out


def _labelled(hass, label: str) -> list:
    """Entity ids carrying the label (the entity or its device), found by the label's name in any case."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er, label_registry as lr
    ereg, dreg, lreg = er.async_get(hass), dr.async_get(hass), lr.async_get(hass)
    ids = {x.label_id for x in lreg.async_list_labels() if re.sub(r"[\s_]+", " ", x.name).strip().casefold() == label}
    out = []
    for e in ereg.entities.values():
        dev = dreg.async_get(e.device_id) if e.device_id else None
        if ids & set(e.labels or ()) or (dev and ids & set(dev.labels or ())):
            out.append(e.entity_id)
    return out


def wake_for(hass, person: dict, today_local) -> int | None:
    """The person's wake time: a "Wake time" entity that carries their first name (entity id or name), else None."""
    for eid in _labelled(hass, WAKE_LABEL):
        st = hass.states.get(eid)
        if st is not None and name_matches(eid.split(".", 1)[1] + " " + str(st.attributes.get("friendly_name") or ""), person["first"]):
            m = wake_minutes(st.state, today_local)
            if m is not None:
                return m
    return None


def office_ok(hass, person: dict) -> bool:
    """False when an "Office day" entity that carries the person's first name (or the only one) is off today; True otherwise."""
    cands = []
    for eid in _labelled(hass, OFFICE_LABEL):
        st = hass.states.get(eid)
        if st is not None:
            cands.append((eid, st))
    mine = [c for c in cands if name_matches(c[0].split(".", 1)[1] + " " + str(c[1].attributes.get("friendly_name") or ""), person["first"])]
    pick = mine or (cands if len(cands) == 1 else [])
    return not pick or pick[0][1].state != "off"


def room_of(hass, person: dict) -> str | None:
    st = hass.states.get(ROOMS_HELPER)
    try:
        data = json.loads(st.state) if st is not None else {}
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = person["id"]
    for key in (pid, pid.split(".", 1)[1], person["user_id"]):
        if data.get(key):
            return str(data[key])
    return None


async def calendar_items(hass, person: dict, others: list, now_local) -> list:
    from datetime import timedelta as td
    from homeassistant.helpers import entity_registry as er
    ereg = er.async_get(hass)
    cals = []
    for st in hass.states.async_all("calendar"):
        ent = ereg.async_get(st.entity_id)
        if ent is not None and ent.platform in ("workday", "holiday"):
            continue
        if calendar_is_mine(st.entity_id.split(".", 1)[1] + " " + str(st.attributes.get("friendly_name") or ""), person["first"], others):
            cals.append(st.entity_id)
    if not cals:
        return []
    start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        res = await hass.services.async_call("calendar", "get_events", {"entity_id": cals, "start_date_time": start.isoformat(),
                                                                       "end_date_time": (start + td(days=1)).isoformat()}, blocking=True, return_response=True)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: morning briefing calendar failed: %s", type(exc).__name__)
        return []
    rows = []
    for data in (res or {}).values():
        for ev in data.get("events", []):
            raw = str(ev.get("start") or "")
            rows.append((raw, ("%s %s" % (raw[11:16], ev.get("summary") or "")).strip() if "T" in raw else "%s %s" % (_t(_lang(hass))["allday"], ev.get("summary") or "")))
    return [text for _raw, text in sorted(rows)]


def overnight_doors(hass, now: float) -> list:
    """Doors and windows that changed between 22:00 and now (the recorder). Runs in the executor."""
    from datetime import datetime, timezone
    from homeassistant.components.recorder import history
    from homeassistant.helpers import entity_registry as er
    ereg = er.async_get(hass)
    ids = []
    for e in ereg.entities.values():
        st = hass.states.get(e.entity_id)
        if st is not None and not e.disabled_by and e.domain == "binary_sensor" and st.attributes.get("device_class") in ("door", "window", "garage_door", "opening"):
            ids.append(e.entity_id)
    if not ids:
        return []
    local_now = _local(now)
    since = local_now.replace(hour=22, minute=0, second=0, microsecond=0)
    if since > local_now:
        since -= timedelta(days=1)
    hist = history.get_significant_states(hass, since, datetime.fromtimestamp(now, timezone.utc), ids, include_start_time_state=False, no_attributes=True)
    out = []
    for eid, rows in hist.items():
        name = (hass.states.get(eid).attributes.get("friendly_name") if hass.states.get(eid) else None) or eid
        for s in rows:
            if s.state == "on":
                out.append((s.last_changed.timestamp(), _t(_lang(hass))["opened"] % {"d": name, "h": _local(s.last_changed.timestamp()).strftime("%H:%M")}))
    return [text for _t_, text in sorted(out)]


async def gather(hass, person: dict, admin: bool, now: float) -> dict:
    parts = {"weather": "", "ice": None, "calendar": [], "warnings": [], "overnight": []}
    try:
        from .briefing import _gather_weather
        parts["weather"] = _gather_weather(hass) or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        from .weather_pick import outdoor_temperature
        got = outdoor_temperature(hass)
        if got and got[0] is not None:
            c = to_celsius(float(got[0]), got[1])
            level = ice_level(c)
            if level:
                parts["ice"] = (level, ("%.1f" % c).rstrip("0").rstrip("."))
    except Exception:  # noqa: BLE001
        pass
    others = [p["first"] for p in people(hass) if p["id"] != person["id"]]
    parts["calendar"] = await calendar_items(hass, person, others, _local(now))
    if admin:
        try:
            from . import sensor_watch
            runner = hass.data.get(sensor_watch.DATA, {}).get("runner")
            if runner is not None:
                found = [f for f in await runner.findings(now) if f["kind"] in ("battery", "unavailable")]
                names = []
                for f in found:
                    if f["device"] not in names:
                        names.append(f["device"])
                parts["warnings"] = names
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: morning briefing sensor part failed: %s", type(exc).__name__)
        try:
            from . import sensor_watch as _sw536
            parts["overnight"] = await _sw536.db_job(hass, overnight_doors, hass, now)   # step 536: the recorder's database executor
            from .briefing import _gather_overnight_events
            night = await hass.async_add_executor_job(_gather_overnight_events, hass, 10)
            parts["overnight"] += list(night[:2])
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: morning briefing night part failed: %s", type(exc).__name__)
    return parts


async def deliver(hass, person: dict, text: str, speak: bool = True) -> dict:
    """Chat first (their private chat, nobody else reads it), then spoken in the room they are in."""
    done = {"chat": False, "spoken": False}
    try:
        from .household_chat.const import DATA as CHAT
        hub = hass.data.get(CHAT)
        if hub is not None and await hub.post(text, _t(_lang(hass))["title"], "persons", [person["id"]]):
            done["chat"] = True
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: morning briefing chat post failed: %s", type(exc).__name__)
    if speak and person.get("state") == "home":
        area = room_of(hass, person)
        try:
            from . import speaker_routing
            if area and speaker_routing.room_target(hass, area):
                await hass.services.async_call("jarvis", "speak", {"message": text, "target_area": area}, blocking=False)
                done["spoken"] = True
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: morning briefing speech failed: %s", type(exc).__name__)
    return done


class Runner:
    def __init__(self, hass, store, data) -> None:
        self.hass = hass
        self.store = store
        self.data = data
        self.data.setdefault("people", {})
        self.data.setdefault("sent", {})
        self.tried: dict = {}   # jh-brief-663: person id -> time of the last attempt

    def save(self) -> None:
        if self.store is not None:
            self.store.async_delay_save(lambda: self.data, 10)

    async def is_admin(self, person) -> bool:
        try:
            u = await self.hass.auth.async_get_user(person["user_id"])
            return bool(u is not None and u.is_admin and u.is_active)
        except Exception:  # noqa: BLE001
            return False

    async def brief(self, person: dict, now: float | None = None, speak: bool = True) -> dict:
        now = time.time() if now is None else now
        parts = await gather(self.hass, person, await self.is_admin(person), now)
        text = compose(person["first"] or person["name"], parts, _lang(self.hass))
        res = await deliver(self.hass, person, text, speak)
        return dict(res, text=text)

    async def briefing_tick(self, _now=None) -> None:
        try:
            now = time.time()
            loc = _local(now)
            today = loc.strftime("%Y-%m-%d")
            for person in people(self.hass):
                cfg = dict(DEFAULT_PERSON, **self.data["people"].get(person["id"], {}))
                if not cfg["enabled"]:
                    continue
                if is_due(cfg, loc.weekday(), loc.hour * 60 + loc.minute, wake_for(self.hass, person, loc), self.data["sent"].get(person["id"]) == today,
                          person.get("state") == "home", office_ok(self.hass, person)):
                    if now - self.tried.get(person["id"], 0) < RETRY_S:   # jh-brief-663: a failed delivery is tried again later, not every minute
                        continue
                    self.tried[person["id"]] = now
                    res = await self.brief(person, now)
                    if res.get("chat") or res.get("spoken"):   # jh-brief-663: "sent today" only after it was delivered, and saved at once
                        self.data["sent"][person["id"]] = today
                        if self.store is not None:
                            await self.store.async_save(self.data)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: morning briefing failed: %s", type(exc).__name__)


def register(hass) -> None:
    """Starts the morning briefing (once) and registers the administrator commands. Safe to call twice."""
    if hass.data.get(DATA):
        return
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.helpers.storage import Store

    store = Store(hass, 1, STORE_KEY)
    hass.data[DATA] = {"runner": None}

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/morning_briefing"})
    @websocket_api.async_response
    async def ws_get(hass_, connection, msg):
        r = hass_.data[DATA]["runner"]
        rows = [{"id": p["id"], "name": p["name"], **dict(DEFAULT_PERSON, **(r.data["people"].get(p["id"], {}) if r else {}))} for p in people(hass_)]
        connection.send_result(msg["id"], {"people": rows, "active": r is not None})

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/morning_briefing_settings", vol.Required("person"): str, vol.Optional("enabled"): bool,
                                      vol.Optional("days"): [int], vol.Optional("mode"): str, vol.Optional("time"): str, vol.Optional("send_now"): bool})
    @websocket_api.async_response
    async def ws_set(hass_, connection, msg):
        r = hass_.data[DATA]["runner"]
        person = next((p for p in people(hass_) if p["id"] == msg["person"]), None)
        if r is None or person is None:
            connection.send_error(msg["id"], "not_found", "That person is not known (a person with a login)")
            return
        try:
            r.data["people"][person["id"]] = clean_person(r.data["people"].get(person["id"]), {k: msg[k] for k in ("enabled", "days", "mode", "time") if k in msg})
        except ValueError as exc:
            connection.send_error(msg["id"], "invalid_settings", str(exc))
            return
        r.save()
        res = await r.brief(person) if msg.get("send_now") else {}
        connection.send_result(msg["id"], {"settings": r.data["people"][person["id"]], **{k: v for k, v in res.items() if k != "text"}})

    for cmd in (ws_get, ws_set):
        websocket_api.async_register_command(hass, cmd)

    async def boot_morning_briefing() -> None:
        data = await store.async_load() or {}
        runner = Runner(hass, store, data)
        hass.data[DATA]["runner"] = runner
        async_track_time_interval(hass, runner.briefing_tick, timedelta(minutes=1))

    hass.async_create_task(boot_morning_briefing())
