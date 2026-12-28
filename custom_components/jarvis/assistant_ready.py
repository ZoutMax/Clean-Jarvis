"""Clean Jarvis step 711: is the model of an assistant in memory? For the line "<name> is loading its model" in Home Assistant's Assist
pop-up (optional/assist/assist-loading.js).

  jarvis/assistant_ready {pipeline: id}  ->  {ready: bool, name: the assistant's name}

Any signed-in user may ask; the answer never holds a model name, a server address or an error text. ready is false only when the
assistant's own local server answers and says that the model is not in memory. Everything else is true (a cloud model, Home Assistant's
own agent, a server that does not answer or is no Ollama): then there is nothing to wait for that this knows of. The look-up is
websocket._jh_model_rows (step 251d) for one role, kept for CACHE_SECONDS.
"""
from __future__ import annotations

import time

import voluptuous as vol
from homeassistant.components import websocket_api

from .const import DOMAIN

CACHE_SECONDS = 4
MAIN_ROLE = "JARVIS"     # the role of JARVIS's own chat model in _jh_model_rows
_CACHE: dict = {}        # role or sub-entry id -> (monotonic time, ready)


def _target(hass, engine):
    """(JARVIS config entry or None, which row of _jh_model_rows) for a conversation engine; the row is None when it has no local model."""
    entries = hass.config_entries.async_entries(DOMAIN)
    entry = entries[0] if entries else None
    if entry is not None and engine == entry.entry_id:
        return entry, MAIN_ROLE
    from homeassistant.helpers import entity_registry as er
    reg = er.async_get(hass).async_get(engine)
    platform = getattr(reg, "platform", None)
    if platform == DOMAIN and entry is not None:
        return entry, MAIN_ROLE
    if platform == "ollama":
        return entry, getattr(reg, "config_subentry_id", None)
    return entry, None


async def async_ready(hass, engine) -> bool:
    entry, only = _target(hass, engine)
    if not only:
        return True
    now = time.monotonic()
    kept = _CACHE.get(only)
    if kept and now - kept[0] < CACHE_SECONDS:
        return kept[1]
    from homeassistant.helpers import aiohttp_client
    from .websocket import _jh_model_rows
    rows = await _jh_model_rows(hass, entry, aiohttp_client.async_get_clientsession(hass), only=only)
    ready = not any(r["state"] == "not loaded" for r in rows)
    _CACHE[only] = (now, ready)
    return ready


@websocket_api.websocket_command({vol.Required("type"): "jarvis/assistant_ready", vol.Required("pipeline"): str})
@websocket_api.async_response
async def ws_assistant_ready(hass, connection, msg) -> None:
    from homeassistant.components.assist_pipeline import async_get_pipeline
    try:
        pipeline = async_get_pipeline(hass, msg["pipeline"])
    except Exception:  # noqa: BLE001 - PipelineNotFound: the assistant was removed meanwhile
        connection.send_error(msg["id"], "not_found", "No such assistant")
        return
    try:
        ready = await async_ready(hass, pipeline.conversation_engine)
    except Exception:  # noqa: BLE001 - not known: no line rather than a wrong one
        ready = True
    connection.send_result(msg["id"], {"ready": ready, "name": str(pipeline.name or "")})


def register(hass) -> None:
    websocket_api.async_register_command(hass, ws_assistant_ready)
