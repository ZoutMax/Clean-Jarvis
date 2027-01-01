"""Clean Jarvis step 718: JARVIS advises on the open proposals of the Suggestions tab; an administrator still decides.

Under each open proposal (the weekly review's, the new-automation ideas and the routines JARVIS learned) the tab shows one line:
"JARVIS: Approve / Dismiss / Unsure", with one or two sentences why. The household's own JARVIS model writes it from the proposal's
facts: the counts, the room, the exact change, what the setting does and what the change costs.

The model only ever adds this text. The advice lives in a file of its own (jarvis/suggestion_advice.json); nothing here writes a
proposal, approves or dismisses. Without a model, after a timeout or an unusable answer the line is simply not there (debug log only).

When: with every weekly review (the scheduled one and Run now, right after the heads-up in the administrators' chat; a second line has the
counts), and hourly plus once after a start for open proposals that have no advice yet (learned routines, proposals from before this
step). Advice is made again only when the proposal's facts or JARVIS's reply language change.

Privacy: facts are about rooms and devices. Names of residents and their trackers are taken out before the model sees them, entity
ids are not sent, and only administrators get the advice. Nothing here names a home, a room, a person or a device.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import threading
import time

_LOGGER = logging.getLogger(__name__)

FILE = "suggestion_advice.json"
DATA = "jh_suggestion_advice"
VERDICTS = ("approve", "dismiss", "unsure")
CALL_S = 45            # one answer; a model that needs longer is left for the next round
ROUND_S = 180          # one round of proposals
MAX_ROUND = 12
MAX_TRIES = 3          # unusable answers to the same facts
MAX_REASON = 240
START_DELAY_S = 120
_lock = threading.Lock()

SYSTEM = (
    "You review one proposed change to a home's automations for its administrator, who decides. Judge only from the facts given; "
    "invent nothing and mention no people. "
    "approve: the facts show a real problem or routine and this change plausibly helps at a small cost. "
    "dismiss: the change would not solve what was counted, would make things worse, or links devices with no sensible reason. "
    "unsure: the facts are not enough. "
    "Two devices that often change around the same time are usually switched together by one person, scene or automation; that alone "
    "is no reason to let one control the other. "
    'Answer with strict JSON only: {"verdict": "approve" | "dismiss" | "unsure", "reason": "one or two short plain sentences"}. '
    )
KEEP_WORD = " The verdict itself is always one of the three English words approve, dismiss, unsure."

SETTING = {   # what the setting of a proposal does, and what more / less of it costs
    "off_minutes": ("minutes a room must be empty before its lamps go off", "lamps burn longer in an empty room",
                    "lamps may go off while someone sits still"),
    "pause_minutes": ("minutes the heating automation leaves a heater alone after a change by hand",
                      "a forgotten hand change lasts longer", "hand changes are overruled sooner"),
    "min_on_minutes": ("shortest time in minutes a heater stays on once it started", "the room overshoots its target more",
                       "the heater switches on and off more often"),
    "empty_off_minutes": ("minutes a room must be empty before its heater stops", "more heating of an empty room",
                          "the heater stops during a short absence"),
    "empty_minutes": ("minutes a room must be empty before its heater stops", "more heating of an empty room",
                      "the room cools during a short absence"),
    "door_open_seconds": ("seconds a door or window must be open before the heater stops", "more heat is lost through the opening",
                          "the heater also stops when someone only walks through"),
}


# ---- facts (pure) --------------------------------------------------------------------------------------------------------------------------
def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def review_facts(p) -> list:
    """The facts of a weekly review proposal or a new-automation idea, one per line."""
    from . import weekly_review as wr
    c = p.get("change") or {}
    out = ["Proposal: %s" % p.get("headline", "")] + ["Counted: %s" % e for e in p.get("evidence") or []]
    if c.get("type") == "new_automation":
        return out + ["Change: %s" % p.get("summary", ""), "The new automation runs every day at that time, only while someone is home, "
                      "and switches only this device."]
    var, old, new = c.get("var"), c.get("old"), c.get("new")
    if var not in SETTING or not _num(old) or not _num(new):
        return out + ["Change: %s" % p.get("summary", "")]
    what, more, less = SETTING[var]
    out += ["Change: the setting '%s' goes from %s to %s" % (what, old, new), "Cost of the change: %s" % (more if new > old else less)]
    if var == "off_minutes" and p.get("rule") == "flapping" and old * 60 >= wr.FLAP_GAP_S:
        out.append("The present %s minutes already outlast every counted drop-out (all under %d minutes), so these drop-outs do not "
                   "switch the lamps off now" % (old, wr.FLAP_GAP_S // 60))
    if var == "off_minutes" and p.get("rule") == "lamps_left_on" and old * 60 < wr.LEFT_ON_S:
        out.append("The present %s minutes are already shorter than the %d minutes or more the lamps stayed on, so something else "
                   "kept them on" % (old, wr.LEFT_ON_S // 60))
    return out


def learned_facts(s) -> list:
    """The facts of a routine JARVIS learned (a row of the panel, names already readable)."""
    return ["Proposal: a new automation. %s" % s.get("description", "")] + ["Observed: %s" % e for e in s.get("evidence") or []]


def without_people(lines, names) -> list:
    """The lines with every resident's name (and tracker's name) replaced."""
    names = sorted({n for n in names if len(n) >= 2 and n.casefold() != "jarvis"}, key=len, reverse=True)
    if not names:
        return list(lines)
    rx = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(re.escape(n) for n in names), re.I)
    return [rx.sub("a resident", x) for x in lines]


def plain(text) -> str:
    """The model's words as plain text: no HTML tags, markdown emphasis or list markers (a name like off_minutes stays whole)."""
    t = re.sub(r"</?[A-Za-z][^<>]*>", "", str(text))
    t = re.sub(r"(?m)^\s*(?:[-+*\u2022#>]+|\d+[.)])\s+", "", t)
    t = re.sub(r"[*`]+|(?<!\w)_+|_+(?!\w)", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _short(reason) -> str:
    """At most two sentences and MAX_REASON characters, whole sentences when possible."""
    ends = [m.end(1) for m in re.finditer(r"([.!?])\s+(?=\S)", reason) if not reason[m.end()].islower()]
    if len(ends) > 1:
        reason = reason[:ends[1]]
    if len(reason) <= MAX_REASON:
        return reason
    if ends and 40 < ends[0] <= MAX_REASON:
        return reason[:ends[0]]
    return reason[:MAX_REASON - 1].rsplit(" ", 1)[0] + "\u2026"


def parse(text):
    """{"verdict", "reason"} from the model's answer, or None when it is not usable."""
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("verdict"), str) or not isinstance(d.get("reason"), str):
        return None
    verdict, reason = plain(d["verdict"]).strip(" .!:\"'").lower(), _short(plain(d["reason"]))
    if verdict not in VERDICTS or not reason:
        return None
    return {"verdict": verdict, "reason": reason}


