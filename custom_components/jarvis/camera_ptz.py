"""Clean Jarvis step 145: pan/tilt control for a camera that can move, shown in the panel's Camera Watch under the Activity Feed.

Found dynamically, never by camera id: the camera entity belongs to the ONVIF integration, Home Assistant offers its onvif.ptz
service, and the camera's ONVIF profile has a PTZ configuration (its own flags say whether RelativeMove / ContinuousMove work and
which presets exist). Home Assistant has no generic pan/tilt API for other integrations, so only ONVIF cameras get the pad.

Who may move it: an administrator, or a login that Home Assistant itself lets control that camera (its entity permission, the
same rule the panel's device buttons rely on). The move goes through JARVIS's actuation seam (execute_actuator), like every other
device action. Two websocket commands:
  jarvis/camera_ptz_info  {entity_id}                      -> {ptz, relative, continuous, presets, can_control}
  jarvis/camera_ptz       {entity_id, action, direction?, step?, preset?}   action: move | stop | preset
  jarvis/camera_ptz_flip  {entity_id, pan?, tilt?}   (administrators) the camera's own direction (step 149)
Step 149 (jh-ptz-flip): some cameras pan or tilt the other way round (a Tapo pans opposite to ONVIF's LEFT/RIGHT; a camera
hung upside down tilts the other way). Per camera, "flip left/right" and "flip up/down" are kept in JARVIS's config on the
server (jh_ptz_flip, by entity_id), so every login and device moves it the same way. Both are off by default.
Step 268 (2026-11-22 dynamic-names audit B4): two services for scripts, automations and Assist, for EVERY camera that can move
(no camera named, no script per camera): jarvis.camera_move {entity_id, direction: up|down|left|right|stop, step} and
jarvis.camera_preset {entity_id, preset: its token or its name as listed}. The camera is a field, so one script works for every
pan/tilt camera, today's and the ones added later; flips and speed per camera apply as on the pad. A login may only move a
camera it may control (as the pad); automations and scripts may.
Step 370 (camera control pad overlay, optional/campad/camera-pad.js): jarvis/camera_pad_map {} -> {map: {camera: control}} for
every camera view that gets the always-visible pad: each camera that can move (ptz_info) maps to itself, and its "twin" (a
camera of the same physical camera without PTZ of its own, e.g. a go2rtc fast stream) maps to it. Twin = same Home Assistant
device; else same area AND the same source (the control's host appears in the twin's own config entry, a stream or still URL
or host). Nothing is named; only cameras the asking login may control are listed.
Step 410 (the PTZ control camera can be switched off in Home Assistant): the ONVIF camera ENTITY is not needed to move a camera. Its
ONVIF device (the config entry's runtime data, which keeps running with every camera entity of the entry disabled: the motion /
person / cell-motion sensors, the buttons and the switches come from the device, not from the camera entity) is asked directly
(device.async_perform_ptz with the entity's own ONVIF profile, found by the entity registry's unique id), so a control camera with no
state at all still moves, still keeps its flips / speed / presets, and its go2rtc twin (the camera that is shown) gets the pad, the
Camera Watch pad and has_controls (tab order). Everything that takes a camera accepts the control OR a twin of it: flips and speed
are kept under the control's id (as before), a twin resolves to it (control_for). The move still goes through the actuation seam
(domain jarvis, service camera_ptz_raw, the shown camera as the seam's entity). A control that still has a state keeps using the
onvif.ptz service as before. Nothing is named; found from the registries and the loaded ONVIF entries.
"""
from __future__ import annotations

import re
import time
import logging
from collections.abc import Mapping

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .optional_pages import sees_cameras

_LOGGER = logging.getLogger(__name__)
_REGISTERED = "jh_camera_ptz_registered"

# step -> (RelativeMove distance, ContinuousMove seconds)
STEPS = {"small": (0.05, 0.2), "medium": (0.1, 0.5), "large": (0.25, 1.0)}
DIRECTIONS = {"up": ("tilt", "UP"), "down": ("tilt", "DOWN"), "left": ("pan", "LEFT"), "right": ("pan", "RIGHT")}
SPEED = 1.0   # step 155: full speed by default (at 0.5 some cameras tilt very slowly); per camera next to the flips
SPEEDS = (1.0, 0.75, 0.5, 0.25)
FLIP_KEY = "jh_ptz_flip"
_OTHER = {"LEFT": "RIGHT", "RIGHT": "LEFT", "UP": "DOWN", "DOWN": "UP"}


def _jarvis_entry(hass):
    try:
        from .const import DOMAIN
        return next(iter(hass.config_entries.async_entries(DOMAIN)), None)
    except Exception:  # noqa: BLE001
        return None


