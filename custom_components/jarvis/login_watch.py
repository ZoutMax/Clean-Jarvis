"""Clean Jarvis step 517: JARVIS watches the Home Assistant logins by himself and tells the administrators about suspicious ones.

On by default (an administrator can switch it, and each kind of alert, off in Settings > Safety & Energy > Login watch). Three events:

  new device         a successful login for a user from a browser / app that this user never used before (the browser family and
                     system from the User-Agent, with the client name of the refresh token). Learned per user in a private
                     .storage file. The first run learns the existing refresh tokens silently (no alert storm); a user whose
                     first browser is seen after that, on a client already known at the first run, is learned silently once.
  success after      a user logs in successfully after 3 or more failed passwords for that account within 15 minutes.
  failed tries
  attack on a        5 or more wrong passwords for an EXISTING username within 15 minutes, or a Home Assistant lockout (IP ban)
  real account       of an address that tried a real username. Scanners with bad tokens or invented usernames never alert: that is
                     normal background noise.

A country never alerts by itself (the household travels): the place is only part of the text. The alert goes to the administrators
only: an instant post in their private chat with JARVIS (jarvis.chat_post, step 510) and a phone notification on the "Alerts" (high)
channel through the notification routing (the people labelled "Admin alerts", else the administrators' own phones). At most one alert per
kind and account per 15 minutes. Text in English or French (Home Assistant's language).

How it sees the logins: like the optional Login protection (login_guard.py) it wraps, in memory, the login page's "wrong login" and
"successful login" steps (every call still goes through to Home Assistant's own code, an error here is only logged) and polls the users'
refresh tokens every 20 seconds to find the logins that created a new one. Places come from the same offline file as Login protection
(<config>/jarvis/geoip.mmdb, geoip.py); without it the place is left out. Nothing is sent anywhere; no address leaves the house.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

from . import geoip
from .login_audit import device as ua_device

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "jarvis.login_watch"
DATA = "jh_login_watch"
MARK = "_jh_login_watch_original"
LOGIN_FLOW = ".".join(("homeassistant", "components", "auth", "login_flow"))
BAN = "homeassistant.components.http.ban"
WINDOW = 15 * 60                 # seconds
FAILS_BEFORE_SUCCESS = 3
ATTACK_TRIES = 5
ALERT_GAP = 15 * 60
PENDING_S = 120                  # a login step is matched with the refresh token that follows within this many seconds
POLL = timedelta(seconds=20)
DEFAULT_SETTINGS = {"enabled": True, "new_device": True, "after_failed": True, "attack": True}
TEXT = {
    "en": {
        "title": "JARVIS login watch",
        "new_device": "New device for %(user)s: %(device)s%(where)s.",
        "after_failed": "%(user)s logged in%(where)s (%(device)s) after %(n)d failed attempts in the last 15 minutes.",
        "attack": "%(n)d wrong passwords for the account %(user)s in 15 minutes%(where)s.",
        "lockout": "Home Assistant locked out an address%(where)s after failed logins for the account %(user)s.",
        "from": " from %s",
    },
    "fr": {
        "title": "Surveillance des connexions JARVIS",
        "new_device": "Nouvel appareil pour %(user)s : %(device)s%(where)s.",
        "after_failed": "%(user)s s'est connecté%(where)s (%(device)s) après %(n)d tentatives échouées ces 15 dernières minutes.",
        "attack": "%(n)d mots de passe erronés pour le compte %(user)s en 15 minutes%(where)s.",
        "lockout": "Home Assistant a bloqué une adresse%(where)s après des connexions échouées pour le compte %(user)s.",
        "from": " depuis %s",
    },
}


def text(event: dict, lang: str, place: str = "") -> tuple[str, str]:
    """(title, message) of an event in English or French (any other language: English)."""
    t = TEXT["fr" if str(lang or "").lower().startswith("fr") else "en"]
    where = ""
    parts = [p for p in (event.get("ip"), place if place not in ("", "unknown") else "") if p]
    if parts:
        where = t["from"] % (" / ".join(reversed(parts)) if len(parts) == 2 else parts[0])
    kind = event["kind"]
    return t["title"], t[kind] % {"user": event.get("user") or "?", "device": event.get("device") or "?", "where": where,
                                   "n": int(event.get("count") or 0)}


class Watch:
    """The rules, with no Home Assistant in it (tested with a fake clock). data is the persisted part."""

    def __init__(self, data: dict | None = None) -> None:
        self.data = data if data is not None else {}
        for key, val in (("devices", {}), ("clients", {}), ("seed", {}), ("tokens", []), ("learned", False)):
            self.data.setdefault(key, val)
        self.data["settings"] = dict(DEFAULT_SETTINGS, **(self.data.get("settings") or {}))
        self.fails: dict[str, list] = {}       # username (casefold, a real account) -> [(ts, ip)]
        self.ip_user: dict[str, tuple] = {}    # ip -> (username, ts) of the last real username tried there
        self.pending: list[list] = []          # [[ts, ip, device]] successful login steps not yet matched with a token
        self.sent: dict[str, float] = {}

    @property
    def settings(self) -> dict:
        return self.data["settings"]

    def set_settings(self, values: dict) -> dict:
        for key in DEFAULT_SETTINGS:
            if key in values:
                if not isinstance(values[key], bool):
                    raise ValueError("%s: on or off only" % key)
                self.data["settings"][key] = values[key]
        return dict(self.data["settings"])

    def _on(self, kind: str) -> bool:
        s = self.settings
        return bool(s["enabled"] and s.get(kind, True))

    def _recent(self, name: str, now: float) -> list:
        rows = [r for r in self.fails.get(name, []) if now - r[0] <= WINDOW]
        self.fails[name] = rows
        return rows

    def _gap(self, key: str, now: float) -> bool:
        """True when an alert with this key may go now (and is noted)."""
        if len(self.sent) > 500:
            self.sent = {k: t for k, t in self.sent.items() if now - t < ALERT_GAP}
        if now - self.sent.get(key, -ALERT_GAP) < ALERT_GAP:
            return False
        self.sent[key] = now
        return True

    # ---- login steps ------------------------------------------------------------------------------------------------------
    def failure(self, ip: str, username: str | None, real_name: str | None, now: float) -> list:
        """A wrong password. real_name: the account's display name when username is an existing account, else None. Only an existing
        account is ever counted: scanners, bad tokens and invented usernames make no alert."""
        if not username or not real_name:
            return []
        key = username.strip().casefold()
        self._recent(key, now)
        self.fails.setdefault(key, []).append((now, ip))
        if len(self.fails) > 200:
            self.fails = {key: self.fails[key]}
        self.ip_user[ip] = (key, now)
        if len(self.ip_user) > 500:
            self.ip_user = {ip: self.ip_user[ip]}
        rows = self._recent(key, now)
        if len(rows) >= ATTACK_TRIES and self._on("attack") and self._gap("attack|" + key, now):
            return [{"kind": "attack", "user": real_name, "ip": ip, "count": len(rows)}]
        return []

    def lockout(self, ip: str, real_names: dict, now: float) -> list:
        """Home Assistant banned ip. An alert only when that address tried a real account lately."""
        seen = self.ip_user.get(ip)
        if not seen or now - seen[1] > WINDOW:
            return []
        name = real_names.get(seen[0])
        if not name or not self._on("attack") or not self._gap("lockout|" + seen[0], now):
            return []
        return [{"kind": "lockout", "user": name, "ip": ip, "count": len(self._recent(seen[0], now))}]

    def success(self, ip: str, ua: str | None, username: str | None, real_name: str | None, now: float) -> list:
        """A good login step. Remembers (ip, device) for the refresh token that follows; alerts when the account had failed tries."""
        dev = ua_device(ua)
        self.pending = [p for p in self.pending if now - p[0] <= PENDING_S] + [[now, ip, dev]]
        key = (username or "").strip().casefold()
        if not key:   # a two-factor step carries no username: the account that was tried from this address
            seen = self.ip_user.get(ip)
            key = seen[0] if seen and now - seen[1] <= WINDOW else ""
        if not key:
            return []
        rows = self._recent(key, now)
        out = []
        if len(rows) >= FAILS_BEFORE_SUCCESS and self._on("after_failed") and self._gap("after_failed|" + key, now):
            out = [{"kind": "after_failed", "user": real_name or username or key, "ip": ip, "device": dev, "count": len(rows)}]
        self.fails.pop(key, None)
        return out

    # ---- refresh tokens (new devices) ----------------------------------------------------------------------------------------
    def tokens(self, tokens: list, now: float) -> list:
        """tokens: [{"id", "user_id", "user", "client", "ip"}] of every normal refresh token. The first call only learns them."""
        known = set(self.data["tokens"])
        fresh = [t for t in tokens if t["id"] not in known]
        self.data["tokens"] = [t["id"] for t in tokens]
        if not self.data["learned"]:
            self.data["learned"] = True
            for t in tokens:
                self.data["seed"].setdefault(t["user_id"], [])
                self.data["clients"].setdefault(t["user_id"], [])
                for lst in (self.data["seed"][t["user_id"]], self.data["clients"][t["user_id"]]):
                    if t["client"] not in lst:
                        lst.append(t["client"])
            return []
        out = []
        for t in fresh:
            uid, client = t["user_id"], t["client"]
            match = next((p for p in self.pending if now - p[0] <= PENDING_S and (not t.get("ip") or p[1] == t["ip"])), None) or \
                next((p for p in self.pending if now - p[0] <= PENDING_S), None)
            if match:
                self.pending.remove(match)
            dev = match[2] if match else "unknown"
            ip = (match[1] if match else None) or t.get("ip") or ""
            devices = self.data["devices"].setdefault(uid, [])
            clients = self.data["clients"].setdefault(uid, [])
            seeded = self.data["seed"].get(uid, [])
            if dev != "unknown":
                if dev in devices:
                    new = False
                elif not devices and client in seeded:   # the first browser seen for a user whose client was there at the first run
                    new = False
                else:
                    new = True
                if dev not in devices:
                    devices.append(dev)
            else:
                new = client not in clients
            if client not in clients:
                clients.append(client)
            if new and self._on("new_device") and self._gap("new_device|%s|%s" % (uid, dev), now):
                label = dev if dev != "unknown" else "unknown device"
                out.append({"kind": "new_device", "user": t["user"], "ip": ip, "device": label + (" · " + client if client else ""),
                            "count": 0})
        return out


# ---- Home Assistant side --------------------------------------------------------------------------------------------------------
def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _lang(hass) -> str:
    return str(getattr(getattr(hass, "config", None), "language", "") or "en")


async def real_accounts(hass) -> dict:
    """{username (casefold): display name} of the active, non-system users that log in with a username and password. Read each time."""
    out = {}
    for user in await hass.auth.async_get_users():
        if not user.is_active or user.system_generated:
            continue
        for cred in getattr(user, "credentials", None) or []:
            if getattr(cred, "auth_provider_type", None) == "homeassistant" and (cred.data or {}).get("username"):
                out[str(cred.data["username"]).strip().casefold()] = user.name or str(cred.data["username"])
    return out


async def _username(request) -> str | None:
    try:
        body = await request.json()   # aiohttp keeps the body it already read for the login flow
    except Exception:  # noqa: BLE001
        return None
    name = body.get("username") if isinstance(body, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _ua(request) -> str | None:
    try:
        return request.headers.get("User-Agent")
    except Exception:  # noqa: BLE001
        return None


def _remote(request) -> str:
    from ipaddress import ip_address
    return str(ip_address(request.remote))


class Runner:
    def __init__(self, hass, store, data) -> None:
        self.hass = hass
        self.store = store
        self.watch = Watch(data)
        self.active = True
        self.geo = None
        self._undo: list = []

    def save(self) -> None:
        if self.store is not None:
            self.store.async_delay_save(lambda: self.watch.data, 10)

    async def place(self, ip: str) -> str:
        try:
            if self.geo is None:   # the database file is opened once, off the event loop
                self.geo = await self.hass.async_add_executor_job(
                    geoip.GeoIP, os.path.join(self.hass.config.path("jarvis"), "geoip.mmdb"))
            return geoip.label(self.geo.place(ip))
        except Exception:  # noqa: BLE001
            return ""

    async def alert(self, event: dict) -> None:
        """Administrators only: their private chat with JARVIS, and their phones on the Alerts channel."""
        ip = event.get("ip") or ""
        title, message = text(event, _lang(self.hass), await self.place(ip) if ip else "")
        try:
            from .household_chat.const import DATA as CHAT
            hub = self.hass.data.get(CHAT)
            if hub is not None:
                await hub.post(message, title, "admins")
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: login watch chat post failed: %s", type(exc).__name__)
        payload = {"title": title, "message": message}
        tag = "jarvis-login-watch-%s-%s" % (event["kind"], event.get("user", ""))
        try:
            from . import notify_routing as nr
            routed = await nr.route_private(self.hass, payload, nr.ALERT, None, tag)
            if routed is not None:
                return
            from .jh_notify import admin_phones, _call
            data = nr.with_channel(payload, nr.ALERT, tag)
            for service in await admin_phones(self.hass):
                await _call(self.hass, service, data, False)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS: login watch phone alert failed: %s", type(exc).__name__)

    async def send(self, events: list) -> None:
        for event in events:
            await self.alert(event)

    # ---- hooks ------------------------------------------------------------------------------------------------------------------
    def _patch(self, module_name: str, attr: str, factory) -> None:
        try:
            module = sys.modules.get(module_name)
            current = getattr(module, attr, None) if module else None
            if current is None:
                _LOGGER.debug("JARVIS login watch: %s.%s not found", module_name, attr)
                return
            wrapped = factory(current)
            setattr(wrapped, MARK, current)
            setattr(module, attr, wrapped)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("JARVIS login watch: a hook could not attach")
            return

        def undo() -> None:
            if getattr(module, attr, None) is wrapped:
                setattr(module, attr, current)
        self._undo.append(undo)

    def attach(self) -> None:
        self._patch(LOGIN_FLOW, "process_wrong_login", self._wrap_wrong)
        self._patch(LOGIN_FLOW, "process_success_login", self._wrap_success)

    def detach(self) -> None:
        self.active = False   # a wrapper that cannot be taken out (another one sits on top) passes straight through
        for undo in reversed(self._undo):
            try:
                undo()
            except Exception:  # noqa: BLE001
                pass
        self._undo.clear()

    def _wrap_wrong(self, original):
        async def process_wrong_login(request, *args, **kwargs):
            seen = None
            if self.active:
                try:
                    seen = (_remote(request), await _username(request))
                except Exception:  # noqa: BLE001
                    seen = None
            try:
                return await original(request, *args, **kwargs)
            finally:
                if self.active and seen is not None:
                    try:
                        await self._after_wrong(*seen)
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("JARVIS login watch: failed login not processed", exc_info=True)
        return process_wrong_login

    async def _after_wrong(self, ip: str, username: str | None) -> None:
        accounts = await real_accounts(self.hass)
        name = accounts.get((username or "").casefold())
        now = _now()
        events = self.watch.failure(ip, username, name, now)
        if name and self._banned(ip):
            events += self.watch.lockout(ip, accounts, now)
        await self.send(events)

    def _banned(self, ip: str) -> bool:
        try:
            from ipaddress import ip_address
            ban = sys.modules.get(BAN)
            manager = self.hass.http.app.get(ban.KEY_BAN_MANAGER)
            return ip_address(ip) in manager.ip_bans_lookup
        except Exception:  # noqa: BLE001
            return False

    def _wrap_success(self, original):
        def process_success_login(request, *args, **kwargs):
            if self.active:
                try:
                    ip, ua = _remote(request), _ua(request)
                    self.hass.async_create_task(self._after_success(request, ip, ua))
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("JARVIS login watch: good login not processed", exc_info=True)
            return original(request, *args, **kwargs)
        return process_success_login

    async def _after_success(self, request, ip: str, ua: str | None) -> None:
        username = await _username(request)
        accounts = await real_accounts(self.hass)
        events = self.watch.success(ip, ua, username, accounts.get((username or "").casefold()), _now())
        await self.send(events)

    # ---- refresh tokens ---------------------------------------------------------------------------------------------------------
    async def poll(self, _now_dt=None) -> None:
        if not self.active:
            return
        try:
            rows = []
            for user in await self.hass.auth.async_get_users():
                if not user.is_active or user.system_generated:
                    continue
                for tok in (user.refresh_tokens or {}).values():
                    if getattr(tok, "token_type", "normal") != "normal":
                        continue
                    rows.append({"id": tok.id, "user_id": user.id, "user": user.name or "?",
                                 "client": tok.client_name or tok.client_id or "", "ip": getattr(tok, "last_used_ip", None) or ""})
            before = json.dumps(self.watch.data, sort_keys=True)
            events = self.watch.tokens(rows, _now())
            if json.dumps(self.watch.data, sort_keys=True) != before:   # every 20 s: write only what changed
                self.save()
            await self.send(events)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS login watch: token check failed: %s", type(exc).__name__)


def register(hass) -> None:
    """Starts the watch and registers the administrator commands (once). After stop() it starts the watch again. Safe to call twice."""
    if hass.data.get(DATA):
        _start(hass)
        return
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.helpers.storage import Store

    hass.data[DATA] = {"runner": None, "store": Store(hass, 1, STORE_KEY), "turn": None, "unsub": None}

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/login_watch"})
    @websocket_api.async_response
    async def ws_get(hass_, connection, msg):
        runner = hass_.data[DATA]["runner"]
        connection.send_result(msg["id"], {"settings": dict(runner.watch.settings) if runner else dict(DEFAULT_SETTINGS),
                                           "active": bool(runner and runner.active)})

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/login_watch_settings", vol.Optional("enabled"): bool,
                                      vol.Optional("new_device"): bool, vol.Optional("after_failed"): bool, vol.Optional("attack"): bool})
    @websocket_api.async_response
    async def ws_set(hass_, connection, msg):
        runner = hass_.data[DATA]["runner"]
        if runner is None:
            connection.send_error(msg["id"], "not_ready", "The login watch is not running yet")
            return
        runner.watch.set_settings({k: msg[k] for k in DEFAULT_SETTINGS if k in msg})
        runner.save()
        connection.send_result(msg["id"], {"settings": dict(runner.watch.settings)})

    for cmd in (ws_get, ws_set):
        websocket_api.async_register_command(hass, cmd)

    _start(hass)


def _start(hass) -> None:
    data = hass.data[DATA]
    if data["turn"] is None:
        data["turn"] = turn = object()
        hass.async_create_task(_run(hass, data, turn))


async def _run(hass, data: dict, turn) -> None:
    from homeassistant.helpers.event import async_track_time_interval
    old = data["runner"]
    saved = {} if old else await data["store"].async_load() or {}
    if data["turn"] is not turn:
        return   # stopped in the meantime
    runner = Runner(hass, data["store"], saved)
    if old:   # a new runner: a hook of the old one that could not be taken out stays silent
        runner.watch, runner.geo = old.watch, old.geo
    data["runner"] = runner
    await runner.poll()          # the first run learns the existing refresh tokens silently
    if data["turn"] is not turn:
        return
    runner.attach()
    data["unsub"] = async_track_time_interval(hass, runner.poll, POLL)


def stop(hass) -> None:
    """JARVIS is unloaded: no timer and no hook stays behind. Safe to call twice."""
    data = hass.data.get(DATA)
    if not data:
        return
    data["turn"] = None
    unsub, data["unsub"] = data["unsub"], None
    if unsub:
        unsub()
    if data["runner"]:
        data["runner"].detach()
