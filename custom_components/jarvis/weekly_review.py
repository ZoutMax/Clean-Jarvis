"""Clean Jarvis step 511: a weekly review of the house's own history, with proposals an administrator approves.

Once a week (off by default; an administrator switches it on in the Weekly review card of the Suggestions tab, with a day and an
hour) JARVIS reads the past 7 days of Home Assistant's own recorder history (InfluxDB is not needed) and works out plain facts per
room:

  * fights      a hand change of a lamp or heater that an automation reversed within 10 minutes (the automation fought the person)
  * lamps       a lamp left on for 30 minutes or more while its room was empty (counted per episode)
  * heater      minutes a heater ran while its room was empty; minutes the room was more than 2 degrees above its target
  * flapping    a presence sensor that went off for under 5 minutes and came back (it drops while someone sits still). Step 720:
                the flapping rule counts only drop-outs longer than the room's current lights-off delay (a shorter one never
                switched the lamps off), and does not apply when that delay already is 5 minutes or more
  * openings    minutes a heater ran while a door / window of the room was open
  * energy      kWh per energy sensor over the week (report only)

Deterministic rules turn the facts into at most 5 proposals, each with its evidence numbers and ONE concrete change: a value of a
trigger_variables key of an automation JARVIS made (presence lamps: off_minutes of that room; room heating: min_on_minutes,
empty_minutes, door_open_seconds, pause_minutes). No model invents anything: a proposal exists only when a rule fires on counted
numbers. Nothing is applied until an administrator approves it; then automations.yaml is copied to a dated backup, the value is
changed only if it is still the one the proposal saw, and automations are reloaded. A dismissed proposal never comes back. Step 718:
the JARVIS model adds its advice under each open proposal (suggestion_advice.py); it changes and decides nothing.

Privacy: the facts are about rooms and devices, never about who was where. Everything here (the report, the proposals, the commands
and the services) is administrator only; the heads-up goes to the administrators' private chat with JARVIS, not to the notification
bell that every login reads. Nothing here names a home, a room, a person or a device.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time

_LOGGER = logging.getLogger(__name__)

WINDOW_S = 7 * 86400
FIGHT_S = 600            # an automation reverting a hand change within this many seconds is a fight
LEFT_ON_S = 1800         # a lamp on this long in an empty room counts as left on
FLAP_GAP_S = 300         # an off gap shorter than this between two "on" stretches is a flap
OVERSHOOT_C = 2.0
MAX_PROPOSALS = 5
KEEP_BACKUPS = 5
FILE = "weekly_review.json"
# rule thresholds (counted numbers, not guesses)
MIN_FLAPS, MIN_LEFT_ON, MIN_FIGHTS = 6, 3, 3
MIN_OVERSHOOT_MIN, MIN_EMPTY_HEAT_MIN, MIN_OPEN_HEAT_MIN = 120, 120, 60
DATA = "jh_weekly_review"


# ---- facts (pure: series are lists of (timestamp, value) sorted by time) ----------------------------------------------------------
def stretches(series, start, end, want):
    """[(a, b)] where the last known value equals want (a state before the window carries into it)."""
    out, cur, since = [], None, start
    for ts, val in sorted(series or [], key=lambda r: r[0]):
        ts = min(max(ts, start), end)
        if cur == want and ts > since:
            out.append((since, ts))
        cur, since = val, ts
    if cur == want and end > since:
        out.append((since, end))
    return out


def overlap(a, b):
    """[(x, y)] where both lists of stretches hold."""
    out = []
    for s1, e1 in a:
        for s2, e2 in b:
            s, e = max(s1, s2), min(e1, e2)
            if e > s:
                out.append((s, e))
    return out


def total_minutes(spans) -> int:
    return int(sum(e - s for s, e in spans) // 60)


def flap_gaps(presence, start, end, gap=FLAP_GAP_S) -> tuple:
    """The lengths (seconds) of the off gaps shorter than gap that sit between two on stretches."""
    on = stretches(presence, start, end, True)
    return tuple(a2 - b1 for (a1, b1), (a2, b2) in zip(on, on[1:]) if 0 < a2 - b1 < gap)


def flaps(presence, start, end, gap=FLAP_GAP_S) -> int:
    """Off gaps shorter than gap that sit between two on stretches."""
    return len(flap_gaps(presence, start, end, gap))


def lamps_left_on(lights, presence, start, end) -> tuple:
    """(episodes, minutes): lamp-on stretches that overlapped an empty room for LEFT_ON_S or more. lights: {lamp: series of (ts, bool)}."""
    empty = stretches(presence, start, end, False)
    eps, mins = 0, 0
    for series in (lights or {}).values():
        for a, b in stretches(series, start, end, True):
            long = [s for s in overlap([(a, b)], empty) if s[1] - s[0] >= LEFT_ON_S]
            if long:
                eps += 1
                mins += total_minutes(long)
    return eps, mins


def heater_minutes(heaters, presence, openings, start, end) -> dict:
    """{"empty": minutes a heater ran in an empty room, "open": minutes it ran with a door / window open}."""
    empty = stretches(presence, start, end, False) if presence else []
    opened = stretches(openings, start, end, True)
    e = o = 0
    for series in (heaters or {}).values():
        on = stretches(series, start, end, True)
        e += total_minutes(overlap(on, empty))
        o += total_minutes(overlap(on, opened))
    return {"empty": e, "open": o}


def overshoot_minutes(temps, targets, start, end, margin=OVERSHOOT_C) -> int:
    """Minutes the room was more than margin above its target (the last known target and temperature at every change)."""
    ev = sorted([(t, "t", v) for t, v in temps or []] + [(t, "g", v) for t, v in targets or []], key=lambda r: r[0])
    temp = goal = None
    since = start
    secs = 0.0
    for ts, kind, v in ev:
        ts = min(max(ts, start), end)
        if temp is not None and goal is not None and temp - goal > margin:
            secs += max(0, ts - since)
        since = ts
        if kind == "t":
            temp = v
        else:
            goal = v
    if temp is not None and goal is not None and temp - goal > margin:
        secs += max(0, end - since)
    return int(secs // 60)


def fights(changes) -> int:
    """changes: [(ts, direction, by_person)] of one kind of device in a room, direction True = on. A hand change followed within
    FIGHT_S by an automation's opposite change counts once."""
    rows = sorted(changes or [], key=lambda r: r[0])
    n = 0
    for i, (ts, d, hand) in enumerate(rows):
        if not hand:
            continue
        for ts2, d2, hand2 in rows[i + 1:]:
            if ts2 - ts > FIGHT_S:
                break
            if not hand2 and d2 != d:
                n += 1
                break
    return n


