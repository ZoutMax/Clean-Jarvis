"""Clean Jarvis step 303: intrusion stills are private (2026-11-22 privacy fix).

The original JARVIS wrote intruder stills into /config/www/jarvis/intrusion, which Home Assistant serves at /local/... with NO
login (also over the internet). They now live in <config>/jarvis/intrusion (not web-served) and are only reachable through
  * the view /api/jarvis/intrusion_snapshot/<file> (requires_auth=True: a logged-in user, or a short-lived signed address the
    panel gets for administrators), and
  * phone pushes, which use the same /api/ address relative to Home Assistant (the companion app adds its own login).
Stills an older version left in www are moved here at startup and the intrusion log follows them. Nothing else changes.

Step 311 (review 1.0.0, major 2): the view is for ADMINISTRATORS only (a signed panel address carries the administrator's own
login, so the panel keeps working; any other login gets 403). Every still that moves out of www, and any still in the private
folder without one, gets a random part in its name (tag_camera_time_<22 random characters>.jpg) and the intrusion log follows,
so an old timestamp-style name can never be guessed. strip_rows() takes the still's address out of rows a non-administrator
gets. A failed signing is logged once (debug); the unsigned address still needs a login.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
from datetime import timedelta

_LOGGER = logging.getLogger(__name__)

URL_BASE = "/api/jarvis/intrusion_snapshot"
SUBDIR = ("jarvis", "intrusion")
OLD_WWW = ("www", "jarvis", "intrusion")
OLD_URL = "/local/jarvis/intrusion/"
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,200}\.jpg$")
TOKEN = re.compile(r"_[A-Za-z0-9_-]{22}\.jpg$")   # step 311: a still's random part (secrets.token_urlsafe(16))
PRIVATE_KEYS = ("snapshot_url", "snapshot_path")   # step 311: never in a row a non-administrator gets
SIGN_MINUTES = 30
_STATE = "jh_intrusion_snapshot_view"


def folder(hass=None) -> str:
    if hass is not None and getattr(hass, "config", None) is not None and hasattr(hass.config, "path"):
        return hass.config.path(*SUBDIR)
    from .paths import config_path_str
    return config_path_str(*SUBDIR)


def url_for(fname: str) -> str:
    return "%s/%s" % (URL_BASE, os.path.basename(str(fname)))


def file_for(hass, fname: str):
    """The still's path, or None for any name that is not a plain .jpg in the private folder (no paths, no tricks)."""
    name = str(fname or "")
    if not NAME.match(name) or name.startswith("."):
        return None
    base = os.path.realpath(folder(hass))
    path = os.path.realpath(os.path.join(base, name))
    if os.path.dirname(path) != base or not os.path.isfile(path):
        return None
    return path


def migrate(hass=None) -> dict:
    """Executor job at startup: stills left in www move to the private folder ({old name: new url}); never raises."""
    moved = {}
    try:
        if hass is not None and hasattr(getattr(hass, "config", None), "path"):
            old = hass.config.path(*OLD_WWW)
        else:
            from .paths import config_path_str
            old = config_path_str(*OLD_WWW)
        new = folder(hass)
        renamed = {}
        if os.path.isdir(old):
            os.makedirs(new, exist_ok=True)
            for name in os.listdir(old):
                src = os.path.join(old, name)
                if not os.path.isfile(src) or not name.lower().endswith(".jpg"):
                    continue
                target = name if TOKEN.search(name) else random_name(name)   # step 311: never a guessable name
                dst = os.path.join(new, target)
                if os.path.exists(dst):
                    os.remove(src)
                else:
                    shutil.move(src, dst)
                moved[name] = url_for(target)
                if target != name:
                    renamed[name] = target
            try:
                if not os.listdir(old):
                    os.rmdir(old)
            except OSError:
                pass
        if os.path.isdir(new):   # step 311: stills moved by an earlier version kept their old name
            for name in os.listdir(new):
                src = os.path.join(new, name)
                if not os.path.isfile(src) or not name.lower().endswith(".jpg") or TOKEN.search(name):
                    continue
                target = random_name(name)
                os.replace(src, os.path.join(new, target))
                renamed[name] = target
                moved.setdefault(name, url_for(target))
        if renamed:
            follow_log(hass, renamed)
        if moved:
            _LOGGER.info("JARVIS: %d intrusion still(s) moved out of the public www folder or given a random name", len(moved))
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS: could not move intrusion stills out of the public www folder: %s", exc)
    return moved