def _all_flips(hass) -> dict:
    try:
        from . import jarvis_config
        got = jarvis_config.runtime_get(hass, _jarvis_entry(hass), FLIP_KEY, {}) or {}
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def apply_flips(hass, entity_id, data) -> dict:
    """Review round 12 (jh-r12-flips): the ONE place the camera's flips are applied to an onvif.ptz call, used by the panel's
    command and by every generic service path (execute_plan, routines). Returns a copy with pan / tilt swapped as set."""
    out = dict(data or {})
    try:
        ids = [entity_id] if isinstance(entity_id, str) else list(entity_id or [])
        f = flips(hass, ids[0]) if len(ids) == 1 else {"pan": False, "tilt": False}
    except Exception:  # noqa: BLE001 - no flip information: the call as it was asked
        return out
    for axis in ("pan", "tilt"):
        v = out.get(axis)
        if f.get(axis) and isinstance(v, str) and v.upper() in _OTHER:
            out[axis] = _OTHER[v.upper()]
    return out


def flips(hass, entity_id: str) -> dict:
    """{"pan": bool, "tilt": bool} for this camera (both False unless an administrator set them). Kept under the control camera's
    id: a twin of it (step 410) reads the control's."""
    one = _all_flips(hass).get(_flip_key(hass, entity_id)) or {}
    return {"pan": one.get("pan") is True, "tilt": one.get("tilt") is True}


def speed(hass, entity_id: str) -> float:
    """Step 155: this camera's move speed (kept with its flips), else full speed."""
    try:
        v = float((_all_flips(hass).get(_flip_key(hass, entity_id)) or {}).get("speed", SPEED))
    except (TypeError, ValueError):
        return SPEED
    return v if v in SPEEDS else SPEED


def _platform(hass: HomeAssistant, entity_id: str):
    try:
        from homeassistant.helpers import entity_registry as er
        return getattr(er.async_get(hass).async_get(entity_id), "platform", None)
    except Exception:  # noqa: BLE001
        return None


def _profile_ptz(hass: HomeAssistant, entity_id: str):
    """The ONVIF profile's PTZ configuration of this camera entity (continuous, relative, presets), or None when unknown."""
    try:
        comp = hass.data.get("camera")
        ent = comp.get_entity(entity_id) if comp is not None and hasattr(comp, "get_entity") else None
        profile = getattr(ent, "profile", None)
        return getattr(profile, "ptz", None) if profile is not None else None
    except Exception:  # noqa: BLE001
        return None


def _device_profile(hass: HomeAssistant, entity_id: str):
    """Step 410: (ONVIF device, the entity's ONVIF profile) of an ONVIF camera entity, read from its config entry's loaded device,
    so it works while the camera entity is switched off (no state, no entity object). (None, None) when unknown. The entity
    registry's unique id is "<mac>#<profile token>"; a unique id that does not say falls back to the first profile that can move."""
    try:
        from homeassistant.helpers import entity_registry as er
        ent = er.async_get(hass).async_get(entity_id)
        if ent is None or getattr(ent, "platform", None) != "onvif" or not str(entity_id).startswith("camera."):
            return None, None
        entry = hass.config_entries.async_get_entry(getattr(ent, "config_entry_id", None))
        device = getattr(entry, "runtime_data", None)
        profiles = list(getattr(device, "profiles", None) or [])
        if not profiles:
            return None, None
        token = str(getattr(ent, "unique_id", "") or "").partition("#")[2]
        profile = next((p for p in profiles if token and str(getattr(p, "token", "")) == token), None)
        if profile is None:
            profile = next((p for p in profiles if getattr(p, "ptz", None) is not None), profiles[0])
        return device, profile
    except Exception:  # noqa: BLE001
        return None, None


def ptz_info(hass: HomeAssistant, entity_id: str) -> dict:
    """What this camera can do. ptz False for anything that is not an ONVIF camera with a PTZ configuration. A control camera that is
    switched off (no state) is read from its ONVIF device instead (step 410)."""
    none = {"ptz": False, "relative": False, "continuous": False, "presets": []}
    if not isinstance(entity_id, str) or not entity_id.startswith("camera."):
        return none
    if hass.states.get(entity_id) is None:
        ptz = getattr(_device_profile(hass, entity_id)[1], "ptz", None)   # step 410: a switched-off control camera
    else:
        if _platform(hass, entity_id) != "onvif" or not hass.services.has_service("onvif", "ptz"):
            return none
        ptz = _profile_ptz(hass, entity_id)
    if ptz is None:
        return none
    relative, continuous = bool(getattr(ptz, "relative", False)), bool(getattr(ptz, "continuous", False))
    if not (relative or continuous):
        return none
    presets = [str(p) for p in (getattr(ptz, "presets", None) or []) if str(p).strip()]
    return {"ptz": True, "relative": relative, "continuous": continuous,
            "presets": [{"token": p, "name": "Preset " + p} for p in presets]}


def can_control(hass: HomeAssistant, user, entity_id: str) -> bool:
    """An administrator, or a login Home Assistant lets control this camera (its own entity permission)."""
    if user is None:
        return False
    if getattr(user, "is_admin", False):
        return True
    try:
        from homeassistant.auth.permissions.const import POLICY_CONTROL
    except Exception:  # noqa: BLE001
        POLICY_CONTROL = "control"   # Home Assistant's own value
    try:
        return bool(user.permissions.check_entity(entity_id, POLICY_CONTROL))
    except Exception:  # noqa: BLE001 - no permission information: no control
        return False