def room_facts(room, start, end) -> dict:
    """room: {"name", "area_id", "presence": [(ts,bool)], "lights": {id: [(ts,bool)]}, "light_changes": [(ts,bool,hand)],
    "heaters": {id: [(ts,bool)]}, "heater_changes": [(ts,bool,hand)], "temps": [...], "targets": [...], "openings": [(ts,bool)]}."""
    presence = room.get("presence")
    left, left_min = lamps_left_on(room.get("lights"), presence, start, end) if presence else (0, 0)
    hm = heater_minutes(room.get("heaters"), presence, room.get("openings"), start, end)
    return {"name": room.get("name") or room.get("area_id") or "?", "area_id": room.get("area_id"),
            "flaps": flaps(presence, start, end), "flap_gaps": flap_gaps(presence, start, end),
            "lamps_left_on": left, "lamps_left_on_minutes": left_min,
            "lamp_fights": fights(room.get("light_changes")), "heater_fights": fights(room.get("heater_changes")),
            "heater_empty_minutes": hm["empty"], "heater_open_minutes": hm["open"],
            "overshoot_minutes": overshoot_minutes(room.get("temps"), room.get("targets"), start, end)}


# ---- proposals (deterministic) --------------------------------------------------------------------------------------------------------
def _replaced(autos, auto_id: str) -> bool:
    """An older automation of JARVIS that a newer one in the file took over from: it is switched off and only kept."""
    ids = {str(a.get("id")) for a in autos or [] if isinstance(a, dict)}
    if auto_id.startswith("jarvis_presence_lights_"):
        return any(i.startswith("jarvis_lights_") for i in ids)
    return auto_id in ("room_heating", "jh_heater_switches") and "heating_controller" in ids


def _find(autos, var, area_id=None, needs=None):
    """The automation (a dict) of the file whose trigger_variables hold var (and, for a room's, its area), or None."""
    for a in autos or []:
        tv = a.get("trigger_variables") if isinstance(a, dict) else None
        if isinstance(tv, dict) and var in tv and (area_id is None or tv.get("area") == area_id) and (needs is None or needs in tv) \
                and not _replaced(autos, str(a.get("id"))):
            return a
    return None


