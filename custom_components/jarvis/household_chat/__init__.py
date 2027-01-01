"""Household Chat: WhatsApp-style messages between the people of this Home Assistant. Part of Clean Jarvis.

It runs inside the JARVIS integration while the Chat switch in JARVIS Settings > Optional pages is on (off by default):
optional_pages.py starts it with async_start and stops it with async_stop. Its data lives in <config>/jarvis/household_chat.

A Chat page in the sidebar for every login: one-to-one chats with every other person and one group chat for the whole
household. People are the Home Assistant users linked to a person (all active users when nobody is linked yet), so new
and removed people follow by themselves.

Privacy: only the people in a conversation can read it. There is no command, admin or otherwise, that reads somebody
else's chat. Live updates go only to the members' own open pages through an internal signal, not the event bus that
admins can watch. Messages stay until someone deletes them. Message text is never logged.

Phone: a new message and a nudge go to the receiver's Home Assistant app(s), unless they muted that chat. A message is
not pushed to someone who is looking at that chat right now.

JARVIS: when the JARVIS integration is installed, everyone also has a private chat with JARVIS (he answers through
his conversation agent, as the person who wrote, so his per-person memory and permissions apply), and in the house
group he answers when a message names him ("Jarvis, ..." or "@jarvis") or asks everyone a question. A group answer is
read by every member, so there he never answers as the sender: he answers as a hidden non-admin "house group" login,
with only what any household member may see (no admin tools, nobody's private memory).

JARVIS user (step 187): with a "JARVIS user" set in JARVIS's settings, JARVIS shows under that login's person name and picture,
and each person's AI chat is one thread with their direct chat with that login (a human may write as Jarvis on it; the AI never
answers those messages, and a quoted reply to one goes to that human). The JARVIS login itself has no AI chat.

Like WhatsApp: reply with a quote, one reaction per person, edit your own text within 15 minutes, delete for everyone
or for me, grey ticks when the message reached a phone or an open Chat page, blue when read. The phone notification
of a chat stacks its unread messages and goes away once the chat is read anywhere.

Online: a person is online while their phone is in use (the Home Assistant app's "Interactive" sensor is on) or a Chat
page of theirs is open; otherwise the chat shows when they were last seen. Everyone can hide their own online status.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from datetime import timedelta
import re
import time
import uuid
from http import HTTPStatus
from pathlib import Path
from urllib.parse import quote

import voluptuous as vol
from aiohttp import web

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import slugify

from .const import DATA, GROUP, MAX_FILE, MAX_NAME, MAX_PHOTO, MAX_TEXT, MAX_VIDEO, MAX_VOICE, PAGE, PANEL_PATH, REGISTERED, SIGNAL

PANEL_OWNED = "jarvis_household_chat_panel"   # set while JARVIS's own Chat page is registered
from .store import REACTIONS, ChatStore, sniff, sniff_attach

_LOGGER = logging.getLogger(__name__)

DIRECT_RE = re.compile(r"^d:([0-9a-f]{32})\|([0-9a-f]{32})$")
JARVIS = "jarvis"                                   # JARVIS's id as a chat member (not a Home Assistant login)
JARVIS_CONV_RE = re.compile(r"^j:([0-9a-f]{32})$")  # one private chat with JARVIS per person
# jh-chat-pics: words that make a text message a question about the picture sent just before it (a quoted picture needs none)
PICTURE_WORDS = re.compile(r"\b(?:pictures?|photos?|images?|pics?|screen\s?shots?|"
                           r"captures?|models?|brands?|colou?rs?|mod[eè]les?|marques?|couleurs?|this|that|these|those|it|he|she|him|her|here|there|"
                           r"[cç]a|cela|c'est|ce|cet|cette|ces|il|elle|lui|ici)\b", re.I)
# ... unless it asks to do something: that stays an ordinary request (he cannot act from a picture)
PICTURE_NOT = re.compile(r"\b(?:turn|switch|set|put|open|close|lock|unlock|start|stop|play|pause|dim|remind|add|"
                         r"allumer?|[eé]tein[st]?|[eé]teindre|ouvre|ouvrir|ferme[rz]?|mets|mettre|lance[rz]?|arr[eê]te[rz]?)\b", re.I)
PICTURE_WINDOW = 600   # seconds: a follow-up this soon after the sender's picture is still about it (step 514, was 300)
RECENT_TURNS = 10      # step 514: messages of the chat JARVIS is given with a follow-up
RECENT_CHARS = 2000
AI_TIMEOUT = 90         # step 573: seconds an AI contact's agent has to answer
CODER_TIMEOUT = 1200    # step 716: the same for an agent with the Coder tool set
_ANSWERING = contextvars.ContextVar("jarvis_chat_answering", default=None)   # step 716: the AI contact that is answering
AI_ERROR = {"en": "I could not answer just now. Try again in a moment.",
            "nl": "Ik kon nu niet antwoorden. Probeer het zo nog eens.",
            "fr": "Je n'ai pas pu repondre a l'instant. Reessaie dans un moment."}
DRAW_RETRY_PAUSE = 8   # step 527: seconds before the second try at a drawing
# step 527: a short or pointing message ("why that?", "and the model?", "pourquoi ?") is about the LAST lines of the chat
FOLLOWUP = re.compile(r"\b(?:why|how come|what about|and|so|then|again|that|this|it|those|them|pourquoi|et|alors|encore|[cç]a|cela)\b", re.I)
JARVIS_NAMED = re.compile(r"(?:^|[^\w@])@?jarvis\b", re.I)
# a question to the whole group: JARVIS answers it too (owner's choice, 2026-11-09: "named + questions to all")
GROUP_QUESTION = re.compile(r"\b(?:every(?:one|body)|any(?:one|body)|all of you|you all|guys|people|iedereen|iemand|jullie|allemaal)\b"
                            r"|^\s*(?:who|wie)\b", re.I)
MEDIA_RE = re.compile(r"^[0-9a-f]{32}$")
GROUP_LOGIN = "JARVIS house group"   # hidden non-admin login JARVIS answers the group as (see ChatHub.group_identity)
POST_TEXT = 1000        # step 510: longest text of jarvis.chat_post
POST_MAX = 10           # step 510: at most this many service posts per chat ...
POST_WINDOW = 600       # ... in this many seconds
API_FRESH = 5 * 60      # step 554: a member with no phone is online while its API sign-in was used this recently ...
API_REACHABLE = 30 * 60     # ... connected but quiet (idle) up to here, offline after
READ_MAX = 50           # step 554: most messages per chat jarvis.chat_read returns
SEARCH_MAX = 40         # step 561: hits shown for a search in one chat
FORWARD_MAX = 10        # step 561: chats one message can be forwarded to at once
NUDGE_GAP = 10        # seconds between two nudges from one person in one chat
PHONE_FRESH = 10 * 60   # "online" needs the phone in use AND a report this recent
PHONE_REACHABLE = 30 * 60   # an idle phone reports about every 15 min; silent longer = offline (flight mode, no signal)
RESTORED_GRACE = 30         # phone values older than our start + this were put back by Home Assistant, not reported
NUDGE_VIBRATION = "0, 500, 150, 500, 150, 800"


# ---- the house group and private data (2026-11-15)
# Everyone in the group reads JARVIS's answer, so there he answers as the non-admin house group login and may not tell where
# someone is or anything about their phone. Saying "I cannot determine her location" sounded like a failure; he now says why
# and where to ask. The sender's form of address and language only choose the words; the answer never uses the sender's rights.
PRIVATE_WORDS = re.compile(
    # review round 14: no common device or colour words ("position" of a blind, "sleep" mode, "charge" the car, "red" lights, the
    # house "alarm", the "network"): those are ordinary orders; the AI's own privacy filter still hides another person's data
    r"\b(?:where(?:abouts)?|location|located|phone|mobile|battery|charged|charging|steps|heart ?rate|"
    r"waar|locatie|telefoon|mobiel|batterij|opgeladen|accu|stappen|wo|standort|handy|akku|aufgeladen|schritte|"
    r"où|téléphone|portable|batterie|chargé|chargée|dónde|teléfono|móvil|batería|cargado|cargada|"
    # review round 13: the phone's Wi-Fi and its wake-up alarm say where someone is or what they do, too
    r"wi-?fi|wlan|ssid|ipad|next alarm|alarm clock|wake-up alarm|wekker|wecker|réveil|despertador|bateria|batteria)(?!\w)"
    r"|อยู่ที่ไหน|ที่ไหน|โทรศัพท์|มือถือ|แบต", re.I)
# step 249 (2026-11-22): bank, money and health questions are private too, also about oneself ("what is my balance?"): the
# whole group would read the answer
MONEY_HEALTH_WORDS = re.compile(
    r"\b(?:bank(?:ing)?|balance|account|spend|spending|spent|salary|income|budget|savings|transactions?|payments?|"
    r"saldo|rekening|uitgaven|salaris|inkomen|spaargeld|compte|solde|d\u00e9penses|salaire|argent|konto|kontostand|ausgaben|gehalt|"
    r"cuenta|gastos|sueldo|health|heart|blood|weight|gewicht|sant\u00e9|poids|gesundheit|salud|peso)(?!\w)"
    r"|\u0e18\u0e19\u0e32\u0e04\u0e32\u0e23|\u0e22\u0e2d\u0e14\u0e40\u0e07\u0e34\u0e19", re.I)
FIRST_PERSON = re.compile(r"\b(?:i|me|my|mine|ik|mij|mijn|ich|mich|mein|meine|meinen|je|moi|mon|ma|mes|yo|mi|mis)\b", re.I)
PRONOUNS = re.compile(r"\b(?:he|she|his|her|him|they|their|hij|zij|ze|zijn|haar|hem|sie|ihr|ihre|sein|seine|il|elle|son|sa|ses|él|ella|su|sus)\b", re.I)
PRIVATE_REPLY = {
    "en": "I only share where someone is, or their phone details, in a private chat with me{a}.",
    "de": "Wo jemand ist oder Details zu seinem Telefon sage ich nur im privaten Chat mit mir{a}.",
    "nl": "Waar iemand is, of gegevens van zijn of haar telefoon, deel ik alleen in een privéchat met mij{a}.",
    "fr": "Je ne dis où se trouve quelqu'un, ou les détails de son téléphone, que dans une conversation privée avec moi{a}.",
    "es": "Solo digo dónde está alguien, o los detalles de su teléfono, en un chat privado conmigo{a}.",
    "th": "ฉันบอกได้ว่าใครอยู่ที่ไหน หรือข้อมูลโทรศัพท์ของเขา เฉพาะในแชทส่วนตัวกับฉันเท่านั้น{a}",
}
SENT_PRIVATELY = {   # step 249: the group only learns that the answer went to the asker's private chat with JARVIS
    "en": "I've answered you in our private chat{a}.",
    "de": "Ich habe dir im privaten Chat geantwortet{a}.",
    "nl": "Ik heb je in onze priv\u00e9chat geantwoord{a}.",
    "fr": "Je vous ai r\u00e9pondu dans notre conversation priv\u00e9e{a}.",
    "es": "Te he respondido en nuestro chat privado{a}.",
    "th": "\u0e09\u0e31\u0e19\u0e15\u0e2d\u0e1a\u0e04\u0e38\u0e13\u0e43\u0e19\u0e41\u0e0a\u0e17\u0e2a\u0e48\u0e27\u0e19\u0e15\u0e31\u0e27\u0e41\u0e25\u0e49\u0e27{a}",
}
ADDRESS_WORD = {"de": {"sir": "Herr", "madam": "gnädige Frau"}, "nl": {"sir": "meneer", "madam": "mevrouw"},
                "fr": {"sir": "monsieur", "madam": "madame"}, "es": {"sir": "señor", "madam": "señora"}}


def asks_private(text: str, others: list) -> bool:
    """A question in the group about another person's whereabouts or phone (battery, steps, sleep ...): a private-data word
    together with the name of another member of the household, or a he/she word."""
    if not text:
        return False
    money = bool(MONEY_HEALTH_WORDS.search(text))
    if not money and not PRIVATE_WORDS.search(text):
        return False
    low = text.lower()
    if any(n and re.search(r"(?:^|\W)%s(?:\W|$)" % re.escape(n.lower()), low) for n in others):
        return True
    if money and FIRST_PERSON.search(text):   # step 249: one's own bank or health data is private in the group too
        return True
    return bool(PRONOUNS.search(text))


def reply_language(text: str) -> str:
    if re.search(r"[\u0e00-\u0e7f]", text or ""):
        return "th"
    try:
        from ..local_engine import jh_text_language   # JARVIS's own detector (step 127)
        lang = jh_text_language(text)
    except Exception:  # noqa: BLE001 - the chat on its own: English
        lang = "en"
    return lang if lang in PRIVATE_REPLY else "en"


def private_reply(lang: str, address: str) -> str:
    """The refusal in the sender's language with their form of address ("sir", "madam", a first name, or none)."""
    lang = lang if lang in PRIVATE_REPLY else "en"
    if lang == "th":   # Thai: only a polite ending, no "sir" (as JARVIS's prompt rule)
        return PRIVATE_REPLY["th"].format(a=" ค่ะ" if address == "madam" else " ครับ")
    word = ADDRESS_WORD.get(lang, {}).get(address, address) if address else ""
    return PRIVATE_REPLY[lang].format(a=", " + word if word else "")


def sent_privately(lang: str, address: str) -> str:
    """Step 249: the group's line when the answer went to the asker's private chat, in their language and form of address."""
    lang = lang if lang in SENT_PRIVATELY else "en"
    if lang == "th":
        return SENT_PRIVATELY["th"].format(a=" \u0e04\u0e48\u0e30" if address == "madam" else " \u0e04\u0e23\u0e31\u0e1a")
    word = ADDRESS_WORD.get(lang, {}).get(address, address) if address else ""
    return SENT_PRIVATELY[lang].format(a=", " + word if word else "")


def sender_address(hass, user: str) -> str:
    """How the sender is addressed (JARVIS's per-person setting, step 114); "sir" when that cannot be read."""
    try:
        from ..presence import jh_address_for
        from .. import jarvis_config
        return jh_address_for(hass, user, str(jarvis_config.get("honorific", "sir") or "sir"))
    except Exception:  # noqa: BLE001
        return "sir"


class ChatError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code



# jh-phone-exact (step 159) BEGIN - review round 17 #3: the same block, byte for byte, is in household_chat/__init__.py
# Home Assistant's mobile_app keys its notify targets by the app's device name: two apps with the same name (two phones of one
# model, two iPhones called "iPhone", one name used by several logins) share ONE notify.mobile_app_<name>, and that service
# reaches whichever app registered last. A phone is therefore chosen by its own registration (config entry and webhook), never
# by a name: the service counts for an app only when Home Assistant's own target map says it reaches exactly that app's
# webhook, or, when that map cannot be read, when no app of ANOTHER login shares the name. Anything else is ambiguous: no push
# to it, and a warning once per name (fail closed).
_JH_PHONE_WARNED: set = set()


def _jh_phone_slug(name) -> str:
    """The notify service Home Assistant gives an app's device name: slugify("mobile_app_" + name)."""
    try:
        from homeassistant.util import slugify
        out = slugify("mobile_app_" + str(name))
        if isinstance(out, str) and out:
            return out
    except Exception:  # noqa: BLE001
        pass
    return re.sub(r"[^a-z0-9]+", "_", ("mobile_app_" + str(name)).casefold()).strip("_")


def _jh_phone_targets(hass) -> dict:
    """Home Assistant's own map of mobile_app notify services to the webhook each one reaches; {} when it cannot be read."""
    out = {}
    try:
        for svc in list(((hass.data.get("notify_services") or {}).get("mobile_app")) or []):
            targets = getattr(svc, "registered_targets", None)
            if isinstance(targets, dict):
                out.update({str(k): v for k, v in targets.items()})
    except Exception:  # noqa: BLE001
        return {}
    return out


