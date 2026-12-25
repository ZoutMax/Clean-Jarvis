"""Clean Jarvis step 694: the OUTSIDE ACCESS switch in the panel header can control a Home Assistant app (add-on) that carries the
household's tunnel, instead of the helper on a computer.

Optional: with no app chosen in the JARVIS settings (outside_access_app empty or "none") nothing here does anything and the switch
works exactly as before (the computer's helper, jarvis/pc_control). Nothing in this file names an app, a domain or a home.

  ON  = the app's start-at-boot setting is "auto", then the app is started
  OFF = the app's start-at-boot setting is "manual" FIRST, then the app is stopped (it stays off after a restart, an update or a
        watchdog: nothing here ever starts it again)
  Both are checked afterwards against what the Supervisor reports; a mismatch is an error, never a wrong ON / OFF.

Only handle(), reached from the administrators-only websocket command jarvis/pc_control (a tap on the switch), turns the app ON.
Reading the state, the 30-second poll and the entity are read-only. The app slug comes from the settings, never from the page.
The Supervisor is reached through Home Assistant's own Supervisor client (the hassio integration), never with a raw token.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone

_LOGGER = logging.getLogger(__name__)

KEY = "outside_access_app"
NONE = "none"
ENTITY = "binary_sensor.jarvis_outside_access"
POLL_S = 30
_TUNNEL = re.compile(r"cloudflare|tunnel", re.I)


def chosen(hass) -> str:
    """The app slug chosen in the JARVIS settings, "" when none (then everything stays as it was)."""
    try:
        from .directive_helper import get_entry
        from .jarvis_config import runtime_get
        slug = str(runtime_get(hass, get_entry(hass), KEY, "") or "").strip()
    except Exception:  # noqa: BLE001 - unreadable settings = no app
        return ""
    return "" if slug.lower() == NONE else slug


def supervised() -> bool:
    """True only under the Supervisor (the address Home Assistant itself checks)."""
    return bool(os.environ.get("SUPERVISOR"))


def _client(hass):
    from homeassistant.components.hassio import get_supervisor_client
    return get_supervisor_client(hass)


def _val(x):
    return getattr(x, "value", x)


async def installed_apps(hass) -> list[tuple[str, str]]:
    """[(slug, name)] of the installed apps, by name. [] when there is no Supervisor or it did not answer."""
    if not supervised():
        return []
    try:
        apps = await _client(hass).addons.list()
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS outside access: app list: %s", type(exc).__name__)
        return []
    out = [(str(a.slug), str(getattr(a, "name", "") or a.slug)) for a in apps if getattr(a, "slug", "")]
    return sorted(out, key=lambda t: t[1].lower())


async def select_options(hass, current: str = "") -> list[dict]:
    """Options for the settings dropdown, read live: "none" first, every installed app, and a stored slug that is no longer installed."""
    opts = [{"value": NONE, "label": "None (use the computer's helper)"}]
    seen = {NONE}
    for slug, name in await installed_apps(hass):
        opts.append({"value": slug, "label": "%s (%s)" % (name, slug)})
        seen.add(slug)
    cur = str(current or "").strip()
    if cur and cur not in seen:
        opts.append({"value": cur, "label": cur})
    return opts


async def get_app(hass, slug: str) -> dict:
    """What the Supervisor says now: {'on': running, 'boot': 'auto' | 'manual' | '', 'name': str}."""
    info = await _client(hass).addons.addon_info(slug)
    return {"on": str(_val(getattr(info, "state", ""))) == "started",
            "boot": str(_val(getattr(info, "boot", "")) or ""), "name": str(getattr(info, "name", "") or "")}


async def set_app(hass, slug: str, on: bool) -> dict:
    """The only place that turns the app on. OFF writes the 'manual' boot setting BEFORE stopping, so a failure half way still
    leaves it off after a restart. Raises RuntimeError when the Supervisor's own answer afterwards does not match."""
    from aiohasupervisor.models import AddonBoot, AddonsOptions
    addons = _client(hass).addons
    if on:
        await addons.set_addon_options(slug, AddonsOptions(boot=AddonBoot.AUTO))
        await addons.start_addon(slug)
    else:
        await addons.set_addon_options(slug, AddonsOptions(boot=AddonBoot.MANUAL))
        await addons.stop_addon(slug)
    res: dict = {}
    for i in range(4):
        res = await get_app(hass, slug)
        if res["on"] == on and res["boot"] == ("auto" if on else "manual"):
            return res
        if i < 3:
            await asyncio.sleep(1)
    raise RuntimeError("the app is not %s as asked" % ("on" if on else "off"))


