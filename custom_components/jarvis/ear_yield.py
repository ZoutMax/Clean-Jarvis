"""Clean Jarvis step 747: the voice satellites of the room a person is in yield while that person's JARVIS page listens.

A voice satellite near the page hears the wake word a fraction earlier and takes it, and the answer comes from the wrong place. While the
page's ear is on, the page holds a subscription (jarvis/virtual_ai_ear; its end, a closed or lost connection too, is "off"). For every
login with such a page, the room is the one the kit's own "Where is each person" (step 198, people_rooms.py) has for its person (the
person entity with that login); every assist_satellite of that room is muted with the mute switch of its own device. A switch that is
on already was muted by someone and is left alone; only what was switched on here is switched off again: when the last ear of the room
goes off, when the person is in another room, when Home Assistant stops, and after a restart or a crash (the switched ones are kept in
.storage until they are back). No known room: nothing happens. A satellite without a mute switch is passed over.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from homeassistant.components import websocket_api
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
import voluptuous as vol

_LOGGER = logging.getLogger(__name__)
DATA = "jarvis_ear_yield"
ROOMS_HELPER = "input_text.jarvis_people_in_rooms"
NOT_THE_MIC = {"speaker", "media", "playback", "volume", "sound", "tts"}   # other things a device can have muted
GONE = (None, "unavailable", "unknown")


def is_mute(entry) -> bool:
    """A switch whose unique id or translation key says it mutes the microphone."""
    words = set(re.split(r"[^a-z]+", ("%s %s" % (entry.unique_id, entry.translation_key or "")).lower()))
    return bool(words & {"mute", "muted"}) and not words & NOT_THE_MIC


def persons_in_rooms(hass, users) -> dict:
    """{area id: the persons of these logins who are in it}."""
    from .jarvis_identity import _person_of
    st = hass.states.get(ROOMS_HELPER)
    try:
        where = json.loads(st.state) if st else {}
    except ValueError:
        where = {}
    areas, out = ar.async_get(hass), {}
    for user in users:
        person = _person_of(hass, user).get("person")
        home = hass.states.get(person) if person else None
        room = where.get(person.split(".", 1)[1]) if person and isinstance(where, dict) else None
        if not isinstance(room, str) or home is None or home.state != "home":
            continue
        area = areas.async_get_area(room) or areas.async_get_area_by_name(room)   # older versions stored the name
        if area:
            out.setdefault(area.id, set()).add(person)
    return out


def mute_switches(hass, rooms: dict) -> dict:
    """{mute switch: (its satellite, the persons of the room)} for the voice satellites of these rooms."""
    entries = [e for e in er.async_get(hass).entities.values() if not e.disabled_by]
    devices, out = dr.async_get(hass), {}
    for sat in entries:
        if sat.domain != "assist_satellite":
            continue
        device = devices.async_get(sat.device_id) if sat.device_id else None
        room = sat.area_id or getattr(device, "area_id", None)
        if room not in rooms:
            continue
        found = [e for e in entries if e.domain == "switch" and device and e.device_id == sat.device_id and is_mute(e)]
        if not found:
            _LOGGER.debug("JARVIS: %s has no mute switch, it keeps listening", sat.entity_id)
        for e in found:
            out[e.entity_id] = (sat.entity_id, rooms[room])
    return out


class EarYield:
    def __init__(self, hass) -> None:
        self.hass = hass
        self.ears: dict = {}     # one key per listening page -> its login
        self.held: set = set()   # the switches that were switched on here
        self.left: set = set()   # wanted, but someone else's doing: muted before, or unmuted meanwhile
        self.store = Store(hass, 1, DATA)
        self.lock = asyncio.Lock()
        self.loaded = self.stopped = False
        self.watched: set = set()
        self.unwatch = None

    def add(self, user: str):
        """A page of this login listens; the returned function ends it (once)."""
        key = object()
        self.ears[key] = user
        self.kick()

        def ear_off() -> None:
            if self.ears.pop(key, None) is not None:
                self.kick()

        return ear_off

    def kick(self) -> None:
        self.hass.async_create_background_task(self.ear_sync(), "jarvis ear yield")

    async def ear_sync(self) -> None:
        async with self.lock:
            try:
                await self._sync()
            except Exception as exc:  # noqa: BLE001 - a later change tries again
                _LOGGER.warning("JARVIS: the voice satellites could not be set: %s", type(exc).__name__)

    def _state(self, entity_id: str):
        st = self.hass.states.get(entity_id)
        return st.state if st else None

    async def _save(self) -> None:
        await self.store.async_save({"muted": sorted(self.held)})

    async def _switch(self, service: str, entity_id: str) -> None:
        await self.hass.services.async_call("switch", service, {"entity_id": entity_id}, blocking=True)

    async def _sync(self) -> None:
        if not self.loaded:
            self.held |= set((await self.store.async_load() or {}).get("muted", []))
            self.loaded = True
        users = set() if self.stopped else set(self.ears.values())
        wanted = mute_switches(self.hass, persons_in_rooms(self.hass, users)) if users else {}
        self.left &= set(wanted)
        for sw in sorted(self.held - set(wanted)):
            state = self._state(sw)
            if state in GONE:
                continue   # kept: switched back when it is there again
            self.held.discard(sw)
            try:   # also when it still reads "off": a device may be late to say it took the "on"
                await self._switch("turn_off", sw)
            except Exception:
                self.held.add(sw)
                raise
            await self._save()
        for sw, (satellite, persons) in sorted(wanted.items()):
            if sw in self.held or sw in self.left:
                continue
            state = self._state(sw)
            if state == "on":
                self.left.add(sw)
            elif state == "off":
                self.held.add(sw)
                await self._save()   # first: a crash from here on still switches it back
                await self._switch("turn_on", sw)
                _LOGGER.info("JARVIS: %s yields to the page of %s", satellite, ", ".join(sorted(persons)))
        self._watch({ROOMS_HELPER} | set(wanted) | self.held if users or self.held else set())

    def _watch(self, ids: set) -> None:
        if ids == self.watched:
            return
        if self.unwatch:
            self.unwatch()
        self.watched = ids
        self.unwatch = async_track_state_change_event(self.hass, sorted(ids), self.ear_changed) if ids else None

    @callback
    def ear_changed(self, event) -> None:
        sw, old, new = (event.data.get(k) for k in ("entity_id", "old_state", "new_state"))
        if sw in self.held and new is not None and new.state == "off":
            if old is not None and old.state == "on":   # unmuted by hand: that stands
                self.held.discard(sw)
                self.left.add(sw)
            elif old is None or old.state in GONE:      # the device came back listening
                self.held.discard(sw)
        self.kick()

    async def ear_stop(self, _event=None) -> None:
        self.stopped = True
        await self.ear_sync()


@websocket_api.websocket_command({vol.Required("type"): "jarvis/virtual_ai_ear"})
@websocket_api.async_response
async def ws_virtual_ai_ear(hass, connection, msg) -> None:
    """The ear of the caller's own page is on for as long as this subscription lasts."""
    connection.subscriptions[msg["id"]] = hass.data[DATA].add(connection.user.id)
    connection.send_result(msg["id"])


def register(hass) -> None:
    if DATA not in hass.data:
        keeper = hass.data[DATA] = EarYield(hass)
        websocket_api.async_register_command(hass, ws_virtual_ai_ear)
        hass.bus.async_listen_once("homeassistant_stop", keeper.ear_stop)
        keeper.kick()   # what an earlier run left muted is switched back
