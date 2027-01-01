"""
Home State Awareness (v5.7.00).

Builds a concise summary of the home's current state for injection into
the JARVIS conversation system prompt. Updated every 60 seconds.

Covers: occupancy, climate, lights, locks, covers, security, media, and
any anomalous sensor readings. Designed to keep JARVIS contextually aware
without listing every entity individually.
"""
from __future__ import annotations

import importlib
import logging
import re
import time
import unicodedata
from typing import Optional

from homeassistant.core import HomeAssistant

from .kernel.world_model import WorldModel

_LOGGER = logging.getLogger(__name__)

_cache: dict = {"summary": "", "ts": 0.0}
_TTL = 60.0  # rebuild every 60 seconds


def get_home_summary(hass: HomeAssistant) -> str:
    """
    Return a concise home state summary string. Cached for _TTL seconds.
    Safe to call from sync context (uses cached value, async rebuild
    happens lazily on next call after TTL expires).
    """
    now = time.time()
    if (now - _cache["ts"]) < _TTL and _cache["summary"]:
        return _cache["summary"]
    _cache["summary"] = _build_summary(hass)
    _cache["ts"] = now
    return _cache["summary"]


_NOBODY = "No one appears to be home"
_SOMEBODY = "Someone is home but no specific room occupancy detected"


def without_people(summary: str) -> str:
    """jh-130-825b: the summary for a voice with no login: not whether the home is empty. jh-norooms-907: nor which rooms are in use,
    and not how the alarm is armed (armed_away says that everybody left)."""
    return "\n".join("Alarm: armed" if x.startswith("Alarm: armed") else x for x in summary.split("\n")
                     if x not in (_NOBODY, _SOMEBODY) and not x.startswith("Occupied areas:"))


def _build_summary(hass: HomeAssistant) -> str:
    """Build the home state summary from current HA states.

    MCU Phase C (C3): the home-state snapshot reads the world through the kernel
    ``WorldModel`` facade (audit item #6 — WorldModel as context authority). The
    facade reads the same ``hass.states.async_all(domain)`` source and preserves
    each entity's ``state`` and ``attributes`` verbatim, so the rendered summary
    is behaviour-identical; the raw source stays underneath and authoritative."""
    parts = []
    wm = WorldModel(hass)

    # ── Occupancy ────────────────────────────────────────────────────────
    occupied_areas = []
    try:
        from . import audio_routing
        occupied_areas = audio_routing.currently_occupied_areas(hass)
        if occupied_areas:
            area_names = []
            for aid in occupied_areas:
                name = _area_name(hass, aid)
                area_names.append(name)
            parts.append(f"Occupied areas: {', '.join(area_names)}")
        else:
            if audio_routing.anyone_home(hass):
                parts.append(_SOMEBODY)
            else:
                parts.append(_NOBODY)
    except Exception:
        pass

    # ── Climate ──────────────────────────────────────────────────────────
    try:
        _default_unit = hass.config.units.temperature_unit
    except Exception:
        _default_unit = "°F"
    temps = []
    for state in wm.devices(domain="sensor"):
        if state["attributes"].get("device_class") == "temperature":
            try:
                val = float(state["state"])
                name = state["attributes"].get("friendly_name", state["entity_id"])
                unit = state["attributes"].get("unit_of_measurement", _default_unit)
                # Only include room-level temps, not device internals
                if any(kw in name.lower() for kw in ("room", "bedroom", "kitchen",
                    "living", "garage", "office", "hallway", "basement")):
                    temps.append(f"{name}: {val:.0f}{unit}")
            except (ValueError, TypeError):
                pass
    if temps:
        parts.append(f"Temperatures: {'; '.join(temps[:6])}")

    # ── Lights ───────────────────────────────────────────────────────────
    lights_on = []
    lights_total = 0
    from .local_engine import _jh_is_setting
    for state in wm.devices(domain="light"):
        if _jh_is_setting(hass, state["entity_id"]):
            continue
        lights_total += 1
        if state["state"] == "on":
            lights_on.append(state["attributes"].get("friendly_name", state["entity_id"]))
    if lights_on:
        parts.append(f"Lights on ({len(lights_on)}/{lights_total}): {', '.join(lights_on[:8])}")
    else:
        parts.append(f"All {lights_total} lights are off")

    # ── Locks ────────────────────────────────────────────────────────────
    unlocked = []
    for state in wm.devices(domain="lock"):
        if state["state"] == "unlocked":
            unlocked.append(state["attributes"].get("friendly_name", state["entity_id"]))
    if unlocked:
        parts.append(f"Unlocked: {', '.join(unlocked)}")

    # ── Covers (garage doors, blinds) ────────────────────────────────────
    open_covers = []
    for state in wm.devices(domain="cover"):
        if state["state"] == "open":
            open_covers.append(state["attributes"].get("friendly_name", state["entity_id"]))
    if open_covers:
        parts.append(f"Open covers: {', '.join(open_covers)}")

    # ── Security ─────────────────────────────────────────────────────────
    open_doors = []
    for state in wm.devices(domain="binary_sensor"):
        dclass = state["attributes"].get("device_class")
        if dclass in ("door", "window", "garage_door") and state["state"] == "on":
            open_doors.append(state["attributes"].get("friendly_name", state["entity_id"]))
    if open_doors:
        parts.append(f"Open doors/windows: {', '.join(open_doors[:6])}")

    # ── Alarm ────────────────────────────────────────────────────────────
    for state in wm.devices(domain="alarm_control_panel"):
        parts.append(f"Alarm: {state['state']}")

    # ── Media ────────────────────────────────────────────────────────────
    playing = []
    for state in wm.devices(domain="media_player"):
        if state["state"] == "playing":
            title = state["attributes"].get("media_title", "")
            name = state["attributes"].get("friendly_name", state["entity_id"])
            playing.append(f"{name}" + (f" ({title})" if title else ""))
    if playing:
        parts.append(f"Playing media: {', '.join(playing[:4])}")

    # ── Time context ─────────────────────────────────────────────────────
    from homeassistant.util import dt as dt_util
    now = dt_util.now()
    parts.insert(0, f"Current time: {now.strftime('%I:%M %p, %A %B %d')}")

    return "\n".join(parts)


