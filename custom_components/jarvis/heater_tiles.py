"""Clean Jarvis step 622: one on/off switch per heater room that also says what the heater does ("Auto - heating", "On - target reached" ...).

Why a file: the heater switch of a room is the helper "<Room> heater switch" (an input_boolean, label "Heater switch") and the
controller writes what the room does into "<Room> heater status" (an input_text, label "Heater status"). A tile on the Rooms page
shows one entity: the helper only says On / Off, what YOU chose, never that the heater is heating on its own. A template switch can
mirror the helper as its state and the text as an attribute "status", which the tile shows (state_content: status). Home Assistant's
screen "Helpers > Template" cannot give a template switch an attribute, so this ONE generated YAML file is the only way (the only
reason for it); everything else about the heating stays in the screens.

What JARVIS writes (only in a house with the option "Presence heating" on, only for rooms that have a heater, the helper and, when
there is one, the status text; the rooms are read live, nothing names a room or a device):
  /config/templates.yaml (or the file your own "template: !include <file>" line names): one template switch per heater room,
  unique_id jh_heater_switch_<room id>, default entity id switch.<room>_heater_switch. They stand between two marker comments and
  only that block is rewritten: your other entries, comments and !include lines stay as they are written. When the block cannot be
  added that safely, nothing is written. The file as it was is kept once as <file>.jarvis-backup. Switching the switch switches the helper (the
  controller then does what a hand switch means).
  /config/configuration.yaml: when it has no "template:" line at all, ONE line "template: !include templates.yaml" with a comment
  line above it ("Jarvis Home heater switches"); added once only (the same lines are never added twice). UNDO: delete those two
  lines and the switches in templates.yaml (or call heater_tiles.undo), then restart Home Assistant. When configuration.yaml has its
  own template: lines that JARVIS cannot extend safely (entries written inside the file, a folder include), nothing is written and
  a line in the log says so.

A new heater room gets its switch at the next sync; Home Assistant's own "template.reload" brings it in (a first "template:" line
needs one Home Assistant restart, the log says so).
"""
from __future__ import annotations

import logging
import os
import re
import shutil

_LOGGER = logging.getLogger(__name__)

UID_PREFIX = "jh_heater_switch_"
DEFAULT_FILE = "templates.yaml"
MARK = "# Jarvis Home heater switches (step 622): one switch per heater room, with a status text. Delete this line and the next one to undo."
INCLUDE_RE = re.compile(r"^template\s*:\s*!include\s+(\S+)\s*$", re.M)
ANY_TEMPLATE_RE = re.compile(r"^template\s*:", re.M)
UNKNOWN = "['unknown', 'unavailable', 'none', '']"
BEGIN = "# >>> Jarvis Home heater switches (made by JARVIS: rewritten when the rooms change)"
END = "# <<< Jarvis Home heater switches"
BLOCK_RE = re.compile(r"^[ \t]*# >>> Jarvis Home heater switches[^\n]*\n.*?^[ \t]*# <<< Jarvis Home heater switches[^\n]*(?:\n|\Z)", re.M | re.S)
OLD_HEADER = "# Made by JARVIS (heater switches, step 622); other entries in this file are left alone."   # the whole-file form before the markers


def slug(text) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").casefold()).strip("_")


def room_helpers(home: dict) -> dict:
    """{area id: (room name, input_boolean, input_text or None)} for every heater room that has its Heater switch helper."""
    from . import heating_rooms as hr
    ents = home.get("entities") or {}
    out = {}
    for a in hr.heater_rooms(home):
        sw = sorted(e for e, v in ents.items() if e.startswith("input_boolean.") and v.get("area_id") == a
                    and hr._labelled(home, v.get("labels"), hr.SWITCH))
        if not sw:
            continue
        tx = sorted(e for e, v in ents.items() if e.startswith("input_text.") and v.get("area_id") == a
                    and hr._labelled(home, v.get("labels"), hr.STATUS))
        name = ((home.get("areas") or {}).get(a) or {}).get("name") or a
        out[a] = (name, sw[0], tx[0] if tx else None)
    return out


def switch_config(area_id: str, name: str, helper: str, status) -> dict:
    """One template switch (the layout of Home Assistant's template integration, an item of a "switch:" list)."""
    if status:
        # step 714: a text that says the opposite of the switch ("On - ..." while it is off) is not shown: the controller has yet to write it
        text = ("{% set s = states('" + status + "') %}{% set on = is_state('" + helper + "', 'on') %}"
                "{% if s not in " + UNKNOWN + " and s.startswith('On') == on %}{{ s }}{% else %}{{ 'On' if on else 'Off' }}{% endif %}")
    else:
        text = "{{ 'On' if is_state('" + helper + "', 'on') else 'Off' }}"
    return {"name": "%s Heater" % name, "unique_id": UID_PREFIX + area_id,
            "default_entity_id": "switch.%s_heater_switch" % slug(name), "icon": "mdi:radiator",
            "state": "{{ is_state('" + helper + "', 'on') }}",
            "turn_on": [{"action": "input_boolean.turn_on", "target": {"entity_id": helper}}],
            "turn_off": [{"action": "input_boolean.turn_off", "target": {"entity_id": helper}}],
            "attributes": {"status": text}}


