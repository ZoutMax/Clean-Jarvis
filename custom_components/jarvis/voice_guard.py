"""Voice guard (step 571): a voice turn whose transcript is only room noise is not answered with a status dump.

A satellite that wakes by mistake, or keeps listening, can hand the pipeline a transcript such as "Erase, Erase, Erase, Erase" or a
string of unrelated nouns. The relevance gate (conversation.py) lets such text through in a quiet room, so JARVIS answered it.
This module sorts a VOICE transcript before the local engine or the AI sees it:

    "ignore"  clear garbage: no letters, one repeated word, mostly words without a vowel, a lone one or two letters, a bare filler,
              or one of the stock phrases a speech model invents from silence ("thanks for watching"). JARVIS stays silent.
    "ask"     borderline: a lone word or a run of five or more short fragments with no command, question or JARVIS in it. JARVIS
              answers with one short line, "Did you call me?".
    None      anything else, and always when JARVIS has just asked a question (the answer may be one odd word), or the turn
              carries the name JARVIS, a command verb, a question word or a device word.

Only voice turns (a satellite device) are sorted; typed chat never reaches this module. No home is named here: the device and room
words are read from Home Assistant.
"""
from __future__ import annotations

import re
import time

_TOKEN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)
_VOWEL = re.compile(r"[aeiouyà-æè-ïò-öø-ý]", re.I)
_LATIN = re.compile(r"^[a-zà-ÿ'’]+$", re.I)

# short words that are a real turn on their own (an answer, a stop, a greeting): never garbage, never a question back
SAFE = frozenset({
    "yes", "no", "yeah", "yep", "nope", "ok", "okay", "sure", "stop", "cancel", "help", "please", "thanks", "thank", "bye", "goodbye",
    "hi", "hello", "hey", "morning", "evening", "night", "afternoon", "good", "wait", "quiet", "enough", "again", "repeat", "louder",
    "on", "off", "up", "down", "more", "less", "all", "none", "both", "continue", "next", "back", "mute", "unmute",
    "ja", "nein", "doch", "bitte", "danke", "hallo", "oui", "non", "merci", "salut", "bonjour", "bonsoir", "nee", "dank", "hoi",
})
# noises and fillers: no meaning without a command next to them
FILLER = frozenset({
    "uh", "um", "umm", "uhm", "er", "erm", "hm", "hmm", "mm", "mmm", "ah", "aah", "oh", "ooh", "eh", "huh", "ha", "haha", "so",
    "well", "like", "the", "a", "and", "but", "i", "you", "it",
})
# what a speech model writes for silence or music (kept short, matched as a whole phrase or its start)
STOCK = ("thanks for watching", "thank you for watching", "please subscribe", "subtitles by", "subtitled by", "amara.org",
         "see you in the next", "bye bye", "like and subscribe")

_VOCAB = {"at": 0.0, "words": frozenset()}
_VOCAB_TTL = 60.0
_ASK = {"en": "Did you call me?", "de": "Haben Sie mich gerufen?", "fr": "Vous m'avez appelé ?", "nl": "Riep je me?"}


def tokens(text) -> list:
    return [t.lower().replace("’", "'") for t in _TOKEN.findall(text or "")]


def _signals():
    """Command verbs, question starters and device words, shared with the relevance gate."""
    try:
        from .conversation import _COMMAND_VERBS, _DOMAIN_KEYWORDS, _QUESTION_STARTS
        return _COMMAND_VERBS, _QUESTION_STARTS, _DOMAIN_KEYWORDS
    except Exception:  # noqa: BLE001
        return frozenset({"turn", "set", "open", "close", "play", "stop", "switch", "what", "is", "are"}), frozenset({"what", "who", "how"}), frozenset()


def vocabulary(hass) -> frozenset:
    """Words of the home: area names and the names of devices that can be controlled, read live and cached for a minute."""
    now = time.monotonic()
    if _VOCAB["words"] and now - _VOCAB["at"] < _VOCAB_TTL:
        return _VOCAB["words"]
    words = set()
    try:
        from homeassistant.helpers import area_registry as ar
        for area in ar.async_get(hass).async_list_areas():
            for n in (area.name, *(getattr(area, "aliases", None) or ())):
                words.update(t for t in tokens(n) if len(t) > 2)
        for dom in ("light", "switch", "climate", "cover", "fan", "media_player", "lock", "scene", "script", "vacuum", "camera"):
            for st in hass.states.async_all(dom):
                words.update(t for t in tokens(st.attributes.get("friendly_name") or "") if len(t) > 2)
    except Exception:  # noqa: BLE001
        pass
    _VOCAB.update(at=now, words=frozenset(words))
    return _VOCAB["words"]


def classify(hass, text, open_question: bool = False):
    """"ignore", "ask" or None (let it through) for one voice transcript."""
    toks = tokens(text)
    if not toks:
        return "ignore"
    low = " ".join((text or "").lower().split())
    if "jarvis" in toks:
        return None
    if open_question:
        return None   # JARVIS just asked something: any short answer is an answer
    verbs, questions, device_words = _signals()
    first = toks[0]
    if first in verbs or first in questions:
        return None
    if any(low.startswith(s) or low.rstrip(" .!?") == s for s in STOCK):
        return "ignore"
    n = len(toks)
    if n <= 3 and all(t in FILLER for t in toks):
        return "ignore"
    if all(t in SAFE for t in toks):
        return None
    # a transcript that starts in another script (Thai, Chinese, Japanese, ...) is not judged: the word splitting and the length rules
    # below are made for Latin text and would drop a plain "no" or "turn on the light" as noise
    if not _LATIN.match(first):
        return None
    # one word said again and again, with no real word beside it
    if n >= 3 and len(set(toks)) / n <= 0.5 and not any(t in verbs or t in SAFE for t in toks):
        return "ignore"
    # mostly strings with no vowel (a Latin-script transcript only: other scripts are not judged here)
    latin = [t for t in toks if _LATIN.match(t)]
    if latin:
        bad = [t for t in latin if len(t) >= 3 and not _VOWEL.search(t)]
        if len(bad) * 2 >= n:
            return "ignore"
    if n == 1 and len(toks[0]) <= 2:
        return "ignore"
    # a run of short fragments with no command or question in any of them ("Heater, Penguin, Chair, ..."): device words in it
    # do not make it an order
    frags = [f for f in re.split(r"[,.;!?…]+", text or "") if tokens(f)]
    if len(frags) >= 5 and all(len(tokens(f)) <= 2 for f in frags) and not any(tokens(f)[0] in verbs or tokens(f)[0] in questions for f in frags):
        return "ask"
    if any(t in questions or t in device_words for t in toks):
        return None
    if n == 1:
        return None if toks[0] in vocabulary(hass) else "ask"
    return None


def ask_text(language: str = "en") -> str:
    return _ASK.get((language or "en").split("-")[0].lower(), _ASK["en"])
