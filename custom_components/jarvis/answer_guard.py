"""jh-guard-726 (step 726): no invention. A reply the model gave without any tool call may only state what it was given. For a
question about a state or a count, or one that names a device or area of the home, a number that is nowhere in this turn's prompt, or a state outside the
home, becomes "I cannot check that from here". When the message itself cannot be made sense of, the line asks to say it again. A claim that a device or area "does not exist" is dropped when one of that name exists."""
import logging
import re
import time
import unicodedata

_LOGGER = logging.getLogger(__name__)

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
# Words are matched on the folded text (lower case, no Latin accents, no punctuation).
_STATE = (
    ("en", r"how (?:many|much)\b|\b(?:is|are) (?:my|our|there|any)\b|\b(?:does|do) (?:my|our)\b"
           r"|\b(?:is|are) the(?: \w+){1,3} (?:finished|done|ready|complete|online|offline|running|on|off|empty|full)\b"
           r"|\bhow (?:warm|cold|hot) is\b|\bwhat(?: is| s)? the (?:current )?(?:temperature|humidity) (?:in|of)\b"
           r"|\b(?:do|does) (?:i|we|you) have\b|^any\b|\b(?:downloading|playing|running|left|remaining)\b|\bin the library\b"
           r"|\b(?:which|what)(?: \w+)? (?:is|are) (?:my|our|in|on)\b"),
    ("fr", r"\bcombien\b|\by a t il\b|\best ce (?:qu il y a|que (?:le|la|les|mon|ma|mes)\b)|\b(?:as tu|avons nous|ai je) (?:des|de|un|une)\b"
           r"|\b(?:telechargement|telecharge|restants?|reste t il)\b|\bdans la bibliotheque\b|\bquel(?:le)?s? \w+ (?:sont|est|y a)\b"),
    ("de", r"\bwie ?viele?\b|\bgibt es\b|\b(?:lauft|laufen|heruntergeladen|ubrig)\b|\bin der bibliothek\b|\bwelche \w+ (?:sind|ist)\b"),
    ("nl", r"\bhoeveel\b|\b(?:zijn|is) er\b|\b(?:downloaden|gedownload|speelt|draait)\b|\bin de bibliotheek\b|\bwelke \w+ (?:zijn|is)\b"),
    ("es", r"\bcuant[oa]s?\b|\bhay\b|\b(?:descargando|reproduciendo|quedan?)\b|\ben la biblioteca\b|\b(?:que|cual) \w+ (?:esta|estan|son)\b"),
    ("th", r"กี่|เท่าไหร่|เท่าไร|ตอนนี้|กำลัง|เหลือ|ในคลัง|ในห้องสมุด|มี.*(?:ไหม|มั้ย|หรือเปล่า|หรือยัง|บ้าง)"),
)
# "now" and its kind make a state question only when the message is a question
_NOW = (("en", r"\b(?:currently|now|at the moment)\b"), ("fr", r"\b(?:actuellement|maintenant|en ce moment)\b"),
        ("de", r"\b(?:gerade|momentan|derzeit|aktuell|jetzt)\b"), ("nl", r"\b(?:momenteel|nu|op dit moment)\b"),
        ("es", r"\b(?:actualmente|ahora|en este momento)\b"))
_ASKS = re.compile(r"(?:what|which|is|are|do|does|who|how|any|quel|quelle|est|was|welche|wat|welke|que|cual)\b")
_MATH_STRONG = re.compile(r"\b(?:plus|minus|multiplied|divided|square root|calculate|calcule|berechne|bereken|calcula)\b|บวก|คูณ|คำนวณ")
_MATH_WEAK = re.compile(r"\b(?:times|half|double|triple|percent|sum|add|subtract|convert|fois|moins|divise|moitie|convertis|mal"
                        r"|geteilt|halfte|keer|gedeeld|helft|mas|menos|dividido|mitad|convierte)\b|ลบ|หาร|แปลง")
# a question for advice or history is knowledge, also when it names a kind of device the home has
_ADVICE = re.compile(r"\b(?:should|would|best|ideal|recommend\w*|history|invented|devrait|conseil\w*|meilleure?|histoire|invente"
                     r"|sollte|empfehl\w*|beste|geschichte|erfunden|zou|geschiedenis|uitgevonden|deberia|mejor|historia|invento)\b"
                     r"|ควร|แนะนำ|ประวัติ")
