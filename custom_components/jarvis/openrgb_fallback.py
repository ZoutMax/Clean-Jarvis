"""Clean Jarvis step 734: switching off and a steady colour for OpenRGB lights whose device ignores the "Direct" mode.

Home Assistant's OpenRGB integration switches a light without an "Off" mode off by writing black in the device's "Direct" mode, and
shows a steady colour there too. Some devices take every other mode over the OpenRGB SDK server but never apply "Direct": nothing
happens and no error is raised. So a few seconds after a light call on such a light the state is compared with what was asked; only
when it did not take, the same is applied once in the device's "Static" mode through the SDK.

Nothing is configured: the lights are those of the entity registry's "openrgb" platform, the server is the one of their config entry.
"""
from __future__ import annotations

import asyncio
import logging

from homeassistant.core import callback

_LOGGER = logging.getLogger(__name__)

PLATFORM = "openrgb"
SERVICES = ("turn_off", "turn_on", "toggle")
DELAY = 4         # seconds: the integration reads the device again right after its own command
TIMEOUT = 10      # seconds for the SDK
TOLERANCE = 10    # per channel, of two colours at full brightness
CLIENT = "JARVIS"
_NO_STATIC: set = set()   # devices already told about


def _list(value) -> list:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def targets(hass, data: dict) -> list:
    """The registry entries of the OpenRGB lights a light call is aimed at: by entity, device, area, floor or label."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    ids = []
    for value in _list(data.get("entity_id")):
        ids += [p.strip().lower() for p in str(value).split(",")]
    devices, areas = _list(data.get("device_id")), _list(data.get("area_id"))
    floors, labels = _list(data.get("floor_id")), _list(data.get("label_id"))
    if not (ids or devices or areas or floors or labels):
        return []
    found = []
    for entry in list(er.async_get(hass).entities.values()):
        if entry.platform != PLATFORM or not entry.entity_id.startswith("light.") or getattr(entry, "disabled_by", None):
            continue
        hit = "all" in ids or entry.entity_id in ids or entry.device_id in devices
        if not hit and (areas or floors or labels):
            device = dr.async_get(hass).async_get(entry.device_id) if entry.device_id else None
            area_id = getattr(entry, "area_id", None) or getattr(device, "area_id", None)
            area = ar.async_get(hass).async_get_area(area_id) if area_id and (floors or labels) else None
            marks = set()
            for item in (entry, device, area):
                marks |= set(getattr(item, "labels", None) or ())
            hit = area_id in areas or getattr(area, "floor_id", None) in floors and bool(floors) or bool(marks & set(labels))
        if hit:
            found.append(entry)
    return found


def _full(rgb) -> tuple:
    """The colour at full brightness, as Home Assistant shows an OpenRGB light's colour."""
    top = max(rgb)
    return tuple(round(c * 255 / top) for c in rgb) if top else (0, 0, 0)


def request(service: str, data: dict, was_on: bool):
    """What the call asks that the device may not have done: ("off", None, None), ("colour", rgb, brightness or None), else None."""
    if service == "turn_off" or (service == "toggle" and was_on):
        return ("off", None, None)
    if data.get("effect") not in (None, "off"):
        return None
    try:
        rgb = tuple(max(0, min(255, int(c))) for c in data["rgb_color"])
        if len(rgb) != 3:
            return None
        brightness = data.get("brightness")
        if brightness is None and data.get("brightness_pct") is not None:
            brightness = round(float(data["brightness_pct"]) * 255 / 100)
        brightness = None if brightness is None else max(0, min(255, int(brightness)))
    except (KeyError, TypeError, ValueError):
        return None
    if brightness == 0 or not max(rgb):
        return ("off", None, None)
    return ("colour", rgb, brightness)


def wanted_colour(asked: tuple, state):
    """The colour to write when the state does not show what was asked, else None."""
    kind, rgb, brightness = asked
    if state is None or state.state not in ("on", "off"):   # gone or not reachable: nothing to write to
        return None
    if kind == "off":
        return (0, 0, 0) if state.state == "on" else None
    shown = state.attributes.get("rgb_color")
    if state.state == "on" and shown and all(abs(a - b) <= TOLERANCE for a, b in zip(_full(shown), _full(rgb))):
        return None
    if brightness is None:
        brightness = state.attributes.get("brightness") or 255
    return tuple(int(c * brightness / 255) for c in rgb)


def _pick(devices: list, name):
    """The SDK device of this Home Assistant device: the only one, else the one of that name (two of a name are numbered, as the
    integration does)."""
    if len(devices) == 1:
        return devices[0]
    named: dict = {}
    for device in sorted(devices, key=lambda d: d.id):
        named.setdefault(device.name, []).append(device)
    for label, group in named.items():
        for number, device in enumerate(group, 1):
            if name == (label if len(group) == 1 else f"{label} {number}"):
                return device
    return None


