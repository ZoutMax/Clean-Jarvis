"""Clean Jarvis step 191: JARVIS speaks in the rooms where someone is.

Before, a proactive announcement went to one fixed broadcast group (or the announcement speakers picked in Settings), the same
for every urgency, and voice satellites were never a way out. Now (Settings > Speaking, "Speak in": occupied rooms, default):

  * every OCCUPIED room gets the message on its own speaker: a media player in that room (never a TV or the movie player,
    never one that is unavailable; a speaker that reports "off" is tried last), or, when the room has none, the room's voice
    satellite through assist_satellite.announce (a satellite that is unavailable or muted is skipped: Home Assistant blocks
    an announce on a muted satellite, and a raw one hangs for a minute);
  * night rule by urgency: a room in night mode (an input_boolean / switch with the "Night mode" label, or whose id ends in
    night_mode, that is on; and the bedroom areas while JARVIS thinks the house sleeps or in quiet hours) only hears CRITICAL
    announcements; critical ones are spoken there even without presence (someone sleeps there);
  * nobody home: nothing is spoken (critical still is, in the rooms above), the phone push takes over;
  * a personal message (for one person) is never spoken on a room speaker;
  * no occupied room with a speaker: the broadcast group / announcement speakers from Settings, as before.
Optional "Listen only where someone is" (off by default): satellites in empty rooms are muted through their own Mute switch and
unmuted when presence comes back (3 minutes hang time, step 509; setting jh_listen_hold_seconds); nobody home = all muted; a Mute switched by a person is left alone for
30 minutes. Step 430: a room whose presence sensors are all offline keeps its Mute as it is, and nothing is switched in the first
minute after a start. Everything is read live from Home Assistant's registries; nothing names a room, speaker or person.
"""
from __future__ import annotations

import logging
import re
import time

_LOGGER = logging.getLogger(__name__)

OPT_ROOMS = "jh_speak_rooms"
ROOM_CHOICES = ("occupied", "fixed")
DEFAULT_ROOMS = "occupied"
OPT_NIGHT_LABEL = "jh_night_mode_label"
DEFAULT_NIGHT_LABEL = "Night mode"
OPT_LISTEN = "jh_listen_occupied"
MUTED_STORE = "jarvis.listen_muted"
UNUSABLE = ("unavailable", "unknown")
PERSONAL_CONTEXTS = frozenset(("personal", "message", "private"))
HANG_S = 180   # step 509: presence sensors drop for 1-8 minutes while someone sits still; 120 s muted the room too early
OPT_HOLD = "jh_listen_hold_seconds"   # optional runtime setting (30-900); default HANG_S
START_GRACE_S = 60   # step 430: no switching in the first minute after the rule started
MANUAL_HOLD_S = 1800
DATA = "jh_speaker_routing"


def _opt(hass, key, default=None):
    try:
        from . import jarvis_config
        from .directive_helper import get_entry
        value = jarvis_config.runtime_get(hass, get_entry(hass), key, default)
    except Exception:  # noqa: BLE001
        return default
    return default if value is None else value


def hold_seconds(hass) -> int:
    """Step 509: how long a room keeps listening after its presence went away (setting jh_listen_hold_seconds, 30-900, default 180)."""
    try:
        return max(30, min(900, int(float(_opt(hass, OPT_HOLD, HANG_S)))))
    except (TypeError, ValueError):
        return HANG_S


def clean_rooms(value) -> str:
    if value in ROOM_CHOICES:
        return value
    raise ValueError("Speak in must be one of: " + ", ".join(ROOM_CHOICES))


def rooms_mode(hass) -> str:
    value = _opt(hass, OPT_ROOMS, DEFAULT_ROOMS)
    return value if value in ROOM_CHOICES else DEFAULT_ROOMS


def listen_occupied(hass) -> bool:
    value = _opt(hass, OPT_LISTEN, False)
    return value is True or (isinstance(value, str) and value.lower() in ("true", "on", "1"))


def _norm(text) -> str:
    return re.sub(r"[\s_\-]+", "_", str(text or "").strip().casefold()).strip("_")


def _registry_entry(hass, entity_id):
    try:
        from homeassistant.helpers import entity_registry as er
        return er.async_get(hass).async_get(entity_id)
    except Exception:  # noqa: BLE001
        return None


