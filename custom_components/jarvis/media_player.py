"""Satellite speakers that can play continuous music (Clean Jarvis kit step 548, optional).

Voice satellites that are cameras (or any speaker the computer's control service can reach) are Assist satellites, not
media players, so a music app cannot send them a stream. When the computer's control service is set up (JARVIS settings
pc_control_url and pc_control_token) this adds one "<satellite> speaker" media player per Assist satellite whose config entry
has a port, found at run time (new satellites get one by themselves). Without that setting nothing is created.

  * playing a plain http(s) URL (not an announcement, not a media-source id) starts music: POST <pc_control_url>/speaker
    {"port": <the satellite's config-entry port>, "action": "play", "url": <url>} with header X-Jarvis-Key; stop = "stop".
  * an announcement (announce=True or a media-source clip) is spoken with assist_satellite.announce and ends the music first.
The control service decides what a port means; the contract is in docs/PC_SPEAKER.md.
"""
from __future__ import annotations

import logging

import aiohttp
from homeassistant.components import media_source
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    async_process_play_media_url,
)
from homeassistant.core import Event, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event

from .jarvis_config import runtime_get

_LOGGER = logging.getLogger(__name__)
FEATURES = (MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
            | MediaPlayerEntityFeature.STOP)


def _control(hass, entry) -> tuple[str, str]:
    url = str(runtime_get(hass, entry, "pc_control_url", "") or "").strip().rstrip("/")
    token = str(runtime_get(hass, entry, "pc_control_token", "") or "").strip()
    return (url, token) if url and token else ("", "")


def _port(hass, entity_id: str):
    ent = er.async_get(hass).async_get(entity_id)
    ce = hass.config_entries.async_get_entry(ent.config_entry_id) if ent and ent.config_entry_id else None
    port = (ce.data or {}).get("port") if ce else None
    return port if isinstance(port, int) and not isinstance(port, bool) else None


class SatelliteSpeaker(MediaPlayerEntity):
    _attr_supported_features = FEATURES
    _attr_should_poll = False
    _attr_icon = "mdi:speaker-wireless"

    def __init__(self, hass, entry, sat: str, reg_id: str) -> None:
        self.hass = hass
        self._entry = entry
        self._sat = sat
        self._music = False
        self._attr_unique_id = "satellite_room_speaker_" + reg_id
        self._attr_extra_state_attributes = {"satellite": sat}

    async def async_added_to_hass(self) -> None:
        """Step 628: `available` is read from the Assist satellite's state, so the speaker follows it: after a restart the satellite
        comes up later than this entity, and without this the speaker stayed unavailable until something else wrote its state."""
        @callback
        def _satellite_changed(_event: Event) -> None:
            self.async_write_ha_state()

        self.async_on_remove(async_track_state_change_event(self.hass, [self._sat], _satellite_changed))

    @property
    def name(self) -> str:
        ent = er.async_get(self.hass).async_get(self._sat)
        dev = dr.async_get(self.hass).async_get(ent.device_id) if ent and ent.device_id else None
        st = self.hass.states.get(self._sat)
        base = ((dev.name_by_user or dev.name) if dev else None) or (st.attributes.get("friendly_name") if st else None) \
            or self._sat.split(".", 1)[1].replace("_", " ").title()
        return "%s speaker" % base

    @property
    def available(self) -> bool:
        st = self.hass.states.get(self._sat)
        return st is not None and st.state not in ("unavailable", "unknown")

    @property
    def state(self) -> MediaPlayerState:
        return MediaPlayerState.PLAYING if self._music else MediaPlayerState.IDLE

    async def _pc_speaker(self, action: str, url: str = "") -> bool:
        base, token = _control(self.hass, self._entry)
        port = _port(self.hass, self._sat)
        if not base or port is None:
            return False
        body = {"port": port, "action": action}
        if url:
            body["url"] = url
        try:
            async with async_get_clientsession(self.hass).post(
                    base + "/speaker", json=body, headers={"X-Jarvis-Key": token},
                    timeout=aiohttp.ClientTimeout(total=30)) as r:
                return r.status == 200
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("satellite speaker %s: %s", action, type(exc).__name__)
            return False

    async def async_media_stop(self) -> None:
        await self._pc_speaker("stop")
        self._music = False
        self.async_write_ha_state()

    async def async_play_media(self, media_type, media_id, **kwargs) -> None:
        announce = bool(kwargs.get("announce")) or media_source.is_media_source_id(media_id)
        if not announce and str(media_id).lower().startswith(("http://", "https://")):
            self._music = await self._pc_speaker("play", media_id)
            self.async_write_ha_state()
            return
        if self._music:   # an announcement ends the music
            await self.async_media_stop()
        if media_source.is_media_source_id(media_id):
            media_id = (await media_source.async_resolve_media(self.hass, media_id, None)).url
        await self.hass.services.async_call(
            "assist_satellite", "announce",
            {"entity_id": self._sat, "media_id": async_process_play_media_url(self.hass, media_id), "preannounce": False},
            blocking=False)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    if not _control(hass, entry)[0]:
        return   # no computer control service set up: no speakers
    reg = er.async_get(hass)
    known: set[str] = set()

    def make(entity_id: str):
        ent = reg.async_get(entity_id)
        if ent is None or ent.disabled_by or entity_id in known or _port(hass, entity_id) is None:
            return None
        known.add(entity_id)
        return SatelliteSpeaker(hass, entry, entity_id, ent.id)

    async_add_entities([s for s in (make(e.entity_id) for e in list(reg.entities.values())
                                    if e.domain == "assist_satellite") if s])

    @callback
    def registry_changed(event: Event) -> None:
        data = event.data
        if data.get("action") == "create" and str(data.get("entity_id", "")).startswith("assist_satellite."):
            new = make(data["entity_id"])
            if new:
                async_add_entities([new])

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, registry_changed))