def apply_static(host: str, port: int, name, colour: tuple) -> bool:
    """Blocking: the device in its "Static" mode with this colour. False when there is nothing it could be applied to."""
    try:
        from openrgb import OpenRGBClient
        from openrgb.utils import RGBColor
    except Exception:  # noqa: BLE001 - no library, no OpenRGB integration to help
        return False
    client = OpenRGBClient(host, port, CLIENT)
    try:
        device = _pick(list(client.devices), name)
        if device is None:
            _LOGGER.debug("JARVIS: the OpenRGB server has no device that matches this light")
            return False
        mode = next((m for m in device.modes if m.name.lower() == "static"), None)
        if mode is None:
            if device.name not in _NO_STATIC:
                _NO_STATIC.add(device.name)
                _LOGGER.info("JARVIS: this OpenRGB device has no Static mode; switching off and steady colours stay with Home Assistant")
            return False
        own_colour(mode, RGBColor(*colour))
        device.set_mode(mode)
        device.set_color(RGBColor(*colour))
        return True
    finally:
        client.disconnect()


def own_colour(mode, colour) -> None:
    """The Static mode told to show OUR colour at full strength (step 735).

    OpenRGB reports a mode the way it last saw it on the device and sends that back with every change. A Static left on "random
    colour" (the device's own default, or an earlier client) makes some boards show their default colour whatever is written, and a
    lowered mode brightness would dim the colour a second time (it already carries the light's brightness). So: the mode's per-LED
    colour when it has one (else its mode-specific colour), and its highest brightness.
    """
    try:
        from openrgb.utils import ModeColors, ModeFlags
    except Exception:  # noqa: BLE001 - another SDK build: the mode stays as reported
        return
    flags = int(getattr(mode, "flags", 0) or 0)
    if flags & ModeFlags.HAS_PER_LED_COLOR:
        mode.color_mode = ModeColors.PER_LED
    elif flags & ModeFlags.HAS_MODE_SPECIFIC_COLOR:
        mode.color_mode = ModeColors.MODE_SPECIFIC
        mode.colors = [colour] * max(1, int(getattr(mode, "colors_min", 1) or 1))
    top = getattr(mode, "brightness_max", None)
    if flags & ModeFlags.HAS_BRIGHTNESS and top:
        mode.brightness = top


async def async_check(hass, entry, asked: tuple) -> None:
    """One look at one light, DELAY seconds after the call."""
    try:
        colour = wanted_colour(asked, hass.states.get(entry.entity_id))
        if colour is None:
            _LOGGER.debug("JARVIS: %s did what was asked, nothing to add", entry.entity_id)
            return
        config = hass.config_entries.async_get_entry(entry.config_entry_id)
        if config is None:
            return
        from homeassistant.helpers import device_registry as dr
        device = dr.async_get(hass).async_get(entry.device_id) if entry.device_id else None
        done = await asyncio.wait_for(hass.async_add_executor_job(
            apply_static, config.data["host"], config.data["port"], getattr(device, "name", None), colour), TIMEOUT)
        if done:
            _LOGGER.info("JARVIS: %s did not take the call, applied %s in its Static mode", entry.entity_id,
                         "off" if asked[0] == "off" else "the colour")
    except Exception as exc:  # noqa: BLE001 - the light stays as Home Assistant left it
        _LOGGER.debug("JARVIS: OpenRGB fallback for %s not done: %s", entry.entity_id, type(exc).__name__)


def register(hass):
    """Listen to the light calls. Returns what ends it, for the entry's unload."""
    from homeassistant.helpers.event import async_call_later
    pending: dict = {}   # entity id -> cancel of its waiting check; a newer call replaces it

    def later(entry, asked):
        async def check(_now):
            pending.pop(entry.entity_id, None)
            await async_check(hass, entry, asked)
        return async_call_later(hass, DELAY, check)

    @callback   # runs as the call is made: the state is still the one before it, which "toggle" needs
    def on_call(event) -> None:
        try:
            call = event.data
            if call.get("domain") != "light" or call.get("service") not in SERVICES:
                return
            data = call.get("service_data") or {}
            for entry in targets(hass, data):
                cancel = pending.pop(entry.entity_id, None)
                if cancel:
                    cancel()
                state = hass.states.get(entry.entity_id)
                asked = request(call["service"], data, state is not None and state.state == "on")
                if asked:
                    pending[entry.entity_id] = later(entry, asked)
        except Exception as exc:  # noqa: BLE001 - never in the way of a light call
            _LOGGER.debug("JARVIS: OpenRGB fallback skipped a call: %s", type(exc).__name__)

    unlisten = hass.bus.async_listen("call_service", on_call)

    def stop() -> None:
        unlisten()
        while pending:
            pending.popitem()[1]()

    return stop