def attrs(slug: str, boot: str = "", name: str = "") -> dict:
    """The attributes the panel switch (step 543) already looks for (jarvis_system + control naming a tunnel) plus the app slug."""
    return {"friendly_name": "Outside access", "jarvis_system": True, "group": "Services", "control": "tunnel",
            "device_class": "running", "supervisor_app": slug, "boot": boot, "app_name": name}


async def publish(hass) -> None:
    """Read-only: writes the entity from the app's real state. Never starts or stops anything. No app chosen (or no Supervisor) =
    no entity; a Supervisor that does not answer = 'unavailable' (the panel shows that, never a guessed ON / OFF)."""
    slug = chosen(hass)
    if not slug or not supervised():
        if hass.states.get(ENTITY) is not None:
            hass.states.async_remove(ENTITY)
        return
    try:
        s = await get_app(hass, slug)
        old = hass.states.get(ENTITY)
        # the SYSTEM tab calls a reading of more than 7 minutes old out of date: an unchanged state is written again every 4 minutes
        aged = old is not None and (datetime.now(timezone.utc) - old.last_updated) > timedelta(minutes=4)
        hass.states.async_set(ENTITY, "on" if s["on"] else "off", attrs(slug, s["boot"], s["name"]), force_update=aged)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS outside access: state: %s", type(exc).__name__)
        hass.states.async_set(ENTITY, "unavailable", attrs(slug))


def start(hass) -> None:
    """Called once at setup: the first read now, then every POLL_S seconds. The setting is read each time, so choosing or clearing the
    app in the settings takes effect without a restart."""
    if hass.data.get("jarvis_outside_app_poll"):
        return
    from homeassistant.helpers.event import async_track_time_interval

    async def _tick(_now=None):
        await publish(hass)

    hass.data["jarvis_outside_app_poll"] = async_track_time_interval(hass, _tick, timedelta(seconds=POLL_S))
    hass.async_create_task(publish(hass))


async def handle(hass, connection, msg: dict, st, name: str) -> bool:
    """Called by jarvis/pc_control (administrators only) for a tile that has a switch. True = answered here; False = not ours, the
    computer's helper handles it as before (always False while no app is chosen)."""
    slug = chosen(hass)
    if not slug:
        return False
    if st.attributes.get("supervisor_app") != slug:
        if _TUNNEL.search(name or ""):   # the computer's own tunnel entry: the chosen app now carries outside access
            connection.send_error(msg["id"], "app_managed", "Outside access is switched through the chosen app now.")
            return True
        return False
    on = msg["action"] == "start"
    user = getattr(connection, "user", None)
    if on and (user is None or not getattr(user, "is_admin", False) or getattr(user, "system_generated", False)):
        connection.send_error(msg["id"], "unauthorized", "Only an administrator can switch outside access on.")
        return True
    try:
        res = await set_app(hass, slug, on)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS outside access %s failed: %s", msg["action"], type(exc).__name__)
        await publish(hass)   # show what the Supervisor really says now
        connection.send_error(msg["id"], "unreachable", "Home Assistant could not switch the app.")
        return True
    await publish(hass)
    _LOGGER.info("JARVIS: outside access %s (by %s)", "on" if res["on"] else "off", getattr(user, "name", "?"))
    connection.send_result(msg["id"], {"status": "running" if res["on"] else "stopped", "startup": res["boot"]})
    return True