def jh_phone_service(hass, entry, entries=None, targets=None):
    """The notify service (mobile_app_<name>) that reaches exactly this mobile_app config entry's phone, or None when no service
    does or when it is ambiguous (fail closed). entries: every mobile_app entry (read when not given); targets: as
    _jh_phone_targets (read when not given)."""
    data = getattr(entry, "data", None) or {}
    name = data.get("device_name")
    if not name:
        return None
    service = _jh_phone_slug(name)
    try:
        if not hass.services.has_service("notify", service):
            return None
    except Exception:  # noqa: BLE001
        return None
    targets = _jh_phone_targets(hass) if targets is None else targets
    if service in targets:   # Home Assistant says which app this service reaches: it must be this one
        hook = data.get("webhook_id")
        return service if hook and targets.get(service) == hook else None
    try:
        entries = list(hass.config_entries.async_entries("mobile_app")) if entries is None else entries
    except Exception:  # noqa: BLE001
        return None
    same = [e for e in entries if (getattr(e, "data", None) or {}).get("device_name")
            and _jh_phone_slug((getattr(e, "data", None) or {}).get("device_name")) == service]
    owners = {(getattr(e, "data", None) or {}).get("user_id") for e in same}
    if entry in same and owners == {data.get("user_id")} and data.get("user_id"):
        return service   # no other login's app has this name (one login's own second registration is still that login's)
    if service not in _JH_PHONE_WARNED:
        _JH_PHONE_WARNED.add(service)
        _LOGGER.warning("JARVIS: %d phones share the name %r in the Home Assistant app, so notify.%s cannot be told apart; "
                        "nothing private is pushed to it. Rename one of them in the app (Settings > Companion app).",
                        len(same), str(name), service)
    return None
# jh-phone-exact (step 159) END

