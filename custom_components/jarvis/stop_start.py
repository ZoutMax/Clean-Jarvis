"""jh-stopstart-728 (step 728): "stop <name>" / "start <name>" on the instant path, in en, fr, nl, de, es and th. A light,
switch, fan or humidifier goes the "turn off <name>" / "turn on <name>" way, a media player is stopped or started, a vacuum
stops or starts. Only a name that is exactly one device's counts; anything else is left to the rest of the engine."""
import re
import unicodedata

# (language, "stop" words, "start" words), matched without accents. "stop" and "start" are English and Dutch alike.
_VERBS = (
    ("", r"stop", r"start"),
    ("fr", r"arrete[rz]?|stoppe[rz]?", r"demarre[rz]?|lance[rz]?"),
    ("de", r"stopp|stoppe", r"starte"),
    ("es", r"para|deten", r"arranca|inicia"),
    ("th", r"หยุด", r"เริ่ม"),
)
_ARTICLES = r"(?:the|my|le|la|les|l'|de|het|der|die|das|den|el|los|las)"
_TAIL = r"(?:\s+(?:s'il (?:te|vous) plait|svp|merci|bitte|danke|alsjeblieft|graag|por favor|gracias)|\s*(?:ครับ|ค่ะ|คะ))+$"
# words that name a kind of thing or an activity, never a part of one device's name
_GENERIC = {"all", "everything", "music", "media", "tv", "television", "playback", "video", "film", "movie", "song", "radio",
            "timer", "alarm", "recording", "scene", "light", "lights", "lamp", "lamps", "switch", "fan", "fans", "heater",
            "heating", "vacuum", "talking", "it", "that", "this"}
_SWITCHED = ("light", "switch", "fan", "humidifier")
_OTHER = {"media_player": ("media_stop", "media_play"), "vacuum": ("stop", "start")}


def fold(text):
    s = unicodedata.normalize("NFKD", str(text or "").casefold().replace("’", "'"))
    return " ".join("".join(c for c in s if not "\u0300" <= c <= "\u036f").split())


def parse(text):
    """(language or "", True for start, the name as said) of a "stop/start <name>" order, else None."""
    said = re.sub(unicodedata.normalize("NFKD", _TAIL), "", fold(text).strip(" .!"))
    said = re.sub(r"^(?:(?:hey |ok )?jarvis[ ,]+)?(?:(?:please|can you|could you)[ ,]+)*", "", said)
    said = re.sub(r"(?:[ ,]+(?:please|now|jarvis|thanks|thank you))+$", "", said)
    for code, stop, start in _VERBS:
        gap = r"\s*" if code == "th" else r"\s+"
        for starting, verbs in ((False, stop), (True, start)):
            m = re.fullmatch(unicodedata.normalize("NFKD", r"(?:%s)%s(.+)" % (verbs, gap)), said)
            if m:
                return code, starting, m.group(1).strip()
    return None


def find(hass, name):
    """(entity_id, friendly name) of the one device that goes by the name: exactly, else as whole words inside its name."""
    from .local_engine import _jh_hidden, _jh_is_setting, _jh_one_of
    bare = re.sub(r"^%s(?:\s+|(?<='))" % _ARTICLES, "", name)
    devices = []
    for domain in _SWITCHED + tuple(_OTHER):
        for st in hass.states.async_all(domain):
            if not _jh_is_setting(hass, st.entity_id) and not _jh_hidden(hass, st.entity_id):
                friendly = str(st.attributes.get("friendly_name") or "")
                devices.append((fold(friendly), (st.entity_id, friendly)))
    hits = [d for f, d in devices if f in (name, bare)]
    if not hits and bare and bare not in _GENERIC:
        hits = [d for f, d in devices if re.search(r"(?<!\w)%s(?!\w)" % re.escape(bare), f)]
    if len(hits) > 1:
        return _jh_one_of(hass, hits)[0]   # several: the one in the asker's room, else none
    return hits[0] if hits else None


async def try_stop_start(hass, text, honorific, lang, pending_key, force):
    """The reply to a stop/start order for a named device, else None (the engine goes on as before)."""
    from . import local_engine as le
    from . import local_i18n
    order = parse(text) if "?" not in str(text or "") else None
    if not order:
        return None
    code, starting, name = order
    if name in ("music", "media", "tv", "playback", "the music", "the media", "the tv", "the playback"):
        return None   # the engine's own media order
    found = find(hass, name)
    if not found:
        return None
    entity_id, friendly = found
    domain = entity_id.split(".")[0]
    code = code or le.jh_text_lang_sure(text) or le._output_lang(hass, lang)
    le._JH_LANG.set(code)
    if domain in _SWITCHED:
        res = await le._jh_try_local_inner(hass, "turn %s %s" % ("on" if starting else "off", friendly), honorific,
                                           force=force, lang=code, pending_key=pending_key)
        if res is not None and res.success and code in ("fr", "es", "th", "nl"):   # the engine's lines are en and de
            res = le.LocalResult(text=local_i18n.t("ss_on" if starting else "ss_off", code, name=friendly), success=True)
        return res
    state = str(getattr(hass.states.get(entity_id), "state", "unavailable"))
    if state in ("unavailable", "unknown"):
        return le.LocalResult(text=le._jh_t("jh_unavailable_nochange", name=friendly, h=honorific), success=False)
    service = _OTHER[domain][1 if starting else 0]
    if le._needs_confirmation(hass, service, entity_id):
        return None
    done = await le._seam_execute(hass, domain, service, {"entity_id": entity_id}, blocking=True, action=service)
    key = ("ss_started" if starting else "ss_stopped") if done else "ss_failed"
    return le.LocalResult(text=local_i18n.t(key, code, name=friendly, h=honorific), success=done)
