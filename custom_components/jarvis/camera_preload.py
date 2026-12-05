"""Clean Jarvis optional "Cameras keep one stream open" (step 193, jh_opt_campreload). Off by default; admin only.

Why: an ONVIF camera that reports no snapshot address (many pan/tilt Wi-Fi cameras) makes Home Assistant start ffmpeg on its
RTSP stream for EVERY picture (dashboard thumbnails, /api/camera_proxy, JARVIS stills). A camera that allows only one or two
RTSP sessions at a time then refuses the picture while a live view is open, and Home Assistant answers 500: grey tiles.
The fix is Home Assistant's own camera setting "Preload stream" (camera entity > settings): Home Assistant keeps ONE stream
open and serves pictures from its latest frame (fast, no new camera session each); live viewers share it.

While the switch is on, every 5 minutes and 30 s after a camera is added to the entity registry, every ENABLED camera entity of
the ONVIF integration gets "Preload stream" switched on (only where it is off), and its stream is started at once (otherwise it
starts at the next Home Assistant start). Generic cameras (USB webcams, restreams) and other integrations are left alone.
Keep-off list (jh_campreload_keep_off): cameras listed there are never switched on (a camera on weak Wi-Fi may do better
without a stream held open); one this switched on earlier is switched off again.
What it switched on is remembered (<config>/jarvis/camera_preload.json); switching the option off switches exactly those off
again, never a camera the owner set himself. Everything follows the cameras Home Assistant has; nothing is hard-coded.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_campreload"
KEEP_KEY = "jh_campreload_keep_off"
PLATFORMS = ("onvif",)
STORE_REL = ("jarvis", "camera_preload.json")
EVERY = timedelta(minutes=5)
MAX_KEEP = 100
_EID = re.compile(r"^camera\.[a-z0-9_]{1,200}$")
_STATUS = "jh_campreload_status"
_LOCK = DOMAIN + "_campreload_lock"


def clean_keep_off(value) -> list:
    """The keep-off list as saved: camera entity ids, sorted, no duplicates. Accepts a list or a text with commas, spaces or
    new lines (the panel's text field). A ValueError carries a message for the panel."""
    if value in (None, ""):
        return []
    if isinstance(value, str):
        items = [v for v in re.split(r"[\s,;]+", value) if v]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError("A list of camera entity ids")
    out = set()
    for v in items:
        if not isinstance(v, str) or not _EID.match(v.strip().lower()):
            raise ValueError("Not a camera entity id: %s" % str(v)[:60])
        out.add(v.strip().lower())
    if len(out) > MAX_KEEP:
        raise ValueError("At most %d cameras" % MAX_KEEP)
    return sorted(out)


def _entry(hass):
    try:
        from .optional_pages import _entry as entry_of
        return entry_of(hass)
    except Exception:  # noqa: BLE001
        return None


def _opt(hass, key, default=None):
    from . import jarvis_config
    return jarvis_config.runtime_get(hass, _entry(hass), key, default)


def enabled(hass) -> bool:
    try:
        return _entry(hass) is not None and _opt(hass, KEY, False) is True
    except Exception:  # noqa: BLE001
        return False


def keep_off(hass) -> set:
    try:
        return set(clean_keep_off(_opt(hass, KEEP_KEY, [])))
    except ValueError:
        return set()


def candidates(reg) -> list:
    """Enabled camera entities of the ONVIF integration, as registry entries (sorted by entity id)."""
    out = []
    for ent in list(getattr(reg, "entities", {}).values()):
        eid = getattr(ent, "entity_id", "") or ""
        if (eid.startswith("camera.") and getattr(ent, "platform", None) in PLATFORMS
                and not getattr(ent, "disabled_by", None)):
            out.append(ent)
    return sorted(out, key=lambda e: e.entity_id)


# ---- Home Assistant's camera preferences (the same store its camera settings dialog writes)
def _prefs(hass):
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return None
    got = None
    try:
        from homeassistant.components.camera.const import DATA_CAMERA_PREFS
        got = data.get(DATA_CAMERA_PREFS)
    except Exception:  # noqa: BLE001 - an older or newer layout: the plain key below
        pass
    return got if got is not None else data.get("camera_prefs")


async def preload_of(hass, eid: str):
    """True / False as Home Assistant has it, or None when it cannot be read (camera not loaded yet)."""
    prefs = _prefs(hass)
    if prefs is None:
        return None
    try:
        if hasattr(prefs, "async_get_dynamic_stream_settings"):
            got = await prefs.async_get_dynamic_stream_settings(eid)
        else:
            got = prefs.get(eid)
        value = getattr(got, "preload_stream", None)
        return value if isinstance(value, bool) else None
    except Exception:  # noqa: BLE001
        return None


async def set_preload(hass, eid: str, on: bool) -> bool:
    prefs = _prefs(hass)
    if prefs is None:
        return False
    try:
        await prefs.async_update(eid, preload_stream=bool(on))
        return True
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS cameras: Preload stream of %s not changed: %s", eid, type(exc).__name__)
        return False


async def start_stream(hass, eid: str) -> bool:
    """Starts the camera's stream now, as opening its live view does (best effort; otherwise at the next start)."""
    try:
        try:
            from homeassistant.components.camera.helper import get_camera_from_entity_id
        except Exception:  # noqa: BLE001
            from homeassistant.components.camera import _get_camera_from_entity_id as get_camera_from_entity_id
        camera = get_camera_from_entity_id(hass, eid)
        stream = await camera.async_create_stream()
        if stream is None:
            return False
        stream.add_provider("hls")
        await stream.start()
        return True
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS cameras: stream of %s not started now: %s", eid, type(exc).__name__)
        return False


# ---- what this switched on
def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def _mine(data: dict) -> set:
    return {e for e in (data.get("on") or []) if isinstance(e, str) and _EID.match(e)}


async def async_apply(hass) -> dict:
    """One pass: switches Preload stream on for the ONVIF cameras that have it off (keep-off list excepted) and off again for
    a kept-off camera this switched on. Returns what it did."""
    from homeassistant.helpers import entity_registry as er
    reg = er.async_get(hass)
    store = hass.config.path(*STORE_REL)
    mine = _mine(await hass.async_add_executor_job(_load, store))
    skip = keep_off(hass)
    out = {"on": [], "off": [], "cams": []}
    for ent in candidates(reg):
        eid = ent.entity_id
        now = await preload_of(hass, eid)
        if eid in skip:
            if eid in mine and now is True and await set_preload(hass, eid, False):
                out["off"].append(eid)
            mine.discard(eid)
            out["cams"].append({"entity_id": eid, "preload": False if eid in out["off"] else now, "keep_off": True})
            continue
        if now is False and await set_preload(hass, eid, True):
            mine.add(eid)
            out["on"].append(eid)
            await start_stream(hass, eid)
            now = True
        out["cams"].append({"entity_id": eid, "preload": now, "keep_off": False})
    mine = {e for e in mine if reg.async_get(e) is not None}   # a camera that left Home Assistant is forgotten
    await hass.async_add_executor_job(_save, store, {"on": sorted(mine)})
    for eid in out["on"]:
        _LOGGER.info("JARVIS cameras: Preload stream switched on for %s (pictures from one open stream)", eid)
    hass.data[_STATUS] = {"state": "on", "cams": out["cams"], "mine": sorted(mine)}
    return out


async def async_undo(hass) -> dict:
    """Switches Preload stream off again for exactly the cameras this switched on (and that still have it on)."""
    store = hass.config.path(*STORE_REL)
    mine = _mine(await hass.async_add_executor_job(_load, store))
    out = {"off": []}
    for eid in sorted(mine):
        if await preload_of(hass, eid) is True and await set_preload(hass, eid, False):
            out["off"].append(eid)
    await hass.async_add_executor_job(_save, store, {"on": []})
    hass.data[_STATUS] = {"state": "off"}
    return out


async def async_switch(hass, on: bool) -> dict:
    """One run at a time; only the latest order runs (as tuya_tidy.async_switch)."""
    import asyncio
    lock = hass.data.setdefault(_LOCK, asyncio.Lock())
    seq = hass.data[_LOCK + "_seq"] = hass.data.get(_LOCK + "_seq", 0) + 1
    async with lock:
        if seq != hass.data.get(_LOCK + "_seq"):
            return {"skipped": True}
        try:
            return await (async_apply(hass) if on else async_undo(hass))
        except Exception as exc:  # noqa: BLE001 - never break JARVIS or the cameras
            _LOGGER.warning("JARVIS cameras: Preload stream pass failed: %s", type(exc).__name__)
            return {"error": type(exc).__name__}


def panel_config(hass) -> dict:
    st = dict(hass.data.get(_STATUS) or {})
    return {KEEP_KEY: sorted(keep_off(hass)), "jh_campreload_status": st}


async def async_setup(hass, entry) -> None:
    """Every 5 minutes and shortly after a camera is added while the switch is on (each pass reads the switch)."""
    from homeassistant.helpers.event import async_call_later, async_track_time_interval

    async def tick(_now=None):
        if enabled(hass):
            await async_switch(hass, True)

    entry.async_on_unload(async_track_time_interval(hass, tick, EVERY))
    try:
        from homeassistant.core import callback
        from homeassistant.helpers import entity_registry as er

        async def later(_now=None) -> None:   # a coroutine: runs in the event loop, never in a worker thread
            await tick()

        @callback
        def added(event) -> None:
            data = event.data or {}
            if data.get("action") == "create" and str(data.get("entity_id") or "").startswith("camera.") and enabled(hass):
                entry.async_on_unload(async_call_later(hass, 30, later))

        entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, added))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS cameras: registry listener not started: %s", exc)
    if not enabled(hass):
        return
    from homeassistant.core import CoreState
    if hass.state is CoreState.running:
        hass.async_create_background_task(tick(), "jarvis camera preload")
    else:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
        wait = {}

        async def started(_event=None):
            wait.pop("unsub", None)
            await tick()
        wait["unsub"] = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)

        def stop_wait():   # the start hook does not outlive this JARVIS entry (and is never removed twice)
            unsub = wait.pop("unsub", None)
            if unsub:
                unsub()
        entry.async_on_unload(stop_wait)
