"""Clean Jarvis step 712: a chat in Home Assistant's Assist pop-up is remembered until its owner clears it, as in any AI chat app.

Home Assistant forgets a conversation after 5 quiet minutes and at every restart. This keeps, per Home Assistant login and per assistant,
what was asked and answered in the Assist pop-up (and the companion app's own Assist screen, which runs the same assistant pipeline):
  * the model: a new conversation starts with the earlier messages, so the assistant still knows them;
  * the pop-up: optional/assist/assist-memory.js shows them again (jarvis/assist_history) until Clear history (jarvis/assist_history_clear).
JARVIS's own agent is left out: it has its own memory and its own rule for a fresh chat (jh_fresh_chat_minutes).

The hook: Home Assistant's pipeline opens each turn with conversation.async_get_chat_log(). That name in the conversation package is
replaced by the wrapper below while JARVIS is loaded: a conversation log that is new gets the earlier messages before the new question
(from memory, no file is read), and a turn that was answered is kept afterwards. Turns of a voice satellite or without
a login, and conversations that do not come from the pipeline (automations, conversation.process), are neither read nor kept.
If Home Assistant no longer has what this needs, nothing is replaced, the commands say memory: false and Assist works as it always did;
an error here never stops a chat.

Privacy: a private store (.storage/jarvis.assist_memory), text only (no thinking, tool calls or results). Both commands only ever use the
login of the connection that asks; an administrator gets no other login's chat either. A removed login's chats are deleted.
"""
from __future__ import annotations

from contextlib import contextmanager
import logging

import voluptuous as vol
from homeassistant.components import websocket_api

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
KEEP = 400              # messages kept per login and assistant
SHOWN = 100             # messages the pop-up shows again
WINDOW = 40             # messages given to a model whose own limit is not known
WINDOW_CHARS = 32000    # and at most this many characters
MAX_TEXT = 8000         # characters kept per message
SAVE_DELAY = 5          # seconds: one write for a burst of turns
DATA = "jarvis_assist_memory"
STORE_KEY = "jarvis.assist_memory"