class ChatHub:
    def __init__(self, hass: HomeAssistant, store: ChatStore):
        self.hass = hass
        self.store = store
        self.pages: dict[tuple, str] = {}                 # (connection, subscription) of an open Chat page -> user
        self.views: dict[int, tuple] = {}   # connection -> (user, chat on screen or None, page in use: visible and touched lately)
        self.last_nudge: dict[tuple, float] = {}
        self.announced: dict[str, tuple] = {}   # user -> last online status sent to the pages
        self.started = time.time()               # phone values from before this are restored ones, not real reports
        self.jarvis_locks: dict[str, asyncio.Lock] = {}
        self.jarvis_threads: dict[tuple, str | None] = {}
        self.was_reachable: dict[str, bool] = {}   # user -> phone reachable at the last recheck
        self.group_lock = asyncio.Lock()
        self.posted: dict[str, list] = {}         # chat -> monotonic times of JARVIS's service posts (step 510 rate limit)
        self.picture = ""                         # JARVIS's picture in the chat list (set by async_start)
        self.unsubs: list = []
        self.ai_cache: dict[str, str] | None = None   # step 573: user -> conversation agent of the AI contacts (loaded once)
        self.ai_threads: dict[tuple, str | None] = {}   # step 573: (chat, AI contact[, group membership]) -> the agent's conversation id
        self.chunks: dict[str, dict] = {}         # step 563: id -> state of a chunked upload still arriving

    # ---- jh-chatpost-510 (step 510): JARVIS posts in the chat from automations (service jarvis.chat_post)
    async def post(self, text: str, title: str = "", target: str = "admins", persons=None) -> int:
        """JARVIS writes text in the chat. target "admins" (default): each administrator's private chat with JARVIS (only they can
        read it); "persons": the private chat of the listed person entities; "house": the house group (everyone in it reads it).
        Never posts into a chat the receiver is not a member of; at most POST_MAX messages per chat per POST_WINDOW seconds, text
        cut at POST_TEXT. Returns how many chats got it."""
        text = (text or "").strip()
        title = (title or "").strip()[:80]
        body = ((title + "\n") if title else "") + text[:POST_TEXT]
        if not text:
            return 0
        convs: list[tuple[str, set[str]]] = []
        people = {p["id"] for p in await self.people()}
        if target == "house":
            members = set(people)
            if members:
                convs.append((GROUP, members))
        else:
            ids: set[str] = set()
            if target == "persons":
                for eid in persons or []:
                    st = self.hass.states.get(eid)
                    uid = st.attributes.get("user_id") if st is not None and eid.startswith("person.") else None
                    if uid:
                        ids.add(uid)
            else:
                for uid in people:
                    u = await self.hass.auth.async_get_user(uid)
                    if u is not None and u.is_admin and u.is_active:
                        ids.add(uid)
            jl = self.jarvis_login()
            for uid in sorted(ids & people):
                if uid != jl:   # the JARVIS login has no AI chat
                    convs.append(("j:" + uid, {uid}))
        done = 0
        now = time.monotonic()
        for conv, members in convs:
            sent = [t for t in self.posted.get(conv, []) if now - t < POST_WINDOW]
            if len(sent) >= POST_MAX:
                _LOGGER.warning("Household Chat: chat_post rate limit reached for one chat; message dropped")
                self.posted[conv] = sent
                continue
            self.posted[conv] = sent + [now]
            reply = await self._db(self.store.add, conv, JARVIS, "text", body, None, None, None)
            self.emit(members, {"type": "message", "conv": conv, "message": reply})
            for other in members:
                if self.connected(other):
                    await self._mark(conv, members, other, delivered=reply["id"])
            await self.push(conv, JARVIS, reply, members)
            done += 1
        return done

    # ---- jh-coder-716 (step 716): the Coder tool set (coder_api.py) asks for approval and tells the outcome in a person's own chat
    def answering(self) -> str | None:
        """The AI contact whose agent is answering in this very request, or None."""
        return _ANSWERING.get()

    async def say(self, user: str, text: str, contact: str | None = None, kind: str = "text", ref: str | None = None,
                  reply_to: int | None = None) -> dict | None:
        """One message to one person: from the assistant's login (contact) in their one-to-one chat, else from JARVIS in their private
        chat with him. Returns {conv, id, contact}, or None when this person has neither."""
        if user not in {p["id"] for p in await self.people()}:
            return None
        if contact and contact != user and contact in await self.ai_contacts():
            conv, sender, members = self.direct(user, contact), contact, {user, contact}
        elif user != self.jarvis_login() and self.jarvis_agent():
            conv, sender, members, contact = "j:" + user, JARVIS, {user}, None
        else:
            return None
        if reply_to:
            row = await self._db(self.store.message, reply_to)
            reply_to = reply_to if row and row["conv"] == conv else None
        msg = await self._db(self.store.add, conv, sender, kind, text[:MAX_TEXT], None, None, reply_to, None, False, ref)
        self.emit(members, {"type": "message", "conv": conv, "message": msg})
        if self.connected(user):
            await self._mark(conv, members, user, delivered=msg["id"])
        await self.push(conv, sender, msg, {user})
        return {"conv": conv, "id": msg["id"], "contact": contact}

    def proposal_changed(self, conv: str, user: str, ref: str) -> None:
        """This person's open Chat page reads the proposal again (its state changed)."""
        self.emit({user}, {"type": "proposal", "conv": conv, "id": ref})

    def jarvis_agent(self) -> str | None:
        """The conversation entity of the JARVIS integration, when it is installed and enabled."""
        for ent in er.async_get(self.hass).entities.values():
            if ent.domain == "conversation" and ent.platform == "jarvis" and not ent.disabled:
                return ent.entity_id
        return None

    # ---- jh-identity-187 (step 187): JARVIS is a virtual user. With a "JARVIS user" set in JARVIS's settings, the AI's private
    # chat with each person shows under that login's name and picture, merged with that person's direct chat with the JARVIS
    # login (stored ids stay as they are: j:<person> holds the AI's turns, d:<person>|<jarvis login> what a human typed on the
    # JARVIS login). The JARVIS login itself has no AI chat and never sees anyone's AI chat; the AI never answers what the JARVIS
    # login writes (a human writing as Jarvis), nor its own messages; a quoted reply to such a message goes to the human.
    def jarvis_login(self) -> str | None:
        try:
            from ..jarvis_identity import configured_user
            return configured_user(self.hass) or None
        except Exception:  # noqa: BLE001 - the chat on its own: no JARVIS user
            return None

    def _ai_answers(self, user: str) -> bool:
        """Step 208: the household Chat never answers what the JARVIS login writes (the panel's own chat does)."""
        try:
            from ..jarvis_identity import ai_answers, CHANNEL_HOUSEHOLD
            return ai_answers(self.hass, user, CHANNEL_HOUSEHOLD)
        except Exception:  # noqa: BLE001 - the chat on its own: no JARVIS user
            return user != self.jarvis_login()

    def merged(self, user: str) -> str | None:
        """The direct chat of user with the JARVIS login that their AI chat shows merged, or None."""
        j = self.jarvis_login()
        if not j or not user or user == j or not self.jarvis_agent():
            return None
        return self.direct(user, j)

    def view_conv(self, conv: str, user: str) -> str:
        """The conversation id this user's page knows a stored conversation by (its own AI chat for the merged direct chat)."""
        return "j:" + user if conv and self.merged(user) == conv else conv

    def jarvis_card(self) -> dict:
        """How the AI shows in the chat: the JARVIS user's person (name, picture), else JARVIS with the chat's own picture."""
        out = {"id": JARVIS, "name": "JARVIS", "picture": self.picture, "online": True}
        try:
            from ..jarvis_identity import identity
            ident = identity(self.hass)
        except Exception:  # noqa: BLE001
            ident = {}
        if ident:
            out.update(name=ident.get("name") or "JARVIS", picture=ident.get("picture") or self.picture, user=ident.get("user_id"))
        return out

    def _as_view(self, payload: dict, user: str) -> dict:
        out = dict(payload)
        out["conv"] = "j:" + user
        if isinstance(out.get("message"), dict):
            out["message"] = dict(out["message"], conv="j:" + user)
        if out.get("user") and out.get("user") == self.jarvis_login():
            out["user"] = JARVIS
        return out

    async def members(self, conv: str) -> set[str]:
        if conv == GROUP:
            return {p["id"] for p in await self.people()}
        m = JARVIS_CONV_RE.match(conv)
        if m:
            return {m.group(1)}
        return set(conv[2:].split("|"))

    async def _db(self, fn, *args):
        return await self.hass.async_add_executor_job(fn, *args)

    # ---- online status
    def phones_of(self, user: str) -> list[tuple[str, float]]:
        """Per Home Assistant app of this user: its 'Interactive' (phone in use) sensor and when the phone last reported
        anything at all. A phone in flight mode keeps its last states, so only a recent report counts."""
        ents, devs = er.async_get(self.hass), dr.async_get(self.hass)
        out = []
        for entry in self.hass.config_entries.async_entries("mobile_app"):
            if entry.data.get("user_id") != user:
                continue
            for device in dr.async_entries_for_config_entry(devs, entry.entry_id):
                interactive, contact = None, 0.0
                real_after = self.started + RESTORED_GRACE
                for ent in er.async_entries_for_device(ents, device.id):
                    if ent.disabled:
                        continue
                    st = self.hass.states.get(ent.entity_id)
                    if st is not None and st.state not in ("unavailable", "unknown"):
                        seen = getattr(st, "last_reported", st.last_updated).timestamp()
                        if seen > real_after:          # a value Home Assistant put back at start is no report
                            contact = max(contact, seen)
                    if ent.domain == "binary_sensor" and (ent.unique_id or "").endswith("interactive"):
                        interactive = ent.entity_id
                if interactive:
                    out.append((interactive, contact))
        return out

    def owner_of_sensor(self, entity_id: str) -> str | None:
        ent = er.async_get(self.hass).async_get(entity_id)
        if not ent or not (ent.unique_id or "").endswith("interactive") or not ent.config_entry_id:
            return None
        entry = self.hass.config_entries.async_get_entry(ent.config_entry_id)
        return entry.data.get("user_id") if entry and entry.domain == "mobile_app" else None

    async def presence(self, user: str, info: dict | None = None) -> dict:
        info = info if info is not None else (await self._db(self.store.people_info)).get(user, {})
        if info.get("hide_online"):
            return {"hidden": True, "online": False, "idle": False, "last_seen": None}
        online = self.online(user)
        idle = False
        last = max(info.get("last_seen") or 0, info.get("phone_seen") or 0) or None
        now = time.time()
        newest = 0.0
        phones = self.phones_of(user)
        agent = (await self.ai_contacts()).get(user) if not phones and not online else None
        if agent:
            # step 691: an AI contact (step 573) is online while its conversation agent can answer; no sign-in tells that
            st = self.hass.states.get(agent)
            ready = st is not None and st.state != "unavailable"
            return {"hidden": False, "online": ready, "idle": False, "last_seen": None}
        if not phones and not online and user != self.jarvis_login():
            # step 554: a member with no phone (an assistant account that talks through an API sign-in): its status
            # follows the last use of that sign-in, so the dot shows whether it is really connected
            used = await self.api_seen(user)
            if used and now - used < API_FRESH:
                online = True
            elif used and now - used < API_REACHABLE:
                idle, last = True, max(last or 0, used)
            elif used:
                last = max(last or 0, used)
        for entity_id, contact in phones:
            st = self.hass.states.get(entity_id)
            if st is None or not contact:                   # no real report since the start: not online
                continue
            newest = max(newest, contact)
            if st.state == "on" and now - contact < PHONE_FRESH:
                online = True
            elif now - contact < PHONE_REACHABLE:
                idle = True                                 # connected, not in use: last active when the screen went off
                if st.state == "off" and st.last_changed.timestamp() > self.started + RESTORED_GRACE:
                    last = max(last or 0, st.last_changed.timestamp())
            else:
                last = max(last or 0, contact)              # gone quiet: last seen at its last report
        if newest and newest - (info.get("phone_seen") or 0) > 60:
            await self._db(self.store.set_phone_seen, user, newest)
        if online:
            return {"hidden": False, "online": True, "idle": False, "last_seen": None}
        return {"hidden": False, "online": False, "idle": idle, "last_seen": last}

    async def api_seen(self, user: str) -> float:
        """Step 554: when this login's long-lived (API) sign-ins were last used; 0 when it has none or never used one."""
        try:
            account = await self.hass.auth.async_get_user(user)
            times = [t.last_used_at.timestamp() for t in (account.refresh_tokens if account else {}).values()
                     if getattr(t, "token_type", "") == "long_lived_access_token" and t.last_used_at]
            return max(times) if times else 0.0
        except Exception:  # noqa: BLE001 - no status is better than no chat
            return 0.0

    async def chat_of(self, user: str, to: str) -> str:
        """Step 554: the chat a service call means: "house" (the group), or a person by name or person entity."""
        to = (to or "").strip()
        if to.casefold() in ("house", "home", "group", GROUP):
            return GROUP
        people = await self.people()
        st = self.hass.states.get(to) if to.startswith("person.") else None
        other = st.attributes.get("user_id") if st is not None else None
        if not other:
            named = [p["id"] for p in people if p["name"].casefold() == to.casefold()]
            other = named[0] if len(named) == 1 else None
        if not other or other == user or other not in {p["id"] for p in people}:
            raise ChatError("unknown_chat", "Unknown person; use a person's name, a person entity or 'house'")
        return self.direct(user, other)

    async def service_send(self, user: str, to: str, text: str) -> dict:
        """Step 554 (jarvis.chat_send): the calling login writes in one of its own chats, exactly as from the Chat page."""
        msg = await self.send(user, await self.chat_of(user, to), text, None)
        return {"id": msg["id"]}

    async def service_read(self, user: str, to: str = "", limit: int = 20, mark_read: bool = True) -> dict:
        """Step 554 (jarvis.chat_read): the calling login's own chats (one, or all of them): the newest messages, which of
        them are unread, and (mark_read) marks them read as opening the chat does. Never a chat it is not a member of."""
        people = await self.people()
        names = {p["id"]: p["name"] for p in people}
        if user not in names:
            raise ChatError("not_a_member", "This login is not linked to a person, so it has no chats")
        card = self.jarvis_card() if self.jarvis_agent() else None
        names[JARVIS] = (card or {}).get("name") or "JARVIS"
        if to:
            convs = [await self.chat_of(user, to)]
        else:
            convs = [GROUP] + [self.direct(user, p["id"]) for p in people if p["id"] != user]
        limit = max(1, min(int(limit or 20), READ_MAX))
        out = []
        for conv in convs:
            rows = (await self.history(user, conv, None))["messages"][-limit:]
            fresh = {m["id"] for m in (await self._db(self.store.unread_lines, conv, user, READ_MAX))["lines"]}
            if not rows and not to:
                continue
            other = None if conv == GROUP else next(u for u in conv[2:].split("|") if u != user)
            out.append({"chat": "house" if conv == GROUP else names.get(other, "?"),
                        "unread": sum(1 for m in rows if m["id"] in fresh),
                        "messages": [{"id": m["id"], "from": "me" if m["sender"] == user else names.get(m["sender"], "?"),
                                      "time": m["ts"], "text": "" if m["deleted"] else (m["text"] or ""),
                                      "photo": bool(m["photo"]) and not m["deleted"], "unread": m["id"] in fresh}
                                     for m in rows if m["kind"] == "text"]})
            if mark_read and rows:
                await self.read(user, conv, rows[-1]["id"])
        return {"chats": out}

    async def announce(self, user: str, only_changes: bool = False) -> None:
        """Tells every open Chat page that this person's online status may have changed."""
        people = {p["id"] for p in await self.people()}
        if user not in people:
            return
        now = await self.presence(user)
        key = (now["online"], now["idle"], now["hidden"])
        before = self.announced.get(user)
        if only_changes and before == key:
            return
        self.announced[user] = key
        self.emit(people, {"type": "presence", "user": user, **now})
        if before is not None and not (before[0] or before[1]) and (self.reachable(user) or now["online"]):
            await self.deliver_all(user)

    def reachable(self, user: str) -> bool:
        """True when one of this person's phones really reported recently (so a push reaches it now)."""
        now = time.time()
        return any(contact and now - contact < PHONE_REACHABLE for _, contact in self.phones_of(user))

    async def deliver_all(self, user: str) -> None:
        """The phone is back: everything sent to this person in the meantime has now arrived (two grey ticks)."""
        people = await self.people()
        await self._db(self.store.join, GROUP, user)   # a newcomer starts at the newest group message, not the past
        convs = [GROUP] + [self.direct(user, p["id"]) for p in people if p["id"] != user]
        overview = await self._db(self.store.overview, user, convs)
        for conv, item in overview.items():
            last = item.get("last")
            if last and last["id"] > item.get("delivered", 0):
                await self._mark(conv, await self.members(conv), user, delivered=last["id"])

    async def recheck(self, _now=None) -> None:
        """A phone that goes quiet or comes back sends no change of its own, so the status is looked at every minute
        (also with no Chat page open: a phone that comes back gets its delivered ticks). Reachability is followed on
        its own as well: someone who hides their online status has the same status key all the time, but their phone
        coming back must still give the delivered ticks."""
        _jh_people = await self.people()
        if _jh_people:   # review round 8: a member who left loses their group mark (see access)
            await self._db(self.store.prune, GROUP, {p["id"] for p in _jh_people} | {JARVIS})
        for p in _jh_people:
            await self.announce(p["id"], only_changes=True)
            now = self.reachable(p["id"])
            if self.was_reachable.get(p["id"]) is False and now:
                await self.deliver_all(p["id"])   # does nothing when announce already delivered everything
            self.was_reachable[p["id"]] = now
        try:
            await self.ai_autolink()   # step 573: logins named like a conversation agent follow the agents HA has now
        except Exception as exc:  # noqa: BLE001 - never breaks the recheck
            _LOGGER.warning("Household Chat: AI auto-link failed: %s", type(exc).__name__)

    async def page_change(self, user: str, opened: bool) -> None:
        if not opened and not self.online(user):   # the page closed or is no longer in use: last seen now
            await self._db(self.store.set_last_seen, user, time.time())
        await self.announce(user)

    async def set_hide_online(self, user: str, hide: bool) -> None:
        await self._db(self.store.set_hide_online, user, hide)
        await self.announce(user)

    # ---- people and access
    async def people(self) -> list[dict]:
        persons = {}
        for st in self.hass.states.async_all("person"):
            uid = st.attributes.get("user_id")
            if uid:
                persons[uid] = st
        users = [u for u in await self.hass.auth.async_get_users() if u.is_active and not u.system_generated]
        if persons:
            users = [u for u in users if u.id in persons]
        out = []
        for u in users:
            st = persons.get(u.id)
            out.append({"id": u.id, "name": (st.name if st else "") or u.name or "?",
                        "picture": st.attributes.get("entity_picture") if st else None})
        out.sort(key=lambda p: p["name"].casefold())
        return out

    @staticmethod
    def direct(a: str, b: str) -> str:
        return "d:" + "|".join(sorted((a, b)))

    async def access(self, user: str, conv: str, send: bool = False) -> set[str]:
        """The members of conv when user may read it (send=True: and write to it). Raises ChatError otherwise."""
        if conv == GROUP:
            ids = {p["id"] for p in await self.people()}
            if ids:   # review round 8: whoever left the group starts again at the newest message when added back
                await self._db(self.store.prune, GROUP, ids | {JARVIS})
            if user in ids:
                return ids
            raise ChatError("not_allowed", "Not a member of this chat")
        j = JARVIS_CONV_RE.match(conv or "")
        if j:
            if j.group(1) != user or user == self.jarvis_login():   # jh-identity-187: the JARVIS login has no AI chat
                raise ChatError("not_allowed", "Not a member of this chat")
            if send and not self.jarvis_agent():
                raise ChatError("not_allowed", "JARVIS is not installed")
            return {user}
        m = DIRECT_RE.match(conv or "")
        if not m or m.group(1) >= m.group(2) or user not in (m.group(1), m.group(2)):
            raise ChatError("not_allowed", "Not a member of this chat")
        members = {m.group(1), m.group(2)}
        if send and not members <= {p["id"] for p in await self.people()}:
            raise ChatError("not_allowed", "This person has left")
        return members

    def emit(self, members: set[str], payload: dict) -> None:
        conv = payload.get("conv") if isinstance(payload, dict) else None
        j = self.jarvis_login() if conv and DIRECT_RE.match(conv) else None
        if j and j in members:   # jh-identity-187: the person sees their chat with the JARVIS login inside their AI chat
            a, b = conv[2:].split("|")
            other = b if a == j else a
            if other in members and self.merged(other) == conv:
                if set(members) - {other}:
                    async_dispatcher_send(self.hass, SIGNAL, set(members) - {other}, payload)
                async_dispatcher_send(self.hass, SIGNAL, {other}, self._as_view(payload, other))
                return
        async_dispatcher_send(self.hass, SIGNAL, set(members), payload)

    def online(self, user: str) -> bool:
        """A Chat page counts only while it is in front of the person (visible and touched in the last minutes), like WhatsApp:
        a page left open on an unattended screen or in a background tab does not make someone online."""
        return any(v[0] == user and v[2] for v in self.views.values())

    def connected(self, user: str) -> bool:
        return user in self.pages.values()

    def watching(self, user: str, conv: str) -> bool:
        return (user, conv, True) in self.views.values()

    async def _mark(self, conv: str, members: set[str], user: str, delivered: int = 0, read: int = 0) -> None:
        marks = await self._db(self.store.mark, conv, user, delivered, read)
        if marks:
            self.emit(members, {"type": "marks", "conv": conv, "user": user, **marks})
        return marks

    # ---- commands
    async def bootstrap(self, user: str) -> dict:
        people = await self.people()
        if user not in {p["id"] for p in people}:
            raise ChatError("not_a_member", "This login is not linked to a person, so it has no chats")
        await self._db(self.store.join, GROUP, user)
        convs = [GROUP] + [self.direct(user, p["id"]) for p in people if p["id"] != user]
        convs += [c for c in await self._db(self.store.direct_convs, user) if c not in convs and DIRECT_RE.match(c)]
        agent = self.jarvis_agent()
        jlogin = self.jarvis_login()
        merged = self.merged(user)   # jh-identity-187: shown inside the AI chat, not as a contact of its own
        if merged:
            convs = [c for c in convs if c != merged]
        if agent and user != jlogin:   # jh-identity-187: the JARVIS login itself has no AI chat
            convs.append("j:" + user)
        overview = await self._db(self.store.overview, user, convs + ([merged] if merged else []))
        if merged and "j:" + user in overview:   # one thread: the newest message and the unread count of both
            mine, theirs = overview["j:" + user], overview[merged]
            if theirs.get("last") and (not mine.get("last") or theirs["last"]["id"] > mine["last"]["id"]):
                mine["last"] = dict(theirs["last"], conv="j:" + user)
            mine["unread"] = (mine.get("unread") or 0) + (theirs.get("unread") or 0)
            mine["muted"] = bool(mine.get("muted") or theirs.get("muted"))
            if theirs.get("last") and theirs["last"]["id"] > theirs.get("delivered", 0):
                await self._mark(merged, {user, jlogin}, user, delivered=theirs["last"]["id"])
        out = []
        for conv in convs:
            item = {"id": conv, **overview[conv]}
            if conv == GROUP:
                item["kind"] = "group"
            elif conv.startswith("j:"):
                item.update(kind="jarvis", **{"with": JARVIS})
            else:
                a, b = conv[2:].split("|")
                item.update(kind="direct", **{"with": b if a == user else a})
                if overview[conv]["last"] is None and item["with"] not in {p["id"] for p in people}:
                    continue
            last = overview[conv]["last"]
            if last and last["id"] > overview[conv]["delivered"]:
                await self._mark(conv, await self.members(conv), user, delivered=last["id"])
            out.append(item)
        info = await self._db(self.store.people_info)
        try:
            ai = await self.ai_contacts()   # step 573
        except Exception:  # noqa: BLE001
            ai = {}
        for p in people:
            p.update(await self.presence(p["id"], info.get(p["id"], {})))
            if p["id"] in ai:
                p["ai"] = True   # step 691: its status comes from presence(): online while its agent can answer
            p["can_call"] = bool((info.get(p["id"], {}).get("call_seen") or 0) > time.time() - CALL_CAPABLE_DAYS * 86400)   # only people whose Chat page opened lately get the call buttons
        return {"me": user, "people": people, "group_title": self.hass.config.location_name or "Home", "convs": out,
                "hide_online": bool(info.get(user, {}).get("hide_online")), "admin": await self._is_admin(user), "reactions": list(REACTIONS),
                "jarvis": self.jarvis_card() if agent else None}   # jh-identity-187: the JARVIS user's name and picture

    async def history(self, user: str, conv: str, before: int | None) -> dict:
        members = await self.access(user, conv)
        if conv == GROUP:
            await self._db(self.store.join, GROUP, user)
        result = await self._db(self.store.history, conv, user, before, PAGE)
        merged = self.merged(user) if conv == "j:" + user else None
        if merged:   # jh-identity-187: one thread with what a human wrote on the JARVIS login
            other = await self._db(self.store.history, merged, user, before, PAGE)
            if other["messages"]:
                await self._mark(merged, {user, self.jarvis_login()}, user, delivered=other["messages"][-1]["id"])
            rows = sorted(result["messages"] + [dict(m, conv=conv) for m in other["messages"]], key=lambda m: m["id"])
            result = {"messages": rows[-PAGE:], "has_more": result["has_more"] or other["has_more"] or len(rows) > PAGE,
                      "marks": result["marks"]}
        if result["messages"] and not before:
            await self._mark(conv, members, user, delivered=result["messages"][-1]["id"])
        return result

    async def send(self, user: str, conv: str, text: str, photo: str | None, kind: str = "text",
                   reply_to: int | None = None, attach: str | None = None, fwd: bool = False) -> dict:
        members = await self.access(user, conv, send=True)
        view = conv
        merged = self.merged(user) if conv == "j:" + user else None
        if merged and reply_to and kind == "text":   # jh-identity-187: a quoted reply to a human's message goes to that human
            row = await self._db(self.store.message, reply_to)
            if row and row.get("conv") == merged:
                conv, members = merged, await self.access(user, merged, send=True)
        text = (text or "").strip()[:MAX_TEXT]
        if kind == "nudge" and conv.startswith("j:"):
            raise ChatError("not_allowed", "JARVIS cannot be nudged")
        if kind == "nudge":
            key = (user, conv)
            if time.monotonic() - self.last_nudge.get(key, -NUDGE_GAP) < NUDGE_GAP:
                raise ChatError("too_soon", "Wait a few seconds before nudging again")
            self.last_nudge[key] = time.monotonic()
            text, photo = "", None
        elif not text and not photo and not attach:
            raise ChatError("empty", "Nothing to send")
        if photo and not MEDIA_RE.match(photo):
            raise ChatError("bad_photo", "Unknown photo")
        if attach and (not MEDIA_RE.match(attach) or photo):   # step 558: a voice message, video or file
            raise ChatError("bad_photo", "Unknown file")
        try:
            msg = await self._db(self.store.add, conv, user, kind, text, photo, members if conv == GROUP else None,
                                 reply_to if kind == "text" else None, attach, fwd)
        except ValueError as exc:
            raise ChatError("bad_message", "Unknown photo or message to reply to") from exc
        self.emit(members, {"type": "message", "conv": conv, "message": msg})
        for other in members - {user}:
            if self.connected(other):   # an open Chat page got it, also in the background: delivered
                await self._mark(conv, members, other, delivered=msg["id"])
        jl = self.jarvis_login()   # jh-ticks-492: JARVIS is always there, so a message to a chat of the JARVIS user is delivered
        if jl and jl != user and jl in members and self.jarvis_agent():
            await self._mark(conv, members, jl, delivered=msg["id"])
        await self.push(conv, user, msg, members - {user})
        if kind == "text" and not attach and not fwd and self._ai_answers(user) and (   # jh-identity-187 / step 208: never what the JARVIS login writes here
                conv.startswith("j:") or (conv == GROUP and self.jarvis_agent() and await self.for_jarvis_in_group(text, user))):
            self.hass.async_create_task(self._jarvis_reply(conv, members, user, msg))
        if kind == "text" and not attach and not fwd and text:
            await self._ai_dispatch(conv, members, user, msg)   # step 573
        return dict(msg, conv=view) if view != conv else msg

    async def for_jarvis_in_group(self, text: str, sender: str) -> bool:
        """In the house group JARVIS answers when named, and a question to everyone ("did everyone get this?", "who is
        home?"), unless it names another person (then it is for them)."""
        if JARVIS_NAMED.search(text):
            return True
        if "?" not in text or not GROUP_QUESTION.search(text):
            return False
        names = [p["name"].split()[0].lower() for p in await self.people() if p["id"] != sender and p.get("name")]
        low = text.lower()
        return not any(re.search(r"\b%s\b" % re.escape(n), low) for n in names)

    async def group_identity(self) -> str | None:
        """The login JARVIS answers the house group as. Every member reads a group answer, so it must hold only what any
        member may see: a hidden (system-generated) Home Assistant login in the normal users group, never admin, with
        no person linked, so JARVIS gives it household tools only, the household's facts and a memory of its own. It is
        made the first time it is needed and is no chat member (people() skips system-generated logins). None when it
        cannot be made or has become an admin: then JARVIS does not answer in the group (fails closed)."""
        from homeassistant.auth.const import GROUP_ID_USER
        async with self.group_lock:
            try:
                for u in await self.hass.auth.async_get_users():
                    if u.system_generated and u.name == GROUP_LOGIN:
                        return u.id if u.is_active and not u.is_admin else None
                return (await self.hass.auth.async_create_system_user(GROUP_LOGIN, group_ids=[GROUP_ID_USER])).id
            except Exception as exc:  # noqa: BLE001 - no group login: no group answer
                _LOGGER.warning("Household Chat: no house group login for JARVIS: %s", type(exc).__name__)
                return None

    async def _jarvis_reply(self, conv: str, members: set[str], user: str, msg: dict) -> None:
        """JARVIS answers through his conversation agent: in a private JARVIS chat as the person who wrote, in the house
        group as the house group login (group_identity), because everyone in the group reads the answer."""
        agent = self.jarvis_agent()
        if not agent:
            return
        async with self.jarvis_locks.setdefault(conv, asyncio.Lock()):
            if conv.startswith("j:"):
                await self._mark(conv, members, JARVIS, delivered=msg["id"], read=msg["id"])
            elif self.jarvis_login() in members:   # jh-ticks-492: what JARVIS answers, the JARVIS user has read (as in WhatsApp)
                await self._mark(conv, members, self.jarvis_login(), delivered=msg["id"], read=msg["id"])
            done = asyncio.Event()

            async def keep_typing():
                while not done.is_set():
                    self.emit(members, {"type": "typing", "conv": conv, "user": JARVIS})
                    try:
                        await asyncio.wait_for(done.wait(), 4)
                    except asyncio.TimeoutError:
                        pass

            typing = self.hass.async_create_task(keep_typing())
            answer = ""
            reply_photo = None   # jh-chat-draw: a picture JARVIS drew
            private_to = None   # step 249: the asker whose private chat gets the real answer
            try:
                asker = user if conv.startswith("j:") else await self.group_identity()
                about = msg if msg.get("photo") else None   # jh-chat-pics: the picture this message shows or asks about
                drawn_ask = None   # step 528: the request JARVIS drew the picture for, when the question is about his own drawing
                if about is None and msg["text"] and (msg.get("reply_to") or (PICTURE_WORDS.search(msg["text"]) and not PICTURE_NOT.search(msg["text"]))):
                    about = await self._db(self.store.picture_asked, conv, user, msg, PICTURE_WINDOW, conv == GROUP)
                    drawn = None if msg.get("reply_to") else await self._latest_drawn(conv, user, msg)   # step 528
                    if drawn and (about is None or drawn[0]["id"] > about["id"]):
                        about, drawn_ask = drawn
                    elif about and not msg.get("reply_to") and await self._moved_on(conv, user, msg, about):   # step 527
                        about = None
                if not msg["text"] and not msg.get("photo"):
                    answer = "I can only read text and pictures here."
                elif asker is None:
                    answer = "I can only answer that in your private chat with me."
                elif conv == GROUP and asks_private(msg["text"], [p["name"].split()[0] for p in await self.people()
                                                                  if p["id"] != user and p.get("name")]):
                    # whereabouts, phone, bank or health details in front of the whole group (step 249): JARVIS answers in the
                    # asker's private chat with him, as the asker (his privacy rules decide what they may know), and the group
                    # only reads that he did. Nobody to answer privately (the JARVIS login, no JARVIS chat): say why, as before.
                    if await self._private_ok(user):
                        answer = sent_privately(reply_language(msg["text"]), sender_address(self.hass, user))
                        private_to = user
                    else:
                        answer = private_reply(reply_language(msg["text"]), sender_address(self.hass, user))
                elif msg["text"] and self._draw_prompt(msg["text"]):   # jh-chat-draw: "JARVIS, draw ..."
                    answer, reply_photo = await self._draw(conv, msg["text"])
                elif about:   # jh-chat-pics: he looks and answers; no tools, so nothing is switched from a picture
                    ctx = await self._recent_context(conv, user, msg, True) if not msg.get("photo") else ""   # step 527: the question alone lost the talk so far
                    q = self._with_context(msg["text"], ctx)
                    if drawn_ask is not None:   # step 528: his own drawing; he answers as the one who made it
                        q = ("[You, JARVIS, drew this picture yourself in this chat when asked: \"%s\". If it was a picture of yourself, "
                             "it is how you chose to show yourself. Answer as the one who drew it.]\n" % drawn_ask[:200]) + q
                    answer = await self._picture_answer(dict(about, text=q), user if conv.startswith("j:") else "")   # step 508: names only in a private chat
                else:
                    from homeassistant.components import conversation   # loaded only when JARVIS is asked something
                    # Review round 24 #5: the house group's thread belongs to its current membership. Its channel carries
                    # the membership key (store.group_epoch: who is in, and since when), so someone newly added starts a new
                    # thread with no earlier group turns in JARVIS's memory (and no reseeded rows from before they joined),
                    # as the chat itself never shows them the earlier messages. Unreadable: a thread of this message alone.
                    channel, thread = "chat:" + conv, (conv, user)
                    if conv == GROUP:
                        try:
                            epoch = await self._db(self.store.group_epoch, conv, members)
                        except Exception:  # noqa: BLE001
                            epoch = "x" + uuid.uuid4().hex[:11]
                        channel, thread = "chat:%s:%s" % (conv, epoch), (conv, user, epoch)
                        for old in [k for k in self.jarvis_threads if k[0] == conv and k[-1] != epoch]:
                            self.jarvis_threads.pop(old, None)   # a thread of an earlier membership is never continued
                    try:   # JARVIS keeps one thread per chat channel (optional_pages.JH_CHANNEL): this chat's own
                        from ..optional_pages import JH_CHANNEL
                        channel_token = JH_CHANNEL.set(channel)
                    except Exception:  # noqa: BLE001 - the chat on its own (tests): no channel
                        JH_CHANNEL, channel_token = None, None
                    result = await conversation.async_converse(
                        self.hass, self._with_context(msg["text"], await self._recent_context(conv, user, msg, self._followup(msg["text"]))),   # step 514
                        self.jarvis_threads.get(thread), Context(user_id=asker),
                        agent_id=agent)
                    if JH_CHANNEL is not None:
                        JH_CHANNEL.reset(channel_token)
                    self.jarvis_threads[thread] = result.conversation_id
                    answer = ((result.response.speech or {}).get("plain") or {}).get("speech") or ""
            except Exception as exc:  # JARVIS being slow or down must not break the chat
                _LOGGER.warning("Household Chat: JARVIS did not answer: %s", type(exc).__name__)
            finally:
                done.set()
                await typing
            answer = answer.strip() or "I could not answer that just now."
            reply = await self._db(self.store.add, conv, JARVIS, "text", answer[:MAX_TEXT], reply_photo, None,
                                   msg["id"] if conv == GROUP else None)
            self.emit(members, {"type": "message", "conv": conv, "message": reply})
            for other in members:
                if self.connected(other):
                    await self._mark(conv, members, other, delivered=reply["id"])
            await self.push(conv, JARVIS, reply, members)
        if private_to:   # step 249: after the group line, the real answer in the asker's private chat (outside the group's lock)
            self.hass.async_create_task(self._answer_privately(private_to, msg["text"]))

    # ---- step 573: AI contacts. An admin links a login to a conversation agent (Anthropic, Ollama, ...); when someone writes to
    # that login in a one-to-one chat, or names it in the house group, the agent answers as that login. Off until linked.
    async def ai_links(self) -> dict:
        if self.ai_cache is None:
            self.ai_cache = dict(await self._db(self.store.ai_links))
        return self.ai_cache

    def ai_agents(self) -> list[dict]:
        """Every enabled conversation agent Home Assistant has now (nothing is listed by hand)."""
        out = []
        for ent in er.async_get(self.hass).entities.values():
            if ent.domain == "conversation" and not ent.disabled:
                st = self.hass.states.get(ent.entity_id)
                name = (st.attributes.get("friendly_name") if st else None) or ent.name or ent.original_name or ent.entity_id
                out.append({"id": ent.entity_id, "name": str(name)})
        out.sort(key=lambda a: a["name"].casefold())
        return out

    @staticmethod
    def _ai_key(name: str) -> str:
        """Name for matching: lower case, without a trailing ' conversation' / ' assistant' word."""
        key = " ".join(str(name or "").casefold().split())
        for word in (" conversation", " assistant"):
            if key.endswith(word):
                key = key[: -len(word)].rstrip()
                break
        return key

    async def ai_autolink(self) -> None:
        """A login whose display name equals one conversation agent's name (see _ai_key) answers with that agent. Exact matches
        only; JARVIS's own login and the hidden group login never; two or more agents with the name = no link. Nothing is named
        here: it follows the logins and agents Home Assistant has now. A link that still has its agent is left alone, and so is a
        login whose link an admin removed."""
        by_name: dict[str, list[str]] = {}
        for a in self.ai_agents():
            key = self._ai_key(a["name"])
            if key:
                by_name.setdefault(key, []).append(a["id"])
        if not by_name:
            return
        real = {u.id for u in await self.hass.auth.async_get_users() if u.is_active and not u.system_generated}
        jarvis = self.jarvis_login()
        links = await self.ai_links()
        off = await self._db(self.store.ai_off)
        agents = {a for ids in by_name.values() for a in ids}
        for p in await self.people():
            if p["id"] not in real or p["id"] == jarvis or p["id"] in off or links.get(p["id"]) in agents:
                continue
            found = by_name.get(self._ai_key(p["name"]), [])
            if len(found) == 1:
                await self._ai_set(p["id"], found[0])

    async def _ai_set(self, user: str, agent: str | None) -> None:
        await self._db(self.store.set_ai_link, user, agent)
        links = await self.ai_links()
        if agent:
            links[user] = agent
        else:
            links.pop(user, None)
        for key in [k for k in self.ai_threads if k[1] == user]:
            self.ai_threads.pop(key, None)   # a new or removed link starts without the old talk

    async def ai_contacts(self) -> dict:
        """user -> agent for the links that still hold. A removed user or a removed agent drops its link for good; an agent that
        is only unavailable keeps it (the answer then says so)."""
        links = await self.ai_links()
        if not links:
            return {}
        agents = {a["id"] for a in self.ai_agents()}
        users = {u.id for u in await self.hass.auth.async_get_users() if u.is_active and not u.system_generated}
        for user in [u for u, a in links.items() if u not in users or a not in agents]:
            await self._ai_set(user, None)
        ids = {p["id"] for p in await self.people()}
        return {u: a for u, a in links.items() if u in ids and u != self.jarvis_login()}

    async def ai_view(self, user: str) -> dict:
        """The settings of the AI contacts, for an admin: the people that can be linked, the agents and the links."""
        if not await self._is_admin(user):
            raise ChatError("not_allowed", "Only an admin sets AI contacts")
        links = await self.ai_contacts()
        agents = self.ai_agents()
        names = {a["id"]: a["name"] for a in agents}
        people = [p for p in await self.people() if p["id"] not in (user, self.jarvis_login())]
        return {"people": [{"id": p["id"], "name": p["name"], "agent": links.get(p["id"])} for p in people],
                "agents": agents, "links": [{"user": u, "agent": a, "agent_name": names.get(a, a)} for u, a in links.items()]}

    async def ai_link(self, user: str, target: str, agent: str | None) -> dict:
        if not await self._is_admin(user):
            raise ChatError("not_allowed", "Only an admin sets AI contacts")
        if agent:
            if agent not in {a["id"] for a in self.ai_agents()}:
                raise ChatError("unknown_agent", "That conversation agent is not available")
            if target == user or target == self.jarvis_login() or target not in {p["id"] for p in await self.people()}:
                raise ChatError("bad_user", "That login cannot be an AI contact")
        await self._db(self.store.set_ai_off, target, not agent)
        await self._ai_set(target, agent or None)
        return await self.ai_view(user)

    async def _is_admin(self, user: str) -> bool:
        u = await self.hass.auth.async_get_user(user)
        return bool(u and u.is_active and u.is_admin)

    async def _ai_dispatch(self, conv: str, members: set[str], user: str, msg: dict) -> None:
        """Starts the answers of the AI contacts this message is for: the one other member of a one-to-one chat, or in the house
        group the linked logins the text names (by first or full name, like JARVIS when named). An AI contact is never answered."""
        try:
            links = await self.ai_contacts()
            if not links or user in links:
                return
            if conv == GROUP:
                names = {p["id"]: p["name"] for p in await self.people()}
                targets = [u for u in links if u != user and u in members and self._named(msg["text"], names.get(u, ""))]
            elif DIRECT_RE.match(conv):
                targets = [u for u in members - {user} if u in links]
            else:
                return
            for contact in targets:
                self.hass.async_create_task(self._ai_reply(conv, members, user, msg, contact, links[contact]))
        except Exception as exc:  # noqa: BLE001 - a broken link never breaks sending
            _LOGGER.warning("Household Chat: AI contact not started: %s", type(exc).__name__)

    @staticmethod
    def _named(text: str, name: str) -> bool:
        words = {name.strip().lower(), (name.split() or [""])[0].lower()} - {""}
        low = (text or "").lower()
        return any(re.search(r"(?:^|[^\w])@?%s\b" % re.escape(w), low) for w in words)

    async def _ai_reply(self, conv: str, members: set[str], user: str, msg: dict, contact: str, agent: str) -> None:
        """The linked agent answers as the contact: in a one-to-one chat as the person who wrote (the agent's own rules for that
        person), in the house group as the hidden group login (everyone reads it). Only this chat's last lines go with it. A slow or
        absent agent gives one short error line; the wait never blocks the event loop."""
        async with self.jarvis_locks.setdefault("ai:%s:%s" % (conv, contact), asyncio.Lock()):
            await self._mark(conv, members, contact, delivered=msg["id"], read=msg["id"])
            done = asyncio.Event()

            async def keep_typing():
                while not done.is_set():
                    self.emit(members, {"type": "typing", "conv": conv, "user": contact})
                    try:
                        await asyncio.wait_for(done.wait(), 4)
                    except asyncio.TimeoutError:
                        pass

            typing = self.hass.async_create_task(keep_typing())
            answer = ""
            try:
                asker = user if conv != GROUP else await self.group_identity()
                if asker:
                    from homeassistant.components import conversation
                    key = (conv, contact)
                    if conv == GROUP:
                        try:
                            epoch = await self._db(self.store.group_epoch, conv, members)
                        except Exception:  # noqa: BLE001
                            epoch = "x" + uuid.uuid4().hex[:11]
                        key = (conv, contact, epoch)
                        for old in [k for k in self.ai_threads if k[0] == conv and k[1] == contact and k[-1] != epoch]:
                            self.ai_threads.pop(old, None)   # a thread of an earlier membership is never continued
                    text = msg["text"]
                    if conv == GROUP or self.ai_threads.get(key) is None:
                        text = self._ai_text(text, await self._recent_context(conv, user, msg, True))
                    _ANSWERING.set(contact)   # step 716: this task only
                    result = await asyncio.wait_for(conversation.async_converse(
                        self.hass, text, self.ai_threads.get(key), Context(user_id=asker), agent_id=agent), self._ai_wait(agent))
                    self.ai_threads[key] = result.conversation_id
                    answer = ((result.response.speech or {}).get("plain") or {}).get("speech") or ""
            except Exception as exc:  # noqa: BLE001 - a slow or absent agent must not break the chat (a timeout included)
                _LOGGER.warning("Household Chat: AI contact did not answer: %s", type(exc).__name__)
            finally:
                done.set()
                await typing
            answer = answer.strip() or AI_ERROR.get(reply_language(msg["text"]), AI_ERROR["en"])
            reply = await self._db(self.store.add, conv, contact, "text", answer[:MAX_TEXT], None, None,
                                   msg["id"] if conv == GROUP else None)
            self.emit(members, {"type": "message", "conv": conv, "message": reply})
            for other in members - {contact}:
                if self.connected(other):
                    await self._mark(conv, members, other, delivered=reply["id"])
            await self.push(conv, contact, reply, members - {contact})

    def _ai_wait(self, agent: str) -> int:
        """How long an agent may take: one that writes and runs programs (step 716) needs minutes."""
        try:
            from ..coder_api import has_tools
            return CODER_TIMEOUT if has_tools(self.hass, agent) else AI_TIMEOUT
        except Exception:  # noqa: BLE001 - the chat on its own (tests)
            return AI_TIMEOUT

    @staticmethod
    def _ai_text(text: str, context: str) -> str:
        if not context:
            return text
        return "[Earlier lines of this chat, oldest first, for context only]\n" + context + "\n[New message, answer this one]\n" + text

    @staticmethod
    def _draw_prompt(text: str):
        try:
            from ..chat_draw import prompt_of
        except ImportError:   # the chat on its own (tests)
            return None
        return prompt_of(text)

    async def _draw(self, conv: str, text: str):
        """jh-chat-draw: (answer, media id or None). The picture comes from the household's own picture service (chat_draw.py)."""
        from ..chat_draw import NoImageServer, draw, prompt_of
        prompt = prompt_of(text)
        caption = prompt
        try:
            from ..chat_draw import look_of
            prompt = look_of(prompt)   # step 527: "yourself" is JARVIS's own look (its logo), not a crowd
        except ImportError:
            pass
        data, why = None, ""
        for attempt in (0, 1):   # step 527: one more try after a pause (the service can be short of memory for a moment)
            try:
                data = await draw(self.hass, prompt)
                break
            except NoImageServer:
                return "No picture service is set up for me yet (JARVIS settings, image_server_url).", None
            except Exception as exc:  # noqa: BLE001 - the service is off, busy or failed
                _LOGGER.warning("Household Chat: JARVIS could not draw: %s", type(exc).__name__)
                why = "the picture service answered with an error" if isinstance(exc, RuntimeError) else "the picture service did not answer"
                if attempt == 0:
                    await asyncio.sleep(DRAW_RETRY_PAUSE)
        if data is None:
            return "I could not draw that just now: %s. Ask me again in a moment." % why, None
        media_id = await self._db(self.store.add_media, conv, JARVIS, "image/png", data)
        return caption[:1].upper() + caption[1:], media_id

    @staticmethod
    def _followup(text: str) -> bool:
        """Step 527: a short message, or one that points back ("why that?", "and the model?")."""
        t = (text or "").strip()
        return len(t.split()) <= 6 or bool(FOLLOWUP.search(t))

    async def _latest_drawn(self, conv: str, user: str, msg: dict):
        """Step 528: the latest picture JARVIS drew in this chat (within PICTURE_WINDOW) and the request it was drawn for, so
        "is this picture you?" right after a drawing is about that drawing, not about an older photo. None when there is none."""
        try:
            h = await self._db(self.store.history, conv, user, msg["id"], RECENT_TURNS)
        except Exception:  # noqa: BLE001
            return None
        ai = {JARVIS, self.jarvis_login()}
        rows = [m for m in h["messages"] if m["conv"] == conv and not m["deleted"] and m["id"] < msg["id"]]
        for k in range(len(rows) - 1, -1, -1):
            m = rows[k]
            if m["sender"] in ai and m["photo"]:
                if msg.get("ts") and m.get("ts") and msg["ts"] - m["ts"] > PICTURE_WINDOW:
                    return None
                ask = next((r["text"] for r in reversed(rows[:k]) if r["sender"] == user and r["text"] and self._draw_prompt(r["text"])), "")
                return m, ask
        return None

    async def _moved_on(self, conv: str, user: str, msg: dict, about: dict) -> bool:
        """Step 527: the talk moved on from that picture: since it the sender asked JARVIS to draw something, or JARVIS drew a
        picture of its own. A follow-up ("why that?") is then about the latest turn, not about the old photo."""
        try:
            h = await self._db(self.store.history, conv, user, msg["id"], RECENT_TURNS)
        except Exception:  # noqa: BLE001
            return False
        ai = {JARVIS, self.jarvis_login()}
        for m in h["messages"]:
            if m["conv"] != conv or m["deleted"] or m["id"] <= about["id"]:
                continue
            if m["sender"] in ai and m["photo"]:
                return True
            if m["sender"] == user and m["text"] and self._draw_prompt(m["text"]):
                return True
        return False

    async def _recent_context(self, conv: str, user: str, msg: dict, force: bool = False) -> str:
        """Step 514: the last messages of THIS chat (never another one), with "[picture]" where a picture was sent and JARVIS's own
        lines (his picture descriptions included) as text, for a follow-up that goes to the conversation agent: "what model can it
        be?" after a picture. Empty when the last messages hold no picture (the agent's own thread has the plain text turns)."""
        try:
            h = await self._db(self.store.history, conv, user, msg["id"], RECENT_TURNS)
            people = await self.people()
        except Exception:  # noqa: BLE001 - no context is better than a failed answer
            return ""
        rows = [m for m in h["messages"] if m["conv"] == conv and not m["deleted"] and (m["text"] or m["photo"])]
        if not rows or not (force or any(m["photo"] for m in rows)):   # step 527: also a plain follow-up gets the last lines
            return ""
        names = {p["id"]: (p["name"].split() or ["?"])[0] for p in people}
        ai = {JARVIS, self.jarvis_login()}
        lines = ["%s: %s%s" % ("JARVIS" if m["sender"] in ai else names.get(m["sender"], "someone"),
                              "[picture] " if m["photo"] else "", (m["text"] or "").strip()) for m in rows]
        return "\n".join(lines)[-RECENT_CHARS:]

    @staticmethod
    def _with_context(text: str, context: str) -> str:
        """Step 514: the follow-up with the chat's recent lines in front, so "it", "the model", "this" resolve."""
        if not context:
            return text
        return ("[Earlier in this chat, oldest first, for context only. [picture] = a picture was sent; JARVIS's lines after it describe it. "
                "A short or pointing question (\"why that?\", \"what model?\") is about the LAST lines here, not older ones; \"model\" there means the thing in the chat, never a device or an AI model.]\n"
                + context + "\n[New message, answer this one]\n" + text)

    async def _picture_answer(self, msg: dict, user_id: str = "") -> str:
        """JARVIS's answer to a picture, from the vision model set for his cameras (chat_vision.py)."""
        row = await self._db(self.store.media, msg["photo"])
        if not row or row["msg"] != msg["id"]:   # deleted meanwhile
            return "That picture is no longer there."
        try:
            from ..chat_vision import NoVision, answer
        except ImportError:   # the chat on its own (tests)
            return "I can only read text here."
        try:
            path = Path(self.store.media_path(msg["photo"], row["mime"]))
            data = await self.hass.async_add_executor_job(path.read_bytes)
            return await answer(self.hass, data, msg["text"], self.hass.config.language, user_id)
        except NoVision:
            return "No model that can see pictures is set for me yet (JARVIS settings, vision model)."
        except Exception as exc:  # noqa: BLE001 - the model refused the picture or did not answer
            _LOGGER.warning("Household Chat: JARVIS could not look at a picture: %s", type(exc).__name__)
            return "I could not look at that picture just now."

    async def _private_ok(self, user: str) -> bool:
        """Step 249: the asker has a private chat with JARVIS (not the JARVIS login, JARVIS installed)."""
        try:
            await self.access(user, "j:" + user, send=True)
            return True
        except ChatError:
            return False
        except Exception:  # noqa: BLE001
            return False

    async def _answer_privately(self, user: str, text: str) -> None:
        """Step 249: the group question goes into the asker's private chat with JARVIS (marked as asked in the group) and JARVIS
        answers it there as the asker, so his privacy rules apply to them alone and nobody else reads the answer."""
        conv = "j:" + user
        try:
            members = await self.access(user, conv, send=True)
            q = await self._db(self.store.add, conv, user, "text", ("(asked in the group) " + (text or ""))[:MAX_TEXT], None,
                               None, None)
            self.emit(members, {"type": "message", "conv": conv, "message": q})
            await self._jarvis_reply(conv, members, user, dict(q, text=text))
        except Exception as exc:  # noqa: BLE001 - the group already has its line; a failure here is only logged
            _LOGGER.warning("Household Chat: private answer not sent: %s", type(exc).__name__)

    async def read(self, user: str, conv: str, up_to: int) -> None:
        members = await self.access(user, conv)
        merged = self.merged(user) if conv == "j:" + user else None
        changed = await self._mark(conv, members, user, delivered=up_to, read=up_to)
        if merged:   # jh-identity-187: reading the one thread reads both
            changed = (await self._mark(merged, {user, self.jarvis_login()}, user, delivered=up_to, read=up_to)) or changed
        if changed:
            if not (await self._db(self.store.unread_lines, conv, user, 1))["total"] and not (
                    merged and (await self._db(self.store.unread_lines, merged, user, 1))["total"]):
                for service in self.phones(user):   # read here: the notification on the phone goes away, as in WhatsApp
                    self.hass.async_create_task(self._notify(
                        service, {"message": "clear_notification", "data": {"tag": self.tag(conv)}}))

    async def typing(self, user: str, conv: str) -> None:
        members = await self.access(user, conv, send=True)
        self.emit(members - {user}, {"type": "typing", "conv": conv, "user": user})

    async def delete(self, user: str, message_id: int) -> dict:
        row = await self._db(self.store.message, message_id)
        if not row:
            raise ChatError("not_found", "Message not found")
        members = await self.access(user, row["conv"])
        msg = await self._db(self.store.delete, message_id, user)
        if not msg:
            raise ChatError("not_allowed", "Only your own messages can be deleted")
        members = await self._db(self.store.readers, row["conv"], message_id, members)   # review round 5: only who can see it
        self.emit(members, {"type": "update", "conv": msg["conv"], "message": msg})
        return msg

    async def edit(self, user: str, message_id: int, text: str) -> dict:
        row = await self._db(self.store.message, message_id)
        if not row:
            raise ChatError("not_found", "Message not found")
        members = await self.access(user, row["conv"])
        msg = await self._db(self.store.edit, message_id, user, (text or "").strip()[:MAX_TEXT])
        if not msg:
            raise ChatError("not_allowed", "Only your own messages can be edited, within 15 minutes")
        # review round 5: a member who joined later (or cleared, or hid it) never receives the edited text or photo
        members = await self._db(self.store.readers, row["conv"], message_id, members)
        self.emit(members, {"type": "update", "conv": msg["conv"], "message": msg})
        return msg

    async def react(self, user: str, message_id: int, emoji: str | None) -> dict:
        if emoji is not None and emoji not in REACTIONS:
            raise ChatError("bad_reaction", "Unknown reaction")
        row = await self._db(self.store.message, message_id)
        if not row:
            raise ChatError("not_found", "Message not found")
        members = await self.access(user, row["conv"])
        reactions = await self._db(self.store.react, message_id, user, emoji)
        if reactions is None:
            raise ChatError("not_allowed", "This message cannot get a reaction")
        self.emit(members, {"type": "reaction", "conv": row["conv"], "message_id": message_id, "reactions": reactions})
        return reactions

    # ---- step 561: search in a chat, forward, message info
    async def search(self, user: str, conv: str, query: str) -> dict:
        await self.access(user, conv)
        query = (query or "").strip()[:100]
        if not query:
            return {"hits": []}
        if conv == GROUP:
            await self._db(self.store.join, GROUP, user)
        return {"hits": await self._db(self.store.search, conv, user, query, SEARCH_MAX)}

    async def forward(self, user: str, message_id: int, targets: list) -> dict:
        row = await self._db(self.store.message, message_id)
        if not row or row["deleted"] or row["kind"] != "text":
            raise ChatError("not_found", "Message not found")
        await self.access(user, row["conv"])
        if user not in await self._db(self.store.readers, row["conv"], message_id, {user}):
            raise ChatError("not_found", "Message not found")
        targets = [c for i, c in enumerate(targets) if isinstance(c, str) and c not in targets[:i]][:FORWARD_MAX]
        if not targets:
            raise ChatError("empty", "Pick a chat")
        merged = self.merged(user)
        sent, failed = [], []
        for conv in targets:
            try:
                if JARVIS_CONV_RE.match(conv) or conv == merged:   # not the chat with JARVIS the assistant
                    raise ChatError("not_allowed", "Not a chat to forward to")
                await self.access(user, conv, send=True)
                photo = attach = None
                if row["photo"]:
                    photo = await self._db(self.store.copy_media, row["photo"], conv, user)
                if row["attach"]:
                    attach = await self._db(self.store.copy_media, row["attach"]["id"], conv, user)
                if (row["photo"] and not photo) or (row["attach"] and not attach):
                    raise ChatError("not_found", "The file is gone")
                sent.append(await self.send(user, conv, row["text"], photo, attach=attach, fwd=True))
            except ChatError:
                failed.append(conv)
        return {"sent": sent, "failed": failed}

    async def info(self, user: str, message_id: int) -> dict:
        row = await self._db(self.store.message, message_id)
        if not row or row["deleted"] or row["kind"] != "text":
            raise ChatError("not_found", "Message not found")
        members = await self.access(user, row["conv"])
        if row["sender"] != user:
            raise ChatError("not_allowed", "Only the sender can see this")
        who = await self._db(self.store.readers, row["conv"], message_id, members - {user})
        return {"id": message_id, "members": await self._db(self.store.info, row["conv"], message_id, who)}

    async def hide(self, user: str, message_id: int) -> None:
        row = await self._db(self.store.message, message_id)
        if not row:
            raise ChatError("not_found", "Message not found")
        await self.access(user, row["conv"])
        await self._db(self.store.hide, message_id, user)
        self.emit({user}, {"type": "hidden", "conv": row["conv"], "message_id": message_id})

    async def clear(self, user: str, conv: str) -> None:
        await self.access(user, conv)
        await self._db(self.store.clear, conv, user)
        merged = self.merged(user) if conv == "j:" + user else None
        if merged:   # jh-identity-187: the one thread is cleared as a whole
            await self._db(self.store.clear, merged, user)
        self.emit({user}, {"type": "cleared", "conv": conv})

    async def mute(self, user: str, conv: str, muted: bool) -> None:
        await self.access(user, conv)
        await self._db(self.store.mute, conv, user, muted)
        merged = self.merged(user) if conv == "j:" + user else None
        if merged:   # jh-identity-187
            await self._db(self.store.mute, merged, user, muted)
        self.emit({user}, {"type": "muted", "conv": conv, "muted": muted})

    # ---- phone
    def phones(self, user: str) -> list[str]:
        """notify services of the Home Assistant app(s) this user signed in to. jh-phone-exact (step 159, review round 17 #3):
        only a service that reaches exactly that app (jh_phone_service); a name that several apps share gets no push (fail
        closed), so a private message never lands on another login's phone."""
        out = []
        entries = list(self.hass.config_entries.async_entries("mobile_app"))
        targets = _jh_phone_targets(self.hass)
        for entry in entries:
            if entry.data.get("user_id") == user:
                service = jh_phone_service(self.hass, entry, entries, targets)
                if service and service not in out:
                    out.append(service)
        return out

    @staticmethod
    def tag(conv: str) -> str:
        return "household-chat-" + slugify(conv)

    @staticmethod
    def line(m: dict, names: dict, group: bool) -> str:
        text = ("\U0001F4F7 " + (m["text"] or "Photo")) if m["photo"] else m["text"]
        a = m.get("attach")   # step 558: what the phone shows for a voice message, video or file (never more than the name)
        if a:
            text = {"voice": "Voice message", "video": "Video"}.get(a["kind"]) or "File: " + (a["name"] or "file")
        text = text if len(text) <= 120 else text[:119] + "\u2026"
        return "%s: %s" % (names.get(m["sender"], "?"), text) if group else text

    async def push(self, conv: str, sender: str, msg: dict, recipients: set[str]) -> None:
        """New message: each receiver's phone(s) get the chat's notification with its unread messages stacked."""
        if not recipients:
            return
        muted = await self._db(self.store.muted_users, conv)
        names = {p["id"]: p["name"] for p in await self.people()}
        names[JARVIS] = self.jarvis_card()["name"]   # jh-identity-187: the JARVIS user's name
        group = conv == GROUP
        nudge = msg["kind"] == "nudge"
        title = (self.hass.config.location_name or "Home") if group else names.get(sender, "?")
        for user in recipients:
            seen_as = self.view_conv(conv, user)   # jh-identity-187: the merged chat opens as the AI chat
            url = "/%s?c=%s" % (PANEL_PATH, quote(seen_as, safe=""))
            base = {"url": url, "clickAction": url, "tag": self.tag(seen_as), "group": "household-chat", "channel": "Chat",
                    "importance": "high", "priority": "high", "ttl": 0,
                    "push": {"interruption-level": "time-sensitive", "sound": "default"}}
            if user in muted or (not nudge and (self.watching(user, conv) or self.watching(user, seen_as))):
                continue
            phones = self.phones(user)
            if not phones:
                continue
            if nudge:
                head, body = title, "\U0001F44B %s sent you a nudge" % names.get(sender, "?")
                data = dict(base, channel="Chat nudge", vibrationPattern=NUDGE_VIBRATION, notification_icon="mdi:vibrate",
                            tag="household-chat-nudge-" + slugify(conv),
                            push={"interruption-level": "time-sensitive",
                                  "sound": {"name": "default", "critical": 0, "volume": 1.0}})
            else:
                unread = await self._db(self.store.unread_lines, conv, user)
                lines = [self.line(m, names, group) for m in unread["lines"]] or [self.line(msg, names, group)]
                head = title if unread["total"] <= 1 else "%s (%d)" % (title, unread["total"])
                body, data = "\n".join(lines)[:700], dict(base)
            for service in phones:
                self.hass.async_create_task(self._notify(service, {"title": head, "message": body, "data": data},
                                                         conv, user, msg["id"]))

    async def _notify(self, service: str, payload: dict, conv: str | None = None, user: str | None = None,
                      message_id: int | None = None) -> None:
        try:
            await self.hass.services.async_call("notify", service, payload, blocking=True)
        except Exception as exc:  # a phone that is gone must not break sending
            _LOGGER.warning("Household Chat: phone notification via %s failed: %s", service, type(exc).__name__)
            return
        if conv and user and message_id and self.reachable(user):
            # the phone is connected, so the notification is on it: two grey ticks, as in WhatsApp. A phone in flight mode
            # gets them when it comes back (deliver_all)
            await self._mark(conv, await self.members(conv), user, delivered=message_id)

    # ---- jh-calls-559 (step 559) BEGIN: one-to-one voice and video calls ---------------------------------------------------
    # A call is between the two people of a direct chat (never the house group, never the chat with JARVIS). The sound and
    # picture go straight from one browser to the other (WebRTC); the server only passes the short set-up messages (offer,
    # answer, network candidates, camera on/off) from one of the two to the other, over the same private per-login channel as
    # every other live update of the chat (emit; never the event bus). Nothing of a call is stored except one line in the chat
    # when it is over ("Voice call, 3 min" / "Missed video call", message kind "call"). What is passed on is never logged.
    #
    # The server keeps a call only while it rings or runs, in memory: who calls whom, voice or video, ringing or active, since
    # when, and which open Chat page of each of the two is in the call. Ringing stops by itself after RING_SECONDS. Someone
    # who is already in a call is "busy": the caller is told, the other gets a missed-call line. A call ends when either hangs
    # up, when the Chat page that is in the call closes or loses its connection, and when the Chat is switched off.
    #
    # Phone: while it rings, the callee's Home Assistant app(s) get a notification on the channel "Calls" (high priority, ttl 0,
    # one tag per call), unless they muted that chat. Its tap opens the Chat page with ?c=<chat>&call=<id>, which shows the
    # incoming-call screen while the call still rings. The notification is taken away when the call is answered or over.
    #
    # Network (ICE) servers, read from JARVIS's settings at every call, handed to the two pages by household_chat/call_config:
    #   chat_call_stun_urls            STUN address(es), commas between them. Default: one public STUN server (STUN_DEFAULT; it
    #                                  only tells a browser its own public address). "off" = none (calls on the home network only).
    #   chat_call_turn_urls            optional relay (TURN) address(es) for calls outside the home network, e.g.
    #                                  "turn:turn.example.org:3478, turns:turn.example.org:5349"
    #   chat_call_turn_username        the relay's fixed user name ...
    #   chat_call_turn_credential      ... and password (both empty for a relay that needs none)
    #   chat_call_turn_endpoint        instead of a fixed name and password: the https address of the relay provider's
    #                                  credential service, asked for short-lived credentials (answer: {"iceServers": ...}, a list
    #                                  of servers, or one server). Asked at most once an hour.
    #   chat_call_turn_endpoint_token  the key for that service: when set it is sent as "Authorization: Bearer <key>" with a
    #                                  POST of {"ttl": seconds}; when empty the address is fetched with a plain GET.
    # No relay is set up by the kit; without one a call works wherever the two devices can reach each other directly.
    def _calls(self) -> dict:
        if "calls" not in self.__dict__:
            self.calls = {}                          # call id -> the call (see call_start)
            self.unsubs.append(self._calls_stop)     # the Chat switched off: every call ends
        return self.calls

    def _call_of(self, user: str) -> dict | None:
        return next((c for c in self._calls().values() if user in (c["caller"], c["callee"])), None)

    @staticmethod
    def _call_view(call: dict) -> dict:
        return {"id": call["id"], "conv": call["conv"], "from": call["caller"], "to": call["callee"], "video": call["video"],
                "answer_video": call["answer_video"], "state": call["state"], "since": call["since"],
                "answered": call["answered"]}

    def _call_emit(self, call: dict, event: str, to=None, **extra) -> None:
        """Only ever to the two people of the call (to: one of them)."""
        both = {call["caller"], call["callee"]}
        self.emit(both & set(to) if to else both,
                  {"type": "call", "event": event, "conv": call["conv"], "call": self._call_view(call), **extra})

    def _call_page(self, user: str, page: int) -> None:
        """A call belongs to an open Chat page of this login, so it ends when that page goes (call_page_gone)."""
        if not any(k[0] == page and u == user for k, u in self.pages.items()):
            raise ChatError("no_page", "Open the Chat page to call")

    @staticmethod
    def _call_timer_stop(call: dict) -> None:
        timer, call["timer"] = call.get("timer"), None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001 - already gone
                pass

    def _calls_stop(self) -> None:
        calls = self.__dict__.get("calls") or {}
        for call in list(calls.values()):
            self._call_timer_stop(call)
            was, call["state"] = call["state"], "ended"
            self._call_emit(call, "ended", reason="lost", duration=0)
            if was == "ringing":
                self._call_unring(call)
        calls.clear()

    async def call_config(self, user: str) -> dict:
        if user not in {p["id"] for p in await self.people()}:
            raise ChatError("not_a_member", "This login is not linked to a person, so it has no chats")
        return {"ice_servers": await self.ice_servers(), "ring_seconds": RING_SECONDS}

    async def call_state(self, user: str) -> dict:
        """The call this login is in right now (ringing or active), for a Chat page that opens or reconnects."""
        await self._db(self.store.set_call_seen, user, time.time())   # this login has a Chat page that can take calls
        call = self._call_of(user)
        return {"call": self._call_view(call) if call else None}

    async def call_start(self, user: str, page: int, conv: str, video: bool = False) -> dict:
        members = await self.access(user, conv, send=True)   # refuses anyone who is not one of the two
        if not DIRECT_RE.match(conv or ""):
            raise ChatError("not_allowed", "Calls are for one-to-one chats only")
        other = next(iter(members - {user}))
        if self.merged(user) == conv or self.merged(other) == conv:
            raise ChatError("not_allowed", "JARVIS cannot be called")
        self._call_page(user, page)
        if self._call_of(user):
            raise ChatError("in_call", "You are already in a call")
        last = self.__dict__.setdefault("call_last", {})
        if time.monotonic() - last.get(user, -CALL_GAP) < CALL_GAP:
            raise ChatError("too_soon", "Wait a few seconds before calling again")
        last[user] = time.monotonic()
        if self._call_of(other):
            await self._call_line(conv, user, other, bool(video), None, False)
            raise ChatError("busy", "This person is in another call")
        call = {"id": uuid.uuid4().hex, "conv": conv, "caller": user, "callee": other, "video": bool(video),
                "answer_video": False, "state": "ringing", "since": time.time(), "answered": None,
                "pages": {user: page}, "rang": [], "timer": None}
        self._calls()[call["id"]] = call
        loop = getattr(self.hass, "loop", None) or asyncio.get_running_loop()
        call["timer"] = loop.call_later(RING_SECONDS, self._call_timeout, call["id"])
        self._call_emit(call, "incoming", to={other})
        await self._call_ring(call)
        return {"call": self._call_view(call)}

    def _call_timeout(self, call_id: str) -> None:
        self.hass.async_create_task(self._call_finish(call_id, "timeout"))

    async def call_accept(self, user: str, page: int, call_id: str, video: bool = False) -> dict:
        call = self._calls().get(call_id)
        if not call or call["callee"] != user or call["state"] != "ringing":
            raise ChatError("no_call", "This call has ended")
        self._call_page(user, page)
        self._call_timer_stop(call)
        call.update(state="active", answered=time.time(), answer_video=bool(video))
        call["pages"][user] = page
        self._call_emit(call, "accepted")   # the caller's page starts the connection; the callee's other pages stop ringing
        self._call_unring(call)
        return {"call": self._call_view(call)}

    async def call_signal(self, user: str, page: int, call_id: str, data: dict) -> None:
        """Passes one set-up message of a running call to the other person. Only from the page that is in the call."""
        call = self._calls().get(call_id)
        if not call or user not in (call["caller"], call["callee"]):
            raise ChatError("no_call", "This call has ended")
        if call["state"] != "active" or call["pages"].get(user) != page:
            raise ChatError("not_allowed", "Not in this call")
        kind = data.get("kind") if isinstance(data, dict) else None
        clean: dict = {"kind": kind}
        if kind in ("offer", "answer"):
            sdp = data.get("sdp")
            if not isinstance(sdp, str) or not sdp or len(sdp) > CALL_SDP_MAX:
                raise ChatError("bad_signal", "Unknown signal")
            clean["sdp"] = sdp
        elif kind == "candidate":
            cand = data.get("candidate")
            if not isinstance(cand, dict) or len(str(cand)) > 4000:
                raise ChatError("bad_signal", "Unknown signal")
            clean["candidate"] = {k: cand[k] for k in ("candidate", "sdpMid", "sdpMLineIndex", "usernameFragment")
                                  if isinstance(cand.get(k), (str, int)) and not isinstance(cand.get(k), bool)}
        elif kind == "media":
            clean["video"] = bool(data.get("video"))
        else:
            raise ChatError("bad_signal", "Unknown signal")
        other = call["callee"] if user == call["caller"] else call["caller"]
        self._call_emit(call, "signal", to={other}, data=clean)

    async def call_end(self, user: str, page: int, call_id: str) -> None:
        """Hang up, cancel (the caller, while it rings) or decline (the callee, from any of their pages)."""
        call = self._calls().get(call_id)
        if not call or user not in (call["caller"], call["callee"]):
            return   # already over
        if call["state"] == "active" and call["pages"].get(user) != page:
            raise ChatError("not_allowed", "Not in this call")
        await self._call_finish(call_id, "hangup", user)

    async def call_page_gone(self, page: int) -> None:
        """A Chat page closed or lost its connection: the call it was in is over."""
        for call in [c for c in self._calls().values() if page in c["pages"].values()]:
            await self._call_finish(call["id"], "gone", next(u for u, p in call["pages"].items() if p == page))

    async def _call_finish(self, call_id: str, why: str, by: str | None = None) -> None:
        call = self._calls().pop(call_id, None)
        if not call:
            return
        self._call_timer_stop(call)
        ringing = call["state"] == "ringing"
        if ringing:
            reason = "timeout" if why == "timeout" else "declined" if by == call["callee"] else "cancelled"
            self._call_unring(call)
        else:
            reason = "lost" if why == "gone" else "ended"
        duration = max(0, int(time.time() - call["answered"])) if call["answered"] else 0
        call["state"] = "ended"
        self._call_emit(call, "ended", reason=reason, duration=duration)
        await self._call_line(call["conv"], call["caller"], call["callee"], call["video"], None if ringing else duration,
                              not ringing or reason == "declined")

    async def _call_line(self, conv: str, caller: str, callee: str, video: bool, duration: int | None, seen: bool) -> None:
        """The line a call leaves in the chat. duration None: it was missed. seen: the callee knows (they talked, or declined),
        so it is no unread message for them; otherwise it counts as unread and goes to their phone like a message."""
        kind = "video" if video else "voice"
        text = "Missed %s call" % kind if duration is None else "%s call, %s" % (kind.capitalize(), call_length(duration))
        members = {caller, callee}
        try:
            msg = await self._db(self.store.add, conv, caller, "call", text, None, None, None)
        except Exception as exc:  # noqa: BLE001 - a call must end cleanly, with or without its line
            _LOGGER.warning("Household Chat: the call line was not stored: %s", type(exc).__name__)
            return
        self.emit(members, {"type": "message", "conv": conv, "message": msg})
        if seen:
            if (await self._db(self.store.unread_lines, conv, callee, 1))["total"] <= 1:   # nothing else unread: read
                await self._mark(conv, members, callee, delivered=msg["id"], read=msg["id"])
            return
        if self.connected(callee):
            await self._mark(conv, members, callee, delivered=msg["id"])
        await self.push(conv, caller, msg, {callee})

    @staticmethod
    def call_tag(call_id: str) -> str:
        return "household-chat-call-" + call_id

    async def _call_ring(self, call: dict) -> None:
        """Rings the callee's phone(s): the same notify path as a message, on its own channel."""
        callee, conv = call["callee"], call["conv"]
        if callee in await self._db(self.store.muted_users, conv):
            return
        names = {p["id"]: p["name"] for p in await self.people()}
        url = "/%s?c=%s&call=%s" % (PANEL_PATH, quote(conv, safe=""), call["id"])
        data = {"url": url, "clickAction": url, "tag": self.call_tag(call["id"]), "group": "household-chat", "channel": "Calls",
                "importance": "high", "priority": "high", "ttl": 0, "timeout": RING_SECONDS,
                "vibrationPattern": CALL_VIBRATION, "notification_icon": "mdi:video" if call["video"] else "mdi:phone",
                "push": {"interruption-level": "time-sensitive", "sound": "default"}}
        payload = {"title": names.get(call["caller"], "?"),
                   "message": "Incoming video call" if call["video"] else "Incoming voice call", "data": data}
        for service in self.phones(callee):
            call["rang"].append(service)
            self.hass.async_create_task(self._notify(service, payload))

    def _call_unring(self, call: dict) -> None:
        rang, call["rang"] = call["rang"], []
        for service in rang:   # answered (here or on another device) or over: the phone stops showing it
            self.hass.async_create_task(self._notify(
                service, {"message": "clear_notification", "data": {"tag": self.call_tag(call["id"])}}))

    def _call_option(self, key: str, default=""):
        try:
            from .. import camera as cam
            return cam._cfg_opt(self.hass, key, default)
        except Exception:  # noqa: BLE001 - the chat on its own (tests): the default
            return default

    async def _turn_fetch(self, url: str, token: str):
        """Asks the household's own relay provider for short-lived credentials (only when chat_call_turn_endpoint is set)."""
        import aiohttp
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        session = async_get_clientsession(self.hass)
        timeout = aiohttp.ClientTimeout(total=8)
        if token:
            request = session.post(url, json={"ttl": TURN_TTL}, headers={"Authorization": "Bearer " + token}, timeout=timeout)
        else:
            request = session.get(url, timeout=timeout)
        async with request as r:
            if r.status not in (200, 201):
                raise RuntimeError("status %s" % r.status)
            return await r.json(content_type=None)

    async def ice_servers(self) -> list[dict]:
        """What a page gives its RTCPeerConnection: STUN (default: a public one) and the household's optional TURN relay."""
        opt = self._call_option
        stun = opt("chat_call_stun_urls", STUN_DEFAULT)
        urls = [] if str(stun).strip().lower() in ("off", "none", "no", "false") else _ice_urls(stun, ("stun:", "stuns:"))
        out = [{"urls": urls}] if urls else []
        turn: list[dict] = []
        endpoint = str(opt("chat_call_turn_endpoint", "") or "").strip()
        if endpoint.lower().startswith("https://"):
            cache = self.__dict__.get("turn_cache")
            if cache and cache[0] == endpoint and cache[1] > time.monotonic():
                turn = cache[2]
            else:
                try:
                    turn = _ice_from_answer(await self._turn_fetch(
                        endpoint, str(opt("chat_call_turn_endpoint_token", "") or "").strip()))
                    if turn:
                        self.turn_cache = (endpoint, time.monotonic() + TURN_CACHE, turn)
                except Exception as exc:  # noqa: BLE001 - no relay is better than no call; never the address or the key
                    _LOGGER.warning("Household Chat: the TURN credential service did not answer: %s", type(exc).__name__)
        if not turn:
            urls = _ice_urls(opt("chat_call_turn_urls", ""), ("turn:", "turns:"))
            if urls:
                item: dict = {"urls": urls}
                name = str(opt("chat_call_turn_username", "") or "")
                word = str(opt("chat_call_turn_credential", "") or "")
                if name and word:
                    item.update(username=name, credential=word)
                turn = [item]
        return out + turn
    # ---- jh-calls-559 END


