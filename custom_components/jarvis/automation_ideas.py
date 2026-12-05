"""Clean Jarvis step 513: JARVIS proposes new automations from what it sees (rule based, no model; extends the weekly review of step 511).

Three kinds of idea, all shown in the Weekly review card of the Suggestions tab for administrators (off by default, with the weekly
review; nothing is applied until an administrator presses Approve):

  repeated hand actions   the same device switched BY HAND (a login made the change, no automation or script behind it) at a similar
                          time of day on 4 or more of the last 7 days: the proposal is a new automation at that time, switching it the
                          same way (only while someone is home), with the days and times as evidence. Approve writes it the way Home
                          Assistant's automation editor does (automations.yaml + reload), after a dated backup of the file.
  new devices             a light, switch, climate or a motion / occupancy / presence / door / window sensor added in the last 14 days
                          that no automation or script uses: an information line ("not used yet", or which kit automation already
                          covers its room). Nothing to approve.
  unused sensors          sensors that are available but no automation or script uses: one information line. Nothing to approve.

Privacy: nobody's phone or position is ever evidence: person, device_tracker and the mobile app's entities are left out of every
list, and who made a change is never stored (only that a login did). Everything is read from Home Assistant's registries and its
recorder, so new devices, rooms and users are followed by themselves; nothing here names a home, a room, a person or a device.

Later a language model may phrase the proposals: weekly_review.set_phraser() takes a function that may only change a proposal's
"headline" and "explanation" text, never the change itself.
"""
from __future__ import annotations

import logging
import re

_LOGGER = logging.getLogger(__name__)

MIN_DAYS = 4            # hand actions on this many different days of the last 7 ...
WINDOW_MIN = 45         # ... within this many minutes of each other
NEW_DAYS = 14
MAX_IDEAS = 3           # new-automation proposals per week
MAX_NAMES = 8           # names listed in an information line
HAND_STATES = {"on": "turn_on", "off": "turn_off", "open": "open", "closed": "close"}
SERVICES = {   # domain -> {state: service}
    "light": {"on": "turn_on", "off": "turn_off"}, "switch": {"on": "turn_on", "off": "turn_off"},
    "fan": {"on": "turn_on", "off": "turn_off"}, "input_boolean": {"on": "turn_on", "off": "turn_off"},
    "cover": {"open": "open_cover", "closed": "close_cover"},
}
PRIVATE_DOMAINS = frozenset(("person", "device_tracker", "zone"))
PRIVATE_PLATFORMS = frozenset(("mobile_app", "person"))
USEFUL_BINARY = frozenset(("occupancy", "motion", "presence", "door", "window", "opening", "garage_door"))


def private_entity(entity_id, platform=None) -> bool:
    """Phones and positions are nobody's evidence."""
    return entity_id.split(".", 1)[0] in PRIVATE_DOMAINS or platform in PRIVATE_PLATFORMS


def _slug(text) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:60]


