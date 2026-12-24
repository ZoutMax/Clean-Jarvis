"""Clean Jarvis optional "Login protection" (step 194, jh_opt_lockout). Off by default; admin only.

Timed, growing lockouts after failed logins, a login log with a rough place per address (offline) and phone alerts to the
administrators, on top of Home Assistant's own IP ban (http: ip_ban_enabled, on by default). No configuration.yaml lines.

  * Home Assistant still decides when an address has had enough when its own login_attempts_threshold is set; when it is not
    (the default), JARVIS counts the failed logins itself (5 by default, set on the Login protection page). What happens then
    changes: instead of a permanent line in ip_bans.yaml the address gets a timed lockout (lockout_book.py says how long), kept
    in Home Assistant's own in-memory ban list, so its ban middleware refuses it as before (403), and taken out again when the
    time is up. A real login of this home is never banned for good. No restart.
  * The login page's failure step is wrapped to read the username that was tried (checked against Home Assistant's own users
    with a username and password, read each time). A good login marks the address as that login's.
  * Login log (login_audit.py): every attempt with time, username, address, place, device and result; kept 90 days by default.
    Places come from a local database file <config>/jarvis/geoip.mmdb (geoip.py); without it every place is "unknown". No
    address is ever sent anywhere.
  * Alerts: a failed login for a real account and every lockout go to the administrators' own phones (jh_notify.admin_phones),
    at most one per address per 10 minutes; never to everyone. Home Assistant's own "Banning IP address" notice (which every
    login can read) is replaced by one without the address.
  * Login protection page (sidebar, administrators only) and the admin-only websocket commands jarvis/lockouts, lockout_unlock,
    lockout_ban, lockout_temporary, login_audit and lockout_settings.

Fail safe (strict):
  * Never locked: loopback, Home Assistant's trusted proxies (a tunnel would lock everybody out at once) and the Supervisor.
  * Never lock out the last administrator from the home network: a home-network address is only locked while at least one
    active administrator with a password login did NOT log in well from that address in the last 30 days (step 653: a name
    that was only tried there does not count, anybody can type an administrator's name). An administrator cannot lock such an address by hand either. When the administrators cannot be read, a
    home-network address is not locked.
  * Fail open for the home network, closed for the rest: when JARVIS's own lockout fails while locking, a home-network address
    is not banned at all and any other address gets Home Assistant's own (permanent) ban, exactly as without JARVIS.
  * Every hook is tried on its own. When Home Assistant's IP ban is off, or another integration already changes it, JARVIS
    attaches nothing and Home Assistant's own rules apply; the page says so.
Switching the option off (or unloading JARVIS) takes every hook away and lifts JARVIS's timed lockouts; ip_bans.yaml stays.
"""
from __future__ import annotations

import hashlib
import logging
import os
import sys
from datetime import datetime, timedelta
from ipaddress import ip_address
from typing import Any, Callable

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import callback

from . import geoip, lockout_book
from .lockout_book import LockoutBook
from .login_audit import AuditLog, ordinal

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_lockout"
DATA = "jh_login_guard"
_REGISTERED = "jh_login_guard_registered"
STORE_KEY = "jarvis.login_guard"
AUDIT_KEY = "jarvis.login_audit"
GEO_FILE = ("jarvis", "geoip.mmdb")
PANEL = "jarvis-login-guard"
WEBCOMPONENT = "jarvis-login-guard-panel"
PANEL_JS = "lockout/lockout-panel.js"
STATIC = "/jarvis_panel_static/optional/"
OPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend", "optional")
NOTIFY_ID = "jarvis-lockout"
TICK = timedelta(seconds=15)
PRUNE_EVERY = timedelta(hours=1)
MAX_MINUTES = 366 * 24 * 60
MARK = "_jh_login_guard_original"
# looked up in sys.modules only (patched when Home Assistant has loaded it), never imported by JARVIS
LOGIN_FLOW = ".".join(("homeassistant", "components", "auth", "login_flow"))
WS_AUTH = "homeassistant.components.websocket_api.auth"
BAN = "homeassistant.components.http.ban"


def _ban():
    import importlib
    return importlib.import_module(BAN)


def valid_ip(value: Any) -> str:
    try:
        return str(ip_address(str(value).strip()))
    except ValueError as err:
        raise vol.Invalid("not an IP address") from err


def is_local(ip) -> bool:
    """A home-network address (private ranges, link-local, loopback, IPv6 unique-local). Never raises."""
    try:
        addr = ip_address(str(ip))
    except ValueError:
        return False
    return any(addr in net for net in geoip.HOME_NETS if net.version == addr.version)