def random_name(name: str) -> str:
    """Step 311: the still's name with a random part (22 characters) before .jpg."""
    stem = os.path.basename(str(name))[:-4]
    return "%s_%s.jpg" % (stem[:150], secrets.token_urlsafe(16))


def follow_log(hass, renamed: dict) -> int:
    """Step 311: the intrusion log's addresses and paths follow renamed stills ({old name: new name}). Executor; never raises."""
    try:
        from . import intrusion
        log = intrusion._load_log()
        n = 0
        base = folder(hass)
        for ev in log:
            if not isinstance(ev, dict):
                continue
            for key in PRIVATE_KEYS:
                val = str(ev.get(key) or "")
                tail = val.replace("\\", "/").rsplit("/", 1)[-1]
                if tail in renamed:
                    ev[key] = url_for(renamed[tail]) if key == "snapshot_url" else os.path.join(base, renamed[tail])
                    n += 1
        if n:
            intrusion._save_log()
        return n
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS: intrusion log not updated after the rename: %s", exc)
        return 0


def strip_rows(rows):
    """Step 311: rows for a non-administrator: the private still's address and path are left out."""
    out = []
    for r in rows or []:
        if isinstance(r, dict) and any(k in r for k in PRIVATE_KEYS):
            r = {k: v for k, v in r.items() if k not in PRIVATE_KEYS}
        out.append(r)
    return out


def fix_url(url):
    """An old /local/jarvis/intrusion/<file> address becomes the private one; anything else stays."""
    s = str(url or "")
    if s.startswith(OLD_URL):
        return url_for(s[len(OLD_URL):])
    return url


def sign(hass, url, refresh_token_id=None):
    """A short-lived signed address of a private still for the panel's <img> (it cannot send a login header); else unchanged.
    Fails closed: when signing is not possible the address stays unsigned (it then needs a login, never public)."""
    s = fix_url(url)
    if not isinstance(s, str) or not s.startswith(URL_BASE + "/"):
        return s
    try:
        from homeassistant.components.http.auth import async_sign_path
        return async_sign_path(hass, s, timedelta(minutes=SIGN_MINUTES), refresh_token_id=refresh_token_id)
    except Exception as exc:  # noqa: BLE001
        global _SIGN_WARNED
        if not _SIGN_WARNED:   # step 311: the panel's picture then breaks; say why once
            _SIGN_WARNED = True
            _LOGGER.debug("JARVIS: intrusion still address not signed (%s); the panel cannot show it", type(exc).__name__)
        return s


_SIGN_WARNED = False


def sign_rows(hass, rows, refresh_token_id=None):
    out = []
    for r in rows or []:
        if isinstance(r, dict) and r.get("snapshot_url"):
            r = dict(r, snapshot_url=sign(hass, r["snapshot_url"], refresh_token_id))
        out.append(r)
    return out


def register(hass) -> None:
    """The authenticated view (once per Home Assistant run)."""
    if hass.data.get(_STATE):
        return
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView

    class IntrusionSnapshotView(HomeAssistantView):
        url = URL_BASE + "/{name}"
        name = "api:jarvis:intrusion_snapshot"
        requires_auth = True

        async def get(self, request, name):
            user = request.get("hass_user")   # step 311: administrators only (a signed address carries its admin's login)
            if user is None or not getattr(user, "is_admin", False):
                return web.Response(status=403)
            path = await hass.async_add_executor_job(file_for, hass, name)
            if not path:
                return web.Response(status=404)
            return web.FileResponse(path, headers={"Cache-Control": "private, no-store"})

    hass.http.register_view(IntrusionSnapshotView())
    hass.data[_STATE] = True