def _device_entities(hass, device_id) -> list:
    if not device_id:
        return []
    try:
        from homeassistant.helpers import entity_registry as er
        ents = er.async_get(hass).entities
        return [e.entity_id for e in list(ents.values()) if getattr(e, "device_id", None) == device_id]
    except Exception:  # noqa: BLE001
        return []


# -- satellites ------------------------------------------------------------------------------------

def mute_switch(hass, satellite) -> str | None:
    """The satellite's own Mute switch (a switch on the same device whose id ends in _mute), or None."""
    entry = _registry_entry(hass, satellite)
    for eid in _device_entities(hass, getattr(entry, "device_id", None)):
        if eid.startswith("switch.") and (eid.endswith("_mute") or eid.endswith("_mute_microphone")):
            return eid
    return None


def satellite_muted(hass, satellite) -> bool:
    sw = mute_switch(hass, satellite)
    st = hass.states.get(sw) if sw else None
    return st is not None and str(st.state).lower() == "on"


def satellite_usable(hass, satellite) -> bool:
    st = hass.states.get(satellite)
    return st is not None and str(st.state).lower() not in UNUSABLE and not satellite_muted(hass, satellite)


def usable_satellites(hass, area) -> list:
    from . import audio_routing
    return [s for s in audio_routing.satellites_in_area(hass, area) if satellite_usable(hass, s)]


def usable_speakers(hass, area) -> list:
    """The room's speakers that can play now: never a TV/movie player (audio_routing), never unavailable; "off" ones last."""
    from . import audio_routing
    out = []
    for e in audio_routing.speakers_in_area(hass, area):
        st = hass.states.get(e)
        if st is None or str(st.state).lower() in UNUSABLE:
            continue
        out.append(e)
    return sorted(out, key=lambda e: str(hass.states.get(e).state).lower() == "off")


def room_target(hass, area) -> str | None:
    """One way to speak in this room: its speaker, else its voice satellite, else None."""
    speakers = usable_speakers(hass, area)
    if speakers:
        return speakers[0]
    sats = usable_satellites(hass, area)
    return sats[0] if sats else None


# -- night mode ------------------------------------------------------------------------------------

def night_label_ids(hass) -> set:
    name = _opt(hass, OPT_NIGHT_LABEL, DEFAULT_NIGHT_LABEL)
    want = _norm(name if isinstance(name, str) and name.strip() else DEFAULT_NIGHT_LABEL)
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


def night_mode_entities(hass) -> list:
    """Night-mode switches that are ON: input_boolean / switch entities carrying the Night mode label, or whose id ends in
    night_mode."""
    ids = night_label_ids(hass)
    out = []
    for domain in ("input_boolean", "switch"):
        for st in hass.states.async_all(domain):
            if str(st.state).lower() != "on":
                continue
            entry = _registry_entry(hass, st.entity_id)
            labelled = bool(set(getattr(entry, "labels", None) or ()) & ids) if entry is not None else False
            if labelled or st.entity_id.split(".", 1)[1].endswith("night_mode"):
                out.append(st.entity_id)
    return out


def night_mode_areas(hass) -> list:
    from . import audio_routing
    out = []
    for e in night_mode_entities(hass):
        a = audio_routing.entity_area(hass, e)
        if a and a not in out:
            out.append(a)
    return out


def _bedrooms(hass) -> list:
    value = _opt(hass, "bedroom_areas", []) or []
    return [a for a in value if isinstance(a, str)] if isinstance(value, (list, tuple)) else []


def night_rooms(hass, sleeping=False) -> list:
    """Rooms that only hear critical announcements now: rooms in night mode, and the bedrooms while the house sleeps or in
    quiet hours."""
    out = night_mode_areas(hass)
    quiet = False
    try:
        from . import sleep_detection
        quiet = sleep_detection._in_quiet_hours(str(_opt(hass, "observer_quiet_start", "22:00") or "22:00"),
                                                str(_opt(hass, "observer_quiet_end", "07:00") or "07:00"))
    except Exception:  # noqa: BLE001
        quiet = False
    if sleeping or quiet:
        out += [a for a in _bedrooms(hass) if a not in out]
    return out