def ptz_call(info: dict, action: str, direction: str | None = None, step: str | None = None, preset: str | None = None,
             flip: dict | None = None, speed: float | None = None) -> dict:
    """The onvif.ptz service data for one button. Raises ValueError for anything the camera cannot do. flip: the camera's own
    {"pan", "tilt"} flips (step 149), applied here so the arrow means what the person sees."""
    if not info.get("ptz"):
        raise ValueError("This camera cannot move")
    if action == "stop":
        return {"move_mode": "Stop"}
    if action == "preset":
        tokens = [p["token"] for p in info.get("presets") or []]
        if preset not in tokens:
            raise ValueError("Unknown preset")
        return {"move_mode": "GotoPreset", "preset": preset}
    if action != "move" or direction not in DIRECTIONS:
        raise ValueError("Unknown move")
    distance, seconds = STEPS.get(step or "medium", STEPS["medium"])
    axis, value = DIRECTIONS[direction]
    if (flip or {}).get(axis):   # step 149: this camera moves the other way round on this axis
        value = _OTHER[value]
    rate = speed if speed in SPEEDS else SPEED   # step 155
    if info.get("relative"):
        return {"move_mode": "RelativeMove", axis: value, "distance": distance, "speed": rate}
    return {"move_mode": "ContinuousMove", axis: value, "speed": rate, "continuous_duration": seconds}


def _control_entries(hass: HomeAssistant) -> list:
    """Step 410: the registry entry of the control camera of every loaded ONVIF device that can move, one per config entry, whether
    its camera entity is on or switched off (no state). The entity with a state first, then one the user (not the integration)
    switched off, then by entity id, so the same entity is chosen every time (its id holds the camera's flips)."""
    from homeassistant.helpers import entity_registry as er
    by_entry = {}
    for e in list(er.async_get(hass).entities.values()):
        eid = str(getattr(e, "entity_id", ""))
        if eid.startswith("camera.") and getattr(e, "platform", None) == "onvif":
            by_entry.setdefault(getattr(e, "config_entry_id", None) or eid, []).append(e)
    out = []
    for ents in by_entry.values():
        ents.sort(key=lambda e: (hass.states.get(e.entity_id) is None, str(getattr(e, "disabled_by", None) or "") == "integration",
                                 str(e.entity_id)))
        for e in ents:
            if ptz_info(hass, str(e.entity_id)).get("ptz"):
                out.append(e)
                break
    return out


def onvif_controls(hass: HomeAssistant) -> list:
    """Step 410: the entity ids of the control cameras (see _control_entries), sorted."""
    try:
        return sorted(str(e.entity_id) for e in _control_entries(hass))
    except Exception:  # noqa: BLE001
        return []


_MAP_TTL = 30
_MAP_KEY = "jh_pad_map"


def cached_pad_map(hass: HomeAssistant) -> dict:
    """Step 410: pad_map for every camera (Camera Watch's on / off ignored), kept 30 s, with the go2rtc answers the last refresh
    cached. Never asks the network and never reads Camera Watch's list, so it is safe inside that list's own code."""
    hit = hass.data.get(_MAP_KEY)
    now = time.monotonic()
    if hit and now - hit[0] < _MAP_TTL:
        return hit[1]
    try:
        streams = {h: v[1] for h, v in (hass.data.get("jh_pad_streams") or {}).items()}
        out = pad_map(hass, None, streams)
    except Exception:  # noqa: BLE001
        out = {}
    hass.data[_MAP_KEY] = (now, out)
    return out


async def async_refresh_map(hass: HomeAssistant) -> dict:
    """Step 410: ask the go2rtc relays what their streams read, then rebuild the twin -> control map."""
    streams = await _fetch_streams(hass, relay_servers(hass))
    out = pad_map(hass, None, streams)
    hass.data[_MAP_KEY] = (time.monotonic(), out)
    return out


def control_for(hass: HomeAssistant, entity_id) -> str | None:
    """Step 410: the control camera that moves this camera: itself when it can move, the control of the physical camera it is a
    twin of (a go2rtc fast stream), else None."""
    if not isinstance(entity_id, str) or not entity_id.startswith("camera."):
        return None
    if ptz_info(hass, entity_id).get("ptz"):
        return _canonical_control(hass, entity_id)
    return cached_pad_map(hass).get(entity_id)


def _canonical_control(hass: HomeAssistant, entity_id: str) -> str:
    """Another camera entity of the same ONVIF device (its minor stream) is the same physical camera: it answers with the device's
    control camera, so the flips and speed are kept under one id."""
    try:
        from homeassistant.helpers import entity_registry as er
        ent = er.async_get(hass).async_get(entity_id)
        entry_id = getattr(ent, "config_entry_id", None)
        if entry_id:
            for e in _control_entries(hass):
                if getattr(e, "config_entry_id", None) == entry_id:
                    return str(e.entity_id)
    except Exception:  # noqa: BLE001
        pass
    return entity_id


def _flip_key(hass: HomeAssistant, entity_id) -> str:
    """The id a camera's flips and speed are kept under: its control camera's (a twin shares them), else its own."""
    try:
        return control_for(hass, entity_id) or entity_id
    except Exception:  # noqa: BLE001
        return entity_id


