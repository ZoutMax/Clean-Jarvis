"""integration_sync.py — sync device names and room assignments from connected integrations.

jh-r33-integration-sync (step 176):
  Reads device names and room assignments from connected integration cloud APIs and
  the HA device registry, and applies them as the base names/areas in HA without
  overwriting anything the user has already set manually.

  Priority 1 — Tuya/SmartLife:  Tuya OpenAPI (openapi.tuyaeu.com / regional)
  Fallback     — all integrations: suggested_area from HA device registry entries (existing areas only)

Rules applied to every device:
  - never overwrite name_by_user when already set
  - never change area_id when already assigned

Step 260 (2026-11-22 dynamic-names audit S1, "the app data is the base"): this pass NEVER writes a device name any more. An app
name copied into name_by_user froze it (later renames in the app no longer reached Home Assistant); Home Assistant shows the
integration's own name by itself, live. Copies an older version made (name_by_user equal to the integration's name, on an app
device: Tuya / Smart Life, TP-Link / Tapo, Tapo control) are cleared once, which changes nothing you see but lets the app lead
again. No room is guessed from a name any more ("Balcony Q900" made an area "Balcony"), and this pass never creates an area: a
room an app or integration reports (Tuya cloud room, suggested_area) is only used when an area with that name or alias exists.
Creating areas is the apps lead's "Create rooms" sub-switch (apps_lead.py), with its safeguards.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Tuya regional API endpoints
TUYA_ENDPOINT_MAP: dict[str, str] = {
    "eu": "https://openapi.tuyaeu.com",
    "us": "https://openapi.tuyaus.com",
    "cn": "https://openapi.tuyacn.com",
    "in": "https://openapi.tuyain.com",
}

# Domains that belong to Tapo / TP-Link integrations
TAPO_DOMAINS = frozenset({"tapo", "tplink"})
# Step 260: app integrations whose device names step 176 copied into name_by_user (those copies are cleared once)
APP_DOMAINS = frozenset({"tuya", "tapo_control"})


# ---------------------------------------------------------------------------
# Tuya OpenAPI helpers
# ---------------------------------------------------------------------------

def _tuya_sign(access_id: str, access_secret: str, t: int, nonce: str, str_to_sign: str, token: str = "") -> str:
    """HMAC-SHA256 signature per Tuya OpenAPI spec (step 654): the token request is signed over client_id + t + nonce +
    stringToSign, every other request over client_id + access_token + t + nonce + stringToSign. Upper-case hex."""
    message = access_id + (token or "") + str(t) + nonce + str_to_sign
    return hmac.new(
        access_secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest().upper()


def _tuya_url_to_sign(path: str) -> str:
    """Step 654: the URL part of stringToSign is the path WITH its query, the parameters sorted by key
    (path?key1=value1&key2=value2; no "?" without parameters)."""
    from urllib.parse import parse_qsl
    base, _, query = path.partition("?")
    pairs = sorted(parse_qsl(query, keep_blank_values=True), key=lambda kv: kv[0])
    return base + ("?" + "&".join("%s=%s" % kv for kv in pairs) if pairs else "")


async def _tuya_request(session, method: str, base_url: str, path: str,
                        access_id: str, access_secret: str, token: str | None = None) -> dict:
    """Make a signed request to the Tuya OpenAPI."""
    t = int(time.time() * 1000)
    nonce = hashlib.md5(str(t).encode()).hexdigest()[:8]
    content_hash = hashlib.sha256(b"").hexdigest()
    str_to_sign = f"{method}\n{content_hash}\n\n{_tuya_url_to_sign(path)}"
    sign = _tuya_sign(access_id, access_secret, t, nonce, str_to_sign, token or "")
    headers: dict[str, str] = {
        "client_id": access_id,
        "t": str(t),
        "nonce": nonce,
        "sign": sign,
        "sign_method": "HMAC-SHA256",
        "Content-Type": "application/json",
    }
    if token:
        headers["access_token"] = token
    url = base_url + path
    method_fn = getattr(session, method.lower())
    async with method_fn(url, headers=headers) as resp:
        return await resp.json()


async def _tuya_get_token(session, base_url: str, access_id: str, access_secret: str) -> str | None:
    """Obtain a Tuya API access token."""
    result = await _tuya_request(session, "GET", base_url, "/v1.0/token?grant_type=1",
                                  access_id, access_secret)
    if result.get("success"):
        return result["result"]["access_token"]
    _LOGGER.debug("JARVIS integration_sync: Tuya token request failed: %s", result.get("msg"))
    return None


TUYA_PAGE = 20      # step 654: page_size of /v2.0/cloud/thing/device (Tuya's documented maximum)
TUYA_PAGES = 50     # step 654: most pages read in one run (1000 devices)


async def _tuya_list_devices(session, base_url: str, access_id: str, access_secret: str, token: str):
    """Step 654: every device of the Tuya project, page after page (page_size, then last_id = the last device id of the page).
    Returns (devices, failed_msg, complete): failed_msg is the Tuya message of the first page when it failed (None otherwise);
    complete is False when the pages stopped for any other reason than the last, short page (an error later on, the page limit)."""
    devices, seen, last_id = [], set(), ""
    for _ in range(TUYA_PAGES):
        query = "page_size=%d" % TUYA_PAGE + ("&last_id=%s" % last_id if last_id else "")
        res = await _tuya_request(session, "GET", base_url, "/v2.0/cloud/thing/device?" + query,
                                  access_id, access_secret, token=token)
        if not res.get("success"):
            return devices, (None if devices else str(res.get("msg") or "unknown")), False
        raw = res.get("result") or []
        if isinstance(raw, dict):
            raw = raw.get("list") or raw.get("devices") or []
        new = [d for d in raw if isinstance(d, dict) and str(d.get("id") or d.get("device_id") or "") not in seen]
        for d in new:
            seen.add(str(d.get("id") or d.get("device_id") or ""))
        devices += new
        if len(raw) < TUYA_PAGE or not new:
            return devices, None, True
        last_id = str(new[-1].get("id") or new[-1].get("device_id") or "")
        if not last_id:
            return devices, None, False
    return devices, None, False


# ---------------------------------------------------------------------------
# Registry helpers — no HA imports at module level (allow offline unit tests)
# ---------------------------------------------------------------------------

def jh_devices(dev_reg) -> list:
    """Every device of the device registry the supported way (step 206): iterate the registry's devices (DeviceEntry on current
    cores; an older core yields ids, looked up with async_get). Home Assistant 2026.8 deprecated using registry.devices as a
    mapping (.values(), .get(), [id]); it breaks in 2027.9."""
    out = []
    for d in dev_reg.devices:
        if isinstance(d, str):   # an older core (or a plain mapping): ids
            d = dev_reg.devices[d]   # only there the mapping is still the API (as upstream camera.py does)
        if d is not None:
            out.append(d)
    return out


def jh_entry_ids(device) -> list:
    """The config entry ids of a device (step 571). Current cores give a device one entry, DeviceEntry.config_entry_id;
    config_entries is deprecated (Home Assistant 2027.10) and logs a warning at every read. An older core keeps the set."""
    one = getattr(device, "config_entry_id", None)
    if one is not None or hasattr(device, "config_entry_id"):
        return [one] if one else []
    return list(getattr(device, "config_entries", None) or ())


def _find_device_by_tuya_id(dev_reg, tuya_device_id: str):
    """Return the HA device whose tuya-domain identifiers match tuya_device_id, or None."""
    for device in jh_devices(dev_reg):
        for domain, identifier in device.identifiers:
            if domain == "tuya" and identifier == tuya_device_id:
                return device
    return None


def _find_or_create_area(area_reg, room_name: str, summary: dict, create: bool = False):
    """Find an area by name or alias (case-insensitive). Step 260: one is only created when create is True (never on the
    fill-in pass; the apps lead's Create rooms makes areas)."""
    room_lower = room_name.lower().strip()
    for area in area_reg.async_list_areas():
        if area.name.lower().strip() == room_lower:
            return area
    for area in area_reg.async_list_areas():
        if any(str(al or "").lower().strip() == room_lower for al in (getattr(area, "aliases", None) or ())):
            return area
    if not create:
        return None
    try:
        area = area_reg.async_create(room_name)
        summary["areas_created"] += 1
        _LOGGER.debug("JARVIS integration_sync: created area '%s'", room_name)
        return area
    except Exception as exc:
        _LOGGER.debug("JARVIS integration_sync: could not create area '%s': %s", room_name, exc)
        return None


# ---------------------------------------------------------------------------
# Per-integration sync routines
# ---------------------------------------------------------------------------

def _apply_tuya_device(dev_info: dict, dev_reg, area_reg, summary: dict) -> None:
    """Apply the room of one Tuya device record to the matching HA device (step 260: never its name)."""
    dev_id = (dev_info.get("id") or dev_info.get("device_id") or "").strip()
    room_name = (dev_info.get("room_name") or dev_info.get("space_name") or "").strip()

    if not dev_id:
        return

    ha_device = _find_device_by_tuya_id(dev_reg, dev_id)
    if ha_device is None:
        return

    # Step 260: the app name is never copied into name_by_user (that froze it); the apps lead follows app names.
    # Assign area only when the device has none (an existing area only: no area is created here)
    if room_name and ha_device.area_id is None:
        area = _find_or_create_area(area_reg, room_name, summary)
        if area is not None:
            try:
                dev_reg.async_update_device(ha_device.id, area_id=area.id)
                summary["areas_assigned"] += 1
                _LOGGER.debug("JARVIS integration_sync: assigned '%s' to area '%s'",
                              ha_device.id, room_name)
            except Exception as exc:
                _LOGGER.debug("JARVIS integration_sync: area assign failed for %s: %s",
                              ha_device.id, exc)


async def _sync_tuya(hass, entry, dev_reg, area_reg, summary: dict) -> None:
    """Sync names and room assignments from the Tuya OpenAPI cloud."""
    access_id = (entry.data.get("access_id") or "").strip()
    access_secret = (entry.data.get("access_secret") or "").strip()
    region = (entry.data.get("region") or "eu").lower()

    if not access_id or not access_secret:
        _LOGGER.debug("JARVIS integration_sync: Tuya entry missing credentials, skip cloud sync")
        return

    base_url = TUYA_ENDPOINT_MAP.get(region, TUYA_ENDPOINT_MAP["eu"])

    try:
        import aiohttp
    except ImportError:
        _LOGGER.debug("JARVIS integration_sync: aiohttp not available, skip Tuya cloud sync")
        return

    try:
        async with aiohttp.ClientSession() as session:
            token = await _tuya_get_token(session, base_url, access_id, access_secret)
            if not token:
                return

            devices_raw, failed, _complete = await _tuya_list_devices(session, base_url, access_id, access_secret, token)
            if failed is not None:
                _LOGGER.debug("JARVIS integration_sync: Tuya device list failed: %s", failed)
                return

            for dev_info in devices_raw:
                _apply_tuya_device(dev_info, dev_reg, area_reg, summary)

    except Exception as exc:
        _LOGGER.warning("JARVIS integration_sync: Tuya API error (non-fatal): %s", exc)
        summary["errors"].append(f"tuya_api: {exc}")


def _sync_suggested_area_and_names(dev_reg, area_reg, summary: dict,
                                   tapo_entry_ids: frozenset | None = None) -> None:
    """Generic fallback (step 260): an unassigned device whose integration suggests a room (suggested_area) goes to the
    existing area of that name or alias. Nothing is guessed from a device name, no area is created and no name is written.
    App devices (tapo_entry_ids: the app integrations' entries) whose name_by_user is only a copy of the integration's own name
    (step 176 copied it) get that copy cleared, so the app's renames reach Home Assistant again."""
    tapo_entry_ids = tapo_entry_ids or frozenset()

    for device in jh_devices(dev_reg):
        if device.area_id is None:
            suggested = (getattr(device, "suggested_area", None) or "").strip()
            if suggested:
                area = _find_or_create_area(area_reg, suggested, summary)
                if area is not None:
                    try:
                        dev_reg.async_update_device(device.id, area_id=area.id)
                        summary["areas_assigned"] += 1
                    except Exception as exc:
                        _LOGGER.debug(
                            "JARVIS integration_sync: area assign failed for %s: %s",
                            device.id, exc,
                        )

        # step 260: a copied app name is cleared (it froze the name)
        nbu = getattr(device, "name_by_user", None)
        if nbu and tapo_entry_ids and set(jh_entry_ids(device)) & tapo_entry_ids:
            if str(nbu).strip() == str(getattr(device, "name", None) or "").strip():
                try:
                    dev_reg.async_update_device(device.id, name_by_user=None)
                    summary["names_unfrozen"] = summary.get("names_unfrozen", 0) + 1
                except Exception as exc:
                    _LOGGER.debug("JARVIS integration_sync: copy not cleared for %s: %s", device.id, exc)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def async_sync_integration_names(hass) -> dict:
    """Sync device names and area assignments from all connected integrations.

    Priority 1 — Tuya/SmartLife: reads cloud device list from the Tuya OpenAPI using
    credentials stored in HA's Tuya config entry.
    Fallback   — all integrations: applies suggested_area from HA device registry (existing areas only).
    Step 260: no name is ever written (copies of app names are cleared), nothing is parsed from a name, no area is created.

    jh-r33-integration-sync (step 176)
    Step 185: with "Apps lead names, rooms and devices" on, the apps lead instead (async_apps_lead): this fill-in-only pass
    is then skipped, because it would freeze names the apps must keep changing.
    """
    try:
        from .apps_lead import leader_on, async_apps_lead
    except ImportError:   # step 185 not shipped
        leader_on = None
    if leader_on is not None and leader_on(hass):
        return await async_apps_lead(hass)
    from homeassistant.helpers import device_registry as dr, area_registry as ar

    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    summary: dict = {"names_set": 0, "areas_created": 0, "areas_assigned": 0, "names_unfrozen": 0, "errors": []}

    # ── Priority 1: Tuya/SmartLife cloud ────────────────────────────────────
    tuya_entry = None
    for entry in hass.config_entries.async_entries("tuya"):
        tuya_entry = entry
        break

    if tuya_entry is not None:
        try:
            await _sync_tuya(hass, tuya_entry, dev_reg, area_reg, summary)
        except Exception as exc:
            _LOGGER.warning("JARVIS integration_sync: Tuya sync error: %s", exc)
            summary["errors"].append(f"tuya: {exc}")

    # ── Fallback: suggested_area (existing areas only) + copied app names cleared (step 260) ──
    tapo_entry_ids: set[str] = set()
    for domain in TAPO_DOMAINS | APP_DOMAINS:
        for entry in hass.config_entries.async_entries(domain):
            tapo_entry_ids.add(entry.entry_id)

    try:
        _sync_suggested_area_and_names(
            dev_reg, area_reg, summary,
            tapo_entry_ids=frozenset(tapo_entry_ids),
        )
    except Exception as exc:
        _LOGGER.warning("JARVIS integration_sync: generic sync error: %s", exc)
        summary["errors"].append(f"generic: {exc}")

    _LOGGER.info(
        "JARVIS integration_sync: names_set=%d areas_created=%d areas_assigned=%d errors=%d",
        summary["names_set"], summary["areas_created"], summary["areas_assigned"],
        len(summary["errors"]),
    )
    return summary