# ---- websocket
def _command(schema: dict):
    def wrap(fn):
        @websocket_api.websocket_command(schema)
        @websocket_api.async_response
        async def run(hass: HomeAssistant, connection, msg):
            hub: ChatHub | None = hass.data.get(DATA)
            if hub is None:
                connection.send_error(msg["id"], "not_loaded", "Household Chat is not loaded")
                return
            try:
                result = await fn(hub, connection.user.id, msg)
            except ChatError as exc:
                connection.send_error(msg["id"], exc.code, str(exc))
                return
            connection.send_result(msg["id"], result)
        return run
    return wrap


@_command({vol.Required("type"): "household_chat/bootstrap"})
async def ws_bootstrap(hub, user, msg):
    return await hub.bootstrap(user)


@_command({vol.Required("type"): "household_chat/history", vol.Required("conv"): str,
           vol.Optional("before"): vol.Any(None, vol.All(int, vol.Range(min=1)))})
async def ws_history(hub, user, msg):
    return await hub.history(user, msg["conv"], msg.get("before"))


@_command({vol.Required("type"): "household_chat/send", vol.Required("conv"): str,
           vol.Optional("text", default=""): vol.All(str, vol.Length(max=MAX_TEXT * 2)),
           vol.Optional("photo"): vol.Any(None, str), vol.Optional("reply_to"): vol.Any(None, int),
           vol.Optional("attach"): vol.Any(None, str)})
