"""Clean Jarvis step 618: "Housekeeping round" (JARVIS option jh_opt_housekeeping, off by default; admin only).

Housekeeper (the optional third-party integration ha_housekeeper) lists what in Home Assistant looks wrong. Many of its findings are
harmless: a battery level only changes when it drops, a phone's rarely-changing sensor. With this switch on, JARVIS goes through
Housekeeper's open findings once a day, marks the clearly harmless ones "Fine as is" with two FIXED rules, and tells a person only
about the real problems (for example a tablet whose app stopped: every entity of the device silent).

  Rule "battery"  a battery-level entity (device class battery, also a Battery Notes copy) flagged "stops reporting" while the level is
                  not low (20 % or more, or a battery binary sensor that is off) and the same device has another entity updated in the
                  last 24 hours: "Battery level only changes when it drops; device reports normally."
  Rule "rare"     any other "stops reporting" entity whose device has another entity updated in the last 6 hours and whose own value is
                  there (not unavailable): "Device reports normally; this sensor only changes rarely."
  Never marked    a device where EVERY entity is silent, an entity without a device, an unavailable entity, a low battery, a broken
                  reference, any other kind of finding. These are listed on the Maintenance page (the Doctor), grouped per device
                  with a count, e.g. "Tablet: 26 of its entities have been silent since 2026-12-14".

How it talks to Housekeeper: only through Housekeeper's own "AI access" actions (ha_housekeeper.status / findings / finding_decide;
the reason is always sent). Two switches on Housekeeper's Settings page, which only a person can turn on (JARVIS never touches them):
"AI access" and "Change the list". Either off, Housekeeper missing, or another AI-access version: nothing is done and the status line
under the switch says which switch a person must turn on (Housekeeper > Settings > AI access). Housekeeper's own limit (changes per
5 minutes) is respected: at most 40 marks per round, more follow in 6 minutes; a "rate limited" answer stops the round. Every mark is
in Housekeeper's own log and can be taken back there; JARVIS keeps its own list (entity, rule, when) under the switch.

Why code and not an automation: the rules compare an entity with the other entities of its device (age of their last update, battery
level) and Housekeeper's findings come back as an action response, which a Home Assistant automation cannot loop over. Everything it
changes is Housekeeper's own list; the switch, the status line and both lists are in JARVIS settings; nothing names a home, device or
room. Fix findings (plans) is never used.
"""
from __future__ import annotations

import asyncio
import logging
import time

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_housekeeping"
HK = "ha_housekeeper"
STORE_KEY = "jarvis.housekeeping_round"
RUN_AT = (6, 10, 0)           # the daily round (a PC that was off at that time catches up shortly after the start)
START_S = 300
MIN_GAP_S = 20 * 3600         # a normal round is skipped when one ran less than this long ago
BATCH = 40                    # marks per round; Housekeeper's lowest limit choice is 50 changes in 5 minutes
FOLLOW_S = 6 * 60             # the rest follows after Housekeeper's 5-minute window
MAX_FOLLOW = 20
PAGE = 50                     # Housekeeper's largest page
MAX_PAGES = 20
LOW_BATTERY = 20
FRESH_BATTERY_S = 24 * 3600
FRESH_DEVICE_S = 6 * 3600
KEEP_MARKED = 100
KIND = "keep"                 # Housekeeper's "Fine as is"
REASONS = {"battery": "Battery level only changes when it drops; device reports normally.",
           "rare": "Device reports normally; this sensor only changes rarely."}
DEAD = ("unavailable", "unknown", "", None)
_STATE = "jh_housekeeping_round"

NOTES = {
    "not_installed": "Housekeeper is not installed here, so there is nothing to sort.",
    "disabled": "Waiting for a person: switch on \"AI access\" in Housekeeper > Settings > AI access.",
    "write_disabled": "Waiting for a person: switch on \"Change the list\" in Housekeeper > Settings > AI access.",
    "schema": "Housekeeper's AI access is a version JARVIS does not know: nothing was changed.",
    "not_loaded": "Housekeeper is installed but not running yet: tried again at the next round.",
}


class HkError(Exception):
    """A Housekeeper action that did not go through; key is Housekeeper's own reason (disabled, write_disabled, rate_limited, ...)."""

    def __init__(self, key):
        super().__init__(key)
        self.key = key


# ---- pure rules (tested without Home Assistant) -------------------------------------------------
def _level_ok(info):
    """True when the battery level is not low, False when it is, None when it cannot be told."""
    st = info.get("state")
    if info.get("domain") == "binary_sensor":
        return True if st == "off" else (False if st == "on" else None)
    try:
        return float(st) >= LOW_BATTERY
    except (TypeError, ValueError):
        return None


