"""Clean Jarvis step 533: learn from "be quiet".

When a person hushes JARVIS ("be quiet", "stop", "tais-toi"), declines a suggestion or dismisses a proactive notice, the KIND of that
proactive message (its category or topic: whatever the message carried, never a fixed list) is remembered. JARVIS then says and proposes
less about that kind:
  * spoken announcements and phone info pushes of that kind are held back while the learned strength is at least SUPPRESS_AT (a hush is
    1.0, a declined suggestion or a dismissed notice 0.6); below that the kind may still be said, but at most once per gap that shrinks
    with the strength;
  * suggestions (pattern engine) and review proposals of that kind raise their bar (suggestions) or are not proposed (reviews) while muted;
  * every hush FADES linearly to nothing over FADE_DAYS (30), per kind and per household, so a topic comes back by itself;
  * safety and security alerts are NEVER held back and never learned from (critical or high urgency, or a topic that names fire, smoke,
    leak, intrusion, alarm, security ...);
  * privacy: feedback of a login that is no administrator is stored under that login and applies only to notices addressed to that person;
    the household list (the administrator's Settings card, with a forget button) holds only administrator / satellite feedback.
Stored in jarvis/quiet_kinds.json (written off the event loop), nothing else. Test: test_step533.py.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import unicodedata
from collections import deque

_LOGGER = logging.getLogger(__name__)

HOUSEHOLD = "household"
FADE_DAYS = 30
FADE_S = FADE_DAYS * 86400.0
SUPPRESS_AT = 0.5
W_HUSH = 1.0
W_DISMISS = 0.6
MAX_STRENGTH = 3.0
RECENT_S = 180.0          # "be quiet" is about a proactive message of the last 3 minutes
BARE_STOP_S = 60.0        # a bare "stop" only within the last minute (it may be meant for something else)
PATH = None               # tests set this; else jarvis/quiet_kinds.json under the Home Assistant config

_LOCK = threading.Lock()
_EV = None                # list of {"kind", "owner", "ts", "w", "src"}
_LAST = {"spoken": deque(maxlen=6), "notice": deque(maxlen=6)}
_ALLOWED_AT: dict = {}

_SAFETY_WORDS = frozenset((
    "intrusion", "intruder", "hazard", "lockdown", "smoke", "leak", "flood", "gas", "fire", "carbon", "monoxide", "security", "alarm",
    "break", "burglar", "safety", "quake", "storm", "failure", "forced", "tamper", "panic", "sos", "emergency", "freeze", "freezing",
    "critical", "danger", "evacuate", "siren"))

TEXT = {
    "en": {"ok": "Understood, I will say less about %(kind)s.",
           "safety": "Understood. Safety and security alerts still come through.",
           "kind_default": "that"},
    "fr": {"ok": "Compris, j'en parlerai moins : %(kind)s.",
           "safety": "Compris. Les alertes de sécurité continuent d'arriver.",
           "kind_default": "cela"},
}


def _lang(language) -> str:
    return "fr" if str(language or "").lower().startswith("fr") else "en"


def _plain(text) -> str:
    t = unicodedata.normalize("NFKD", str(text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("’", "'").replace("`", "'")
    t = re.sub(r"[^a-z0-9']+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ---- phrases (English + French) --------------------------------------------------------------------------------------------------------
_LEAD = r"(?:(?:hey |ok |okay )?jarvis )?(?:please |s'il te plait |s'il vous plait |stp |svp )?(?:jarvis )?"
_TAIL = r"(?: (?:please|sir|madame|monsieur|s'il te plait|s'il vous plait|stp|svp|jarvis|now|maintenant))*"
_HUSH = [
    r"be quiet", r"quiet", r"shut up", r"hush", r"silence", r"stop talking", r"stop it", r"stop that", r"that's enough", r"enough",
    r"stop (?:telling|bothering|notifying|nagging) me(?: (?:about|with) (?:that|this|it))?", r"don't tell me that again", r"no more of that",
    r"leave me alone", r"enough already",
    r"tais toi", r"tais-toi", r"ferme la", r"silence", r"ca suffit", r"assez", r"arrete de parler", r"arrete ca", r"arrete",
    r"ne me dis plus ca", r"plus de ca", r"laisse moi tranquille", r"stop ca",
]
_BARE = [r"stop", r"stop stop"]
_HUSH_RE = re.compile(r"^" + _LEAD + r"(?:" + "|".join(_HUSH) + r")" + _TAIL + r"$")
_BARE_RE = re.compile(r"^" + _LEAD + r"(?:" + "|".join(_BARE) + r")" + _TAIL + r"$")


def match_hush(text) -> str:
    """"hush" for an explicit be-quiet sentence, "bare" for a plain "stop", else ""."""
    t = _plain(text).replace("-", " ")
    t = re.sub(r"\s+", " ", t)
    if not t or len(t) > 60:
        return ""
    if _HUSH_RE.match(t):
        return "hush"
    if _BARE_RE.match(t):
        return "bare"
    return ""


# ---- kinds ---------------------------------------------------------------------------------------------------------------------------
def kind_of(category=None, kind=None, tag=None) -> str:
    """The topic of a proactive message: its kind, else its category, else its tag, as a short slug ("" when it carries none)."""
    for v in (kind, category, tag):
        s = re.sub(r"[^a-z0-9]+", "_", str(v or "").lower()).strip("_")
        s = "_".join(p for p in s.split("_") if p and not p.isdigit())
        if s:
            return "_".join(s.split("_")[:3])[:40]
    return ""


def is_safety(kind="", urgency=None, category=None) -> bool:
    if str(urgency or "").lower() in ("critical", "high"):
        return True
    if str(category or "").lower() == "alert":
        return True
    words = set(re.split(r"[^a-z0-9]+", str(kind or "").lower()))
    return bool(words & _SAFETY_WORDS)


# ---- store -----------------------------------------------------------------------------------------------------------------------------
def _path() -> str:
    if PATH:
        return PATH
    try:
        from .paths import config_path_str
        return config_path_str("jarvis", "quiet_kinds.json")
    except Exception:  # noqa: BLE001
        return "quiet_kinds.json"


def _load() -> list:
    global _EV
    if _EV is not None:
        return _EV
    ev = []
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        for e in data.get("events", []):
            if e.get("kind") and e.get("owner"):
                ev.append({"kind": str(e["kind"]), "owner": str(e["owner"]), "ts": float(e["ts"]), "w": float(e.get("w", 1.0)),
                           "src": str(e.get("src", ""))})
    except Exception:  # noqa: BLE001 - none yet, or unreadable: start empty
        ev = []
    if _EV is None:   # the read at start runs in a worker: what was added meanwhile stays
        _EV = ev
    return _EV


def _save_now() -> None:
    try:
        with _LOCK:
            path = _path()
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"events": list(_EV or [])}, f)
            os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("quiet kinds persist failed: %s", exc)


def _save() -> None:
    """Off the event loop when there is one (jh-loop-io)."""
    try:
        import asyncio
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        loop.run_in_executor(None, _save_now)
    else:
        _save_now()


def reset() -> None:
    """Tests: forget the in-memory state."""
    global _EV
    _EV = None
    _ALLOWED_AT.clear()
    for d in _LAST.values():
        d.clear()


def _prune(now) -> None:
    ev = _load()
    ev[:] = [e for e in ev if now - e["ts"] < FADE_S]


# ---- strength ------------------------------------------------------------------------------------------------------------------------
def strength(kind: str, owners=(HOUSEHOLD,), now=None) -> float:
    """What the hushes of this kind still weigh: each fades linearly from its weight to 0 over FADE_DAYS; capped."""
    now = time.time() if now is None else now
    owners = tuple(owners)
    s = 0.0
    for e in _load():
        if e["kind"] == kind and e["owner"] in owners:
            age = now - e["ts"]
            if 0 <= age < FADE_S:
                s += e["w"] * (1.0 - age / FADE_S)
    return min(MAX_STRENGTH, s)


def _owners(owner) -> tuple:
    return (HOUSEHOLD,) if not owner or owner == HOUSEHOLD else (HOUSEHOLD, str(owner))


def muted(kind: str, owner=None, now=None) -> bool:
    return bool(kind) and strength(kind, _owners(owner), now) >= SUPPRESS_AT


def gate(*, category=None, urgency=None, kind=None, tag=None, owner=None, now=None) -> str:
    """"" when the message may go out, else why it is held back. Safety / security never; below SUPPRESS_AT one message per gap."""
    now = time.time() if now is None else now
    k = kind_of(category, kind, tag)
    if not k or is_safety(k, urgency, category):
        return ""
    s = strength(k, _owners(owner), now)
    if s <= 0:
        return ""
    if s >= SUPPRESS_AT:
        return "quiet topic %s (you asked for less of it)" % k
    gap = 2 * 86400.0 * (s / SUPPRESS_AT)
    key = (k, owner or HOUSEHOLD)
    last = _ALLOWED_AT.get(key)
    if last is not None and now - last < gap:
        return "quiet topic %s (fading)" % k
    _ALLOWED_AT[key] = now
    return ""


def bar_delta(kind: str, owner=None, now=None) -> float:
    """How much higher a suggestion's confidence bar is for this kind while hushes weigh on it (0 .. 0.3)."""
    if not kind or is_safety(kind):
        return 0.0
    return min(0.3, 0.12 * strength(kind, _owners(owner), now))