def human(minutes: int) -> str:
    if minutes % 1440 == 0:
        days = minutes // 1440
        return "1 day" if days == 1 else "%d days" % days
    if minutes % 60 == 0:
        hours = minutes // 60
        return "1 hour" if hours == 1 else "%d hours" % hours
    return "1 minute" if minutes == 1 else "%d minutes" % minutes


def remove_from_ban_file(path: str, ip: str) -> bool:
    """Takes ip out of ip_bans.yaml (in the executor). True if it was there. An empty file is deleted, because Home Assistant
    appends new bans to it and "{}" plus a line is not valid YAML."""
    from homeassistant.config import load_yaml_config_file
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.util.file import write_utf8_file_atomic
    from homeassistant.util.yaml import dump

    if not path or not os.path.exists(path):
        return False
    try:
        bans = load_yaml_config_file(path)
    except HomeAssistantError:
        if os.path.getsize(path) == 0:
            return False
        raise
    keep, found = {}, False
    for key, info in (bans or {}).items():
        try:
            same = str(ip_address(str(key))) == ip
        except ValueError:
            same = False
        if same:
            found = True
            continue
        at = (info or {}).get("banned_at") if isinstance(info, dict) else None
        keep[str(key)] = {"banned_at": at.isoformat() if isinstance(at, datetime) else at}
    if not found:
        return False
    if keep:
        write_utf8_file_atomic(path, dump(keep))
    else:
        os.remove(path)
    return True


def short_ua(request) -> str | None:
    try:
        return request.headers.get("User-Agent")
    except Exception:  # noqa: BLE001
        return None


def _utcnow() -> datetime:
    from homeassistant.util import dt as dt_util
    return dt_util.utcnow()


class Refused(Exception):
    """An administrator's order that the fail-safe rules do not allow (the message says why)."""


