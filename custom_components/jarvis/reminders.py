"""
JARVIS — Context-aware reminders.

Unlike phone alarms, JARVIS reminders:
  - Check presence before speaking (silent if nobody's home)
  - Respect quiet hours (don't speak 22:00 - 07:00 by default)
  - Can be acknowledged ("got it, Jarvis") to self-silence
  - Persist across HA restarts (stored in SQLite)
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, time, timezone
from pathlib import Path
from time import monotonic
from typing import Optional

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers.event import async_track_time_interval
from datetime import timedelta
try:   # jh-r23-tz (step 165, review round 23 #8): reminder times are the household's
    from .const import jh_local_now as _jh_tz_now
except ImportError:   # a stubbed const (tests): the process clock
    _jh_tz_now = datetime.now

from .presence import get_presence_summary
from .paths import config_path
from .sqlite_utils import ClosingConnection
from .tts_helper import async_announce

_LOGGER = logging.getLogger(__name__)

DB_PATH = config_path("jarvis", "reminders.db")
QUIET_START = time(22, 0)
QUIET_END   = time(7, 0)
# jh-late-910: no longer spoken, but sent once as missed: an hour after the first attempt no speaker took, and in any case 12 hours after
# its time (longer than the quiet hours, so a reminder of the evening is still spoken in the morning)
LATE_TRYING = timedelta(hours=1)
LATE_AT_ALL = timedelta(hours=12)

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created     TEXT NOT NULL,
    label       TEXT NOT NULL,
    trigger_at  TEXT NOT NULL,  -- ISO timestamp
    repeat      TEXT,            -- 'daily', 'weekly:MON', etc. (optional)
    require_home   INTEGER NOT NULL DEFAULT 1,  -- 1 = only fire when someone home
    respect_quiet  INTEGER NOT NULL DEFAULT 1,  -- 1 = skip during quiet hours
    acknowledged   INTEGER NOT NULL DEFAULT 0,
    last_fired     TEXT
);
CREATE INDEX IF NOT EXISTS idx_trigger_at ON reminders(trigger_at);
"""


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), factory=ClosingConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        have = {r[1] for r in conn.execute("PRAGMA table_info(reminders)")}
        for column in ("user_id", "tried_at"):   # who asked (empty: not known); the first attempt that no speaker took
            if column not in have:
                try:
                    conn.execute("ALTER TABLE reminders ADD COLUMN %s TEXT" % column)
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
        conn.commit()
        return conn
    except Exception:
        conn.close()
        raise


def _local(when: datetime) -> datetime:
    """jh-reminder-794: a time with an offset as the home's wall-clock time, the form the reminders are kept in."""
    if when.tzinfo is None:
        return when
    try:
        from .const import jh_ha_zone
        zone = jh_ha_zone()
    except ImportError:   # a stubbed const (tests)
        zone = None
    return when.astimezone(zone).replace(tzinfo=None)


def _in_quiet_hours(now: Optional[datetime] = None) -> bool:
    now = now or _jh_tz_now()
    t = now.time()
    if QUIET_START < QUIET_END:
        return QUIET_START <= t <= QUIET_END
    return t >= QUIET_START or t <= QUIET_END