# ---- recording -----------------------------------------------------------------------------------------------------------------------
def note_hush(kind: str, owner=None, weight: float = W_HUSH, source: str = "", now=None) -> bool:
    """Remember that this kind was hushed. False for a safety topic or an empty kind."""
    now = time.time() if now is None else now
    if not kind or is_safety(kind):
        return False
    ev = _load()
    ev.append({"kind": kind, "owner": str(owner or HOUSEHOLD), "ts": now, "w": float(weight), "src": source})
    _prune(now)
    _save()
    return True


def note_dismissed(kind_text, owner=None, now=None) -> bool:
    """A declined suggestion or a dismissed proactive notice (the Decision Record's "unnecessary" verdict, a dismissed proposal)."""
    return note_hush(kind_of(kind=kind_text), owner, W_DISMISS, "dismissed", now)


def note_spoken(category=None, urgency=None, kind=None, now=None) -> None:
    """Called when JARVIS said something on its own: what a following "be quiet" is about."""
    k = kind_of(category, kind)
    if k:
        _LAST["spoken"].append({"kind": k, "ts": time.time() if now is None else now, "safety": is_safety(k, urgency, category)})


def note_notice(category=None, urgency=None, kind=None, tag=None, now=None) -> None:
    k = kind_of(category, kind, tag)
    if k:
        _LAST["notice"].append({"kind": k, "ts": time.time() if now is None else now, "safety": is_safety(k, urgency, category)})


