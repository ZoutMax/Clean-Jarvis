"""Clean Jarvis step 320 (round 1, 2026-11-22): Home Assistant's built-in Security page is for administrators only.

Home Assistant's own Security page (the sidebar entry "Security", /security) shows every door, window, tamper and camera of the
home. A non-admin only lost the sidebar entry (their own sidebar setting), but the address still opened it. The page is a Home
Assistant built-in panel, and Home Assistant lets an administrator make a panel "admin only" in its own panel settings (the
websocket command frontend/update_panel, which keeps the choice in the frontend's panel storage). This does the same once: when
nobody has chosen anything for that panel yet, "admin only" is stored exactly as that command stores it, and the sidebars are told.
A choice an administrator made (admin only on or off) is never touched, so switching it off again in Home Assistant stays off.
Home Assistant without that panel is left alone.
"""
from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)

PANELS_KEY = "frontend_panels"                  # homeassistant.components.frontend.DATA_PANELS
CONFIG_KEY = "frontend_panels_config"           # DATA_PANELS_CONFIG: what administrators chose per panel (persisted)
STORE_KEY = "frontend_panels_store"             # DATA_PANELS_STORE
PANELS_EVENT = "panels_updated"                 # EVENT_PANELS_UPDATED
SAVE_DELAY = 10                                 # PANELS_SAVE_DELAY
PANEL = "security"


def apply(hass) -> bool:
    """Stores "admin only" for the Security panel unless an administrator already chose. True when it was stored."""
    try:
        if PANEL not in (hass.data.get(PANELS_KEY) or {}):
            return False
        cfg, store = hass.data.get(CONFIG_KEY), hass.data.get(STORE_KEY)
        if not isinstance(cfg, dict) or store is None:
            return False
        entry = dict(cfg.get(PANEL) or {})
        if "require_admin" in entry:
            return False
        entry["require_admin"] = True
        cfg[PANEL] = entry
        store.async_delay_save(lambda: cfg, SAVE_DELAY)
        hass.bus.async_fire(PANELS_EVENT)
        return True
    except Exception as exc:  # noqa: BLE001 - never break JARVIS for a sidebar flag
        _LOGGER.warning("JARVIS: the Security page could not be made admin-only: %s", exc)
        return False


def async_setup(hass) -> None:
    """Applies now, again when Home Assistant has finished starting and once more a minute later (the panel and its storage come
    from Home Assistant's frontend, which may start after JARVIS; hass.is_running is already True while it is starting, so the
    started event is always listened to)."""
    apply(hass)
    try:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
        from homeassistant.core import callback

        @callback
        def _started(_e=None):   # jh-listener-536: apply() uses loop-only calls (async_fire, async_delay_save): a @callback, not a lambda
            apply(hass)

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)
    except Exception:  # noqa: BLE001
        pass
    try:
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_call_later

        @callback
        def _later(_now=None):   # jh-listener-536
            apply(hass)

        async_call_later(hass, 60, _later)
    except Exception:  # noqa: BLE001
        pass
