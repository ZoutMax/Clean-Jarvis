"""Clean Jarvis step 716: the Coder, a tool set for an assistant that writes programs and prepares fixes for JARVIS.

Home Assistant lists it as "Coder" in an assistant's settings ("Control Home Assistant"), next to "Web search" (step 551). Nothing is
ticked for anyone. It needs the PC service of patches/pc/coder; its address and key are set in Settings > Home & Extras > Coder.

  workspace  Files, commands, Python, pip and git run on the PC in a closed sandbox, never in Home Assistant. Every login has a workspace
             of its own (an id made from the login), which no other login's programs or questions reach. No login = no tools (voice
             without a login, the house group).
  changes    A file of JARVIS or Home Assistant is never written by the assistant. It can only PROPOSE a change: the full difference and
             the reason go to the approvers' household Chat with Approve / Reject. On Approve the kit makes a backup, writes the files and
             runs Home Assistant's configuration check; new errors put the old files back. A restart is only mentioned, never done.
  machines   The virtual machines the PC's owner named in the PC service's coder.json (none by default). Their state can be read; every action
             on one is a proposal like a change of a file, and the PC carries it out only after the click on Approve.
  approvers  the logins an administrator ticks in the card; none ticked = the active administrators. An assistant's own login never is.
             Approving is a click of a signed-in person in the Chat: no tool and no AI request reaches it (step 313 stays as it is).
  privacy    a login that is no administrator reads only JARVIS's own program files (they are public) and sees only its own proposals.
             Secrets, databases, .storage, backups and JARVIS's data are closed for every login.

The settings (with the key) and the list of proposals are in the private store .storage/jarvis.coder; the waiting files and the backups in
<config>/jarvis/coder. This file names no person, room or device.

Step 721: an approved change of JARVIS's own files would be replaced by the next update, so it is also kept in <config>/jarvis/coder_applied
(one JSON file per proposal). At every start a change whose file was replaced (an update, a re-installed kit, a hand edit) is put back
where it still fits exactly; where it does not, nothing is written and a notification says so. The tools name their integration, as Home Assistant 2027.10 requires."""
from __future__ import annotations

import ast
import asyncio
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import time
import unicodedata
import uuid

import voluptuous as vol
from homeassistant.components import websocket_api

_LOGGER = logging.getLogger(__name__)

API_ID = "jarvis_coder"
DOMAIN = "jarvis"                    # the integration that provides the tools (Home Assistant 2027.10 requires it)
NOTE_REDONE, NOTE_ATTENTION = "jarvis_coder_reapplied", "jarvis_coder_attention"
API_NAME = "Coder"
DATA = "jh_coder_716"
STORE_KEY = "jarvis.coder"
CHAT = "jarvis_household_chat"       # hass.data key of the running household Chat (household_chat/const.py)
KIT_DIR = "custom_components/jarvis"
MAX_REPLY = 9000                     # characters of one tool answer (a local model's memory is small)
MAX_LINES = 250
MAX_DIFF = 60000                     # a change nobody can read through is not offered for approval
MAX_FILE = 6 * 1024 * 1024
MAX_FILES = 10
CHECK_S = 20                         # seconds for the check of a script; the call waits 90 more, so it can queue on the PC
MAX_WAITING = 5                      # proposals of one login that wait
MACHINE_DO, MACHINE_ASK, MACHINE_POLL = 300, 90, 5   # an action on a virtual machine: seconds the PC may take in all, how long it is asked again when its answer is lost, how often
MACHINE_DAY = 86400                  # an action on a machine can be approved this long after it was proposed
KEEP = 60                            # decided proposals that stay in the list
KEEP_BACKUPS = 20                    # backup folders that stay
READ_TYPES = frozenset((".py", ".js", ".json", ".yaml", ".yml", ".css", ".html", ".md", ".txt", ".svg", ".jinja", ".j2"))
CLOSED = re.compile(r"secret|token|credential|passw|private_?key|api_?key|\.bak|known_devices|ip_bans", re.I)
CLOSED_DIRS = frozenset(("jarvis", "backups", "backup", "deps", "tts", "media", "ssl", "__pycache__", "node_modules"))
NO_LOGIN = "The Coder tools work only for a signed-in person."
PROMPT = (
    "You have a coding workspace on the household's computer: Windows, Python with pip, git. Use the coder_ tools to write files, run them and "
    "fix what fails; do not claim a program works before you ran it. Paths are relative to the workspace. It reaches the internet, but not the "
    "home network, Home Assistant or anything else on that computer.\n"
    "To fix or change JARVIS or Home Assistant itself: look with list_jarvis_files and read_jarvis_file, then use propose_jarvis_change. That only "
    "asks: a person reads the change in the household Chat and approves or rejects it. Never say a change is made, approved or active before "
    "list_proposals says so, and never promise a restart: people do that themselves.\n"
    "Virtual machines of that computer: list_machines shows the ones you may see; propose_machine_action asks a person to approve an action. You cannot "
    "reach them in any other way, not with PowerShell either. Home Assistant, and so you, runs in one of them (home_assistant: true): it can be "
    "restarted, never shut down or turned off by you, because then nobody here could start it again.\n"
    "You can use tools only about ten rounds for one question. Do a lot in each call: write a whole file at once, run several steps in one command or one "
    "Python script. When a job is not finished after about eight rounds, stop calling tools, say plainly what is done and what is left, and ask the person "
    "to say \"continue\". Files, installed packages and proposals are kept: on \"continue\" look at them and go on where you stopped.")
NOT_NOW = "The coding workspace is not available for this request: it works only for a signed-in person. Say so when asked to run programs."
TEXT = {
    "en": {"ask": "Change for approval: %(title)s\n%(reason)s\n%(files)s", "applied": "The change \"%(title)s\" is made.", "rejected": "The change \"%(title)s\" was rejected. Nothing was changed.",
           "undone": "The change \"%(title)s\" was undone: the configuration check found new errors, the old files are back.\n%(why)s",
           "failed": "The change \"%(title)s\" was not made.\n%(why)s", "stale": "A file changed since this was proposed. Ask for a new proposal.",
           "restart": "It works after a restart of Home Assistant. That is up to you: Settings > System, when it suits.", "reload": "Reload the page to see it.",
           "kit": "The next update of JARVIS replaces its own files, so this change is lost then.",
           "kept": "It is kept: after an update of JARVIS it is put back where it still fits, else you are told.",
           "redone": "After the update of JARVIS these approved changes were put back. Restart Home Assistant when it suits.\n%s",
           "attention": "These approved changes could not be put back after the update of JARVIS; the files are as the update left them. "
                        "Ask for a new proposal, or remove them in Settings > Home & Extras > Coder.\n%s", "backup": "Backup: %s",
           "stopped": "Home Assistant stopped while it was busy. Compare the files with the backup.", "write": "A file could not be written; the old files are back.",
           "machine": "What happens: %s", "words": "The assistant's reason: \"%s\"",
           "machine_old": "This was proposed more than a day ago, so it is not done any more. Ask again.", "machine_done": "Done: %(title)s.\n%(why)s", "machine_failed": "Not done as asked: %(title)s.\n%(why)s",
           "machine_unknown": "Not known: %(title)s.\n%(why)s",
           "machine_lost": "It is not known how it went: the PC gave no answer. Look at the list of machines before you ask again."},
    "fr": {"ask": "Modification \u00e0 approuver : %(title)s\n%(reason)s\n%(files)s", "applied": "La modification \u00ab %(title)s \u00bb est faite.", "rejected": "La modification \u00ab %(title)s \u00bb a \u00e9t\u00e9 refus\u00e9e. Rien n'a chang\u00e9.",
           "undone": "La modification \u00ab %(title)s \u00bb a \u00e9t\u00e9 annul\u00e9e : la v\u00e9rification de la configuration a trouv\u00e9 de nouvelles erreurs, les anciens fichiers sont remis.\n%(why)s",
           "failed": "La modification \u00ab %(title)s \u00bb n'a pas \u00e9t\u00e9 faite.\n%(why)s", "stale": "Un fichier a chang\u00e9 depuis la proposition. Demandez-en une nouvelle.",
           "restart": "Elle marche apr\u00e8s un red\u00e9marrage de Home Assistant. C'est \u00e0 vous de choisir le moment : Param\u00e8tres > Syst\u00e8me.", "reload": "Rechargez la page pour la voir.",
           "kit": "La prochaine mise \u00e0 jour de JARVIS remplace ses propres fichiers : cette modification sera alors perdue.",
           "kept": "Elle est gard\u00e9e : apr\u00e8s une mise \u00e0 jour de JARVIS elle est remise si elle convient encore, sinon vous \u00eates averti.",
           "redone": "Apr\u00e8s la mise \u00e0 jour de JARVIS, ces modifications approuv\u00e9es ont \u00e9t\u00e9 remises. Red\u00e9marrez Home Assistant quand cela vous convient.\n%s",
           "attention": "Ces modifications approuv\u00e9es n'ont pas pu \u00eatre remises apr\u00e8s la mise \u00e0 jour de JARVIS ; les fichiers sont ceux de la mise \u00e0 jour. "
                        "Demandez une nouvelle proposition, ou retirez-les dans Param\u00e8tres > Home & Extras > Coder.\n%s", "backup": "Sauvegarde : %s",
           "stopped": "Home Assistant s'est arr\u00eat\u00e9 pendant l'op\u00e9ration. Comparez les fichiers avec la sauvegarde.", "write": "Un fichier n'a pas pu \u00eatre \u00e9crit ; les anciens fichiers sont remis.",
           "machine": "Ce qui se passe : %s", "words": "La raison de l'assistant : \"%s\"",
           "machine_old": "Cette proposition date de plus d'un jour : elle n'est plus ex\u00e9cut\u00e9e. Demandez-en une nouvelle.", "machine_done": "Fait : %(title)s.\n%(why)s", "machine_failed": "Pas fait comme demand\u00e9 : %(title)s.\n%(why)s",
           "machine_unknown": "R\u00e9sultat inconnu : %(title)s.\n%(why)s",
           "machine_lost": "Le r\u00e9sultat n'est pas connu : le PC n'a pas r\u00e9pondu. Regardez la liste des machines avant de redemander."},
}