class AssistMemory:
    def __init__(self, hass, store, chats) -> None:
        self.hass = hass
        self.store = store
        # login -> assistant -> [{"role": "user" | "assistant", "text", "ts"}]; an empty list = known, and cleared
        self.chats: dict = {u: dict(c) for u, c in (chats or {}).items() if isinstance(c, dict)}
        self.clears: dict = {}     # (login, assistant) -> how often it was cleared: an answer still on its way is not kept
        self.unhook = None

    def _data(self) -> dict:
        return {"chats": {u: {a: list(m) for a, m in c.items()} for u, c in self.chats.items()}}

    def _save(self) -> None:
        self.store.async_delay_save(self._data, SAVE_DELAY)

    async def async_flush(self) -> None:
        await self.store.async_save(self._data())

    def messages(self, user: str, agent: str) -> list:
        return self.chats.get(user, {}).get(agent) or []

    def known(self, user: str, agent: str) -> bool:
        return agent in self.chats.get(user, {})

    def add(self, user: str, agent: str, messages) -> None:
        kept = (self.messages(user, agent) + list(messages))[-KEEP:]
        while kept and kept[0]["role"] != "user":   # never starts with an answer to a question that was trimmed
            kept.pop(0)
        self.chats.setdefault(user, {})[agent] = kept
        self._save()

    async def async_clear(self, user: str, agent: str) -> None:
        self.clears[(user, agent)] = self.clears.get((user, agent), 0) + 1
        self.chats.setdefault(user, {})[agent] = []
        await self.async_flush()

    async def async_forget_user(self, user: str) -> None:
        if self.chats.pop(user, None) is not None:
            await self.async_flush()

    # ------------------------------------------------------------------------------------------------ the model's side
    def agent_key(self, engine):
        """What an assistant's chats are kept under: its registry id (a renamed entity keeps its chats), else its own id. None for
        JARVIS's own agent."""
        if not engine or any(engine == e.entry_id for e in self.hass.config_entries.async_entries(DOMAIN)):
            return None
        from homeassistant.helpers import entity_registry as er
        entry = er.async_get(self.hass).async_get(engine)
        if entry is None:
            return str(engine)
        return None if entry.platform == DOMAIN else str(entry.id)

    def window(self, engine):
        """(messages, characters) this assistant's model gets at most. An Ollama assistant has both in its own settings: max_history
        counts questions (0 = all), num_ctx is the room for the whole conversation in tokens; half of it is left for the rest."""
        try:
            from homeassistant.helpers import entity_registry as er
            entry = er.async_get(self.hass).async_get(engine)
            if entry is not None and entry.platform == "ollama":
                options = self.hass.config_entries.async_get_entry(entry.config_entry_id).subentries[entry.config_subentry_id].data
                rounds = int(options.get("max_history", 20))
                return (2 * rounds if rounds > 0 else KEEP), 2 * int(options.get("num_ctx", 8192))
        except Exception:  # noqa: BLE001 - other settings: the general limit
            pass
        return WINDOW, WINDOW_CHARS

    def recall(self, user: str, agent: str, engine) -> list:
        limit, chars = self.window(engine)
        out = []
        for m in reversed(self.messages(user, agent)[-limit:]):
            chars -= len(m["text"])
            if chars < 0:
                break
            out.append(m)
        out.reverse()
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def begin(self, user_input, log, content_types):
        """The start of a turn: earlier messages into a new log. Returns what end() needs, None for a turn that is not remembered."""
        user = getattr(getattr(user_input, "context", None), "user_id", None)
        if not user or getattr(user_input, "satellite_id", None):
            return None
        agent = self.agent_key(user_input.agent_id)
        question = log.content[-1]
        if agent is None or getattr(question, "role", None) != "user":
            return None
        if all(c.role == "system" for c in log.content[:-1]):
            user_content, assistant_content = content_types
            old = [user_content(content=m["text"]) if m["role"] == "user"
                   else assistant_content(agent_id=user_input.agent_id, content=m["text"])
                   for m in self.recall(user, agent, user_input.agent_id)]
            log.content[-1:-1] = old
            if isinstance(getattr(log, "turn_start", None), int):
                log.turn_start += len(old)   # the trace of this turn begins at the new question
        return user, agent, question, self.clears.get((user, agent), 0)

    def end(self, turn, log) -> None:
        user, agent, question, clears = turn
        if clears != self.clears.get((user, agent), 0):
            return   # cleared while the answer was on its way
        start = next((i for i in range(len(log.content) - 1, -1, -1) if log.content[i] is question), None)
        if start is None or not (question.content or "").strip():
            return
        texts = [c.content for c in log.content[start + 1:] if c.role == "assistant" and isinstance(c.content, str) and c.content.strip()]
        if not texts or texts[-1].startswith("Error: "):   # Home Assistant's own words for a turn that failed
            return
        from homeassistant.util import dt as dt_util
        now = dt_util.utcnow().isoformat()
        self.add(user, agent, [{"role": "user", "text": question.content[:MAX_TEXT], "ts": now},
                               {"role": "assistant", "text": "\n\n".join(t.strip() for t in texts)[:MAX_TEXT], "ts": now}])

    def hook(self) -> bool:
        """Puts the wrapper in place. False (and nothing changed) when this Home Assistant does not have what it needs."""
        try:
            from homeassistant.components import conversation
            original = conversation.async_get_chat_log
            types = (conversation.UserContent, conversation.AssistantContent)
            types[0](content="x")
            types[1](agent_id="x", content="x")
        except (ImportError, AttributeError, TypeError):
            return False

        @contextmanager
        def async_get_chat_log(hass, session, user_input=None, **kwargs):
            with original(hass, session, user_input, **kwargs) as log:
                turn = None
                if user_input is not None:
                    try:
                        turn = self.begin(user_input, log, types)
                    except Exception:  # noqa: BLE001 - a chat must never fail because of this
                        _LOGGER.exception("Assist memory: earlier messages not given")
                yield log
                if turn is not None:   # not after an error or a pop-up that was closed: there is no answer to keep
                    try:
                        self.end(turn, log)
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("Assist memory: turn not kept")

        conversation.async_get_chat_log = async_get_chat_log

        def unhook() -> None:
            if conversation.async_get_chat_log is async_get_chat_log:   # else somebody wrapped it later: leave theirs
                conversation.async_get_chat_log = original
        self.unhook = unhook
        return True