def classify(info) -> str | None:
    """"battery", "rare" or None (a person looks at it). info: {device_id, state, domain, device_class, siblings: [{age, live}]}."""
    if not info or not info.get("device_id") or info.get("state") in DEAD:
        return None
    live = [s["age"] for s in info.get("siblings") or [] if s.get("live")]
    if info.get("device_class") == "battery":
        if _level_ok(info) is not True:
            return None            # a low battery (or one we cannot read) is never called fine
        return "battery" if any(a <= FRESH_BATTERY_S for a in live) else None
    return "rare" if any(a <= FRESH_DEVICE_S for a in live) else None


def plan(findings, infos):
    """findings: Housekeeper's open findings [{key, rule, object_id, type, name, since}]; infos: {entity id: info (see classify) plus
    device, ts}. Returns (marks [(finding, rule)], rest [finding]); only "stops reporting" findings of entities can be marked."""
    marks, rest = [], []
    for f in findings:
        rule = classify(infos.get(f.get("object_id"))) if f.get("rule") == "entity.stale" and f.get("type") in (None, "entity") else None
        (marks if rule else rest).append((f, rule) if rule else f)
    return marks, rest


def problems(rest, infos):
    """The findings nobody marked, grouped per device and kind: [{device, kind, n, since}] (since = the latest update among the
    entities of the group, i.e. when a device whose entities are all silent went quiet)."""
    groups = {}
    for f in rest:
        info = infos.get(f.get("object_id")) or {}
        kind = {"entity.stale": "silent", "entity.state_unavailable": "unavailable", "entity.state_unknown": "unavailable"}.get(f.get("rule"), "other")
        if info.get("device_id"):
            gid, name = info["device_id"], info.get("device") or f.get("name") or f.get("object_id")
        else:
            gid, name = f.get("object_id") or f.get("key"), f.get("name") or f.get("object_id") or "?"
        g = groups.setdefault((gid, kind), {"device": str(name), "kind": kind, "n": 0, "since": None})
        g["n"] += 1
        ts = info.get("ts")
        if ts and (g["since"] is None or ts > g["since"]):
            g["since"] = int(ts)
    return sorted(groups.values(), key=lambda g: (g["kind"] != "silent", -g["n"], g["device"].casefold()))


