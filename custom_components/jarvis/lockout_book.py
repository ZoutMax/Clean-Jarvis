"""Clean Jarvis login protection (step 194): which addresses are locked, why, and until when. Plain Python with no Home Assistant
imports, so it is tested with a fake clock. login_guard.py connects it to Home Assistant's IP ban.

The rule: a real login of this home is never banned for good; its lockout is timed and grows.
- "user": the failed logins named a real Home Assistant login (a username with a password), or came from an address where a
  real login succeeded during the last GOOD_FOR. Locked USER_STEPS minutes: 1, 5, 15, 60, 240, then 1440 (24 h) each time,
  never permanent. Back to the first step after a good login from there, or after USER_QUIET without failures.
- "bot": unknown usernames, bad or old tokens, probes. Locked BOT_STEPS: 1 h, 24 h, 7 days, then 30 days each time. Back to
  the first step after BOT_QUIET without failures. Also timed: a phone or office address changes hands, and a permanent ban
  would one day lock out a real user.
- "manual": an administrator locked it on the Login protection page, for as long as they chose.
A permanent ban stays Home Assistant's own (ip_bans.yaml) and only an administrator makes a new one.
Who logged in where (good_users) is kept so the guard can tell an administrator's own address (see login_guard.py).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

USER_STEPS = (1, 5, 15, 60, 240, 1440)          # minutes
BOT_STEPS = (60, 1440, 10080, 43200)            # minutes
USER_QUIET = timedelta(hours=24)
BOT_QUIET = timedelta(days=30)
GOOD_FOR = timedelta(days=30)                   # an address a real login used counts as that login's this long
FORGET = timedelta(days=45)                     # unlocked rows without activity are dropped after this
MAX_NAMES, NAME_LEN = 5, 64
USER, BOT, MANUAL = "user", "bot", "manual"


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def steps_for(kind: str) -> tuple[int, ...]:
    return USER_STEPS if kind == USER else BOT_STEPS


class LockoutBook:
    """data = {"ips": {ip: row}, "good": {ip: iso time of the last good login}, "good_users": {ip: [usernames]}}, saved as is
    by the caller."""

    def __init__(self, data: dict, now: Callable[[], datetime]) -> None:
        self.data = data
        data.setdefault("ips", {})
        data.setdefault("good", {})
        data.setdefault("good_users", {})
        self.now = now

    @property
    def ips(self) -> dict:
        return self.data["ips"]

    def _row(self, ip: str) -> dict:
        return self.ips.setdefault(ip, {"kind": None, "level": 0, "until": None, "locked_at": None, "failures": 0,
                                        "names": [], "real": False, "last": None})

    def active(self, ip: str) -> bool:
        row = self.ips.get(ip)
        return bool(row and row["until"] and _dt(row["until"]) > self.now())

    def active_ips(self) -> list[str]:
        return [ip for ip in self.ips if self.active(ip)]

    def is_good(self, ip: str) -> bool:
        seen = _dt(self.data["good"].get(ip))
        return bool(seen and self.now() - seen < GOOD_FOR)

    def names_at(self, ip: str) -> set[str]:
        """Every username (case folded) seen at ip: tried in failed logins, or logged in well during GOOD_FOR."""
        row = self.ips.get(ip) or {}
        names = {str(n).casefold() for n in row.get("names", []) if n}
        if self.is_good(ip):
            names |= {str(n).casefold() for n in self.data["good_users"].get(ip, []) if n}
        return names

    def good_names_at(self, ip: str) -> set[str]:
        """Usernames (case folded) that really logged in at ip during GOOD_FOR. A name that was only typed in a failed login is
        never in here (step 653): anybody on the home network can type an administrator's name."""
        if not self.is_good(ip):
            return set()
        return {str(n).casefold() for n in self.data["good_users"].get(ip, []) if n}

    def note_failure(self, ip: str, username: str | None, real: bool) -> None:
        """A failed login from the login page. username as typed (None when the form had none)."""
        row = self._row(ip)
        if "quiet_from" not in row:   # first failure since the last lockout: the quiet time is measured up to here
            row["quiet_from"] = self._last_activity(row)
        if username:
            name = str(username)[:NAME_LEN]
            row["names"] = ([n for n in row["names"] if n != name] + [name])[-MAX_NAMES:]
        if real:
            row["real"] = True
        row["last"] = self.now().isoformat()

    def note_success(self, ip: str, username: str | None = None) -> bool:
        """A good login. Remembers the address as a real login's and forgives its earlier failures. True if anything changed
        that is worth saving (the good time is saved at most once an hour per address)."""
        now = self.now()
        seen = _dt(self.data["good"].get(ip))
        changed = not seen or now - seen >= timedelta(hours=1)
        if changed:
            self.data["good"][ip] = now.isoformat()
        if username:
            name = str(username)[:NAME_LEN]
            users = self.data["good_users"].get(ip, [])
            if name not in users:
                self.data["good_users"][ip] = (users + [name])[-MAX_NAMES:]
                changed = True
        if ip in self.ips and not self.active(ip):
            del self.ips[ip]
            changed = True
        return changed

    def _kind(self, ip: str, row: dict) -> str:
        return USER if row.get("real") or self.is_good(ip) else BOT

    @staticmethod
    def _last_activity(row: dict) -> str | None:
        times = [t for t in (_dt(row.get("last")), _dt(row.get("until"))) if t]
        return max(times).isoformat() if times else None

    def _level(self, row: dict, kind: str) -> int:
        """The step the next lockout uses: back to the first after a quiet time (failures and the end of a lockout count)."""
        last = _dt(row["quiet_from"]) if "quiet_from" in row else _dt(self._last_activity(row))
        if last and self.now() - last >= (USER_QUIET if kind == USER else BOT_QUIET):
            return 0
        return row.get("level", 0)

    def lock(self, ip: str, attempts: int = 0) -> tuple[str, int, datetime]:
        """Enough failures from ip to lock it. Returns (kind, minutes, until)."""
        now = self.now()
        row = self._row(ip)
        kind = self._kind(ip, row)
        row["level"] = self._level(row, kind)
        steps = steps_for(kind)
        minutes = steps[min(row["level"], len(steps) - 1)]
        until = now + timedelta(minutes=minutes)
        row.update(kind=kind, level=row["level"] + 1, until=until.isoformat(), locked_at=now.isoformat(),
                   failures=row["failures"] + max(0, int(attempts)), real=False, last=now.isoformat())
        row.pop("quiet_from", None)
        return kind, minutes, until

    def manual(self, ip: str, minutes: int) -> datetime:
        now = self.now()
        until = now + timedelta(minutes=minutes)
        self._row(ip).update(kind=MANUAL, until=until.isoformat(), locked_at=now.isoformat(), last=now.isoformat())
        return until

    def unlock(self, ip: str) -> bool:
        """An administrator lets ip in again and forgives it: the next lockout starts at the first step. True if it was locked."""
        was = self.active(ip)
        self.ips.pop(ip, None)
        return was

    def expire(self) -> list[str]:
        """Ends the lockouts whose time is up and returns their addresses. The row stays for the growing steps; old rows and
        old good logins are dropped."""
        now = self.now()
        ended = []
        for ip, row in list(self.ips.items()):
            until = _dt(row["until"])
            if until and until <= now:
                row["last"] = self._last_activity(row)   # the end of a lockout counts as activity for the quiet time
                row["until"] = None
                ended.append(ip)
            if not row["until"]:
                last = max([t for t in (_dt(row["last"]), until) if t], default=None)
                if last is None or now - last >= FORGET:
                    del self.ips[ip]
        for ip, seen in list(self.data["good"].items()):
            if now - _dt(seen) >= GOOD_FOR:
                del self.data["good"][ip]
                self.data["good_users"].pop(ip, None)
        for ip in [i for i in self.data["good_users"] if i not in self.data["good"]]:
            del self.data["good_users"][ip]
        return ended

    def next_minutes(self, ip: str) -> int:
        """How long the next lockout of ip would be, for the admin page."""
        row = self.ips.get(ip) or {}
        kind = USER if row.get("kind") == USER else self._kind(ip, row)   # like the last lockout unless told otherwise
        steps = steps_for(kind)
        return steps[min(self._level(row, kind), len(steps) - 1)]