def _change(autos, var, new_fn, area_id=None):
    # a room-heating variable lives in the automation that also holds heater_label; a lamp one in a per-room automation (area)
    a = _find(autos, var, area_id, "heater_label" if area_id is None else "area")
    if not a:
        return None
    old = a["trigger_variables"][var]
    if not isinstance(old, (int, float)) or isinstance(old, bool):
        return None
    new = new_fn(old)
    if new is None or new == old:
        return None
    return {"type": "automation_var", "automation_id": str(a.get("id")), "var": var, "old": old, "new": new}


def _sig(rule, room, change) -> str:
    return "|".join((rule, str(room), str(change["automation_id"]), change["var"], str(change["new"])))


def _flaps_past_delay(f, autos, area_id) -> tuple:
    """(count, delay in minutes) of the drop-outs that outlast the room's current lights-off delay, so did switch the lamps off.
    (0, None) without a delay to change, or when the delay already covers every gap counted as a drop-out (step 720)."""
    a = _find(autos, "off_minutes", area_id, "area")
    delay = a["trigger_variables"]["off_minutes"] if a else None
    if not isinstance(delay, (int, float)) or delay * 60 >= FLAP_GAP_S:
        return 0, None
    return sum(1 for g in f.get("flap_gaps") or () if g > delay * 60), delay


def _up(o):
    return min(30, int(o * 2)) if o < 30 else None