def last_proactive(bare=False, now=None):
    """The newest proactive message (spoken or pushed) within the window, or None."""
    now = time.time() if now is None else now
    limit = BARE_STOP_S if bare else RECENT_S
    best = None
    for d in _LAST.values():
        for m in d:
            if now - m["ts"] <= limit and (best is None or m["ts"] > best["ts"]):
                best = m
    return best


def hush(owner=None, bare=False, now=None):
    """"be quiet": the kind of the last proactive message is remembered. (kind, safety) or None when there was none to hush."""
    m = last_proactive(bare, now)
    if m is None:
        return None
    if m["safety"]:
        return (m["kind"], True)
    note_hush(m["kind"], owner, W_HUSH, "hush", now)
    return (m["kind"], False)


# ---- the administrator's list --------------------------------------------------------------------------------------------------------
def listing(now=None) -> list:
    """The household's quiet kinds, strongest first: kind, strength, whether it is held back now, when it stops being held back and when it
    is forgotten. Only household feedback (administrators, satellites): another login's own feedback is theirs."""
    now = time.time() if now is None else now
    rows = {}
    for e in _load():
        if e["owner"] != HOUSEHOLD or now - e["ts"] >= FADE_S:
            continue
        rows.setdefault(e["kind"], []).append(e)
    out = []
    for kind, es in rows.items():
        s = strength(kind, (HOUSEHOLD,), now)
        if s <= 0:
            continue
        until, t = None, now
        if s >= SUPPRESS_AT:
            for _i in range(0, 32 * 24):
                t += 3600.0
                if strength(kind, (HOUSEHOLD,), t) < SUPPRESS_AT:
                    until = t
                    break
        out.append({"kind": kind, "label": kind.replace("_", " "), "strength": round(s, 2), "muted": s >= SUPPRESS_AT,
                    "muted_until": until, "forgotten_at": max(e["ts"] for e in es) + FADE_S, "count": len(es),
                    "last": max(e["ts"] for e in es), "sources": sorted({e["src"] for e in es if e["src"]})})
    out.sort(key=lambda r: (-r["strength"], r["kind"]))
    return out


