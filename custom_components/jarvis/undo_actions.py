"""Clean Jarvis step 532: "Undo that", "Did you actually do it?" and single-use confirmations.

UNDO. Every lamp or switch JARVIS changes during a turn that a person started (a voice turn from a satellite, a typed turn of a login)
is journaled with its state BEFORE the call (on / off, brightness, colour where the device reports them) and, once the device has settled,
the state AFTER it. "Undo that", "put it back" (French: "annule", "remets comme avant") puts the devices of that person's or satellite's
LAST action back, within UNDO_WINDOW seconds. Rules:
  * only what JARVIS itself changed in that last action, only for the asker (a satellite or a login never undoes another's action);
  * a device someone changed by hand since (its state, or its brightness / colour, is no longer what JARVIS made it) is left alone and named;
  * securing actions (lock, close, alarm) are never undone: they are not even offered, JARVIS says so;
  * the way back goes through the same actuator seam as every other command (all its checks), and is never journaled itself.
"DID YOU ACTUALLY DO IT?" ("tu l'as vraiment fait ?") is answered from the recorded evidence (this journal, or the Decision Record row written
for each action) against the device's real state now, never from the model's memory.
CONFIRMATIONS. The yes of a pending confirmation (night_guard, voice_confirm) is single-use, expires, and is re-checked against the live state
just before acting (confirm_ticket below). A "confirmed": true that a model puts into a tool call is dropped (strip_model_confirmation): only a
spoken yes that went through the shared yes rule can confirm.
Nothing here names a room, a device or a person: everything is read live from Home Assistant and from the turn.
"""
from __future__ import annotations

import contextvars
import logging
import re
import time
import unicodedata
import uuid

_LOGGER = logging.getLogger(__name__)

UNDO_WINDOW = 600.0            # "about 10 minutes"
VERIFY_WINDOW = 3600.0         # how far back "did you really do it" looks
SETTLE_S = 2.0                 # how long a device gets to show the new state before the "after" snapshot
KEEP_S = 3600.0
MAX_ROWS = 300
UNDO_DOMAINS = ("light", "switch")
UNDO_SERVICES = ("turn_on", "turn_off", "toggle")
SECURING = {"lock": "locked", "close_cover": "closed", "close_valve": "closed", "close": "closed",
            "alarm_arm_away": "armed", "alarm_arm_home": "armed", "alarm_arm_night": "armed", "alarm_arm_vacation": "armed",
            "alarm_arm_custom_bypass": "armed"}
BRIGHTNESS_TOL = 12            # of 255
KELVIN_TOL = 250
RGB_TOL = 24
HAND_S = 1.5                   # a state change later than this after "ours" is somebody else's

_JOURNAL: list = []            # newest last; rows are dicts
_TURN: contextvars.ContextVar = contextvars.ContextVar("jh_undo_turn", default=None)
_RESTORING: contextvars.ContextVar = contextvars.ContextVar("jh_undo_restoring", default=False)