class Refused(Exception):
    """Not done; the text goes back to the assistant or the page."""


class NoAnswer(Refused):
    """The PC was asked and no answer came back: it can have been done."""


def _lang(hass) -> dict:
    return TEXT["fr" if str(getattr(hass.config, "language", "") or "").lower().startswith("fr") else "en"]


def space_of(user_id: str) -> str:
    """The login's workspace: an id the PC cannot trace back to a person."""
    return hashlib.sha256(("jarvis-coder:" + user_id).encode()).hexdigest()[:16]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def clip(text: str, limit: int = MAX_REPLY) -> str:
    """The start and the end of a long output (the error is mostly at the end)."""
    if len(text) <= limit:
        return text
    head = limit // 3
    return "%s\n... (%d characters left out) ...\n%s" % (text[:head], len(text) - limit, text[-(limit - head):])


def window(text: str, start, lines) -> dict:
    """Numbered lines of a file, from line start on, as many as fit in one answer."""
    rows = text.split("\n")
    if rows and rows[-1] == "":
        rows.pop()
    start, lines = max(1, int(start or 1)), min(MAX_LINES, max(1, int(lines or MAX_LINES)))
    out, size, at = [], 0, start
    while at <= len(rows) and at < start + lines:
        row = rows[at - 1]
        row = "%d: %s" % (at, row if len(row) <= 2000 else row[:2000] + " ... (line cut)")
        if out and size + len(row) > MAX_REPLY:
            break
        out.append(row)
        size += len(row) + 1
        at += 1
    res = {"lines": len(rows), "text": "\n".join(out)}
    if at <= len(rows):
        res["next_start"] = at
    return res


# ---- files of JARVIS and Home Assistant
def clean_path(path) -> str:
    """A path below the configuration folder, with "/"; Refused for anything that leaves it."""
    if not isinstance(path, str) or not path.strip() or len(path) > 300:
        raise Refused("Give a path below the configuration folder, like %s/agent.py" % KIT_DIR)
    text = path.strip().replace("\\", "/")
    if text.startswith("/config/"):
        text = text[8:]
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(hidden(c) for c in text):
        raise Refused("Give a path without invisible characters.")
    if text.startswith("/") or ":" in text or not parts or any(p == ".." or any(ord(c) < 32 for c in p) for p in parts):
        raise Refused("Give a path below the configuration folder, like %s/agent.py" % KIT_DIR)
    return "/".join(parts)


def allowed(rel: str, admin: bool, folder: bool = False) -> bool:
    """May this login's assistant read (and propose a change to) this file? JARVIS's own program files: everybody. Other files of the
    configuration: administrators. Secrets, hidden files, databases, backups and JARVIS's data: nobody."""
    parts, kit = rel.split("/"), rel == KIT_DIR or rel.startswith(KIT_DIR + "/")
    if rel.endswith((".orig-kit", ".jh-coder")) or any(p.startswith(".") or (not kit and CLOSED.search(p)) for p in parts) or parts[0].lower() in CLOSED_DIRS or any(p.lower() in ("__pycache__", "node_modules") for p in parts):
        return False
    if not folder and os.path.splitext(rel)[1].lower() not in READ_TYPES:
        return False
    return admin or kit


def locate(config: str, rel: str, admin: bool, folder: bool = False) -> str:
    """The real file of rel, checked again after links are followed."""
    if not allowed(rel, admin, folder):
        raise Refused("That file is closed for the assistant.")
    root = os.path.realpath(config)
    full = os.path.realpath(os.path.join(root, *rel.split("/")))
    if not full.startswith(root + os.sep) or not allowed(os.path.relpath(full, root).replace(os.sep, "/"), admin, folder):
        raise Refused("That file is closed for the assistant.")
    return full


def read_text(full: str) -> str:
    if not os.path.isfile(full):
        raise Refused("No such file.")
    if os.path.getsize(full) > MAX_FILE:
        raise Refused("That file is too large.")
    with open(full, encoding="utf-8", newline="") as f:
        try:
            return f.read()
        except UnicodeDecodeError:
            raise Refused("That is not a text file.") from None


def list_files(config: str, rel: str, admin: bool) -> dict:
    if rel:
        full = locate(config, rel, admin, True)
    elif admin:
        full = os.path.realpath(config)
    else:
        return {"entries": [KIT_DIR + "/"]}
    if not os.path.isdir(full):
        raise Refused("No such folder.")
    out = []
    for e in sorted(os.scandir(full), key=lambda e: e.name.lower()):
        name = (rel + "/" if rel else "") + e.name
        try:
            if allowed(name, admin, e.is_dir()):
                out.append(e.name + ("/" if e.is_dir() else " (%d bytes)" % e.stat().st_size))
        except OSError:
            continue
    return {"entries": out[:400], "total": len(out)}


def hidden(c: str) -> bool:
    """A character the approver could not see, or that a diff or a page could take for a line end or a change of direction."""
    return c != "\t" and (unicodedata.category(c) in ("Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp") or c in BLANK
                          or "\ufe00" <= c <= "\ufe0f" or "\U000e0100" <= c <= "\U000e01ef")


def shown(line: str) -> str:
    return "".join("<U+%04X>" % ord(c) if hidden(c) else c for c in line)


def _crlf(text: str) -> bool:
    """Every line end of the text is CR LF."""
    return "\n" in text and text.count("\r\n") == text.count("\n")


def diff_rows(before: str, after: str, path: str) -> list:
    """The unified diff of two texts. Lines are split at real line ends only: Python does not end a line at a form feed, U+2028 and the
    like, so a diff that did could show a changed line as unchanged. Those characters are written out as <U+....>; a CR too, unless both
    texts use CR LF throughout. The lines are compared as they are and written out afterwards."""
    plain = all(not t or _crlf(t) or "\r\n" not in t for t in (before, after)) and not (before and after and _crlf(before) != _crlf(after))

    def rows(text):
        if plain:
            text = text.replace("\r\n", "\n")
        out = text.split("\n")
        if out[-1] == "":
            out.pop()
        return out
    return [shown(r) for r in difflib.unified_diff(rows(before), rows(after), "a/" + path, "b/" + path, lineterm="", n=3)]