def wanted(home: dict) -> list:
    rooms = room_helpers(home).items()
    return [switch_config(a, n, h, s) for a, (n, h, s) in sorted(rooms, key=lambda kv: (kv[1][0].casefold(), kv[0]))]


def _is_ours(item) -> bool:
    return isinstance(item, dict) and str(item.get("unique_id") or "").startswith(UID_PREFIX)


def merge(data, new: list):
    """(data, changed): `data` is the template file's list (None when empty). The template switches with our unique ids are replaced
    by `new` (in the block that held the first of them, else in a block of their own at the end); everything else stays as it is."""
    import copy
    if data is None:
        data = []
    if not isinstance(data, list):
        raise ValueError("the template file is not a list")
    out, placed = [], False
    for block in data:
        items = block.get("switch") if isinstance(block, dict) else None
        if not isinstance(items, list) or not any(_is_ours(i) for i in items):
            out.append(block)
            continue
        keep = [i for i in items if not _is_ours(i)]
        if new and not placed:
            keep = keep + copy.deepcopy(new)
            placed = True
        nb = dict(block)
        if keep:
            nb["switch"] = keep
        else:
            nb.pop("switch")
        if nb:
            out.append(nb)
    if new and not placed:
        out.append({"switch": copy.deepcopy(new)})
    return out, out != data


def _read_yaml(p: str):
    if not os.path.exists(p):
        return None
    try:
        from homeassistant.util.yaml import load_yaml
        return load_yaml(p)
    except ImportError:   # outside Home Assistant (tests)
        import yaml
        with open(p, encoding="utf-8") as fh:
            return yaml.safe_load(fh)


def _dump_yaml(data) -> str:
    try:
        from homeassistant.util.yaml import dump
        return dump(data)
    except ImportError:
        import yaml
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=10000)


def _write(p: str, text: str) -> None:
    tmp = p + ".jarvis-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, p)


def _backup_once(p: str) -> None:
    b = p + ".jarvis-backup"
    if os.path.exists(p) and not os.path.exists(b):
        shutil.copyfile(p, b)


def _parse(text: str, p: str):
    """The text read as Home Assistant reads the file (a copy next to it, so relative !include lines resolve)."""
    tmp = p + ".jarvis-check.yaml"
    _write(tmp, text)
    try:
        return _read_yaml(tmp) or []
    finally:
        os.remove(tmp)


def _ours(data) -> list:
    return [i for block in data or [] if isinstance(block, dict) and isinstance(block.get("switch"), list)
            for i in block["switch"] if _is_ours(i)]


def _own_layout(text: str) -> bool:
    """True when the text holds something a YAML rewrite would lose: a comment or a tag."""
    return any(line.strip() != OLD_HEADER and re.search(r"(^|\s)(#|![A-Za-z])", line) for line in text.splitlines())


def with_block(p: str, data, new: list) -> str:
    """The new text of the template file `p` (read as `data`): the marked block holds `new`, everything else stays byte for byte.
    ValueError when that cannot be done safely."""
    others = merge(data, [])[0]
    text = _read_text(p)
    nl = "\r\n" if "\r\n" in text else "\n"
    rest = BLOCK_RE.sub("", text)
    rest_data = _parse(rest, p)
    if _ours(rest_data):   # written without markers by an earlier version: rewritten only when nothing of yours can be lost
        if _own_layout(rest):
            raise ValueError("it has comments or !include lines next to heater switches written without markers; remove those "
                             "switches from it and they are added again")
        rest, rest_data = (_dump_yaml(others) if others else ""), others
    if not rest_data:
        rest = "".join(line for line in rest.splitlines(True) if line.strip() not in ("[]", "{}", OLD_HEADER))
    if rest and not rest.endswith("\n"):
        rest += nl
    out = rest
    if new:
        indent = ""
        if rest_data:
            m = re.search(r"^( *)-(?:\s|$)", rest, re.M)
            if not m:
                raise ValueError("its list is not written one entry per line")
            indent = m.group(1)
        block = [BEGIN] + _dump_yaml([{"switch": new}]).rstrip("\n").split("\n") + [END]
        out += "".join(indent + line + nl for line in block)
    elif not rest_data:
        out += "[]" + nl
    check = _parse(out, p)
    if merge(check, [])[0] != others or _ours(check) != new:
        raise ValueError("the heater switches cannot be added without changing other entries")
    return out


