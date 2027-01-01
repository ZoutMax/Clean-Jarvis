"""Clean Jarvis step 534: the weekly memory tidy. JARVIS keeps the facts it knows (the Memory page) free of copies and nonsense.

Once a week (on by default; an administrator switches it off in the Memory tab) the facts JARVIS knows are tidied by plain rules:

  duplicate   the same fact twice: the same words, ignoring case, accents, punctuation, word order and filler words (the, a, le, la ...)
  near        almost the same fact: nearly the same words in the key and in the value (token overlap, no model needed)
  nonsense    a fact with an empty key or value, a key or value without a single letter or digit (of any script), or a bare filler
              word as value (ok, test, hmm ...)
  superseded  the same key with another value, a newer one by a source at least as trusted (stated > observed > inferred) corrects the
              older one: the older goes

Safety limits (all enforced in code, all tested):
  * at most ONE THIRD of the facts is removed in one run (exact copies first, then nonsense, near copies, corrections); the rest waits
    for the next run;
  * a fact an administrator taught in the Memory page (TEACH), and every stated fact that existed when this step was installed, is never
    touched, except as the removed half of an exact duplicate of another protected fact;
  * privacy: a fact is only ever compared with the facts of its OWN subject (the household, or one person); nothing is compared
    across people;
  * nothing is hard-deleted: a removed fact keeps its row with a deletion mark (the way Forget works); the tidy log lists every merge and
    drop of the last run, and one click on Restore brings that whole run back (a fact the household taught again since stays as it is);
  * the tidy can be switched off; nothing changes while it is off.

The schedule follows the weekly review's day when that is switched on, otherwise Sunday; the hour is 23 (night). A language model is
never needed: set_judge(fn) is an optional hook for the near copies the rules are unsure of (same key words, 50-80 percent the same
value words); with no judge those are left alone.

Everything here (the commands and the log) is administrator only. Nothing here names a home, a room, a person or a device.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import unicodedata

_LOGGER = logging.getLogger(__name__)

FILE = "memory_tidy.json"
DATA = "jh_memory_tidy"
MAX_SHARE = 3             # at most 1/MAX_SHARE of the facts per run
NEAR_VALUE = 0.8          # value words shared (Jaccard) for a near copy
NEAR_KEY = 0.5            # key words shared for a near copy
MAYBE_VALUE = 0.5         # below NEAR_VALUE and from here: only a judge may decide
MAX_GROUP = 800           # a subject with more facts than this only gets the exact-copy check
KEEP_HISTORY = 12
DEFAULT_DAY = 6           # Sunday
HOUR = 23
SOURCE_RANK = {"stated": 3, "observed": 2, "inferred": 1}
PRIORITY = {"duplicate": 0, "nonsense": 1, "near": 2, "superseded": 3}
STOP = frozenset(("the", "a", "an", "is", "are", "of", "to", "and", "my", "our", "le", "la", "les", "un", "une", "des", "de", "du", "et",
                  "est", "mon", "ma", "mes", "notre", "nos"))
FILLER = frozenset(("ok", "okay", "test", "tests", "asdf", "blah", "hmm", "hm", "um", "uh", "euh", "lol", "xxx"))
TEXT = {
    "en": {"duplicate": "the same as another memory", "near": "almost the same as another memory",
           "nonsense": "empty or meaningless", "superseded": "replaced by a newer correction", "household": "Household",
           "line": "Last tidy %(when)s: %(n)d of %(m)d memories merged or dropped.", "none": "Last tidy %(when)s: nothing needed tidying.",
           "held": "%(n)d more wait for the next tidy (one run never removes more than a third).",
           "restored": "That run was restored (%(n)d memories back).", "kept": "kept", "show": "What changed (%(n)d)",
           "never": "Not tidied yet. The next tidy is on %(day)s night.", "off": "The weekly tidy is switched off.",
           "days": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")},
    "fr": {"duplicate": "identique à une autre mémoire", "near": "presque identique à une autre mémoire",
           "nonsense": "vide ou sans sens", "superseded": "remplacée par une correction plus récente", "household": "Foyer",
           "line": "Dernier tri %(when)s : %(n)d mémoires sur %(m)d fusionnées ou retirées.", "none": "Dernier tri %(when)s : rien à trier.",
           "held": "%(n)d de plus attendent le prochain tri (un passage ne retire jamais plus d'un tiers).",
           "restored": "Ce passage a été annulé (%(n)d mémoires remises).", "kept": "gardée", "show": "Ce qui a changé (%(n)d)",
           "never": "Pas encore de tri. Le prochain a lieu %(day)s soir.", "off": "Le tri hebdomadaire est désactivé.",
           "days": ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")},
}
_lock = threading.Lock()
JUDGE = None   # optional: an async function (hass, fact_a, fact_b) -> True when they say the same thing


def set_judge(fn) -> None:
    """Hook for a language model: it may only say whether two near-identical facts of one subject mean the same; the rules and every
    limit stay in force. With no judge (the default) such pairs are simply left alone."""
    global JUDGE
    JUDGE = fn


# ---- pure rules --------------------------------------------------------------------------------------------------------------------------
def norm(text) -> str:
    """Lower case, no accents on Latin letters, only letters and digits (of any script) and "+", single spaces. In other scripts the
    marks above and below the letters are part of the word and stay."""
    out, base = [], " "
    for c in unicodedata.normalize("NFKD", str(text or "")).casefold():
        kind = unicodedata.category(c)[0]
        if kind == "M":
            if not base.isascii():
                out.append(c)
            continue
        base = c
        out.append(c if kind in "LN" or c == "+" else " ")   # "+": a blood group A+ is not A-
    return " ".join("".join(out).split())


def tokens(text) -> frozenset:
    """The words without the filler words; a text that is nothing but such a word ("A") keeps it."""
    words = norm(text).split()
    return frozenset(w for w in words if w not in STOP) or frozenset(words)


def jaccard(a, b) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b) if (a or b) else 0.0


def nonsense(fact) -> bool:
    k, v = norm(fact.get("key")), norm(fact.get("value"))
    # one letter is an answer (a blood group, a size, a word of one sign in some scripts): never a reason to drop a fact
    return not k or not v or v in FILLER


def rank(fact) -> tuple:
    """Who survives: protected first, then the more trusted source, the surer, the newer, the older id."""
    return (1 if fact.get("protected") else 0, SOURCE_RANK.get(fact.get("source"), 0), float(fact.get("confidence") or 0),
            float(fact.get("updated_at") or 0), -int(fact.get("id") or 0))


def _pair(a, b):
    """('duplicate'|'near'|'superseded'|'maybe'|None) for two facts of ONE subject."""
    ka, kb, va, vb = tokens(a["key"]), tokens(b["key"]), tokens(a["value"]), tokens(b["value"])
    if ka == kb and va == vb:
        return "duplicate"
    if ka == kb and norm(a["value"]) != norm(b["value"]):
        return "superseded"
    kj, vj = jaccard(ka, kb), jaccard(va, vb)
    if kj >= NEAR_KEY and vj >= NEAR_VALUE:
        return "near"
    if kj >= NEAR_KEY and MAYBE_VALUE <= vj < NEAR_VALUE:
        return "maybe"
    return None


def plan(facts, limit=None) -> dict:
    """facts: [{"id", "subject", "key", "value", "source", "confidence", "updated_at", "protected"}] (the live ones).
    Returns {"actions": [{"id", "kind", "keep"}], "maybe": [(id_a, id_b)], "held": n}: what to remove, which fact each one is merged into
    (None for nonsense), the pairs only a judge may decide, and how many removals the one-third limit held back. Pure and deterministic."""
    facts = [dict(f) for f in facts or []]
    cap = len(facts) // MAX_SHARE if limit is None else limit
    by_subject, gone, actions, maybe = {}, set(), [], []
    for f in sorted(facts, key=lambda x: int(x["id"])):
        by_subject.setdefault(f.get("subject") or "", []).append(f)   # privacy: only facts of one subject ever meet
    for group in by_subject.values():
        live = []
        for f in group:
            if nonsense(f):
                if not f.get("protected"):
                    gone.add(f["id"])
                    actions.append({"id": f["id"], "kind": "nonsense", "keep": None})
            else:
                live.append(f)
        if len(live) > MAX_GROUP:
            seen = {}
            for f in live:
                sig = (tokens(f["key"]), tokens(f["value"]))
                other = seen.get(sig)
                if other is None:
                    seen[sig] = f
                    continue
                keep, lose = (other, f) if rank(other) >= rank(f) else (f, other)
                seen[sig] = keep
                gone.add(lose["id"])
                actions.append({"id": lose["id"], "kind": "duplicate", "keep": keep["id"]})
            continue
        for i, a in enumerate(live):
            for b in live[i + 1:]:
                if a["id"] in gone or b["id"] in gone:
                    continue
                kind = _pair(a, b)
                if kind is None:
                    continue
                if kind == "maybe":
                    maybe.append((a["id"], b["id"]))
                    continue
                if kind == "superseded":   # the newer correction wins, never a less trusted source over a more trusted one
                    old, new = (a, b) if float(a.get("updated_at") or 0) <= float(b.get("updated_at") or 0) else (b, a)
                    if SOURCE_RANK.get(new.get("source"), 0) < SOURCE_RANK.get(old.get("source"), 0):
                        continue
                    keep, lose = new, old
                else:
                    keep, lose = (a, b) if rank(a) >= rank(b) else (b, a)
                if lose.get("protected") and not (kind == "duplicate" and keep.get("protected")):
                    continue   # a protected fact only ever goes as the exact copy of another protected one
                gone.add(lose["id"])
                actions.append({"id": lose["id"], "kind": kind, "keep": keep["id"]})
    actions.sort(key=lambda x: (PRIORITY[x["kind"]], int(x["id"])))
    held = max(0, len(actions) - cap)
    return {"actions": actions[:cap], "maybe": maybe, "held": held}


# ---- storage ---------------------------------------------------------------------------------------------------------------------------------
def _path(hass) -> str:
    return hass.config.path("jarvis", FILE)


def load(hass) -> dict:
    import json
    base = {"settings": {"enabled": True}, "last": None, "history": [], "taught": [], "since": 0, "last_run": 0}
    try:
        with open(_path(hass), encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            base.update({k: d[k] for k in base if k in d})
            base["settings"] = {"enabled": d.get("settings", {}).get("enabled") is not False}
    except (OSError, ValueError):
        pass
    return base


def save(hass, data) -> None:
    import json, os
    p = _path(hass)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with _lock:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, p)


def note_taught(hass, subject, key) -> None:
    """The Memory page's TEACH box calls this: that fact is protected from now on. Runs in the executor."""
    d = load(hass)
    pair = [str(subject or ""), str(key or "").strip()]   # the exact (subject, key) row: unique in the facts table
    if pair not in d["taught"]:
        d["taught"].append(pair)
        save(hass, d)