TEXT = {
    "en": {
        "none": "There is nothing to undo: I have not changed anything for you in the last %(min)d minutes.",
        "secure": "I do not undo locking, closing or the alarm, so that stays as it is.",
        "done": "Done, I put back %(names)s.",
        "already": "%(names)s was already back as it was.",
        "hand": "I left %(names)s alone, it was changed by hand since.",
        "gone": "I could not put back %(names)s.",
        "unconfirmed": "%(names)s has not confirmed it yet.",
        "and": "and",
        "no_record": "I have no record of changing anything for you recently, so I cannot say.",
        "v_ok": "Yes: I switched %(name)s %(verb)s at %(time)s and it is %(state)s now.",
        "v_changed": "I switched %(name)s %(verb)s at %(time)s, but it is %(state)s now: it was changed since.",
        "v_not": "I sent the command for %(name)s at %(time)s, but it has not shown it: it is %(state)s.",
        "v_secure": "I %(verb)s %(name)s at %(time)s and it is %(state)s now.",
        "v_secure_not": "I sent that for %(name)s at %(time)s, but it shows %(state)s, not the end state I expected.",
        "on": "on", "off": "off", "toggled": "over", "lock": "locked", "close": "closed", "arm": "armed",
    },
    "fr": {
        "none": "Il n'y a rien à annuler : je n'ai rien changé pour vous ces %(min)d dernières minutes.",
        "secure": "Je n'annule pas un verrouillage, une fermeture ni l'alarme : cela reste comme c'est.",
        "done": "C'est fait, j'ai remis %(names)s.",
        "already": "%(names)s était déjà comme avant.",
        "hand": "J'ai laissé %(names)s tranquille : il a été changé à la main depuis.",
        "gone": "Je n'ai pas pu remettre %(names)s.",
        "unconfirmed": "%(names)s ne l'a pas encore confirmé.",
        "and": "et",
        "no_record": "Je n'ai aucune trace d'un changement récent fait pour vous, je ne peux donc pas le dire.",
        "v_ok": "Oui : j'ai mis %(name)s sur %(verb)s à %(time)s et il est %(state)s maintenant.",
        "v_changed": "J'ai mis %(name)s sur %(verb)s à %(time)s, mais il est %(state)s maintenant : il a été changé depuis.",
        "v_not": "J'ai envoyé la commande pour %(name)s à %(time)s, mais il ne l'a pas montré : il est %(state)s.",
        "v_secure": "J'ai %(verb)s %(name)s à %(time)s et il est %(state)s maintenant.",
        "v_secure_not": "J'ai envoyé cela pour %(name)s à %(time)s, mais il indique %(state)s, pas l'état attendu.",
        "on": "allumé", "off": "éteint", "toggled": "inversé", "lock": "verrouillé", "close": "fermé", "arm": "armé",
    },
}
_STATE_WORD = {"en": {"on": "on", "off": "off"}, "fr": {"on": "allumé", "off": "éteint"}}
_VERB_WORD = {"en": {"on": "on", "off": "off", "toggle": "over"}, "fr": {"on": "allumé", "off": "éteint", "toggle": "inversé"}}


def _lang(language) -> str:
    return "fr" if str(language or "").lower().startswith("fr") else "en"