# -- routing ---------------------------------------------------------------------------------------

def targets_for(hass, areas) -> list:
    out = []
    for a in areas:
        t = room_target(hass, a)
        if t and t not in out:
            out.append(t)
    return out


def room_route(hass, *, urgency, is_sleeping=False, fallback=None):
    """(targets, mode) like audio_routing.observer_speak_target, or None when "Speak in" is the fixed broadcast group."""
    if rooms_mode(hass) != "occupied":
        return None
    from . import audio_routing
    fallback = fallback or (lambda: [])
    occupied = list(audio_routing.currently_occupied_areas(hass))
    night = night_rooms(hass, is_sleeping)
    if urgency == "critical":
        areas = occupied + [a for a in night if a not in occupied]
        targets = targets_for(hass, areas) or list(fallback() or [])
        return (targets, "broadcast") if targets else ([], "notify_only")
    if not audio_routing.anyone_home(hass):
        return ([], "suppressed") if urgency == "low" else ([], "notify_only")
    if is_sleeping:
        return ([], "notify_only") if urgency == "high" else ([], "suppressed")
    awake = [a for a in occupied if a not in night]
    targets = targets_for(hass, awake)
    if targets:
        return (targets, "local" if len(targets) == 1 else "broadcast")
    if urgency == "low":
        return ([], "suppressed")
    if occupied and not awake:   # only night rooms have someone in them: no speech below critical
        return ([], "notify_only") if urgency == "high" else ([], "suppressed")
    targets = list(fallback() or [])
    return (targets, "broadcast") if targets else ([], "notify_only")


def is_personal(context=None, person=None) -> bool:
    """A message for one person is never spoken on a room speaker."""
    return bool(person) or str(context or "").lower() in PERSONAL_CONTEXTS


def split_targets(targets) -> tuple:
    """(media players, voice satellites)."""
    sats = [t for t in (targets or []) if str(t).startswith("assist_satellite.")]
    return [t for t in (targets or []) if t not in sats], sats


async def announce_satellites(hass, satellites, text=None, media_id=None) -> int:
    """assist_satellite.announce on every usable satellite (unavailable or muted ones are skipped). Returns how many took it."""
    done = 0
    for sat in satellites or []:
        if not satellite_usable(hass, sat):
            _LOGGER.debug("JARVIS: %s skipped (unavailable or muted)", sat)
            continue
        data = {"entity_id": sat, "preannounce": False}
        if media_id:
            data["media_id"] = media_id
        else:
            data["message"] = str(text or "")
        try:
            await hass.services.async_call("assist_satellite", "announce", data, blocking=False)
            done += 1
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: announce on %s failed: %s", sat, type(exc).__name__)
    return done


# -- listen only where someone is (optional) -------------------------------------------------------

def _state(hass) -> dict:
    st = hass.data.setdefault(DATA, {})
    st.setdefault("seen", {})     # area -> last time presence was seen
    st.setdefault("unsubs", [])
    return st


def _manual_hold(st_obj, now) -> bool:
    """A Mute switched by a person (its context carries a user) in the last 30 minutes is theirs."""
    ctx = getattr(st_obj, "context", None)
    if not getattr(ctx, "user_id", None):
        return False
    changed = getattr(st_obj, "last_changed", None)
    try:
        ts = changed.timestamp()
    except Exception:  # noqa: BLE001
        return True
    return now - ts < MANUAL_HOLD_S


def desired_mutes(hass, now=None) -> dict:
    """{mute switch: "on"|"off"} for every satellite with a Mute switch: listening (off) where someone is (or was in the last
    3 minutes, hold_seconds), muted (on) in empty rooms and when nobody is home. Switches a person set lately are left out."""
    from . import audio_routing
    now = time.time() if now is None else now
    st = _state(hass)
    home = audio_routing.anyone_home(hass)
    out = {}
    for sat_state in hass.states.async_all("assist_satellite"):
        sat = sat_state.entity_id
        sw = mute_switch(hass, sat)
        if not sw or hass.states.get(sw) is None:
            continue
        area = audio_routing.entity_area(hass, sat)
        listening = False
        # step 430: every presence sensor of the room offline / unknown = keep the Mute as it is (a dropped Zigbee sensor is no
        # empty room)
        pents = audio_routing.presence_entities_in_area(hass, area) if area else []
        if pents and all(getattr(hass.states.get(e), "state", "unavailable") in UNUSABLE for e in pents):
            continue
        if home and area:
            if audio_routing.is_area_occupied(hass, area):
                st["seen"][area] = now
            listening = now - st["seen"].get(area, 0) <= hold_seconds(hass)
            if not audio_routing.presence_entities_in_area(hass, area):
                listening = True   # a room JARVIS cannot see into keeps listening while someone is home
        if _manual_hold(hass.states.get(sw), now):
            continue
        out[sw] = "off" if listening else "on"
    return out


