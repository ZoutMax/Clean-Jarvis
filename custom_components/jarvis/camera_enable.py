"""Switch cameras on or off for JARVIS, one change at a time (step 688).

The Settings page used to build the whole "cameras JARVIS must not use" list from its own copy and save it whole: a second device (or a tab
left open) with an older copy wrote the old list back over a camera somebody had just switched. This command changes only the cameras it is
given, in the list stored on the server. Administrators only (it writes JARVIS settings).

camera_enabled() is the one question every part of JARVIS asks before it takes or uses a picture of a camera (step 795)."""
import asyncio
import json
import logging

_LOGGER = logging.getLogger(__name__)

DATA = "jh_camera_enable"
_LOCK = asyncio.Lock()   # read, change and save are one turn: a second tap must read the list the first one saved


def apply_change(raw, entity_ids, enabled: bool) -> list:
    """The stored list of switched-off cameras (str, list or empty) with `entity_ids` switched on (removed) or off (added). Others stay."""
    cur = []
    if isinstance(raw, (list, tuple)):
        cur = [str(x) for x in raw]
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cur = [str(x) for x in parsed]
        except Exception:  # noqa: BLE001
            cur = []
    ids = [str(e) for e in (entity_ids or []) if e]
    if enabled:
        return [c for c in cur if c not in ids]
    return cur + [e for e in ids if e not in cur]


def disabled_cameras() -> set:
    """The entity ids switched off in Settings > Cameras, in lower case as Home Assistant writes them."""
    try:
        from . import jarvis_config
        return {c.strip().lower() for c in apply_change(jarvis_config.get("disabled_cameras"), [], True)}
    except Exception:  # noqa: BLE001
        return set()


def camera_enabled(entity_id) -> bool:
    """False for a camera switched off in Settings > Cameras: JARVIS takes no picture from it and sends none to a model."""
    return str(entity_id).strip().lower() not in disabled_cameras()


def register(hass) -> None:
    """The administrator-only command. Safe to call twice."""
    if hass.data.get(DATA):
        return
    hass.data[DATA] = True
    import voluptuous as vol
    from homeassistant.components import websocket_api

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/camera_enabled", vol.Required("entity_ids"): [str], vol.Required("enabled"): bool})
    @websocket_api.async_response
    async def ws_camera_enabled(hass_, connection, msg):
        from . import jarvis_config
        try:
            async with _LOCK:
                try:
                    raw = jarvis_config.get("disabled_cameras", [])
                except Exception:  # noqa: BLE001
                    raw = []
                new = apply_change(raw, msg["entity_ids"], msg["enabled"])
                value = json.dumps(new)
                await hass_.async_add_executor_job(jarvis_config.set_many, {"disabled_cameras": value})
            try:   # the open panel and the other readers see it at once
                from .const import DOMAIN
                for data in (hass_.data.get(DOMAIN) or {}).values():
                    if isinstance(data, dict):
                        data.setdefault("runtime_config", {})["disabled_cameras"] = value
            except Exception:  # noqa: BLE001
                pass
            connection.send_result(msg["id"], {"disabled_cameras": new})
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("camera_enabled failed: %s", exc)
            connection.send_error(msg["id"], "camera_enabled_failed", str(exc))

    websocket_api.async_register_command(hass, ws_camera_enabled)