def target_file(config_text: str):
    """(file name, include line to add): the file the configuration's own "template: !include" names; with no "template:" line at all
    the default file and True; None when the configuration has template entries JARVIS cannot extend."""
    m = INCLUDE_RE.search(config_text or "")
    if m:
        return m.group(1).strip("'\""), False
    if ANY_TEMPLATE_RE.search(config_text or ""):
        return None
    return DEFAULT_FILE, True


def add_include(config_text: str, name: str = DEFAULT_FILE) -> str:
    base = config_text or ""
    if MARK in base or INCLUDE_RE.search(base):
        return base
    nl = "\r\n" if "\r\n" in base else "\n"
    if base and not base.endswith(("\n", "\r")):
        base += nl
    return base + MARK + nl + "template: !include " + name + nl


def _read_text(p: str) -> str:
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8", newline="") as fh:
        return fh.read()


def ensure_files(config_dir: str, home: dict) -> dict:
    """Runs in the executor. {"changed": the template file was written, "include_added", "skipped": reason or None, "file", "count"}."""
    res = {"changed": False, "include_added": False, "skipped": None, "file": None, "count": 0}
    cfg_p = os.path.join(config_dir, "configuration.yaml")
    text = _read_text(cfg_p)
    new = wanted(home)
    res["count"] = len(new)
    tgt = target_file(text)
    if tgt is None:
        res["skipped"] = "configuration.yaml has its own template: entries that JARVIS does not extend"
        return res
    name, add_line = tgt
    res["file"] = name
    p = os.path.join(config_dir, name)
    if not new and not os.path.exists(p):
        return res
    try:
        data = _read_yaml(p) or []   # None or {}: an empty file or comments only
        out = with_block(p, data, new) if merge(data, new)[1] else None
    except Exception as exc:  # noqa: BLE001 - a hand-made layout is never rewritten
        res["skipped"] = "%s left as it is: %s" % (name, exc)
        return res
    if out is not None:
        _backup_once(p)
        _write(p, out)
        res["changed"] = True
    if add_line and new and os.path.exists(cfg_p):
        _backup_once(cfg_p)
        _write(cfg_p, add_include(text, name))
        res["include_added"] = True
    return res


def undo(config_dir: str) -> dict:
    """The reverse of ensure_files: our switches out of the template file, our marked include line out of configuration.yaml."""
    res = {"changed": False, "include_removed": False}
    cfg_p = os.path.join(config_dir, "configuration.yaml")
    text = _read_text(cfg_p)
    tgt = target_file(text)
    name = tgt[0] if tgt and not tgt[1] else DEFAULT_FILE
    p = os.path.join(config_dir, name)
    if os.path.exists(p):
        data = _read_yaml(p) or []
        if merge(data, [])[1]:
            out = with_block(p, data, [])
            if [line for line in out.splitlines() if line.strip() not in ("", "[]")]:
                _write(p, out)
            else:
                os.remove(p)
            res["changed"] = True
    if MARK in text:
        out, skip = [], False
        for ln in text.splitlines(keepends=True):
            if ln.strip() == MARK:
                skip = True
                continue
            if skip and INCLUDE_RE.match(ln.strip()):
                skip = False
                continue
            skip = False
            out.append(ln)
        _write(cfg_p, "".join(out))
        res["include_removed"] = True
    return res


async def async_sync(hass, home: dict) -> dict:
    """Called by the Presence heating sync once the helpers are there. `home` = heating_rooms.read_home(hass)."""
    res = await hass.async_add_executor_job(ensure_files, hass.config.config_dir, home)
    if res.get("skipped"):
        _LOGGER.warning("JARVIS heater switches: nothing written (%s)", res["skipped"])
    elif res.get("include_added"):
        _LOGGER.warning("JARVIS heater switches: a 'template:' line was added to configuration.yaml; restart Home Assistant once to "
                        "load the %d heater switch(es)", res.get("count", 0))
    elif res.get("changed"):
        try:
            await hass.services.async_call("template", "reload", {}, blocking=True)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("JARVIS heater switches: the template file changed but Home Assistant did not reload it (%s); restart it once", exc)
    if not res.get("skipped") and not res.get("include_added"):
        # also on an unchanged file: after a first install the switches only exist once Home Assistant was restarted
        await _area_of_new(hass, home)
    return res


async def _area_of_new(hass, home: dict) -> None:
    """A new template switch is put in its room's area (the Rooms page lists it there)."""
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        for a in room_helpers(home):
            eid = reg.async_get_entity_id("switch", "template", UID_PREFIX + a)
            ent = reg.async_get(eid) if eid else None
            if ent is not None and not ent.area_id:
                reg.async_update_entity(eid, area_id=a)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS heater switches: area not set: %s", exc)
