"""One floor's background picture of the floor plan (step 680).

The panel used to send the whole per-floor map for every upload, built from its own copy of the stored map: two uploads close
together (or from two devices) made the second one drop the first floor's picture without a word. This command changes ONE
floor on the server, in the stored map, so the other floors are never touched, and refuses a picture that is too large.
Administrators only (it writes the floor-plan configuration)."""
import asyncio
import json
import logging
import re

_LOGGER = logging.getLogger(__name__)

DATA = "jh_floorplan_bg"
MAX_IMAGE_CHARS = 2_800_000   # a data URL of about a 2 MB picture (base64 adds a third)
LOCK_KEY = "jh_floorplan_bg_lock"
_FLOOR = re.compile(r"^[A-Za-z0-9_-]{1,24}$")


def lock(hass) -> asyncio.Lock:
    """One lock for every writer of the stored map (this command and the Import Map button): read, merge and write happen together,
    otherwise a second upload that starts during the write of the first one merges into the old map and drops the first floor."""
    return hass.data.setdefault(LOCK_KEY, asyncio.Lock())


def merge_background(raw, floor: str, image: str) -> str:
    """The stored map (str, dict or empty) with `floor` set to `image` (a data URL), or removed when `image` is empty. Other floors stay.
    Raises ValueError with a readable text for a bad floor, a picture that is not an image or one that is too large."""
    floor = str(floor or "")
    if not _FLOOR.match(floor):
        raise ValueError("That floor name is not valid.")
    image = image or ""
    if image and not image.startswith("data:image/"):
        raise ValueError("That is not a picture.")
    if len(image) > MAX_IMAGE_CHARS:
        raise ValueError("That picture is too large (over 2 MB). Use a smaller one.")
    bgs = {}
    if isinstance(raw, dict):
        bgs = dict(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                bgs = parsed
        except Exception:  # noqa: BLE001 - an unreadable stored map is replaced, as the manual upload did
            bgs = {}
    if image:
        bgs[floor] = image
    else:
        bgs.pop(floor, None)
    return json.dumps(bgs)


def register(hass) -> None:
    """The administrator-only command. Safe to call twice."""
    if hass.data.get(DATA):
        return
    hass.data[DATA] = True
    import voluptuous as vol
    from homeassistant.components import websocket_api

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/floorplan_background", vol.Required("floor"): str, vol.Required("image"): str})
    @websocket_api.async_response
    async def ws_floorplan_background(hass_, connection, msg):
        from . import jarvis_config
        try:
            async with lock(hass_):
                try:
                    raw = jarvis_config.get("floor_plan_bg", {})
                except Exception:  # noqa: BLE001
                    raw = {}
                merged = merge_background(raw, msg["floor"], msg["image"])
                await hass_.async_add_executor_job(jarvis_config.set_many, {"floor_plan_bg": merged})
                try:   # the open panel and the other readers see it at once
                    from .const import DOMAIN
                    for data in (hass_.data.get(DOMAIN) or {}).values():
                        if isinstance(data, dict):
                            data.setdefault("runtime_config", {})["floor_plan_bg"] = merged
                except Exception:  # noqa: BLE001
                    pass
            connection.send_result(msg["id"], {"floor": msg["floor"], "floors": sorted(json.loads(merged))})
        except ValueError as exc:
            connection.send_error(msg["id"], "floorplan_background_invalid", str(exc))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("floorplan_background failed: %s", exc)
            connection.send_error(msg["id"], "floorplan_background_failed", str(exc))

    websocket_api.async_register_command(hass, ws_floorplan_background)
