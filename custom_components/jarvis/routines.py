"""
JARVIS — House routines (sleep / wake / away / home).

Each routine is a sequence of service calls that JARVIS orchestrates and
narrates. Configurable at runtime — users can override any step via
/config/jarvis_routines.yaml.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import yaml

from homeassistant.core import HomeAssistant, ServiceCall

from .paths import config_path_str
from .tts_helper import async_announce

_LOGGER = logging.getLogger(__name__)

ROUTINE_FILE = config_path_str("jarvis_routines.yaml")

# Sensible defaults — user can override by creating /config/jarvis_routines.yaml
DEFAULT_ROUTINES: dict[str, list[dict]] = {
    "goodnight": [
        {"service": "light.turn_off", "target": {"entity_id": "all"}, "announce": "Turning off lights, {honorific}."},
        {"service": "lock.lock",      "target": {"locks": "all"},     "announce": "Locking up."},
        {"service": "cover.close_cover", "target": {"device_class": "shade"}, "announce": "Closing the shades."},
        # Scene for final state — users should define scene.nighttime or similar
        {"service": "scene.turn_on",  "data": {"entity_id": "scene.nighttime"}, "optional": True},
        {"announce": "{unlocked}Goodnight, {honorific}."},
    ],
    "goodmorning": [
        {"service": "cover.open_cover", "target": {"device_class": "shade"}, "announce": "Opening the shades, {honorific}."},
        {"service": "scene.turn_on",    "data": {"entity_id": "scene.morning"}, "optional": True},
        {"announce": "Good morning, {honorific}. I hope you slept well."},
    ],
    "leaving": [
        {"service": "light.turn_off",  "target": {"entity_id": "all"}, "announce": "Shutting everything down, {honorific}."},
        {"service": "climate.set_preset_mode", "data": {"preset_mode": "eco"}, "target": {"entity_id": "all"}, "optional": True},
        {"service": "lock.lock",       "target": {"locks": "all"}},
        {"announce": "{locked}Have a good one, {honorific}."},
    ],
    "arriving": [
        {"service": "scene.turn_on",  "data": {"entity_id": "scene.welcome"}, "optional": True, "announce": "Welcome home, {honorific}."},
        {"service": "climate.set_preset_mode", "data": {"preset_mode": "home"}, "target": {"entity_id": "all"}, "optional": True},
    ],
}


LOCK_WAIT = 10   # seconds a lock gets to report that it is locked


def _live_target(hass: HomeAssistant, domain: str, target):
    """jh-routine-target-792: Home Assistant has no target for a device class or for "every lock". {"device_class": ...} and
    {"locks": "all"} (without the settings of a device, such as a child lock) become the entities the home has now; None when it
    has none. Any other target is returned as it is."""
    if not isinstance(target, dict):
        return target
    if set(target) == {"device_class"}:
        want = target["device_class"]
        want = [want] if isinstance(want, str) else list(want or [])
        ids = [s.entity_id for s in hass.states.async_all(domain) if s.attributes.get("device_class") in want]
    elif domain == "lock" and target == {"locks": "all"}:
        from .cognitive_core import _jh_is_setting
        ids = [s.entity_id for s in hass.states.async_all("lock") if not _jh_is_setting(hass, s.entity_id)]
    else:
        return target
    return {"entity_id": ids} if ids else None


async def _lock_words(hass: HomeAssistant, ids: list[str]) -> dict:
    """What may be said about the locks a routine locked, read from their states: {locked} and {unlocked} in an announcement."""
    def _open():
        return [s for s in map(hass.states.get, ids) if s is not None and s.state != "locked"]
    for _ in range(LOCK_WAIT):
        if not any(s.state not in ("unavailable", "unknown", "jammed") for s in _open()):
            break
        await asyncio.sleep(1)
    left = [str(s.attributes.get("friendly_name") or s.entity_id) for s in _open()]
    if left:
        warn = f"I could not confirm that {' and '.join(left)} {'is' if len(left) == 1 else 'are'} locked. "
        return {"locked": warn, "unlocked": warn}
    return {"locked": "Locked up. " if ids else "", "unlocked": ""}


def _load_routines() -> dict[str, list[dict]]:
    """Load user routines from file if present, else use defaults."""
    if os.path.exists(ROUTINE_FILE):
        try:
            with open(ROUTINE_FILE) as f:
                user_routines = yaml.safe_load(f) or {}
            if isinstance(user_routines, dict):
                merged = {**DEFAULT_ROUTINES, **user_routines}
                _LOGGER.debug("JARVIS: loaded %d user routines", len(user_routines))
                return merged
        except Exception as exc:
            _LOGGER.warning("JARVIS: could not parse %s: %s", ROUTINE_FILE, exc)
    return DEFAULT_ROUTINES


async def async_run_routine(
    hass: HomeAssistant,
    call: ServiceCall,
    honorific: str,
    tts_entity: str | None,
    speakers: list[str],
) -> dict:
    """
    Service: jarvis.routine
    Run a named routine by iterating through its steps.
    """
    name: str = call.data["name"].lower().strip()
    routines = await hass.async_add_executor_job(_load_routines)

    if name not in routines:
        _LOGGER.warning("JARVIS: unknown routine '%s'", name)
        msg = f"I don't know a routine called {name}, {honorific}."
        await async_announce(hass, msg, tts_entity, speakers)
        return {"success": False, "error": "unknown_routine"}

    steps = routines[name]
    _LOGGER.info("JARVIS: running routine '%s' (%d steps)", name, len(steps))

    errors = []
    executed = 0
    locks: list[str] = []
    for step in steps:
        try:
            service = step.get("service")
            target = step.get("target") or None
            if service and target:
                target = _live_target(hass, service.split(".", 1)[0], target)
                if target is None:
                    _LOGGER.debug("JARVIS: routine step %s left out: the home has nothing for it", service)
                    continue
                if step["target"] == {"locks": "all"}:
                    locks = target["entity_id"]

            # Announce, if present
            announce_text = step.get("announce")
            if announce_text:
                words = await _lock_words(hass, locks) if "locked}" in announce_text else {}
                text = announce_text.format(honorific=honorific, **words)
                await async_announce(hass, text, tts_entity, speakers)

            # Service call, if present
            if service:
                domain, svc = service.split(".", 1)
                data = step.get("data", {})
                try:   # Jarvis Home patch (2026-11-15): a routine never switches a manual heater
                    from .local_engine import jh_strip_manual
                    data, target, _jh_skip = jh_strip_manual(hass, domain, svc, data, target)
                    if domain == "onvif" and svc == "ptz":   # jh-r12-flips (review round 12): the camera's own direction
                        from .camera_ptz import apply_flips as _jh_af
                        _jh_tid = (data or {}).get("entity_id") or (target or {}).get("entity_id") if isinstance(target, dict) else (data or {}).get("entity_id")
                        data = _jh_af(hass, _jh_tid, data)
                except Exception:   # review round 8 (jh-r8-routine): a step whose check cannot run is not run
                    _jh_skip = "JARVIS could not check whether it would switch a manual heater"
                if _jh_skip:
                    _LOGGER.info("JARVIS: routine step %s skipped: %s", service, _jh_skip)
                    errors.append(f"{service}: skipped, {_jh_skip}")
                    continue
                try:
                    try:   # jh-identity-187: a routine step is done by the JARVIS user (attribution; the asker's rights decide)
                        from . import jarvis_identity as _jh_id187
                        _jh_c187 = await _jh_id187.act_context(hass, domain, svc, {**(data or {}), **(target or {})},
                                                               _jh_id187.current_asker(), None)
                    except Exception:  # noqa: BLE001
                        _jh_c187 = None
                    await hass.services.async_call(domain, svc, data, target=target, blocking=True, context=_jh_c187)
                    executed += 1
                except Exception as exc:
                    if step.get("optional"):
                        _LOGGER.debug("JARVIS: optional step '%s' skipped: %s", service, exc)
                    else:
                        _LOGGER.warning("JARVIS: step '%s' failed: %s", service, exc)
                        errors.append(f"{service}: {exc}")
        except Exception as exc:
            _LOGGER.warning("JARVIS: routine step error: %s", exc)
            errors.append(str(exc))

    return {
        "success": not errors,
        "routine": name,
        "steps_executed": executed,
        "errors": errors,
    }


def list_routines() -> list[str]:
    """Return names of available routines."""
    return list(_load_routines().keys())
