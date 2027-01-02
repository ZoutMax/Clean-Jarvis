"""Clean Jarvis step 951: the voice of the VIRTUAL AI tab's robot on other devices than the browser.

With the Robot face chosen (step 950) JARVIS speaks on the same devices as with any other face, in the robot's voice. What the browser
plays gets its effect there (class RobotVoice in virtual-ai.js). This file gives the same effect to what the page causes to be spoken elsewhere:

  page     just before it asks or announces something, and only with the Robot face chosen, the page says so (jarvis/virtual_ai_robot), and it
           takes that back when it is over or the face is left. The note belongs to that one websocket connection and ends with it, at the
           latest. It changes how the voice sounds and nothing else: never what is said, where, or whether the login may
  asked()  is true in the work that such a page's own request started, for as long as the note stands. Only the places that speak for a
           request look at it: an announcement (relay.py), the spoken question before a protected action (voice_confirm.py), a step of a plan
           (agent.py), and Home Assistant's own broadcast. Automations, scripts, other logins, other pages, rooms and what is said later never do
  sound    the normal voice is made by the same speech engine, ffmpeg puts the effect on it (Home Assistant's own ffmpeg, as its ffmpeg
           integration names it), and the speaker gets the result from the address that serves every spoken text (api/tts_proxy, a name that
           cannot be guessed, for a few minutes)
  files    in <config>/.cache/jarvis_robot_voice (Home Assistant leaves .cache out of its backups), under a hash of text, engine, voice and
           effect: the newest KEEP of them, for DAYS days at most (tidied at each start and when a sound is made)

A voice over IP phone takes only Home Assistant's own speech, so it always has the normal voice.
Whatever goes wrong or takes too long: media() gives None, the caller speaks in the normal voice, and the log says it once.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import contextvars
import hashlib
import json
import logging
import os
import sys
import time

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import callback

_LOGGER = logging.getLogger(__name__)
PAGES = "jarvis_robot_voice_pages"   # the connections whose page asks something now, with the Robot face
LOCK = "jarvis_robot_voice_lock"     # one sound is made at a time
NOTE = "jarvis_robot_voice"          # the note's name among the subscriptions of its connection, which Home Assistant ends with it
EFFECT = 1          # another number when the sound changes: files of before are then not used any more
TONE = 1.15         # higher and quicker, as in virtual-ai.js
RATE = 44100
MAKEUP = 2.4        # the small loudspeaker as loud as on the page
SPEECH_WAIT = 20    # seconds for the normal voice
EFFECT_WAIT = 6     # seconds for the effect on it
WAIT = 30           # seconds for both, with the wait for another sound that is being made
CONFIRM_WAIT = 4    # the same for the spoken question before a protected action, whose window for the answer is already running
KEEP, DAYS, FRESH = 40, 7, 600   # files kept, days, and the seconds in which a file is never removed: a speaker may be fetching it
_WORDS = contextvars.ContextVar("jarvis_robot_words", default=None)   # what a satellite is being asked to say in this voice
_WAIT = contextvars.ContextVar("jarvis_robot_wait", default=None)     # how long the sound of those words may take
_told: set = set()


class _OwnError(RuntimeError):
    """A fault that this file words itself: the only one whose text goes to the log (another one may quote what was to be spoken)."""


# ---- the sound
def _tones(tones, long) -> str:
    """Short triangle tones: [Hz at its start, at its end, starts at, long, loud], as chirp() in virtual-ai.js."""
    out = []
    for f0, f1, at, d, loud in tones:
        t, k = f"(t-{at})", f"log({f1}/{f0})"
        wave = f"asin(sin(2*PI*{f0}*{d}/{k}*(exp({k}*{t}/{d})-1)))*2/PI"
        out.append(f"between(t,{at},{at + d:.3f})*{loud}*min(1,min({t}/{min(0.02, d / 4):.4f},({at + d:.3f}-t)/{d * 0.4:.4f}))*{wave}")
    return f"aevalsrc='{'+'.join(out)}':s={RATE}:d={long}"


def filters() -> str:
    """ffmpeg's words for the nodes of RobotVoice, in one row: the small loudspeaker; the clear voice with the hum of a motor and coarse
    steps; its tin (short echoes). A few tones before and after it. The limiter is for a voice that is loud already."""
    same = f"aformat=sample_fmts=fltp:sample_rates={RATE}:channel_layouts=mono"
    return ";".join((
        f"[0:a]{same},asetrate={round(RATE * TONE)},aresample={RATE},highpass=f=190:t=q:w=1.08,"
        f"acompressor=threshold=0.1:ratio=3:attack=4:release=120:knee=8:makeup={MAKEUP},equalizer=f=1700:t=q:w=0.9:g=6,"
        "aeval='val(0)*(0.62+0.5*sin(2*PI*68*t))+0.14*round(val(0)*20)/20',aecho=1:0.6:6.5|13|19.5|26:0.5|0.22|0.1|0.045,"
        f"lowpass=f=5600:t=q:w=1.07,alimiter=limit=0.95:level=0,{same}[voice]",
        f"{_tones(((620, 980, 0, 0.07, 0.06), (1240, 1560, 0.085, 0.06, 0.05)), 0.16)},{same}[before]",
        f"{_tones(((1180, 880, 0.05, 0.08, 0.05), (740, 1040, 0.15, 0.11, 0.05)), 0.32)},{same}[after]",
        "[before][voice][after]concat=n=3:v=0:a=1[out]"))


def command(binary: str, out: str) -> list:
    """The normal voice comes in by its standard input; an MP3 of a constant rate, which every speaker can play, goes to the file."""
    return [binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", "pipe:0", "-filter_complex", filters(), "-map", "[out]",
            "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", out]


async def _effect(binary: str, sound: bytes, out: str) -> None:
    proc = await asyncio.create_subprocess_exec(*command(binary, out), stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _none, said = await asyncio.wait_for(proc.communicate(sound), EFFECT_WAIT)
    finally:
        if proc.returncode is None:   # too slow, or nobody waits for it any more
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode:
        raise _OwnError("ffmpeg: " + (said or b"").decode(errors="replace").strip()[-200:])


# ---- the files
def folder(hass) -> str:
    return hass.config.path(".cache", "jarvis_robot_voice")


def key(text: str, engine: str, language, options) -> str:
    return hashlib.sha256(json.dumps([EFFECT, text, engine, language, options or {}], sort_keys=True, default=str).encode()).hexdigest()[:40]


def _have(path: str) -> bool:
    """The file is there; used now, so it counts as new."""
    try:
        if os.path.getsize(path) > 0:
            os.utime(path)
            return True
    except OSError:
        pass
    return False


def _place(made: str, path: str) -> None:
    if not os.path.getsize(made):
        raise _OwnError("ffmpeg made no sound")
    os.replace(made, path)
    tidy(os.path.dirname(path))


def tidy(where: str, now=None) -> None:
    now, rows = time.time() if now is None else now, []
    for name in os.listdir(where):
        path = os.path.join(where, name)
        try:
            rows.append((os.path.getmtime(path), path))
        except OSError:
            continue
    for n, (at, path) in enumerate(sorted(rows, reverse=True)):
        if now - at > FRESH and (n >= KEEP or now - at > DAYS * 86400 or not path.endswith(".mp3")):
            try:
                os.remove(path)
            except OSError:
                pass


def _gone(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def _file(hass, text: str, engine: str, language, options) -> str:
    from homeassistant.components import tts
    from homeassistant.components.ffmpeg import get_ffmpeg_manager
    where = folder(hass)
    path = os.path.join(where, key(text, engine, language, options) + ".mp3")
    async with hass.data.setdefault(LOCK, asyncio.Lock()):
        if await hass.async_add_executor_job(_have, path):
            return path
        binary = get_ffmpeg_manager(hass).binary
        await hass.async_add_executor_job(lambda: os.makedirs(where, exist_ok=True))
        ask = tts.generate_media_source_id(hass, text, engine=engine, language=language, options={**(options or {}), "preferred_format": "wav"}, cache=False)
        _kind, sound = await asyncio.wait_for(tts.async_get_media_source_audio(hass, ask), SPEECH_WAIT)
        if not sound:
            raise _OwnError("the speech engine gave no sound")
        made = f"{path}.{os.getpid()}.part"
        try:
            await _effect(binary, sound, made)
            await hass.async_add_executor_job(_place, made, path)
        finally:
            await hass.async_add_executor_job(_gone, made)
    return path


async def media(hass, text: str, engine: str, language=None, options=None, wait=None):
    """What a media player is given to say this text as the robot, or None: then the normal voice says it."""
    try:
        from homeassistant.components import tts
        path = await asyncio.wait_for(_file(hass, text, engine, language or None, options or None), wait or WAIT)
        stream = tts.async_create_stream(hass, engine=engine, language=language or None, options=dict(options or {}))
        stream.async_override_result(path)
        _told.clear()
        return stream.media_source_id
    except Exception as exc:  # noqa: BLE001 - never silence, never an error for the one who asked
        why = type(exc).__name__
        said = f"{why}: {exc}" if isinstance(exc, _OwnError) else why
        (_LOGGER.debug if why in _told else _LOGGER.warning)("JARVIS: the robot's voice could not be made, the normal voice speaks (%s)", said)
        _told.add(why)
        return None


# ---- who asked
def asked(hass) -> bool:
    """This code runs for a request of a page that shows the robot, and that request is not over."""
    try:
        pages = hass.data.get(PAGES)
        if not pages:
            return False
        from .optional_pages import JH_CHANNEL   # a household chat in the same browser window is not that page
        return websocket_api.current_connection.get() in pages and not JH_CHANNEL.get()
    except Exception:  # noqa: BLE001
        return False


@websocket_api.websocket_command({vol.Required("type"): "jarvis/virtual_ai_robot", vol.Required("on"): bool})
@callback
def ws_virtual_ai_robot(hass, connection, msg) -> None:
    pages = hass.data.setdefault(PAGES, set())
    if msg["on"]:
        _satellites()
        pages.add(connection)
        connection.subscriptions[NOTE] = lambda: pages.discard(connection)
    else:
        pages.discard(connection)
        connection.subscriptions.pop(NOTE, None)
    connection.send_result(msg["id"])


# ---- who speaks
async def play(hass, text: str, engine: str, language, options, speakers, wait=None) -> bool:
    """On these media players, as tts.speak does it. False: nothing was played, the normal voice has to."""
    sound = await media(hass, text, engine, language, options, wait)
    if not sound:
        return False
    try:
        await hass.services.async_call("media_player", "play_media", player_data(sound, speakers), blocking=False)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS: the robot's voice was not taken, the normal voice speaks: %s", type(exc).__name__)
        return False
    try:
        from .diagnostics.service_health import record_usage   # as for every other spoken text
        record_usage("tts", True)
    except Exception:  # noqa: BLE001
        pass
    return True


def player_data(sound: str, speakers) -> dict:
    return {"entity_id": list(speakers), "media_content_id": sound, "media_content_type": "music", "announce": True}


async def step(hass, domain: str, service: str, data: dict) -> tuple:
    """A step of a plan that speaks, as the service call that says the same as the robot; any other step as it is."""
    if (domain, service) != ("tts", "speak"):
        return domain, service, data
    text, engine, to = data.get("message"), data.get("entity_id"), data.get("media_player_entity_id")
    to = [to] if isinstance(to, str) else to
    sound = await media(hass, text, engine, data.get("language"), data.get("options")) if text and isinstance(engine, str) and to else None
    return ("media_player", "play_media", player_data(sound, to)) if sound else (domain, service, data)


@contextmanager
def words(text, on: bool = True, wait=None):
    """While this runs, a voice satellite that is asked to say exactly this text says it as the robot."""
    token, limit = _WORDS.set(text if on else None), _WAIT.set(wait)
    try:
        yield
    finally:
        _WAIT.reset(limit)
        _WORDS.reset(token)


async def _satellite_media(satellite, text: str):
    """In the voice that this satellite has of its own."""
    try:
        from homeassistant.components import tts
        from homeassistant.components.assist_pipeline import async_get_pipeline
        pipeline = async_get_pipeline(satellite.hass, satellite._resolve_pipeline())
        engine = tts.async_resolve_engine(satellite.hass, pipeline.tts_engine)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: the satellite's voice is not known: %s", exc)
        return None
    options = {"voice": pipeline.tts_voice} if pipeline.tts_voice else None
    return await media(satellite.hass, text, engine, pipeline.tts_language, options, _WAIT.get()) if engine else None


def _satellites() -> None:
    """Home Assistant makes the sound for a satellite itself: the two places where it does are told of words(). Once, when a page with the
    robot first asks something; without such a page Home Assistant is as it was."""
    entity = getattr(sys.modules.get("homeassistant.components.assist_satellite.entity"), "AssistSatelliteEntity", None)
    sound = getattr(entity, "_resolve_announcement_media_id", None)
    if sound is not None and not hasattr(sound, "jh_robot"):
        async def _resolve_announcement_media_id(self, message, media_id, *args, **more):
            if (message and not media_id and message == _WORDS.get()
                    and getattr(getattr(self, "platform", None), "platform_name", None) != "voip"):   # takes only Home Assistant's speech
                media_id = await _satellite_media(self, message)
            return await sound(self, message, media_id, *args, **more)
        _resolve_announcement_media_id.jh_robot = True
        entity._resolve_announcement_media_id = _resolve_announcement_media_id
    handler = getattr(sys.modules.get("homeassistant.components.assist_satellite.intent"), "BroadcastIntentHandler", None)
    handle = getattr(handler, "async_handle", None)
    if handle is not None and not hasattr(handle, "jh_robot"):
        async def async_handle(self, intent_obj):
            if not asked(intent_obj.hass):
                return await handle(self, intent_obj)
            with words(((intent_obj.slots or {}).get("message") or {}).get("value")):
                return await handle(self, intent_obj)
        async_handle.jh_robot = True
        handler.async_handle = async_handle


def _tidy_start(where: str) -> None:
    try:
        tidy(where)
    except OSError:   # no sound was ever made
        pass


def register(hass) -> None:
    websocket_api.async_register_command(hass, ws_virtual_ai_robot)
    hass.async_add_executor_job(_tidy_start, folder(hass))   # old sounds go also when the robot is not used again