def _resolve(hass: HomeAssistant, entity_id) -> tuple:
    """(allowed, control) for a request about this camera: allowed when it is a camera Camera Watch shows or a switched-off control
    camera (the pad sends the control's id); control is the camera that moves it (None when nothing can)."""
    if _enabled_camera(hass, entity_id):
        return True, control_for(hass, entity_id)
    if isinstance(entity_id, str) and hass.states.get(entity_id) is None and entity_id in onvif_controls(hass):
        return True, entity_id
    return False, None


def _may(hass: HomeAssistant, user, view, control) -> bool:
    """A login may move a camera when it may control the one it asked about or the control that moves it."""
    return can_control(hass, user, view) or (bool(control) and can_control(hass, user, control))


async def device_ptz(hass: HomeAssistant, control: str, data: dict) -> None:
    """Step 410: one onvif.ptz-shaped move sent straight to the control camera's ONVIF device (Home Assistant's own
    ONVIFDevice.async_perform_ptz with the entity's profile), so it works with the camera entity switched off. Raises when the
    device is not loaded."""
    from homeassistant.exceptions import HomeAssistantError
    device, profile = _device_profile(hass, control)
    perform = getattr(device, "async_perform_ptz", None)
    if device is None or profile is None or perform is None:
        raise HomeAssistantError("%s: its ONVIF device is not loaded" % control)
    mode = str(data.get("move_mode") or "RelativeMove")
    if mode not in ("ContinuousMove", "RelativeMove", "AbsoluteMove", "GotoPreset", "Stop"):
        raise HomeAssistantError("Unknown move")
    try:   # the same defaults as the onvif.ptz service
        await perform(profile, float(data.get("distance", 0.1)), data.get("speed", 0.5), mode,
                      float(data.get("continuous_duration", 0.5)), str(data.get("preset", "0")),
                      data.get("pan"), data.get("tilt"), data.get("zoom"))
    except HomeAssistantError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HomeAssistantError("%s did not move: %s" % (control, type(exc).__name__)) from exc


def _seam_view(hass: HomeAssistant, control: str, view=None):
    """A camera with a state to name in the actuation seam for a switched-off control: the one asked about, else a twin of it."""
    if isinstance(view, str) and hass.states.get(view) is not None:
        return view
    for twin, ctl in sorted(cached_pad_map(hass).items()):
        if ctl == control and hass.states.get(twin) is not None:
            return twin
    return None


async def async_move(hass: HomeAssistant, control: str, data: dict, view=None, action: str = ""):
    """Step 410: the ONE place a move is made: through the actuation seam, as the onvif.ptz service while the control camera has a
    state (as before), else as jarvis.camera_ptz_raw straight to its ONVIF device. Returns (ok, detail)."""
    data = dict(data, entity_id=control)
    from .actuation import execute_actuator
    if hass.states.get(control) is not None:
        return await execute_actuator(hass, capability="camera.ptz", entity_id=control, domain="onvif", service="ptz",
                                      data=data, action=action)
    seam_id = _seam_view(hass, control, view)
    if seam_id is None:   # nothing shown to name: straight to the device
        try:
            await device_ptz(hass, control, data)
            return True, ""
        except Exception as exc:  # noqa: BLE001
            return False, str(exc) or type(exc).__name__
    return await execute_actuator(hass, capability="camera.ptz", entity_id=seam_id, domain="jarvis", service="camera_ptz_raw",
                                  data=data, action=action)


def _enabled_camera(hass: HomeAssistant, entity_id: str) -> bool:
    """Only a camera Camera Watch shows (JARVIS's camera list, not switched off there)."""
    try:
        from .websocket import _get_cameras
        return any(c.get("entity_id") == entity_id and c.get("enabled") is not False for c in _get_cameras(hass))
    except Exception:  # noqa: BLE001
        return False


@websocket_api.websocket_command({vol.Required("type"): "jarvis/camera_ptz_info", vol.Required("entity_id"): str})
@websocket_api.async_response
async def ws_ptz_info(hass: HomeAssistant, connection, msg):
    eid = msg["entity_id"]
    allowed, control = _resolve(hass, eid)   # step 410: the camera shown, or a twin of the control that moves it
    if not sees_cameras(hass, getattr(connection, "user", None)):   # 1.0.30: not shared with this login
        eid, allowed, control = "", False, None
    info = ptz_info(hass, control) if allowed and control else {"ptz": False, "relative": False, "continuous": False, "presets": []}
    info["can_control"] = bool(info["ptz"]) and _may(hass, getattr(connection, "user", None), eid, control)
    info["flip"] = flips(hass, control or eid)   # step 149
    info["speed"] = speed(hass, control or eid)   # step 155
    info["admin"] = bool(getattr(getattr(connection, "user", None), "is_admin", False))
    connection.send_result(msg["id"], info)