async def ws_send(hub, user, msg):
    return await hub.send(user, msg["conv"], msg["text"], msg.get("photo"), reply_to=msg.get("reply_to"),
                          attach=msg.get("attach"))


@_command({vol.Required("type"): "household_chat/edit", vol.Required("message_id"): int,
           vol.Required("text"): vol.All(str, vol.Length(max=MAX_TEXT * 2))})
async def ws_edit(hub, user, msg):
    return await hub.edit(user, msg["message_id"], msg["text"])


@_command({vol.Required("type"): "household_chat/react", vol.Required("message_id"): int,
           vol.Optional("emoji"): vol.Any(None, str)})
async def ws_react(hub, user, msg):
    return await hub.react(user, msg["message_id"], msg.get("emoji"))


@_command({vol.Required("type"): "household_chat/search", vol.Required("conv"): str,
           vol.Required("query"): vol.All(str, vol.Length(max=200))})
async def ws_search(hub, user, msg):
    return await hub.search(user, msg["conv"], msg["query"])


@_command({vol.Required("type"): "household_chat/forward", vol.Required("message_id"): int,
           vol.Required("targets"): vol.All([str], vol.Length(max=50))})
async def ws_forward(hub, user, msg):
    return await hub.forward(user, msg["message_id"], msg["targets"])


