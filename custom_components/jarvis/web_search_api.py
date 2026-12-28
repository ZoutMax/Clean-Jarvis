"""Web search for every assistant of Home Assistant (step 551).

JARVIS can look things up on the web (web_research.py); the other assistants of the home (an Ollama or OpenAI "conversation agent"
made in Settings > Voice assistants) could not. This offers the same search as a tool set named "Web search": tick it in that
assistant's settings ("Control Home Assistant" list) and it can search too. Nothing is ticked for anyone; nothing is searched
unless an assistant asks. It uses the search JARVIS is set to use (Settings > search backend / SearXNG address), read at call time.
"""
from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)

API_ID = "jarvis_web_search"
API_NAME = "Web search"
TOOL_NAME = "web_search"
MAX_RESULTS = 5
MAX_TEXT = 500
TIMEOUT = 10
PROMPT = ("You can search the web with the tool web_search. Use it for anything recent or anything you are not sure about "
          "(news, prices, opening hours, facts after your training). Answer from the results and say when nothing was found.")
DESCRIPTION = ("Search the web. Give a short search query in the language of the question. Returns the best results "
               "(title, text, address).")


def _clip(text, limit=MAX_TEXT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def shape(query, data):
    """A SearXNG answer -> the short list an assistant reads. Pure."""
    data = data or {}
    out = []
    for a in (data.get("answers") or [])[:1]:
        text = a.get("answer") if isinstance(a, dict) else a
        if text:
            out.append({"title": "Answer", "text": _clip(text), "url": ""})
    for r in data.get("results") or []:
        if len(out) >= MAX_RESULTS:
            break
        if not isinstance(r, dict) or not (r.get("content") or r.get("title")):
            continue
        out.append({"title": _clip(r.get("title"), 160), "text": _clip(r.get("content")), "url": str(r.get("url") or "")})
    if not out:
        return {"query": query, "error": "no results"}
    return {"query": query, "results": out}


async def search(hass, query):
    """Never raises. The SearXNG of JARVIS's settings when there is one (several results), else JARVIS's own lookup."""
    q = " ".join(str(query or "").split())
    if not q:
        return {"query": "", "error": "empty query"}
    try:
        from . import web_research
        base = str(web_research._cfg("searxng_url", "") or "").rstrip("/")
        if str(web_research._cfg("search_backend", "duckduckgo")).lower() != "searxng" or not base:
            return await web_research.research(hass, q)
        import aiohttp
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        async with async_get_clientsession(hass).get(base + "/search", params={"q": q, "format": "json"},
                                                     timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
            if resp.status not in (200, 202):
                return {"query": q, "error": "the search answered HTTP %s" % resp.status}
            return shape(q, await resp.json(content_type=None))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("web search %r failed: %s", q, exc)
        return {"query": q, "error": "the search failed: %s" % exc}


def register(hass):
    """Offer the tool set to Home Assistant's assistants. Safe to call again (a reload)."""
    try:
        import voluptuous as vol
        from homeassistant.helpers import llm

        class _Tool(llm.Tool):
            integration = "jarvis"   # step 721: Home Assistant 2027.10 requires it
            name = TOOL_NAME
            description = DESCRIPTION
            parameters = vol.Schema({vol.Required("query"): str})

            async def async_call(self, hass, tool_input, llm_context):
                data = await search(hass, (tool_input.tool_args or {}).get("query", ""))
                cls = getattr(llm, "ToolResult", None)   # 2026.12 on; a plain dict is deprecated there
                return cls(data=data) if cls else data

        class _Api(llm.API):
            def __init__(self, hass):
                super().__init__(hass=hass, id=API_ID, name=API_NAME)

            async def async_get_api_instance(self, llm_context):
                return llm.APIInstance(api=self, api_prompt=PROMPT, llm_context=llm_context, tools=[_Tool()])

        old = hass.data.pop("jh_web_search_api_551", None)
        if callable(old):
            old()
        hass.data["jh_web_search_api_551"] = llm.async_register_api(hass, _Api(hass))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("web search tool set not offered: %s", exc)