def _sooner(o):
    return max(5, int(o // 2)) if o > 5 else None


def _down(o):
    return max(2, int(o // 2)) if o > 2 else None


def proposals(facts, autos, dismissed=(), limit=MAX_PROPOSALS) -> list:
    """facts: [room_facts]; autos: the automations.yaml list. Returns at most limit proposals, strongest first, each
    {"id", "rule", "room", "headline", "evidence", "change", "score", "status": "pending"}; none for a dismissed id, none
    that would change the same value twice."""
    cands = []

    def add(rule, f, score, headline, evidence, change):
        if change:
            cands.append({"id": _sig(rule, f["name"], change), "rule": rule, "room": f["name"], "headline": headline,
                          "evidence": evidence, "change": change, "score": score, "status": "pending",
                          "summary": "%s: %s \u2192 %s" % (change["var"], change["old"], change["new"])})

    for f in facts or []:
        r, aid = f["name"], f.get("area_id")
        drops, delay = _flaps_past_delay(f, autos, aid)
        if drops >= MIN_FLAPS:
            add("flapping", f, drops * 3, "%s: the presence sensor drops out and comes back, so lamps flicker off. Wait longer before switching off." % r,
                ["%d short drop-outs (under %d minutes) of the presence sensor in 7 days, each longer than the %s-minute lights-off delay"
                 % (drops, FLAP_GAP_S // 60, delay)],
                _change(autos, "off_minutes", _up, aid))
        elif f["lamps_left_on"] >= MIN_LEFT_ON:
            ch = _change(autos, "off_minutes", _down, aid)
            # 2026-12-28 (review of step 720): the shorter delay must still cover the sensor's drop-outs, or the lamps would flicker off
            # and the flapping rule would ask for a longer delay again next week. MIN_FLAPS or more gaps longer than the new delay: nothing.
            if ch and sum(1 for g in f.get("flap_gaps") or () if g > ch["new"] * 60) >= MIN_FLAPS:
                ch = None
            add("lamps_left_on", f, f["lamps_left_on"] * 2, "%s: lamps stayed on in the empty room. Switch off sooner." % r,
                ["%d times a lamp stayed on 30 minutes or more in the empty room (%d minutes in all)" % (f["lamps_left_on"], f["lamps_left_on_minutes"])],
                ch)
        if f["lamp_fights"] >= MIN_FIGHTS:
            add("lamp_fights", f, f["lamp_fights"] * 4, "%s: lamps you switched by hand were switched back by an automation. Wait longer before switching off." % r,
                ["%d hand changes of a lamp reversed within 10 minutes" % f["lamp_fights"]],
                _change(autos, "off_minutes", _up, aid))
        if f["heater_fights"] >= MIN_FIGHTS:
            add("heater_fights", f, f["heater_fights"] * 4, "%s: your hand changes of the heater were reversed. Pause the automation longer after a hand change." % r,
                ["%d hand changes of a heater reversed within 10 minutes" % f["heater_fights"]],
                _change(autos, "pause_minutes", lambda o: min(480, int(o * 1.5)) if o < 480 else None, None))
        if f["overshoot_minutes"] >= MIN_OVERSHOOT_MIN:
            add("overshoot", f, f["overshoot_minutes"] // 10, "%s: the room ran more than 2 degrees above its target. Use shorter heating cycles." % r,
                ["%d minutes more than 2 degrees above the target in 7 days" % f["overshoot_minutes"]],
                _change(autos, "min_on_minutes", _down, None))
        if f["heater_empty_minutes"] >= MIN_EMPTY_HEAT_MIN:
            add("heater_empty", f, f["heater_empty_minutes"] // 10, "%s: the heater ran while the room was empty. Stop heating sooner after the room empties." % r,
                ["%d minutes of heating in the empty room in 7 days" % f["heater_empty_minutes"]],
                _change(autos, "empty_off_minutes", _sooner, None) or _change(autos, "empty_minutes", _sooner, None))
        if f["heater_open_minutes"] >= MIN_OPEN_HEAT_MIN:
            add("heater_open", f, f["heater_open_minutes"] // 5, "%s: the heater ran with a door or window open. Stop heating sooner when one opens." % r,
                ["%d minutes of heating with a door or window open in 7 days" % f["heater_open_minutes"]],
                _change(autos, "door_open_seconds", lambda o: max(30, int(o // 2)) if o > 30 else None, None))
    out, used, skip = [], set(), set(dismissed or ())
    for c in sorted(cands, key=lambda c: -c["score"]):
        key = (c["change"]["automation_id"], c["change"]["var"])
        if c["id"] in skip or key in used:
            continue
        used.add(key)
        out.append(c)
        if len(out) >= limit:
            break
    return out


def report(week_end, facts, props, energy) -> str:
    """The weekly report, markdown. Rooms and devices only."""
    day = _local(week_end).strftime("%Y-%m-%d")
    lines = ["# Weekly review, week to %s" % day, ""]
    if props:
        lines += ["## Proposals (nothing is changed until you approve)", ""]
        for p in props:
            lines.append("- %s%s (%s). Evidence: %s" % ("**%s** " % p["room"] if p.get("room") else "", p["headline"],
                                                       p.get("summary") or "information", "; ".join(p["evidence"])))
        lines.append("")
    else:
        lines += ["No proposals this week.", ""]
    lines += ["## Rooms", "", "| Room | Presence drop-outs | Lamps left on | Lamp fights | Heater fights | Heating while empty (min) | Over target (min) | Heating with opening open (min) |",
              "|---|---|---|---|---|---|---|---|"]
    for f in facts or []:
        lines.append("| %s | %d | %d | %d | %d | %d | %d | %d |" % (f["name"], f["flaps"], f["lamps_left_on"], f["lamp_fights"], f["heater_fights"],
                                                                   f["heater_empty_minutes"], f["overshoot_minutes"], f["heater_open_minutes"]))
    if energy:
        lines += ["", "## Energy this week (kWh)", ""] + ["- %s: %.2f" % (n, v) for n, v in sorted(energy.items(), key=lambda kv: -kv[1])]
    return "\n".join(lines) + "\n"


# ---- storage, approval -------------------------------------------------------------------------------------------------------------------
def _path(hass) -> str:
    return hass.config.path("jarvis", FILE)


def load(hass) -> dict:
    try:
        with open(_path(hass), encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        data = {}
    data.setdefault("settings", {"enabled": False, "day": 6, "hour": 8})
    data.setdefault("proposals", [])
    data.setdefault("dismissed", [])
    data.setdefault("report", "")
    data.setdefault("last_run", 0)
    return data


def save(hass, data) -> None:
    p = _path(hass)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, p)


def clean_settings(value) -> dict:
    try:
        day, hour = int(value.get("day", 6)), int(value.get("hour", 8))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("day 0-6 and hour 0-23")
    if not (0 <= day <= 6 and 0 <= hour <= 23):
        raise ValueError("day 0-6 and hour 0-23")
    return {"enabled": value.get("enabled") is True, "day": day, "hour": hour}


def apply_to_autos(autos, change) -> str:
    """Change the value in the list (in place). Returns "" or the reason it was not done (the automation is gone or the value is no
    longer the one the proposal saw)."""
    if isinstance(change, dict) and change.get("type") == "new_automation":   # step 513: a new automation the editor would write
        cfg = change.get("config")
        if not isinstance(cfg, dict) or not cfg.get("id"):
            return "unsupported change"
        if any(isinstance(a, dict) and str(a.get("id")) == str(cfg["id"]) for a in autos or []):
            return "an automation with this id already exists"
        autos.append(dict(cfg))
        return ""
    if not isinstance(change, dict) or change.get("type") != "automation_var":
        return "unsupported change"
    for a in autos or []:
        if isinstance(a, dict) and str(a.get("id")) == change["automation_id"]:
            if _replaced(autos, change["automation_id"]):
                return "the automation was replaced by a newer one"
            tv = a.get("trigger_variables")
            if not isinstance(tv, dict) or change["var"] not in tv:
                return "the automation no longer has this setting"
            if tv[change["var"]] != change["old"]:
                return "the setting changed since (now %s)" % tv[change["var"]]
            tv[change["var"]] = change["new"]
            return ""
    return "the automation is gone"


async def approve(hass, pid) -> dict:
    """Apply one pending proposal: backup automations.yaml, change the value, reload automations. Only ever called by an
    administrator's explicit approval (the websocket command is administrator only)."""
    from . import kit_automations as ka
    data = await hass.async_add_executor_job(load, hass)   # step 571: the file is read off the event loop
    prop = next((p for p in data["proposals"] if p["id"] == pid and p.get("status") == "pending"), None)
    if prop is None:
        return {"ok": False, "reason": "no such pending proposal"}
    async with ka._lock(hass):
        p = ka.path(hass)
        autos = await hass.async_add_executor_job(ka.read_file, p)
        why = apply_to_autos(autos, prop["change"])
        if why:
            prop["status"] = "stale"
            await hass.async_add_executor_job(save, hass, data)
            return {"ok": False, "reason": why}
        backup = "%s.weekly-%s" % (p, _local(time.time()).strftime("%Y%m%d-%H%M%S"))
        await hass.async_add_executor_job(shutil.copyfile, p, backup)
        await hass.async_add_executor_job(_prune_backups, p)
        await hass.async_add_executor_job(ka.write_file, p, autos)
    await hass.services.async_call("automation", "reload", {}, blocking=True)
    prop["status"] = "applied"
    prop["applied"] = time.time()
    await hass.async_add_executor_job(save, hass, data)
    return {"ok": True, "backup": os.path.basename(backup)}


def _prune_backups(p) -> None:
    d, base = os.path.dirname(p), os.path.basename(p) + ".weekly-"
    for f in sorted(f for f in os.listdir(d) if f.startswith(base))[:-KEEP_BACKUPS]:
        try:
            os.remove(os.path.join(d, f))
        except OSError:
            pass


async def dismiss(hass, pid) -> bool:
    data = await hass.async_add_executor_job(load, hass)   # step 571: the file is read off the event loop
    prop = next((p for p in data["proposals"] if p["id"] == pid and p.get("status") in ("pending", "info")), None)
    if prop is None:
        return False
    prop["status"] = "dismissed"
    try:   # jh-quiet-533: a dismissed proposal teaches its rule
        from . import quiet_learn as _jh_ql
        _jh_ql.note_dismissed("review_" + str(prop.get("rule") or ""))
    except Exception:  # noqa: BLE001
        pass
    if pid not in data["dismissed"]:
        data["dismissed"].append(pid)
    await hass.async_add_executor_job(save, hass, data)
    return True


# ---- reading the house (recorder) ----------------------------------------------------------------------------------------------------------
def _local(ts):
    """A timestamp as Home Assistant's local time (its configured zone, never the process clock)."""
    from homeassistant.util import dt as dt_util
    return dt_util.as_local(dt_util.utc_from_timestamp(ts))


def _num(state):
    try:
        return float(state)
    except (TypeError, ValueError):
        return None


def _ok(s):
    return s.state not in ("unavailable", "unknown")


def _merge_any(series_by_entity):
    """One presence series: on while any sensor is on."""
    ev = sorted((t, eid, v) for eid, rows in series_by_entity.items() for t, v in rows)
    state, out = {}, []
    for t, eid, v in ev:
        state[eid] = v
        out.append((t, any(state.values())))
    return out


def _changes(rows, hand_ts=()):
    """[(ts, on, by_person)] from state rows: a change made under a login's context is a hand change (the recorder's history rows carry
    no context, so hand_ts, the timestamps the recorder's tables give for changes a login made, is checked too, within 2 seconds)."""
    out, prev = [], None
    for s in rows or []:
        if not _ok(s):
            continue
        on = s.state not in ("off", "idle")
        if prev is not None and on != prev:
            ts = s.last_changed.timestamp()
            hand = bool(getattr(getattr(s, "context", None), "user_id", None)) or any(abs(ts - h) <= 2 for h in hand_ts)
            out.append((ts, on, hand))
        prev = on
    return out


def gather(hass, start, end) -> tuple:
    """(rooms, energy) from Home Assistant's registries and recorder history. Runs in the executor. A room is a Home Assistant area; its
    lamps are light.*, its heaters climate.* and switches labelled Heater, its presence the occupancy / presence sensors, its
    openings the door / window sensors. Nothing is read about people."""
    from datetime import datetime, timezone
    from homeassistant.components.recorder import history
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, label_registry as lr
    ereg, dreg, areg, lreg = er.async_get(hass), dr.async_get(hass), ar.async_get(hass), lr.async_get(hass)
    heater_labels = {x.label_id for x in lreg.async_list_labels() if re.sub(r"[\s_]+", " ", x.name).strip().lower() == "heater"}
    rooms, ids, energy_ids = {}, [], []
    for ent in ereg.entities.values():
        st = hass.states.get(ent.entity_id)
        if ent.disabled_by or st is None:
            continue
        dc = st.attributes.get("device_class")
        if ent.domain == "sensor" and dc == "energy":
            energy_ids.append(ent.entity_id)
            continue
        dev = dreg.async_get(ent.device_id) if ent.device_id else None
        aid = ent.area_id or (dev.area_id if dev else None)
        if not aid or areg.async_get_area(aid) is None:
            continue
        kind = None
        if ent.domain == "light":
            kind = "light"
        elif ent.domain == "climate" or (ent.domain == "switch" and heater_labels & set(ent.labels or ())):
            kind = "heater"
        elif ent.domain == "binary_sensor" and dc in ("occupancy", "presence"):
            kind = "presence"
        elif ent.domain == "binary_sensor" and dc in ("door", "window", "opening", "garage_door"):
            kind = "opening"
        if kind:
            rooms.setdefault(aid, {"area_id": aid, "name": areg.async_get_area(aid).name, "ents": {}})["ents"][ent.entity_id] = (kind, ent.domain)
            ids.append(ent.entity_id)
    allids = ids + energy_ids
    hist = history.get_significant_states(hass, datetime.fromtimestamp(start, timezone.utc), datetime.fromtimestamp(end, timezone.utc),
                                          allids, include_start_time_state=True, no_attributes=False) if allids else {}

    from . import automation_ideas as ideas
    hand = ideas.fetch_hand(hass, allids, start, end) if allids else {}   # step 513: who made a change (a login) from the recorder tables

    def tl(rows, fn):
        return [(s.last_changed.timestamp(), v) for s in rows or [] if _ok(s) for v in (fn(s),) if v is not None]

    out = []
    for r in rooms.values():
        room = {"area_id": r["area_id"], "name": r["name"], "presence": [], "lights": {}, "light_changes": [], "heaters": {},
                "heater_changes": [], "temps": [], "targets": [], "openings": []}
        pres = {}
        for eid, (kind, dom) in r["ents"].items():
            rows = hist.get(eid) or []
            if kind == "presence":
                pres[eid] = tl(rows, lambda s: s.state == "on")
            elif kind == "opening":
                room["openings"] += tl(rows, lambda s: s.state == "on")
            elif kind == "light":
                room["lights"][eid] = tl(rows, lambda s: s.state == "on")
                room["light_changes"] += _changes(rows, [t for t, _s in hand.get(eid, [])])
            elif kind == "heater":
                if dom == "climate":
                    room["heaters"][eid] = tl(rows, lambda s: (s.attributes.get("hvac_action") == "heating") if s.attributes.get("hvac_action") else s.state != "off")
                    room["temps"] += tl(rows, lambda s: _num(s.attributes.get("current_temperature")))
                    room["targets"] += tl(rows, lambda s: _num(s.attributes.get("temperature")))
                else:
                    room["heaters"][eid] = tl(rows, lambda s: s.state == "on")
                room["heater_changes"] += _changes(rows, [t for t, _s in hand.get(eid, [])])
        room["presence"] = _merge_any(pres)
        out.append(room)
    energy = {}
    for eid in energy_ids:
        vals = [v for v in (_num(s.state) for s in hist.get(eid) or []) if v is not None]
        if len(vals) >= 2 and vals[-1] > vals[0]:
            st = hass.states.get(eid)
            energy[(st.attributes.get("friendly_name") if st else None) or eid] = vals[-1] - vals[0]
    return out, energy, hand


# ---- the weekly run -------------------------------------------------------------------------------------------------------------------------
async def run(hass, now=None) -> dict:
    """Read the week, make facts, proposals and the report; store them. Applies nothing."""
    from . import kit_automations as ka
    end = time.time() if now is None else now
    start = end - WINDOW_S
    from . import sensor_watch as _sw536
    rooms, energy, hand = await _sw536.db_job(hass, gather, hass, start, end)   # step 536: the recorder's database executor
    facts = [room_facts(r, start, end) for r in rooms]
    try:
        autos = await hass.async_add_executor_job(ka.read_file, ka.path(hass))
    except Exception:  # noqa: BLE001
        autos = []
    data = await hass.async_add_executor_job(load, hass)   # step 571: the file is read off the event loop
    props = proposals(facts, autos, data["dismissed"])
    props += await _ideas(hass, hand, autos, data["dismissed"], end)   # step 513: new-automation ideas and information lines
    try:   # jh-quiet-533: a rule the household asked for less of is not proposed
        from . import quiet_learn as _jh_ql
        props = [p for p in props if not _jh_ql.muted("review_" + str(p.get("rule") or ""))]
    except Exception:  # noqa: BLE001
        pass
    props = await _phrase(hass, props)
    data["proposals"] = [p for p in data["proposals"] if p.get("status") == "applied"][-20:] + props
    data["report"] = report(end, facts, props, energy)
    data["last_run"] = end
    await hass.async_add_executor_job(save, hass, data)
    await _tell_admins(hass, len(props))
    hass.async_create_task(_advise(hass, props))   # step 718: a slow model holds up neither the answer nor the heads-up
    return {"proposals": len(props), "rooms": len(facts)}


async def _advise(hass, props) -> None:
    """Step 718: JARVIS's advice on the new proposals (in a file of its own), and a second short line with the counts when there is any."""
    from . import suggestion_advice as advice
    text = advice.counts_text(await advice.advise_review(hass, props)).lstrip(", ")
    if text:
        await _post_admins(hass, text + ". The reasons are in the Suggestions tab.")


PHRASER = None   # step 513: later a language model may phrase proposals: an async function (hass, proposals) -> {id: {"headline", "explanation"}}


def set_phraser(fn) -> None:
    """Hook for a language model: it may only change the words ("headline", "explanation") of a proposal, never its change."""
    global PHRASER
    PHRASER = fn


async def _phrase(hass, props):
    if PHRASER is None or not props:
        return props
    try:
        words = await PHRASER(hass, [dict(p) for p in props]) or {}
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: weekly review phraser failed: %s", type(exc).__name__)
        return props
    for p in props:
        w = words.get(p["id"])
        if isinstance(w, dict):
            for key in ("headline", "explanation"):
                if isinstance(w.get(key), str) and w[key].strip():
                    p[key] = w[key].strip()[:400]
    return props


async def _ideas(hass, hand, autos, dismissed, now) -> list:
    """Step 513: ideas for new automations (repeated hand actions) and information lines (new and unused devices)."""
    from . import automation_ideas as ideas
    try:
        house = await hass.async_add_executor_job(ideas.read_house, hass, now)
        hits = ideas.repeated(hand, _local)
        out = ideas.hand_proposals(hits, house["names"], autos, dismissed)
        out += ideas.info_proposals(house["new"], house["unused"], ideas.covered_rooms(autos, house["new"]), dismissed)
        return out
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: weekly review ideas failed: %s", type(exc).__name__)
        return []


async def _tell_admins(hass, n) -> None:
    await _post_admins(hass, "Your weekly review is ready: %d proposal%s. Open the Suggestions tab to approve or dismiss them. "
                             "Nothing is changed until you approve." % (n, "" if n == 1 else "s"))


async def _post_admins(hass, text) -> None:
    """A short line in the administrators' private chat with JARVIS (not the notification bell that every login reads)."""
    try:
        from .household_chat.const import DATA as CHAT
        hub = hass.data.get(CHAT)
        if hub is not None:
            await hub.post(text, "Weekly review", "admins")
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: weekly review heads-up not sent: %s", exc)


def due(settings, last_run, now=None) -> bool:
    """True when the weekly job should run: switched on, the chosen weekday from the chosen hour on, and not run in the last 6 days."""
    if not settings.get("enabled"):
        return False
    now = time.time() if now is None else now
    t = _local(now)
    return t.weekday() == settings.get("day", 6) and t.hour >= settings.get("hour", 8) and now - (last_run or 0) > 6 * 86400   # jh-review-663: from the chosen hour to the end of that day, so a missed hour or a failed run is tried again


def register(hass) -> None:
    """Administrator commands, the service and the hourly check. Safe to call twice."""
    if hass.data.get(DATA):
        return
    hass.data[DATA] = True
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.helpers.event import async_track_time_change
    from homeassistant.helpers.service import async_register_admin_service
    from . import suggestion_advice as advice   # step 718

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/weekly_review"})
    @websocket_api.async_response
    async def ws_review(hass_, connection, msg):
        d = await hass_.async_add_executor_job(load, hass_)
        shown = [p for p in d["proposals"] if p.get("status") in ("pending", "applied", "stale", "info")]
        connection.send_result(msg["id"], {
            "settings": {**d["settings"], "advice": await hass_.async_add_executor_job(advice.enabled, hass_)}, "report": d["report"],
            "last_run": d["last_run"], "advising": advice.busy(hass_),
            "proposals": await hass_.async_add_executor_job(advice.attach_review, hass_, shown)})

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/weekly_review_action", vol.Required("proposal_id"): str,
                                      vol.Required("action"): vol.In(["approve", "dismiss"])})
    @websocket_api.async_response
    async def ws_action(hass_, connection, msg):
        # "id" is the websocket message id; the proposal has its own key.
        if msg["action"] == "approve":
            connection.send_result(msg["id"], await approve(hass_, msg["proposal_id"]))
        else:
            connection.send_result(msg["id"], {"ok": await dismiss(hass_, msg["proposal_id"])})

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/weekly_review_settings", vol.Optional("enabled"): bool,
                                      vol.Optional("day"): int, vol.Optional("hour"): int, vol.Optional("run_now"): bool,
                                      vol.Optional("advice"): bool})
    @websocket_api.async_response
    async def ws_settings(hass_, connection, msg):
        d = await hass_.async_add_executor_job(load, hass_)
        try:
            d["settings"] = clean_settings({**d["settings"], **{k: msg[k] for k in ("enabled", "day", "hour") if k in msg}})
        except ValueError as exc:
            connection.send_error(msg["id"], "invalid_settings", str(exc))
            return
        await hass_.async_add_executor_job(save, hass_, d)
        if "advice" in msg:
            await hass_.async_add_executor_job(advice.set_enabled, hass_, msg["advice"])
            if msg["advice"]:
                hass_.async_create_task(advice.catch_up(hass_))
        res = await run(hass_) if msg.get("run_now") else {}
        connection.send_result(msg["id"], {"settings": d["settings"], **res})

    for cmd in (ws_review, ws_action, ws_settings):
        websocket_api.async_register_command(hass, cmd)

    async def run_service(call) -> None:
        await run(hass)

    async_register_admin_service(hass, "jarvis", "weekly_review_run", run_service, vol.Schema({}))

    async def tick(_now=None):
        try:
            if not hass.config_entries.async_loaded_entries("jarvis"):
                return   # JARVIS is switched off or removed
        except AttributeError:
            pass
        try:
            d = await hass.async_add_executor_job(load, hass)
            if due(d["settings"], d["last_run"]):
                await run(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: weekly review failed: %s", type(exc).__name__)
        await advice.catch_up(hass)   # step 718: routines learned since the last hour; nothing to do when all have their advice

    async_track_time_change(hass, tick, minute=10, second=0)
    advice.start(hass)   # step 718: proposals that were open before the start