# ---- Home Assistant side --------------------------------------------------------------------------
def _state(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def enabled(hass) -> bool:
    try:
        from .optional_pages import _opt
        return _opt(hass, KEY, False) is True
    except Exception:  # noqa: BLE001
        return False


def panel_config(hass) -> dict:
    return {"jh_housekeeping_status": dict(_state(hass).get("status") or {})}


def current_problems(hass) -> list:
    """What the Maintenance page (the Doctor) lists: nothing while the switch is off."""
    if not enabled(hass):
        return []
    return list((_state(hass).get("status") or {}).get("problems") or [])


def _store(hass):
    st = _state(hass)
    if st.get("store") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
    return st["store"]


async def _call(hass, name, data=None):
    """One Housekeeper action with its response. Raises HkError(key): "not_installed", or Housekeeper's own reason."""
    try:
        res = await hass.services.async_call(HK, name, dict(data or {}), blocking=True, return_response=True)
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "ServiceNotFound":
            raise HkError("not_installed") from None
        raise HkError(str(getattr(exc, "translation_key", None) or type(exc).__name__)) from None
    return res if isinstance(res, dict) else {}


def _snapshot(hass, object_ids, now):
    """{entity id: info} from the registries and states of Home Assistant (see classify / problems)."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    ent_reg, dev_reg = er.async_get(hass), dr.async_get(hass)
    by_dev = {}
    for e in ent_reg.entities.values():
        if e.device_id and not e.disabled_by:
            by_dev.setdefault(e.device_id, []).append(e.entity_id)

    def seen(st):
        stamps = [getattr(st, a, None) for a in ("last_updated", "last_reported")]
        return max((s.timestamp() for s in stamps if s is not None), default=None)

    out = {}
    for oid in object_ids:
        reg, st = ent_reg.async_get(oid), hass.states.get(oid)
        if reg is None or st is None or not reg.device_id:
            out[oid] = {"device_id": None, "state": getattr(st, "state", None)}
            continue
        dev = dev_reg.async_get(reg.device_id)
        sibs = []
        for sid in by_dev.get(reg.device_id, []):
            ss = hass.states.get(sid) if sid != oid else None
            if ss is not None and seen(ss) is not None:
                sibs.append({"age": now - seen(ss), "live": ss.state not in DEAD})
        out[oid] = {"device_id": reg.device_id, "device": (getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or reg.device_id),
                    "state": st.state, "domain": oid.split(".")[0], "ts": seen(st),
                    "device_class": st.attributes.get("device_class") or reg.device_class or reg.original_device_class,
                    "siblings": sibs}
    return out


async def _open_findings(hass) -> list:
    rows, cursor = [], None
    for _ in range(MAX_PAGES):
        res = await _call(hass, "findings", {"limit": PAGE, **({"cursor": cursor} if cursor else {})})
        rows += [r for r in res.get("findings") or [] if isinstance(r, dict) and r.get("key")]
        cursor = res.get("next_cursor")
        if not cursor:
            break
    return rows


async def async_run(hass, force: bool = False, _follow: int = 0) -> dict:
    """One round. Does nothing while the switch is off; a normal round is skipped when one ran in the last 20 hours."""
    st = _state(hass)
    if not enabled(hass):
        st["status"] = {"state": "off", "marked": [], "problems": []}
        return st["status"]
    if st.get("lock") is None:
        st["lock"] = asyncio.Lock()
    async with st["lock"]:
        if not force and time.time() - st.get("ran", 0) < MIN_GAP_S:
            return st.get("status") or {}
        store = _store(hass)
        mem = (await store.async_load()) or {}
        marked = list(mem.get("marked") or [])
        status = {"state": "on", "ran_at": int(time.time()), "note": "", "marked": marked[-KEEP_MARKED:], "problems": list(mem.get("problems") or []),
                  "waiting": 0}
        waiting = 0
        try:
            info = await _call(hass, "status")
            if info.get("schema") != 1:
                raise HkError("schema")
            if not info.get("can_write"):
                raise HkError("write_disabled")
            findings = await _open_findings(hass)
            now = time.time()
            infos = _snapshot(hass, [f["object_id"] for f in findings if f.get("object_id")], now)
            marks, rest = plan(findings, infos)
            done = 0
            for f, rule in marks:
                if done >= BATCH:
                    waiting += 1
                    continue
                try:
                    await _call(hass, "finding_decide", {"key": f["key"], "action": "decide", "kind": KIND, "reason": REASONS[rule]})
                except HkError as err:
                    if err.key in ("rate_limited", "write_disabled", "disabled"):
                        if err.key != "rate_limited":
                            raise
                        done = BATCH
                        waiting += 1
                        continue
                    rest.append(f)     # Housekeeper refused this one (for example a critical object): a person looks at it
                    continue
                done += 1
                marked.append({"entity": f["object_id"], "name": f.get("name") or f["object_id"], "rule": rule, "at": int(now)})
            status["problems"] = problems(rest, infos)
            status["waiting"] = waiting
            st["ran"] = time.time()
        except HkError as err:
            status["note"] = NOTES.get(err.key) or "Housekeeper did not answer (%s): nothing was changed." % err.key
            status["problems"] = []
        except Exception as exc:  # noqa: BLE001 - never break JARVIS
            _LOGGER.warning("JARVIS Housekeeping round: not run: %s", type(exc).__name__)
            status["note"] = "the round failed (%s): nothing more was changed" % type(exc).__name__
            status["problems"] = []
        marked = marked[-KEEP_MARKED:]
        status["marked"] = marked
        st["status"] = status
        try:
            await store.async_save({"marked": marked, "problems": status["problems"], "ran": st.get("ran", 0)})
        except Exception:  # noqa: BLE001
            pass
        if waiting and _follow < MAX_FOLLOW:
            from homeassistant.helpers.event import async_call_later

            async def _again(_n):   # a coroutine function runs on the loop (a plain lambda would run in a worker thread)
                await async_run(hass, force=True, _follow=_follow + 1)
            async_call_later(hass, FOLLOW_S, _again)
        return status


async def async_switch(hass, on: bool) -> None:
    """The panel's switch: on runs a round at once; off only stops (what was marked stays in Housekeeper's own list and log)."""
    if on:
        hass.async_create_task(async_run(hass, force=True))
    else:
        _state(hass)["status"] = {"state": "off", "marked": [], "problems": []}


async def async_setup(hass, entry) -> None:
    """The daily round, and a catch-up shortly after the start (each does nothing while the switch is off)."""
    from homeassistant.helpers.event import async_call_later, async_track_time_change
    try:   # the list and the problems stay visible after a restart
        mem = (await _store(hass).async_load()) or {}
        if mem.get("marked") or mem.get("problems"):
            _state(hass)["status"] = {"state": "on" if enabled(hass) else "off", "marked": list(mem.get("marked") or [])[-KEEP_MARKED:],
                                      "problems": list(mem.get("problems") or []), "note": "", "waiting": 0}
            _state(hass)["ran"] = float(mem.get("ran") or 0)
    except Exception:  # noqa: BLE001
        pass

    async def run(_now=None):
        try:
            await async_run(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS Housekeeping round: not run: %s", type(exc).__name__)

    h, m, s = RUN_AT
    entry.async_on_unload(async_track_time_change(hass, run, hour=h, minute=m, second=s))
    entry.async_on_unload(async_call_later(hass, START_S, run))