def clean_settings(value) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("enabled", True), bool):
        raise ValueError("enabled must be true or false")
    return {"enabled": value.get("enabled", True)}


def _live(conn, now):
    return conn.execute("SELECT * FROM facts WHERE deleted_at IS NULL AND (expires_at IS NULL OR expires_at >= ?)", (now,)).fetchall()


def read_facts(data, now) -> list:
    """The live facts with a "protected" flag: taught in the Memory page, or stated and older than this step's install."""
    from . import knowledge
    conn = knowledge._connect()
    if conn is None:
        return []
    taught = {(s, k) for s, k in data.get("taught", [])}
    since = float(data.get("since") or 0) or float("inf")   # before the install moment is known every stated fact is protected
    out = []
    try:
        for r in _live(conn, now):
            f = knowledge._row_to_fact(r)
            f["protected"] = (f["subject"], f["key"].strip()) in taught or (f["source"] == "stated" and float(f["created_at"] or 0) < since)
            out.append(f)
    finally:
        conn.close()
    return out


def _mark(ids, when) -> int:
    """Soft-delete (the way Forget does): the row stays, deleted_at is the run's time. Only rows still live are touched."""
    from . import knowledge
    conn = knowledge._connect()
    if conn is None:
        return 0
    n = 0
    try:
        with conn:
            for i in ids:
                n += conn.execute("UPDATE facts SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL", (when, int(i))).rowcount
    finally:
        conn.close()
    return n