class Guard:
    def __init__(self, hass, store=None, data: dict | None = None, audit_store=None, audit_data: dict | None = None,
                 geo: geoip.GeoIP | None = None, now: Callable[[], datetime] | None = None) -> None:
        self.hass = hass
        self.store = store
        self.data = data if data is not None else {}
        self.now = now or _utcnow
        self.book = LockoutBook(self.data, self.now)
        self.audit_store = audit_store
        self.audit = AuditLog(audit_data if audit_data is not None else {}, self.now)
        self.geo = geo or geoip.GeoIP(None)
        self.manager = None
        self.original_add = None
        self.hooks: list[str] = []
        self.reason = "off"
        self._undo: list[Callable[[], None]] = []
        self._pending_lock: dict[str, tuple[str, int, int]] = {}   # ip -> (kind, minutes, attempts), for the log row
        self._own: dict[str, int] = {}                             # failed logins JARVIS counts while HA's threshold is off
        self._last_prune = None

    # ---- hooks -------------------------------------------------------------------------------------------------------
    def attach(self) -> bool:
        """Wraps Home Assistant's add-ban step. False (and Home Assistant's own rules stay) when that cannot be done safely."""
        ban = _ban()
        app = getattr(getattr(self.hass, "http", None), "app", None)
        try:
            manager = app.get(ban.KEY_BAN_MANAGER) if app is not None else None
        except Exception:  # noqa: BLE001
            manager = None
        if manager is None or not hasattr(manager, "ip_bans_lookup") or not hasattr(manager, "async_add_ban"):
            self.reason = "ip_ban_off"
            _LOGGER.warning("JARVIS login protection not active: Home Assistant's IP ban is off (http: ip_ban_enabled) or changed")
            return False
        current = manager.async_add_ban
        original = getattr(current, MARK, None)
        if original is None:
            if getattr(current, "__self__", None) is not manager:   # another integration already wrapped it: hands off
                self.reason = "foreign"
                _LOGGER.warning("JARVIS login protection not active: another integration already changes Home Assistant's IP ban")
                return False
            original = current

        async def add_ban(remote_addr, *args, **kwargs):
            try:
                if await self._on_ha_ban(remote_addr):
                    return None
            except Exception:  # noqa: BLE001 - never let JARVIS's code decide by accident
                if is_local(remote_addr):   # fail open for the home network: never a ban
                    _LOGGER.exception("JARVIS login protection failed for a home-network address; it is NOT banned")
                    return None
                _LOGGER.exception("JARVIS login protection failed; Home Assistant's own permanent ban applies")
            return await original(remote_addr, *args, **kwargs)

        setattr(add_ban, MARK, original)
        manager.async_add_ban = add_ban
        self._undo.append(lambda: manager.__dict__.pop("async_add_ban", None))
        self.manager, self.original_add = manager, original
        self.hooks.append("ban")
        self._patch(LOGIN_FLOW, "process_wrong_login", self._wrap_wrong, "username")
        self._patch(LOGIN_FLOW, "process_success_login", lambda o: self._wrap_success(o, True), "login_success")
        self._patch(WS_AUTH, "process_success_login", lambda o: self._wrap_success(o, False), "websocket_success")
        self._patch(BAN, "process_wrong_login", self._wrap_probe, "probe_log")
        self._patch(WS_AUTH, "process_wrong_login", self._wrap_probe, "websocket_fail_log")
        if "username" not in self.hooks:
            _LOGGER.warning("JARVIS login protection: the username hook did not attach, so every lockout counts as a bot one")
        self.reason = "active"
        _LOGGER.info("JARVIS login protection active (%s)", ", ".join(self.hooks))
        return True

    def _patch(self, module_name: str, attr: str, factory: Callable, label: str) -> None:
        try:
            module = sys.modules.get(module_name)
            current = getattr(module, attr, None) if module else None
            if current is None:
                _LOGGER.warning("JARVIS login protection: %s.%s not found, %s hook skipped", module_name, attr, label)
                return
            original = getattr(current, MARK, current)
            wrapped = factory(original)
            setattr(wrapped, MARK, original)
            setattr(module, attr, wrapped)
        except Exception:  # noqa: BLE001 - a hook that cannot attach is skipped, the others stay
            _LOGGER.exception("JARVIS login protection: %s hook skipped", label)
            return

        def undo() -> None:
            if getattr(module, attr, None) is wrapped:
                setattr(module, attr, original)
        self._undo.append(undo)
        self.hooks.append(label)

    def detach(self) -> None:
        for undo in reversed(self._undo):
            try:
                undo()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("JARVIS login protection: undoing a hook failed")
        self._undo.clear()
        self.hooks.clear()
        try:
            self.geo.close()
        except Exception:  # noqa: BLE001
            pass
        if self.manager is not None:   # JARVIS's timed entries go; ip_bans.yaml ones stay
            for ip in self.book.active_ips():
                self.manager.ip_bans_lookup.pop(ip_address(ip), None)
        self.manager = None
        self.reason = "off"

    def _wrap_wrong(self, original):
        """The login page's failed login: who was tried, then Home Assistant counts it (and may lock), then the log row, the
        own count and the phone alert."""
        async def process_wrong_login(request, *args, **kwargs):
            seen = None
            try:
                seen = await self._note_login_failure(request)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("JARVIS login protection: could not read the failed login", exc_info=True)
            try:
                return await original(request, *args, **kwargs)
            finally:
                try:   # counted also when the username could not be read (never fewer lockouts by accident)
                    await self._count(seen[0] if seen is not None else str(ip_address(request.remote)))
                    if seen is not None:
                        await self._after_failure(request, *seen)
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("JARVIS login protection: login log or alert failed")
        return process_wrong_login

    def _wrap_probe(self, original):
        """A refused token, websocket login or other request without a username: counted and logged."""
        async def process_wrong_login(request, *args, **kwargs):
            try:
                return await original(request, *args, **kwargs)
            finally:
                try:
                    ip = str(ip_address(request.remote))
                    self.book.note_failure(ip, None, False)
                    await self._count(ip)
                    await self._after_failure(request, ip, None, "token", False)
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("JARVIS login protection: login log failed", exc_info=True)
        return process_wrong_login

    def _wrap_success(self, original, log: bool):
        def process_success_login(request, *args, **kwargs):
            try:
                ip = str(ip_address(request.remote))
                self._own.pop(ip, None)
                if self.book.note_success(ip) and self.store is not None:
                    self.store.async_delay_save(self._snapshot, 30)
                if log:   # the login page only; websocket logins with a token are not login attempts
                    self.hass.async_create_task(self._after_success(request, ip))
            except Exception:  # noqa: BLE001
                _LOGGER.debug("JARVIS login protection: could not note the good login", exc_info=True)
            return original(request, *args, **kwargs)
        return process_success_login

    # ---- counting ------------------------------------------------------------------------------------------------------
    def _ha_threshold(self) -> int:
        try:
            value = self.hass.http.app.get(_ban().KEY_LOGIN_THRESHOLD)
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else -1
        except Exception:  # noqa: BLE001
            return -1

    def threshold(self) -> int:
        ha = self._ha_threshold()
        return ha if ha >= 1 else int(self.audit.settings.get("threshold") or 5)

    async def _count(self, ip: str) -> None:
        """While Home Assistant's own threshold is not set, JARVIS counts and locks (through the same add-ban step)."""
        if self.manager is None or self._ha_threshold() >= 1 or self.book.active(ip):
            return
        self._own[ip] = self._own.get(ip, 0) + 1
        if len(self._own) > 5000:
            self._own = {ip: self._own[ip]}
        if self._own[ip] >= self.threshold():
            await self.manager.async_add_ban(ip_address(ip))

    def _counter(self) -> dict:
        """Failed logins per address that are not locked yet: Home Assistant's own count and JARVIS's."""
        out: dict = {}
        try:
            for ip, n in (self.hass.http.app.get(_ban().KEY_FAILED_LOGIN_ATTEMPTS) or {}).items():
                out[ip_address(str(ip))] = int(n or 0)
        except Exception:  # noqa: BLE001
            pass
        for ip, n in self._own.items():
            key = ip_address(ip)
            out[key] = max(out.get(key, 0), n)
        return out

    def _forget_count(self, ip) -> int:
        n = 0
        try:
            n = int((self.hass.http.app.get(_ban().KEY_FAILED_LOGIN_ATTEMPTS) or {}).pop(ip_address(str(ip)), 0) or 0)
        except Exception:  # noqa: BLE001
            pass
        return max(n, self._own.pop(str(ip_address(str(ip))), 0))

    # ---- who is who ----------------------------------------------------------------------------------------------------
    async def _users(self) -> list:
        return [u for u in await self.hass.auth.async_get_users() if u.is_active and not u.system_generated]

    @staticmethod
    def _usernames(user) -> set[str]:
        out = set()
        for cred in getattr(user, "credentials", None) or []:
            if getattr(cred, "auth_provider_type", None) == "homeassistant" and (cred.data or {}).get("username"):
                out.add(str(cred.data["username"]).strip().casefold())
        return out

    async def real_usernames(self) -> set[str]:
        """Usernames of the active, non-system users that log in with a username and password. Read each time."""
        names = set()
        for user in await self._users():
            names |= self._usernames(user)
        return names

    async def admin_usernames(self) -> set[str]:
        names = set()
        for user in await self._users():
            if user.is_admin:
                names |= self._usernames(user)
        return names

    async def last_admin_here(self, ip: str) -> bool:
        """True when locking this home-network address could leave no administrator who can log in to undo it: no active
        administrator with a password login is left that has NOT logged in well from this address (step 653: a name that was only tried
        there does not count, so a guest typing an administrator's name is still locked). Unreadable: True (fail open)."""
        try:
            admins = await self.admin_usernames()
        except Exception:  # noqa: BLE001
            _LOGGER.warning("JARVIS login protection: administrators unreadable, a home-network address is not locked")
            return True
        return not (admins - self.book.good_names_at(ip))   # step 653: only names of a login that worked, not names merely tried

    def protected(self, ip) -> bool:
        """Loopback, the trusted proxies (a tunnel) and the Supervisor are never locked: that would lock everybody out."""
        ip = ip_address(str(ip))
        if ip.is_loopback or any(ip in net for net in (getattr(getattr(self.hass, "http", None), "trusted_proxies", None) or [])):
            return True
        try:
            from homeassistant.helpers.hassio import get_supervisor_ip, is_hassio
            if is_hassio(self.hass) and str(ip) == str(get_supervisor_ip()):
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    async def spared(self, ip: str) -> str | None:
        """Why ip must never be locked, or None."""
        if self.protected(ip):
            return "proxy"
        if is_local(ip) and await self.last_admin_here(ip):
            return "last_admin"
        return None

    # ---- banning -------------------------------------------------------------------------------------------------------
    def _block(self, ip) -> None:
        ip = ip_address(str(ip))
        try:
            self.manager.ip_bans_lookup[ip] = _ban().IpBan(ip)
        except Exception:  # noqa: BLE001 - the middleware only checks "in", any value blocks
            self.manager.ip_bans_lookup[ip] = True

    async def _on_ha_ban(self, remote_addr) -> bool:
        ip = ip_address(str(remote_addr))
        attempts = self._forget_count(ip)
        why = await self.spared(str(ip))
        if why:
            _LOGGER.warning("JARVIS login protection: %s not locked (%s; %d failed attempts)", ip,
                            "the proxy, loopback or Supervisor" if why == "proxy" else
                            "home network, the last administrator's address", attempts)
            if why == "last_admin":
                self.audit.add("spared", str(ip), None, self.geo.place(str(ip)), None, "not locked: last administrator", attempts)
                self._save_audit()
                await self.alert(str(ip), "Failed logins from %s on the home network were not locked out: it is the last "
                                 "administrator's address (%d tries)" % (ip, attempts), lockout=True)
            self._replace_notice(None)   # Home Assistant's own "Banning IP address" notice would be wrong (and names the address)
            return True
        kind, minutes, until = self.book.lock(str(ip), attempts)
        self._pending_lock[str(ip)] = (kind, minutes, attempts)
        if len(self._pending_lock) > 1000:
            self._pending_lock.clear()
        self._block(ip)
        _LOGGER.warning("JARVIS login protection: %s locked for %s (%s, until %s UTC)", ip, human(minutes), kind,
                        until.strftime("%Y-%m-%d %H:%M"))
        await self.save()   # the failure hook that is running writes the log row and sends the alert (_after_failure)
        if kind == lockout_book.USER:
            text = ("Too many failed logins for a household account. That address is locked for %s and unlocks by itself. "
                    "Administrators can see and unlock it on the Login protection page." % human(minutes))
        else:
            text = ("An unknown visitor had too many failed logins and is blocked for %s. "
                    "Administrators can see it on the Login protection page." % human(minutes))
        self._replace_notice(text)
        return True

    def _replace_notice(self, text: str | None) -> None:
        """Home Assistant's own notice says the address to every login; JARVIS's says how long, without the address (None:
        only Home Assistant's goes)."""
        try:
            from homeassistant.components import persistent_notification
            from homeassistant.helpers.event import async_call_later

            @callback
            def replace(_now=None) -> None:
                persistent_notification.async_dismiss(self.hass, getattr(_ban(), "NOTIFICATION_ID_BAN", "ip-ban"))
                if text:
                    persistent_notification.async_create(self.hass, text, "Login protection", NOTIFY_ID)
            async_call_later(self.hass, 3, replace)
        except Exception:  # noqa: BLE001
            pass

    @callback
    def reapply(self, _event=None) -> None:
        """After a restart Home Assistant has loaded ip_bans.yaml; the timed lockouts that are still running go back in."""
        if self.manager is None:
            return
        self.book.expire()
        for ip in self.book.active_ips():
            self._block(ip)

    async def lockout_tick(self, _now=None) -> None:
        if self.manager is None:
            return
        now = self.now()
        if self._last_prune is None or now - self._last_prune >= PRUNE_EVERY:
            self._last_prune = now
            if self.audit.prune():
                self._save_audit()
        ended = self.book.expire()
        if not ended:
            return
        for ip in ended:
            self.manager.ip_bans_lookup.pop(ip_address(ip), None)
            self._forget_count(ip)
            _LOGGER.info("JARVIS login protection: %s unlocked, time is up", ip)
        if not self.book.active_ips():
            self._dismiss_notice()
        await self.save()

    def _dismiss_notice(self) -> None:
        try:
            from homeassistant.components import persistent_notification
            persistent_notification.async_dismiss(self.hass, NOTIFY_ID)
        except Exception:  # noqa: BLE001
            pass

    # ---- the log and alerts ----------------------------------------------------------------------------------------------
    async def _username(self, request) -> tuple[str | None, dict]:
        try:
            body = await request.json()   # aiohttp keeps the body it already read for the login flow
        except Exception:  # noqa: BLE001
            body = None
        body = body if isinstance(body, dict) else {}
        name = body.get("username")
        return (name.strip() if isinstance(name, str) and name.strip() else None), body

    async def _note_login_failure(self, request) -> tuple[str, str | None, str, bool]:
        """Returns (ip, username, result, real) for the log row."""
        ip = str(ip_address(request.remote))
        username, body = await self._username(request)
        if username:
            real = username.casefold() in await self.real_usernames()
            self.book.note_failure(ip, username, real)
            return ip, username, "wrong_password" if real else "unknown_user", real
        if "code" in body:   # the password was right, the two-factor code was not: a real account
            self.book.note_failure(ip, "(2FA code)", True)
            return ip, "(2FA code)", "wrong_code", True
        self.book.note_failure(ip, None, False)
        return ip, None, "token", False

    async def _after_success(self, request, ip: str) -> None:
        username, _ = await self._username(request)
        if username and self.book.note_success(ip, username) and self.store is not None:
            self.store.async_delay_save(self._snapshot, 30)
        place = self.geo.place(ip)
        self.audit.add("success", ip, username, place, short_ua(request))
        self._save_audit()
        if username:
            new = self.audit.new_place(username.casefold(), ip, place.get("country", ""))
            if new and self.audit.settings["alert_new_place"]:
                await self.alert(ip, "New login for '%s' from %s (%s)" % (username, self._where(ip, place), new))

    async def _after_failure(self, request, ip: str, username: str | None, result: str, real: bool) -> None:
        lock = self._pending_lock.pop(ip, None)
        attempt = lock[2] if lock else (self._counter().get(ip_address(ip), 0) or None)
        place = self.geo.place(ip)
        lock_text = human(lock[1]) if lock else None
        self.audit.add(result, ip, username, place, short_ua(request), lock_text, attempt)
        self._save_audit()
        where = self._where(ip, place)
        tries = " (%s try)" % ordinal(attempt) if attempt else ""
        if real:
            text = "Failed login for '%s' from %s%s" % (username, where, tries)
            if lock:
                text += " - locked %s" % lock_text
            await self.alert(ip, text, lockout=bool(lock))
        elif lock and self.audit.settings["alert_bot_lockouts"]:
            who = "unknown user '%s'" % username if username else "no username"
            await self.alert(ip, "Blocked a visitor from %s (%s%s) - locked %s" % (where, who, tries, lock_text), lockout=True)

    @staticmethod
    def _where(ip: str, place: dict) -> str:
        label = geoip.label(place)
        return ip if label in ("unknown", "") else "%s / %s" % (label, ip)

    async def alert(self, ip: str, text: str, lockout: bool = False) -> bool:
        """A push message to the administrators' own phones, at most one per address per 10 minutes (a lockout has its own)."""
        if not self.audit.may_alert(ip, lockout):
            return False
        try:
            from .jh_notify import admin_phones
            phones = await admin_phones(self.hass)
        except Exception:  # noqa: BLE001
            phones = []
        if not phones:
            _LOGGER.info("JARVIS login alert not sent, no administrator phone found")
            return False
        for service in phones:
            try:
                await self.hass.services.async_call("notify", service, {
                    "title": "JARVIS login", "message": text,
                    "data": {"tag": "jarvis-login-" + ip, "group": "jarvis-login"}}, blocking=False)
            except Exception:  # noqa: BLE001
                _LOGGER.warning("JARVIS login alert to %s failed", service)
        return True

    def _save_audit(self) -> None:
        if self.audit_store is not None:
            self.audit_store.async_delay_save(lambda: self.audit.data, 10)

    # ---- administrator actions -----------------------------------------------------------------------------------------
    def _check_ready(self) -> None:
        if self.manager is None:
            raise Refused("Login protection is not active (switched off, or Home Assistant's IP ban is off)")

    async def unlock(self, ip: str) -> bool:
        """Lets ip in again at once: a timed lockout and a permanent ban in ip_bans.yaml alike. No restart."""
        self._check_ready()
        ip = valid_ip(ip)
        timed = self.book.unlock(ip)
        in_memory = self.manager.ip_bans_lookup.pop(ip_address(ip), None) is not None
        in_file = await self.hass.async_add_executor_job(remove_from_ban_file, getattr(self.manager, "path", None), ip)
        self._forget_count(ip)
        _LOGGER.warning("JARVIS login protection: admin unlocked %s (timed %s, ban list %s, ip_bans.yaml %s)", ip, timed,
                        in_memory, in_file)
        if not self.book.active_ips():
            self._dismiss_notice()
        await self.save()
        return timed or in_memory or in_file

    async def ban(self, ip: str, minutes: int | None) -> None:
        """An administrator locks ip: for minutes, or permanently (None, Home Assistant's own ban in ip_bans.yaml)."""
        self._check_ready()
        ip = valid_ip(ip)
        why = await self.spared(ip)
        if why == "proxy":
            raise Refused("%s is the proxy, loopback or Supervisor; locking it would lock everybody out" % ip)
        if why == "last_admin":
            raise Refused("%s is on the home network and the last administrator's address; it is never locked" % ip)
        if minutes is None:
            self.book.unlock(ip)
            await self.original_add(ip_address(ip))
        else:
            await self.hass.async_add_executor_job(remove_from_ban_file, getattr(self.manager, "path", None), ip)
            self.book.manual(ip, minutes)
            self._block(ip)
        _LOGGER.warning("JARVIS login protection: admin locked %s %s", ip, "permanently" if minutes is None else "for " + human(minutes))
        self.audit.add("locked", ip, None, self.geo.place(ip), None, "admin: " + ("permanent" if minutes is None else human(minutes)))
        self._save_audit()
        await self.save()

    async def make_temporary(self, ip: str, minutes: int) -> None:
        """A permanent ban becomes a timed one that ends by itself."""
        await self.ban(ip, minutes)

    # ---- output --------------------------------------------------------------------------------------------------------
    def rows(self) -> list[dict]:
        """For the page: every blocked address, and the ones that are collecting failures right now."""
        out, seen = [], set()
        counter = self._counter() if self.manager else {}
        for ip, ban_entry in list((self.manager.ip_bans_lookup if self.manager else {}).items()):
            key = str(ip)
            seen.add(key)
            row = self.book.ips.get(key) or {}
            if row.get("until"):
                out.append({"ip": key, "kind": row["kind"], "until": row["until"], "since": row["locked_at"],
                            "names": row["names"], "failures": row["failures"], "level": row["level"]})
            else:
                at = getattr(ban_entry, "banned_at", None)
                out.append({"ip": key, "kind": "permanent", "until": None, "since": at.isoformat() if isinstance(at, datetime) else None,
                            "names": row.get("names", []), "failures": row.get("failures", 0), "level": row.get("level", 0)})
        for ip, pending in list(counter.items()):
            key = str(ip)
            if key not in seen and pending:
                row = self.book.ips.get(key) or {}
                seen.add(key)
                out.append({"ip": key, "kind": "watch", "until": None, "since": row.get("last"), "names": row.get("names", []),
                            "failures": row.get("failures", 0) + pending, "level": row.get("level", 0), "pending": pending,
                            "next_minutes": self.book.next_minutes(key)})
        order = {"user": 0, "manual": 1, "bot": 2, "permanent": 3, "watch": 4}
        out.sort(key=lambda r: (order.get(r["kind"], 9), r["ip"]))
        return out

    def summary(self) -> dict:
        return {"active": self.manager is not None, "reason": self.reason, "hooks": list(self.hooks),
                "threshold": self.threshold(), "ha_threshold": self._ha_threshold() >= 1,
                "user_steps": list(lockout_book.USER_STEPS), "bot_steps": list(lockout_book.BOT_STEPS),
                "rows": [dict(r, place=geoip.label(self.geo.place(r["ip"]))) for r in self.rows()],
                "settings": dict(self.audit.settings), "geo": self.geo.available}

    def _snapshot(self) -> dict:
        return {"ips": self.data["ips"], "good": self.data["good"], "good_users": self.data["good_users"]}

    async def save(self) -> None:
        if self.store is not None:
            await self.store.async_save(self._snapshot())