# ---- (a) repeated hand actions (pure) ------------------------------------------------------------------------------------------------------
def repeated(hand, local, min_days=MIN_DAYS, window=WINDOW_MIN) -> list:
    """hand: {entity_id: [(ts, state)]} (changes a login made). local(ts) -> a local datetime. Returns, strongest first,
    [{"entity_id", "state", "days", "minute" (of the day, the median), "times": ["HH:MM", one per day]}]."""
    out = []
    for eid, rows in (hand or {}).items():
        dom = eid.split(".", 1)[0]
        if private_entity(eid) or dom not in SERVICES:
            continue
        by_state = {}
        for ts, state in rows:
            if state in SERVICES[dom]:
                t = local(ts)
                by_state.setdefault(state, []).append((t.toordinal(), t.hour * 60 + t.minute))
        for state, ev in by_state.items():
            best = None
            for _d, m in ev:
                grp = [e for e in ev if abs(e[1] - m) <= window]
                days = {e[0] for e in grp}
                if len(days) >= min_days and (best is None or len(days) > len(best[0])):
                    best = (days, grp)
            if best:
                mins = sorted(m for _d, m in best[1])
                first = {}
                for d, m in sorted(best[1]):
                    first.setdefault(d, m)
                out.append({"entity_id": eid, "state": state, "days": len(best[0]), "minute": mins[len(mins) // 2],
                            "times": ["%02d:%02d" % (m // 60, m % 60) for _d, m in sorted(first.items())]})
    return sorted(out, key=lambda r: (-r["days"], r["entity_id"], r["state"]))


def idea_config(hit, name) -> dict:
    """The automation, as Home Assistant's automation editor stores it. Switches only the one device, only while someone is home."""
    eid, state = hit["entity_id"], hit["state"]
    dom = eid.split(".", 1)[0]
    at = "%02d:%02d:00" % (hit["minute"] // 60, hit["minute"] % 60)
    word = {"on": "on", "off": "off", "open": "open", "closed": "close"}[state]
    return {
        "id": "jarvis_idea_" + _slug("%s_%s_%s" % (eid, state, at)),
        "alias": "JARVIS idea: %s %s at %s" % (name, word, at[:5]),
        "description": ("Proposed by JARVIS and approved by an administrator. You switched this by hand on %d of the last 7 days around "
                        "%s (%s). Edit or delete it like any automation." % (hit["days"], at[:5], ", ".join(hit["times"]))),
        "mode": "single",
        "triggers": [{"trigger": "time", "at": at}],
        "conditions": [{"condition": "numeric_state", "entity_id": "zone.home", "above": 0}],
        "actions": [{"action": "%s.%s" % (dom, SERVICES[dom][state]), "target": {"entity_id": eid}}],
    }


def hand_proposals(hits, names, autos, dismissed=(), limit=MAX_IDEAS) -> list:
    have = {str(a.get("id")) for a in autos or [] if isinstance(a, dict)}
    skip = set(dismissed or ())
    out = []
    for hit in hits:
        cfg = idea_config(hit, names.get(hit["entity_id"]) or hit["entity_id"])
        pid = "idea|hand|" + cfg["id"]
        if cfg["id"] in have or pid in skip:
            continue
        out.append({"id": pid, "rule": "hand_actions", "room": "", "kind": "new_automation",
                    "headline": "You switch %s %s by hand around %s. Make it an automation?" % (
                        names.get(hit["entity_id"]) or hit["entity_id"], {"on": "on", "off": "off", "open": "open", "closed": "closed"}[hit["state"]],
                        cfg["triggers"][0]["at"][:5]),
                    "evidence": ["by hand on %d of the last 7 days: %s" % (hit["days"], ", ".join(hit["times"]))],
                    "summary": "New automation: " + cfg["alias"], "change": {"type": "new_automation", "automation_id": cfg["id"], "config": cfg},
                    "score": hit["days"] * 10, "status": "pending"})
        if len(out) >= limit:
            break
    return out


# ---- (b) new devices, (c) unused sensors (pure over what gather() read) ---------------------------------------------------------------
def info_proposals(new, unused, covered, dismissed=()) -> list:
    """new: [{"entity_id", "name", "area"}] added lately and used by no automation; unused: [name] of available sensors no automation
    uses; covered: {area: "what already covers a room"} (kit automations by room). Information only (no change)."""
    skip = set(dismissed or ())
    out = []
    if new:
        lines = ["%s%s" % (n["name"], (" (%s: %s)" % (n["area"], covered[n["area"]])) if n.get("area") in (covered or {}) else
                           " (not used by any automation yet)") for n in new[:MAX_NAMES]]
        pid = "idea|new|" + _slug(",".join(sorted(n["entity_id"] for n in new)))
        if pid not in skip:
            out.append({"id": pid, "rule": "new_devices", "room": "", "kind": "info", "headline": "%d new device%s of the last %d days %s used by no automation yet."
                        % (len(new), "" if len(new) == 1 else "s", NEW_DAYS, "is" if len(new) == 1 else "are"),
                        "evidence": lines + (["and %d more" % (len(new) - MAX_NAMES)] if len(new) > MAX_NAMES else []),
                        "summary": "Information only", "change": None, "score": 1, "status": "info"})
    if unused:
        pid = "idea|unused|" + str(len(unused) // 5)
        if pid not in skip:
            out.append({"id": pid, "rule": "unused_sensors", "room": "", "kind": "info",
                        "headline": "%d available sensor%s used by no automation." % (len(unused), " is" if len(unused) == 1 else "s are"),
                        "evidence": unused[:MAX_NAMES] + (["and %d more" % (len(unused) - MAX_NAMES)] if len(unused) > MAX_NAMES else []),
                        "summary": "Information only", "change": None, "score": 0, "status": "info"})
    return out


# ---- reading the house (Home Assistant; best effort, never raises) --------------------------------------------------------------------
def fetch_hand(hass, entity_ids, start, end) -> dict:
    """{entity_id: [(ts, state)]}: the changes a login made (the state's context carries a user, no parent automation or script),
    read from the recorder's own tables. Runs in the executor. {} when the recorder cannot be read."""
    try:
        from sqlalchemy import select
        from homeassistant.components.recorder.db_schema import States, StatesMeta
        from homeassistant.components.recorder.util import session_scope
        wanted = [e for e in entity_ids if not private_entity(e)]
        out = {}
        with session_scope(hass=hass, read_only=True) as session:
            q = (select(StatesMeta.entity_id, States.state, States.last_updated_ts)
                 .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
                 .where(StatesMeta.entity_id.in_(wanted), States.last_updated_ts >= start, States.last_updated_ts <= end,
                        States.context_user_id_bin.is_not(None), States.context_parent_id_bin.is_(None)))
            for eid, state, ts in session.execute(q):
                out.setdefault(eid, []).append((ts, state))
        return out
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: hand changes not readable: %s", type(exc).__name__)
        return {}


def read_house(hass, now) -> dict:
    """What the ideas need from Home Assistant: {"names": {eid: name}, "new": [...], "unused": [...], "covered": {area: text}}. Runs in
    the executor."""
    from datetime import timedelta
    from homeassistant.components.automation import automations_with_entity
    from homeassistant.components.script import scripts_with_entity
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    ereg, dreg, areg = er.async_get(hass), dr.async_get(hass), ar.async_get(hass)
    names, new, unused = {}, [], []
    from homeassistant.util import dt as dt_util
    since = dt_util.utc_from_timestamp(now) - timedelta(days=NEW_DAYS)
    for ent in ereg.entities.values():
        st = hass.states.get(ent.entity_id)
        if ent.disabled_by or st is None or private_entity(ent.entity_id, ent.platform) or ent.platform == "jarvis":
            continue
        name = st.attributes.get("friendly_name") or ent.entity_id
        names[ent.entity_id] = name
        dom, dc = ent.domain, st.attributes.get("device_class")
        useful = dom in ("light", "switch", "climate") or (dom == "binary_sensor" and dc in USEFUL_BINARY)
        sensor = dom in ("sensor", "binary_sensor") and ent.entity_category is None and st.state not in ("unavailable", "unknown")
        if not (useful or sensor):
            continue
        used = bool(automations_with_entity(hass, ent.entity_id) or scripts_with_entity(hass, ent.entity_id))
        if used:
            continue
        dev = dreg.async_get(ent.device_id) if ent.device_id else None
        aid = ent.area_id or (dev.area_id if dev else None)
        area = areg.async_get_area(aid) if aid else None
        created = getattr(ent, "created_at", None)
        if useful and created is not None and created >= since:
            new.append({"entity_id": ent.entity_id, "name": name, "area": area.name if area else "", "area_id": aid or ""})
        elif sensor and (dom == "sensor" or dc in USEFUL_BINARY):
            unused.append(name)
    return {"names": names, "new": sorted(new, key=lambda n: n["entity_id"]), "unused": sorted(set(unused)), "covered": {}}


def covered_rooms(autos, rooms) -> dict:
    """{room name: text} for rooms whose area has a kit presence-lights automation (trigger variable area + off_minutes)."""
    have = {a["trigger_variables"].get("area") for a in autos or []
            if isinstance(a, dict) and isinstance(a.get("trigger_variables"), dict) and "off_minutes" in a["trigger_variables"]}
    return {n["area"]: "the room has presence lights, which find it by themselves" for n in rooms
            if n.get("area_id") in have and n.get("area")}