@websocket_api.websocket_command({
    vol.Required("type"): "jarvis/camera_ptz",
    vol.Required("entity_id"): str,
    vol.Required("action"): vol.In(["move", "stop", "preset"]),
    vol.Optional("direction"): vol.In(list(DIRECTIONS)),
    vol.Optional("step"): vol.In(list(STEPS)),
    vol.Optional("preset"): vol.All(str, vol.Length(min=1, max=64)),
})
@websocket_api.async_response
async def ws_ptz(hass: HomeAssistant, connection, msg):
    eid = msg["entity_id"]
    user = getattr(connection, "user", None)
    if not sees_cameras(hass, user):
        connection.send_error(msg["id"], "unauthorized", "Only administrators see the cameras")
        return
    allowed, control = _resolve(hass, eid)   # step 410
    if not allowed:
        connection.send_error(msg["id"], "not_found", "Not a Camera Watch camera")
        return
    if not _may(hass, user, eid, control):
        connection.send_error(msg["id"], "unauthorized", "This login may not move this camera")
        return
    target = control or eid
    try:
        data = apply_flips(hass, target, ptz_call(ptz_info(hass, target), msg["action"], msg.get("direction"), msg.get("step"),
                                                  msg.get("preset"), speed=speed(hass, target)))   # review round 12: the shared flip step
    except ValueError as exc:
        connection.send_error(msg["id"], "invalid", str(exc))
        return
    data["entity_id"] = target
    try:
        ok, detail = await async_move(hass, target, data, view=eid, action="ptz " + msg["action"])   # step 410
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, type(exc).__name__
    if not ok:
        connection.send_error(msg["id"], "failed", "The camera did not move: %s" % (detail or "no answer"))
        return
    connection.send_result(msg["id"], {"ok": True})


# ---- step 370: which camera views get the control pad, and where their moves go
_LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}
_HOST_KEYS = {"host", "ip_address", "ip", "hostname"}


