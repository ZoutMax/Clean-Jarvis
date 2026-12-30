"""Clean Jarvis step 734: switching off and a steady colour for OpenRGB lights whose device ignores the "Direct" mode.

Home Assistant's OpenRGB integration switches a light without an "Off" mode off by writing black in the device's "Direct" mode, and
shows a steady colour there too. Some devices take every other mode over the OpenRGB SDK server but never apply "Direct": nothing
happens and no error is raised. So after a light call on such a light the state is compared with what was asked; only when it did
not take, the same is applied once in the device's "Static" mode through the SDK.

The look comes the moment the light's own turn_on or turn_off ends (step 736: the entity's two methods are wrapped at the first call
on it), succeeded or not; DELAY seconds after the call it comes anyway, for a light whose entity object cannot be reached. The
integration writes no state after a command the device ignored, so nothing else tells when it is done.

A light that once needed the help is served directly from then on (step 737): off and steady colours go to its "Static" mode at
once and the integration's own attempt, which showed a wrong colour for a second while it waited for the device to confirm "Direct",
is skipped; the integration is then asked to read the device again, so its state follows. Effects and a plain "on" still go through
the integration. Learned per run: the first such call after a restart still goes the long way once.

Nothing is configured: the lights are those of the entity registry's "openrgb" platform, the server is the one of their config entry.
"""
from __future__ import annotations

import asyncio
import logging

from homeassistant.core import callback

_LOGGER = logging.getLogger(__name__)

PLATFORM = "openrgb"
SERVICES = ("turn_off", "turn_on", "toggle")
DELAY = 4         # seconds: the look of last resort, well after the integration's own command and readback
TIMEOUT = 10      # seconds for the SDK
TOLERANCE = 10    # per channel, of two colours at full brightness
CLIENT = "JARVIS"
_NO_STATIC: set = set()   # devices already told about
_SERVED: set = set()      # entity ids whose device was seen to ignore "Direct": served in Static from then on (step 737)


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


def colour_of(asked: tuple, state) -> tuple:
    """What was asked as the device shows it: black for off, else the colour at the brightness asked, the state's, or full."""
    kind, rgb, brightness = asked
    if kind == "off":
        return (0, 0, 0)
    if brightness is None:
        brightness = (state.attributes.get("brightness") if state is not None else None) or 255
    return tuple(int(c * brightness / 255) for c in rgb)


def wanted_colour(asked: tuple, state):
    """The colour to write when the state does not show what was asked, else None."""
    kind, rgb, _brightness = asked
    if state is None or state.state not in ("on", "off"):   # gone or not reachable: nothing to write to
        return None
    if kind == "off":
        return (0, 0, 0) if state.state == "on" else None
    shown = state.attributes.get("rgb_color")
    if state.state == "on" and shown and all(abs(a - b) <= TOLERANCE for a, b in zip(_full(shown), _full(rgb))):
        return None
    return colour_of(asked, state)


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


def light_entity(hass, entity_id: str):
    """The light's entity object, when the light platform has it."""
    try:
        return hass.data["entity_components"]["light"].get_entity(entity_id)
    except (KeyError, AttributeError, TypeError):
        return None


def wrap(hass, entry, entity, pending: dict) -> list:
    """The entity's turn_on and turn_off looked at the moment they end (step 736): the integration's own command is done then,
    succeeded or not, so the look comes as soon as it can instead of DELAY seconds later. Returns what undoes it."""
    undo = []
    for name, service in (("async_turn_on", "turn_on"), ("async_turn_off", "turn_off")):
        original = getattr(entity, name, None)
        if original is None or getattr(original, "_jh_orgb736", False):
            continue

        async def wrapped(*args, _original=original, _service=service, **kwargs):
            state = hass.states.get(entry.entity_id)   # before the command, which "toggle" became
            # What the CALL asked (from the bus, kept by on_call), not what reached the method: Home Assistant drops the colour
            # from the arguments while the light is in an effect, which is just when the device needs the help.
            cancel, asked = pending.pop(entry.entity_id, (None, None))
            if cancel:
                cancel()
            if asked is None:
                asked = request(_service, kwargs, state is not None and state.state == "on")
            if asked and entry.entity_id in _SERVED and await async_serve(hass, entry, entity, asked, state):
                return None   # step 737: done in Static at once, the integration's own attempt skipped
            try:
                return await _original(*args, **kwargs)
            finally:
                if asked:
                    hass.async_create_task(async_check(hass, entry, asked))

        wrapped._jh_orgb736 = True   # type: ignore[attr-defined]
        setattr(entity, name, wrapped)
        undo.append(lambda e=entity, n=name, o=original: setattr(e, n, o))
    return undo