def build_change(config: str, changes, admin: bool, taken: dict) -> list:
    """The files of a proposal: [{path, new, before, after, before_sha, after_sha, added, removed, diff}]. taken: {workspace path: text}."""
    if not isinstance(changes, list) or not 0 < len(changes) <= MAX_FILES:
        raise Refused("changes is a list of 1 to %d files." % MAX_FILES)
    state = {}
    for c in changes:
        if not isinstance(c, dict):
            raise Refused("Each change is an object with a path.")
        rel = clean_path(c.get("path"))
        full = locate(config, rel, admin)
        if rel not in state:
            state[rel] = {"path": rel, "new": not os.path.exists(full), "before": "" if not os.path.exists(full) else read_text(full)}
            state[rel]["after"] = state[rel]["before"]
            if state[rel]["new"] and not os.path.isdir(os.path.dirname(full)):
                raise Refused("The folder of %s does not exist." % rel)
        f, find = state[rel], c.get("find")
        if c.get("from_workspace"):
            f["after"] = _ends_like(f["before"], taken[c["from_workspace"]])
        elif isinstance(find, str) and find:
            crlf = "\r\n" in f["after"]
            find, put = (t.replace("\r\n", "\n") for t in (find, str(c.get("replace") or "")))
            if crlf:
                find, put = find.replace("\n", "\r\n"), put.replace("\n", "\r\n")
            n = f["after"].count(find)
            if n != 1:
                raise Refused("In %s the text of find is there %d times; it must be there exactly once. Copy it exactly, without line numbers%s." % (rel, n, ", with more lines around it" if n else ""))
            f["after"] = f["after"].replace(find, put)
        elif isinstance(c.get("content"), str) and c["content"]:
            f["after"] = _ends_like(f["before"], c["content"])
        else:
            raise Refused("%s: give find and replace, or content, or from_workspace." % rel)
    out, total = [], 0
    for f in state.values():
        if f["after"] == f["before"]:
            raise Refused("%s would not change." % f["path"])
        if len(f["after"].encode("utf-8", "surrogatepass")) > MAX_FILE:
            raise Refused("%s is too large." % f["path"])
        syntax(f["path"], f["after"])
        rows = diff_rows(f["before"], f["after"], f["path"])
        if not rows:
            raise Refused("%s: only line ends would change." % f["path"])
        f["diff"] = "\n".join(rows)
        f["added"] = sum(r.startswith("+") for r in rows[2:])
        f["removed"] = sum(r.startswith("-") for r in rows[2:])
        total += len(f["diff"])
        if total > MAX_DIFF:
            raise Refused("This change is too large to be read and approved. Make smaller proposals.")
        f["before_sha"], f["after_sha"] = "" if f["new"] else sha(f["before"].encode()), sha(f["after"].encode())
        out.append(f)
    return out


def _ends_like(before: str, after: str) -> str:
    """A whole new text written with LF for a CR LF file keeps the file's line ends."""
    return after.replace("\n", "\r\n") if _crlf(before) and "\r" not in after else after


def syntax(path: str, text: str) -> None:
    kind = os.path.splitext(path)[1].lower()
    try:
        text.encode("utf-8")
        if kind == ".py":
            ast.parse(text)
        elif kind == ".json":
            json.loads(text)
    except (SyntaxError, ValueError) as exc:
        raise Refused("%s would be broken: %s" % (path, str(exc)[:200])) from None


def _write(full: str, data: bytes) -> None:
    tmp = full + ".jh-coder"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(full):
            shutil.copymode(full, tmp)
        os.replace(tmp, full)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _digest(full: str) -> str:
    if not os.path.exists(full):
        return ""
    with open(full, "rb") as f:
        return sha(f.read())