# question words and request verbs: without one of these, a home word or a name of the home, a message is not understood
_SENSE = re.compile(
    r"\b(?:what|which|who|whose|where|when|why|how|is|are|was|were|am|do|does|did|has|have|can|could|would|will|should|shall"
    r"|tell|show|give|explain|say|write|sing|read|play|send|remind|remember|search|find|add|check|translate|list|make|set|turn"
    r"|switch|open|close|lock|unlock|stop|start|pause|resume|help|please|thanks?|hello|hi|good"
    r"|quoi|quel(?:le)?s?|qui|ou|quand|pourquoi|comment|combien|est|sont|peux|pouvez|dis|dites|donne|montre|explique|raconte"
    r"|ecris|lis|joue|envoie|rappelle|cherche|trouve|ajoute|allume|eteins|ouvre|ferme|mets|arrete|demarre|lance|merci|bonjour"
    r"|was|wer|wo|wann|warum|wie|welche[rs]?|ist|sind|kann|kannst|sag|zeig|erklar\w*|spiel\w*|suche|finde|schalte?|mach|bitte"
    r"|danke|hallo|wat|wie|waar|wanneer|waarom|hoe|welke|is|zijn|kan|kun|zeg|toon|vertel|speel|zoek|vind|zet|doe|bedankt|hoi"
    r"|que|quien|donde|cuando|por que|como|cual(?:es)?|cuant[oa]s?|es|esta|puedes|puede|di|dime|muestra|explica|pon|busca"
    r"|enciende|apaga|abre|cierra|gracias|hola)\b"
    r"|อะไร|ทำไม|เมื่อไหร่|ที่ไหน|ใคร|ยังไง|อย่างไร|กี่|เท่าไหร่|เท่าไร|ไหม|มั้ย|เปิด|ปิด|บอก|ช่วย|ขอ|หยุด|เริ่ม|ตั้ง|เล่น|หา|อ่าน"
    r"|ส่ง|เตือน|สวัสดี")
_HONEST = re.compile(r"\b(?:cannot|can ?t|don ?t know|do not know|not able|unable|not sure|no access|no way to|no information"
                     r"|(?:don ?t|do not) have (?:access|a way|the|any way|information|that information)|ne (?:peux|sais) pas"
                     r"|weiss (?:ich )?nicht|kann \w*(?: \w+){0,3} nicht|weet (?:ik )?(?:het )?niet|kan \w*(?: \w+){0,3} niet"
                     r"|no puedo|no lo se|no tengo (?:acceso|informacion))\b|ไม่สามารถ|ไม่ทราบ|ตรวจสอบไม่ได้")
_GONE = re.compile(r"\b(?:does not exist|do not exist|doesn ?t exist|no such|n existe pas|aucun appareil (?:de ce nom|nomme)"
                   r"|existiert nicht|bestaat niet|no existe)\b|ไม่มีอุปกรณ์|ไม่มีอยู่")


def _fold(text):
    from .home_state import _jh_fold725
    return _jh_fold725(str(text or "").replace("'", " ").replace("’", " "))


def _rx(pattern, text):
    return re.search(unicodedata.normalize("NFKD", pattern), text)


def _numbers(text):
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", str(text or ""))
    return [float(n.replace(",", ".")) for n in _NUM.findall(text)]


def _given(sent):
    parts = []
    for m in sent or []:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            parts.extend(str(p.get("text", "")) for p in c if isinstance(p, dict))
    return "\n".join(parts)


def _invented_number(reply, given):
    """True when the reply holds a number the model was not given (a rounded value and the 12 / 24 hour clock count as given)."""
    said = _numbers(reply)
    if not said:
        return False
    have = set(_numbers(given))
    for hour in re.findall(r"(?<!\d)(\d{1,2}):\d\d", given):
        have.add(float(int(hour) + 12 if int(hour) < 12 else int(hour) - 12))
    return any(v not in have and not any(h != int(h) and v == int(v) and abs(h - v) <= 0.5 for h in have) for v in said)


def _arithmetic(user_text):
    folded = _fold(user_text)
    count = len(_numbers(user_text))
    return count >= 2 or bool(_rx(_MATH_STRONG.pattern, folded)) or (count == 1 and bool(_rx(_MATH_WEAK.pattern, folded)))


def _state_language(user_text):
    """The language of a question about a state or a count, else ""."""
    said = _fold(user_text)
    for code, pattern in _STATE:
        if _rx(pattern, said):
            return code
    if str(user_text or "").rstrip().endswith("?") or _ASKS.match(said):
        for code, pattern in _NOW:
            if _rx(pattern, said):
                return code
    return ""