def _unmark(ids, when) -> int:
    from . import knowledge
    conn = knowledge._connect()
    if conn is None:
        return 0
    n = 0
    try:
        with conn:
            for i in ids:   # only what this run removed: a fact forgotten or re-taught since has another deleted_at
                n += conn.execute("UPDATE facts SET deleted_at = NULL WHERE id = ? AND deleted_at = ?", (int(i), when)).rowcount
    finally:
        conn.close()
    return n


def _entry(f, kind, keep):
    return {"id": f["id"], "subject": f["subject"], "key": f["key"], "value": f["value"], "kind": kind,
            "keep": {"id": keep["id"], "key": keep["key"], "value": keep["value"]} if keep else None}


async def run(hass, now=None) -> dict:
    """Tidy once (also from Run now). Nothing happens while the tidy is switched off. Step 652: one run at a time: a second call
    (the weekly tick and Run now together) answers at once and leaves the running one's record, and its Restore, alone."""
    lock = hass.data.setdefault("jarvis_memory_tidy_lock", asyncio.Lock())
    if lock.locked():
        return {"removed": 0, "held": 0, "busy": True}
    async with lock:
        return await _run(hass, now)


async def _run(hass, now=None) -> dict:
    d = await hass.async_add_executor_job(load, hass)
    if not d["settings"]["enabled"]:
        return {"removed": 0, "off": True}
    now = time.time() if now is None else now
    facts = await hass.async_add_executor_job(read_facts, d, now)
    p = plan(facts)
    by_id = {f["id"]: f for f in facts}
    actions = list(p["actions"])
    if JUDGE is not None and p["maybe"]:   # optional: a model may confirm near copies; limit and protection still hold
        room = max(0, len(facts) // MAX_SHARE - len(actions))
        gone = {a["id"] for a in actions}
        for ia, ib in p["maybe"]:
            if room <= 0:
                break
            a, b = by_id.get(ia), by_id.get(ib)
            if a is None or b is None or ia in gone or ib in gone:
                continue
            try:
                same = await JUDGE(hass, dict(a), dict(b))
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("JARVIS: memory tidy judge failed: %s", type(exc).__name__)
                break
            if same is not True:
                continue
            keep, lose = (a, b) if rank(a) >= rank(b) else (b, a)
            if lose.get("protected"):
                continue
            actions.append({"id": lose["id"], "kind": "near", "keep": keep["id"]})
            gone.add(lose["id"])
            room -= 1
    removed = await hass.async_add_executor_job(_mark, [a["id"] for a in actions], now)
    items = [_entry(by_id[a["id"]], a["kind"], by_id.get(a["keep"])) for a in actions if a["id"] in by_id]
    run_rec = {"at": now, "total": len(facts), "removed": removed, "held": p["held"], "items": items, "restored": 0}
    d = await hass.async_add_executor_job(load, hass)   # reload: a fact may have been taught while we worked
    if d.get("last") and d["last"].get("removed"):
        d["history"] = (d["history"] + [{k: d["last"][k] for k in ("at", "total", "removed", "restored")}])[-KEEP_HISTORY:]
    d["last"] = run_rec
    d["last_run"] = now
    await hass.async_add_executor_job(save, hass, d)
    return {"removed": removed, "held": p["held"]}


async def restore(hass) -> dict:
    """Bring back what the last run removed (once)."""
    d = await hass.async_add_executor_job(load, hass)
    last = d.get("last")
    if not last or not last.get("removed") or last.get("restored"):
        return {"ok": False, "restored": 0}
    n = await hass.async_add_executor_job(_unmark, [i["id"] for i in last["items"]], last["at"])
    last["restored"] = n
    await hass.async_add_executor_job(save, hass, d)
    return {"ok": True, "restored": n}


def schedule(hass) -> tuple:
    """(weekday, hour): the weekly review's day while it is on, else Sunday; always at night."""
    try:
        from . import weekly_review
        s = weekly_review.load(hass)["settings"]
        if s.get("enabled") and isinstance(s.get("day"), int) and 0 <= s["day"] <= 6:
            return s["day"], HOUR
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_DAY, HOUR


def due(settings, last_run, day, hour, local, now=None) -> bool:
    """True when the weekly tidy should run: switched on, the chosen weekday and hour, and not run in the last 6 days."""
    if not settings.get("enabled"):
        return False
    now = time.time() if now is None else now
    return local.weekday() == day and local.hour == hour and now - (last_run or 0) > 6 * 86400


def view(data, lang="en", day=DEFAULT_DAY) -> dict:
    """What the Memory page shows: the settings, the last run's log (texts in the reader's language) and a short history."""
    t = TEXT.get("fr" if str(lang).lower().startswith("fr") else "en")
    last = data.get("last")
    out = {"settings": dict(data["settings"]), "last_run": data.get("last_run") or 0, "history": data.get("history", []), "last": None,
           "line": t["off"] if not data["settings"]["enabled"] else t["never"] % {"day": t["days"][day % 7]}}
    if last:
        try:
            when = _local(last["at"]).strftime("%Y-%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(last["at"]))
        line = (t["line"] % {"when": when, "n": last["removed"], "m": last["total"]}) if last["removed"] else t["none"] % {"when": when}
        if last.get("held"):
            line += " " + t["held"] % {"n": last["held"]}
        if last.get("restored"):
            line += " " + t["restored"] % {"n": last["restored"]}
        out["line"] = line
        out["last"] = {"at": last["at"], "total": last["total"], "removed": last["removed"], "held": last.get("held", 0),
                       "restored": last.get("restored", 0), "can_restore": bool(last["removed"]) and not last.get("restored"),
                       "show": t["show"] % {"n": len(last["items"])}, "kept_label": t["kept"],
                       "items": [dict(i, why=t[i["kind"]], subject_name=t["household"] if i["subject"] == "household" else i["subject"])
                                 for i in last["items"]]}
    return out


def _local(ts):
    from homeassistant.util import dt as dt_util
    return dt_util.as_local(dt_util.utc_from_timestamp(ts))


def register(hass) -> None:
    """Administrator commands and the hourly check. Safe to call twice."""
    if hass.data.get(DATA):
        return
    hass.data[DATA] = True
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.helpers.event import async_track_time_change

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/memory_tidy", vol.Optional("lang"): str})
    @websocket_api.async_response
    async def ws_get(hass_, connection, msg):
        d = await hass_.async_add_executor_job(load, hass_)
        day, hour = await hass_.async_add_executor_job(schedule, hass_)   # step 571: reads the weekly review file
        res = view(d, msg.get("lang", "en"), day)
        res["day"], res["hour"] = day, hour
        connection.send_result(msg["id"], res)

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/memory_tidy_settings", vol.Optional("enabled"): bool,
                                      vol.Optional("run_now"): bool})
    @websocket_api.async_response
    async def ws_settings(hass_, connection, msg):
        d = await hass_.async_add_executor_job(load, hass_)
        if "enabled" in msg:
            d["settings"] = clean_settings({"enabled": msg["enabled"]})
            await hass_.async_add_executor_job(save, hass_, d)
        res = await run(hass_) if msg.get("run_now") else {}
        connection.send_result(msg["id"], {"settings": d["settings"], **res})

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/memory_tidy_restore"})
    @websocket_api.async_response
    async def ws_restore(hass_, connection, msg):
        connection.send_result(msg["id"], await restore(hass_))

    for cmd in (ws_get, ws_settings, ws_restore):
        websocket_api.async_register_command(hass, cmd)

    async def boot() -> None:
        d = await hass.async_add_executor_job(load, hass)
        if not d.get("since"):   # the install moment: stated facts older than this are protected (they may have been taught by hand)
            d["since"] = time.time()
            await hass.async_add_executor_job(save, hass, d)

    hass.async_create_task(boot())

    async def tick(_now=None):
        try:
            d = await hass.async_add_executor_job(load, hass)
            day, hour = await hass.async_add_executor_job(schedule, hass)   # step 571: reads the weekly review file
            if due(d["settings"], d["last_run"], day, hour, _local(time.time())):
                await run(hass)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: memory tidy failed: %s", type(exc).__name__)

    async_track_time_change(hass, tick, minute=20, second=0)