async def async_check(hass, entry, asked: tuple) -> None:
    """One look at one light, once the call is over."""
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
            _SERVED.add(entry.entity_id)   # from now on served in Static at once (step 737)
            _LOGGER.info("JARVIS: %s did not take the call, applied %s in its Static mode", entry.entity_id,
                         "off" if asked[0] == "off" else "the colour")
    except Exception as exc:  # noqa: BLE001 - the light stays as Home Assistant left it
        _LOGGER.debug("JARVIS: OpenRGB fallback for %s not done: %s", entry.entity_id, type(exc).__name__)


async def async_serve(hass, entry, entity, asked: tuple, state) -> bool:
    """Step 737: off or a steady colour written in the device's Static mode instead of the integration's attempt, then the
    integration asked to read the device again. False when it could not be done, so the integration's own method runs."""
    try:
        config = hass.config_entries.async_get_entry(entry.config_entry_id)
        if config is None:
            return False
        from homeassistant.helpers import device_registry as dr
        device = dr.async_get(hass).async_get(entry.device_id) if entry.device_id else None
        done = await asyncio.wait_for(hass.async_add_executor_job(
            apply_static, config.data["host"], config.data["port"], getattr(device, "name", None), colour_of(asked, state)),
            TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - then the integration does its own thing
        _LOGGER.debug("JARVIS: OpenRGB light %s not served: %s", entry.entity_id, type(exc).__name__)
        return False
    if not done:
        return False
    try:   # the integration's state follows its own readback of the device
        refresh = getattr(getattr(entity, "coordinator", None), "async_refresh", None)
        if refresh is not None:
            await refresh()
        else:
            await entity.async_update_ha_state(True)
    except Exception as exc:  # noqa: BLE001 - the device is right; the state catches up at the next poll
        _LOGGER.debug("JARVIS: OpenRGB light %s served, readback not done: %s", entry.entity_id, type(exc).__name__)
    return True


def register(hass):
    """Listen to the light calls. Returns what ends it, for the entry's unload."""
    from homeassistant.helpers.event import async_call_later
    pending: dict = {}   # entity id -> (cancel of its waiting look of last resort, what was asked); the call's end or a newer
    unwrap: list = []    # call replaces it. unwrap: what puts the wrapped entity methods back.

    def later(entry, asked):
        async def check(_now):
            pending.pop(entry.entity_id, None)
            await async_check(hass, entry, asked)
        return async_call_later(hass, DELAY, check)

    @callback   # runs as the call is made, before the light handles it: the state is still the one before it, which "toggle" needs
    def on_call(event) -> None:
        try:
            call = event.data
            if call.get("domain") != "light" or call.get("service") not in SERVICES:
                return
            data = call.get("service_data") or {}
            for entry in targets(hass, data):
                cancel, _asked = pending.pop(entry.entity_id, (None, None))
                if cancel:
                    cancel()
                entity = light_entity(hass, entry.entity_id)
                if entity is not None:
                    unwrap.extend(wrap(hass, entry, entity, pending))   # from this call on, the look comes as the command ends
                state = hass.states.get(entry.entity_id)
                asked = request(call["service"], data, state is not None and state.state == "on")
                if asked:
                    pending[entry.entity_id] = (later(entry, asked), asked)
        except Exception as exc:  # noqa: BLE001 - never in the way of a light call
            _LOGGER.debug("JARVIS: OpenRGB fallback skipped a call: %s", type(exc).__name__)

    unlisten = hass.bus.async_listen("call_service", on_call)

    def stop() -> None:
        unlisten()
        while pending:
            pending.popitem()[1][0]()
        while unwrap:
            unwrap.pop()()

    return stop