def _entry_hosts(hass: HomeAssistant, entry_id) -> tuple:
    """(outside hosts, local relay stream names, relay refs) found in a config entry's own data and options: the host / ip fields
    and the host of every stream, still or other URL. Lower case; localhost and the like are not a source. Relay refs are the
    (host, stream name) of every rtsp / rtmp / http stream URL that has a name in its path: a go2rtc relay is asked what its stream
    really reads (step 370 follow-up)."""
    hosts, relays, refs = set(), set(), set()
    try:
        entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    except Exception:  # noqa: BLE001
        entry = None
    if entry is None:
        return hosts, relays, refs

    def walk(key, val, depth=0):
        if depth > 4:
            return
        if isinstance(val, Mapping):   # a config entry's data / options are read-only mappings, not dicts
            for k, v in val.items():
                walk(str(k).lower(), v, depth + 1)
        elif isinstance(val, (list, tuple)):
            for v in val:
                walk(key, v, depth + 1)
        elif isinstance(val, str):
            text = val.strip()
            if "://" in text:
                m = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^/@]*@)?(\[[^\]]+\]|[^/:?#]*)(?::\d+)?(/[^?#]*)?", text, re.I)
                if m:
                    host = m.group(1).strip("[]").lower()
                    tail0 = [x for x in (m.group(2) or "").split("/") if x]
                    if tail0 and host and text.lower().startswith(("rtsp", "rtmp", "http")):
                        refs.add((host, tail0[-1].lower()))
                    if host in _LOCAL_HOSTS:
                        if tail0:
                            relays.add(tail0[-1].lower())
                    else:
                        hosts.add(host)
            elif key in _HOST_KEYS and text.lower() not in _LOCAL_HOSTS:
                hosts.add(text.lower())
    for part in (getattr(entry, "data", None), getattr(entry, "options", None)):
        walk("", part or {})
    return hosts, relays, refs


# go2rtc (step 370 follow-up): a fast-stream twin reads rtsp://<relay host>:8554/<name>; the relay's own API lists what each stream
# really reads (a camera's rtsp address, or another stream of its own), so the twin is tied to its camera by that camera's host.
GO2RTC_API_PORT = 1984
_STREAMS_TTL = 60


def stream_hosts(streams: dict, name: str, depth: int = 0, seen=None) -> set:
    """The outside hosts a go2rtc stream (by name) finally reads, following streams that read other streams of the same relay
    (an rtsp://local/<name>?... address, or ffmpeg:<name>#...). streams is the relay's /api/streams answer."""
    seen = seen if seen is not None else set()
    out = set()
    name = str(name or "").lower()
    if depth > 5 or not name or name in seen or not isinstance(streams, dict):
        return out
    seen.add(name)
    lowered = {str(k).lower(): v for k, v in streams.items()}
    for prod in ((lowered.get(name) or {}).get("producers") or []):
        if not isinstance(prod, dict):
            continue
        for text in (prod.get("url"), prod.get("source")):
            text = str(text or "").strip()
            if not text:
                continue
            m = re.match(r"^(?:ffmpeg:)([A-Za-z0-9_.-]+)", text)
            if m:
                out |= stream_hosts(streams, m.group(1), depth + 1, seen)
                continue
            m = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^/@]*@)?(\[[^\]]+\]|[^/:?#]*)(?::\d+)?(/[^?#]*)?", text, re.I)
            if not m:
                continue
            host = m.group(1).strip("[]").lower()
            tail = [x for x in (m.group(2) or "").split("/") if x]
            if host in _LOCAL_HOSTS:
                if tail:
                    out |= stream_hosts(streams, tail[-1], depth + 1, seen)
            elif host and not text.lower().startswith(("exec", "echo")):
                out.add(host)
    return out


async def _fetch_streams(hass: HomeAssistant, servers) -> dict:
    """{relay host: its /api/streams answer} for the go2rtc relays the cameras' stream addresses point to (cached a minute; a relay
    that does not answer is {})."""
    cache = hass.data.setdefault("jh_pad_streams", {})
    now, out = time.monotonic(), {}
    for host in sorted(h for h in servers if h and ":" not in h):
        hit = cache.get(host)
        if hit and now - hit[0] < _STREAMS_TTL:
            out[host] = hit[1]
            continue
        data = {}
        try:
            import aiohttp
            from homeassistant.helpers.aiohttp_client import async_get_clientsession
            async with async_get_clientsession(hass).get("http://%s:%d/api/streams" % (host, GO2RTC_API_PORT),
                                                         timeout=aiohttp.ClientTimeout(total=3)) as resp:
                got = await resp.json(content_type=None) if resp.status == 200 else {}
                data = got if isinstance(got, dict) else {}
        except Exception:  # noqa: BLE001 - no relay there: the other rules still apply
            data = {}
        cache[host] = (now, data)
        out[host] = data
    return out


def relay_servers(hass: HomeAssistant) -> set:
    """The hosts of every camera's stream-address references (the go2rtc relays to ask)."""
    from homeassistant.helpers import entity_registry as er
    servers = set()
    for e in list(er.async_get(hass).entities.values()):
        if str(getattr(e, "entity_id", "")).startswith("camera.") and not getattr(e, "disabled_by", None):
            servers |= {h for h, _n in _entry_hosts(hass, getattr(e, "config_entry_id", None))[2]}
    return servers

def _area_of(hass: HomeAssistant, entry) -> str | None:
    """The area of a camera entity: its own, else its device's."""
    area = getattr(entry, "area_id", None)
    if area:
        return str(area)
    did = getattr(entry, "device_id", None)
    if not did:
        return None
    try:
        from homeassistant.helpers import device_registry as dr
        dev = dr.async_get(hass).async_get(did)
        return str(getattr(dev, "area_id", None)) if getattr(dev, "area_id", None) else None
    except Exception:  # noqa: BLE001
        return None


def _enabled_ids(hass: HomeAssistant) -> set:
    try:
        from .websocket import _get_cameras
        return {c.get("entity_id") for c in _get_cameras(hass) if c.get("enabled") is not False}
    except Exception:  # noqa: BLE001
        return set()


def pad_map(hass: HomeAssistant, enabled=None, streams=None) -> dict:
    """Step 370: {camera entity: the camera entity that moves it} for every camera that can move and for its twins. The twin of a
    control camera is a camera of the same physical camera that cannot move itself: the same Home Assistant device; else the same
    area and the same source (the control's host is in the twin's own stream / still / host settings; a twin that only reads a
    local relay stream (go2rtc) matches by area when its entity id begins with or is the beginning of the control's). A camera
    with no such control (a USB webcam) is never in the map. streams: {relay host: go2rtc /api/streams}; a twin whose stream address
    names a go2rtc stream is tied to the camera that stream finally reads (the same host as the control camera)."""
    from homeassistant.helpers import entity_registry as er
    reg = er.async_get(hass)
    cams = []
    for e in list(reg.entities.values()):
        eid = str(getattr(e, "entity_id", ""))
        if eid.startswith("camera.") and not getattr(e, "disabled_by", None) and hass.states.get(eid) is not None:
            cams.append(e)
    cams.sort(key=lambda e: str(e.entity_id))
    controls = [e for e in cams if (enabled is None or e.entity_id in enabled) and ptz_info(hass, e.entity_id).get("ptz")]
    have = {getattr(c, "config_entry_id", None) for c in controls}
    for e in _control_entries(hass):   # step 410: a control camera switched off in Home Assistant still has twins and moves them
        if hass.states.get(e.entity_id) is None and getattr(e, "config_entry_id", None) not in have:
            controls.append(e)
    out = {str(c.entity_id): str(c.entity_id) for c in controls if hass.states.get(c.entity_id) is not None}
    if not controls:
        return out
    streams = streams or {}
    ctl_hosts = {str(c.entity_id): _entry_hosts(hass, getattr(c, "config_entry_id", None))[0] for c in controls}
    ctl_area = {str(c.entity_id): _area_of(hass, c) for c in controls}
    for e in cams:
        eid = str(e.entity_id)
        if eid in out:
            continue
        did = getattr(e, "device_id", None)
        same_device = [c for c in controls if did and getattr(c, "device_id", None) == did]
        if same_device:
            out[eid] = str(same_device[0].entity_id)
            continue
        area = _area_of(hass, e)
        if not area:
            continue
        hosts, relays, refs = _entry_hosts(hass, getattr(e, "config_entry_id", None))
        via_relay = set()
        for rhost, rname in refs:
            via_relay |= stream_hosts(streams.get(rhost) or {}, rname)
        hosts = hosts | via_relay
        for c in controls:
            cid = str(c.entity_id)
            if ctl_area.get(cid) != area:
                continue
            stem_c, stem_e = cid.split(".", 1)[1], eid.split(".", 1)[1]
            if (hosts & ctl_hosts[cid]) or (relays and not hosts and (stem_e.startswith(stem_c) or stem_c.startswith(stem_e))):
                out[eid] = cid
                break
    return out


@websocket_api.websocket_command({vol.Required("type"): "jarvis/camera_pad_map"})
@websocket_api.async_response
async def ws_pad_map(hass: HomeAssistant, connection, msg):
    """Step 370: the camera views that get the control pad -> the camera that moves them (only ones this login may control)."""
    user = getattr(connection, "user", None)
    if not sees_cameras(hass, user):
        connection.send_result(msg["id"], {"map": {}})
        return
    try:
        full = pad_map(hass, _enabled_ids(hass), await _fetch_streams(hass, relay_servers(hass)))
    except Exception:  # noqa: BLE001 - registries unreadable: no pads
        full = {}
    allowed = {}
    for view, control in full.items():
        if _may(hass, user, view, control):   # step 410: the camera shown or the control that moves it
            allowed[view] = control
    connection.send_result(msg["id"], {"map": allowed})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "jarvis/camera_ptz_flip",
    vol.Required("entity_id"): str,
    vol.Optional("pan"): bool,
    vol.Optional("tilt"): bool,
    vol.Optional("speed"): vol.In(list(SPEEDS)),   # step 155
})
@websocket_api.async_response
async def ws_ptz_flip(hass: HomeAssistant, connection, msg):
    """Step 149: an administrator sets this camera's flips; kept in JARVIS's config on the server (every login, every device)."""
    eid = msg["entity_id"]
    allowed, control = _resolve(hass, eid)   # step 410: kept under the control camera's id, a twin shares it
    if not allowed:
        connection.send_error(msg["id"], "not_found", "Not a Camera Watch camera")
        return
    eid = control or eid
    allf = {k: dict(v) for k, v in _all_flips(hass).items() if isinstance(k, str) and isinstance(v, dict)}
    one = flips(hass, eid)
    for k in ("pan", "tilt"):
        if k in msg:
            one[k] = msg[k] is True
    rate = float(msg["speed"]) if "speed" in msg else speed(hass, eid)   # step 155: kept with the flips
    if one["pan"] or one["tilt"] or rate != SPEED:
        allf[eid] = dict(one, **({"speed": rate} if rate != SPEED else {}))
    else:
        allf.pop(eid, None)
    try:
        from .const import DOMAIN
        entry = _jarvis_entry(hass)
        data = hass.data.get(DOMAIN, {}).get(getattr(entry, "entry_id", None)) if entry is not None else None
        if isinstance(data, dict):
            data.setdefault("runtime_config", {})[FLIP_KEY] = allf
        from . import jarvis_config
        await hass.async_add_executor_job(jarvis_config.set_many, {FLIP_KEY: allf})
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "failed", "Not saved: %s" % type(exc).__name__)
        return
    connection.send_result(msg["id"], {"flip": one, "speed": rate})


