"""Step 490: page scripts that follow their file, with no Home Assistant restart.

Home Assistant puts each script added with add_extra_js_url into the page with the address it was given. JARVIS gives every
address a content hash (?v=...), but the hash used to be worked out once, when Home Assistant started. A web cache in front of
the home (it keeps files by their full address) therefore went on serving the old copy of a changed script until the next
restart. This module is the one place that fixes it for every script the kit adds, and other integrations may use it too:

    unregister = await script_loader.async_register_script(hass, "/my_static/my-card.js", "/path/to/my-card.js")
    ...
    unregister()          # the script leaves the pages

A small timer (every CHECK_SECONDS) looks at each file's size and modification time. When a file changed, its new hash is
worked out, the old address is taken away and the new one is added, so the next page load gets the new file. Nothing else
is needed: Home Assistant writes the list of scripts into every page it serves, so a plain reload is enough, as long as the
cache does not keep the page itself. A file that is not there (yet, or any more) is simply not offered; it is offered again
when it comes back. Scripts keep the order they were registered in (a script that changes is taken out and put back together
with the ones registered after it). es5=True registers a classic script the way add_extra_js_url does for old browsers.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from datetime import timedelta

_LOGGER = logging.getLogger(__name__)

CHECK_SECONDS = 30
SETTLE_SECONDS = 2   # a file changed less than this ago may still be being written: looked at again at the next check
_STATE = "jh_script_loader"


def _st(hass) -> dict:
    return hass.data.setdefault(_STATE, {"items": [], "timer": None})


def _frontend():
    from homeassistant.components import frontend
    return frontend


def _track(hass, action, seconds):
    from homeassistant.helpers.event import async_track_time_interval
    return async_track_time_interval(hass, action, timedelta(seconds=seconds))


def _signature(path):
    """(size, modification time) of the file, or None when it cannot be read."""
    try:
        s = os.stat(path)
    except OSError:
        return None
    return (s.st_size, s.st_mtime_ns)


def _digest(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:12]
    except OSError:
        return None


def _read(path):
    """(signature, hash) of the file now; (None, None) when it is missing. The signature is taken before the file is read, so
    a change in between is seen again at the next check."""
    sig = _signature(path)
    return (sig, _digest(path)) if sig else (None, None)


def _look(items):
    """Executor job: what each script's file is now. A file that changed a moment ago is left for the next check."""
    now = time.time()
    out = []
    for it in items:
        sig = _signature(it["file"])
        if sig == it["sig"]:
            out.append((it, sig, it["digest"]))
        elif sig is not None and now - sig[1] / 1e9 < SETTLE_SECONDS:
            out.append((it, it["sig"], it["digest"]))
        else:
            new_sig, digest = _read(it["file"])
            out.append((it, new_sig, digest))
    return out


def _es5(it):
    """The es5 argument only for a classic script, so a plain module call is exactly the call the kit made before."""
    return (True,) if it["es5"] else ()


def _offer(hass, it, digest):
    frontend = _frontend()
    if it["url"]:
        frontend.remove_extra_js_url(hass, it["url"], *_es5(it))
        it["url"] = None
    if digest:
        it["url"] = f'{it["path"]}?v={digest}'
        frontend.add_extra_js_url(hass, it["url"], *_es5(it))
    it["digest"] = digest


async def async_check(hass) -> int:
    """Looks at every registered script's file once. Returns how many scripts were swapped, added or taken away."""
    st = _st(hass)
    items = list(st["items"])
    if not items:
        return 0
    seen = await hass.async_add_executor_job(_look, items)
    now = {}
    for it, sig, digest in seen:
        if it in st["items"]:   # not unregistered while the files were read
            it["sig"] = sig
            now[id(it)] = digest
    count = 0
    for kind in (False, True):   # modern and classic (es5) scripts are two lists in Home Assistant
        group = [it for it in st["items"] if it["es5"] == kind and id(it) in now]
        hits = [i for i, it in enumerate(group) if now[id(it)] != it["digest"]]
        if hits:
            count += len(hits)
            # keep the registered order: the first changed script and every later one are put back one after the other
            for it in group[hits[0]:]:
                _offer(hass, it, now[id(it)])
    return count


async def async_register_script(hass, url_path: str, file_path: str, es5: bool = False):
    """Offers the file at file_path to every page as url_path?v=<hash> and keeps that address current while the file changes.
    Returns a function that takes the script away again. url_path is the address without the ?v= part."""
    st = _st(hass)
    for old in list(st["items"]):
        if old["path"] == url_path and old["es5"] == es5:   # registered again (a reload): replaces the earlier one
            _drop(hass, old)
    sig, digest = await hass.async_add_executor_job(_read, file_path)
    it = {"path": url_path, "file": str(file_path), "es5": bool(es5), "sig": sig, "digest": None, "url": None}
    st["items"].append(it)
    _offer(hass, it, digest)
    if st["timer"] is None:
        async def _tick(_now=None):
            try:
                await async_check(hass)
            except Exception:  # noqa: BLE001  (a failed check must never stop the timer)
                _LOGGER.exception("Checking the page scripts failed")
        st["timer"] = _track(hass, _tick, CHECK_SECONDS)

    def unregister():
        _drop(hass, it)
    return unregister


def _drop(hass, it) -> None:
    st = _st(hass)
    if it in st["items"]:
        st["items"].remove(it)
    if it["url"]:
        try:
            _frontend().remove_extra_js_url(hass, it["url"], *_es5(it))
        except Exception:  # noqa: BLE001
            pass
        it["url"] = None
    if not st["items"] and st["timer"] is not None:
        st["timer"]()
        st["timer"] = None