def _plain(text) -> str:
    """Lower case, no accents, apostrophes and punctuation as spaces: what the phrase rules read."""
    t = unicodedata.normalize("NFKD", str(text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("’", "'").replace("`", "'")
    t = re.sub(r"[^a-z0-9']+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ---- phrases (English + French) -------------------------------------------------------------------------------------------------------
_LEAD = r"(?:(?:hey |ok |okay )?jarvis )?(?:please |s'il te plait |s'il vous plait |stp |svp )?(?:jarvis )?"
_TAIL = r"(?: (?:please|sir|madame|monsieur|s'il te plait|s'il vous plait|stp|svp|jarvis))*"
_UNDO = [
    r"undo(?: (?:that|it|this|all that|everything|the last (?:one|action|thing|change)|what you (?:just )?did))?",
    r"put (?:it|that|them|everything|things) back(?: (?:as|like) (?:it|they) (?:was|were|used to be))?(?: the way (?:it|they) (?:was|were))?",
    r"(?:set|change|turn|switch) (?:it|that|them) back",
    r"go back(?: to (?:how|what) (?:it|they) (?:was|were))?",
    r"revert(?: that| it| this)?",
    r"annule(?:r)?(?: (?:ca|cela|ce|ce que tu as fait|ce que tu viens de faire|tout ca|la derniere action|le dernier changement))?",
    r"defais(?: (?:ca|cela|tout))?",
    r"remets? (?:ca|le|la|les|tout) (?:comme avant|comme c'etait|en place|comme il etait|comme elle etait|comme ils etaient)",
    r"remets? comme avant",
    r"remets? (?:ca|le|la|les|tout) a sa place",
    r"reviens en arriere",
    r"retablis(?: (?:ca|tout))?",
]
_VERIFY = [
    r"did you (?:actually|really|truly) (?:do|turn|switch|change|put|set)(?: it| that| them| this)?(?: on| off)?",
    r"(?:did|has) (?:that|it) (?:actually|really|truly) (?:work|worked|happen|happened|done|do it|get done)",
    r"are you sure (?:you|it) (?:did|was|got)(?: it| that)?(?: done)?",
    r"was (?:that|it) (?:actually|really|truly) done",
    r"(?:is|was) (?:that|it) (?:really|actually) (?:done|on|off)",
    r"tu l'?as (?:vraiment|bien|reellement|effectivement) (?:fait|change|mis|allume|eteint)",
    r"tu as (?:vraiment|bien|reellement|effectivement) (?:fait|change|mis|allume|eteint)(?: ca| cela)?",
    r"c'?est (?:vraiment|bien|reellement|effectivement) fait",
    r"est ce que c'?est (?:vraiment|bien|reellement) fait",
    r"ca a (?:vraiment|bien|reellement) (?:marche|fonctionne)",
    r"c'?est (?:vraiment|bien) (?:allume|eteint)",
]
_UNDO_RE = re.compile(r"^" + _LEAD + r"(?:" + "|".join(_UNDO) + r")" + _TAIL + r"$")
_VERIFY_RE = re.compile(r"^" + _LEAD + r"(?:" + "|".join(_VERIFY) + r")" + _TAIL + r"$")


def match(text) -> str:
    """"undo", "verify" or "" for what the person said (the whole sentence, no object: "annule le minuteur" is no undo)."""
    t = _plain(text)
    if not t or len(t) > 80:
        return ""
    if _UNDO_RE.match(t):
        return "undo"
    if _VERIFY_RE.match(t):
        return "verify"
    return ""


# ---- helpers ---------------------------------------------------------------------------------------------------------------------------
def _targets(entity_id, data) -> list:
    ids = []
    for v in (entity_id, (data or {}).get("entity_id")):
        if isinstance(v, str):
            ids += [x.strip().lower() for x in v.split(",") if x.strip()]
        elif isinstance(v, (list, tuple, set)):
            ids += [str(x).strip().lower() for x in v if str(x).strip()]
    seen, out = set(), []
    for x in ids:
        if "." in x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _ts(dt):
    try:
        return float(dt.timestamp())
    except Exception:  # noqa: BLE001
        return None


def snapshot(st) -> dict:
    a = getattr(st, "attributes", None) or {}
    rgb = a.get("rgb_color")
    return {"state": str(getattr(st, "state", "")), "brightness": a.get("brightness"), "color_mode": a.get("color_mode"),
            "rgb": list(rgb) if isinstance(rgb, (list, tuple)) else None, "kelvin": a.get("color_temp_kelvin"),
            "lc": _ts(getattr(st, "last_changed", None))}


def _name(hass, eid) -> str:
    st = hass.states.get(eid)
    return str((st.attributes.get("friendly_name") if st is not None else "") or eid)


def _list(names, lang) -> str:
    names = list(names)
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " " + TEXT[lang]["and"] + " " + names[-1]


def who_of(user_input) -> str:
    """The asker: the login of a typed turn, else the satellite of a voice turn, else ''."""
    uid = getattr(getattr(user_input, "context", None), "user_id", None)
    if uid:
        return "u:" + str(uid)
    dev = getattr(user_input, "device_id", None)
    return "d:" + str(dev) if dev else ""


def begin_turn(who: str) -> str:
    """Marks the current turn (the contextvar lives in the turn's own task and its children)."""
    tid = uuid.uuid4().hex[:10]
    _TURN.set({"who": who, "turn": tid})
    return tid


# ---- the seam hooks --------------------------------------------------------------------------------------------------------------------
def before(hass, *, domain, service, entity_id, data):
    """Called by the actuator seam before a switching call. Returns a token for after(), or None (nothing to journal: no person's turn
    behind it, an undo in progress, or no lamp or switch involved)."""
    turn = _TURN.get()
    if not turn or not turn.get("who") or _RESTORING.get():
        return None
    service = str(service or "")
    rows = []
    for eid in _targets(entity_id, data):
        st = hass.states.get(eid)
        dom = eid.split(".")[0]
        if st is None:
            continue
        if service in SECURING:
            rows.append({"eid": eid, "kind": "secure", "service": service, "domain": dom})
        elif dom in UNDO_DOMAINS and service in UNDO_SERVICES:
            b = snapshot(st)
            if service == "toggle":
                exp = "off" if b["state"] == "on" else "on"
            else:
                exp = "on" if service == "turn_on" else "off"
            d = data or {}
            eb = d.get("brightness")
            if eb is None and d.get("brightness_pct") is not None:
                try:
                    eb = round(float(d["brightness_pct"]) * 2.55)
                except (TypeError, ValueError):
                    eb = None
            rows.append({"eid": eid, "kind": "change", "service": service, "domain": dom, "before": b, "expected": exp,
                         "exp_brightness": eb if exp == "on" else None, "after": None})
    if not rows:
        return None
    for r in rows:
        r.update(who=turn["who"], turn=turn["turn"], consumed=False, ts=0.0)
    return {"rows": rows}


def after(hass, token) -> None:
    """Called by the seam after the call went through: the rows enter the journal; the settled state is read in the background."""
    if not token:
        return
    now = time.time()
    for r in token["rows"]:
        r["ts"] = now
        _JOURNAL.append(r)
    _trim(now)
    try:
        hass.async_create_task(settle(hass, token["rows"]))
    except Exception:  # noqa: BLE001 - no loop, no settle: the expected state is used
        pass


def _trim(now) -> None:
    _JOURNAL[:] = [r for r in _JOURNAL if now - r["ts"] <= KEEP_S][-MAX_ROWS:]


async def settle(hass, rows, wait: float = SETTLE_S) -> None:
    """Gives each device up to `wait` seconds to show the expected state, then keeps what it shows as "after" and writes the Decision Record."""
    import asyncio
    deadline = time.monotonic() + wait
    todo = [r for r in rows if r["kind"] == "change"]
    while todo and time.monotonic() < deadline:
        todo = [r for r in todo if getattr(hass.states.get(r["eid"]), "state", None) != r["expected"]]
        if todo:
            await asyncio.sleep(0.2)
    for r in rows:
        st = hass.states.get(r["eid"])
        if r["kind"] == "change" and st is not None:
            r["after"] = snapshot(st)
    try:
        from . import decision_record
        obs = {"who": rows[0]["who"], "turn": rows[0]["turn"],
               "entities": {r["eid"]: {"kind": r["kind"], "service": r["service"], "before": r.get("before"), "expected": r.get("expected")}
                            for r in rows}}
        ev = {"after": {r["eid"]: r.get("after") for r in rows if r.get("after")}}
        job = lambda: decision_record.record("voice_action", observation=obs, evidence=ev,  # noqa: E731
                                             decision=", ".join(sorted({r["service"] for r in rows})), reason="asked by a person",
                                             ref="act:" + rows[0]["turn"], ts=rows[0]["ts"])
        if hasattr(hass, "async_add_executor_job"):
            await hass.async_add_executor_job(job)
        else:
            job()
    except Exception:  # noqa: BLE001
        pass


# ---- undo --------------------------------------------------------------------------------------------------------------------------------
def last_group(who: str, now: float = None, window: float = UNDO_WINDOW) -> list:
    """The rows of the asker's last turn that changed anything, if that was within the window and not yet undone."""
    now = time.time() if now is None else now
    mine = [r for r in _JOURNAL if r["who"] == who and now - r["ts"] <= window]
    if not mine:
        return []
    turn = mine[-1]["turn"]
    group = [r for r in mine if r["turn"] == turn]
    return [] if all(r["consumed"] for r in group) else group


def changed_by_hand(live, row) -> bool:
    """True when the device no longer shows what JARVIS made it (a hand, a wall switch, another automation)."""
    exp = row.get("after") or {"state": row.get("expected"), "brightness": row.get("exp_brightness")}
    if str(live.state) != str(exp.get("state")):
        return True
    cur = snapshot(live)
    lc, now_lc = exp.get("lc"), cur.get("lc")
    if lc and now_lc and now_lc > lc + HAND_S:
        return True
    if cur["state"] == "on":
        eb, cb = exp.get("brightness"), cur.get("brightness")
        if eb is not None and cb is not None and abs(float(eb) - float(cb)) > BRIGHTNESS_TOL:
            return True
        if exp.get("kelvin") and cur.get("kelvin") and abs(float(exp["kelvin"]) - float(cur["kelvin"])) > KELVIN_TOL:
            return True
        er, cr = exp.get("rgb"), cur.get("rgb")
        if er and cr and len(er) == len(cr) and max(abs(float(x) - float(y)) for x, y in zip(er, cr)) > RGB_TOL:
            return True
    return False


def restore_call(row) -> dict:
    """The service call that puts one row's device back, or {} when its earlier state is not known well enough."""
    b = row.get("before") or {}
    eid = row["eid"]
    if b.get("state") == "off":
        return {"domain": row["domain"], "service": "turn_off", "data": {"entity_id": eid}}
    if b.get("state") != "on":
        return {}
    data = {"entity_id": eid}
    if row["domain"] == "light":
        if b.get("brightness") is not None:
            data["brightness"] = int(b["brightness"])
        mode = str(b.get("color_mode") or "")
        if mode == "color_temp" and b.get("kelvin"):
            data["color_temp_kelvin"] = int(b["kelvin"])
        elif mode in ("rgb", "rgbw", "rgbww", "hs", "xy") and b.get("rgb") and len(b["rgb"]) >= 3:
            data["rgb_color"] = [int(x) for x in b["rgb"][:3]]
    return {"domain": row["domain"], "service": "turn_on", "data": data}


async def undo(hass, who: str, language=None) -> str:
    lang = _lang(language)
    t = TEXT[lang]
    group = last_group(who)
    if not group:
        return t["none"] % {"min": int(UNDO_WINDOW // 60)}
    secure = [r for r in group if r["kind"] == "secure"]
    rows = [r for r in group if r["kind"] == "change" and not r["consumed"]]
    for r in group:
        r["consumed"] = True            # single use: a second "undo" never replays this action
    if not rows:
        return t["secure"] if secure else t["none"] % {"min": int(UNDO_WINDOW // 60)}
    done, already, hand, gone, silent, plan = [], [], [], [], [], []
    for r in rows:
        live = hass.states.get(r["eid"])
        if live is None or str(live.state) in ("unavailable", "unknown"):
            gone.append(r["eid"])
        elif changed_by_hand(live, r):
            hand.append(r["eid"])
        else:
            call = restore_call(r)
            if not call:
                gone.append(r["eid"])
            elif (r.get("before") or {}).get("state") == "off" and str(live.state) == "off":
                already.append(r["eid"])
            else:
                plan.append((r, call))
    if plan:
        from . import actuation
        tok = _RESTORING.set(True)
        try:
            for r, call in plan:
                try:
                    res = await actuation.execute_actuator(
                        hass, capability=call["domain"] + "." + call["service"], entity_id=r["eid"], domain=call["domain"],
                        service=call["service"], data=call["data"], action=call["service"], blocking=True)
                    ok = res[0] if isinstance(res, tuple) else bool(res)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.warning("JARVIS undo: %s failed: %s", r["eid"], type(exc).__name__)
                    ok = False
                (done if ok else gone).append(r["eid"])
        finally:
            _RESTORING.reset(tok)
        for eid in list(done):
            want = next(r for r, _c in plan if r["eid"] == eid)["before"]["state"]
            if not await _reached(hass, eid, want):
                done.remove(eid)
                silent.append(eid)
    parts = []
    if done:
        parts.append(t["done"] % {"names": _list([_name(hass, e) for e in done], lang)})
    if already:
        parts.append(t["already"] % {"names": _list([_name(hass, e) for e in already], lang)})
    if silent:
        parts.append(t["unconfirmed"] % {"names": _list([_name(hass, e) for e in silent], lang)})
    if hand:
        parts.append(t["hand"] % {"names": _list([_name(hass, e) for e in hand], lang)})
    if gone:
        parts.append(t["gone"] % {"names": _list([_name(hass, e) for e in gone], lang)})
    if secure:
        parts.append(t["secure"])
    return " ".join(parts)


async def _reached(hass, eid, want, wait: float = SETTLE_S) -> bool:
    import asyncio
    end = time.monotonic() + wait
    while True:
        if getattr(hass.states.get(eid), "state", None) == want:
            return True
        if time.monotonic() >= end:
            return False
        await asyncio.sleep(0.2)


# ---- "did you actually do it?" ------------------------------------------------------------------------------------------------------
def _local_clock(ts) -> str:
    try:
        from homeassistant.util import dt as dt_util
        return dt_util.as_local(dt_util.utc_from_timestamp(ts)).strftime("%H:%M")
    except Exception:  # noqa: BLE001
        return time.strftime("%H:%M", time.localtime(ts))


def _db_rows(who: str, now: float) -> list:
    """The Decision Record's own rows (survive a restart) for this asker, newest turn first, as journal-like rows."""
    try:
        import json
        from . import decision_record
        for rec in decision_record.recent(limit=40, kind="voice_action"):
            if now - float(rec.get("ts") or 0) > VERIFY_WINDOW:
                break
            try:
                obs = json.loads(rec.get("observation") or "{}")
            except Exception:  # noqa: BLE001
                continue
            if obs.get("who") != who:
                continue
            out = []
            for eid, d in (obs.get("entities") or {}).items():
                out.append({"eid": eid, "kind": d.get("kind"), "service": d.get("service"), "expected": d.get("expected"),
                            "domain": eid.split(".")[0], "ts": float(rec["ts"]), "who": who, "turn": obs.get("turn"), "after": None})
            if out:
                return out
    except Exception:  # noqa: BLE001
        return []
    return []


def evidence(who: str, now: float = None) -> list:
    now = time.time() if now is None else now
    mine = [r for r in _JOURNAL if r["who"] == who and now - r["ts"] <= VERIFY_WINDOW]
    if mine:
        return [r for r in mine if r["turn"] == mine[-1]["turn"]]
    return _db_rows(who, now)


def verify(hass, who: str, language=None) -> str:
    lang = _lang(language)
    t = TEXT[lang]
    rows = evidence(who)
    if not rows:
        return t["no_record"]
    out = []
    for r in rows:
        st = hass.states.get(r["eid"])
        name = _name(hass, r["eid"])
        clock = _local_clock(r["ts"])
        live = str(st.state) if st is not None else "unavailable"
        if r["kind"] == "secure":
            want = SECURING.get(r["service"], "")
            ok = live.startswith(want) if want else False
            word = {"lock": "lock", "close_cover": "close", "close_valve": "close", "close": "close"}.get(r["service"], "arm")
            verb = {"en": {"lock": "locked", "close": "closed", "arm": "armed"},
                    "fr": {"lock": "verrouillé", "close": "fermé", "arm": "armé"}}[lang][word]
            out.append((t["v_secure"] if ok else t["v_secure_not"]) % {"name": name, "time": clock, "verb": verb, "state": live})
            continue
        sw = _STATE_WORD[lang]
        verb = _VERB_WORD[lang].get({"turn_on": "on", "turn_off": "off"}.get(r["service"], "toggle"))
        state_word = sw.get(live, live)
        if live == r["expected"]:
            out.append(t["v_ok"] % {"name": name, "verb": verb, "time": clock, "state": state_word})
        elif r.get("after") and str(r["after"].get("state")) == r["expected"]:
            out.append(t["v_changed"] % {"name": name, "verb": verb, "time": clock, "state": state_word})
        else:
            out.append(t["v_not"] % {"name": name, "time": clock, "state": state_word})
    return " ".join(out)


# ---- the turn hook ------------------------------------------------------------------------------------------------------------------
def _result(user_input, speech: str):
    from homeassistant.components import conversation
    from homeassistant.helpers import intent
    ir = intent.IntentResponse(language=user_input.language)
    ir.async_set_speech(speech)
    cid = getattr(user_input, "conversation_id", None) or getattr(user_input, "device_id", None) or "default"
    return conversation.ConversationResult(response=ir, conversation_id=cid)


async def pre_turn(entity, user_input):
    """The conversation entity's turn starts here: marks the turn (so the seam journals what it changes) and answers the undo and the
    "did you really do it" sentences. None = the turn goes on as usual. Never raises."""
    try:
        who = who_of(user_input)
        begin_turn(who)
        kind = match(getattr(user_input, "text", ""))
        if not kind or not who:
            return None
        hass = entity.hass
        if kind == "undo":
            speech = await undo(hass, who, getattr(user_input, "language", None))
        else:
            speech = verify(hass, who, getattr(user_input, "language", None))
        return _result(user_input, speech)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS undo hook: %s", type(exc).__name__)
        return None


# ---- single-use confirmations -------------------------------------------------------------------------------------------------------
_MODEL_KEYS = ("confirmed", "confirm", "user_confirmed", "is_confirmed", "confirmation", "approved", "i_confirm", "yes")
_TICKETS: dict = {}


def strip_model_confirmation(args):
    """A tool call's arguments without any "confirmed: true" style key. A model can write anything into a tool call; only a spoken yes
    that passed the shared yes rule confirms, so these keys never count for anything."""
    if not isinstance(args, dict) or not any(k in args for k in _MODEL_KEYS):
        return args
    _LOGGER.info("JARVIS: a model-supplied confirmation argument was dropped (%s)", ", ".join(k for k in _MODEL_KEYS if k in args))
    return {k: v for k, v in args.items() if k not in _MODEL_KEYS}


def _live(hass, eid):
    st = hass.states.get(eid) if eid else None
    return (str(st.state), _ts(getattr(st, "last_changed", None))) if st is not None else None


def mint_ticket(hass, entity_id: str, ttl: float) -> str:
    """One pending confirmation: remembers when it was asked, for what, and what the device showed. Single use, expires after ttl."""
    now = time.monotonic()
    for k in [k for k, v in _TICKETS.items() if v["until"] < now]:
        _TICKETS.pop(k, None)
    tid = uuid.uuid4().hex
    _TICKETS[tid] = {"until": now + float(ttl) + 5.0, "eid": entity_id, "live": _live(hass, entity_id)}
    return tid


def redeem_ticket(hass, tid: str, said_yes: bool) -> bool:
    """True only for a spoken yes on a ticket that is still open (used once, not expired) whose device still shows what it showed when
    asked (a device somebody changed by hand meanwhile is no longer what was asked about) and still exists."""
    t = _TICKETS.pop(tid, None)
    if not t or not said_yes or time.monotonic() > t["until"]:
        return False
    if not t["eid"]:
        return True
    now = _live(hass, t["eid"])
    if now is None or now[0] in ("unavailable", "unknown"):
        return False
    return now == t["live"] or (t["live"] is not None and now[0] == t["live"][0] and (now[1] or 0) <= (t["live"][1] or 0) + HAND_S)
