"""Clean Jarvis step 518: the sensor health watch. JARVIS notices sensors that need a look and tells the administrators.

On by default (Settings > Safety & Energy > Sensor watch: on / off, day, hour, run now, urgent on / off). Four things:

  quiet        a device that sent nothing (no state or attribute update of any of its entities) for much longer than ITS OWN normal
               reporting interval, judged only for sensors that report on a schedule (temperature, humidity, pressure) and only when the recorder
               history clearly shows it (step 537: 24 or more updates over 2 or more days, at least hourly, regular; restart bursts left
               out): silent for 8 times that interval and at least 4 hours. A door, radar, lamp, plug or speaker reports on change and is
               never "quiet"; the time around a Home Assistant restart is never silence.
  missing      a door / window sensor that looks to MISS events: in a room whose presence sensors moved a lot in the last 3 days, a
               contact sensor that changed 5 or more times in the 7 days before but not once in those 3 days (conservative).
  low battery  a battery level under 20 percent (a sensor with device class battery, a battery_level / battery attribute) or a battery
               binary sensor that is on.
  unavailable  every sensor entity of a device unavailable for more than an hour. Only the entities of the device's own integration count
               (its primary config entry in Home Assistant's registry): a helper that another integration put on the same device never
               goes unavailable and says nothing about the device. Without such entities all of them count.

Camera detections (motion / person entities of a device that has a camera), phones, JARVIS's own entities and anything labelled "No health
alerts", "Offline is normal" or with "ignore" in its label are left out.

Weekly (default Monday 09:00): ONE short list "what to check", by room, device and reason, posted in the administrators' private chat with
JARVIS (ChatHub.post, step 510); nothing to check = nothing posted. URGENT: an unavailable door / window / smoke / water / gas / lock sensor is
posted at once (checked every 10 minutes), at most once per device per day; nothing is judged in the first 15 minutes after a start.
Administrators only; English or French. Nothing here names a home, a room or a device: everything is read live.
"""
from __future__ import annotations

import logging
import statistics
import time
from datetime import timedelta

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "jarvis.sensor_watch"
DATA = "jh_sensor_watch"
HISTORY_DAYS = 10
RECENT_DAYS = 3
MIN_UPDATES = 24            # step 537: a rhythm is only known from at least this many real updates ...
MIN_SPAN_S = 2 * 86400      # ... spread over at least two days,
MAX_USUAL_S = 3600          # ... at least hourly (a sensor that reports less often is not judged: nothing proves it is silent),
REGULAR_FACTOR = 6          # ... and regular: the 90th percentile gap is at most 6 times the median
QUIET_FACTOR = 8
QUIET_MIN_S = 4 * 3600      # never "quiet" for less than 4 hours, whatever the rhythm (a restart is never silence)
SCHEDULED_CLASSES = frozenset(("temperature", "humidity", "pressure"))   # sensors that report on a schedule; everything else reports on change
BURST_MIN_ENTITIES = 5      # a minute in which this many entities (and a fifth of all) were all updated is a restart / reload, not a rhythm
BURST_SHARE = 0.2
UNAVAILABLE_S = 3600
BATTERY_BELOW = 20
MISS_BASE_CHANGES = 5
MISS_PRESENCE_CHANGES = 10
URGENT_GAP_S = 86400
START_GRACE_S = 900
MAX_LINES = 15
SKIP_LABELS = ("no health alerts", "offline is normal")
URGENT_CLASSES = frozenset(("door", "window", "opening", "garage_door", "smoke", "moisture", "gas", "carbon_monoxide", "safety", "tamper"))
PRESENCE_CLASSES = frozenset(("occupancy", "presence", "motion"))
CONTACT_CLASSES = frozenset(("door", "window", "opening", "garage_door"))
HISTORY_CLASSES = PRESENCE_CLASSES | CONTACT_CLASSES   # step 620: the binary sensors whose history is read
DEFAULT_SETTINGS = {"enabled": True, "urgent": True, "day": 0, "hour": 9}
UNUSABLE = ("unavailable", "unknown")
GUEST_PLATFORMS = ("battery_notes",)   # notes on other integrations' devices: never a sign that the device answers
TEXT = {
    "en": {"title": "Sensors to check", "urgent_title": "Sensor offline", "none": "Nothing to check.",
           "unavailable": "unavailable for %(h)s", "battery": "battery %(pct)d%%", "battery_low": "battery low",
           "quiet": "no update for %(h)s (usually every %(u)s)", "missing": "may be missing events: no change in %(d)d days, but the room was busy",
           "room_none": "No room", "urgent": "%(device)s (%(room)s) has been unavailable for %(h)s.",
           "h": "%(n)d h", "m": "%(n)d min", "d": "%(n)d days", "intro": "%(n)d thing(s) to check:"},
    "fr": {"title": "Capteurs à vérifier", "urgent_title": "Capteur hors ligne", "none": "Rien à vérifier.",
           "unavailable": "indisponible depuis %(h)s", "battery": "batterie %(pct)d%%", "battery_low": "batterie faible",
           "quiet": "aucune mise à jour depuis %(h)s (habituellement toutes les %(u)s)",
           "missing": "rate peut-être des événements : aucun changement en %(d)d jours alors que la pièce a été active",
           "room_none": "Sans pièce", "urgent": "%(device)s (%(room)s) est indisponible depuis %(h)s.",
           "h": "%(n)d h", "m": "%(n)d min", "d": "%(n)d jours", "intro": "%(n)d point(s) à vérifier :"},
}