# ---- websocket commands (registered once; they use the current Guard in hass.data) ----------------------------------------
def _current(hass) -> Guard:
    guard = hass.data.get(DATA)
    if guard is None:
        raise Refused("Login protection is off")
    return guard


MINUTES = vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_MINUTES))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/lockouts"})
@callback
def ws_list(hass, connection, msg) -> None:
    guard = hass.data.get(DATA)
    connection.send_result(msg["id"], guard.summary() if guard else {"active": False, "reason": "off", "rows": []})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/lockout_unlock", vol.Required("ip"): valid_ip})
@websocket_api.async_response
async def ws_unlock(hass, connection, msg) -> None:
    try:
        found = await _current(hass).unlock(msg["ip"])
    except Refused as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], {"unlocked": found})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/lockout_ban", vol.Required("ip"): valid_ip,
                                  vol.Optional("minutes"): MINUTES, vol.Optional("permanent", default=False): bool})
@websocket_api.async_response
async def ws_ban(hass, connection, msg) -> None:
    try:
        await _current(hass).ban(msg["ip"], None if msg.get("permanent") else msg.get("minutes", 1440))
    except Refused as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], {"ip": msg["ip"]})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/lockout_temporary", vol.Required("ip"): valid_ip,
                                  vol.Optional("minutes", default=1440): MINUTES})