# ---- approved changes of JARVIS's own files, kept through its updates (step 721)
def kit_version(config: str) -> str:
    try:
        with open(os.path.join(config, *KIT_DIR.split("/"), "manifest.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _record_file(config: str, pid: str) -> str:
    return os.path.join(config, "jarvis", "coder_applied", pid + ".json")


def save_record(config: str, rec: dict) -> None:
    full = _record_file(config, rec["id"])
    os.makedirs(os.path.dirname(full), exist_ok=True)
    _write(full, json.dumps(rec, indent=1).encode())


def kept(config: str) -> list:
    """The kept changes, oldest first. A file that is not one is left alone."""
    out = []
    try:
        names = os.listdir(os.path.dirname(_record_file(config, "x")))
    except OSError:
        return out
    for name in names:
        if not re.fullmatch(r"[0-9a-f]{12}\.json", name):
            continue
        try:
            with open(_record_file(config, name[:-5]), encoding="utf-8") as f:
                rec = json.load(f)
            ok = rec["id"] == name[:-5] and rec["files"] and all(
                f["path"].startswith(KIT_DIR + "/") and isinstance(f["after"], str) and isinstance(f["before"], (str, type(None))) for f in rec["files"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            ok = False
        if ok:
            out.append(rec)
    return sorted(out, key=lambda r: str(r.get("ts")))


def forget(config: str, pid: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{12}", pid):
        raise Refused("No such change.")
    try:
        os.remove(_record_file(config, pid))
    except FileNotFoundError:
        raise Refused("No such change.") from None


def _find(rows: list, part: list) -> list:
    """Where the lines of part stand in rows."""
    n = len(part)
    return [i for i in range(len(rows) - n + 1) if rows[i:i + n] == part] if n else []


def merge(current, before, after):
    """The text of a file with the change before -> after put into current, or None when current has it already. before None = the change
    made the file. Refused when a part of it does not fit exactly once (current None = the file is gone)."""
    if current is None:
        if before is None:
            return after
        raise Refused("the file is gone")
    crlf = "\r\n" in current
    cur, new = (t.replace("\r\n", "\n") for t in (current, after))
    if cur == new:
        return None
    if before is None:
        raise Refused("the file exists now, with other content")
    old = before.replace("\r\n", "\n")
    if cur == old:
        return after
    a, b, rows = old.splitlines(True), new.splitlines(True), cur.splitlines(True)
    changed = False
    for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(3):
        was, put = a[group[0][1]:group[-1][2]], b[group[0][3]:group[-1][4]]
        at = _find(rows, was)
        if _find(rows, put) and (not at or _find(put, was)):
            continue   # this part is there
        if len(at) != 1:
            raise Refused("the file changed where this change goes")
        rows[at[0]:at[0] + len(was)] = put
        changed = True
    if not changed:
        return None
    text = "".join(rows)
    return text.replace("\n", "\r\n") if crlf else text


def _has(text, before, after) -> bool:
    """True when text holds the change before -> after."""
    try:
        return merge(text, before, after) is None
    except Refused:
        return False


def _superseded(chains: dict, disk: dict) -> set:
    """(record id, path) of kept changes that a later approved change of the same file was made on and replaced (rewrote or undid the
    same lines). Only counted when that later one is in the file, or was itself replaced by one that is. chains: {path: [(id, file)]},
    oldest first."""
    out = set()
    for path, chain in chains.items():
        standing = []
        for rid, f in reversed(chain):
            over = any(_has(late["before"], f["before"], f["after"]) and not _has(late["after"], f["before"], f["after"]) for late in standing)
            if over:
                out.add((rid, path))
            if over or (disk[path] is not None and _has(disk[path], f["before"], f["after"])):
                standing.append(f)
    return out


def reapply_all(config: str, backups: str) -> tuple:
    """At every start: (changes put back now, changes that need attention). Each kept change is checked against the files as they are
    now, not against the version label: an update, a re-installed kit of the same version or a hand edit all replace a file without
    a version change (review of 2026-12-28; before, only a changed version was looked at and such a change was lost without a word).
    A file that has the change is left alone, and so is one whose change a later approved one replaced. Changes of one file are worked
    out one after the other first; a file is written only when the end differs from what is there. A change goes in whole or not at
    all; the version is only noted on the record."""
    version, redone, attention = kit_version(config), [], []
    records = kept(config)
    was = {r["id"]: (r.get("version"), r.get("attention")) for r in records}
    full, disk, chains, failed = {}, {}, {}, {}

    def why(exc):
        return str(exc)[:200] if isinstance(exc, Refused) else type(exc).__name__

    for rec in records:
        try:
            for f in rec["files"]:
                path = f["path"]
                if path not in disk:
                    full[path] = locate(config, clean_path(path), True)
                    disk[path] = read_text(full[path]) if os.path.exists(full[path]) else None
                chains.setdefault(path, []).append((rec["id"], f))
        except (Refused, OSError, ValueError) as exc:
            failed[rec["id"]] = why(exc)
    over = _superseded(chains, disk)
    state, touched = dict(disk), {}
    for rec in records:
        if rec["id"] in failed:
            continue
        try:
            trial = {}
            for f in rec["files"]:
                path = f["path"]
                if (rec["id"], path) in over:
                    continue
                text = merge(trial.get(path, state[path]), f["before"], f["after"])
                if text is not None:
                    syntax(path, text)
                    trial[path] = text
            state.update(trial)
            touched[rec["id"]] = list(trial)
        except (Refused, OSError, ValueError) as exc:
            failed[rec["id"]] = why(exc)
    changed = [p for p in state if state[p] != disk[p]]
    done = []
    try:
        for path in changed:
            if disk[path] is not None:
                rid = next(r for r, paths in touched.items() if path in paths)
                to = os.path.join(backups, rid, *path.split("/"))
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copy2(full[path], to)
            _write(full[path], state[path].encode())
            done.append(path)
    except (OSError, ValueError) as exc:
        for path in done:
            if disk[path] is None:
                os.remove(full[path])
            else:
                _write(full[path], disk[path].encode())
        for rid, paths in touched.items():
            if set(paths) & set(changed):
                failed[rid] = why(exc)
    for rec in records:
        rid = rec["id"]
        rec["attention"] = failed.get(rid, "")
        if not rec["attention"] and set(touched.get(rid, ())) & set(changed):
            redone.append(rec)
        if version:
            rec["version"] = version
        if (rec.get("version"), rec.get("attention")) != was[rid]:
            save_record(config, rec)
        if rec["attention"]:
            attention.append(rec)
    return redone, attention


def prune_backups(folder: str, keep: int = KEEP_BACKUPS, named=()) -> None:
    """Only the newest backup folders stay, and those a listed proposal still names: of a file outside the kit that is the only old version."""
    try:
        rows = sorted((e for e in os.scandir(folder) if e.is_dir(follow_symlinks=False)), key=lambda e: (e.stat().st_mtime, e.name))
    except OSError:
        return
    for e in rows[:-keep]:
        if e.name not in named:
            shutil.rmtree(e.path, ignore_errors=True)


def _listed(records: list) -> str:
    """For a notification every login can see: the files only, no title and no person."""
    return "\n".join("- %s: %s" % (r["id"], ", ".join(f["path"] for f in r["files"])) for r in records)


class Coder:
    def __init__(self, hass, store):
        self.hass, self.store = hass, store
        self.settings, self.proposals = {"url": "", "key": "", "approvers": []}, []
        self.followed = set()   # ids of the approved actions on a machine that a task here follows: never two for one
        self.lock, self.work, self._loading = asyncio.Lock(), asyncio.Lock(), None   # one decision, one change at a time
        self._unread = True   # until the store was read once: nothing is used or saved before that (need), and it is read only once

    # ---- store
    async def ready(self) -> "Coder":
        if self._loading is None:
            self._loading = self.hass.async_create_task(self._load())
        task = self._loading
        if not await asyncio.shield(task) and self._loading is task:
            self._loading = None   # not read: the next request tries again
        return self

    def need(self) -> None:
        """Refuse what needs the settings or the proposals while they are unread. Without this an empty state would be saved over the file."""
        if self._unread:
            raise Refused("The settings of the Coder could not be read. Try again in a moment.")

    async def _load(self) -> bool:
        try:
            data = await self.store.async_load()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Coder: the settings and proposals could not be read (%s)", type(exc).__name__)
            return False
        if isinstance(data, dict):
            kept = data.get("settings") if isinstance(data.get("settings"), dict) else {}
            self.settings.update({k: v for k, v in kept.items() if k in self.settings and isinstance(v, type(self.settings[k]))})
            rows = data.get("proposals") if isinstance(data.get("proposals"), list) else []
            self.proposals = [p for p in map(whole, rows) if p]
        self._unread = False
        # an action on a machine goes on without Home Assistant (it can be the restart of its own machine): resume() asks how it went
        cut = [p for p in self.proposals if p["status"] == "applying" and p.get("kind") != "machine"]   # Home Assistant stopped in the middle: say so, try nothing by itself
        for p in cut:
            p.update(status="failed", result=_lang(self.hass)["stopped"] + ("\n" + _lang(self.hass)["backup"] % p["backup"] if p.get("backup") else ""))
        if cut:
            try:
                await self.save()
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Coder: the proposals could not be saved (%s)", type(exc).__name__)
        return True

    async def resume(self) -> None:
        """At a start or reload of JARVIS: hear how the action on a machine went that nobody here follows (Home Assistant was away)."""
        for _ in range(60):
            await self.ready()
            if not self._unread:
                break
            await asyncio.sleep(MACHINE_POLL)
        for p in list(self.proposals):
            if p["status"] == "applying" and p.get("kind") == "machine" and p["id"] not in self.followed:
                self._follow(p, True)

    def _follow(self, p: dict, again: bool) -> None:
        """An action on a machine in the background: it can take long, and Home Assistant must not wait for it when it starts or stops."""
        self.followed.add(p["id"])
        work = getattr(self.hass, "async_create_background_task", None)
        if work:
            work(self._carry_machine(p, again), "jarvis coder machine")
        else:
            self.hass.async_create_task(self._carry_machine(p, again))

    async def save(self) -> None:
        self.need()
        await self.store.async_save({"settings": self.settings, "proposals": self.proposals})

    def folder(self, *more) -> str:
        return os.path.join(self.hass.config.config_dir, "jarvis", "coder", *more)

    async def _prune(self) -> None:
        """Remove old backups, as soon as the list that says which of them are still named is read."""
        if self._unread and (await self.ready())._unread:
            return
        named = {str(p["backup"]).rsplit("/", 1)[-1] for p in self.proposals if p.get("backup")}
        await self.hass.async_add_executor_job(prune_backups, self.folder("backups"), KEEP_BACKUPS, named)

    # ---- kept changes
    def _note(self, note_id: str, key: str, records: list) -> None:
        from homeassistant.components import persistent_notification as pn
        if records:
            pn.async_create(self.hass, _lang(self.hass)[key] % _listed(records), "Coder", note_id)
        else:
            pn.async_dismiss(self.hass, note_id)

    async def reapply(self) -> None:
        """At a start of JARVIS: put approved changes back that an update replaced. Never silently."""
        config = self.hass.config.config_dir
        try:
            async with self.work:
                redone, attention = await self.hass.async_add_executor_job(reapply_all, config, self.folder("backups", "reapply-%d" % time.time()))
                await self._prune()
            if redone:
                self._note(NOTE_REDONE, "redone", redone)
            self._note(NOTE_ATTENTION, "attention", attention)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Coder: the approved changes could not be looked at after the update (%s)", type(exc).__name__)

    async def forget(self, pid: str) -> None:
        config = self.hass.config.config_dir
        async with self.work:
            await self.hass.async_add_executor_job(forget, config, pid)
            left = await self.hass.async_add_executor_job(kept, config)
        self._note(NOTE_ATTENTION, "attention", [r for r in left if r.get("attention")])

    async def _keep_change(self, p: dict, backup: str) -> bool:
        """Keep an applied change of JARVIS's own files for after the next update. False = it could not be kept."""
        config = self.hass.config.config_dir

        def work():
            files = []
            for f in p["files"]:
                if f["path"].startswith(KIT_DIR + "/"):
                    before = None if f["new"] else read_text(os.path.join(backup, *f["path"].split("/")))
                    files.append({"path": f["path"], "before": before, "after": read_text(locate(config, f["path"], True))})
            save_record(config, {"id": p["id"], "title": p["title"], "ts": time.time(), "by": p.get("by") or "", "by_name": p.get("by_name") or "",
                                 "version": kit_version(config), "attention": "", "files": files})
        try:
            await self.hass.async_add_executor_job(work)
            return True
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Coder: proposal %s is applied but could not be kept for the next update (%s)", p["id"], type(exc).__name__)
            return False

    # ---- people
    async def person(self, user_id):
        """The signed-in person behind a request, or None (no login, a system login such as the house group's, a switched-off login)."""
        user = await self.hass.auth.async_get_user(user_id) if user_id else None
        return user if user and user.is_active and not user.system_generated else None

    async def assistants(self) -> dict:
        """login -> conversation agent of the assistants in the household Chat (step 573)."""
        hub = self.hass.data.get(CHAT)
        return dict(await hub.ai_contacts()) if hub else {}

    async def approvers(self) -> list:
        """The logins that may approve now. Ticked ones that left or were switched off do not count; when none of them is left, nobody."""
        bots = await self.assistants()
        users = [u for u in await self.hass.auth.async_get_users() if u.is_active and not u.system_generated and u.id not in bots]
        chosen = self.settings["approvers"]
        return [u.id for u in users if (u.id in chosen if chosen else u.is_admin)]

    # ---- the PC
    async def pc(self, op: str, user_id: str, wait: float = 90, **body) -> dict:
        """One call to the PC service in this login's workspace. Raises Refused with a plain reason. The PC is told how long we wait, so it
        does not start something we have reported as failed."""
        self.need()
        url, key = self.settings["url"], self.settings["key"]
        if not url or not key:
            raise Refused("The coding workspace is not set up (JARVIS: Settings > Home & Extras > Coder).")
        import aiohttp
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        try:
            async with async_get_clientsession(self.hass).post(url + "/v1/" + op, json=dict(body, space=space_of(user_id), wait=wait), headers={"X-Jarvis-Key": key},
                                                               timeout=aiohttp.ClientTimeout(total=wait), allow_redirects=False) as r:
                data = await r.json(content_type=None)
                status = r.status
        except asyncio.TimeoutError:
            raise NoAnswer("The computer took too long to answer.") from None
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Coder: the PC service did not answer: %s", type(exc).__name__)
            raise NoAnswer("The computer with the workspace did not answer.") from None
        if not isinstance(data, dict) or status != 200:
            raise Refused("The computer refused: %s" % ((data or {}).get("error") if isinstance(data, dict) else status))
        if data.get("error"):
            raise Refused(str(data["error"]))
        return data

    # ---- proposals
    def view(self, p: dict, user, deciders) -> dict:
        names = {f["path"]: f for f in p["files"]}
        return {"id": p["id"], "title": p["title"], "reason": p["reason"], "words": p.get("words") or "", "status": p["status"], "result": p.get("result") or "", "ts": p["ts"],
                "files": [{k: f[k] for k in ("path", "new", "added", "removed")} for f in names.values()], "diff": p["diff"],
                "by": p.get("by_name") or "", "can_decide": p["status"] == "waiting" and not too_old(p) and user.id in deciders}

    async def visible(self, user) -> list:
        """An administrator: every proposal. An approver: also those sent to them. Everyone else: their own."""
        self.need()
        self.expire()
        deciders = await self.approvers()
        return [p for p in self.proposals if user.is_admin or p["user"] == user.id or user.id in deciders]

    async def proposal_for(self, pid: str, user) -> dict:
        for p in await self.visible(user):
            if p["id"] == pid:
                return p
        raise Refused("No such proposal.")

    def expire(self) -> None:
        """One nobody decided in time is over, and says so, wherever it is shown or counted."""
        for p in self.proposals:
            if p["status"] == "waiting" and too_old(p):
                p.update(status="failed", result=_lang(self.hass)["machine_old"])

    async def _may_ask(self, user) -> tuple:
        """(the Chat, the approvers), or Refused when a proposal could not be decided now."""
        self.expire()
        hub = self.hass.data.get(CHAT)
        if hub is None:
            raise Refused("The household Chat is off, so nobody could approve a change.")
        who = await self.approvers()
        if not who:
            raise Refused("No approver is set (JARVIS: Settings > Home & Extras > Coder).")
        self._room(user.id)
        return hub, who

    def _room(self, user_id: str) -> None:
        if sum(p["status"] == "waiting" and p["user"] == user_id for p in self.proposals) >= MAX_WAITING:
            raise Refused("%d proposals are waiting already. They must be approved or rejected first." % MAX_WAITING)

    async def propose_machine(self, user, a: dict) -> dict:
        """An action on a virtual machine. The title and what happens are the PC's own words, so the approver never reads only the assistant's."""
        self.need()
        reason = plain_words(a.get("reason"))
        if not reason:
            raise Refused("Give the reason.")
        hub, who = await self._may_ask(user)
        job = {k: a[k] for k in ("machine", "action", "checkpoint", "name", "cpus", "memory_mb") if a.get(k) is not None}
        plan = await self.pc("machine_plan", user.id, **job)
        return await self._ask(hub, who, {
            "id": uuid.uuid4().hex[:12], "ts": time.time(), "user": user.id, "title": str(plan["title"])[:80], "status": "waiting", "posts": [], "files": [],
            "reason": _lang(self.hass)["machine"] % plan["effect"], "words": reason, "diff": str(plan["detail"]), "kind": "machine", "plan": plan}, "")

    async def propose(self, user, title, reason, changes) -> dict:
        self.need()
        title, reason = " ".join(str(title or "").split())[:80], str(reason or "").strip()[:1000]
        if not title or not reason:
            raise Refused("Give a title and the reason.")
        if isinstance(changes, dict):
            changes = [changes]
        hub, who = await self._may_ask(user)
        taken = {}
        for c in changes if isinstance(changes, list) else []:
            src = c.get("from_workspace") if isinstance(c, dict) else None
            if src and src not in taken:
                taken[src] = (await self.pc("read", user.id, path=src))["text"]
        files = await self.hass.async_add_executor_job(build_change, self.hass.config.config_dir, changes, user.is_admin, taken)
        await self._check_scripts(user, files)
        pid = uuid.uuid4().hex[:12]

        def keep():
            os.makedirs(self.folder("waiting", pid), exist_ok=True)
            for i, f in enumerate(files):
                with open(self.folder("waiting", pid, "%d.new" % i), "wb") as out:
                    out.write(f["after"].encode())
        await self.hass.async_add_executor_job(keep)
        p = {"id": pid, "ts": time.time(), "user": user.id, "title": title, "reason": reason, "status": "waiting", "posts": [],
             "diff": "\n".join(f["diff"] for f in files), "files": [{k: f[k] for k in ("path", "new", "added", "removed", "before_sha", "after_sha")} for f in files]}
        return await self._ask(hub, who, p, "\n".join("%s +%d -%d" % (f["path"], f["added"], f["removed"]) for f in files))

    async def _ask(self, hub, who, p: dict, files: str) -> dict:
        """The proposal goes to every approver's chat, and into the list when at least one of them has it."""
        pid = p["id"]
        try:
            self._room(p["user"])   # again: others can have come in while this one was made. Nothing may wait between this and the next line
        except Refused:
            await self._drop(pid)
            raise
        self.proposals.append(p)
        words = "\n" + _lang(self.hass)["words"] % p["words"] if p.get("words") else ""
        t = (_lang(self.hass)["ask"] % {"title": p["title"], "reason": p["reason"] + words, "files": files}).rstrip()
        contact = await self._contact(hub)
        for uid in who:
            try:
                post = await hub.say(uid, t, contact=contact, kind="proposal", ref=pid)
            except Exception as exc:  # noqa: BLE001 - one chat that fails does not stop the others
                _LOGGER.warning("Coder: a proposal was not posted: %s", type(exc).__name__)
                post = None
            if post:
                p["posts"].append(dict(post, user=uid))
        if not p["posts"]:
            self.proposals.remove(p)
            await self._drop(pid)
            raise Refused("No approver has a chat to ask in, so nothing was proposed.")
        await self.save()
        return {"proposal": pid, "status": "waiting", "note": "A person must approve it in the household Chat. Nothing is changed yet."}

    async def _check_scripts(self, user, files) -> None:
        """A .js file is checked with node on the PC. A check that could not be done stops the proposal; a PC without node checks nothing."""
        for f in files:
            if not f["path"].endswith(".js"):
                continue
            try:
                await self.pc("write", user.id, path=".check/check.js", content=f["after"])
                got = await self.pc("run", user.id, wait=CHECK_S + 90, command="node --check check.js", folder=".check", timeout=CHECK_S)
                if got.get("exit_code") is None:
                    raise Refused(got.get("stopped") or "no answer")
            except Refused as exc:
                raise Refused("%s could not be checked, so nothing was proposed (%s). Try again." % (f["path"], str(exc).rstrip("."))) from None
            out = str(got.get("output") or "")
            if got["exit_code"] and "Cannot use import" not in out and "SyntaxError" in out:
                raise Refused("%s would be broken: %s" % (f["path"], clip(out, 600)))

    async def _contact(self, hub):
        """The assistant's own login in the Chat, so the question comes from it: the one that is answering now, else the only one with this
        tool set. None = JARVIS asks."""
        links = await self.assistants()
        now = hub.answering()
        if now in links:
            return now
        mine = [u for u, agent in links.items() if has_tools(self.hass, agent)]
        return mine[0] if len(mine) == 1 else None

    async def _drop(self, pid: str) -> None:
        await self.hass.async_add_executor_job(lambda: shutil.rmtree(self.folder("waiting", pid), ignore_errors=True))

    async def settle_proposal(self, pid: str, user_id: str, approve: bool) -> dict:
        """The click of a signed-in person. Approve starts the change and answers at once; the result follows in the Chat."""
        user = await self.person(user_id)
        if user is None:
            raise Refused(NO_LOGIN)
        async with self.lock:
            p = await self.proposal_for(pid, user)
            if user.id not in await self.approvers():
                raise Refused("You are not an approver.")
            if p["status"] != "waiting":   # one that got too old was decided by nobody: the click hears why it is over
                raise Refused(p["result"] if too_old(p) and not p.get("by") and p.get("result") else "This was decided already.")
            machine = approve and p.get("kind") == "machine"
            if machine:   # from here on it is followed by this click: a reload meanwhile must not do it too
                self.followed.add(pid)
            before = dict(p)
            p.update(status="applying" if approve else "rejected", by=user.id, by_name=user.name or "", decided=time.time())
            try:
                await self.save()
            except BaseException:   # not written down, so not decided: it waits again
                p.clear()
                p.update(before)
                self.followed.discard(pid)
                raise
        _LOGGER.info("Coder: proposal %s %s", pid, "approved" if approve else "rejected")
        if machine:   # touches no file here, so it holds no other change up; the PC does one at a time itself
            self._follow(p, False)
        elif approve:
            self.hass.async_create_task(self._in_turn(p))
        else:
            await self._drop(pid)
            await self._tell(p, _lang(self.hass)["rejected"] % p)
        self._changed(p)
        return self.view(p, user, await self.approvers())

    async def check(self) -> set:
        """The errors Home Assistant's own configuration check finds now."""
        from homeassistant.helpers.check_config import async_check_ha_config_file
        res = await async_check_ha_config_file(self.hass)
        return {"%s: %s" % (getattr(e, "domain", None) or "configuration", e.message) for e in res.errors}

    async def _in_turn(self, p: dict) -> None:
        async with self.work:
            await self._carry_out(p)

    async def _carry_machine(self, p: dict, again: bool) -> None:
        """Hand an approved action to the PC, with the plan that was approved, and wait for the result. When that does not arrive the PC is
        asked for a while how it went, and else the person hears that it is not known. again = Home Assistant was away meanwhile: only ask how it went, never
        ask for the action a second time (the PC would not do it twice either)."""
        try:
            await self._carry_machine_on(p, again)
        finally:
            self.followed.discard(p["id"])

    async def _carry_machine_on(self, p: dict, again: bool) -> None:
        t, got = _lang(self.hass), {}
        try:
            if not again:
                try:
                    got = await self.pc("machine_do", p["user"], wait=MACHINE_DO, proposal=p["id"], by=p.get("by_name") or p.get("by"), plan=p["plan"])
                except NoAnswer:
                    pass          # it can be done all the same, or be on its way: the PC is asked below
                except Refused as exc:
                    got = {"status": "failed", "text": str(exc)}
            end = time.monotonic() + MACHINE_ASK
            last = end + MACHINE_DO
            while got.get("status") not in ("done", "failed", "lost") and time.monotonic() < (last if got.get("status") == "running" else end):
                await asyncio.sleep(MACHINE_POLL)
                try:
                    got = await self.pc("machine_job", p["user"], wait=20, proposal=p["id"])
                except Refused:
                    got = {}
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Coder: the action of proposal %s could not be followed (%s)", p["id"], type(exc).__name__)
        status, key = {"done": ("applied", "machine_done"), "failed": ("failed", "machine_failed")}.get(got.get("status"), ("unknown", "machine_unknown"))
        p.update(status=status)
        text = t[key] % {"title": p["title"], "why": got["text"] if got.get("text") and got.get("status") in ("done", "failed", "lost") else t["machine_lost"]}
        for _ in range(60 if again else 0):   # just after a start the Chat can still be on its way
            if CHAT in self.hass.data:
                break
            await asyncio.sleep(MACHINE_POLL)
        await self._finish(p, text)

    async def _carry_out(self, p: dict) -> None:
        t, config = _lang(self.hass), self.hass.config.config_dir
        run = self.hass.async_add_executor_job
        from homeassistant.util import dt as dt_util
        stamp = "%s-%s" % (dt_util.now().strftime("%Y%m%d-%H%M%S"), p["id"])
        backup = self.folder("backups", stamp)
        full = {}

        def look():
            for i, f in enumerate(p["files"]):
                full[f["path"]] = locate(config, f["path"], True)
                if _digest(full[f["path"]]) != f["before_sha"] or _digest(self.folder("waiting", p["id"], "%d.new" % i)) != f["after_sha"]:
                    raise Refused(t["stale"])

        def save():
            os.makedirs(backup)
            for f in p["files"]:
                if not f["new"]:
                    to = os.path.join(backup, *f["path"].split("/"))
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    shutil.copy2(full[f["path"]], to)
            with open(os.path.join(backup, "about.json"), "w", encoding="utf-8") as out:
                json.dump({k: p[k] for k in ("id", "title", "reason", "files")}, out, indent=1)

        def write():
            for i, f in enumerate(p["files"]):
                with open(self.folder("waiting", p["id"], "%d.new" % i), "rb") as src:
                    _write(full[f["path"]], src.read())

        def back():
            for f in p["files"]:
                if f["new"]:
                    if os.path.exists(full[f["path"]]):
                        os.remove(full[f["path"]])
                else:
                    with open(os.path.join(backup, *f["path"].split("/")), "rb") as src:
                        _write(full[f["path"]], src.read())

        wrote = False
        try:
            before = await self.check()
            await run(look)
            await run(save)
            p["backup"] = "jarvis/coder/backups/" + stamp
            await self._prune()
            await self.save()
            wrote = True
            await run(write)
            new = await self.check() - before
            if new:
                await run(back)
                p.update(status="undone")
                text = t["undone"] % {"title": p["title"], "why": clip("\n".join(sorted(new)), 800)}
            else:
                paths = [f["path"] for f in p["files"]]
                more = [t["backup"] % p["backup"]]
                if any(x.endswith((".py", ".yaml", ".yml", ".json")) for x in paths):
                    more.append(t["restart"])
                elif any(x.endswith((".js", ".css", ".html")) for x in paths):
                    more.append(t["reload"])
                if any(x.startswith(KIT_DIR + "/") for x in paths):
                    more.append(t["kept" if await self._keep_change(p, backup) else "kit"])
                p.update(status="applied")
                text = "\n".join([t["applied"] % p] + more)
        except Refused as exc:
            p.update(status="failed")
            text = t["failed"] % {"title": p["title"], "why": exc}
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Coder: proposal %s failed: %s", p["id"], type(exc).__name__)
            why = type(exc).__name__
            if wrote:
                try:
                    await run(back)
                    why = t["write"]
                except Exception as exc2:  # noqa: BLE001
                    _LOGGER.error("Coder: the files of proposal %s could not be put back (%s); the backup is in %s", p["id"], type(exc2).__name__, p["backup"])
                    why = t["stopped"] + "\n" + t["backup"] % p["backup"]
            p.update(status="failed")
            text = t["failed"] % {"title": p["title"], "why": why}
        await self._finish(p, text)

    async def _finish(self, p: dict, text: str) -> None:
        p["result"] = text
        await self._drop(p["id"])
        done = [x for x in self.proposals if x["status"] not in ("waiting", "applying")]
        for old in done[:-KEEP]:
            self.proposals.remove(old)
        await self.save()
        self._changed(p)
        await self._tell(p, text)

    def _changed(self, p: dict) -> None:
        hub = self.hass.data.get(CHAT)
        if hub:
            for post in p["posts"]:
                hub.proposal_changed(post["conv"], post["user"], p["id"])

    async def _tell(self, p: dict, text: str) -> None:
        """The outcome, in the chat of the person who decided and of the one who asked."""
        p["result"] = text
        await self.save()
        hub = self.hass.data.get(CHAT)
        if hub is None:
            return
        at = {post["user"]: post for post in p["posts"]}
        for uid in dict.fromkeys((p.get("by"), p["user"])):
            if not uid:
                continue
            try:
                await hub.say(uid, text, contact=(at.get(uid) or p["posts"][0]).get("contact"), reply_to=(at.get(uid) or {}).get("id"))
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Coder: an outcome was not posted: %s", type(exc).__name__)


def whole(p):
    """A stored proposal with every field that is used, or None. One that lost something can be read, never approved."""
    if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not p["id"]:
        return None
    blank = {"title": "", "reason": "", "user": "", "diff": "", "status": "failed", "ts": 0, "files": [], "posts": []}
    out = {**p, **{k: v for k, v in blank.items() if not isinstance(p.get(k), (int, float) if k == "ts" else type(v))}}
    row = {"path": str, "new": bool, "added": int, "removed": int, "before_sha": str, "after_sha": str}
    out["files"] = [f for f in out["files"] if isinstance(f, dict) and all(isinstance(f.get(k), t) for k, t in row.items())]
    out["posts"] = [x for x in out["posts"] if isinstance(x, dict) and x.get("conv") and x.get("user")]
    if not isinstance(out.get("words", ""), str):
        del out["words"]
    plan = out.get("plan") if out.get("kind") == "machine" else None
    job = isinstance(plan, dict) and isinstance(plan.get("request"), dict) and all(isinstance(plan.get(k), str) for k in ("title", "effect", "detail", "state"))
    if out.get("kind") == "machine" and not job and out["status"] in ("waiting", "applying"):
        out["status"] = "failed"
    if out["status"] == "waiting" and (out != p or not (out["files"] or job)):
        out["status"] = "failed"
    return out


BLANK = "\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0"   # they look like nothing, but count as letters, marks or signs
QUOTES = re.compile("[\"'`\u00b4\u00ab\u00bb\u02b9-\u02bf\u02c8\u02ca\u02cb\u02dd\u02ee\u02f5\u02f6\u030b\u030e\u05f3\u05f4\u2018-\u201f\u2032-\u2037\u2039\u203a\u2057\u275b-\u275e\u2760\u276e\u276f\u2e42\u3003\u301d-\u301f]+")


def plain_words(text, most: int = 300) -> str:
    """The assistant's own words as one plain line: nothing that looks blank, turns the direction, breaks the line, ends its quotes or
    piles up over other lines. It can then not look like the PC's text."""
    out, marks = [], 0
    for ch in unicodedata.normalize("NFKC", str(text or "")):
        kind = unicodedata.category(ch)
        if ch.isspace():
            ch = " "
        elif kind[0] == "C" or ch in BLANK or "\ufe00" <= ch <= "\ufe0f" or "\U000e0100" <= ch <= "\U000e01ef":
            continue
        marks = marks + 1 if kind[0] == "M" else 0
        if marks <= 3:
            out.append(ch)
    return " ".join(QUOTES.sub("'", "".join(out)).split())[:most].rstrip()


def too_old(p: dict) -> bool:
    """An action on a machine is approved within a day or not at all: it was meant for that moment."""
    return p.get("kind") == "machine" and not 0 <= time.time() - p["ts"] + 300 <= MACHINE_DAY + 300


def has_tools(hass, agent: str) -> bool:
    """Does this conversation agent (entity id) have the Coder tool set ticked?"""
    try:
        from homeassistant.helpers import entity_registry as er
        ent = er.async_get(hass).async_get(agent)
        entry = hass.config_entries.async_get_entry(ent.config_entry_id)
        sub = (getattr(entry, "subentries", None) or {}).get(getattr(ent, "config_subentry_id", None))
        apis = (sub.data if sub else {**entry.data, **entry.options}).get("llm_hass_api") or []
        return API_ID in ([apis] if isinstance(apis, str) else apis)
    except Exception:  # noqa: BLE001
        return False


def _tools() -> list:
    """(name, description, parameters, what it does). user = the signed-in person, a = the arguments."""
    opt, req = vol.Optional, vol.Required

    def shown(got):
        return {k: clip(v) if k == "output" else v for k, v in got.items()}

    async def ls(c, user, a):
        return await c.pc("list", user.id, path=a.get("path") or "")

    async def read(c, user, a):
        return window((await c.pc("read", user.id, path=a["path"]))["text"], a.get("start"), a.get("lines"))

    async def write(c, user, a):
        return await c.pc("write", user.id, path=a["path"], content=a["content"])

    async def delete(c, user, a):
        return await c.pc("delete", user.id, path=a["path"])

    async def run(c, user, a):
        return shown(await c.pc("run", user.id, wait=700, command=a["command"], folder=a.get("folder") or "", timeout=a.get("timeout") or 60))

    async def python(c, user, a):
        return shown(await c.pc("python", user.id, wait=700, code=a["code"], timeout=a.get("timeout") or 60))

    async def pip(c, user, a):
        return shown(await c.pc("pip", user.id, wait=700, packages=a["packages"]))

    async def git(c, user, a):
        return shown(await c.pc("git", user.id, wait=700, args=a["args"], folder=a.get("folder") or ""))

    async def jls(c, user, a):
        path = str(a.get("path") or "").strip().strip("/")
        rel = clean_path(path) if path not in ("", ".", "config") else ""
        return await c.hass.async_add_executor_job(list_files, c.hass.config.config_dir, rel, user.is_admin)

    async def jread(c, user, a):
        rel = clean_path(a["path"])
        text = await c.hass.async_add_executor_job(lambda: read_text(locate(c.hass.config.config_dir, rel, user.is_admin)))
        if a.get("find"):
            hits = [i for i, row in enumerate(text.split("\n"), 1) if a["find"].lower() in row.lower()]
            return {"find": a["find"], "on_lines": hits[:60], "total": len(hits)}
        out = window(text, a.get("start"), a.get("lines"))
        if a.get("save_as"):
            await c.pc("write", user.id, path=a["save_as"], content=text)
            out = {"lines": out["lines"], "saved_in_workspace": a["save_as"]}
        return out

    async def propose(c, user, a):
        return await c.propose(user, a["title"], a["reason"], a["changes"])

    async def vms(c, user, a):
        return {"machines": (await c.pc("machines", user.id))["machines"]}

    async def vm_do(c, user, a):
        return await c.propose_machine(user, a)

    async def proposals(c, user, a):
        c.need()
        c.expire()
        mine = [p for p in c.proposals if user.is_admin or p["user"] == user.id]
        return {"proposals": [{"id": p["id"], "title": p["title"], "status": p["status"], "files": [f["path"] for f in p["files"]], "result": p.get("result") or ""}
                              for p in mine[-15:]]}

    change = vol.Schema({req("path"): str, opt("find"): str, opt("replace"): str, opt("content"): str, opt("from_workspace"): str})
    return [
        ("coder_list_files", "List the files of a folder in your workspace.", {opt("path"): str}, ls),
        ("coder_read_file", "Read a text file of your workspace, with line numbers. start = first line, lines = how many.", {req("path"): str, opt("start"): int, opt("lines"): int}, read),
        ("coder_write_file", "Write a text file in your workspace (replaces it).", {req("path"): str, req("content"): str}, write),
        ("coder_delete_file", "Delete a file or folder of your workspace.", {req("path"): str}, delete),
        ("coder_run_command", "Run a Windows command (cmd) in your workspace and get its output. folder = where to run it; timeout in seconds (at most 300).",
         {req("command"): str, opt("folder"): str, opt("timeout"): int}, run),
        ("coder_run_python", "Run Python code in your workspace and get what it prints.", {req("code"): str, opt("timeout"): int}, python),
        ("coder_pip_install", "Install Python packages from PyPI in your workspace, for example: requests numpy", {req("packages"): str}, pip),
        ("coder_git", "Run git in your workspace. args = what comes after git, for example: commit -am 'first version'", {req("args"): str, opt("folder"): str}, git),
        ("list_jarvis_files", "List files of JARVIS and Home Assistant. JARVIS's own program is in %s." % KIT_DIR, {opt("path"): str}, jls),
        ("read_jarvis_file", "Read a file of JARVIS or Home Assistant, with line numbers. find = only tell on which lines a text is; save_as = copy the whole file into your "
         "workspace instead.", {req("path"): str, opt("start"): int, opt("lines"): int, opt("find"): str, opt("save_as"): str}, jread),
        ("propose_jarvis_change", "Ask a person to approve a change of JARVIS's or Home Assistant's files. Nothing changes until they approve. Each change: path, and find + replace "
         "(find is copied exactly from the file and is there once), or content (the whole new file), or from_workspace (a file of your workspace with the new text).",
         {req("title"): str, req("reason"): str, req("changes"): [change]}, propose),
        ("list_machines", "The virtual machines of the computer that you may see: state, uptime, processors, memory, heartbeat, network, checkpoints.", {}, vms),
        ("propose_machine_action", "Ask a person to approve an action on a virtual machine. Nothing happens until they approve. action: start, shut_down (the system inside "
         "shuts down), restart, turn_off (cuts the power), save, checkpoint_create (name), checkpoint_apply or checkpoint_remove (checkpoint = its id from "
         "list_machines), change (cpus and/or memory_mb; only while the machine is off, so first shut_down, then change, then start, each approved by itself). Every action is tried once: read list_machines afterwards. One action at a time. You run inside the machine with home_assistant: true. When it "
         "goes off you go off with it and cannot start it again, so for that one shut_down, turn_off, save, checkpoint_apply and change are refused. restart "
         "works: the system inside restarts itself. Its processors and memory are changed by its owner, by hand in Hyper-V.",
         {req("machine"): str, req("action"): str, req("reason"): str, opt("checkpoint"): str, opt("name"): str, opt("cpus"): int, opt("memory_mb"): int}, vm_do),
        ("list_proposals", "The changes and actions you proposed and whether they were approved.", {}, proposals)]


def _register_api(hass, coder) -> None:
    from homeassistant.helpers import llm

    def result(data):
        cls = getattr(llm, "ToolResult", None)   # 2026.12 on; a plain dict is deprecated there
        return cls(data=data) if cls else data

    class _Tool(llm.Tool):
        integration = DOMAIN

        def __init__(self, name, description, parameters, act):
            self.name, self.description, self.parameters, self._act = name, description, vol.Schema(parameters), act

        async def async_call(self, hass, tool_input, llm_context):
            return result(await self._answer(tool_input, llm_context))

        async def _answer(self, tool_input, llm_context):
            user = await coder.person(getattr(llm_context.context, "user_id", None) if llm_context.context else None)
            if user is None:
                return {"error": NO_LOGIN}
            try:
                return await self._act(await coder.ready(), user, self.parameters(dict(tool_input.tool_args or {})))
            except Refused as exc:
                return {"error": str(exc)}
            except vol.Invalid as exc:
                return {"error": "Wrong arguments: %s" % exc}
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Coder: %s failed: %s", self.name, type(exc).__name__)
                return {"error": "That did not work (%s)." % type(exc).__name__}

    tools = [_Tool(*row) for row in _tools()]

    class _Api(llm.API):
        async def async_get_api_instance(self, llm_context):
            user = await coder.person(getattr(llm_context.context, "user_id", None) if llm_context.context else None)
            return llm.APIInstance(api=self, api_prompt=PROMPT if user else NOT_NOW, llm_context=llm_context, tools=tools if user else [])

    old = hass.data.get(DATA + "_api")
    if old is True:
        return   # an older Home Assistant cannot take a tool set back: the first one stays, it reads everything at call time
    if callable(old):
        old()
    hass.data[DATA + "_api"] = llm.async_register_api(hass, _Api(hass=hass, id=API_ID, name=API_NAME)) or True


async def card_view(c) -> dict:
    """What the card in the settings shows; the key never leaves this file."""
    c.need()
    c.expire()
    bots = await c.assistants()
    people = [u for u in await c.hass.auth.async_get_users() if u.is_active and not u.system_generated and u.id not in bots]
    changes = await c.hass.async_add_executor_job(kept, c.hass.config.config_dir)
    return {"kept": [{"id": r["id"], "title": str(r.get("title") or r["id"]), "files": [f["path"] for f in r["files"]], "attention": bool(r.get("attention"))} for r in changes],
            "url": c.settings["url"], "key_set": bool(c.settings["key"]), "chat": CHAT in c.hass.data,
            "waiting": sum(p["status"] == "waiting" for p in c.proposals),
            "people": sorted(({"id": u.id, "name": u.name or "?", "admin": u.is_admin, "on": u.id in c.settings["approvers"]} for u in people),
                             key=lambda u: u["name"].casefold())}


async def change_settings(c, msg) -> dict:
    c.need()
    new = dict(c.settings)
    if "url" in msg:
        new["url"] = clean_url(msg["url"])
        if new["url"] != c.settings["url"] and "key" not in msg:
            new["key"] = ""   # a key never goes to another address than the one it was typed for
    if "key" in msg:
        new["key"] = msg["key"].strip()
        if any(ord(ch) < 33 or ord(ch) > 126 for ch in new["key"]):
            raise Refused("The key is one word.")
    if "approvers" in msg:
        if not set(msg["approvers"]) <= {p["id"] for p in (await card_view(c))["people"]}:
            raise Refused("Unknown person.")
        new["approvers"] = list(dict.fromkeys(msg["approvers"]))
    if "forget" in msg:
        await c.forget(msg["forget"])
    c.settings = new
    await c.save()
    return await card_view(c)


async def try_pc(c, user) -> dict:
    got = await c.pc("info", user.id, wait=40)
    return {"ready": got.get("ready") is True, "own_user": got.get("own_user") is True}


async def _answer(hass, connection, msg, work) -> None:
    try:
        connection.send_result(msg["id"], await work(await hass.data[DATA].ready()))
    except Refused as exc:
        connection.send_error(msg["id"], "refused", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/coder"})
@websocket_api.async_response
async def ws_coder(hass, connection, msg):
    await _answer(hass, connection, msg, card_view)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/coder_settings", vol.Optional("url"): str, vol.Optional("key"): vol.All(str, vol.Length(max=200)),
                                  vol.Optional("approvers"): [str], vol.Optional("forget"): str})
@websocket_api.async_response
async def ws_coder_settings(hass, connection, msg):
    await _answer(hass, connection, msg, lambda c: change_settings(c, msg))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "jarvis/coder_test"})
@websocket_api.async_response
async def ws_coder_test(hass, connection, msg):
    await _answer(hass, connection, msg, lambda c: try_pc(c, connection.user))


@websocket_api.websocket_command({vol.Required("type"): "jarvis/coder_proposal", vol.Required("proposal"): str})
@websocket_api.async_response
async def ws_coder_proposal(hass, connection, msg):
    async def look(c):
        return c.view(await c.proposal_for(msg["proposal"], connection.user), connection.user, await c.approvers())
    await _answer(hass, connection, msg, look)


@websocket_api.websocket_command({vol.Required("type"): "jarvis/coder_decide", vol.Required("proposal"): str, vol.Required("approve"): bool})
@websocket_api.async_response
async def ws_coder_decide(hass, connection, msg):
    await _answer(hass, connection, msg, lambda c: c.settle_proposal(msg["proposal"], connection.user.id, msg["approve"]))


def clean_url(value: str) -> str:
    """"" or http(s)://host[:port]."""
    text = value.strip().rstrip("/")
    if text and not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+", text):
        raise Refused("The address looks like http://192.0.2.10:8906")
    return text


def register(hass) -> None:
    """Offer the tool set and the commands. Safe to call again (a reload)."""
    try:
        from homeassistant.helpers.storage import Store
        coder = hass.data.get(DATA)
        if coder is None:
            coder = hass.data[DATA] = Coder(hass, Store(hass, 1, STORE_KEY, private=True, atomic_writes=True))
        for cmd in (ws_coder, ws_coder_settings, ws_coder_test, ws_coder_proposal, ws_coder_decide):
            websocket_api.async_register_command(hass, cmd)
        _register_api(hass, coder)
        hass.async_create_task(coder.reapply())   # step 721
        hass.async_create_task(coder.resume())    # an action on a machine that Home Assistant's own restart cut off
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("The Coder tool set is not offered: %s", exc)


async def async_remove(hass) -> None:
    """JARVIS is removed: the tool set, the settings and the key go; the backups in <config>/jarvis go with that folder."""
    old = hass.data.pop(DATA + "_api", None)
    if callable(old):
        old()
    coder = hass.data.pop(DATA, None)
    if coder is not None:
        await coder.store.async_remove()
        folder = os.path.join(hass.config.config_dir, "jarvis", "coder_applied")   # nothing to put back into another install
        await hass.async_add_executor_job(lambda: shutil.rmtree(folder, ignore_errors=True))