@_command({vol.Required("type"): "household_chat/info", vol.Required("message_id"): int})
async def ws_info(hub, user, msg):
    return await hub.info(user, msg["message_id"])


@_command({vol.Required("type"): "household_chat/hide", vol.Required("message_id"): int})
async def ws_hide(hub, user, msg):
    await hub.hide(user, msg["message_id"])


@_command({vol.Required("type"): "household_chat/nudge", vol.Required("conv"): str})
async def ws_nudge(hub, user, msg):
    return await hub.send(user, msg["conv"], "", None, kind="nudge")


@_command({vol.Required("type"): "household_chat/read", vol.Required("conv"): str,
           vol.Required("up_to"): vol.All(int, vol.Range(min=0))})
async def ws_read(hub, user, msg):
    await hub.read(user, msg["conv"], msg["up_to"])


@_command({vol.Required("type"): "household_chat/typing", vol.Required("conv"): str})
async def ws_typing(hub, user, msg):
    await hub.typing(user, msg["conv"])


@_command({vol.Required("type"): "household_chat/delete", vol.Required("message_id"): int})
async def ws_delete(hub, user, msg):
    return await hub.delete(user, msg["message_id"])


@_command({vol.Required("type"): "household_chat/clear", vol.Required("conv"): str})
async def ws_clear(hub, user, msg):
    await hub.clear(user, msg["conv"])