def preset_token(info: dict, preset) -> str | None:
    """Step 268: a preset given by its token or by its listed name ("Preset 2"), case ignored; None when the camera has none."""
    want = str(preset or "").strip().casefold()
    for p in info.get("presets") or []:
        if want and want in (str(p.get("token") or "").casefold(), str(p.get("name") or "").casefold()):
            return p["token"]
    return None


async def _svc_move(hass: HomeAssistant, call, kind: str) -> dict:
    """Step 268: jarvis.camera_move / jarvis.camera_preset for every camera given (any pan/tilt camera)."""
    from homeassistant.exceptions import HomeAssistantError, Unauthorized
    ids = call.data.get("entity_id")
    ids = [ids] if isinstance(ids, str) else list(ids or [])
    if not ids:
        raise HomeAssistantError("Choose a camera")
    user = None
    uid = getattr(getattr(call, "context", None), "user_id", None)
    if uid:
        user = await hass.auth.async_get_user(uid)
    moved = []
    for eid in ids:
        control = control_for(hass, eid) or (eid if hass.states.get(eid) is None and eid in onvif_controls(hass) else None)   # step 410
        if uid and not (sees_cameras(hass, user) and _may(hass, user, eid, control)):   # 1.0.30: as the pad (ws_ptz)
            raise Unauthorized()
        info = ptz_info(hass, control or eid)
        if not info.get("ptz"):
            raise HomeAssistantError("%s cannot move" % eid)
        try:
            if kind == "preset":
                token = preset_token(info, call.data.get("preset"))
                if token is None:
                    raise ValueError("Unknown preset")
                data = ptz_call(info, "preset", preset=token)
            else:
                direction = str(call.data.get("direction") or "")
                data = ptz_call(info, "stop") if direction == "stop" else apply_flips(hass, control or eid, ptz_call(
                    info, "move", direction, str(call.data.get("step") or "medium"), speed=speed(hass, control or eid)))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        ok, detail = await async_move(hass, control or eid, data, view=eid, action="ptz " + kind)   # step 410
        if not ok:
            raise HomeAssistantError("The camera did not move: %s" % (detail or "no answer"))
        moved.append(eid)
    return {"moved": moved}


