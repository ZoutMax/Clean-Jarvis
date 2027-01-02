"""Clean Jarvis step 723: the server part of the panel's VIRTUAL AI tab: its conversation log, the mood of an answer, and CLEAN.

The head, the command box and the microphone are in the browser (frontend/optional/virtual-ai/virtual-ai.js) and use Home Assistant's own
Assist pipeline. jarvis/virtual_ai_subscribe sends what JARVIS heard and answered, newest last, at once and again whenever a turn
is stored or deleted (SIGNAL) or this login's CLEAN moment changes. Nothing is stored here; it reads JARVIS's conversation store
(database.py) and, while the Chat history page is on, the other assistants' recorded turns (assist_log.py).

Mood: the newest answer, when JARVIS gave it a moment ago, also gets one word (MOODS) per sentence for the face (step 738; the page
splits the answer the same way, so the numbers match). His own model is asked, once per answer: the classifier model when one is set, else
the model he talks with (the same call as suggestion_advice.py). The log never waits for it: the words follow as a small message of their
own, with the overall word of the answer. Another word: neutral; a failure: no words, neutral overall. The words of a private assistant
are never given to a model here, nor those of another assistant unless this tab asked it (below), and old entries are never rated.

Step 740: the tab may ask another assistant. JARVIS's store has only his own turns, so the page says when such a turn has finished
(jarvis/virtual_ai_turn, only which pipeline) and the server reads the turn itself from the Assist memory of step 712 (assist_memory.py):
nothing the browser says is written. It goes into the caller's own panel thread with the assistant's name, and is then shown, rated and CLEANed like
JARVIS's. It is not part of what JARVIS remembers of the thread (apply.py 740b leaves it out of the seed). Never a private assistant's (owner_data.py), and not JARVIS's (his assistant stores its own).

CLEAN (jarvis/virtual_ai_clear): this login's own conversation with JARVIS outside the household Chat is deleted from the store, from the
long-term memory and from the conversation that is running. The browser keeps the moment of it with the login (user data jarvis_chat), and
nothing older is shown again, on no device; what others see of it (a room's satellite, the household Chat) stays.

Who sees what, decided here and never in the browser:
  * every login, administrators too: its own conversations, and what was said without a login to a room's voice satellite (that is heard
    in the room). Never a turn of another login, also not one spoken to a satellite; a voice device that is no longer known as a
    satellite counts as private. An administrator reads other conversations on the Chat history page, not here
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import logging
import re
import time

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send

_LOGGER = logging.getLogger(__name__)
_REG = "jarvis_virtual_ai_registered"
SIGNAL = "jarvis_virtual_ai_log"   # argument: the login whose turns changed, None for anybody's
LIMIT = 40        # conversations of one assistant shown at most
DEEP = 5          # step 749: how much further back the store is read, for the assistants that are asked less
VOICE = "ch:voice:"
PANEL = "ch:panel"   # JARVIS's own thread with a login: this tab, Home Assistant's Assist, the former Chat tab
KEPT = "jarvis_chat"   # the user data that the Chat tab kept its messages in; now only {"cleared": when}
MOODS = ("neutral", "happy", "amused", "sorry", "concerned", "surprised", "thinking", "serious", "curious",
         "warm", "proud", "relieved", "excited", "confused", "sleepy", "shy", "mischievous", "alert", "sad")   # the first of FACES in virtual-ai.js, step 955
MOOD_FRESH = 120     # seconds: an older answer is not rated any more
SENTENCES, SENTENCE = 12, 200   # sentences of an answer the model is given, characters of each
MOOD_KEEP = 100      # answers whose words are kept
MOOD_CALL = 12       # seconds the model gets for the words of one answer
MOOD_WAIT = 30       # seconds a question waits for the ones before it
_MOOD = "jarvis_virtual_ai_mood"
CLEANED = "jarvis_virtual_ai_cleaned"   # {login: the moment of its last CLEAN}; conversation.py reads it
TEXT = 8000       # characters of a question or an answer of another assistant that are kept
TAKEN = "jarvis_virtual_ai_taken"   # {(login, assistant): when the newest turn that was taken over was said}
TURN_WAIT, TURN_STEP, TURN_FRESH = 3, 0.2, 120   # seconds: for the Assist memory to have the turn, between looks, older is not taken
# who answered a turn that was handed over, by the id of the answer's row (ids are never used twice)
SPEAKERS = "CREATE TABLE IF NOT EXISTS virtual_ai_speakers (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
MOOD_PROMPT = ("You choose the facial expressions for a voice assistant that says the numbered sentences below. They can be in any "
               "language. For every sentence reply with its number and exactly one of these words, such as \"1 happy 2 neutral\", and "
               "nothing else: " + ", ".join(MOODS) + ".\n"
               "happy: good news, a wish. warm: a greeting, thanks, affection. excited: great news, a celebration. proud: a success, a hard "
               "task done. relieved: a problem is over. amused: a joke, something funny. sorry: bad news, an apology, something did "
               "not work. sad: a loss, grief. concerned: a problem, worry, care for the listener. surprised: something unexpected. thinking: a "
               "guess, weighing things. confused: the question is not clear. serious: a strict rule, a refusal. alert: a warning, danger, an "
               "alarm. curious: a question back, interest. shy: a compliment received. mischievous: teasing, a secret. sleepy: good night, "
               "late hours. neutral: everything else, such as plain facts "
               "and a finished task.")
# step 749: and its conversation entity, so the page finds the rows of an assistant after a rename (older rows have the name only)
ENGINES = "CREATE TABLE IF NOT EXISTS virtual_ai_engines (id INTEGER PRIMARY KEY, engine TEXT NOT NULL)"
# step 841: the setting with the colour of the head's mechanical eye per assistant, {pipeline id: one of COLOURS} (EYES.by in virtual-ai.js);
# an assistant without one gets a colour by its place in the list
EYES = "jh_eye_colours"
COLOURS = ("red", "orange", "blue", "tricolour", "white", "magenta", "cyan", "violet", "yellow")
# Before 1.0.30 the page chose by these words, in this order, in the conversation entity's id or else in the pipeline's name. A home from
# then keeps its colours: they are saved as its choices once. A new home (config_flow.py marks it) never gets here
OLD_EYES = (("claude", "orange"), ("bank", "blue"), ("custom", "tricolour"), ("anonym", "white"))
ASKED = "\n[New message, answer this one]\n"   # household_chat (step 514) puts the chat's last lines before a follow-up: not shown here


def satellites(hass) -> dict:
    """{device id: room, else the device's own name} of every device with an assist_satellite entity, read live."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    areas, devices, entities, out = ar.async_get(hass), dr.async_get(hass), er.async_get(hass), {}
    for entity_id in hass.states.async_entity_ids("assist_satellite"):
        entry = entities.async_get(entity_id)
        if entry is None or not entry.device_id:
            continue
        device = devices.async_get(entry.device_id)
        area_id = entry.area_id or getattr(device, "area_id", None)
        area = areas.async_get_area(area_id) if area_id else None
        out[entry.device_id] = (getattr(area, "name", None) or getattr(device, "name_by_user", None) or getattr(device, "name", None) or "Voice")
    return out


def head_light(hass):
    """Step 733: the light whose colour the head's lamps follow: the first light (by entity id) of Home Assistant's OpenRGB
    integration that is not disabled, else None. Read from the entity registry each time, so it follows what is added or removed."""
    try:
        from homeassistant.helpers import entity_registry as er
        ids = sorted(e.entity_id for e in er.async_get(hass).entities.values()
                     if getattr(e, "platform", None) == "openrgb" and e.entity_id.startswith("light.") and not getattr(e, "disabled_by", None))
    except Exception:  # noqa: BLE001 - no registry: the head keeps its own light
        return None
    return ids[0] if ids else None


def eye_assistants(hass) -> list:
    """[{id, name}] of every pipeline of Home Assistant that is not JARVIS's own, read live; [] while Assist is not loaded."""
    return [{"id": p.id, "name": str(p.name or p.id)} for p in _others(hass)]


def _others(hass) -> list:
    try:
        from homeassistant.components.assist_pipeline import async_get_pipelines
        from homeassistant.helpers import entity_registry as er
        known = er.async_get(hass)
        return [p for p in async_get_pipelines(hass) if getattr(known.async_get(p.conversation_engine), "platform", None) != "jarvis"]
    except Exception:  # noqa: BLE001 - Assist is not loaded
        return []


def clean_eyes(value) -> dict:
    """The setting as it may be saved; ValueError for anything else."""
    if not isinstance(value, dict) or len(value) > 200:
        raise ValueError("A colour per assistant is expected")
    out = {str(k)[:64]: v for k, v in value.items() if v}
    if any(v not in COLOURS for v in out.values()):
        raise ValueError("Not one of the eye colours")
    return out


def _chosen(hass):
    """The saved choices, {} for a home that was set up after the setting came, None for an older home without any yet."""
    from . import jarvis_config
    saved = jarvis_config.get(EYES)
    if isinstance(saved, dict):
        return saved
    return {} if any(EYES in entry.data for entry in hass.config_entries.async_entries("jarvis")) else None


def _old_eyes(hass) -> dict:
    out = {}
    for p in _others(hass):
        for text in (p.conversation_engine, p.name):   # the entity first, as the page did
            colour = next((c for word, c in OLD_EYES if word in str(text or "").lower()), None)
            if colour:
                out[p.id] = colour
                break
    return out


def eye_colours(hass) -> dict:
    """{pipeline id: colour}, what the page uses."""
    try:
        saved = _chosen(hass)
        return _old_eyes(hass) if saved is None else saved
    except Exception:  # noqa: BLE001 - the colours by place
        return {}


async def async_keep_eyes(hass) -> None:
    """Once, on the first start with this setting: an older home's colours become its choices."""
    from . import jarvis_config
    if _chosen(hass) is None and _others(hass):
        await hass.async_add_executor_job(jarvis_config.set, EYES, _old_eyes(hass))


def read_rows(viewer: str, devices, limit: int) -> list:
    """The newest rows this login may see, oldest first. The rule is in the query itself: nothing else leaves the store."""
    from . import database
    from .optional_extras import SKIP_SOURCES
    if not viewer:
        return []
    rooms = sorted(devices)
    shared = " OR (COALESCE(user_id, '') = '' AND device_id IN (%s))" % ",".join("?" * len(rooms)) if rooms else ""
    where = "COALESCE(device_id, '') NOT IN (%s) AND (user_id = ?%s)" % (",".join("?" * len(SKIP_SOURCES)), shared)
    args = [*SKIP_SOURCES, viewer, *rooms]
    with database._connect() as conn:
        rows = conn.execute("SELECT id, timestamp, device_id, role, content, user_id FROM conversations WHERE " + where
                            + " ORDER BY id DESC LIMIT ?", (*args, limit * 2 + 2)).fetchall()
    return [dict(r) for r in reversed(rows)]


def place(source: str, rooms: dict) -> str:
    """Where a turn came from, in words."""
    if source.startswith("ch:chat:g:"):
        return "House group chat"
    if source.startswith("ch:chat:"):
        return "Household Chat"
    if source == PANEL:
        return "Assist"
    return rooms.get(source[len(VOICE):] if source.startswith(VOICE) else source) or "Voice"


def _utc(stamp) -> str:
    """The store keeps UTC without saying so; the browser needs to know."""
    s = str(stamp or "")
    return s if not s or s.endswith("Z") or "+" in s[10:] else s + "+00:00"


async def cleared_at(hass, viewer: str) -> str:
    """When this login pressed CLEAN last, "" for never."""
    try:
        from homeassistant.components.frontend.storage import async_user_store
        kept = (await async_user_store(hass, viewer)).data.get(KEPT)
        stamp = str((kept or {}).get("cleared") or "")
        return stamp if stamp and datetime.fromisoformat(stamp) else ""
    except Exception:  # noqa: BLE001 - never cleaned, or not readable
        return ""


async def cleared_by(hass, viewer: str) -> dict:
    """{whose turns: when this login cleaned them} (step 749)."""
    try:
        from homeassistant.components.frontend.storage import async_user_store
        kept = (await async_user_store(hass, viewer)).data.get(KEPT)
        return {str(k): str(v) for k, v in ((kept or {}).get("by") or {}).items()}
    except Exception:  # noqa: BLE001 - never cleaned, or not readable
        return {}


def _when(stamp: str) -> datetime:
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def sentences(text) -> list:
    """An answer in sentences: cut at new lines and after . ! ? or an ellipsis followed by a space, so "3.5" stays whole. The page does
    the same (pieces in virtual-ai.js): the words are matched to its sentences by their number."""
    cut = re.sub("([.!?\u2026]+)[ \t\r\u00a0]+", "\\1\n", str(text or "")).split("\n")
    return [s.strip()[:SENTENCE] for s in cut if s.strip()][:SENTENCES]


def parse_moods(text, n: int) -> list:
    """The model's word for each of n sentences: by the numbers it wrote, else in the order of its known words; a sentence without one is
    neutral. No known word at all: []."""
    said = str(text or "").lower()
    by = {}
    for i, word in re.findall(r"(\d+)[^a-z0-9\n]*([a-z]+)", said):
        if word in MOODS and 0 < int(i) <= n:
            by.setdefault(int(i), word)
    if not by:
        by = dict(enumerate([w for w in re.findall(r"[a-z]+", said) if w in MOODS][:n], 1))
    return [by.get(i, "neutral") for i in range(1, n + 1)] if by else []


def overall(words: list) -> str:
    """One word for the whole answer: the most frequent one that is not neutral."""
    found = Counter(w for w in words if w != "neutral").most_common(1)
    return found[0][0] if found else "neutral"


def _model(hass):
    """The small classifier model when one is set up, else the model JARVIS talks with."""
    try:
        from . import observer
        small = getattr(observer._STATE, "classifier_provider", None)
        if small is not None:
            return small
    except Exception:  # noqa: BLE001
        pass
    from .websocket import _resolve_llm_client
    return _resolve_llm_client(hass)


async def async_mood(hass, key: str, answer: str) -> list:
    """The words for one answer, one per sentence, [] without them. Asked once: a second reader waits for the same call. One question at a
    time (JARVIS's own answers go first), the next one waits its turn. A question that got no turn, took too long or was cancelled keeps
    nothing: a later read asks again."""
    kept = hass.data.setdefault(_MOOD, {})
    if key not in kept:
        client, said = _model(hass), sentences(answer)
        if client is None or not said:
            return []
        lock = hass.data.setdefault(_MOOD + "_lock", asyncio.Lock())

        async def ask():
            from .suggestion_advice import _chat
            try:
                await asyncio.wait_for(lock.acquire(), MOOD_WAIT)
            except asyncio.TimeoutError:
                return None
            try:   # the limit ends the waiting, not the thread that is in the model
                return parse_moods(await asyncio.wait_for(hass.async_add_executor_job(_chat, client, [
                    {"role": "system", "content": MOOD_PROMPT},
                    {"role": "user", "content": "\n".join("%d. %s" % (i, s) for i, s in enumerate(said, 1))}]), MOOD_CALL), len(said))
            except asyncio.TimeoutError:
                return None
            except Exception as exc:  # noqa: BLE001 - no word of the conversation in the log
                _LOGGER.debug("JARVIS: no mood for an answer: %s", type(exc).__name__)
                return []
            finally:
                lock.release()

        def done(task) -> None:   # also for a task cancelled before it ever ran
            words = None if task.cancelled() or task.exception() else task.result()
            if words is None:
                kept.pop(key, None)
                return
            kept[key] = words
            for old in [k for k, v in kept.items() if isinstance(v, list)][:-MOOD_KEEP]:
                del kept[old]
        kept[key] = hass.async_create_background_task(ask(), "jarvis virtual ai mood")
        kept[key].add_done_callback(done)
    task = kept[key]
    if isinstance(task, list):
        return task
    await asyncio.wait({task})   # wait(): a page that closes meanwhile does not cancel the question
    return [] if task.cancelled() or task.exception() else task.result() or []


def _own_rows(viewer: str, other: tuple | None = None, own: bool = False) -> tuple:
    """This login's own thread with JARVIS: (its ids, what is in it as (role, text)). Step 749: own = JARVIS's turns only; other =
    (conversation entity, name): only the turns that were handed over from that assistant."""
    from . import database
    with database._connect() as conn:
        rows = conn.execute("SELECT id, role, content FROM conversations WHERE user_id = ? AND device_id = ?", (viewer, PANEL)).fetchall()
    if own or other:
        names = _speakers([r["id"] for r in rows])   # by the id of the answer; the question is the row before it
        engines = _engines(list(names))
        if other:
            names = {i: n for i, n in names.items() if (engines[i] == other[0] if i in engines else n == other[1])}
        theirs = set(names) | {i - 1 for i in names}
        rows = [r for r in rows if (r["id"] in theirs) == bool(other)]
    return [r["id"] for r in rows], [(r["role"], r["content"]) for r in rows]


def _drop_rows(ids: list) -> None:
    from . import optional_extras as oe
    for i in range(0, len(ids), 500):   # a long thread: not more ids at once than SQLite takes
        oe._chat_delete(ids[i:i + 500])


def _drop_memory(viewer: str, said: list) -> None:
    """The same words out of the long-term memory (memory.py), whichever of its three stores holds them; only this login's.
    Matched by role and text: an entry there does not say which chat it is from, so the same words that this login said in another
    chat go too. A further backend in memory.py needs its own delete here."""
    from . import memory
    if not said:
        return
    said = set(said)
    memory._ensure_initialized()
    if memory._pgvector_available:
        from . import memory_pgvector as pg
        conn = pg._connect()
        try:
            with conn.cursor() as cur:
                cur.executemany(f"DELETE FROM {pg._TABLE} WHERE user_id = %s AND role = %s AND content = %s", [(viewer, r, t) for r, t in said])
            conn.commit()
        finally:
            conn.close()
    if memory._chromadb_available and memory._collection is not None:
        got = memory._collection.get(where={"user_id": viewer})
        ids = [i for i, text, meta in zip(got["ids"], got["documents"], got["metadatas"]) if ((meta or {}).get("role"), text) in said]
        if ids:
            memory._collection.delete(ids=ids)
    if memory._fts_available:
        import sqlite3
        conn = sqlite3.connect(memory._DB_PATH)
        try:
            with conn:
                ids = []
                for rowid, text, meta in conn.execute("SELECT rowid, content, metadata FROM memory_fts").fetchall():
                    try:
                        meta = json.loads(meta)
                    except (TypeError, ValueError):
                        continue
                    if meta.get("user_id") == viewer and (meta.get("role"), text) in said:
                        ids.append((rowid,))
                conn.executemany("DELETE FROM memory_fts WHERE rowid = ?", ids)
        finally:
            conn.close()


def store_turn(viewer: str, q: str, a: str, name: str, engine: str = "") -> None:
    """One turn of another assistant into the caller's own panel thread, with its name."""
    from . import database
    with database._connect() as conn:
        conn.execute(SPEAKERS)
        for role, content in (("user", q), ("assistant", a)):
            row = conn.execute("INSERT INTO conversations (timestamp, device_id, role, content, user_id) VALUES (?,?,?,?,?)",
                               (datetime.now(timezone.utc).replace(tzinfo=None).isoformat(), PANEL, role, content, viewer))
        conn.execute("INSERT INTO virtual_ai_speakers (id, name) VALUES (?, ?)", (row.lastrowid, name))
        if engine:
            conn.execute(ENGINES)
            conn.execute("INSERT INTO virtual_ai_engines (id, engine) VALUES (?, ?)", (row.lastrowid, engine))
    database.jh_tell(viewer)


def _engines(ids: list) -> dict:
    """{row id: conversation entity of the assistant that answered} of these rows, as far as it was kept."""
    from . import database
    if not ids:
        return {}
    with database._connect() as conn:
        conn.execute(ENGINES)
        return {r[0]: r[1] for r in conn.execute("SELECT id, engine FROM virtual_ai_engines WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}


def _whose(entry: dict) -> str:
    """Whose turn it is (step 749): another assistant's by its conversation entity, an older one by its name, else JARVIS's."""
    return entry.get("agent") or ("name:%s" % entry["by"] if entry.get("by") else "jarvis")


def newest_of_each(entries: list, limit: int) -> list:
    """The newest `limit` entries of every assistant: the page shows one assistant's at a time (step 749)."""
    seen, out = Counter(), []
    for e in reversed(entries):
        key = _whose(e)
        seen[key] += 1
        if seen[key] <= limit:
            out.append(e)
    return out[::-1]


def _speakers(ids: list) -> dict:
    """{row id: the assistant that answered} of those of these rows that were handed over."""
    from . import database
    if not ids:
        return {}
    with database._connect() as conn:
        conn.execute(SPEAKERS)
        return {r[0]: r[1] for r in conn.execute("SELECT id, name FROM virtual_ai_speakers WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}


async def async_entries(hass, viewer: str, limit: int = LIMIT) -> tuple:
    """(the log, when this login pressed CLEAN last)."""
    from . import optional_extras as oe
    rooms = satellites(hass)
    rows = await hass.async_add_executor_job(read_rows, viewer, set(rooms), limit * DEEP)   # one assistant's many turns do not push out another's
    pairs = oe.chat_pairs(rows)
    await hass.async_add_executor_job(oe._chat_answers, pairs)   # an answer beyond the page edge; same login and device only
    out = [{"id": "c:%s" % p["id"], "t": _utc(p["t"]), "where": place(p["source"], rooms), "own": p["user_id"] == viewer,
            "q": str(p["q"]).rpartition(ASKED)[2], "a": p["a"]} for p in pairs]
    names = await hass.async_add_executor_job(_speakers, [i for p in pairs for i in p["ids"]])
    engines = await hass.async_add_executor_job(_engines, [i for p in pairs for i in p["ids"]])
    for e, p in zip(out, pairs):
        by = next((names[i] for i in p["ids"] if i in names), None)
        if by:
            e["by"] = by
        agent = next((engines[i] for i in p["ids"] if i in engines), None)
        if agent:
            e["agent"] = agent
    handed = [(e["q"].strip(), _when(e["t"])) for e in out if e.get("by")]   # the recording of the other assistants has these too
    for t in await oe._assist_rows(hass, viewer):   # a private assistant's turns are already left out
        if viewer and str(t.get("user") or "") == viewer:
            if any(q == str(t.get("q", "")).strip()[:TEXT] and abs((_when(_utc(t.get("t"))) - at).total_seconds()) < MOOD_FRESH for q, at in handed):
                continue
            out.append({"id": str(t.get("id")), "t": _utc(t.get("t")), "where": t.get("agent_name") or "Assist", "own": True, "q": t.get("q", ""), "a": t.get("a", ""), "by": t.get("agent_name") or "Another assistant", "agent": t.get("agent") or ""})
    out.sort(key=lambda e: e["t"])
    after = await cleared_at(hass, viewer)
    if after:
        out = [e for e in out if _when(e["t"]) > _when(after)]
    gone = await cleared_by(hass, viewer)   # step 749: CLEAN of one assistant
    if gone:
        out = [e for e in out if _whose(e) not in gone or _when(e["t"]) > _when(gone[_whose(e)])]
    kept = hass.data.get(_MOOD) or {}
    for e in out:
        words = kept.get(_key(e))
        e["mood"] = None
        if isinstance(words, list):
            e["mood"], e["moods"] = overall(words), words
    return newest_of_each(out, limit), after


def _key(entry: dict) -> str:
    return "%s %s" % (entry["id"], hash(entry["a"]))


def unrated(entries: list):
    """The newest entry when it wants a mood: an answer JARVIS gave a moment ago ("c:": his own; "a:" is another assistant's)."""
    e = entries[-1] if entries else None
    if e and e["mood"] is None and e["id"].startswith("c:") and e["a"] and (datetime.now(timezone.utc) - _when(e["t"])).total_seconds() < MOOD_FRESH:
        return e
    return None


@websocket_api.websocket_command({vol.Required("type"): "jarvis/virtual_ai_subscribe"})
@websocket_api.async_response
async def ws_virtual_ai_subscribe(hass, connection, msg) -> None:
    """The log of the connection's own login, as long as its page is open: {entries, cleared, now, eyes, head_light}, later {mood: {id, mood, moods}}."""
    from . import optional_extras as oe
    viewer = oe._viewer(connection)
    now = {"closed": False, "busy": True, "again": False}
    unsubs, tasks, rating = [], set(), set()

    def spawn(coro, name: str) -> None:   # background: a start-up of Home Assistant never waits for the model
        task = hass.async_create_background_task(coro, name)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def send(data: dict) -> None:
        if not now["closed"]:
            connection.send_message(websocket_api.event_message(msg["id"], data))

    async def read():
        try:
            return (*await async_entries(hass, viewer), await cleared_by(hass, viewer))
        except Exception as exc:  # noqa: BLE001 - no text of a conversation in the log
            _LOGGER.warning("JARVIS: the Virtual AI log could not be read: %s", type(exc).__name__)
            return None

    async def rate(entry: dict) -> None:
        try:
            words = await async_mood(hass, _key(entry), entry["a"])
            send({"mood": {"id": entry["id"], "mood": overall(words), "moods": words}})
        finally:   # a question that ended without a word: a later read asks again
            rating.discard(_key(entry))

    def show(got) -> None:
        if now["closed"]:
            return
        if got is None:
            send({"error": True})
            return
        send({"entries": got[0], "cleared": got[1], "cleared_by": got[2], "now": datetime.now(timezone.utc).isoformat(),   # now: the page's clock may be off
              "eyes": eye_colours(hass), "head_light": head_light(hass)})   # step 733: only which light; its state the page has from Home Assistant
        e = unrated(got[0])
        if e and _key(e) not in rating:
            rating.add(_key(e))
            spawn(rate(e), "jarvis virtual ai rate")

    async def follow() -> None:   # one read at a time; what changes meanwhile is read once more
        while now["again"] and not now["closed"]:
            now["again"] = False
            show(await read())
        now["busy"] = False

    @callback   # without it the dispatcher runs this in a worker thread, where no task can be started
    def changed(*user) -> None:
        if user and user[0] not in (None, "", viewer):   # another login's own turn: nothing of it is ever shown here
            return
        now["again"] = True
        if not now["busy"]:
            now["busy"] = True
            spawn(follow(), "jarvis virtual ai follow")

    def stop() -> None:
        now["closed"] = True
        while unsubs:   # each one once, however often the page's end is told
            unsubs.pop()()
        for task in list(tasks):
            task.cancel()

    # listening before the first read: nothing stored meanwhile is missed
    unsubs.append(async_dispatcher_connect(hass, SIGNAL, changed))
    connection.subscriptions[msg["id"]] = stop
    try:   # CLEAN on another device of this login: its moment is saved after the rows are deleted
        from homeassistant.components.frontend.storage import async_user_store
        if viewer:
            store = await async_user_store(hass, viewer)
            if not now["closed"]:   # a page gone meanwhile: stop() has run and would never end this one
                unsubs.append(store.async_subscribe(KEPT, changed))
    except Exception:  # noqa: BLE001 - a Home Assistant without it: the next turn brings the moment
        pass
    if now["closed"]:
        return
    got = await read()
    if now["closed"]:
        return
    if got is None:
        connection.subscriptions.pop(msg["id"], None)
        stop()
        connection.send_error(msg["id"], "not_available", "The conversation log is not available right now")
        return
    connection.send_result(msg["id"])
    show(got)
    await follow()


@websocket_api.websocket_command({vol.Required("type"): "jarvis/virtual_ai_clear", vol.Optional("pipeline"): str})
@websocket_api.async_response
async def ws_virtual_ai_clear(hass, connection, msg) -> None:
    """CLEAN: only ever the login of the connection that asks. With a pipeline (step 749) only the turns of its assistant."""
    from . import optional_extras as oe
    viewer = oe._viewer(connection)
    try:
        if not viewer:
            raise ValueError("no login")
        from .conversation import jh_forget_login
        other, keys = None, []
        if msg.get("pipeline"):
            from homeassistant.components.assist_pipeline import async_get_pipeline
            from homeassistant.helpers import entity_registry as er
            pipeline = async_get_pipeline(hass, msg["pipeline"])
            engine = pipeline.conversation_engine
            if getattr(er.async_get(hass).async_get(engine), "platform", None) == "jarvis":
                keys = ["jarvis"]
            else:
                other = (engine, str(pipeline.name or "another assistant"))
                keys = [engine, "name:%s" % other[1]]
        if not other:
            hass.data.setdefault(CLEANED, {})[viewer] = time.monotonic()   # first: a reply still being made is not written afterwards
        cleared = datetime.now(timezone.utc).isoformat()   # before the read: what another device stores from here on is kept and shown
        ids, said = await hass.async_add_executor_job(_own_rows, viewer, other, bool(keys) and not other)
        if not other:
            # the memory first: when it fails the rows stay, and the next CLEAN still knows the words
            await hass.async_add_executor_job(_drop_memory, viewer, said)
        await hass.async_add_executor_job(_drop_rows, ids)
        if not other:
            jh_forget_login(viewer)
    except Exception as exc:  # noqa: BLE001 - no text of a conversation in the log
        _LOGGER.warning("JARVIS: a conversation could not be deleted: %s", type(exc).__name__)
        connection.send_error(msg["id"], "not_deleted", "JARVIS could not delete everything; try again")
        return
    connection.send_result(msg["id"], {"cleared": cleared, **({"keys": keys} if keys else {})})


async def async_newest_turn(hass, user: str, engine):
    """(question, answer) that this login had last with this assistant and that was not taken over yet, from the Assist memory of
    step 712; None when it has none within TURN_WAIT seconds, or keeps none of this assistant."""
    from .assist_memory import DATA
    memory = hass.data.get(DATA)
    agent = None if memory is None or memory.unhook is None else memory.agent_key(engine)
    if agent is None:
        return None
    taken = hass.data.setdefault(TAKEN, {})
    end = time.monotonic() + TURN_WAIT
    while True:
        said = memory.messages(user, agent)[-2:]
        if [m["role"] for m in said] == ["user", "assistant"] and said[1].get("ts"):
            at = _when(said[1]["ts"])
            if (datetime.now(timezone.utc) - at).total_seconds() < TURN_FRESH and (user, agent) not in taken or at > taken.get((user, agent), at):
                taken[(user, agent)] = at   # no await since it was read: two calls never take the same turn
                return said[0]["text"], said[1]["text"]
        if time.monotonic() >= end:
            return None
        await asyncio.sleep(TURN_STEP)


@websocket_api.websocket_command({vol.Required("type"): "jarvis/virtual_ai_turn", vol.Required("pipeline"): str})
@websocket_api.async_response
async def ws_virtual_ai_turn(hass, connection, msg) -> None:
    """A turn that this tab had with another assistant has finished: it goes into the log of the caller's own login: {stored}. Which
    assistant it was is read from Home Assistant's pipeline, what was said from the Assist memory; the page's word is only the signal."""
    from . import optional_extras as oe
    user = oe._viewer(connection)
    try:
        from homeassistant.components.assist_pipeline import async_get_pipeline
        from homeassistant.helpers import entity_registry as er
        from .owner_data import agent_owners
        pipeline = async_get_pipeline(hass, msg["pipeline"])
        engine = pipeline.conversation_engine
        own = getattr(er.async_get(hass).async_get(engine), "platform", None) == "jarvis"
        keep = bool(user) and not own and agent_owners(hass, engine) is None   # fails closed: not stored
        turn = await async_newest_turn(hass, user, engine) if keep else None
        if turn:
            await hass.async_add_executor_job(store_turn, user, turn[0][:TEXT], turn[1][:TEXT], str(pipeline.name or "another assistant"), engine)
    except Exception as exc:  # noqa: BLE001 - no text of a conversation in the log
        _LOGGER.warning("JARVIS: a turn could not be stored: %s", type(exc).__name__)
        connection.send_error(msg["id"], "not_stored", "This turn could not be stored")
        return
    connection.send_result(msg["id"], {"stored": bool(turn)})


def watch_store(hass) -> None:
    """SIGNAL for every turn that is stored or deleted: by JARVIS's assistant, the Chat history page or the recording of the other
    assistants (database.jh_tell, called by each of them). Their rows are written in the loop and in worker threads."""
    from . import database
    database.jh_changed = lambda user: hass.loop.call_soon_threadsafe(async_dispatcher_send, hass, SIGNAL, user)


def register(hass) -> None:
    if not hass.data.get(_REG):
        hass.data[_REG] = True
        watch_store(hass)
        websocket_api.async_register_command(hass, ws_virtual_ai_subscribe)
        websocket_api.async_register_command(hass, ws_virtual_ai_clear)
        websocket_api.async_register_command(hass, ws_virtual_ai_turn)
        try:
            from homeassistant.helpers.start import async_at_started
            async_at_started(hass, async_keep_eyes)
        except Exception as exc:  # noqa: BLE001 - the colours are then worked out at each read
            _LOGGER.debug("JARVIS: the eye colours are not saved at start: %s", exc)