@_command({vol.Required("type"): "household_chat/mute", vol.Required("conv"): str, vol.Required("muted"): bool})
async def ws_mute(hub, user, msg):
    await hub.mute(user, msg["conv"], msg["muted"])


@_command({vol.Required("type"): "household_chat/settings", vol.Required("hide_online"): bool})
async def ws_settings(hub, user, msg):
    await hub.set_hide_online(user, msg["hide_online"])


@_command({vol.Required("type"): "household_chat/ai_get"})
async def ws_ai_get(hub, user, msg):
    return await hub.ai_view(user)


@_command({vol.Required("type"): "household_chat/ai_set", vol.Required("user"): str, vol.Required("agent"): vol.Any(None, str)})
async def ws_ai_set(hub, user, msg):
    return await hub.ai_link(user, msg["user"], msg["agent"])


# ---- phones and tablets per login (read-only, for the People and My phone pages)
def _apps_by_user(hass: HomeAssistant) -> dict[str, list[dict]]:
    """Login (user id) -> the Home Assistant apps signed in with it: one entry per mobile_app device. The owner is the
    login the app was set up with (config entry data user_id), not the trackers linked to a person, so a tablet signed in
    as someone is theirs without its location counting for their home/away. Only names, models and entity ids go out:
    never the webhook id, push token, cloudhook URL or anything else from the entry data."""
    ents, devs = er.async_get(hass), dr.async_get(hass)
    out: dict[str, list[dict]] = {}
    for entry in hass.config_entries.async_entries("mobile_app"):
        uid = entry.data.get("user_id")
        if not uid or entry.disabled_by:
            continue
        for device in dr.async_entries_for_config_entry(devs, entry.entry_id):
            tracker, sensors = None, []
            for ent in er.async_entries_for_device(ents, device.id, include_disabled_entities=True):
                if ent.domain == "device_tracker":
                    tracker = tracker or ent.entity_id
                elif ent.domain in ("sensor", "binary_sensor"):
                    sensors.append(ent.entity_id)
            out.setdefault(uid, []).append({
                "device_id": device.id,
                "name": device.name_by_user or device.name or str(entry.data.get("device_name") or "?"),
                "model": device.model, "manufacturer": device.manufacturer,
                "tracker": tracker, "entities": sorted(sensors)})
    for apps in out.values():
        apps.sort(key=lambda d: d["name"].casefold())
    return out


async def household_devices(hass: HomeAssistant, user) -> dict:
    """Every person with a login, and every login with apps but no person, each with the apps signed in with that login.
    An admin gets everyone; anybody else gets only their own login."""
    apps = _apps_by_user(hass)
    users = {u.id: u for u in await hass.auth.async_get_users() if u.is_active and not u.system_generated}
    people, seen = [], set()
    for st in hass.states.async_all("person"):
        uid = st.attributes.get("user_id")
        if not uid or uid in seen or uid not in users:
            continue
        seen.add(uid)
        people.append({"person": st.entity_id, "user_id": uid, "name": st.name or users[uid].name or "?",
                       "devices": apps.get(uid, [])})
    for uid, devices in apps.items():
        if uid not in seen and uid in users:
            people.append({"person": None, "user_id": uid, "name": users[uid].name or "?", "devices": devices})
    if not user.is_admin:
        people = [p for p in people if p["user_id"] == user.id]
    people.sort(key=lambda p: p["name"].casefold())
    return {"people": people}


@websocket_api.websocket_command({vol.Required("type"): "household_chat/devices"})
@websocket_api.async_response
async def ws_devices(hass: HomeAssistant, connection, msg):
    """Read-only: who is signed in on which phone or tablet (see household_devices). Needs no chat and reads no chat."""
    connection.send_result(msg["id"], await household_devices(hass, connection.user))


@websocket_api.websocket_command({vol.Required("type"): "household_chat/subscribe"})
@callback
def ws_subscribe(hass: HomeAssistant, connection, msg):
    """Live updates for this user's own chats, as long as the Chat page is open."""
    hub: ChatHub | None = hass.data.get(DATA)
    if hub is None:
        connection.send_error(msg["id"], "not_loaded", "Household Chat is not loaded")
        return
    user = connection.user.id
    key = (id(connection), msg["id"])

    @callback
    def forward(members, payload):
        if user in members:
            connection.send_message(websocket_api.event_message(msg["id"], payload))

    unsub = async_dispatcher_connect(hass, SIGNAL, forward)
    first = not hub.online(user)
    hub.pages[key] = user
    hub.views[key[0]] = (user, None, True)
    if first:
        hass.async_create_task(hub.page_change(user, True))

    @callback
    def stop():
        unsub()
        hub.pages.pop(key, None)
        if not any(k[0] == key[0] for k in hub.pages):
            hub.views.pop(key[0], None)
            hass.async_create_task(hub.call_page_gone(key[0]))   # jh-calls-559: the call this page was in is over
        if not hub.online(user):
            hass.async_create_task(hub.page_change(user, False))

    connection.subscriptions[msg["id"]] = stop
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): "household_chat/view", vol.Optional("conv"): vol.Any(None, str),
                                  vol.Optional("active", default=True): bool})
@callback
def ws_view(hass: HomeAssistant, connection, msg):
    """Which chat this open Chat page shows (None: none, or the page is hidden) and whether the page is in use (visible
    and touched lately). No phone push for a chat someone is looking at; only a page in use makes someone online."""
    hub: ChatHub | None = hass.data.get(DATA)
    user = connection.user.id
    if hub is not None and any(k[0] == id(connection) for k in hub.pages):
        was = hub.online(user)
        hub.views[id(connection)] = (user, msg.get("conv") if msg["active"] else None, msg["active"])
        if was != hub.online(user):
            hass.async_create_task(hub.page_change(user, not was))
    connection.send_result(msg["id"])


def _register_post_service(hass: HomeAssistant) -> None:
    """Step 510: jarvis.chat_post (administrator service: automations and administrators; never the AI or voice path)."""
    from homeassistant.helpers.service import async_register_admin_service

    async def chat_post(call) -> None:
        hub = hass.data.get(DATA)
        if hub is None:
            _LOGGER.warning("Household Chat: chat_post ignored, the Chat is off")
            return
        await hub.post(call.data["message"], call.data.get("title", ""), call.data.get("target", "admins"),
                       call.data.get("person") or [])

    async_register_admin_service(hass, "jarvis", "chat_post", chat_post, vol.Schema({
        vol.Required("message"): vol.All(str, vol.Length(min=1)),
        vol.Optional("title"): str,
        vol.Optional("target", default="admins"): vol.In(("admins", "persons", "house")),
        vol.Optional("person"): vol.All(vol.Coerce(lambda v: [v] if isinstance(v, str) else list(v)), [str]),
    }))

    # ---- jh-chatapi-554 (step 554): a signed-in login writes and reads its OWN chats through services, so an assistant
    # account connected by an API sign-in can take part. Always as the caller, never for someone else; no login = refused
    # (automations use chat_post); JARVIS's own chat / voice / AI path = refused.
    from homeassistant.core import SupportsResponse
    from homeassistant.exceptions import HomeAssistantError

    def caller(call):
        from ..jarvis_identity import in_ai_request
        hub = hass.data.get(DATA)
        user = getattr(call.context, "user_id", None)
        if hub is None:
            raise HomeAssistantError("The Chat is off")
        if not user or in_ai_request():
            raise HomeAssistantError("Only a signed-in login can use its own chats")
        return hub, user

    async def chat_send(call) -> dict:
        hub, user = caller(call)
        try:
            return await hub.service_send(user, call.data["to"], call.data["message"])
        except ChatError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def chat_read(call) -> dict:
        hub, user = caller(call)
        try:
            return await hub.service_read(user, call.data.get("chat", ""), call.data.get("limit", 20),
                                          call.data.get("mark_read", True))
        except ChatError as exc:
            raise HomeAssistantError(str(exc)) from exc

    hass.services.async_register("jarvis", "chat_send", chat_send, vol.Schema({
        vol.Required("to"): vol.All(str, vol.Length(min=1, max=120)),
        vol.Required("message"): vol.All(str, vol.Length(min=1, max=MAX_TEXT)),
    }), supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register("jarvis", "chat_read", chat_read, vol.Schema({
        vol.Optional("chat"): vol.All(str, vol.Length(max=120)),
        vol.Optional("limit", default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=READ_MAX)),
        vol.Optional("mark_read", default=True): bool,
    }), supports_response=SupportsResponse.ONLY)


COMMANDS = (ws_bootstrap, ws_history, ws_send, ws_edit, ws_react, ws_hide, ws_nudge, ws_read, ws_typing, ws_delete,
            ws_clear, ws_mute, ws_settings, ws_subscribe, ws_view, ws_devices, ws_ai_get, ws_ai_set,
            ws_search, ws_forward, ws_info)