async def _svc_raw(hass: HomeAssistant, call) -> None:
    """Step 410: jarvis.camera_ptz_raw {entity_id, move_mode, ...onvif.ptz fields}: the actuation seam's way to move a control camera
    whose camera entity is switched off (the onvif.ptz service needs the entity). Same permission rule as jarvis.camera_move."""
    from homeassistant.exceptions import HomeAssistantError, Unauthorized
    data = dict(call.data)
    eid = data.pop("entity_id", None)
    if isinstance(eid, (list, tuple)):
        eid = eid[0] if len(eid) == 1 else None
    control = control_for(hass, eid) or (eid if isinstance(eid, str) and hass.states.get(eid) is None
                                         and eid in onvif_controls(hass) else None)
    if not control:
        raise HomeAssistantError("Choose a camera that can move")
    uid = getattr(getattr(call, "context", None), "user_id", None)
    if uid:
        user = await hass.auth.async_get_user(uid)
        if not (sees_cameras(hass, user) and _may(hass, user, eid, control)):   # 1.0.30: as the pad (ws_ptz)
            raise Unauthorized()
    await device_ptz(hass, control, data)


async def async_setup(hass: HomeAssistant, entry) -> None:
    """Registers the commands once, and the step 268 services (nothing else runs: the pad only asks when a camera is shown)."""
    if not hass.data.get(_REGISTERED):
        hass.data[_REGISTERED] = True
        websocket_api.async_register_command(hass, ws_ptz_info)
        websocket_api.async_register_command(hass, ws_ptz)
        websocket_api.async_register_command(hass, ws_ptz_flip)   # step 149
        websocket_api.async_register_command(hass, ws_pad_map)   # step 370
    from homeassistant.core import SupportsResponse
    async def camera_move(call):
        return await _svc_move(hass, call, "move")

    async def camera_preset(call):
        return await _svc_move(hass, call, "preset")

    async def camera_ptz_raw(call):   # step 410
        await _svc_raw(hass, call)
    if not hass.services.has_service("jarvis", "camera_move"):
        hass.services.async_register("jarvis", "camera_move", camera_move, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA),
                                     supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service("jarvis", "camera_preset"):
        hass.services.async_register("jarvis", "camera_preset", camera_preset, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA),
                                     supports_response=SupportsResponse.OPTIONAL)

    if not hass.services.has_service("jarvis", "camera_ptz_raw"):   # step 410
        hass.services.async_register("jarvis", "camera_ptz_raw", camera_ptz_raw, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA))
    try:   # step 410: the twin -> control map is read at once, then every 5 minutes (the go2rtc relays are asked, never a camera)
        from datetime import timedelta
        from homeassistant.helpers.event import async_track_time_interval

        async def _refresh(_now=None):
            try:
                await async_refresh_map(hass)
            except Exception:  # noqa: BLE001
                pass
        hass.async_create_task(_refresh())
        entry.async_on_unload(async_track_time_interval(hass, _refresh, timedelta(minutes=5)))
    except Exception:  # noqa: BLE001
        pass

    def _gone():
        for name in ("camera_move", "camera_preset", "camera_ptz_raw"):
            try:
                hass.services.async_remove("jarvis", name)
            except Exception:  # noqa: BLE001
                pass
    try:
        entry.async_on_unload(_gone)
    except Exception:  # noqa: BLE001
        pass


# ---- step 209: does a camera have controls (Camera Watch orders its tabs: without controls left, with controls right)
_CONTROL_WORDS = re.compile(r"(?:^|[._\s-])(?:ptz|pan|tilt|patrol|preset|move[_\s-]?(?:left|right|up|down)|(?:left|right|up|down)[_\s-]?move"
                            r"|rotate|zoom[_\s-]?(?:in|out))(?:$|[._\s-])", re.I)


def has_controls(hass: HomeAssistant, entity_id: str) -> bool:
    """A camera that can be moved: an ONVIF camera with a PTZ configuration (ptz_info), or a camera whose device has a button,
    select or number for pan / tilt / move / patrol / preset (vendor integrations such as Tapo or Reolink expose those). Read
    live from the registries; nothing by name of a camera. False when nothing says it can move."""
    try:
        if ptz_info(hass, entity_id).get("ptz") or control_for(hass, entity_id):   # step 410: or the twin of a control camera
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        entry = reg.async_get(entity_id)
        did = getattr(entry, "device_id", None) if entry is not None else None
        if not did:
            return False
        for e in list(reg.entities.values()):
            if getattr(e, "device_id", None) != did or getattr(e, "disabled_by", None):
                continue
            eid = str(getattr(e, "entity_id", ""))
            if eid.split(".", 1)[0] not in ("button", "select", "number"):
                continue
            words = " ".join(str(x or "") for x in (eid.split(".", 1)[-1], getattr(e, "original_name", None),
                                                     getattr(e, "translation_key", None)))
            if _CONTROL_WORDS.search(words):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False
