"""Clean Jarvis step 521: the voice night guard.

When a room's night mode is on (an input_boolean with the label "Night mode" in that area, e.g. the bedroom's night-mode helper), a voice
command that comes from a satellite IN that room and would switch devices in ANOTHER room is not carried out at once. JARVIS answers briefly
("Turn on Living room lamp? Say yes.") and only acts when the same satellite hears a yes within YES_WINDOW seconds; anything else (no answer,
"no", another command) drops it and nothing is switched. Commands for the satellite's own room work as always, and so does every command
from a room without night mode, typed commands and automations.

How: the conversation entity runs each voice turn through run(); while a guarded turn runs, the universal actuator seam
(actuation.execute_actuator) asks hold() first, which keeps (does not run) a switching call whose target entities
are in another known area. After the turn the held calls become the question; the yes runs them through the same seam (with every check of
the seam, as JARVIS's own turn would). Entities with no area are not held (nothing says they are in another room). Nothing here names a
home, a room or a device: the satellite's area and the target's area are read live from Home Assistant's registries. Securing actions
(the safety seam: lock, close, alarm) are never held: asking for a yes would only delay making the home safe.
"""
from __future__ import annotations

import contextvars
import logging
import re
import time

_LOGGER = logging.getLogger(__name__)

NIGHT_LABEL = "night mode"
YES_WINDOW = 10.0                      # seconds the question stays open
MAX_NAMES = 3
_GUARD: contextvars.ContextVar = contextvars.ContextVar("jh_night_guard", default=None)
_PENDING: dict = {}                    # satellite device_id -> {"at", "calls", "area"}

TEXT = {
    "en": {"on": "Turn on", "off": "Turn off", "toggle": "Switch", "open": "Open", "close": "Close", "lock": "Lock", "unlock": "Unlock",
           "ask": "%(verb)s %(names)s? Say yes.", "and": "and", "more": "%(n)d more", "done": "Done.", "partly": "Done, except %(names)s.",
           "failed": "That did not work. Nothing was changed."},
    "fr": {"on": "Allumer", "off": "Éteindre", "toggle": "Basculer", "open": "Ouvrir", "close": "Fermer", "lock": "Verrouiller",
           "unlock": "Déverrouiller", "ask": "%(verb)s %(names)s ? Dites oui.", "and": "et", "more": "%(n)d autres", "done": "C'est fait.",
           "partly": "C'est fait, sauf %(names)s.", "failed": "Cela n'a pas fonctionné. Rien n'a changé."},
}
_VERB = {"turn_on": "on", "turn_off": "off", "toggle": "toggle", "open_cover": "open", "close_cover": "close", "open_valve": "open",
         "close_valve": "close", "lock": "lock", "unlock": "unlock", "open": "open"}


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _lang(language) -> str:
    return "fr" if str(language or "").lower().startswith("fr") else "en"


# ---- registries (read live) -----------------------------------------------------------------------------------------------------
def entity_area(hass, entity_id: str):
    """The area of an entity: its own area, else its device's area; None when it has none."""
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        e = er.async_get(hass).async_get(entity_id)
        if not e:
            return None
        if e.area_id:
            return e.area_id
        if e.device_id:
            d = dr.async_get(hass).async_get(e.device_id)
            return d.area_id if d else None
    except Exception:  # noqa: BLE001
        return None
    return None


def satellite_area(hass, device_id: str):
    """The area of the voice satellite (the device the turn came from), or of its satellite entity."""
    if not device_id:
        return None
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        d = dr.async_get(hass).async_get(device_id)
        if d and d.area_id:
            return d.area_id
        for e in er.async_get(hass).entities.values():
            if e.device_id == device_id and e.area_id:
                return e.area_id
    except Exception:  # noqa: BLE001
        return None
    return None


def night_areas(hass) -> set:
    """Areas whose night-mode helper (input_boolean labelled "Night mode") is on."""
    out = set()
    try:
        from homeassistant.helpers import entity_registry as er, label_registry as lr
        labels = {l.label_id for l in lr.async_get(hass).async_list_labels() if _norm(l.name) == NIGHT_LABEL}
        if not labels:
            return out
        for e in er.async_get(hass).entities.values():
            if e.domain != "input_boolean" or not (set(e.labels or ()) & labels):
                continue
            st = hass.states.get(e.entity_id)
            if st is not None and st.state == "on":
                a = entity_area(hass, e.entity_id)
                if a:
                    out.add(a)
    except Exception:  # noqa: BLE001
        return set()
    return out


def _targets(entity_id, data) -> list:
    ids = []
    for v in (entity_id, (data or {}).get("entity_id")):
        if isinstance(v, str):
            ids += [x.strip().lower() for x in v.split(",") if x.strip()]
        elif isinstance(v, (list, tuple, set)):
            ids += [str(x).strip().lower() for x in v if str(x).strip()]
    if isinstance((data or {}).get("entities"), dict):   # scene.apply
        ids += [str(k).strip().lower() for k in data["entities"]]
    seen, out = set(), []
    for x in ids:
        if "." in x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


# ---- the seam asks this -------------------------------------------------------------------------------------------------------------
def hold(hass, *, kwargs: dict) -> bool:
    """Called by the actuator seam before a switching call. True = kept for the yes (not run now). Only while a guarded voice turn runs."""
    g = _GUARD.get()
    if not g:
        return False
    ids = _targets(kwargs.get("entity_id"), kwargs.get("data"))
    other = [x for x in ids if (lambda a: a is not None and a != g["area"])(entity_area(hass, x))]
    if not other:
        return False
    g["calls"].append({"kwargs": dict(kwargs), "ids": other})
    _LOGGER.info("JARVIS night guard: %s.%s for %s held for a yes (asked from the night room)", kwargs.get("domain"), kwargs.get("service"),
                 ", ".join(other))
    return True


