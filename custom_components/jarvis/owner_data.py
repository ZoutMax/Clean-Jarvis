"""Clean Jarvis step 240: owner-only data. A bank connection (or any other one-person data source) is seen only by its owners.

Rule (per user, no exceptions): bank and other finance data belongs to the person who linked it. Nobody else sees it - not an
administrator, not the shared JARVIS login (the house tablet), not voice with no login, not another resident. Being an
administrator never counts here; only being an owner does.

Which data is owner-only, found live (nothing about a home is written here):
  * a source   a config entry whose options carry "owners": {<ha user id>: <anything>} (a list of user ids works too). That is the
               convention for an integration that holds one person's data: its Configure dialog names the owner(s). The
               integration's entities, its LLM API (registered under its domain) and every assistant that uses that API are
               owner-only for exactly those users.
  * finance    a config entry of a bank / finance integration (by its domain: bank, finance, budget, PSD2 aggregators, payment
               apps) that names no owners. Step 316 (review 1.0.0, minor 9): it is hidden from everyone but its OWNER, and with no
               owners named the owner is the Home Assistant owner account (the person who set up Home Assistant, shown as
               "Owner" in Settings > People) - never another administrator, never the shared JARVIS login, never voice with no
               login. Unreadable owner (or the owner account is the JARVIS login): nobody (fail closed). Name the real owner(s)
               with the integration's "owners" option.
  * assistant  a conversation agent whose LLM API (its options or sub-entry "llm_hass_api") includes such a source is a private
               assistant of that source's owners; an agent of a finance integration or with a finance word in its id or name
               and no owners known: nobody.

Where it is applied (the kit's hooks): the AI tools' hidden set (agent._jh_private_ids: tools, live answers, local answers,
member feed and suggestions), the activity feed and the suggestions for every login (administrators too), the Logs tab, and the
Chat history (a private assistant's turn is shown only to the owner who asked it). Every check fails closed.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping

_LOGGER = logging.getLogger(__name__)

OWNERS_OPTION = "owners"
LLM_API_KEY = "llm_hass_api"
# a bank / finance integration by its domain or platform (PSD2 aggregators, budgeting apps, payment and exchange apps)
FINANCE = re.compile(r"bank|finan[cz]|budget|psd2|nordigen|gocardless|plaid|bunq|ynab|firefly_iii|lunch_?money|actual_?budget|"
                     r"paypal|revolut|coinbase|bitvavo|tink_|saltedge|truelayer", re.I)


def _owner_set(raw) -> frozenset:
    if isinstance(raw, Mapping):   # any mapping (Home Assistant hands options over read-only, a MappingProxy)
        return frozenset(str(k) for k, v in raw.items() if isinstance(k, str) and k and v not in (None, "", False))
    if isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset(str(k) for k in raw if isinstance(k, str) and k)
    return frozenset()


def house_owner(hass):
    """Step 316: the user id of Home Assistant's owner account (is_owner), None when it cannot be read. Read from the auth store
    already in memory (no I/O); cached for a minute."""
    import time as _t
    data = getattr(hass, "data", None)
    cache = data.get(_OWNER_CACHE) if isinstance(data, dict) else None
    if cache and _t.monotonic() - cache[0] < 60:
        return cache[1]
    uid = None
    try:
        users = getattr(getattr(getattr(hass, "auth", None), "_store", None), "_users", None) or {}
        owners = [u for u in (users.values() if hasattr(users, "values") else users)
                  if getattr(u, "is_owner", False) and getattr(u, "is_active", True) and not getattr(u, "system_generated", False)]
        uid = str(owners[0].id) if len(owners) == 1 else None
    except Exception:  # noqa: BLE001
        uid = None
    if isinstance(data, dict):
        data[_OWNER_CACHE] = (_t.monotonic(), uid)
    return uid


def _unowned(hass) -> frozenset:
    """Step 316: the owners of finance data that names none: the Home Assistant owner account, else nobody."""
    uid = house_owner(hass)
    return frozenset((uid,)) if uid else frozenset()


_OWNER_CACHE = "jh_owner_data_house_owner"
_HIDDEN_CACHE = "jh_owner_data_hidden"
HIDDEN_TTL = 60.0   # step 316: seconds a login's hidden set is reused (also refreshed when sources or the entity count change)


def _entries(hass) -> list:
    try:
        return list(hass.config_entries.async_entries())
    except Exception:  # noqa: BLE001
        return []


def sources(hass) -> dict:
    """{config entry id: frozenset(owner user ids)} of every owner-only source (empty set = nobody may see it)."""
    out = {}
    for e in _entries(hass):
        opts = getattr(e, "options", None) or {}
        if isinstance(opts, Mapping) and OWNERS_OPTION in opts:   # entry.options is a read-only MappingProxy, not a dict
            out[e.entry_id] = _owner_set(opts.get(OWNERS_OPTION))
        elif FINANCE.search(str(getattr(e, "domain", "") or "")):
            out[e.entry_id] = _unowned(hass)   # step 316: its owner only (the Home Assistant owner account), else nobody
    return out


def source_domains(hass) -> dict:
    """{domain: frozenset(owners)}: the LLM API id of a source is its domain. Several entries of one domain: only users that
    own all of them (an assistant reading that API may see every entry's data)."""
    out = {}
    by_id = sources(hass)
    for e in _entries(hass):
        if e.entry_id in by_id:
            d = str(e.domain)
            out[d] = (out[d] & by_id[e.entry_id]) if d in out else by_id[e.entry_id]
    return out


def _registry(hass):
    from homeassistant.helpers import entity_registry as er
    return er.async_get(hass)


def _entities(reg) -> list:
    ents = getattr(reg, "entities", {}) or {}
    return list(ents.values()) if hasattr(ents, "values") else list(ents)


def entity_owners(hass, entity_id, _src=None, _reg=None):
    """frozenset of owners when this entity is owner-only data, None when it is not."""
    src = sources(hass) if _src is None else _src
    reg = _registry(hass) if _reg is None else _reg
    ent = reg.async_get(entity_id)
    if ent is None:
        return None
    ce = getattr(ent, "config_entry_id", None)
    if ce in src:
        return src[ce]
    if FINANCE.search(str(getattr(ent, "platform", "") or "")):
        doms = source_domains(hass)
        return doms.get(str(ent.platform), _unowned(hass))
    return None


def is_owner(hass, uid, owners) -> bool:
    """uid is one of these owners (and not the shared JARVIS login, never voice with no login)."""
    if not uid or not owners or uid not in owners:
        return False
    try:
        from .jarvis_identity import is_jarvis_user
        if is_jarvis_user(hass, uid):
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


def hidden_ids(hass, uid) -> set:
    """Every owner-only entity this login may not see. Fails closed: on any error every entity of a source or of a finance
    platform is hidden. Step 316: the set is kept per login for HIDDEN_TTL seconds and worked out again at once when the owner-only
    sources, their owners, the JARVIS login or the number of entities change (the walk over every entity ran on each call)."""
    import time as _t
    try:
        src = sources(hass)
        reg = _registry(hass)
        ents = _entities(reg)
        try:
            from .jarvis_identity import is_jarvis_user
            jarvis = bool(uid) and is_jarvis_user(hass, uid)
        except Exception:  # noqa: BLE001
            jarvis = None
        key = (uid, tuple(sorted((k, tuple(sorted(v))) for k, v in src.items())), len(ents), jarvis)
        data = getattr(hass, "data", None)
        cache = data.setdefault(_HIDDEN_CACHE, {}) if isinstance(data, dict) else None
        hit = cache.get(uid) if cache is not None else None
        if hit and hit[0] == key and _t.monotonic() - hit[1] < HIDDEN_TTL:
            return set(hit[2])
        doms = None
        out = set()
        for ent in ents:
            ce = getattr(ent, "config_entry_id", None)
            owners = src.get(ce) if ce in src else None
            if owners is None and FINANCE.search(str(getattr(ent, "platform", "") or "")):
                doms = source_domains(hass) if doms is None else doms
                owners = doms.get(str(ent.platform), _unowned(hass))
            if owners is not None and not is_owner(hass, uid, owners):
                out.add(str(ent.entity_id))
        if cache is not None:
            if len(cache) > 64:
                cache.clear()
            cache[uid] = (key, _t.monotonic(), frozenset(out))
        return out
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: owner-only set not read (%s); every finance entity is hidden", exc)
        try:
            return {str(e.entity_id) for e in _entities(_registry(hass))
                    if FINANCE.search(str(getattr(e, "platform", "") or ""))}
        except Exception:  # noqa: BLE001
            return set()


def _api_ids(raw) -> list:
    if isinstance(raw, str):
        raw = [raw]
    out = []
    for a in raw or []:
        out += [p for p in str(a).split("|") if p]
    return out


def apis_owners(hass, api_ids):
    """Owners of an assistant turn that used these LLM APIs; None when none of them is owner-only."""
    doms = source_domains(hass)
    owners = None
    for a in _api_ids(api_ids):
        if a in doms or FINANCE.search(a):
            o = doms.get(a, _unowned(hass))
            owners = o if owners is None else (owners & o)
    return owners


def agent_owners(hass, agent_id):
    """Owners of a private assistant (a conversation agent that reads an owner-only source), None for any other agent.
    Unreadable but finance-named: nobody."""
    if not agent_id:
        return None
    named = bool(FINANCE.search(str(agent_id)))
    try:
        st = hass.states.get(agent_id)
        named = named or bool(st is not None and FINANCE.search(str(st.attributes.get("friendly_name") or "")))
    except Exception:  # noqa: BLE001
        pass
    try:
        reg = _registry(hass)
        ent = reg.async_get(agent_id)
        if ent is not None:
            named = named or bool(FINANCE.search(str(getattr(ent, "name", "") or getattr(ent, "original_name", "") or "")))
            src = sources(hass)
            ce = getattr(ent, "config_entry_id", None)
            if ce in src:
                return src[ce]
            if FINANCE.search(str(getattr(ent, "platform", "") or "")):
                return source_domains(hass).get(str(ent.platform), _unowned(hass))
            entry = None
            try:
                entry = hass.config_entries.async_get_entry(ce) if ce else None
            except Exception:  # noqa: BLE001
                entry = None
            apis = []
            if entry is not None:
                sub_id = getattr(ent, "config_subentry_id", None)
                subs = getattr(entry, "subentries", None) or {}
                sub = subs.get(sub_id) if sub_id and hasattr(subs, "get") else None
                if sub is not None:
                    apis += _api_ids((getattr(sub, "data", None) or {}).get(LLM_API_KEY))
                for part in (getattr(entry, "options", None) or {}, getattr(entry, "data", None) or {}):
                    if isinstance(part, Mapping):
                        apis += _api_ids(part.get(LLM_API_KEY))
            o = apis_owners(hass, apis)
            if o is not None:
                return o
    except Exception:  # noqa: BLE001
        return frozenset() if named else None
    return _unowned(hass) if named else None


def turn_owners(hass, turn: dict):
    """Owners of a recorded assistant turn: from the LLM APIs it used, else from its assistant; None = not owner-only."""
    o = apis_owners(hass, turn.get("apis")) if turn.get("apis") else None
    a = agent_owners(hass, turn.get("agent") or "")
    if o is None:
        return a
    return o if a is None else (o & a)


def turn_visible(hass, uid, turn: dict) -> bool:
    """A private assistant's turn is shown only to the owner who asked it (an older turn without its asker: to its owners).
    Every other turn: True (the page's own rule applies). Fails closed."""
    try:
        owners = turn_owners(hass, turn)
    except Exception:  # noqa: BLE001
        return False
    if owners is None:
        return True
    if not is_owner(hass, uid, owners):
        return False
    asker = turn.get("user")
    return asker is None or asker == uid


def leak_test(hass, hidden):
    """A text test: True when it names one of these entities (its id, or its friendly name of 6+ characters)."""
    ids = {str(e) for e in hidden or ()}
    names = set()
    for e in ids:
        try:
            st = hass.states.get(e)
            n = str(st.attributes.get("friendly_name") or "").strip().lower() if st is not None else ""
        except Exception:  # noqa: BLE001
            n = ""
        if len(n) >= 6:
            names.add(n)

    def leaks(text) -> bool:
        s = str(text or "")
        low = s.lower()
        return any(e in s for e in ids) or any(n in low for n in names)
    return leaks


def scrub_rows(hass, uid, rows, keys=("entity_id",)):
    """Rows (feed lines, suggestions, log lines) about owner-only data this login may not see are left out. Fails closed:
    any row that names an entity is left out when the set cannot be read."""
    rows = list(rows or [])
    try:
        hidden = hidden_ids(hass, uid)
        if not hidden:
            return rows
        leaks = leak_test(hass, hidden)
        import json
        out = []
        for r in rows:
            if isinstance(r, dict) and any(str(r.get(k) or "") in hidden for k in keys):
                continue
            if leaks(json.dumps(r, default=str, ensure_ascii=False) if not isinstance(r, str) else r):
                continue
            out.append(r)
        return out
    except Exception:  # noqa: BLE001
        return [r for r in rows if not (isinstance(r, dict) and r.get("entity_id"))]
