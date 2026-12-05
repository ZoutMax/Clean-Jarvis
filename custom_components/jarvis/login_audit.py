"""Clean Jarvis login protection (step 194): the login log and the phone-alert rules. Plain Python with no Home Assistant
imports, so it is tested with a fake clock.

One row per login attempt on the login page (good or not), per refused token or probe, and per lockout:
time, username tried, address, rough place (geoip.py, offline), device (from the User-Agent), result, lockout applied.
Kept `days` days (default 90, set on the Login protection page) and at most MAX_ROWS rows. Admin-only: it is stored in a
private .storage file and only read through admin-only websocket commands.

Results: "success", "wrong_password" (a real username), "wrong_code" (two-factor code), "unknown_user",
"token" (no username: a bad or old token, or a probe), "locked" (a lockout started; the row says how long),
"spared" (enough failures, but never locked: the last administrator's home-network address).
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Callable

DEFAULT_DAYS = 90
MIN_DAYS, MAX_DAYS = 1, 730
MAX_ROWS = 20000
ALERT_GAP = timedelta(minutes=10)
FAILED = ("wrong_password", "wrong_code", "unknown_user", "token", "locked", "spared")
MIN_THRESHOLD, MAX_THRESHOLD = 2, 50
# threshold: failed logins before a lockout, used only while Home Assistant's own login_attempts_threshold is not set
DEFAULT_SETTINGS = {"days": DEFAULT_DAYS, "alert_new_place": False, "alert_bot_lockouts": True, "threshold": 5}


def device(user_agent: str | None) -> str:
    """'Chrome on Windows', 'Home Assistant app on Android', 'curl', or 'unknown'. Short, for the table and alerts."""
    ua = (user_agent or "").strip()
    if not ua:
        return "unknown"
    low = ua.lower()
    if low.startswith("home assistant/") or "homeassistant/" in low or "home%20assistant" in low:
        app = "Home Assistant app"
    elif "edg/" in low or "edga/" in low or "edgios/" in low:
        app = "Edge"
    elif "opr/" in low or "opera" in low:
        app = "Opera"
    elif "samsungbrowser/" in low:
        app = "Samsung Internet"
    elif "firefox/" in low or "fxios/" in low:
        app = "Firefox"
    elif "chrome/" in low or "crios/" in low:
        app = "Chrome"
    elif "safari/" in low and "version/" in low:
        app = "Safari"
    elif re.match(r"^(curl|wget|python|go-http-client|okhttp|java|aiohttp|axios|node|libwww|scrapy|httpx)", low):
        return re.split(r"[/ ]", ua, maxsplit=1)[0][:40]
    elif "bot" in low or "crawl" in low or "spider" in low:
        m = re.search(r"([A-Za-z0-9_.-]*(?:bot|crawler|spider)[A-Za-z0-9_./-]*)", ua, re.I)
        return (m.group(1) if m else "bot")[:40]
    else:
        app = ""
    if "android" in low:
        osn = "Android"
    elif "iphone" in low or "ipad" in low or "ios" in low:
        osn = "iOS"
    elif "windows" in low:
        osn = "Windows"
    elif "mac os" in low or "macintosh" in low:
        osn = "macOS"
    elif "cros" in low:
        osn = "ChromeOS"
    elif "linux" in low:
        osn = "Linux"
    else:
        osn = ""
    if app and osn:
        return "%s on %s" % (app, osn)
    return app or osn or ua[:40]


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "%d%s" % (n, suffix)


class AuditLog:
    """data = {"rows": [...], "settings": {...}, "seen": {username: {"ips": [...], "countries": [...]}}}."""

    def __init__(self, data: dict, now: Callable[[], datetime]) -> None:
        self.data = data
        data.setdefault("rows", [])
        data.setdefault("seen", {})
        settings = data.setdefault("settings", {})
        for key, value in DEFAULT_SETTINGS.items():
            settings.setdefault(key, value)
        self.now = now
        self.last_alert: dict[tuple[str, str], datetime] = {}   # not saved: a restart may repeat one alert

    @property
    def settings(self) -> dict:
        return self.data["settings"]

    def add(self, result: str, ip: str, username: str | None = None, place: dict | None = None,
            user_agent: str | None = None, lockout: str | None = None, attempt: int | None = None) -> dict:
        place = place or {}
        row = {"t": self.now().isoformat(), "result": result, "ip": ip, "user": (username or "")[:64] or None,
               "country": place.get("country", ""), "place": ", ".join(p for p in (place.get("city"), place.get("country_name")) if p) or "unknown",
               "device": device(user_agent), "ua": (user_agent or "")[:300], "lockout": lockout, "attempt": attempt}
        self.data["rows"].append(row)
        if len(self.data["rows"]) > MAX_ROWS:
            del self.data["rows"][:len(self.data["rows"]) - MAX_ROWS]
        return row

    def prune(self) -> int:
        """Drops rows older than the kept days. Returns how many went."""
        cutoff = (self.now() - timedelta(days=self.settings["days"])).isoformat()
        rows = self.data["rows"]
        keep = [r for r in rows if r["t"] >= cutoff]
        gone = len(rows) - len(keep)
        if gone:
            self.data["rows"] = keep
        return gone

    def rows(self, kind: str = "all", limit: int = 5000) -> list[dict]:
        rows = self.data["rows"]
        if kind == "success":
            rows = [r for r in rows if r["result"] == "success"]
        elif kind == "failed":
            rows = [r for r in rows if r["result"] in FAILED]
        return list(reversed(rows[-limit:]))

    def set(self, **changes) -> dict:
        if "days" in changes:
            days = int(changes["days"])
            if not MIN_DAYS <= days <= MAX_DAYS:
                raise ValueError("days must be %d to %d" % (MIN_DAYS, MAX_DAYS))
            self.settings["days"] = days
        if "threshold" in changes:
            n = int(changes["threshold"])
            if not MIN_THRESHOLD <= n <= MAX_THRESHOLD:
                raise ValueError("failed logins must be %d to %d" % (MIN_THRESHOLD, MAX_THRESHOLD))
            self.settings["threshold"] = n
        for key in ("alert_new_place", "alert_bot_lockouts"):
            if key in changes:
                self.settings[key] = bool(changes[key])
        return dict(self.settings)

    def new_place(self, username: str, ip: str, country: str) -> str | None:
        """Remembers where username logged in from. Returns "new address" / "new country" the first time, else None.
        The very first login of a user only teaches."""
        seen = self.data["seen"].setdefault(username, {"ips": [], "countries": []})
        first = not seen["ips"]
        what = None
        if country and country not in seen["countries"]:
            seen["countries"].append(country)
            what = "new country"
        if ip not in seen["ips"]:
            seen["ips"] = (seen["ips"] + [ip])[-50:]
            what = what or "new address"
        return None if first else what

    def may_alert(self, ip: str, lockout: bool) -> bool:
        """At most one phone alert per address per 10 minutes; a lockout has its own 10 minutes, so a lockout right after
        an alert about the first wrong password still comes through."""
        key = (ip, "lock" if lockout else "fail")
        now = self.now()
        last = self.last_alert.get(key)
        if last and now - last < ALERT_GAP:
            return False
        if not lockout:
            other = self.last_alert.get((ip, "lock"))
            if other and now - other < ALERT_GAP:
                return False
        self.last_alert[key] = now
        if len(self.last_alert) > 5000:
            self.last_alert = {k: v for k, v in self.last_alert.items() if now - v < ALERT_GAP}
        return True
