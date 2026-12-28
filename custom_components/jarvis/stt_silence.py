"""Clean Jarvis step 715: silence is not a question.

Whisper writes words for a recording without speech: it learned from video subtitles, so silence becomes "Thank you." or "Thank you for
watching, please subscribe". The Assist pop-up's open microphone then sent that to the assistant as if somebody had said it. Two layers:

  * In Home Assistant (async_setup, every speech-to-text entity: the pop-up, voice satellites): a transcript without a letter or digit,
    or made only of video outro sentences (OUTRO), becomes an empty one. Home Assistant then ends the turn itself ("no text recognized")
    and no assistant is asked. Judged on the whole text, so "please thank Anna for watching the dog" is left alone.
  * In a Whisper server of your own (faster-whisper): worker_options() gives the settings that keep silence away from the model (its voice
    activity filter; no text of an earlier window as a prompt) and clean() also drops a lone "Thank you." when the recording held next to
    no speech. Only the server knows that, Home Assistant gets the bare text; so a "Thank you." said on purpose always works. This file has
    no other JARVIS imports, a server can use a copy of it. The WHISPER_* variables change the defaults.

Measured with large-v3-turbo (digital silence, white and pink noise, hum; en / fr / th): without the filter every clip became text, with it
none did, and short spoken commands all stayed. That model says "no speech: 0.00" also for pure silence, so the filter does the work and
no_speech_threshold only helps other models.
"""
from __future__ import annotations

import logging
import re

_LOGGER = logging.getLogger(__name__)

# What Whisper writes for silence and nobody says to an assistant: whole sentences only. English, and the one French line seen in the test.
OUTRO = (
    r"(?:thank you|thanks)(?: so much| very much)?(?: all| everyone| guys)? for (?:watching|viewing)(?: (?:this|the|my|our) videos?)?",
    r"(?:please )?(?:like(?: comment)? and )?subscribe(?: to (?:my|our|the|this) channel)?(?: and (?:hit|press|click) (?:that|the) (?:like|bell|subscribe) (?:button|icon))?",
    r"(?:please |don't forget to )(?:hit|press|click) (?:that|the) (?:like|bell|subscribe) (?:button|icon)",
    r"(?:i'll |i will )?see you (?:in the|in my) next (?:video|one)",
    r"(?:subtitles|captions) by .+",
    r"sous-titrage st'? ?501",
)
_OUTRO = re.compile(r"(?:(?:%s)(?: and)?\s*)+" % "|".join(OUTRO))
# Said on purpose too: dropped only when the recording held next to no speech (seen for silence in en / fr / th).
MAYBE = {"thank you", "thanks", "thank you very much", "you", "bye", "let's go", "merci", "c'est parti", "ขอบคุณครับ", "ขอบคุณค่ะ"}

WORKER = {"WHISPER_VAD": 1, "WHISPER_VAD_THRESHOLD": 0.5, "WHISPER_VAD_MIN_SPEECH_MS": 100, "WHISPER_VAD_MIN_SILENCE_MS": 1000,
          "WHISPER_VAD_PAD_MS": 400, "WHISPER_NO_SPEECH": 0.6, "WHISPER_LOG_PROB": -1.0, "WHISPER_MIN_SPEECH_S": 0.25}


def normal(text) -> str:
    """Lower case, one kind of apostrophe, no other punctuation, single spaces."""
    t = str(text or "").casefold().replace("\u2019", "'")
    return " ".join(re.sub(r"[^\w\s'\-]|_", " ", t).split())


def clean(text, speech_s=None, no_speech=None, env=None) -> str:
    """The transcript, or "" when it is only what Whisper writes for silence. speech_s: seconds of speech the voice filter found;
    no_speech: the model's own no-speech probability; None = not known, then only the text counts."""
    t = normal(text)
    if not re.search(r"\w", t) or _OUTRO.fullmatch(t):
        return ""
    silent = (speech_s is not None and speech_s < setting(env, "WHISPER_MIN_SPEECH_S")) or (
        no_speech is not None and no_speech >= setting(env, "WHISPER_NO_SPEECH"))
    return "" if silent and t in MAYBE else text


# ---- a Whisper server of your own
def setting(env, key) -> float:
    try:
        return float((env or {}).get(key, WORKER[key]))
    except (TypeError, ValueError):
        return float(WORKER[key])


def worker_options(env=None) -> dict:
    """Arguments for faster-whisper's WhisperModel.transcribe."""
    out = {"no_speech_threshold": setting(env, "WHISPER_NO_SPEECH"), "log_prob_threshold": setting(env, "WHISPER_LOG_PROB"),
           "condition_on_previous_text": False, "vad_filter": setting(env, "WHISPER_VAD") > 0}
    if out["vad_filter"]:
        out["vad_parameters"] = {"threshold": setting(env, "WHISPER_VAD_THRESHOLD"),
                                 "min_speech_duration_ms": int(setting(env, "WHISPER_VAD_MIN_SPEECH_MS")),
                                 "min_silence_duration_ms": int(setting(env, "WHISPER_VAD_MIN_SILENCE_MS")),
                                 "speech_pad_ms": int(setting(env, "WHISPER_VAD_PAD_MS"))}
    return out


def transcribe(model, audio, env=None, **kwargs) -> str:
    """One recording to text, silence to ""."""
    options = worker_options(env)
    segments, info = model.transcribe(audio, **{**kwargs, **options})
    segments = list(segments)
    speech = None
    if options["vad_filter"] and getattr(info, "duration_after_vad", None) is not None:
        speech = info.duration_after_vad - 2 * options["vad_parameters"]["speech_pad_ms"] / 1000   # without what is kept around it
        if info.duration_after_vad >= getattr(info, "duration", 0) - 0.05:
            speech = info.duration_after_vad   # nothing was cut: a short clip that is speech from end to end
    return clean(" ".join(s.text for s in segments), speech, min((s.no_speech_prob for s in segments), default=None), env)


# ---- Home Assistant
async def async_setup(hass, entry) -> None:
    """Wraps the call with which Home Assistant asks a speech-to-text entity, while JARVIS is loaded."""
    from homeassistant.components import stt
    cls = getattr(stt, "SpeechToTextEntity", None)
    original = getattr(cls, "internal_async_process_audio_stream", None)
    if original is None or not hasattr(stt, "SpeechResult"):
        _LOGGER.info("JARVIS: this Home Assistant has no speech-to-text entities to filter")
        return

    async def internal_async_process_audio_stream(self, metadata, stream):
        result = await original(self, metadata, stream)
        try:
            if result.text and not clean(result.text):
                _LOGGER.debug("Speech to text: silence, nothing was said")   # never the words
                return stt.SpeechResult("", result.result)
        except Exception as exc:  # noqa: BLE001 - never in the way of what was said
            _LOGGER.debug("Speech to text: not filtered (%s)", type(exc).__name__)
        return result

    cls.internal_async_process_audio_stream = internal_async_process_audio_stream

    def stop() -> None:
        if cls.internal_async_process_audio_stream is internal_async_process_audio_stream:   # else somebody wrapped it later
            cls.internal_async_process_audio_stream = original
    entry.async_on_unload(stop)