def question(hass, calls: list, language) -> str:
    t = TEXT[_lang(language)]
    first = calls[0]["kwargs"]
    verbs = {_VERB.get(str(c["kwargs"].get("service") or ""), "") for c in calls}
    verb = t.get(verbs.pop(), "") if len(verbs) == 1 else ""
    if not verb:
        verb = t["toggle"] if _lang(language) == "fr" else str(first.get("service") or "").replace("_", " ").capitalize() or t["toggle"]
    names = []
    for c in calls:
        for x in c["ids"]:
            st = hass.states.get(x)
            n = str((st.attributes.get("friendly_name") if st is not None else "") or x)
            if n not in names:
                names.append(n)
    shown = names[:MAX_NAMES]
    if len(names) > MAX_NAMES:
        shown.append(t["more"] % {"n": len(names) - MAX_NAMES})
    joined = shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " " + t["and"] + " " + shown[-1]
    return t["ask"] % {"verb": verb, "names": joined}


def _is_yes(text) -> bool:
    try:
        from .local_engine import jh_is_yes
    except Exception:  # noqa: BLE001
        return False   # no shared yes rule: never a yes
    return bool(jh_is_yes(text))


def _result(user_input, speech: str, keep_listening: bool = False):
    from homeassistant.components import conversation
    from homeassistant.helpers import intent
    ir = intent.IntentResponse(language=user_input.language)
    ir.async_set_speech(speech)
    cid = getattr(user_input, "conversation_id", None) or getattr(user_input, "device_id", None) or "default"
    if keep_listening:
        try:
            return conversation.ConversationResult(response=ir, conversation_id=cid, continue_conversation=True)
        except TypeError:   # an older Home Assistant: no follow-up listening
            pass
    return conversation.ConversationResult(response=ir, conversation_id=cid)


async def _run_held(hass, calls: list) -> list:
    """Runs the held calls through the same seam; returns the names that failed."""
    from . import actuation
    failed = []
    for c in calls:
        try:
            r = await actuation.execute_actuator(hass, **c["kwargs"])
            ok = r[0] if isinstance(r, tuple) else bool(r)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS night guard: held call failed: %s", type(exc).__name__)
            ok = False
        if not ok:
            failed += c["ids"]
    return failed


_JH_STALE = {"en": "That is no longer how it was, so I did not do it. Nothing was changed.",   # jh-undo-532
             "fr": "Ce n'est plus comme c'était, je ne l'ai donc pas fait. Rien n'a changé."}
_JH_TOL = 1.5


def _jh_live(hass, calls: list) -> dict:   # jh-undo-532: what each target showed when the question was asked
    out = {}
    for c in calls:
        for x in c["ids"]:
            st = hass.states.get(x)
            lc = getattr(st, "last_changed", None)
            try:
                lc = float(lc.timestamp())
            except Exception:  # noqa: BLE001
                lc = None
            out[x] = (str(st.state), lc) if st is not None else None
    return out


def _jh_recheck(hass, p: dict):   # jh-undo-532: just before acting, every target is read again
    """(calls still fine, ids dropped). A call whose target is gone, unavailable or was changed since the question (somebody did it by
    hand meanwhile) is dropped whole: a yes is never carried out on a state it was not given for."""
    then, keep, dropped = p.get("live") or {}, [], []
    now = _jh_live(hass, p["calls"])
    for c in p["calls"]:
        ok = True
        for x in c["ids"]:
            a, b = then.get(x), now.get(x)
            if b is None or b[0] in ("unavailable", "unknown") or a is None or a[0] != b[0] or ((b[1] or 0) > (a[1] or 0) + _JH_TOL):
                ok = False
        (keep if ok else dropped).append(c)
    return keep, [x for c in dropped for x in c["ids"]]


async def run(entity, user_input, chat_log):
    """The conversation entity's turn, guarded. Typed turns (no device) and rooms without night mode pass straight through."""
    hass = entity.hass
    dev = getattr(user_input, "device_id", None) or ""
    impl = entity._handle_message_impl
    if not dev:
        return await impl(user_input, chat_log)
    p = _PENDING.pop(dev, None)
    if p and time.monotonic() - p["at"] <= YES_WINDOW and _is_yes(user_input.text):
        t = TEXT[_lang(user_input.language)]
        _jh_calls, _jh_stale = _jh_recheck(hass, p)   # jh-undo-532
        if not _jh_calls:
            return _result(user_input, _JH_STALE[_lang(user_input.language)])
        failed = await _run_held(hass, _jh_calls) + _jh_stale
        names = []
        for x in failed:
            st = hass.states.get(x)
            names.append(str((st.attributes.get("friendly_name") if st is not None else "") or x))
        n_all = sum(len(c["ids"]) for c in p["calls"])
        _LOGGER.info("JARVIS night guard: yes heard, %d of %d done", n_all - len(failed), n_all)
        return _result(user_input, t["done"] if not failed else t["failed"] if len(failed) >= n_all else t["partly"] % {"names": ", ".join(names)})
    area = satellite_area(hass, dev)
    if not area or area not in night_areas(hass):
        return await impl(user_input, chat_log)
    g = {"area": area, "calls": []}
    token = _GUARD.set(g)
    try:
        result = await impl(user_input, chat_log)
    finally:
        _GUARD.reset(token)
    if not g["calls"]:
        return result
    _PENDING[dev] = {"at": time.monotonic(), "calls": g["calls"], "area": area, "live": _jh_live(hass, g["calls"])}   # jh-undo-532
    return _result(user_input, question(hass, g["calls"], user_input.language), keep_listening=True)