def forget(kind: str, now=None) -> int:
    """The forget button: every household hush of this kind is dropped. Returns how many."""
    ev = _load()
    n = len([e for e in ev if e["kind"] == kind and e["owner"] == HOUSEHOLD])
    if n:
        ev[:] = [e for e in ev if not (e["kind"] == kind and e["owner"] == HOUSEHOLD)]
        for key in [k for k in _ALLOWED_AT if k[0] == kind]:
            _ALLOWED_AT.pop(key, None)
        _save()
    return n


# ---- the turn hook ---------------------------------------------------------------------------------------------------------------------
def _result(user_input, speech: str):
    from homeassistant.components import conversation
    from homeassistant.helpers import intent
    ir = intent.IntentResponse(language=user_input.language)
    ir.async_set_speech(speech)
    cid = getattr(user_input, "conversation_id", None) or getattr(user_input, "device_id", None) or "default"
    return conversation.ConversationResult(response=ir, conversation_id=cid)


async def owner_of(hass, user_input) -> str:
    """The household for a satellite or an administrator; the login itself for any other login (its feedback is its own). Fails private."""
    uid = getattr(getattr(user_input, "context", None), "user_id", None)
    if not uid:
        return HOUSEHOLD
    try:
        user = await hass.auth.async_get_user(uid)
        return HOUSEHOLD if (user is not None and user.is_admin) else str(uid)
    except Exception:  # noqa: BLE001
        return str(uid)


async def pre_turn(entity, user_input):
    """"Be quiet" / "tais-toi" right after a proactive message: remember its kind and say so. None = the turn goes on as usual (not a hush,
    or nothing proactive was said lately: then "stop" is for something else). Never raises."""
    try:
        which = match_hush(getattr(user_input, "text", ""))
        if not which:
            return None
        m = last_proactive(bare=(which == "bare"))
        if m is None:
            return None
        owner = await owner_of(entity.hass, user_input)
        res = hush(owner, bare=(which == "bare"))
        if res is None:
            return None
        t = TEXT[_lang(getattr(user_input, "language", None))]
        kind, safe = res
        return _result(user_input, t["safety"] if safe else t["ok"] % {"kind": kind.replace("_", " ") or t["kind_default"]})
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS quiet hook: %s", type(exc).__name__)
        return None


# ---- websocket (administrators) --------------------------------------------------------------------------------------------------------
DATA = "jh_quiet_533"


def register(hass) -> None:
    """jarvis/quiet_kinds {action: list | forget, kind}: administrators only. Safe to call twice."""
    if hass.data.get(DATA):
        return
    hass.data[DATA] = True
    hass.async_add_executor_job(_load)   # read once off the event loop, before the first message asks for it
    import voluptuous as vol
    from homeassistant.components import websocket_api

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/quiet_kinds", vol.Optional("action", default="list"): vol.In(["list", "forget"]),
                                      vol.Optional("kind"): str})
    @websocket_api.async_response
    async def ws_quiet(hass_, connection, msg):
        if msg.get("action") == "forget" and msg.get("kind"):
            await hass_.async_add_executor_job(forget, str(msg["kind"]))
        rows = await hass_.async_add_executor_job(listing)
        connection.send_result(msg["id"], {"kinds": rows, "fade_days": FADE_DAYS, "now": time.time()})

    websocket_api.async_register_command(hass, ws_quiet)