async def _async_import(hass, memory, user: str, agent: str, pipeline_id: str) -> None:
    """Once per login and assistant: what the older Assist history add-on (step 139) kept in this login's own user data."""
    if memory.known(user, agent):
        return
    old = []
    try:
        from homeassistant.components.frontend.storage import async_user_store
        saved = (await async_user_store(hass, user)).data.get("jh-assist-history-" + pipeline_id) or {}
        old = [{"role": "user" if m.get("who") == "user" else "assistant", "text": m["text"][:MAX_TEXT], "ts": None}
               for m in saved.get("messages") or [] if isinstance(m, dict) and isinstance(m.get("text"), str) and m["text"].strip()
               and not m.get("error")]
    except Exception:  # noqa: BLE001 - nothing to take over
        old = []
    if not memory.known(user, agent):   # a turn may have been kept meanwhile
        memory.add(user, agent, old)


def _own(hass, connection, msg):
    """(memory, login, assistant) for the connection's own login; memory None when this chat is not remembered here."""
    memory = hass.data.get(DATA)
    user = getattr(connection.user, "id", None)
    if memory is None or memory.unhook is None or not user:
        return None, None, None
    from homeassistant.components.assist_pipeline import async_get_pipeline
    agent = memory.agent_key(async_get_pipeline(hass, msg["pipeline"]).conversation_engine)
    return (memory, user, agent) if agent else (None, None, None)


@websocket_api.websocket_command({vol.Required("type"): "jarvis/assist_history", vol.Required("pipeline"): str})
@websocket_api.async_response
async def ws_assist_history(hass, connection, msg) -> None:
    try:
        memory, user, agent = _own(hass, connection, msg)
    except Exception:  # noqa: BLE001 - PipelineNotFound: the assistant was removed meanwhile
        connection.send_error(msg["id"], "not_found", "No such assistant")
        return
    if memory is None:
        connection.send_result(msg["id"], {"memory": False, "messages": []})
        return
    await _async_import(hass, memory, user, agent, msg["pipeline"])
    connection.send_result(msg["id"], {"memory": True, "messages": memory.messages(user, agent)[-SHOWN:]})


@websocket_api.websocket_command({vol.Required("type"): "jarvis/assist_history_clear", vol.Required("pipeline"): str})
@websocket_api.async_response
async def ws_assist_history_clear(hass, connection, msg) -> None:
    try:
        memory, user, agent = _own(hass, connection, msg)
    except Exception:  # noqa: BLE001
        connection.send_error(msg["id"], "not_found", "No such assistant")
        return
    if memory is not None:
        await memory.async_clear(user, agent)
    connection.send_result(msg["id"], {"cleared": memory is not None})


async def async_setup(hass, entry) -> None:
    websocket_api.async_register_command(hass, ws_assist_history)
    websocket_api.async_register_command(hass, ws_assist_history_clear)
    memory = hass.data.get(DATA)
    if memory is None:   # one per Home Assistant run: a reload of JARVIS must not read an older file over it
        from homeassistant.helpers.storage import Store
        store = Store(hass, 1, STORE_KEY, private=True)
        saved = await store.async_load() or {}
        memory = hass.data.setdefault(DATA, AssistMemory(hass, store, saved.get("chats")))
    if memory.unhook is None and not memory.hook():
        _LOGGER.info("JARVIS: this Home Assistant has no conversation chat log to hook into; Assist chats are not remembered")
        return

    async def user_removed(event) -> None:
        await memory.async_forget_user(event.data.get("user_id"))
    entry.async_on_unload(hass.bus.async_listen("user_removed", user_removed))

    def stop() -> None:
        if memory.unhook:
            memory.unhook()
            memory.unhook = None
    entry.async_on_unload(stop)


async def async_remove(hass) -> None:
    """JARVIS removed: the remembered chats go too."""
    memory = hass.data.pop(DATA, None)
    if memory is not None:
        await memory.store.async_remove()   # also cancels a save that waits
        return
    from homeassistant.helpers.storage import Store
    await Store(hass, 1, STORE_KEY, private=True).async_remove()
