"""Clean Jarvis: two lamp fixes of the optional "Tuya lamp clean-up" (step 553, jh_opt_tuya). Only with Tuya Local.

While the clean-up is on:
  * Effect "Off" returns a lamp to the colour or white it had before the effect. Tuya Local keeps a lamp's effect (Scene) in the
    same setting as its colour mode, so turning the effect off has to pick a mode, and Tuya Local always picks the first one,
    which is white. Each lamp's last real mode is remembered while it is shown and used for Effect "Off". A colour or white
    asked for while a scene plays is sent together with its mode, so the lamp really leaves the scene.
  * A lamp that drops off the home network is controlled through the Tuya cloud until it is back, when the official Tuya
    integration knows the same device: it stays available and takes on, off, brightness and colour through the official
    integration's own light code; its state is shown from the cloud meanwhile. Nothing is added to Home Assistant (that code is
    used without registering an entity). Effects need the local connection.

No Tuya Local file is changed: its light class is wrapped once while Home Assistant runs, so a Tuya Local update keeps working.
When either integration changes shape, nothing is wrapped (a warning says so) and the lamps behave as before. With the clean-up
off, every wrapped call goes straight to Tuya Local's own code. Nothing is hard-coded about any lamp.
"""
from __future__ import annotations

import logging
import sys

_LOGGER = logging.getLogger(__name__)
MODULE = "custom_components.tuya_local.light"
TUYA = "homeassistant.components.tuya"   # the official integration, used only when it is set up
MARK_EFFECT = "_jh_effect_off"       # also set by an owner's own copy of these fixes: a class is never wrapped twice
MARK_CLOUD = "_jh_cloud_backup"
EFFECT_OFF = "off"
_STATE = {"on": False}
_SHADOWS: dict = {}                  # tuya device id -> the official integration's light code for that device


def set_active(on: bool) -> None:
    """The clean-up switch: off = the wrapped calls do exactly what Tuya Local does."""
    _STATE["on"] = bool(on)
    if not on:
        _SHADOWS.clear()


def active() -> bool:
    return _STATE["on"]


def install(module=None) -> dict:
    """Wrap TuyaLocalLight once. Returns which of the two fixes are in place."""
    module = module or sys.modules.get(MODULE)
    cls = getattr(module, "TuyaLocalLight", None) if module else None
    if cls is None:
        return {"cloud": False, "effect": False}   # no Tuya Local lamps loaded
    return {"cloud": _install_cloud(cls), "effect": _install_effect(cls)}


# ---- Effect "Off" ----------------------------------------------------------------------------------------------------------

def _wanted_mode(params) -> str | None:
    return ("hs" if "hs_color" in params else "color_temp" if "color_temp_kelvin" in params
            else "white" if "white" in params else None)


def _install_effect(cls) -> bool:
    if getattr(cls, MARK_EFFECT, False):
        return True
    mode_prop, raw_prop = cls.__dict__.get("color_mode"), cls.__dict__.get("raw_color_mode")
    effect_prop, turn_on = cls.__dict__.get("effect"), cls.__dict__.get("async_turn_on")
    if not (isinstance(mode_prop, property) and isinstance(raw_prop, property) and isinstance(effect_prop, property)
            and callable(turn_on)):
        _LOGGER.warning("JARVIS Tuya clean-up: Tuya Local changed, Effect Off keeps Tuya Local's own choice (white)")
        return False

    def color_mode(self):
        mode = mode_prop.fget(self)
        try:
            if raw_prop.fget(self):   # a real mode, not an effect such as Scene
                self._jh_last_mode = mode
        except Exception:  # noqa: BLE001 - never break the lamp's state
            pass
        return mode

    def in_effect(self, mode) -> bool:
        """True when this lamp plays an effect kept in its colour mode setting and `mode` is one of its real modes."""
        modes = getattr(self, "_color_mode_dps", None)
        return bool(mode and modes is not None and getattr(self, "_effect_dps", None) is None
                    and effect_prop.fget(self) not in (None, EFFECT_OFF) and mode in modes.values(self._device))

    async def async_turn_on(self, **params):
        if active():
            try:
                # Tuya Local sets a mode that is given as the effect, in the same command as the colour
                mode = (getattr(self, "_jh_last_mode", None) if params.get("effect") == EFFECT_OFF
                        else _wanted_mode(params) if "effect" not in params else None)
                if in_effect(self, mode):
                    params = {**params, "effect": mode}
            except Exception:  # noqa: BLE001
                _LOGGER.debug("JARVIS Tuya clean-up: kept Tuya Local's own handling", exc_info=True)
        return await turn_on(self, **params)

    color_mode.__doc__ = mode_prop.fget.__doc__
    async_turn_on.__doc__ = turn_on.__doc__
    cls.color_mode = property(color_mode)
    cls.async_turn_on = async_turn_on
    setattr(cls, MARK_EFFECT, True)
    return True


# ---- cloud backup ----------------------------------------------------------------------------------------------------------

def _manager(hass):
    for entry in hass.config_entries.async_entries("tuya"):
        manager = getattr(getattr(entry, "runtime_data", None), "manager", None)
        if manager is not None:
            return manager
    return None