@websocket_api.async_response
async def ws_temporary(hass, connection, msg) -> None:
    try:
        await _current(hass).make_temporary(msg["ip"], msg.get("minutes", 1440))
    except Refused as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], {"ip": msg["ip"], "minutes": msg.get("minutes", 1440)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/login_audit",
                                  vol.Optional("kind", default="all"): vol.In(["all", "success", "failed"]),
                                  vol.Optional("limit", default=2000): vol.All(vol.Coerce(int), vol.Range(min=1, max=20000))})
@callback
def ws_audit(hass, connection, msg) -> None:
    guard = hass.data.get(DATA)
    if guard is None:
        connection.send_result(msg["id"], {"rows": [], "settings": {}, "geo": False})
        return
    connection.send_result(msg["id"], {"rows": guard.audit.rows(msg.get("kind", "all"), msg.get("limit", 2000)),
                                       "settings": dict(guard.audit.settings), "geo": guard.geo.available})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/lockout_settings",
                                  vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=730)),
                                  vol.Optional("threshold"): vol.All(vol.Coerce(int), vol.Range(min=2, max=50)),
                                  vol.Optional("alert_new_place"): bool, vol.Optional("alert_bot_lockouts"): bool})
@websocket_api.async_response
async def ws_settings(hass, connection, msg) -> None:
    guard = hass.data.get(DATA)
    if guard is None:
        connection.send_error(msg["id"], "failed", "Login protection is off")
        return
    try:
        settings = guard.audit.set(**{k: v for k, v in msg.items() if k in ("days", "threshold", "alert_new_place", "alert_bot_lockouts")})
    except ValueError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    guard.audit.prune()
    if guard.audit_store is not None:
        await guard.audit_store.async_save(guard.audit.data)
    connection.send_result(msg["id"], settings)