def _t(lang):
    return TEXT["fr" if str(lang or "").lower().startswith("fr") else "en"]


def span(seconds: float, lang: str = "en") -> str:
    t = _t(lang)
    if seconds >= 2 * 86400:
        return t["d"] % {"n": round(seconds / 86400)}
    if seconds >= 3600:
        return t["h"] % {"n": round(seconds / 3600)}
    return t["m"] % {"n": max(1, round(seconds / 60))}


# ---- facts (pure) --------------------------------------------------------------------------------------------------------------
def median_gap(times) -> float | None:
    """The usual gap in seconds between a scheduled sensor's updates (median), or None unless the history clearly shows a regular schedule
    (step 537): enough updates over days, at least hourly, and regular. Restart bursts must be taken out of times first (drop_bursts)."""
    ts = sorted(times or [])
    if len(ts) < MIN_UPDATES or ts[-1] - ts[0] < MIN_SPAN_S:
        return None
    gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
    if len(gaps) < MIN_UPDATES - 1:
        return None
    med = statistics.median(gaps)
    if med > MAX_USUAL_S or sorted(gaps)[int(0.9 * (len(gaps) - 1))] > REGULAR_FACTOR * med:
        return None
    return med


def drop_bursts(by_entity: dict) -> dict:
    """{eid: [ts]} without the updates of burst minutes: a minute in which at least BURST_MIN_ENTITIES entities (and BURST_SHARE of all
    that were read) were updated is a Home Assistant restart or an integration reload, which says nothing about any rhythm."""
    count = {}
    for eid, ts in by_entity.items():
        for m in {int(t // 60) for t in ts}:
            count[m] = count.get(m, 0) + 1
    limit = max(BURST_MIN_ENTITIES, BURST_SHARE * len(by_entity))
    bad = {m for m, c in count.items() if c >= limit}
    return {eid: [t for t in ts if int(t // 60) not in bad and int(t // 60) - 1 not in bad] for eid, ts in by_entity.items()}


def device_findings(dev: dict, now: float) -> list:
    """dev: {"id", "name", "room", "entities": [{"eid", "domain", "dc", "state", "changed", "updated", "battery", "low",
    "own": of the device's own integration}], "times": [ts]}.
    Returns [{"kind", "detail", "seconds", ...}] in the order unavailable, battery, quiet."""
    out = []
    ents = [e for e in dev.get("entities", []) if e.get("domain") in ("sensor", "binary_sensor", "lock")]
    usable = [e for e in ents if e["state"] not in UNUSABLE]
    own = [e for e in ents if e.get("own", True)] or ents
    if own and all(e["state"] in UNUSABLE for e in own):
        age = now - max(e["changed"] for e in own)   # since the last one went
        if age > UNAVAILABLE_S:
            urgent = any(e["domain"] == "lock" or (e["domain"] == "binary_sensor" and e.get("dc") in URGENT_CLASSES) for e in own)
            return [{"kind": "unavailable", "seconds": age, "urgent": urgent}]
    low = [e["battery"] for e in usable if e.get("battery") is not None and e["battery"] < BATTERY_BELOW]
    if low:
        out.append({"kind": "battery", "pct": int(min(low))})
    elif any(e.get("low") for e in usable):
        out.append({"kind": "battery", "pct": None})
    # step 537: only sensors that report on a schedule can be "quiet" (a door, a radar, a lamp, a plug, a speaker is idle by nature)
    heard = max((e["updated"] for e in dev.get("entities", []) if e.get("updated") and e.get("sched")), default=0)
    gap = median_gap(dev.get("times"))
    if gap and heard and now - heard > max(QUIET_FACTOR * gap, QUIET_MIN_S):
        out.append({"kind": "quiet", "seconds": now - heard, "usual": gap})
    return out


def room_findings(rooms: list) -> list:
    """rooms: [{"room", "presence_recent": changes in the last days, "contacts": [{"device", "id", "recent", "base"}]}]. A contact sensor
    that was busy before and silent now, in a room that was busy now, may be missing events."""
    out = []
    for r in rooms or []:
        if r.get("presence_recent", 0) < MISS_PRESENCE_CHANGES:
            continue
        for c in r.get("contacts", []):
            if c.get("base", 0) >= MISS_BASE_CHANGES and c.get("recent", 0) == 0:
                out.append({"id": c["id"], "device": c["device"], "room": r["room"], "kind": "missing", "days": RECENT_DAYS})
    return out


def collect(devices: list, rooms: list, now: float) -> list:
    """Every finding: [{"id", "device", "room", "kind", ..., "urgent"}], sorted by room then device."""
    out = []
    for dev in devices or []:
        for f in device_findings(dev, now):
            out.append(dict(f, id=dev["id"], device=dev["name"], room=dev.get("room") or "", urgent=bool(f.get("urgent"))))
    out += [dict(f, urgent=False) for f in room_findings(rooms)]
    out.sort(key=lambda f: ((f["room"] or "￿").casefold(), f["device"].casefold(), f["kind"]))
    return out


def reason(f: dict, lang: str) -> str:
    t = _t(lang)
    k = f["kind"]
    if k == "unavailable":
        return t["unavailable"] % {"h": span(f["seconds"], lang)}
    if k == "battery":
        return t["battery"] % {"pct": f["pct"]} if f.get("pct") is not None else t["battery_low"]
    if k == "quiet":
        return t["quiet"] % {"h": span(f["seconds"], lang), "u": span(f["usual"], lang)}
    return t["missing"] % {"d": f.get("days", RECENT_DAYS)}


def report(findings: list, lang: str = "en") -> str:
    """The short list for the chat: grouped by device (several reasons on one line), rooms in order. Empty text when nothing is found."""
    t = _t(lang)
    rows = {}
    for f in findings or []:
        rows.setdefault((f["room"], f["device"], f["id"]), []).append(reason(f, lang))
    if not rows:
        return ""
    lines = ["• %s · %s: %s" % (room or t["room_none"], device, "; ".join(rs)) for (room, device, _i), rs in list(rows.items())[:MAX_LINES]]
    more = len(rows) - MAX_LINES
    if more > 0:
        lines.append("… +%d" % more)
    return t["intro"] % {"n": len(rows)} + "\n" + "\n".join(lines)


def urgent_due(findings: list, sent: dict, now: float) -> list:
    """The urgent findings that may be posted now: once per device per day."""
    out = []
    for f in findings:
        if f.get("urgent") and now - sent.get(f["id"], -URGENT_GAP_S) >= URGENT_GAP_S:
            out.append(f)
    return out


def due(settings: dict, last_run: float, local, now: float) -> bool:
    """Weekly: switched on, the chosen weekday and hour (local: timestamp -> local datetime), not run in the last 6 days."""
    if not settings.get("enabled"):
        return False
    t = local(now)
    return t.weekday() == settings.get("day", 0) and t.hour == settings.get("hour", 9) and now - (last_run or 0) > 6 * 86400


def clean_settings(current: dict, values: dict) -> dict:
    out = dict(DEFAULT_SETTINGS, **(current or {}))
    for k in ("enabled", "urgent"):
        if k in values:
            if not isinstance(values[k], bool):
                raise ValueError("%s: on or off only" % k)
            out[k] = values[k]
    for k, hi in (("day", 6), ("hour", 23)):
        if k in values:
            v = values[k]
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= hi:
                raise ValueError("%s: 0 to %d" % (k, hi))
            out[k] = v
    return out


# ---- Home Assistant side -------------------------------------------------------------------------------------------------------------
def _labels(registry_entry, label_names: dict) -> set:
    return {label_names.get(x, str(x)).strip().casefold() for x in (getattr(registry_entry, "labels", None) or ())}


def _ignored(names: set) -> bool:
    return any(n in SKIP_LABELS or "ignore" in n for n in names)


async def db_job(hass, func, *args):
    """Runs func(*args) in the recorder's own database executor (Home Assistant 2026.12 warns about database reads from any other
    executor); in the normal executor when the recorder is not there."""
    try:
        from homeassistant.components.recorder import get_instance
        run = get_instance(hass).async_add_executor_job
    except Exception:  # noqa: BLE001 - no recorder
        run = hass.async_add_executor_job
    return await run(func, *args)


def gather(hass, now: float, history_days: int = HISTORY_DAYS) -> tuple:
    """(devices, rooms) read from Home Assistant's registries, states and the recorder history. Runs in the executor.
    history_days 0: the present states only, the database is not read."""
    from datetime import datetime, timezone
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, label_registry as lr
    ereg, dreg, areg, lreg = er.async_get(hass), dr.async_get(hass), ar.async_get(hass), lr.async_get(hass)
    label_names = {x.label_id: x.name for x in lreg.async_list_labels()}
    cam_devices = {e.device_id for e in ereg.entities.values() if e.domain == "camera" and e.device_id}
    devs, ids = {}, []
    for ent in ereg.entities.values():
        st = hass.states.get(ent.entity_id)
        if ent.disabled_by or st is None or not ent.device_id or ent.platform in ("mobile_app", "jarvis", "person"):
            continue
        dev = dreg.async_get(ent.device_id)
        if dev is None or getattr(dev, "entry_type", None) is not None or ent.device_id in cam_devices:
            continue
        _both = _labels(ent, label_names) | _labels(dev, label_names)
        if _ignored(_both):
            continue
        a = st.attributes
        bat = None
        for key in ("battery_level", "battery"):
            try:
                if a.get(key) is not None:
                    bat = float(a[key])
                    break
            except (TypeError, ValueError):
                pass
        dc = a.get("device_class")
        low = False
        if ent.domain == "sensor" and dc == "battery":
            try:
                bat = float(st.state)
            except (TypeError, ValueError):
                pass
        elif ent.domain == "binary_sensor" and dc == "battery":
            low = st.state == "on"
        main = getattr(dev, "primary_config_entry", None)
        d = devs.setdefault(ent.device_id, {"id": ent.device_id, "name": dev.name_by_user or dev.name or "?", "room": "", "area_id": dev.area_id,
                                            "entities": [], "times": []})
        d["entities"].append({"eid": ent.entity_id, "domain": ent.domain, "dc": dc, "state": st.state, "changed": st.last_changed.timestamp(),
                              "updated": st.last_updated.timestamp(), "battery": bat, "low": low,
                              "sched": ent.domain == "sensor" and dc in SCHEDULED_CLASSES,
                              "own": ent.platform not in GUEST_PLATFORMS and (not main or getattr(ent, "config_entry_id", None) == main)})
        if (ent.domain == "sensor" and dc in SCHEDULED_CLASSES) or (ent.domain == "binary_sensor" and dc in HISTORY_CLASSES):
            ids.append(ent.entity_id)   # step 620: only the entities whose history is read below (rhythm of the scheduled sensors, room presence / contacts)
        if ent.area_id and not d["area_id"]:
            d["area_id"] = ent.area_id
    for d in devs.values():
        area = areg.async_get_area(d["area_id"]) if d["area_id"] else None
        d["room"] = area.name if area else ""
    hist = {}
    if history_days and ids:
        from homeassistant.components.recorder import history
        hist = history.get_significant_states(hass, datetime.fromtimestamp(now - history_days * 86400, timezone.utc),
                                              datetime.fromtimestamp(now, timezone.utc), ids, include_start_time_state=False,
                                              significant_changes_only=False, no_attributes=True)
    by_entity = {eid: sorted(s.last_updated.timestamp() for s in rows) for eid, rows in hist.items()}
    steady = drop_bursts(by_entity)   # step 537: no restart bursts in the rhythm
    for d in devs.values():
        for e in d["entities"]:
            if e["sched"]:
                d["times"] += steady.get(e["eid"], [])
    # rooms: presence changes lately, contact sensors' changes before and lately
    cut = now - RECENT_DAYS * 86400
    rooms = {}
    for d in devs.values():
        for e in d["entities"]:
            if e["domain"] != "binary_sensor" or not d["area_id"]:
                continue
            ts = steady.get(e["eid"], [])   # without restart bursts, like the rhythm above
            r = rooms.setdefault(d["area_id"], {"room": d["room"], "presence_recent": 0, "contacts": []})
            if e["dc"] in PRESENCE_CLASSES:
                r["presence_recent"] += sum(1 for t in ts if t >= cut)
            elif e["dc"] in CONTACT_CLASSES:
                r["contacts"].append({"id": d["id"], "device": d["name"], "recent": sum(1 for t in ts if t >= cut), "base": sum(1 for t in ts if t < cut)})
    return list(devs.values()), list(rooms.values())


def _local(ts):
    from homeassistant.util import dt as dt_util
    return dt_util.as_local(dt_util.utc_from_timestamp(ts))


async def notify_admins(hass, title: str, message: str, tag: str, phone: bool) -> None:
    """Administrators only: their private chat with JARVIS and, when phone is set, their phones on the Alerts channel."""
    try:
        from .household_chat.const import DATA as CHAT
        hub = hass.data.get(CHAT)
        if hub is not None:
            await hub.post(message, title, "admins")
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: sensor watch chat post failed: %s", type(exc).__name__)
    if not phone:
        return
    try:
        from . import notify_routing as nr
        payload = {"title": title, "message": message}
        routed = await nr.route_private(hass, payload, nr.ALERT, None, tag)
        if routed is None:
            from .jh_notify import admin_phones, _call
            data = nr.with_channel(payload, nr.ALERT, tag)
            for service in await admin_phones(hass):
                await _call(hass, service, data, False)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: sensor watch phone alert failed: %s", type(exc).__name__)


class Runner:
    def __init__(self, hass, store, data) -> None:
        self.hass = hass
        self.store = store
        self.data = data
        self.data["settings"] = dict(DEFAULT_SETTINGS, **(data.get("settings") or {}))
        self.data.setdefault("last_run", 0)
        self.data.setdefault("urgent_sent", {})
        self.data.setdefault("last_report", "")
        self.started = time.time()

    def save(self) -> None:
        if self.store is not None:
            self.store.async_delay_save(lambda: self.data, 10)

    @property
    def lang(self) -> str:
        return str(getattr(getattr(self.hass, "config", None), "language", "") or "en")

    async def findings(self, now: float | None = None, history_days: int = HISTORY_DAYS) -> list:
        now = time.time() if now is None else now
        if history_days:
            devices, rooms = await db_job(self.hass, gather, self.hass, now, history_days)
        else:
            devices, rooms = await self.hass.async_add_executor_job(gather, self.hass, now, 0)
        return collect(devices, rooms, now)

    async def run(self, now: float | None = None, post: bool = True) -> dict:
        """The weekly list: stored, and posted in the administrators' chat when there is something to check."""
        now = time.time() if now is None else now
        found = await self.findings(now)
        text = report(found, self.lang)
        self.data["last_run"] = now
        self.data["last_report"] = text
        self.save()
        if text and post:
            await notify_admins(self.hass, _t(self.lang)["title"], text, "jarvis-sensor-watch", False)
        return {"items": len({(f["id"]) for f in found}), "text": text}

    async def urgent(self, now: float | None = None) -> int:
        """Unavailable door / window / smoke / water / lock sensors: posted at once, once per device per day."""
        now = time.time() if now is None else now
        s = self.data["settings"]
        if not (s["enabled"] and s["urgent"]) or now - self.started < START_GRACE_S:
            return 0
        # unavailable sensors are seen in the present states: no history read every 10 minutes
        found = [f for f in await self.findings(now, 0) if f.get("urgent")]
        sent = self.data["urgent_sent"]
        self.data["urgent_sent"] = sent = {k: t for k, t in sent.items() if now - t < URGENT_GAP_S}
        n = 0
        for f in urgent_due(found, sent, now):
            sent[f["id"]] = now
            t = _t(self.lang)
            await notify_admins(self.hass, t["urgent_title"], t["urgent"] % {"device": f["device"], "room": f["room"] or t["room_none"],
                                                                         "h": span(f["seconds"], self.lang)}, "jarvis-sensor-offline-" + f["id"][:8], True)
            n += 1
        if n:
            self.save()
        return n

    async def sensor_tick(self, _now=None) -> None:
        try:
            await self.urgent()
            s = self.data["settings"]
            if due(s, self.data["last_run"], _local, time.time()) and time.time() - self.started >= START_GRACE_S:
                await self.run()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: sensor watch failed: %s", type(exc).__name__)


def register(hass) -> None:
    """Starts the sensor watch (once) and registers the administrator commands. Safe to call twice."""
    if hass.data.get(DATA):
        return
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.helpers.storage import Store

    store = Store(hass, 1, STORE_KEY)
    hass.data[DATA] = {"runner": None}

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/sensor_watch"})
    @websocket_api.async_response
    async def ws_get(hass_, connection, msg):
        r = hass_.data[DATA]["runner"]
        connection.send_result(msg["id"], {"settings": dict(r.data["settings"]) if r else dict(DEFAULT_SETTINGS),
                                           "last_run": r.data["last_run"] if r else 0, "report": r.data["last_report"] if r else "",
                                           "active": r is not None})

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/sensor_watch_settings", vol.Optional("enabled"): bool, vol.Optional("urgent"): bool,
                                      vol.Optional("day"): int, vol.Optional("hour"): int, vol.Optional("run_now"): bool})
    @websocket_api.async_response
    async def ws_set(hass_, connection, msg):
        r = hass_.data[DATA]["runner"]
        if r is None:
            connection.send_error(msg["id"], "not_ready", "The sensor watch is not running yet")
            return
        try:
            r.data["settings"] = clean_settings(r.data["settings"], {k: msg[k] for k in ("enabled", "urgent", "day", "hour") if k in msg})
        except ValueError as exc:
            connection.send_error(msg["id"], "invalid_settings", str(exc))
            return
        r.save()
        res = await r.run() if msg.get("run_now") else {}
        connection.send_result(msg["id"], {"settings": dict(r.data["settings"]), "last_run": r.data["last_run"], "report": r.data["last_report"], **res})

    for cmd in (ws_get, ws_set):
        websocket_api.async_register_command(hass, cmd)

    async def boot_sensor_watch() -> None:
        data = await store.async_load() or {}
        runner = Runner(hass, store, data)
        hass.data[DATA]["runner"] = runner
        async_track_time_interval(hass, runner.sensor_tick, timedelta(minutes=10))

    hass.async_create_task(boot_sensor_watch())