def _cloud_device(hass, dev_id):
    return (getattr(_manager(hass), "device_map", None) or {}).get(dev_id)


def _make_shadow(hass, dev_id):
    """The official Tuya light for this device, not registered in Home Assistant, only used to read and send."""
    manager = _manager(hass)
    device = (getattr(manager, "device_map", None) or {}).get(dev_id) if manager else None
    if device is None:
        return None
    tuya_light = sys.modules.get(TUYA + ".light")   # loaded whenever the official integration has lamps; never imported here
    if tuya_light is None:
        return None
    for desc in tuya_light.LIGHTS.get(device.category, ()):
        definition = tuya_light.get_default_definition(
            device, switch_dpcode=desc.key, brightness_dpcode=desc.brightness, brightness_max_dpcode=desc.brightness_max,
            brightness_min_dpcode=desc.brightness_min, color_data_dpcode=desc.color_data, color_mode_dpcode=desc.color_mode,
            color_temp_dpcode=desc.color_temp, fallback_color_data_mode=desc.fallback_color_data_mode)
        if definition:
            shadow = tuya_light.TuyaLightEntity(device, manager, desc, definition)
            shadow.hass = hass
            return shadow
    return None


def shadow_of(light):
    """The cloud stand-in of a Tuya Local lamp, or None. A device the cloud does not know is asked again next time."""
    dev_id = getattr(getattr(light, "_device", None), "dev_id", None)
    hass = getattr(light, "hass", None)
    if not dev_id or hass is None:
        return None
    shadow = _SHADOWS.get(dev_id)
    if shadow is None or shadow.device is not _cloud_device(hass, dev_id):
        try:
            shadow = _make_shadow(hass, dev_id)
        except Exception:  # noqa: BLE001 - the official integration changed shape: no stand-in
            _LOGGER.debug("JARVIS Tuya clean-up: no cloud light for a lamp", exc_info=True)
            shadow = None
        if shadow is None:
            _SHADOWS.pop(dev_id, None)
            return None
        _SHADOWS[dev_id] = shadow
    return shadow


def _install_cloud(cls) -> bool:
    if getattr(cls, MARK_CLOUD, False):
        return True
    names = ("available", "is_on", "brightness", "hs_color")
    props = {name: getattr(cls, name, None) for name in names}
    original_on, original_off = getattr(cls, "async_turn_on", None), getattr(cls, "async_turn_off", None)
    if not (all(isinstance(p, property) for p in props.values()) and callable(original_on) and callable(original_off)):
        _LOGGER.warning("JARVIS Tuya clean-up: Tuya Local changed, no cloud control for lamps off the home network")
        return False
    local_up = props["available"].fget

    def follow_cloud(self) -> None:
        """Show the cloud's reports while this lamp stands in (registered once per lamp)."""
        if getattr(self, "_jh_cloud_unsub", None) is not None:
            return
        signal = sys.modules[TUYA + ".const"].TUYA_HA_SIGNAL_UPDATE_ENTITY
        from homeassistant.core import callback
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        @callback   # runs in the event loop; a plain function would run in a worker thread
        def changed(*_args) -> None:
            if self.hass is not None and active() and not local_up(self):
                self.async_write_ha_state()
        self._jh_cloud_unsub = async_dispatcher_connect(
            self.hass, f"{signal}_{self._device.dev_id}", changed)
        self.async_on_remove(self._jh_cloud_unsub)

    def standing_in(self):
        """The cloud stand-in while the local connection is gone and the cloud has the lamp online, else None."""
        if not active():
            return None
        try:
            if local_up(self):
                return None
            shadow = shadow_of(self)
            if shadow is None or not shadow.device.online:
                return None
            follow_cloud(self)
            return shadow
        except Exception:  # noqa: BLE001
            _LOGGER.debug("JARVIS Tuya clean-up: kept Tuya Local's state", exc_info=True)
            return None

    def make_prop(name):
        original = props[name].fget

        def getter(self):
            shadow = standing_in(self)
            if shadow is None:
                return original(self)
            return True if name == "available" else getattr(shadow, name)
        getter.__doc__ = original.__doc__
        return property(getter)

    async def async_turn_on(self, **params):
        shadow = standing_in(self)
        if shadow is None:
            return await original_on(self, **params)
        params = {k: v for k, v in params.items() if k != "effect"}   # effects need the local connection
        _LOGGER.info("%s is off the home network: sent through the Tuya cloud", self.entity_id)
        await shadow.async_turn_on(**params)

    async def async_turn_off(self, **params):
        shadow = standing_in(self)
        if shadow is None:
            return await original_off(self, **params)
        _LOGGER.info("%s is off the home network: sent through the Tuya cloud", self.entity_id)
        await shadow.async_turn_off(**params)

    for name in names:
        setattr(cls, name, make_prop(name))
    async_turn_on.__doc__, async_turn_off.__doc__ = original_on.__doc__, original_off.__doc__
    cls.async_turn_on, cls.async_turn_off = async_turn_on, async_turn_off
    setattr(cls, MARK_CLOUD, True)
    return True