WS_COMMANDS = (ws_list, ws_unlock, ws_ban, ws_temporary, ws_audit, ws_settings)


# ---- on and off ----------------------------------------------------------------------------------------------------------
def _entry(hass):
    try:
        from .optional_pages import _entry as entry_of
        return entry_of(hass)
    except Exception:  # noqa: BLE001
        return None


def enabled(hass) -> bool:
    try:
        from . import jarvis_config
        e = _entry(hass)
        return e is not None and jarvis_config.runtime_get(hass, e, KEY, False) is True
    except Exception:  # noqa: BLE001
        return False


def panel_url() -> str:
    try:
        with open(os.path.join(OPT_DIR, PANEL_JS), "rb") as f:
            digest = hashlib.sha1(f.read()).hexdigest()[:12]
    except OSError:
        digest = "0"
    return STATIC + PANEL_JS + "?v=" + digest


async def async_start(hass) -> Guard:
    """Loads the stores, attaches the hooks (or says why not) and puts the Login protection page in the sidebar. Never raises."""
    guard = hass.data.get(DATA)
    if guard is not None:
        return guard
    from homeassistant.helpers.storage import Store
    store = Store(hass, 1, STORE_KEY, private=True)
    audit_store = Store(hass, 1, AUDIT_KEY, private=True)
    data = await store.async_load() or {}
    audit_data = await audit_store.async_load() or {}
    geo = await hass.async_add_executor_job(geoip.GeoIP, hass.config.path(*GEO_FILE))
    guard = Guard(hass, store, data, audit_store, audit_data, geo)
    hass.data[DATA] = guard
    try:
        guard.attach()
    except Exception:  # noqa: BLE001
        _LOGGER.exception("JARVIS login protection not active; Home Assistant's own IP ban rules apply")
        guard.detach()
        guard.reason = "error"
    from homeassistant.helpers.event import async_track_time_interval
    guard._unsub_tick = async_track_time_interval(hass, guard.lockout_tick, TICK)
    from homeassistant.core import CoreState
    if hass.state is CoreState.running:
        guard.reapply()
    else:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
        # Home Assistant reads ip_bans.yaml when its web server starts; the running timed lockouts go back in after that
        async def started(_event=None) -> None:   # a coroutine: runs in the event loop, never in a worker thread
            _reapply_now(hass)
        guard._unsub_start = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)
    try:
        from homeassistant.components import panel_custom
        url = await hass.async_add_executor_job(panel_url)
        await panel_custom.async_register_panel(
            hass, frontend_url_path=PANEL, webcomponent_name=WEBCOMPONENT, sidebar_title="Login protection",
            sidebar_icon="mdi:shield-lock", module_url=url, require_admin=True, config={})
        guard.panel = True
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("JARVIS login protection: the Login protection page was not added: %s", type(exc).__name__)
    return guard