# ---- jh-calls-559 (step 559): the call commands and what they need (see ChatHub, "jh-calls-559", for how a call works)
RING_SECONDS = 45         # an unanswered call stops ringing by itself
CALL_CAPABLE_DAYS = 60    # a person whose Chat page has not opened for this long gets no call buttons (text-only helpers never open it)
CALL_GAP = 3              # seconds between two calls started by one person
CALL_SDP_MAX = 200000     # longest offer or answer passed on
CALL_VIBRATION = "0, 800, 400, 800, 400, 800, 400, 800"
STUN_DEFAULT = "stun:stun.l.google.com:19302"   # used when chat_call_stun_urls is not set ("off" = none)
TURN_TTL = 86400          # seconds the relay's short-lived credentials are asked for ...
TURN_CACHE = 3600         # ... and how long one answer is used


def call_length(seconds: int) -> str:
    """How long a call took, for its line in the chat: "25 sec", "3 min", "1 h 5 min"."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "%d sec" % seconds
    if seconds < 3600:
        return "%d min" % (seconds // 60)
    return "%d h %d min" % (seconds // 3600, seconds % 3600 // 60)


def _ice_urls(value, kinds: tuple) -> list[str]:
    """The addresses in a setting (a list, or one text with commas or spaces between them) that are of the given kinds."""
    if isinstance(value, str):
        value = re.split(r"[\s,;]+", value)
    out: list[str] = []
    for url in value if isinstance(value, (list, tuple)) else []:
        url = str(url or "").strip()
        if url.lower().startswith(kinds) and len(url) <= 300 and url not in out:
            out.append(url)
    return out[:8]


def _ice_from_answer(got) -> list[dict]:
    """The servers in a credential service's answer: {"iceServers": [...]} or {"iceServers": {...}}, a list, or one server."""
    if isinstance(got, dict) and "iceServers" in got:
        got = got["iceServers"]
    if isinstance(got, dict):
        got = [got]
    out = []
    for server in got if isinstance(got, list) else []:
        if not isinstance(server, dict):
            continue
        urls = _ice_urls(server.get("urls") or server.get("url"), ("stun:", "stuns:", "turn:", "turns:"))
        if not urls:
            continue
        item: dict = {"urls": urls}
        if isinstance(server.get("username"), str) and isinstance(server.get("credential"), str):
            item.update(username=server["username"], credential=server["credential"])
        out.append(item)
    return out[:6]


def _call_command(schema: dict):
    """As _command, and the handler also learns which connection (open page) asked: a call belongs to one page."""
    def wrap(fn):
        @websocket_api.websocket_command(schema)
        @websocket_api.async_response
        async def run(hass: HomeAssistant, connection, msg):
            hub: ChatHub | None = hass.data.get(DATA)
            if hub is None:
                connection.send_error(msg["id"], "not_loaded", "Household Chat is not loaded")
                return
            try:
                result = await fn(hub, connection.user.id, id(connection), msg)
            except ChatError as exc:
                connection.send_error(msg["id"], exc.code, str(exc))
                return
            connection.send_result(msg["id"], result)
        return run
    return wrap


@_call_command({vol.Required("type"): "household_chat/call_config"})
async def ws_call_config(hub, user, page, msg):
    return await hub.call_config(user)


@_call_command({vol.Required("type"): "household_chat/call_state"})
async def ws_call_state(hub, user, page, msg):
    return await hub.call_state(user)


@_call_command({vol.Required("type"): "household_chat/call_start", vol.Required("conv"): str,
                vol.Optional("video", default=False): bool})
async def ws_call_start(hub, user, page, msg):
    return await hub.call_start(user, page, msg["conv"], msg["video"])


@_call_command({vol.Required("type"): "household_chat/call_accept", vol.Required("call"): str,
                vol.Optional("video", default=False): bool})
async def ws_call_accept(hub, user, page, msg):
    return await hub.call_accept(user, page, msg["call"], msg["video"])


@_call_command({vol.Required("type"): "household_chat/call_signal", vol.Required("call"): str, vol.Required("data"): dict})
async def ws_call_signal(hub, user, page, msg):
    await hub.call_signal(user, page, msg["call"], msg["data"])


@_call_command({vol.Required("type"): "household_chat/call_end", vol.Required("call"): str})
async def ws_call_end(hub, user, page, msg):
    await hub.call_end(user, page, msg["call"])


COMMANDS = COMMANDS + (ws_call_config, ws_call_state, ws_call_start, ws_call_accept, ws_call_signal, ws_call_end)


# ---- photos, voice messages, videos and files
ATTACH_LIMITS = {"voice": MAX_VOICE, "video": MAX_VIDEO, "file": MAX_FILE}
CHUNK_MAX = 16 * 1024 * 1024    # step 563: largest single part of a chunked upload (the page sends 8 MB parts)
CHUNK_PARTS = 256               # step 563: most parts one upload may have
CHUNK_AGE = 3600                # step 563: a chunked upload not finished within this many seconds is dropped
CHUNK_OPEN = 4                  # step 652: most chunked uploads one user may have open at once (the oldest is dropped for a new one)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


class UploadView(HomeAssistantView):
    url = "/api/household_chat/upload"
    name = "api:household_chat:upload"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        hub: ChatHub | None = hass.data.get(DATA)
        if hub is None:
            return self.json_message("Household Chat is not loaded", HTTPStatus.NOT_FOUND)
        user = request[KEY_HASS_USER]
        try:
            await hub.access(user.id, request.query.get("conv", ""), send=True)
        except ChatError:
            return self.json_message("Not allowed", HTTPStatus.FORBIDDEN)
        kind = request.query.get("kind", "photo")
        if kind in ATTACH_LIMITS and "part" in request.query:   # step 563: a big upload arrives in parts
            return await self._chunk(request, hass, hub, user, kind)
        if kind in ATTACH_LIMITS:   # step 558: a voice message, video or file, written to disk as it arrives
            return await self._attach(request, hass, hub, user, kind)
        if kind != "photo":
            return self.json_message("Unknown kind", HTTPStatus.BAD_REQUEST)
        if (request.content_length or 0) > MAX_PHOTO:
            return self.json_message("Photo too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        data = bytearray()   # a photo arrives in pieces: read them all (one read() returns only what has arrived)
        async for chunk in request.content.iter_chunked(65536):
            data += chunk
            if len(data) > MAX_PHOTO:
                return self.json_message("Photo too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        data = bytes(data)
        mime = sniff(data)
        if not mime:
            return self.json_message("Not a photo", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        media_id = await hass.async_add_executor_job(hub.store.add_media, request.query["conv"], user.id, mime, data)
        return self.json({"id": media_id})

    async def _chunk(self, request: web.Request, hass, hub, user, kind: str) -> web.Response:
        """Step 563: a video or file above the single-request size (a tunnel allows about 100 MB per request) arrives as
        parts 0..parts-1, in order. Part 0 opens the upload and answers its id; the later parts carry it. The same checks
        as a single upload: access, type from the first bytes, size limit; the upload id only works for the user and chat
        that opened it. Any mistake (wrong order, missing part, too large) drops the whole upload."""
        limit = ATTACH_LIMITS[kind]
        conv = request.query["conv"]
        try:
            part, parts = int(request.query["part"]), int(request.query.get("parts", "0"))
        except ValueError:
            return self.json_message("Bad part", HTTPStatus.BAD_REQUEST)
        if not 1 <= parts <= CHUNK_PARTS or not 0 <= part < parts:
            return self.json_message("Bad part", HTTPStatus.BAD_REQUEST)
        chunks = hub.chunks
        now = time.time()
        for old_id in [i for i, c in chunks.items() if now - c["ts"] > CHUNK_AGE]:
            await hass.async_add_executor_job(_remove, chunks.pop(old_id)["path"])
        if part == 0 and not request.query.get("upload"):
            mine = sorted((c["ts"], i) for i, c in chunks.items() if c["user"] == user.id)   # step 652: no endless open uploads
            for _ts, old_id in mine[:max(0, len(mine) - CHUNK_OPEN + 1)]:
                await hass.async_add_executor_job(_remove, chunks.pop(old_id)["path"])
            media_id, path = hub.store.new_upload()
            st = chunks[media_id] = {"user": user.id, "conv": conv, "kind": kind, "parts": parts, "next": 0, "size": 0,
                                     "mime": None, "path": path, "ts": now}
        else:
            media_id = request.query.get("upload", "")
            st = chunks.get(media_id)
            if not st or st["user"] != user.id or st["conv"] != conv or st["kind"] != kind:
                return self.json_message("Unknown upload", HTTPStatus.NOT_FOUND)
        async def drop(status, msg):
            chunks.pop(media_id, None)
            await hass.async_add_executor_job(_remove, st["path"])
            return self.json_message(msg, status)
        if part != st["next"] or parts != st["parts"]:
            return await drop(HTTPStatus.CONFLICT, "Part out of order")
        if (request.content_length or 0) > CHUNK_MAX:
            return await drop(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Too large")
        data = bytearray()
        async for piece in request.content.iter_chunked(65536):
            data += piece
            if len(data) > CHUNK_MAX or st["size"] + len(data) > limit:
                return await drop(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Too large")
        if part == 0:   # the first part decides the type
            st["mime"] = sniff_attach(kind, bytes(data[:16]))
            if not st["mime"] or not data:
                return await drop(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Not a " + kind)
        def append():
            with open(st["path"], "ab") as f:
                f.write(data)
        await hass.async_add_executor_job(append)
        st["size"] += len(data)
        st["next"] += 1
        st["ts"] = now
        if st["next"] < parts:
            return self.json({"upload": media_id, "next": st["next"]})
        chunks.pop(media_id, None)
        try:
            secs = float(request.query.get("secs", "0"))
        except ValueError:
            secs = 0.0
        await hass.async_add_executor_job(
            hub.store.finish_upload, media_id, st["path"], conv, user.id, st["mime"], kind,
            request.query.get("name", "")[:MAX_NAME] if kind == "file" else "", st["size"], secs)
        return self.json({"id": media_id})

    async def _attach(self, request: web.Request, hass, hub, user, kind: str) -> web.Response:
        limit = ATTACH_LIMITS[kind]
        if (request.content_length or 0) > limit:
            return self.json_message("Too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        media_id, part = hub.store.new_upload()
        size, head, mime, f = 0, b"", None, None
        try:
            async for chunk in request.content.iter_chunked(65536):
                size += len(chunk)
                if size > limit:
                    return self.json_message("Too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                if f is None:
                    head += chunk
                    if len(head) < 16:
                        continue
                    mime = sniff_attach(kind, head)
                    if not mime:
                        return self.json_message("Not a " + kind, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                    f = await hass.async_add_executor_job(open, part, "wb")
                    chunk, head = head, b""
                await hass.async_add_executor_job(f.write, chunk)
            if f is None:   # fewer than 16 bytes in all
                mime = sniff_attach(kind, head)
                if not mime or not head:
                    return self.json_message("Not a " + kind, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                f = await hass.async_add_executor_job(open, part, "wb")
                await hass.async_add_executor_job(f.write, head)
            await hass.async_add_executor_job(f.close)
            f = None
            try:
                secs = float(request.query.get("secs", "0"))
            except ValueError:
                secs = 0.0
            await hass.async_add_executor_job(
                hub.store.finish_upload, media_id, part, request.query["conv"], user.id, mime, kind,
                request.query.get("name", "")[:MAX_NAME] if kind == "file" else "", size, secs)
            part = None
            return self.json({"id": media_id})
        finally:
            if f is not None:
                await hass.async_add_executor_job(f.close)
            if part:
                await hass.async_add_executor_job(_remove, part)


class MediaView(HomeAssistantView):
    url = "/api/household_chat/media/{media_id}"
    name = "api:household_chat:media"
    requires_auth = True

    async def get(self, request: web.Request, media_id: str) -> web.StreamResponse:
        hass = request.app["hass"]
        hub: ChatHub | None = hass.data.get(DATA)
        if hub is None or not MEDIA_RE.match(media_id):
            raise web.HTTPNotFound
        row = await hass.async_add_executor_job(hub.store.media, media_id)
        user = request[KEY_HASS_USER].id
        if not row or (row["msg"] is None and row["owner"] != user):
            raise web.HTTPNotFound
        try:
            await hub.access(user, row["conv"])
        except ChatError as exc:
            raise web.HTTPNotFound from exc
        if row["msg"] is not None and row["owner"] != user and user not in await hass.async_add_executor_job(
                hub.store.readers, row["conv"], row["msg"], {user}):   # review round 5: from before their join, or hidden
            raise web.HTTPNotFound
        path = hub.store.media_path(media_id, row["mime"])
        if not await hass.async_add_executor_job(Path(path).is_file):
            raise web.HTTPNotFound
        headers = {"Content-Type": row["mime"], "Cache-Control": "private, max-age=604800", "X-Content-Type-Options": "nosniff"}
        if row["mime"] == "application/octet-stream":   # step 558: a file is only ever downloaded, never opened by the page
            headers["Content-Disposition"] = "attachment"
        return web.FileResponse(path, headers=headers)


# ---- start and stop (called by JARVIS's optional_pages.py)
async def async_start(hass: HomeAssistant, store_dir: str, module_url: str, picture_url: str = "") -> None:
    """Starts the chat: its store in store_dir, live updates, the commands and photo views (once per run) and the Chat page
    in the sidebar for every login. Safe to call again: a running chat is stopped first."""
    async_stop(hass)
    store = ChatStore(store_dir)
    await hass.async_add_executor_job(store.setup)
    async_stop(hass)   # review round 5: a start that ran meanwhile is cleaned up before this hub takes over
    hub = ChatHub(hass, store)
    hub.picture = picture_url

    @callback
    def phone_sensor(event_data) -> bool:   # Home Assistant passes the event data to an event filter
        eid = event_data.get("entity_id", "")
        # review round 8: any binary sensor; phone_changed keeps only a phone's in-use sensor, found by its registry unique_id
        # (an entity_id in the phone's own language, or renamed, is followed too)
        return eid.startswith("binary_sensor.")

    @callback
    def phone_changed(event: Event) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is not None and new is not None and old.state == new.state:
            return
        user = hub.owner_of_sensor(event.data["entity_id"])
        if user:
            hass.async_create_task(hub.announce(user))

    hub.unsubs.append(hass.bus.async_listen(EVENT_STATE_CHANGED, phone_changed, event_filter=phone_sensor))
    hub.unsubs.append(async_track_time_interval(hass, hub.recheck, timedelta(minutes=1)))
    hass.async_create_task(hub.ai_autolink())   # step 573: link at start, then every minute through recheck
    hass.data[DATA] = hub
    if not hass.data.get(REGISTERED):
        hass.data[REGISTERED] = True
        hass.http.register_view(UploadView())
        hass.http.register_view(MediaView())
        for command in COMMANDS:
            websocket_api.async_register_command(hass, command)
        _register_post_service(hass)
    await panel_custom.async_register_panel(
        hass, frontend_url_path=PANEL_PATH, webcomponent_name="household-chat-panel", sidebar_title="Chat",
        sidebar_icon="mdi:chat", module_url=module_url, require_admin=False, config={})
    hass.data[PANEL_OWNED] = True


@callback
def async_stop(hass: HomeAssistant) -> None:
    """Stops the chat: the Chat page leaves the sidebar, live updates stop, the commands answer "not loaded". The stored
    chats stay on disk."""
    hub: ChatHub | None = hass.data.pop(DATA, None)
    if hub is not None:
        for unsub in hub.unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001 - already gone
                pass
        hub.unsubs = []
    # review round 2: only the Chat page JARVIS registered; the old Household Chat integration's page (same path) stays
    if hass.data.pop(PANEL_OWNED, False):
        panels = hass.data.get(getattr(frontend, "DATA_PANELS", "frontend_panels")) or {}
        if PANEL_PATH in panels:
            frontend.async_remove_panel(hass, PANEL_PATH)


def running(hass: HomeAssistant) -> bool:
    return hass.data.get(DATA) is not None