# jh-home-gate-725 (step 725): is this message about the home? Only then does the model get the home state snapshot.
# Areas, floors and device names are read from Home Assistant on every call; the words below are matched without accents.
_JH_HOME_WORDS725 = (
    ("en", r"temperatures?|degrees?|warm(?:er)?|cold(?:er)?|hot(?:ter)?|heat|heaters?|heating|thermostats?|climate|lights?|lamps?"
           r"|doors?|windows?|lock(?:s|ed)?|unlock(?:ed)?|open(?:ed)?|closed|blinds?|shutters?|covers?|garage|alarm|armed|disarmed"
           r"|home|house|rooms?|(?:anyone|anybody|someone|somebody) (?:home|here|in)|who(?: is|'?s)|where(?: is|'?s| are)|occupied|empty"
           r"|playing|music|volume|tv|television|speakers?"),
    ("fr", r"temperatures?|degres?|chaude?s?|froide?s?|chauffage|radiateurs?|thermostat|climatisation|lumieres?|lampes?|eclairage"
           r"|portes?|fenetres?|verrous?|(?:de)?verrouillee?s?|ouverte?s?|fermee?s?|volets?|stores?|alarme|maison|pieces?|chambres?"
           r"|quelqu'?un|qui est|ou (?:est|sont)|occupee?s?|vides?|musique|tele|television|enceintes?"),
    ("th", r"อุณหภูมิ|องศา|อุ่น|ร้อน|หนาว|เย็น|ฮีตเตอร์|ฮีทเตอร์|เครื่องทำความร้อน|แอร์|เทอร์โมสตัท|ไฟ(?!ล์)|หลอด|ประตู|หน้าต่าง"
           r"|ล็อก|ล็อค|เปิด|ปิด|ม่าน|มู่ลี่|โรงรถ|สัญญาณเตือน|กันขโมย|บ้าน|ห้อง|ใครอยู่|มีใคร|อยู่ไหน|อยู่ที่ไหน|ว่าง|เพลง|ทีวี"
           r"|โทรทัศน์|ลำโพง|เสียง"),
    ("de", r"\w*temperatur(?:en)?|grad|warm|kalt|heiss|\w*heiz\w*|thermostat|klima(?:anlage)?|\w*licht(?:er)?|\w*lampen?"
           r"|\w*tur(?:en)?|\w*fenster|schloss|(?:ab|auf|zu|ver|ent)(?:ge)?(?:schlossen|sperrt)|offen|geoffnet|geschlossen"
           r"|rollladen|rolladen|rollos?|jalousien?|garagen?\w*|alarm\w*|zu ?hause|haus|\w*zimmer|raum|raume|jemand|wer ist"
           r"|wo (?:ist|sind)|besetzt|leer|musik|lautstarke|fernseher|lautsprecher"),
    ("nl", r"\w*temperatuur|graden|warm|koud|heet|\w*verwarming|kachels?|thermostaat|klimaat|\w*licht(?:en)?|\w*lampen?"
           r"|\w*deur(?:en)?|\w*raam|ramen|slot|(?:ont)?grendeld|op slot|open|geopend|dicht|gesloten|rolluik(?:en)?|gordijn(?:en)?"
           r"|garage|alarm|thuis|huis|\w*kamers?|iemand|wie is|waar (?:is|zijn)|bezet|leeg|muziek|volume|tv|televisie|luidsprekers?"),
    ("es", r"temperaturas?|grados?|calor|caliente|calido|frio|fria|calefaccion|calefactor(?:es)?|radiador(?:es)?|termostato|clima"
           r"|luz|luces|lamparas?|puertas?|ventanas?|cerradura|cerrad[oa]s?|abiert[oa]s?|persianas?|cortinas?|garaje|alarma|casa"
           r"|habitacion(?:es)?|cuartos?|alguien|quien (?:es|esta)|donde (?:es|esta|estan)|ocupad[oa]s?|vaci[oa]s?|musica"
           r"|volumen|tele|television|altavoz|altavoces"),
)
_JH_HOME_DOMAINS725 = ("light", "switch", "climate", "cover", "lock", "media_player", "fan", "alarm_control_panel")
_JH_HOME_CLASSES725 = {"binary_sensor": ("door", "window", "garage_door", "occupancy", "motion"),
                       "sensor": ("temperature", "humidity")}