@callback
def _reapply_now(hass) -> None:
    guard = hass.data.get(DATA)
    if guard is not None:
        guard.__dict__.pop("_unsub_start", None)
        guard.reapply()


def async_stop(hass) -> None:
    """Every hook away, JARVIS's timed lockouts lifted, the page out of the sidebar. ip_bans.yaml stays."""
    guard = hass.data.pop(DATA, None)
    if guard is None:
        return
    for name in ("_unsub_tick", "_unsub_start"):
        unsub = guard.__dict__.pop(name, None)
        if unsub:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
    guard.detach()
    if getattr(guard, "panel", False):
        try:
            from homeassistant.components import frontend
            frontend.async_remove_panel(hass, PANEL)
        except Exception:  # noqa: BLE001
            pass


async def async_switch(hass, on: bool) -> dict:
    if on:
        guard = await async_start(hass)
        return {"active": guard.manager is not None, "reason": guard.reason}
    async_stop(hass)
    return {"active": False, "reason": "off"}


def panel_config(hass) -> dict:
    guard = hass.data.get(DATA)
    if guard is None:
        return {"jh_lockout_status": {"state": "off"}}
    rows = [r for r in guard.rows() if r["kind"] != "watch"]
    return {"jh_lockout_status": {"state": "on", "active": guard.manager is not None, "reason": guard.reason,
                                  "locked": len(rows), "geo": guard.geo.available}}


async def async_setup(hass, entry) -> None:
    if not hass.data.get(_REGISTERED):
        hass.data[_REGISTERED] = True
        for command in WS_COMMANDS:
            websocket_api.async_register_command(hass, command)
    entry.async_on_unload(lambda: async_stop(hass))
    if enabled(hass):
        await async_start(hass)
