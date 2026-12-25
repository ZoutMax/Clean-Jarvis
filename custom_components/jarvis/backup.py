"""One-command backup / restore of JARVIS state — memory, patterns, knowledge,
and config — so a device re-flash or migration doesn't lose it.

Everything JARVIS persists lives under the HA config dir. ``create_backup`` tars
it into ``/config/jarvis_backups/`` (download that file before re-flashing);
``restore_backup`` extracts it back into place. Both are plain, off-loop file I/O
so callers run them via ``hass.async_add_executor_job``.
"""
from __future__ import annotations

import glob
import os
import tarfile
import time

# Everything JARVIS persists, relative to the HA config dir (/config).
_STATE_PATHS = [
    "jarvis",              # DBs (knowledge/patterns/conversations/reminders), config.json, docs, json state
    "jarvis.db",           # fts5 keyword-memory fallback
    "jarvis_memory",       # ChromaDB semantic memory
    "jarvis_persona.txt",
    "jarvis_routines.yaml",
]
_BACKUP_SUBDIR = "jarvis_backups"


# jh-backup-693: JARVIS's databases keep their helper files while Home Assistant copies the config folder
_JH_WAL_TRIES = 6
_JH_HOLD_MAX_S = 3600
_jh_held: list = []
_jh_timer: list = []


def _jh_to_wal(conn) -> bool:
    """Move a database to WAL mode. It needs a moment without other users, so it is tried a few times."""
    import sqlite3
    for n in range(_JH_WAL_TRIES):
        if n:
            time.sleep(0.3)
        try:
            if str(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower() == "wal":
                return True
        except sqlite3.OperationalError:   # in use right now
            continue
    return False


def _jh_hold(config_dir: str) -> int:
    """Open one idle connection to every JARVIS database, so its -wal file stays. Returns how many are held."""
    import pathlib
    import sqlite3
    _jh_release()
    files = glob.glob(os.path.join(glob.escape(config_dir), "jarvis", "**", "*.db"), recursive=True)
    files.append(os.path.join(config_dir, "jarvis.db"))
    for path in files:
        conn = None
        try:
            with open(path, "rb") as fh:
                head = fh.read(20)
            if not head.startswith(b"SQLite format 3"):
                continue
            conn = sqlite3.connect(pathlib.Path(path).absolute().as_uri() + "?mode=rw", uri=True, timeout=5,
                                   check_same_thread=False, isolation_level=None)
            if head[18:20] != b"\x02\x02" and not _jh_to_wal(conn):   # 2 = WAL; the old mode has a -journal that comes and goes
                conn.close()
                continue
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()   # opens the -wal; no lock stays
            _jh_held.append(conn)
        except (OSError, ValueError, sqlite3.Error):
            if conn is not None:
                conn.close()
    return len(_jh_held)


def _jh_release() -> None:
    while _jh_held:
        try:
            _jh_held.pop().close()
        except Exception:  # noqa: BLE001 - closing is best effort
            pass


def _jh_stop_timer() -> None:
    while _jh_timer:
        _jh_timer.pop().cancel()


async def async_pre_backup(hass) -> None:
    """Home Assistant is about to make a backup."""
    _jh_stop_timer()
    await hass.async_add_executor_job(_jh_hold, hass.config.config_dir)
    _jh_timer.append(hass.loop.call_later(_JH_HOLD_MAX_S, lambda: hass.async_add_executor_job(_jh_release)))


async def async_post_backup(hass) -> None:
    """The backup is done (or failed)."""
    _jh_stop_timer()
    await hass.async_add_executor_job(_jh_release)


def create_backup(config_dir: str) -> str:
    """Archive all JARVIS state into a timestamped tar.gz. Returns its path."""
    bdir = os.path.join(config_dir, _BACKUP_SUBDIR)
    os.makedirs(bdir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(bdir, f"jarvis-state-{stamp}.tar.gz")
    own = not _jh_held   # a Home Assistant backup that runs now already holds them
    if own:
        _jh_hold(config_dir)
    try:
        with tarfile.open(path, "w:gz") as tar:
            for rel in _STATE_PATHS:
                full = os.path.join(config_dir, rel)
                if os.path.exists(full):
                    # a -shm is scratch memory that SQLite makes again
                    tar.add(full, arcname=rel, filter=lambda i: None if i.name.endswith("-shm") else i)
    finally:
        if own:
            _jh_release()
    return path


def restore_backup(config_dir: str, archive: str = "") -> str:
    """Restore JARVIS state from a backup archive (the latest if none named).
    Returns the archive path used. Restart HA afterwards to load it."""
    bdir = os.path.join(config_dir, _BACKUP_SUBDIR)
    if not archive:
        cands = sorted(glob.glob(os.path.join(bdir, "jarvis-state-*.tar.gz")))
        if not cands:
            raise FileNotFoundError(f"no JARVIS backups found in {bdir}")
        archive = cands[-1]
    elif not os.path.isabs(archive):
        archive = os.path.join(bdir, archive)
    if not os.path.exists(archive):
        raise FileNotFoundError(archive)
    with tarfile.open(archive, "r:gz") as tar:
        try:
            tar.extractall(config_dir, filter="data")   # py3.12+ safe extraction
        except TypeError:
            tar.extractall(config_dir)
    return archive