def _names_home(hass, text):
    """True when the text holds the name of an area, a floor or a device of the home."""
    from .home_state import _jh_names725
    padded = " %s " % _fold(text)
    for name in _jh_names725(hass):
        name = _fold(name) if isinstance(name, str) else ""
        if len(name) >= 3 and name not in ("home", "house") and " %s " % name in padded:
            return True
    return False


def _denies_existing(hass, reply):
    return bool(_rx(_GONE.pattern, _fold(reply))) and _names_home(hass, reply)


def _unclear(hass, user_text):
    """True when nothing in the message can be made sense of (garbled speech recognition)."""
    said = _fold(user_text)
    if not said or _rx(_SENSE.pattern, said) or _numbers(user_text) or _arithmetic(user_text) or _state_language(user_text):
        return False
    from .home_state import jh_about_home
    return not (jh_about_home(hass, user_text) or _names_home(hass, user_text))


def reason(hass, user_text, reply, sent, acted):
    """Why the reply is not grounded, or "" when it may be said."""
    if _denies_existing(hass, reply):
        return "says something that exists does not exist"
    if acted or not str(reply or "").strip() or str(reply).rstrip().endswith("?") or _rx(_HONEST.pattern, _fold(reply)):
        return ""
    if _unclear(hass, user_text):
        from .home_state import jh_about_home
        if _invented_number(reply, _given(sent)):
            return "number that is nowhere in what the model was given, for an unclear request"
        return "state of the home for an unclear request" if jh_about_home(hass, reply) else ""
    if _arithmetic(user_text):
        return ""
    state = _state_language(user_text)
    if not state and (_rx(_ADVICE.pattern, _fold(user_text)) or not _names_home(hass, user_text)):
        return ""   # general talk and knowledge (a year in a history answer) is not something JARVIS could check
    if _invented_number(reply, _given(sent)):
        return "number that is nowhere in what the model was given"
    if state and not _numbers(reply):
        from .home_state import jh_about_home
        if not jh_about_home(hass, user_text):
            return "state or count without any check"
    return ""


def _language(user_text, user_input):
    from . import local_i18n
    if re.search("[\u0e00-\u0e7f]", user_text):
        return "th"
    code = _state_language(user_text)
    if not code:
        try:
            from .local_engine import jh_text_language
            code = jh_text_language(user_text)
        except Exception:  # noqa: BLE001
            code = ""
    if code not in local_i18n._TEMPLATES:
        code = str(getattr(user_input, "language", "") or "en").split("-")[0]
    return code


async def _flag(hass, question, answer, user_input, why):
    """The dropped reply goes on the Answer watcher's list while the watcher is on."""
    try:
        from . import optional_extras as ox
        if not ox.enabled(hass, "watch"):
            return
        rows = await ox._watch_store(hass)
        uid = getattr(getattr(user_input, "context", None), "user_id", None) or ""
        rows.append({"ts": round(time.time(), 1), "user_id": uid, "who": "?" if uid else "voice, no login",
                     "source": getattr(user_input, "device_id", None) or "", "q": question[:1000], "a": answer[:2000],
                     "why": ["reply replaced: " + why]})
        ox._prune(hass, rows)
        await ox._watch_save(hass)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: guard flag: %s", type(exc).__name__)


async def check(hass, reply, user_input, sent, acted, honorific="sir"):
    """The reply to give: the model's own, or "I cannot check that from here". Never fatal: on any error the reply stays."""
    try:
        text = str(getattr(user_input, "text", "") or "")
        why = reason(hass, text, reply, sent, acted)
        if not why:
            return reply
        from . import local_i18n
        if _unclear(hass, text):   # the language of a garbled message is the voice pipeline's, not a guess from its words
            key, code = "didnt_catch", str(getattr(user_input, "language", "") or "en").split("-")[0]
            code = "th" if re.search("[\u0e00-\u0e7f]", text) else code
        else:
            key, code = "cannot_check", _language(text, user_input)
        line = local_i18n.t(key, code, h="sir" if honorific is None else honorific)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: answer guard: %s", exc)
        return reply
    try:
        from .websocket import jarvis_log
        jarvis_log("GUARD", "%s - dropped reply: %s" % (why, str(reply)[:200]))
    except Exception:  # noqa: BLE001
        pass
    await _flag(hass, text, str(reply), user_input, why)
    try:
        from .text_tidy import tidy_address
        line = tidy_address(line)
    except Exception:  # noqa: BLE001
        pass
    return line