async def _muted(hass) -> set:
    """The Mute switches this rule switched on. Kept on disk, so they can still be put back after a restart."""
    st = _state(hass)
    if "muted" not in st:
        store, saved = None, None
        try:
            from homeassistant.helpers.storage import Store
            store = Store(hass, 1, MUTED_STORE)
            saved = await store.async_load()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: muted satellites not read: %s", type(exc).__name__)
        if "muted" not in st:   # another call may have read it meanwhile
            st["muted"], st["store"] = set(saved or ()), store
    return st["muted"]


async def _keep_muted(hass, before: set) -> None:
    st = _state(hass)
    if st["muted"] != before and st.get("store") is not None:
        try:
            await st["store"].async_save(sorted(st["muted"]))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: muted satellites not saved: %s", type(exc).__name__)


async def apply_listen(hass, now=None, release=False) -> list:
    """Switch the Mute switches that differ from desired_mutes. Returns the switches changed. With the option off (or release: JARVIS
    is unloaded) the switches this rule switched on go off again, and no others."""
    releasing = release or not listen_occupied(hass)
    # step 430: nothing in the first START_GRACE_S after the rule started (sensors and persons are still loading after a Home
    # Assistant start; before, every occupied room was muted until its sensor reported again)
    st = _state(hass)
    if not releasing and (time.time() if now is None else now) - st.get("started", 0) < START_GRACE_S:
        return []
    muted = await _muted(hass)
    before, changed = set(muted), []
    if releasing:
        wanted = {}
        for sw in sorted(muted):
            cur = hass.states.get(sw)
            if cur is not None and str(cur.state).lower() in UNUSABLE:
                continue   # tried again at the next tick
            if cur is None or getattr(getattr(cur, "context", None), "user_id", None):
                muted.discard(sw)   # gone, or a person has set it since: theirs
            else:
                wanted[sw] = "off"
    else:
        wanted = desired_mutes(hass, now)
    for sw, want in wanted.items():
        cur = hass.states.get(sw)
        if cur is None or str(cur.state).lower() == want:
            if releasing:
                muted.discard(sw)
            continue
        try:
            await hass.services.async_call("switch", "turn_" + want, {"entity_id": sw}, blocking=False)
            changed.append(sw)
            (muted.add if want == "on" else muted.discard)(sw)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: %s not switched: %s", sw, exc)
    await _keep_muted(hass, before)
    return changed


def start_listen(hass) -> None:
    """Every 15 seconds: the Mute switches follow presence while the option is on; switched off, the muted ones are put back."""
    _cancel(hass)
    _state(hass)["started"] = time.time()   # step 430
    try:
        from datetime import timedelta
        from homeassistant.helpers.event import async_track_time_interval

        async def _tick(_now=None):
            try:
                await apply_listen(hass)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS: listen-where-someone-is tick failed: %s", exc)

        _state(hass)["unsubs"].append(async_track_time_interval(hass, _tick, timedelta(seconds=15)))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: speaker routing setup failed: %s", exc)


def stop_listen(hass) -> None:
    """JARVIS unloads: the timer stops and the satellites it muted listen again."""
    _cancel(hass)
    try:
        hass.async_create_task(apply_listen(hass, release=True))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: muted satellites not put back: %s", type(exc).__name__)


def _cancel(hass) -> None:
    st = _state(hass)
    for unsub in st["unsubs"]:
        try:
            unsub()
        except Exception:  # noqa: BLE001
            pass
    st["unsubs"] = []
