"""The chat database: one SQLite file plus a photo folder in <config>/household_chat.

Every method here blocks: call it in the executor. Message text is never logged.
"""
from __future__ import annotations

import os
import secrets
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conv TEXT NOT NULL,
  sender TEXT NOT NULL,
  ts REAL NOT NULL,
  kind TEXT NOT NULL DEFAULT 'text',
  text TEXT NOT NULL DEFAULT '',
  photo TEXT,
  deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conv, id);
CREATE TABLE IF NOT EXISTS marks(
  conv TEXT NOT NULL,
  user TEXT NOT NULL,
  delivered INTEGER NOT NULL DEFAULT 0,
  read INTEGER NOT NULL DEFAULT 0,
  cleared INTEGER NOT NULL DEFAULT 0,
  muted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(conv, user)
);
CREATE TABLE IF NOT EXISTS reactions(
  msg INTEGER NOT NULL,
  user TEXT NOT NULL,
  emoji TEXT NOT NULL,
  PRIMARY KEY(msg, user)
);
CREATE TABLE IF NOT EXISTS hidden(
  user TEXT NOT NULL,
  msg INTEGER NOT NULL,
  PRIMARY KEY(user, msg)
);
CREATE TABLE IF NOT EXISTS people(
  user TEXT PRIMARY KEY,
  hide_online INTEGER NOT NULL DEFAULT 0,
  last_seen REAL
);
CREATE TABLE IF NOT EXISTS mark_log(
  conv TEXT NOT NULL,
  user TEXT NOT NULL,
  kind TEXT NOT NULL,
  pos INTEGER NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS mark_log_idx ON mark_log(conv, user, kind, pos);
CREATE TABLE IF NOT EXISTS media(
  id TEXT PRIMARY KEY,
  conv TEXT NOT NULL,
  owner TEXT NOT NULL,
  mime TEXT NOT NULL,
  ts REAL NOT NULL,
  msg INTEGER
);
"""

EDIT_WINDOW = 15 * 60   # seconds in which a sender can still edit a message, as in WhatsApp
REACTIONS = ("\U0001F44D", "\u2764\ufe0f", "\U0001F602", "\U0001F62E", "\U0001F622", "\U0001F64F")
MIME_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
            "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a", "video/webm": "vwebm", "video/mp4": "mp4",
            "video/quicktime": "mov", "application/octet-stream": "bin"}
ATTACH_KINDS = ("voice", "video", "file")   # step 558: a message can carry one of these instead of a photo
UNSENT_PHOTO_DAYS = 1
PART_FILE_AGE = 3600     # a partial upload file older than this (seconds) at start belongs to a lost upload


def sniff(data: bytes) -> str | None:
    """The picture type from the first bytes, or None when it is not a picture we accept."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def sniff_attach(kind: str, head: bytes) -> str | None:
    """Step 558: the stored type of a voice message, video or file from its first bytes, or None when a voice message or video
    is not a recording we know. Any other file is kept as opaque bytes (served as a download, never opened by the page)."""
    if kind == "file":
        return "application/octet-stream"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm" if kind == "voice" else "video/webm"
    if kind == "voice" and head[:4] == b"OggS":
        return "audio/ogg"
    if head[4:8] == b"ftyp":
        if kind == "voice":
            return "audio/mp4"
        return "video/quicktime" if head[8:12] == b"qt  " else "video/mp4"
    return None


def _msg(row) -> dict:
    return {"id": row["id"], "conv": row["conv"], "sender": row["sender"], "ts": row["ts"], "kind": row["kind"],
            "text": row["text"], "photo": row["photo"], "deleted": bool(row["deleted"]), "reply_to": row["reply_to"],
            "edited": row["edited"], "fwd": bool(row["fwd"]), "reactions": {}, "attach": None, "_attach_id": row["attach"],
            "ref": row["ref"]}   # step 716: the proposal a message of kind "proposal" is about


def _snippet(row) -> dict | None:
    """What a reply shows of the message it answers."""
    if row is None:
        return None
    return {"id": row["id"], "sender": row["sender"], "text": (row["text"] or "")[:160], "photo": bool(row["photo"]),
            "deleted": bool(row["deleted"]), "kind": row["kind"]}


class ChatStore:
    def __init__(self, folder: str):
        self.folder = folder
        self.db_path = os.path.join(folder, "chat.db")
        self.media_dir = os.path.join(folder, "media")
        self._lock = threading.Lock()

    # ---- plumbing
    def _run(self, fn):
        with self._lock:
            db = sqlite3.connect(self.db_path, timeout=15)
            db.row_factory = sqlite3.Row
            try:
                out = fn(db)
                db.commit()
                return out
            finally:
                db.close()

    def media_path(self, media_id: str, mime: str) -> str:
        return os.path.join(self.media_dir, "%s.%s" % (media_id, MIME_EXT[mime]))

    def _unlink(self, media_id: str, mime: str) -> None:
        try:
            os.remove(self.media_path(media_id, mime))
        except (OSError, KeyError):
            pass

    @staticmethod
    def _quote_hidden(db, conv: str, reply_to: int, reader: str | None) -> bool:
        """True when the quoted message must not be shown: for a reader, from before their join or clear mark or deleted for
        them; for a message sent to every member, from before anyone's mark (review 2026-11-15)."""
        if reader:
            m = db.execute("SELECT cleared FROM marks WHERE conv = ? AND user = ?", (conv, reader)).fetchone()
            if m and reply_to <= m["cleared"]:
                return True
            return db.execute("SELECT 1 FROM hidden WHERE user = ? AND msg = ?", (reader, reply_to)).fetchone() is not None
        top = db.execute("SELECT COALESCE(MAX(cleared), 0) FROM marks WHERE conv = ?", (conv,)).fetchone()[0]
        return reply_to <= top

    @staticmethod
    def _dress(db, rows, reader: str | None = None) -> list[dict]:
        out = [_msg(r) for r in rows]
        for m in out:   # step 558: voice message, video or file (the page gets its id, kind, name, size, length)
            aid = m.pop("_attach_id")
            if aid and not m["deleted"]:
                a = db.execute("SELECT kind, name, size, secs FROM media WHERE id = ?", (aid,)).fetchone()
                if a:
                    m["attach"] = {"id": aid, "kind": a["kind"], "name": a["name"] or "", "size": a["size"] or 0,
                                   "secs": a["secs"] or 0}
        ids = [m["id"] for m in out]
        if ids:
            marks = ",".join("?" * len(ids))
            for r in db.execute("SELECT msg, user, emoji FROM reactions WHERE msg IN (%s)" % marks, ids):
                next(m for m in out if m["id"] == r["msg"])["reactions"][r["user"]] = r["emoji"]
            for m in out:
                if m["reply_to"]:
                    if ChatStore._quote_hidden(db, m["conv"], m["reply_to"], reader):
                        m["reply"] = {"id": m["reply_to"], "sender": None, "text": "", "photo": False, "deleted": False,
                                      "kind": "text", "unavailable": True}
                    else:
                        q = db.execute("SELECT * FROM messages WHERE id = ?", (m["reply_to"],)).fetchone()
                        m["reply"] = _snippet(q)
                        if m["reply"] and q["attach"]:
                            a = db.execute("SELECT kind, name FROM media WHERE id = ?", (q["attach"],)).fetchone()
                            m["reply"]["attach"] = a["kind"] if a else None
                            m["reply"]["name"] = (a["name"] or "") if a else ""
        return out

    @staticmethod
    def _top(db, conv: str) -> int:
        return db.execute("SELECT COALESCE(MAX(id), 0) FROM messages WHERE conv = ?", (conv,)).fetchone()[0]

    @classmethod
    def _ensure(cls, db, conv: str, user: str) -> None:
        """Creates this user's marks row when it is missing. In a group the row starts at the newest message, so
        whatever path creates it first (opening, delivered ticks, mute, ...), a new member never reads the past."""
        cls._new_mark(db, conv, user, cls._top(db, conv) if conv.startswith("g:") else 0)

    @staticmethod
    def _new_mark(db, conv: str, user: str, cleared: int) -> None:
        """Review round 24 #5: a marks row made now gets a join number from an AUTOINCREMENT table, so a number is never
        reused, not even after the row with the highest number was pruned."""
        if db.execute("SELECT 1 FROM marks WHERE conv = ? AND user = ?", (conv, user)).fetchone():
            return
        joined = db.execute("INSERT INTO joins(conv, user) VALUES(?, ?)", (conv, user)).lastrowid
        db.execute("INSERT OR IGNORE INTO marks(conv, user, cleared, joined) VALUES(?, ?, ?, ?)", (conv, user, cleared, joined))

    def setup(self) -> None:
        os.makedirs(self.media_dir, exist_ok=True)

        def go(db):
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            cols = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
            if "reply_to" not in cols:
                db.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER")
            if "edited" not in cols:
                db.execute("ALTER TABLE messages ADD COLUMN edited REAL")
            if "attach" not in cols:   # step 558: voice message, video or file (a media id), next to the photo column
                db.execute("ALTER TABLE messages ADD COLUMN attach TEXT")
            if "fwd" not in cols:   # step 561: a forwarded message is marked "Forwarded"
                db.execute("ALTER TABLE messages ADD COLUMN fwd INTEGER NOT NULL DEFAULT 0")
            if "ref" not in cols:   # step 716: kind "proposal" = a change to approve; ref = its id
                db.execute("ALTER TABLE messages ADD COLUMN ref TEXT")
            mcols = {r[1] for r in db.execute("PRAGMA table_info(media)")}
            for col, kind in (("kind", "TEXT"), ("name", "TEXT"), ("size", "INTEGER"), ("secs", "REAL")):
                if col not in mcols:
                    db.execute("ALTER TABLE media ADD COLUMN %s %s" % (col, kind))
            if "joined" not in {r[1] for r in db.execute("PRAGMA table_info(marks)")}:   # review round 24 #5: a join number
                db.execute("ALTER TABLE marks ADD COLUMN joined INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS joins(id INTEGER PRIMARY KEY AUTOINCREMENT, conv TEXT NOT NULL, "
                       "user TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS ai_contacts(user TEXT PRIMARY KEY, agent TEXT NOT NULL)")   # step 573
            db.execute("CREATE TABLE IF NOT EXISTS ai_off(user TEXT PRIMARY KEY)")   # logins an admin unlinked: no name match
            if "phone_seen" not in {r[1] for r in db.execute("PRAGMA table_info(people)")}:
                db.execute("ALTER TABLE people ADD COLUMN phone_seen REAL")
            if "call_seen" not in {r[1] for r in db.execute("PRAGMA table_info(people)")}:   # the last time a Chat page with calls opened
                db.execute("ALTER TABLE people ADD COLUMN call_seen REAL")
            # photos that were uploaded but never sent
            old = db.execute("SELECT id, mime FROM media WHERE msg IS NULL AND ts < ?",
                             (time.time() - UNSENT_PHOTO_DAYS * 86400,)).fetchall()
            for row in old:
                self._unlink(row["id"], row["mime"])
                db.execute("DELETE FROM media WHERE id = ?", (row["id"],))
            # a chunked upload keeps its state in memory only: after a restart its .part file is an orphan
            for name in os.listdir(self.media_dir):
                part = os.path.join(self.media_dir, name)
                if name.endswith(".part") and time.time() - os.path.getmtime(part) > PART_FILE_AGE:
                    try:
                        os.remove(part)
                    except OSError:
                        pass
        self._run(go)

    # ---- reading
    def join(self, conv: str, user: str) -> None:
        """First visit of a group: start at the newest message, so a new member does not read the past."""
        self._run(lambda db: self._ensure(db, conv, user))

    def group_epoch(self, conv: str, members) -> str:
        """Review round 24 #5: a short key for "who is in this group since when": each current member with their marks row
        and its join number (from an AUTOINCREMENT table, so never reused: made when they join, removed by prune when they
        leave, so a member added back has a new number; a row from before this column has 0). JARVIS keeps one thread
        per key, so someone newly added never meets the group's earlier turns in JARVIS's memory; the store already hides the
        earlier messages from them (_ensure starts them at the newest)."""
        import hashlib
        members = sorted(set(members or ()))
        def go(db):
            for u in members:
                self._ensure(db, conv, u)
            rows = db.execute("SELECT user, rowid AS r, joined FROM marks WHERE conv = ?", (conv,)).fetchall()
            mine = sorted("%s:%s:%s" % (r["user"], r["r"], r["joined"]) for r in rows if r["user"] in members)
            return hashlib.sha256("|".join(mine).encode("utf-8")).hexdigest()[:12]
        return self._run(go)

    def prune(self, conv: str, keep) -> None:
        """Review round 8: someone who is no longer a member of the group loses their marks row, so when they are added back
        they start at the newest message like any newcomer and never read what was posted while they were out."""
        keep = sorted(set(keep))
        self._run(lambda db: db.execute("DELETE FROM marks WHERE conv = ? AND user NOT IN (%s)" % ",".join("?" * len(keep)),
                                        [conv] + keep) if keep else None)

    def overview(self, user: str, convs: list[str]) -> dict:
        """Per conversation, for this user: the last message they can see, unread count, own marks."""
        def go(db):
            out = {}
            for conv in convs:
                m = db.execute("SELECT delivered, read, cleared, muted FROM marks WHERE conv = ? AND user = ?",
                               (conv, user)).fetchone()
                cleared, read = (m["cleared"], m["read"]) if m else (0, 0)
                last = db.execute("SELECT * FROM messages WHERE conv = ? AND id > ? AND id NOT IN "
                                  "(SELECT msg FROM hidden WHERE user = ?) ORDER BY id DESC LIMIT 1",
                                  (conv, cleared, user)).fetchone()
                unread = db.execute("SELECT COUNT(*) FROM messages WHERE conv = ? AND id > ? AND sender <> ? AND deleted = 0 "
                                    "AND id NOT IN (SELECT msg FROM hidden WHERE user = ?)",
                                    (conv, max(cleared, read), user, user)).fetchone()[0]
                out[conv] = {"last": self._dress(db, [last], user)[0] if last else None, "unread": unread, "read": read,
                             "delivered": m["delivered"] if m else 0, "muted": bool(m and m["muted"])}
            return out
        return self._run(go)

    def direct_convs(self, user: str) -> list[str]:
        """Every one-to-one conversation this user has messages in (also with people who have left)."""
        like = ("d:%" + user + "%")
        return [r[0] for r in self._run(lambda db: db.execute(
            "SELECT DISTINCT conv FROM messages WHERE conv LIKE ?", (like,)).fetchall())]

    def history(self, conv: str, user: str, before: int | None, limit: int) -> dict:
        def go(db):
            m = db.execute("SELECT cleared FROM marks WHERE conv = ? AND user = ?", (conv, user)).fetchone()
            cleared = m["cleared"] if m else 0
            sql, args = ("SELECT * FROM messages WHERE conv = ? AND id > ? AND id NOT IN (SELECT msg FROM hidden WHERE user = ?)",
                         [conv, cleared, user])
            if before:
                sql += " AND id < ?"
                args.append(before)
            rows = db.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit + 1]).fetchall()
            marks = {r["user"]: {"delivered": r["delivered"], "read": r["read"]}
                     for r in db.execute("SELECT user, delivered, read FROM marks WHERE conv = ?", (conv,))}
            return {"messages": self._dress(db, list(reversed(rows[:limit])), user), "has_more": len(rows) > limit, "marks": marks}
        return self._run(go)

    def muted_users(self, conv: str) -> set[str]:
        return {r[0] for r in self._run(lambda db: db.execute(
            "SELECT user FROM marks WHERE conv = ? AND muted = 1", (conv,)).fetchall())}

    def media(self, media_id: str) -> dict | None:
        row = self._run(lambda db: db.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone())
        return dict(row) if row else None

    def picture_asked(self, conv: str, user: str, msg: dict, seconds: float, group: bool) -> dict | None:
        """jh-chat-pics: the picture message a text message is about: the one it quotes, or the sender's own message just before
        it (at most this many seconds earlier). Never one that is deleted or hidden for the asker, nor, in the group (everyone
        reads the answer), one from before somebody joined."""
        def go(db):
            if msg.get("reply_to"):
                row = db.execute("SELECT * FROM messages WHERE id = ?", (msg["reply_to"],)).fetchone()
            else:   # step 514: the sender's latest picture in this chat, also after follow-up questions (not only the message just before)
                row = db.execute("SELECT * FROM messages WHERE conv = ? AND sender = ? AND id < ? AND kind = 'text' AND photo IS NOT NULL "
                                 "AND deleted = 0 ORDER BY id DESC LIMIT 1", (conv, user, msg["id"])).fetchone()
                if row and msg["ts"] - row["ts"] > seconds:
                    return None
            if not row or row["conv"] != conv or row["deleted"] or not row["photo"]:
                return None
            if self._quote_hidden(db, conv, row["id"], user) or (group and self._quote_hidden(db, conv, row["id"], None)):
                return None
            return _msg(row)
        return self._run(go)

    # ---- writing
    def add(self, conv: str, sender: str, kind: str, text: str, photo: str | None, members: set[str] | None,
            reply_to: int | None = None, attach: str | None = None, fwd: bool = False, ref: str | None = None) -> dict:
        """Stores a message. members (group only): everyone who belongs to the group now gets it, also when they
        never opened the chat yet."""
        def go(db):
            if members:
                top = self._top(db, conv)
                for u in members:
                    self._new_mark(db, conv, u, top)
            self._ensure(db, conv, sender)      # before the new message, so the sender's row starts below it
            if photo:
                row = db.execute("SELECT owner, conv, msg FROM media WHERE id = ?", (photo,)).fetchone()
                if not row or row["owner"] != sender or row["conv"] != conv or row["msg"] is not None:
                    raise ValueError("photo")
            if attach:
                row = db.execute("SELECT owner, conv, msg, kind FROM media WHERE id = ?", (attach,)).fetchone()
                if (not row or row["owner"] != sender or row["conv"] != conv or row["msg"] is not None
                        or row["kind"] not in ATTACH_KINDS or photo):
                    raise ValueError("attach")
            if reply_to:
                row = db.execute("SELECT conv FROM messages WHERE id = ?", (reply_to,)).fetchone()
                if not row or row["conv"] != conv:
                    raise ValueError("reply")
            ts = time.time()
            mid = db.execute("INSERT INTO messages(conv, sender, ts, kind, text, photo, reply_to, attach, fwd, ref) "
                             "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (conv, sender, ts, kind, text, photo, reply_to, attach, 1 if fwd else 0, ref)).lastrowid
            if photo or attach:
                db.execute("UPDATE media SET msg = ? WHERE id = ?", (mid, photo or attach))
            db.execute("UPDATE marks SET delivered = MAX(delivered, ?), read = MAX(read, ?) WHERE conv = ? AND user = ?",
                       (mid, mid, conv, sender))
            return self._dress(db, [db.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()])[0]
        return self._run(go)

    def mark(self, conv: str, user: str, delivered: int = 0, read: int = 0) -> dict | None:
        """Moves this user's delivered / read marks forward (never back). Returns the new marks when they changed."""
        def go(db):
            top = self._top(db, conv)
            r = min(read, top)
            d = min(max(delivered, r), top)
            self._ensure(db, conv, user)
            before = tuple(db.execute("SELECT delivered, read FROM marks WHERE conv = ? AND user = ?", (conv, user)).fetchone())
            db.execute("UPDATE marks SET delivered = MAX(delivered, ?), read = MAX(read, ?) WHERE conv = ? AND user = ?",
                       (d, r, conv, user))
            after = tuple(db.execute("SELECT delivered, read FROM marks WHERE conv = ? AND user = ?", (conv, user)).fetchone())
            now = time.time()   # step 561: when this person's delivered / read position passed a message (for message info)
            for i, kind in ((0, "d"), (1, "r")):
                if after[i] > before[i]:
                    db.execute("INSERT INTO mark_log(conv, user, kind, pos, ts) VALUES(?, ?, ?, ?, ?)",
                               (conv, user, kind, after[i], now))
            return {"delivered": after[0], "read": after[1]} if after != before else None
        return self._run(go)

    # ---- step 561: search, forward, message info
    def search(self, conv: str, user: str, query: str, limit: int = 40) -> list[dict]:
        """Messages of this conversation this user can see (after their clear mark, not hidden or deleted) whose text or
        attached file name holds the query, newest first. Never logs the query."""
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

        def go(db):
            m = db.execute("SELECT cleared FROM marks WHERE conv = ? AND user = ?", (conv, user)).fetchone()
            cleared = m["cleared"] if m else 0
            rows = db.execute(
                "SELECT * FROM messages WHERE conv = ? AND id > ? AND deleted = 0 AND kind = 'text' "
                "AND id NOT IN (SELECT msg FROM hidden WHERE user = ?) AND (text LIKE ? ESCAPE '\\' OR attach IN "
                "(SELECT id FROM media WHERE name LIKE ? ESCAPE '\\')) ORDER BY id DESC LIMIT ?",
                (conv, cleared, user, like, like, limit)).fetchall()
            out = []
            for r in rows:
                hit = {"id": r["id"], "sender": r["sender"], "ts": r["ts"], "text": (r["text"] or "")[:160],
                       "photo": bool(r["photo"]), "attach": None, "name": ""}
                if r["attach"]:
                    a = db.execute("SELECT kind, name FROM media WHERE id = ?", (r["attach"],)).fetchone()
                    if a:
                        hit["attach"], hit["name"] = a["kind"], a["name"] or ""
                out.append(hit)
            return out
        return self._run(go)

    def copy_media(self, media_id: str, conv: str, owner: str) -> str | None:
        """A forwarded photo, voice message, video or file: its own copy (own id and file) in the new conversation, so it
        follows that conversation's privacy and deleting either message never touches the other."""
        import shutil

        def go(db):
            row = db.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
            if not row or row["mime"] not in MIME_EXT:
                return None
            new = secrets.token_hex(16)
            try:
                shutil.copyfile(self.media_path(media_id, row["mime"]), self.media_path(new, row["mime"]))
            except OSError:
                return None
            db.execute("INSERT INTO media(id, conv, owner, mime, ts, kind, name, size, secs) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (new, conv, owner, row["mime"], time.time(), row["kind"], row["name"], row["size"], row["secs"]))
            return new
        return self._run(go)

    def info(self, conv: str, message_id: int, users) -> list[dict]:
        """Per user: whether and when their delivered / read position passed this message. A time is None for what happened
        before times were recorded."""
        def go(db):
            out = []
            for u in sorted(users):
                m = db.execute("SELECT delivered, read FROM marks WHERE conv = ? AND user = ?", (conv, u)).fetchone()
                item = {"user": u, "delivered": bool(m and m["delivered"] >= message_id),
                        "read": bool(m and m["read"] >= message_id), "delivered_ts": None, "read_ts": None}
                for key, flag, kind in (("delivered_ts", "delivered", "d"), ("read_ts", "read", "r")):
                    if item[flag]:
                        item[key] = db.execute("SELECT MIN(ts) FROM mark_log WHERE conv = ? AND user = ? AND kind = ? AND pos >= ?",
                                               (conv, u, kind, message_id)).fetchone()[0]
                if item["read"] and item["read_ts"] and (item["delivered_ts"] is None or item["delivered_ts"] > item["read_ts"]):
                    item["delivered_ts"] = item["read_ts"]
                out.append(item)
            return out
        return self._run(go)

    def delete(self, message_id: int, user: str) -> dict | None:
        """Deletes the sender's own message for everyone: the text and photo are removed, a placeholder stays."""
        def go(db):
            row = db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            if not row or row["sender"] != user or row["deleted"] or row["kind"] != "text":
                return None
            if row["photo"]:
                m = db.execute("SELECT mime FROM media WHERE id = ?", (row["photo"],)).fetchone()
                if m:
                    self._unlink(row["photo"], m["mime"])
                db.execute("DELETE FROM media WHERE id = ?", (row["photo"],))
            if row["attach"]:   # step 558: the voice message, video or file goes too
                m = db.execute("SELECT mime FROM media WHERE id = ?", (row["attach"],)).fetchone()
                if m:
                    self._unlink(row["attach"], m["mime"])
                db.execute("DELETE FROM media WHERE id = ?", (row["attach"],))
            db.execute("UPDATE messages SET deleted = 1, text = '', photo = NULL, attach = NULL WHERE id = ?", (message_id,))
            db.execute("DELETE FROM reactions WHERE msg = ?", (message_id,))
            out = _msg(row)
            out.pop("_attach_id", None)
            out.update(deleted=True, text="", photo=None, attach=None)
            return out
        return self._run(go)

    def readers(self, conv: str, message_id: int, users) -> set:
        """Review round 5: of these members, the ones who can see this message (it is after their join or clear mark and not
        hidden for them). In a group a member with no mark yet has not joined, so cannot."""
        def go(db):
            out = set()
            for u in users:
                m = db.execute("SELECT cleared FROM marks WHERE conv = ? AND user = ?", (conv, u)).fetchone()
                if m is None and conv.startswith("g:"):
                    continue
                if m is not None and message_id <= m["cleared"]:
                    continue
                if db.execute("SELECT 1 FROM hidden WHERE user = ? AND msg = ?", (u, message_id)).fetchone():
                    continue
                out.add(u)
            return out
        return self._run(go)

    def message(self, message_id: int) -> dict | None:
        def go(db):
            row = db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            return self._dress(db, [row])[0] if row else None
        return self._run(go)

    def edit(self, message_id: int, user: str, text: str) -> dict | None:
        """The sender changes their own text within EDIT_WINDOW; the message shows 'edited'."""
        def go(db):
            row = db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            if (not row or row["sender"] != user or row["deleted"] or row["kind"] != "text"
                    or row["attach"] or time.time() - row["ts"] > EDIT_WINDOW or (not text and not row["photo"])):
                return None
            db.execute("UPDATE messages SET text = ?, edited = ? WHERE id = ?", (text, time.time(), message_id))
            return self._dress(db, [db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()])[0]
        return self._run(go)

    def react(self, message_id: int, user: str, emoji: str | None) -> dict | None:
        """One reaction per person per message; the same again or None takes it away. Returns the message's reactions."""
        def go(db):
            row = db.execute("SELECT deleted, kind FROM messages WHERE id = ?", (message_id,)).fetchone()
            if not row or row["deleted"] or row["kind"] != "text":
                return None
            old = db.execute("SELECT emoji FROM reactions WHERE msg = ? AND user = ?", (message_id, user)).fetchone()
            if emoji is None or (old and old["emoji"] == emoji):
                db.execute("DELETE FROM reactions WHERE msg = ? AND user = ?", (message_id, user))
            else:
                db.execute("INSERT OR REPLACE INTO reactions(msg, user, emoji) VALUES(?, ?, ?)", (message_id, user, emoji))
            return {r["user"]: r["emoji"] for r in db.execute("SELECT user, emoji FROM reactions WHERE msg = ?", (message_id,))}
        return self._run(go)

    def hide(self, message_id: int, user: str) -> None:
        """Delete for me: the message is gone from this person's view only."""
        self._run(lambda db: db.execute("INSERT OR IGNORE INTO hidden(user, msg) VALUES(?, ?)", (user, message_id)))

    def unread_lines(self, conv: str, user: str, limit: int = 5) -> list[dict]:
        """The newest unread messages for a phone notification that stacks like WhatsApp's."""
        def go(db):
            m = db.execute("SELECT read, cleared FROM marks WHERE conv = ? AND user = ?", (conv, user)).fetchone()
            after = max(m["read"], m["cleared"]) if m else 0
            rows = db.execute("SELECT * FROM messages WHERE conv = ? AND id > ? AND sender <> ? AND deleted = 0 "
                              "AND id NOT IN (SELECT msg FROM hidden WHERE user = ?) ORDER BY id DESC LIMIT ?",
                              (conv, after, user, user, limit)).fetchall()
            total = db.execute("SELECT COUNT(*) FROM messages WHERE conv = ? AND id > ? AND sender <> ? AND deleted = 0 "
                               "AND id NOT IN (SELECT msg FROM hidden WHERE user = ?)",
                               (conv, after, user, user)).fetchone()[0]
            return {"lines": [_msg(r) for r in reversed(rows)], "total": total}
        return self._run(go)

    def clear(self, conv: str, user: str) -> int:
        """Empties a chat for this user only; the others keep their copy."""
        def go(db):
            top = self._top(db, conv)
            self._ensure(db, conv, user)
            db.execute("UPDATE marks SET cleared = ?, delivered = MAX(delivered, ?), read = MAX(read, ?) "
                       "WHERE conv = ? AND user = ?", (top, top, top, conv, user))
            return top
        return self._run(go)

    def mute(self, conv: str, user: str, muted: bool) -> None:
        def go(db):
            self._ensure(db, conv, user)
            db.execute("UPDATE marks SET muted = ? WHERE conv = ? AND user = ?", (1 if muted else 0, conv, user))
        self._run(go)

    # ---- step 573: AI contacts (a login linked to a conversation agent that answers for it)
    def ai_links(self) -> dict:
        return {r["user"]: r["agent"] for r in self._run(lambda db: db.execute("SELECT user, agent FROM ai_contacts").fetchall())}

    def ai_off(self) -> set:
        """Logins whose link an admin removed: they are not linked again by name."""
        return {r["user"] for r in self._run(lambda db: db.execute("SELECT user FROM ai_off").fetchall())}

    def set_ai_off(self, user: str, off: bool) -> None:
        sql = "INSERT OR IGNORE INTO ai_off(user) VALUES(?)" if off else "DELETE FROM ai_off WHERE user = ?"
        self._run(lambda db: db.execute(sql, (user,)) and None)

    def set_ai_link(self, user: str, agent: str | None) -> None:
        def go(db):
            if agent:
                db.execute("INSERT INTO ai_contacts(user, agent) VALUES(?, ?) ON CONFLICT(user) DO UPDATE SET agent = excluded.agent",
                           (user, agent))
            else:
                db.execute("DELETE FROM ai_contacts WHERE user = ?", (user,))
        self._run(go)

    # ---- online status
    def people_info(self) -> dict:
        return {r["user"]: {"hide_online": bool(r["hide_online"]), "last_seen": r["last_seen"], "phone_seen": r["phone_seen"], "call_seen": r["call_seen"]}
                for r in self._run(lambda db: db.execute("SELECT * FROM people").fetchall())}

    def set_call_seen(self, user: str, ts: float) -> None:
        """A Chat page that can make and take calls opened for this person (a text-only helper never does)."""
        def go(db):
            db.execute("INSERT OR IGNORE INTO people(user) VALUES(?)", (user,))
            db.execute("UPDATE people SET call_seen = MAX(COALESCE(call_seen, 0), ?) WHERE user = ?", (ts, user))
        self._run(go)

    def set_phone_seen(self, user: str, ts: float) -> None:
        """The last real report of this person's phone, kept over restarts (Home Assistant puts back old phone values)."""
        def go(db):
            db.execute("INSERT OR IGNORE INTO people(user) VALUES(?)", (user,))
            db.execute("UPDATE people SET phone_seen = MAX(COALESCE(phone_seen, 0), ?) WHERE user = ?", (ts, user))
        self._run(go)

    def set_hide_online(self, user: str, hide: bool) -> None:
        def go(db):
            db.execute("INSERT OR IGNORE INTO people(user) VALUES(?)", (user,))
            db.execute("UPDATE people SET hide_online = ? WHERE user = ?", (1 if hide else 0, user))
        self._run(go)

    def set_last_seen(self, user: str, ts: float) -> None:
        def go(db):
            db.execute("INSERT OR IGNORE INTO people(user) VALUES(?)", (user,))
            db.execute("UPDATE people SET last_seen = MAX(COALESCE(last_seen, 0), ?) WHERE user = ?", (ts, user))
        self._run(go)

    def add_media(self, conv: str, owner: str, mime: str, data: bytes) -> str:
        media_id = secrets.token_hex(16)
        path = self.media_path(media_id, mime)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        self._run(lambda db: db.execute("INSERT INTO media(id, conv, owner, mime, ts) VALUES(?, ?, ?, ?, ?)",
                                        (media_id, conv, owner, mime, time.time())))
        return media_id

    def new_upload(self) -> tuple[str, str]:
        """Step 558: a free media id and the path of its partial file, for an upload that arrives in pieces."""
        media_id = secrets.token_hex(16)
        return media_id, os.path.join(self.media_dir, media_id + ".part")

    def finish_upload(self, media_id: str, part: str, conv: str, owner: str, mime: str, kind: str, name: str, size: int,
                      secs: float) -> str:
        """Step 558: the finished partial file becomes a voice message, video or file waiting to be sent. The name is kept
        for the file bubble only (cleaned, never logged); the file on disk is named by its id."""
        os.replace(part, self.media_path(media_id, mime))
        name = "".join(c for c in (name or "") if c >= " " and c not in '/\\:*?"<>|')[:120].strip()
        self._run(lambda db: db.execute(
            "INSERT INTO media(id, conv, owner, mime, ts, kind, name, size, secs) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (media_id, conv, owner, mime, time.time(), kind, name, size, max(0.0, min(float(secs or 0), 86400.0)))))
        return media_id