def _sig(*parts) -> str:
    return hashlib.sha1("\n".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def review_item(p, lang) -> dict:
    return {"key": "review:" + p["id"], "sig": _sig(lang, p.get("summary"), *(p.get("evidence") or [])), "facts": review_facts(p)}


def learned_item(s, lang) -> dict:
    from .pattern_analyzer import suggestion_signature   # the automation without its running count
    return {"key": "learned:%s" % s.get("id"), "sig": _sig(lang, suggestion_signature(s.get("yaml") or "")), "facts": learned_facts(s)}


# ---- storage ---------------------------------------------------------------------------------------------------------------------------------
def _store(hass) -> dict:
    """{"enabled", "items": {key: {"sig", "tries", "verdict"?, "reason"?}}}, read once (in the executor), then kept in memory."""
    with _lock:
        d = hass.data.get(DATA)
        if d is None:
            d = {"enabled": True, "items": {}}
            try:
                with open(hass.config.path("jarvis", FILE), encoding="utf-8") as fh:
                    raw = json.load(fh)
                d = {"enabled": raw.get("enabled") is not False, "items": dict(raw.get("items") or {})}
            except (OSError, ValueError, AttributeError, TypeError):
                pass
            hass.data[DATA] = d
        return d


def _save(hass) -> None:
    d = _store(hass)
    text = json.dumps({"enabled": d["enabled"], "items": dict(d["items"])}, ensure_ascii=False)
    path = hass.config.path("jarvis", FILE)
    with _lock:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(path + ".tmp", path)


def enabled(hass) -> bool:
    return _store(hass)["enabled"]


def set_enabled(hass, on) -> None:
    _store(hass)["enabled"] = on is True
    _save(hass)


def _known(hass, item):
    got = _store(hass)["items"].get(item["key"])
    return got if isinstance(got, dict) and got.get("sig") == item["sig"] else {}


def _shown(hass, item):
    got = _known(hass, item)
    return {"verdict": got["verdict"], "reason": got["reason"]} if got.get("verdict") in VERDICTS else None


def _lang(hass) -> str:
    from .language import configured_language
    return configured_language(hass)


# ---- what the panel gets (administrators only) ------------------------------------------------------------------------------------------
def _attach(hass, rows, make, wanted=lambda r: True) -> list:
    if not isinstance(rows, list) or not enabled(hass):
        return rows
    lang, out = _lang(hass), []
    for r in rows:
        try:
            got = _shown(hass, make(r, lang)) if wanted(r) else None
        except Exception:  # noqa: BLE001
            got = None
        out.append({**r, "jh_advice": got} if got else r)
    return out


def _open(p) -> bool:
    return p.get("status") == "pending" and bool(p.get("change"))


def attach_review(hass, props) -> list:
    """The weekly review's proposals with "jh_advice" on the open ones. Runs in the executor."""
    return _attach(hass, props, review_item, _open)


def attach_learned(hass, rows) -> list:
    """The learned routines of the panel with "jh_advice". Runs in the executor."""
    return _attach(hass, rows, learned_item)


# ---- asking the model ---------------------------------------------------------------------------------------------------------------------------
def _names(hass) -> set:
    out = set()
    for p in hass.states.async_all("person"):
        name = str(p.attributes.get("friendly_name") or "").strip()
        out |= {name, name.split(" ")[0]}
        for t in p.attributes.get("device_trackers") or []:
            st = hass.states.get(t)
            out |= {str(t).split(".")[-1].replace("_", " "), str((st.attributes.get("friendly_name") if st else "") or "").strip()}
    return out


def _chat(client, messages) -> str:
    kw = {"messages": messages, "max_tokens": 200, "temperature": 0.1}
    try:
        res = client.chat(thinking=False, **kw)
    except TypeError:
        res = client.chat(**kw)
    return (res or {}).get("text") or ""


def _lock_of(hass) -> asyncio.Lock:
    return hass.data.setdefault(DATA + "_lock", asyncio.Lock())


@contextlib.contextmanager
def _working(hass):
    """The panel looks again while this is on."""
    key = DATA + "_working"
    hass.data[key] = hass.data.get(key, 0) + 1
    try:
        yield
    finally:
        hass.data[key] -= 1


def busy(hass) -> bool:
    return hass.data.get(DATA + "_working", 0) > 0


async def advise(hass, items) -> None:
    """Ask the JARVIS model about the items that have no advice yet. Never raises; a model that is away ends the round."""
    with _working(hass):
        async with _lock_of(hass):
            await _ask(hass, items)


async def _ask(hass, items) -> None:
    from .language import language_task_directive
    from .websocket import _resolve_llm_client
    try:
        client = _resolve_llm_client(hass)
        if client is None or not await hass.async_add_executor_job(enabled, hass):
            return
        store = _store(hass)["items"]
        todo = [i for i in items if not _known(hass, i).get("verdict") and _known(hass, i).get("tries", 0) < MAX_TRIES][:MAX_ROUND]
        names, system, end = _names(hass), SYSTEM + language_task_directive(hass) + KEEP_WORD, time.monotonic() + ROUND_S
        for item in todo:
            if time.monotonic() > end or not enabled(hass):
                break
            facts = "\n".join("- " + x for x in without_people(item["facts"], names))
            answer = await asyncio.wait_for(hass.async_add_executor_job(
                _chat, client, [{"role": "system", "content": system}, {"role": "user", "content": facts}]), CALL_S)
            got = parse(answer)
            if got is None:
                _LOGGER.debug("JARVIS: suggestion advice: unusable answer")
            store[item["key"]] = {"sig": item["sig"], "tries": _known(hass, item).get("tries", 0) + 1, **(got or {})}
            await hass.async_add_executor_job(_save, hass)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: suggestion advice not made: %s", type(exc).__name__)


async def advise_review(hass, props) -> dict:
    """Advice on the review's open proposals. Returns the counts {"approve": n, "dismiss": n, "unsure": n} for the second line in the chat."""
    counts = dict.fromkeys(VERDICTS, 0)
    try:
        items = [review_item(p, _lang(hass)) for p in props if _open(p)]
        if not items:
            return counts
        await advise(hass, items)
        if await hass.async_add_executor_job(enabled, hass):
            for got in filter(None, (_shown(hass, i) for i in items)):
                counts[got["verdict"]] += 1
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: suggestion advice failed: %s", type(exc).__name__)
    return counts


def counts_text(counts) -> str:
    """", JARVIS advises approving 3 and dismissing 1 (unsure about 1)", or "" without advice."""
    c = counts or {}
    parts = ["%s %d" % (word, c[v]) for v, word in (("approve", "approving"), ("dismiss", "dismissing")) if c.get(v)]
    unsure = c.get("unsure")
    if parts:
        return ", JARVIS advises " + " and ".join(parts) + (" (unsure about %d)" % unsure if unsure else "")
    return ", JARVIS is unsure about %d" % unsure if unsure else ""


async def catch_up(hass) -> None:
    """Advice for every open proposal that has none, and forget the advice on proposals that are gone."""
    def read():
        from . import weekly_review as wr
        from .gui_text import suggestions as clean
        from .websocket import _get_suggestions
        lang = _lang(hass)
        return ([review_item(p, lang) for p in wr.load(hass)["proposals"] if _open(p)],
                [learned_item(s, lang) for s in clean(hass, _get_suggestions())])
    try:
        with _working(hass):
            if not await hass.async_add_executor_job(enabled, hass):
                return
            review, learned = await hass.async_add_executor_job(read)
            items = _store(hass)["items"]
            keep = {i["key"] for i in review + learned}
            for key in [k for k in items if k not in keep]:
                items.pop(key, None)
            await advise(hass, review + learned)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: suggestion advice failed: %s", type(exc).__name__)


def start(hass) -> None:
    """Once per start, a little after Home Assistant is up: the proposals that are open already."""
    from homeassistant.core import callback
    from homeassistant.helpers.event import async_call_later
    from homeassistant.helpers.start import async_at_started

    async def later(_now) -> None:
        await catch_up(hass)

    @callback
    def _advice_after_start(_hass) -> None:   # not "started": loop_watch has a value of that name, and the exposure inventory follows names
        async_call_later(hass, START_DELAY_S, later)

    async_at_started(hass, _advice_after_start)