def add_reminder(
    label: str,
    trigger_at: datetime,
    repeat: Optional[str] = None,
    require_home: bool = True,
    respect_quiet: bool = True,
    user_id: str = "",
) -> int:
    """Insert a reminder. Returns the new row's id."""
    trigger_at = _local(trigger_at)
    try:
        with _connect() as conn:
            cur = conn.execute(
                """INSERT INTO reminders (created, label, trigger_at, repeat,
                                          require_home, respect_quiet, user_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (datetime.now(timezone.utc).replace(tzinfo=None).isoformat(), label, trigger_at.isoformat(),
                 repeat, 1 if require_home else 0, 1 if respect_quiet else 0, user_id or ""),
            )
            return cur.lastrowid
    except Exception as exc:
        _LOGGER.warning("JARVIS: reminder insert failed: %s", exc)
        return -1


def acknowledge_reminder(reminder_id: int) -> bool:
    try:
        with _connect() as conn:
            conn.execute(
                "UPDATE reminders SET acknowledged = 1 WHERE id = ?", (reminder_id,)
            )
        return True
    except Exception:
        return False


def get_due_reminders(now: Optional[datetime] = None) -> list[dict]:
    """Return all reminders whose trigger time has passed and not yet fired."""
    now = now or _jh_tz_now()
    try:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM reminders WHERE acknowledged = 0 ORDER BY id"
            ).fetchall()
        due = []
        for r in rows:   # compared as times: an older row may hold an offset
            try:
                at = _local(datetime.fromisoformat(r["trigger_at"]))
                fired = _local(datetime.fromisoformat(r["last_fired"])) if r["last_fired"] else None
            except ValueError:
                continue
            if at <= now and (fired is None or fired < at):
                due.append(dict(r))
        return due
    except Exception as exc:
        _LOGGER.warning("JARVIS: reminder read error: %s", exc)
        return []


def mark_fired(reminder_id: int):
    try:
        with _connect() as conn:
            conn.execute(
                "UPDATE reminders SET last_fired = ? WHERE id = ?",
                (_jh_tz_now().isoformat(), reminder_id),
            )
    except Exception as exc:
        _LOGGER.debug("JARVIS: mark_fired error: %s", exc)


def _note_tried(reminder_id: int) -> None:
    """Remember the first attempt that no speaker took, also over a restart."""
    try:
        from .const import jh_stamp_epoch
        with _connect() as conn:
            conn.execute("UPDATE reminders SET tried_at = ? WHERE id = ? AND tried_at IS NULL",
                         (datetime.fromtimestamp(jh_stamp_epoch(_jh_tz_now()), timezone.utc).isoformat(), reminder_id))   # jh-triedutc-919
    except Exception as exc:
        _LOGGER.debug("JARVIS: reminder attempt not noted: %s", exc)


def _too_late(reminder: dict, now: Optional[datetime] = None) -> bool:
    from .const import jh_stamp_epoch   # a time without a zone is the home's own clock (the trigger, an older attempt)
    now = jh_stamp_epoch(now or _jh_tz_now())
    for key, limit in (("trigger_at", LATE_AT_ALL), ("tried_at", LATE_TRYING)):
        try:
            if reminder.get(key) and now - jh_stamp_epoch(reminder[key]) >= limit.total_seconds():
                return True
        except ValueError:
            continue
    return False


def _advance_repeating(reminder: dict) -> None:
    """If a reminder has 'repeat', advance its trigger_at to the next occurrence."""
    repeat = reminder.get("repeat")
    if not repeat:
        return
    try:
        current = datetime.fromisoformat(reminder["trigger_at"])
        if repeat == "daily":
            next_time = current + timedelta(days=1)
        elif repeat == "weekly":
            next_time = current + timedelta(days=7)
        elif repeat == "hourly":
            next_time = current + timedelta(hours=1)
        else:
            return
        # jh-clean-703: an overdue reminder skips the missed turns (one period only was still in the past: it fired every tick)
        step = next_time - current
        now = datetime.now(next_time.tzinfo) if next_time.tzinfo else _jh_tz_now()
        while next_time <= now:
            next_time += step
        with _connect() as conn:
            conn.execute(
                "UPDATE reminders SET trigger_at = ?, last_fired = NULL, tried_at = NULL WHERE id = ?",
                (next_time.isoformat(), reminder["id"]),
            )
    except Exception as exc:
        _LOGGER.debug("JARVIS: advance_repeating error: %s", exc)


class ReminderWatcher:
    """Periodic task that fires due reminders via TTS."""

    def __init__(
        self,
        hass: HomeAssistant,
        honorific_getter,
        tts_getter,
        speakers_getter,
    ):
        self.hass = hass
        self._honorific_getter = honorific_getter
        self._tts_getter = tts_getter
        self._speakers_getter = speakers_getter
        self._unsub = None
        self._handed: set = set()   # sent as missed: once, also when the database cannot be written
        self._retry_at: dict[int, float] = {}   # reminders no speaker took: when to try again

    async def async_start(self) -> None:
        self._unsub = async_track_time_interval(
            self.hass, self._check, timedelta(seconds=30)
        )
        _LOGGER.info("JARVIS reminders active.")

    async def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _check(self, now) -> None:
        self.hass.async_create_task(self._check_async())

    async def _check_async(self) -> None:
        due = await self.hass.async_add_executor_job(get_due_reminders)
        if not due:
            return

        honorific = self._honorific_getter()
        tts_entity = self._tts_getter()
        speakers = self._speakers_getter()

        presence = get_presence_summary(self.hass)

        for reminder in due:
            # Skip if quiet hours and respect_quiet
            if reminder.get("respect_quiet") and _in_quiet_hours():
                _LOGGER.debug("JARVIS reminder '%s' deferred (quiet hours)", reminder["label"])
                continue
            if _too_late(reminder):
                await self._missed(reminder)
                self._retry_at.pop(reminder["id"], None)
                await self.hass.async_add_executor_job(mark_fired, reminder["id"])
                await self.hass.async_add_executor_job(_advance_repeating, reminder)
                continue
            # Skip if require_home and nobody's home
            if reminder.get("require_home") and not presence.get("anyone_home"):
                _LOGGER.debug("JARVIS reminder '%s' deferred (nobody home)", reminder["label"])
                continue

            rid = reminder["id"]
            if monotonic() < self._retry_at.get(rid, 0):
                continue
            text = f"{honorific}, reminder: {reminder['label']}."
            if await async_announce(self.hass, text, tts_entity, speakers) is False:
                if rid not in self._retry_at:
                    _LOGGER.warning("JARVIS: reminder %s could not be spoken; it is tried again every 5 minutes", rid)
                self._retry_at[rid] = monotonic() + 300
                await self.hass.async_add_executor_job(_note_tried, rid)
                continue
            self._retry_at.pop(rid, None)
            await self.hass.async_add_executor_job(mark_fired, reminder["id"])
            await self.hass.async_add_executor_job(_advance_repeating, reminder)


    async def _missed(self, reminder: dict) -> None:
        """Too late to speak: to the phone of the person who asked for it, without one (or when nobody knows who) as household info."""
        key = (reminder["id"], reminder["trigger_at"])
        if key in self._handed:
            return
        self._handed.add(key)
        at = _local(datetime.fromisoformat(reminder["trigger_at"]))
        payload = {"title": "JARVIS", "message": f"Missed reminder: {reminder['label']} (it was due {at:%Y-%m-%d %H:%M})."}
        tag = "reminder_%s" % reminder["id"]
        try:
            from . import notify_routing
            if reminder.get("user_id") and await notify_routing.to_asker(self.hass, reminder["user_id"], payload):
                return
            # it was going to be spoken in the rooms, so the household may read it
            if not await notify_routing.route_info(self.hass, payload, tag=tag):
                await notify_routing.to_bell(self.hass, payload, tag)
        except Exception as exc:
            _LOGGER.warning("JARVIS: missed reminder %s could not be sent: %s", reminder["id"], type(exc).__name__)


# Service handlers

async def async_add_reminder_service(
    hass: HomeAssistant,
    call: ServiceCall,
    honorific: str,
    tts_entity: str | None,
    speakers: list[str],
) -> dict:
    """Service: jarvis.add_reminder"""
    label = call.data["label"]
    trigger_str = call.data["trigger_at"]
    repeat = call.data.get("repeat")
    require_home = call.data.get("require_home", True)
    respect_quiet = call.data.get("respect_quiet", True)

    try:
        trigger_at = datetime.fromisoformat(trigger_str)
    except ValueError:
        return {"success": False, "error": "invalid_datetime"}

    rid = await hass.async_add_executor_job(
        add_reminder, label, trigger_at, repeat, require_home, respect_quiet,
        getattr(getattr(call, "context", None), "user_id", None) or "",
    )
    if rid < 0:
        return {"success": False, "error": "db_error"}

    await async_announce(
        hass,
        f"Reminder saved, {honorific}. I'll let you know.",
        tts_entity, speakers,
    )
    return {"success": True, "reminder_id": rid}