def _jh_fold725(text) -> str:
    """Lower case, Latin accents off (Thai vowel and tone marks stay), punctuation to single spaces."""
    s = unicodedata.normalize("NFKD", str(text or "").casefold().replace("’", "'"))
    s = "".join(c for c in s if not "\u0300" <= c <= "\u036f")
    return " ".join(re.sub(r"[?!.,;:\"()\[\]{}¿¡«»…_/\\-]+", " ", s).split())


def _jh_names725(hass):
    """Every name the home goes by: areas and floors with their aliases, and the devices a question can be about."""
    for module, lister in (("area_registry", "async_list_areas"), ("floor_registry", "async_list_floors")):
        try:
            registry = importlib.import_module("homeassistant.helpers." + module).async_get(hass)
            for item in getattr(registry, lister)():
                yield item.name
                yield from (getattr(item, "aliases", None) or ())
        except Exception as exc:
            _LOGGER.debug("JARVIS: %s for the home question check: %s", module, exc)
    try:
        for state in hass.states.async_all():
            domain = state.entity_id.split(".")[0]
            if domain in _JH_HOME_DOMAINS725 or state.attributes.get("device_class") in _JH_HOME_CLASSES725.get(domain, ()):
                yield state.attributes.get("friendly_name")
    except Exception as exc:
        _LOGGER.debug("JARVIS: names for the home question check: %s", exc)


def jh_about_home(hass: HomeAssistant, text) -> bool:
    """True when the message is about the home, or when there is no message to judge."""
    said = _jh_fold725(text)
    if not said:
        return True
    for code, words in _JH_HOME_WORDS725:
        # Thai is written without spaces between words: found anywhere. The others: whole words only.
        rx = unicodedata.normalize("NFKD", words) if code == "th" else r"(?<!\w)(?:" + words + r")(?!\w)"
        if re.search(rx, said):
            return True
    padded = " %s " % said
    for name in _jh_names725(hass):
        name = _jh_fold725(name) if isinstance(name, str) else ""
        if len(name) < 2:
            continue
        thai = any("\u0e00" <= c <= "\u0e7f" for c in name)
        if (name if thai else " %s " % name) in padded:
            return True
    return False


def _area_name(hass: HomeAssistant, area_id: str) -> str:
    try:
        from homeassistant.helpers import area_registry as ar
        reg = ar.async_get(hass)
        area = reg.async_get_area(area_id)
        return area.name if area else area_id
    except Exception:
        return area_id
