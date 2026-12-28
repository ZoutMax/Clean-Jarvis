"""Clean Jarvis optional "Rooms dashboard" (step 182, jh_opt_rooms; auto-layout step 270). Off by default; admin only.

A storage dashboard "Rooms" (address jh_rooms_url, default dashboard-rooms; icon mdi:floor-plan, in the sidebar, for every
login) with one drag-and-drop tab ("sections" view, built-in cards only) per Home Assistant area that has real devices.

  * The layout (step 270, the same on every tab): the room's camera(s) big on top (one picture per section, at most two per
    row, full width on a phone), then a packed grid of kind groups in this order: Presence & climate, Lights, Heaters, Doors &
    windows, Switches & media, Modes & scripts, Energy. Empty groups are left out. The groups are stacked in a few columns
    (one section per column, balanced by height) so short groups never leave holes; a small room gets 1-2 columns, a big one
    up to 4 (max_columns follows the room, so a few cards never spread over the screen). Lights with a dimmer get a brightness
    slider, a heater's power select its options. A device's media entities are one tile (TV + its remote + a cast player of
    the same name), shown only while it is reachable; a meter shows power and today's energy, not every total; a presence
    sensor's other readings (light level) are left out. Names are never stored: tiles and pictures show Home Assistant's
    current names (the apps lead them), the tab title follows the area's name.
  * Auto-layout: a tab JARVIS laid out and nobody changed since (JARVIS remembers a fingerprint per tab) is laid out again
    whenever the room changes: a new, moved, renamed or removed device lands in the right group at once. Once the owner edits
    a tab (pencil, top right), that tab is the owner's: from then on a new device's tile is only ADDED to its kind group on
    that tab (or a new group at the end), nothing is moved or deleted. "Arrange all tabs again" (Settings > Optional pages,
    jarvis/rooms_sync with relayout) lays every room tab out afresh and hands them back to auto-layout.
  * Switching it on in Settings > Optional pages: the panel creates the dashboard with Home Assistant's own command
    (lovelace/dashboards/create, in the administrator's own login) when no dashboard has that address yet, then asks
    jarvis/rooms_sync (admin only). A dashboard that was never saved is filled with a tab per room.
  * ADOPTS an existing dashboard at that address: it is never rebuilt or reordered. The first run only remembers what is in
    the rooms now and what is on the dashboard, and adds nothing (a tab that already has exactly the auto-layout is taken
    into auto-layout).
  * Runs every 5 minutes and 30 seconds after an area, device or entity registry change. Something that was offered once
    (and then removed by hand from an owner's tab) is never added again. A tab deleted by hand is not made again.
  * Moves (step 185, the app leads the rooms): a device that changed area takes its OWN cards (top-level cards of its
    entities) from the old room's tab to its kind group on the new room's tab, unchanged. Cards of devices that did not change
    area are never touched, also when placed on another tab by hand.
  * Camera pictures (step 450): tap, hold and double-tap are "none" (a press opens no pop-up video; the camera control pad
    keeps the press). Every run adds that to a camera picture card that has no action of its own, on every tab; an action the
    owner chose is kept.
  * Heater colours (step 714): the switch of a heater room that has a status text is shown grey only while the heater is off. Home
    Assistant colours a tile only while its entity is on, and in Auto the switch is off, so each status has a coloured tile of the
    status text (orange heating, green target reached, blue waiting or door open; a press switches the same switch) and visibility
    conditions show one tile at a time: an "On - ..." colour only while the switch is on, an "Auto - ..." one only while it is off, so a
    press changes the tile at once, before the text is written again. Heater tiles from an older layout, on every tab, get this once.
  * Heater copies (step 722): a heater's entity with its tile in a tab's Heaters group loses a second, unchanged card in another
    of this page's groups on that tab. The owner's own cards and headings are left.
  * Renames and removals (step 450): the memory holds the entity id of every registered entity under its stable registry id.
    A run finds an entity renamed in Settings > Entities and puts the new entity id on every card (stacks, conditions, entity
    lists), then drops the cards of entities that were removed from the registry or are disabled (an entity that was never in
    the registry is left alone; a re-enabled entity is offered again).
  * The memory (what was offered, where each entity was, the fingerprints, per dashboard address) is JARVIS's own private
    store in <config>/.storage (jarvis.rooms_dashboard), never a file elsewhere.
  * Left out on purpose (rules, never lists): hidden, disabled and settings/diagnostic entities, power estimates (an "estimate" in the name), camera
    extras (everything on a camera's device but its motion / person sensors: IR lamp, privacy, reboot and clock buttons,
    *_live twins, extra streams), tamper, voltage and current, service devices (add-ons, weather, prices) and private things:
    persons, trackers, phones and tablets (the Home Assistant app), bank and chat integrations and health / wearable
    readings. Cameras are in sections only administrators see, unless jh_rooms_cams_all is on.
Switching it off stops the changes; the dashboard stays as it is (it is the owner's; delete it in Settings > Dashboards).
Everything follows Home Assistant's registries; nothing names one home.
"""
from __future__ import annotations

import copy
import hashlib
import itertools
import json
import logging
import math
import re
from datetime import datetime as _datetime, timedelta, timezone as _timezone

_LOGGER = logging.getLogger(__name__)

KEY = "jh_opt_rooms"
URL_KEY = "jh_rooms_url"
CAMS_KEY = "jh_rooms_cams_all"
DEFAULT_URL = "dashboard-rooms"   # Home Assistant needs a hyphen; what Settings > Dashboards suggests for "Rooms"
TITLE = "Rooms"
ICON = "mdi:floor-plan"
STORE_KEY = "jarvis.rooms_dashboard"
EVERY = timedelta(minutes=5)
SETTLE = 30                       # seconds after a registry change
UNAVAILABLE_DAYS = 3              # step 526: unavailable this long = not shown (cameras excepted)
MAX_COLUMNS = 4
_STATE = "jh_rooms_dashboard"

# ---- what belongs on a room tab (rules, not lists of entities)
SKIP_DOMAINS = {"person", "device_tracker", "zone", "conversation", "tts", "stt", "wake_word", "ai_task", "update",
                "event", "assist_satellite", "calendar", "todo", "weather", "sun", "image", "notify", "tag"}
PRIVATE_PLATFORMS = re.compile(r"mobile_app|bank|household_chat|chat", re.I)
CLUTTER_WORD = re.compile(r"\bestimate\b|_estimate(_|$)", re.I)   # "(estimate)" virtual power / energy meters
CLUTTER_ID = re.compile(r"cell_motion|_ir_lamp|tamper|_reboot|set_system_date_and_time|minor_?stream|sub_?stream|_live$|_live_\d+$")
CLUTTER_SENSOR_CLASSES = {"voltage", "current"}
ENERGY_CLASSES = {"power", "energy"}
CAMERAS = "Cameras"
PRESENCE, LIGHTS, HEATERS, DOORS, SWITCHES, MODES, ENERGY = ("Presence & climate", "Lights", "Heaters", "Doors & windows",
                                                            "Switches & media", "Modes & scripts", "Energy")
KINDS = [PRESENCE, LIGHTS, HEATERS, DOORS, SWITCHES, MODES, ENERGY]   # step 270: the order of the groups on every tab
DOOR_CLASSES = {"door", "window", "opening", "garage_door"}
CLIMATE_CLASSES = {"presence", "occupancy", "motion", "temperature", "humidity"}
MODE_DOMAINS = {"input_boolean", "input_select", "input_number", "input_button", "input_datetime", "input_text", "scene",
                "script", "automation", "counter", "timer"}
MEDIA_DOMAINS = ("media_player", "remote")
HEATER_DEVICE_DOMAINS = ("switch", "fan", "select", "number")   # a heater device's switch (or plug shown as a fan), power level
TODAY = re.compile(r"today|daily|(^|[_\s])day($|[_\s])", re.I)   # an energy meter of the day (name or id says so)
_URL_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
# heights in tile rows, to balance the columns (a heading is smaller, a tile with a slider or options is two rows)
_H_HEAD, _H_TILE, _H_FEATURE, _H_CAM_WIDE = 0.75, 1.0, 2.0, 9.0
_TARGET = 7.0                      # about this many rows per column before another column is worth it


def clean_url(value) -> str:
    """The dashboard address: lower-case letters, digits and hyphens with at least one hyphen (Home Assistant's rule), at most
    64 characters. Empty: the default. Raises ValueError otherwise."""
    if value in (None, ""):
        return DEFAULT_URL
    if not isinstance(value, str):
        raise ValueError("The address must be text")
    v = value.strip().strip("/").lower()
    if not v:
        return DEFAULT_URL
    if len(v) > 64 or not _URL_RE.match(v):
        raise ValueError("Use lower-case letters, digits and at least one hyphen, e.g. dashboard-rooms")
    return v


def view_path(area_id: str) -> str:
    return str(area_id).replace("_", "-")


class Home:
    """What exists in Home Assistant now, as plain data (the builders are tested without Home Assistant).

    areas: [{area_id, name, icon}] in Home Assistant's order; devices: {id: {name, name_by_user, area_id, entry_type,
    private}}; entities: [{id, entity_id, device_id, area_id, platform, hidden_by, disabled_by, entity_category, labels,
    device_class, original_device_class, capabilities}]; states: {entity_id: {state, attributes}}; heaters / private: entity
    id sets; admins: user ids (for the camera sections)."""

    def __init__(self, areas, devices, entities, states, heaters=(), private=(), admins=(), cams_all=False):
        self.areas, self.devices, self.entities, self.states = list(areas), dict(devices), list(entities), dict(states)
        self.heaters, self.private, self.admins = set(heaters), set(private), set(admins)
        self.cams_all = cams_all is True
        self._twins = None   # step 302: {camera: its "(fast stream)" twin}, worked out once per run
        if not self.cams_all and not self.admins:   # never write a camera section nobody (or everybody) would see by mistake
            raise ValueError("no active administrator")

    def device_name(self, device_id) -> str:
        d = self.devices.get(device_id) or {}
        return d.get("name_by_user") or d.get("name") or ""

    def device_class(self, e):
        st = self.states.get(e["entity_id"]) or {}
        return (st.get("attributes") or {}).get("device_class") or e.get("device_class") or e.get("original_device_class")

    def fast_twins(self) -> dict:
        """Step 302: {camera entity: its "(fast stream)" twin}. A twin is a camera entity named "<name> (fast stream)" (for
        example a Generic Camera on a clean restream of the same camera, which Home Assistant's stream worker plays without
        dropped frames); its camera is the one on the same device, else the one whose name or device name is <name>, else the
        only other camera in the twin's area. Unclear (two candidates): no twin. Read live every run, nothing stored."""
        if self._twins is not None:
            return self._twins
        cams = [e for e in self.entities if e["entity_id"].startswith("camera.") and not e.get("disabled_by")]
        nm = lambda e: str(((self.states.get(e["entity_id"]) or {}).get("attributes") or {}).get("friendly_name") or "")
        twins = [e for e in cams if FAST_TWIN.search(nm(e))]
        real = [e for e in cams if not FAST_TWIN.search(nm(e)) and e["entity_id"] in self.states]
        out = {}
        for tw in sorted(twins, key=lambda e: e["entity_id"]):
            base = FAST_TWIN.sub("", nm(tw)).strip().casefold()
            dev = tw.get("device_id")
            match = [r for r in real if dev and r.get("device_id") == dev]
            if not match and base:
                match = [r for r in real if nm(r).strip().casefold() == base
                         or self.device_name(r.get("device_id")).strip().casefold() == base]
            if not match and self.area_of(tw):
                match = [r for r in real if self.area_of(r) == self.area_of(tw)]
            if len(match) == 1 and match[0]["entity_id"] not in out:
                out[match[0]["entity_id"]] = tw["entity_id"]
        self._twins = out
        return out

    def keep(self, e) -> bool:
        """The same filter for the first build and every later run."""
        eid = e["entity_id"]
        domain = eid.split(".")[0]
        if domain == "camera" and eid in self.fast_twins().values():   # step 302: a twin is shown inside its camera's card
            return False
        if e.get("hidden_by") or e.get("disabled_by") or e.get("entity_category"):
            return False
        if domain in SKIP_DOMAINS or eid in self.private:
            return False
        if PRIVATE_PLATFORMS.search(e.get("platform") or ""):
            return False
        st = self.states.get(eid) or {}
        if CLUTTER_WORD.search(eid) or CLUTTER_WORD.search(str((st.get("attributes") or {}).get("friendly_name") or "")):
            return False
        if "settings" in (e.get("labels") or ()) or CLUTTER_ID.search(eid):
            return False
        d = self.devices.get(e.get("device_id"))
        if d and (d.get("entry_type") == "service" or d.get("private")):   # add-ons, weather, prices; a phone or tablet
            return False
        if eid not in self.states:
            return False
        if domain != "camera" and self.long_dead(eid):   # step 526: e.g. a TV gone from the network
            return False
        dc = self.device_class(e)
        if domain == "sensor" and dc in CLUTTER_SENSOR_CLASSES:
            return False
        if domain == "binary_sensor" and dc == "tamper":
            return False
        return True

    def long_dead(self, eid) -> bool:
        """Step 526: unavailable for UNAVAILABLE_DAYS or more (by its last change). Unknown timing: not long dead."""
        st = self.states.get(eid) or {}
        if st.get("state") != "unavailable":
            return False
        try:
            since = _datetime.fromisoformat(str(st["last_changed"]).replace("Z", "+00:00"))
            if since.tzinfo is None:
                since = since.replace(tzinfo=_timezone.utc)
            return (_datetime.now(_timezone.utc) - since).days >= UNAVAILABLE_DAYS
        except (KeyError, ValueError, TypeError):
            return False

    def area_of(self, e):
        if e.get("area_id"):
            return e["area_id"]
        d = self.devices.get(e.get("device_id"))
        return d.get("area_id") if d else None

    def room_entities(self) -> dict:
        """{area_id: [entities]} for every area that has something to show."""
        out = {}
        for e in self.entities:
            a = self.area_of(e)
            if a and self.keep(e):
                out.setdefault(a, []).append(e)
        return out

    def is_energy(self, e) -> bool:
        return e["entity_id"].startswith("sensor.") and self.device_class(e) in ENERGY_CLASSES

    def is_heater(self, e) -> bool:
        return e["entity_id"] in self.heaters

    def offline(self, e) -> bool:
        return (self.states.get(e["entity_id"]) or {}).get("state") == "unavailable"

    def name(self, e) -> str:
        st = self.states.get(e["entity_id"]) or {}
        return ((st.get("attributes") or {}).get("friendly_name") or e["entity_id"]).lower()

    def twins(self, device_id) -> set:
        """The device and its twins: devices with the same name (one app's cloud and local entries of one device)."""
        name = self.device_name(device_id).strip().casefold()
        if not device_id or not name:
            return {device_id} if device_id else set()
        return {k for k in self.devices if self.device_name(k).strip().casefold() == name} | {device_id}

    def dims(self, e) -> bool:
        """A light with brightness (registry capabilities, so the layout does not change while it is offline)."""
        caps = e.get("capabilities")
        if caps is None:
            caps = (self.states.get(e["entity_id"]) or {}).get("attributes") or {}
        modes = (caps or {}).get("supported_color_modes") or []
        return any(m not in ("onoff", "unknown") for m in modes)


FAST_TWIN = re.compile(r"\s*\(fast stream\)\s*$", re.I)   # step 302: a camera's fast-stream twin, by its name


def okey(area_id, e) -> str:
    """The memory key: the area and the entity's stable registry id (a renamed entity id is still the same entity)."""
    return "%s|%s" % (area_id, e.get("id") or e["entity_id"])


# ---- cards
def heading(text):
    return {"type": "heading", "heading": text, "heading_style": "title"}


NO_TAP = ("tap_action", "hold_action", "double_tap_action")


def picture(eid, home=None):
    card = {"type": "picture-entity", "entity": eid, "camera_view": "live", "show_state": False,   # live video, not stills
            "grid_options": {"columns": "full"}}
    for k in NO_TAP:   # step 450: a press on the live picture opens nothing (no pop-up video; the control pad keeps the press)
        card[k] = {"action": "none"}
    twin = home.fast_twins().get(eid) if home is not None else None
    if twin:   # step 302: the picture from the fast-stream twin, the name (live) and the tap from the camera itself
        card["camera_image"] = twin
    return card


def twin_cards(home: Home, cfg) -> int:
    """Step 302: every picture card of a camera that has a "(fast stream)" twin shows the twin's picture under the camera's own
    (live) name: a card on the twin itself becomes a card on its camera with the twin as camera_image; a card on the camera
    gets the twin as camera_image. Returns how many cards changed."""
    twins = home.fast_twins()
    if not twins:
        return 0
    back = {tw: cam for cam, tw in twins.items()}
    n = 0

    def walk(obj):
        nonlocal n
        if isinstance(obj, dict):
            if obj.get("type") == "picture-entity":
                ent = obj.get("entity")
                if ent in back:
                    obj["entity"], obj["camera_image"] = back[ent], ent
                    n += 1
                elif ent in twins and obj.get("camera_image") in (None, "", ent):
                    obj["camera_image"] = twins[ent]
                    n += 1
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    walk(cfg)
    return n


def no_tap_cards(cfg) -> int:
    """Step 450: every picture card of a camera gets tap, hold and double-tap "none" where it has no action of its own (a card
    from an older layout, or one the owner moved or added). An action the owner chose is never changed. Returns how many
    cards changed."""
    n = 0

    def walk(obj):
        nonlocal n
        if isinstance(obj, dict):
            if obj.get("type") == "picture-entity" and str(obj.get("entity") or "").startswith("camera."):
                missing = [k for k in NO_TAP if k not in obj]
                for k in missing:
                    obj[k] = {"action": "none"}
                n += 1 if missing else 0
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    walk(cfg)
    return n


def eids_now(home: Home) -> dict:
    """{entity registry id: entity id} for every registered entity now (the memory for renames, step 450)."""
    return {e["id"]: e["entity_id"] for e in home.entities if e.get("id")}


def renames_since(home: Home, known) -> dict:
    """Step 450: {old entity id: new entity id} for every entity whose registry id is in the memory under another entity id.
    The registry id is stable, so a rename in Settings > Entities is found on the next run, however many renames there were."""
    now = eids_now(home)
    return {old: now[i] for i, old in (known or {}).items() if i in now and now[i] != old}


def gone_entities(home: Home, known) -> set:
    """Step 450: entity ids whose cards can never work again: every disabled entity, and every entity JARVIS saw in the
    registry earlier that is now neither registered (by its registry id or its entity id) nor has a state. An entity that was
    never in the registry (a YAML entity) is never dropped, and an empty registry (read too early) drops nothing.
    Step 609 (2026-12-12, the owner): every hidden entity too (Settings > Entities > Visible off, or hidden by its integration),
    in every section, like Home Assistant's own area page; it is offered again once it is visible."""
    twins = set(home.fast_twins().values())   # a hidden "(fast stream)" twin is shown inside its camera's card (step 302)
    gone = {e["entity_id"] for e in home.entities if e.get("disabled_by") or (e.get("hidden_by") and e["entity_id"] not in twins)}
    if not home.entities:
        return gone
    ids, eids = {e.get("id") for e in home.entities}, {e["entity_id"] for e in home.entities}
    for i, eid in (known or {}).items():
        if i not in ids and eid not in eids and eid not in home.states:
            gone.add(eid)
    return gone


_ENTITY_KEYS = ("entity", "camera_image", "entity_id")   # entity_id: the target of a card's action


def rename_cards(cfg, renames: dict) -> int:
    """Step 450: the entity of every card (also inside stacks, a card's visibility conditions, an entity list) follows a rename.
    Returns how many references changed."""
    n = 0

    def swap(v):
        nonlocal n
        if isinstance(v, str) and v in renames:
            n += 1
            return renames[v]
        return v

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in list(obj.items()):
                if k in _ENTITY_KEYS and isinstance(v, str):
                    obj[k] = swap(v)
                elif k == "entities" and isinstance(v, list):
                    for i, x in enumerate(v):
                        if isinstance(x, str):
                            v[i] = swap(x)
                        else:
                            walk(x)
                else:
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    if renames:
        walk(cfg)
    return n


def drop_cards(cfg, gone) -> int:
    """Step 450: cards of entities in `gone` leave the dashboard (also inside stacks; a stack left empty goes too; an entity
    list on a card loses the entry). Headings and other cards stay. Returns how many cards or entries were removed."""
    gone = set(gone)
    n = 0

    def referenced(c):
        return isinstance(c, dict) and ((isinstance(c.get("entity"), str) and c["entity"] in gone) or heater_of(c) in gone)

    def walk(obj):
        nonlocal n
        if isinstance(obj, dict):
            if isinstance(obj.get("entities"), list):
                keep = [x for x in obj["entities"] if not ((isinstance(x, str) and x in gone) or referenced(x))]
                n += len(obj["entities"]) - len(keep)
                obj["entities"] = keep
            for k, v in obj.items():
                if k == "cards" and isinstance(v, list):
                    keep = []
                    for c in v:
                        if referenced(c):
                            n += 1
                            continue
                        walk(c)
                        if isinstance(c, dict) and c.get("type") in ("vertical-stack", "horizontal-stack", "grid") \
                                and isinstance(c.get("cards"), list) and not c["cards"]:
                            continue   # a stack that lost its last card
                        keep.append(c)
                    obj[k] = keep
                else:
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    if gone:
        walk(cfg)
    return n


def _groups(cfg):
    """Every heading on the dashboard with the cards after it up to the next heading: [(view index, section, heading index, count)]."""
    out = []
    for vi, v in enumerate((cfg or {}).get("views") or []):
        for s in (v.get("sections") or []) if isinstance(v, dict) else []:
            cs = s.get("cards") if isinstance(s, dict) else None
            if not isinstance(cs, list):
                continue
            for i, c in enumerate(cs):
                if isinstance(c, dict) and c.get("type") == "heading":
                    j = i + 1
                    while j < len(cs) and not (isinstance(cs[j], dict) and cs[j].get("type") == "heading"):
                        j += 1
                    out.append((vi, s, i, j - i - 1))
    return out


def empty_groups(cfg, before=None) -> int:
    """Step 610 (2026-12-12, the owner): a group heading with no card left under it goes, and a section left without cards goes
    too. Only JARVIS's own group headings (the kinds, Cameras) or a heading whose cards were all dropped in this run (`before`:
    the headings that still had cards before the drop, by view and text); an owner's own empty heading stays. When a card of
    that group is shown again, place() makes the group again. Returns how many headings were removed."""
    mine = set(KINDS) | {CAMERAS}
    n = 0
    for vi, sec, i, count in reversed(_groups(cfg)):
        h = sec["cards"][i]
        if count == 0 and (h.get("heading") in mine or (vi, h.get("heading")) in (before or set())):
            del sec["cards"][i]
            n += 1
    for v in (cfg or {}).get("views") or []:
        if isinstance(v, dict) and isinstance(v.get("sections"), list):
            keep = [x for x in v["sections"] if not (isinstance(x, dict) and isinstance(x.get("cards"), list) and not x["cards"])]
            if len(keep) != len(v["sections"]):
                v["sections"] = keep
    return n


def climate_features(home: Home, e) -> tuple:
    """Step 611: a climate entity's tile shows its controls on the card: target temperature (+ / -) and the entity's own
    modes as one-click icon buttons (never a dropdown); an icon of its own, else mdi:thermostat (some thermostats have none, so
    the tile was blank). Returns (features, icon)."""
    st = home.states.get(e["entity_id"]) or {}
    attrs = st.get("attributes") or {}
    feats = []
    sf = attrs.get("supported_features")
    if not isinstance(sf, int) or sf & 3:   # unknown: assume it has a target; a known mask needs bit 1 or 2
        feats.append({"type": "target-temperature"})
    modes = [m for m in (attrs.get("hvac_modes") or []) if isinstance(m, str)]
    mode = {"type": "climate-hvac-modes", "style": "icons"}
    if modes:
        mode["hvac_modes"] = modes
    feats.append(mode)
    icon = attrs.get("icon") or e.get("icon") or e.get("original_icon") or "mdi:thermostat"
    return feats, icon


def climate_cards(home: Home, cfg, done) -> set:
    """Step 611: tile cards of climate entities (new, from an older layout, or the owner's own) get the controls and the icon
    once, where the card has none of its own; a feature list or icon the owner set is never changed, and a card the owner
    stripped later is not filled again (done = the climate entities handled before). Returns the entities changed."""
    changed = set()
    by_eid = {e["entity_id"]: e for e in home.entities}

    def walk(obj):
        if isinstance(obj, dict):
            eid = str(obj.get("entity") or "")
            if obj.get("type") == "tile" and eid.startswith("climate.") and eid in by_eid and eid not in done:
                feats, icon = climate_features(home, by_eid[eid])
                if "features" not in obj:
                    obj["features"], obj["features_position"] = feats, "bottom"
                    changed.add(eid)
                if "icon" not in obj:
                    obj["icon"] = icon
                    changed.add(eid)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    walk(cfg)
    return changed


HEATER_COLOURS = (("orange", ("heating",)), ("green", ("reached",)), ("blue", ("waiting", "door")))   # step 714: keys of heating_rooms.STATUS_WORDS


def heater_status_id(home: Home, e):
    """Step 714: the status text (input_text labelled "Heater status") of the room a heater switch was made for; None: it has none."""
    area = str(e.get("unique_id") or "")[len("jh_heater_switch_"):]
    return next(iter(sorted(x["entity_id"] for x in home.entities if x["entity_id"].startswith("input_text.") and home.area_of(x) == area
                            and not x.get("disabled_by") and not x.get("hidden_by") and _jh_target_slider(x))), None)


def heater_of(card):
    """Step 714: the heater switch a coloured status tile stands for; None: another card."""
    if not isinstance(card, dict) or "color" not in card or not str(card.get("entity") or "").startswith("input_text."):
        return None
    act = card.get("icon_tap_action")
    target = act.get("target") if isinstance(act, dict) and act.get("perform_action") == "switch.toggle" else None
    return target.get("entity_id") if isinstance(target, dict) and isinstance(target.get("entity_id"), str) else None


def heater_visible(status_id: str, switch_id: str, colour=None) -> list:
    """Step 714: when a heater's tile of this colour shows (None: the switch's own grey tile, whenever no colour does)."""
    from .heating_rooms import STATUS_MODES, status_texts

    def state(eid, value):
        return {"condition": "state", "entity": eid, "state": value}
    ors = [{"condition": "and", "conditions": [state(status_id, [t for t in status_texts(*words) if t.startswith(mode)]),
                                               state(switch_id, "on" if mode == "On" else "off")]}
           for c, words in HEATER_COLOURS if colour in (None, c) for mode in STATUS_MODES]
    one = {"condition": "or", "conditions": ors}
    return [one if colour else {"condition": "not", "conditions": [one]}]   # Home Assistant's "not" of a list is "not all of them"


def _heater_visible_first(status_id: str, colour=None) -> list:
    """The conditions of the first version of step 714 (the text alone), to recognise its tiles."""
    from .heating_rooms import status_texts
    texts = [t for c, words in HEATER_COLOURS if colour in (None, c) for t in status_texts(*words)]
    return [{"condition": "state", "entity": status_id, "state" if colour else "state_not": texts}]


def heater_tiles(card: dict, status_id: str) -> list:
    """Step 714: one heater switch tile -> itself (grey: off, or no status) and a tile of the status text per colour, one of them
    visible at a time. They look the same (the room's name, the text) and a press or a hold does the same as on the switch's tile."""
    eid = card["entity"]

    def same(action, default):   # what the switch's tile does, asked from a tile of another entity
        action = action if isinstance(action, dict) else {"action": default}
        if action.get("action") == "toggle":
            return dict({k: v for k, v in action.items() if k != "action"},
                        action="perform-action", perform_action="switch.toggle", target={"entity_id": eid})
        return dict(action, entity=eid) if action.get("action") == "more-info" and "entity" not in action else dict(action)
    out = [dict(copy.deepcopy(card), visibility=heater_visible(status_id, eid))]
    for colour, _words in HEATER_COLOURS:
        c = {k: copy.deepcopy(v) for k, v in card.items() if k not in ("state_content",)}
        c.update(entity=status_id, color=colour, tap_action=same(card.get("tap_action"), "more-info"),
                 icon_tap_action=same(card.get("icon_tap_action"), "toggle"), hold_action=same(card.get("hold_action"), "more-info"),
                 visibility=heater_visible(status_id, eid, colour))
        c.setdefault("name", [{"type": "area"}, {"type": "text", "text": "Heater"}])   # the switch's own name, live: "<Room> Heater"
        out.append(c)
    return out


def heater_cards(home: Home, cfg, done) -> set:
    """Step 714: every heater switch tile without a colour or condition of its own gets the coloured tiles, once per switch (done =
    the switches handled before, so tiles the owner takes away stay away). Tiles of the first version get today's conditions, unless the
    owner changed them. Returns the switches changed."""
    every = heater_ids(home)
    ids = {k: v for k, v in every.items() if k not in done}
    changed = set()

    def newer(c):
        sw = (heater_of(c) or c.get("entity")) if isinstance(c, dict) and c.get("type") == "tile" else None
        colour = c.get("color") if sw and heater_of(c) else None
        if sw in every and c.get("visibility") == _heater_visible_first(every[sw], colour):
            c["visibility"] = heater_visible(every[sw], sw, colour)
            changed.add(sw)

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "cards" and isinstance(v, list):
                    out = []
                    for c in v:
                        if isinstance(c, dict) and c.get("type") == "tile" and c.get("entity") in ids and not {"color", "visibility"} & set(c):
                            changed.add(c["entity"])
                            out += heater_tiles(c, ids[c["entity"]])
                        else:
                            newer(c)
                            walk(c)
                            out.append(c)
                    obj[k] = out
                else:
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    if every:
        walk(cfg)
    return changed


def plain_heaters(home: Home, cfg) -> int:
    """Step 714: the status text of a heater switch's tile is gone: its coloured tiles leave and the switch's own tile shows always
    again (Home Assistant hides a card whose condition names a missing entity). Returns how many tiles changed."""
    live = {e["entity_id"] for e in home.entities if not e.get("disabled_by")} | set(home.states)
    n = 0

    def gone(c):
        vis = c.get("visibility") if isinstance(c, dict) and c.get("type") == "tile" else None
        text = re.search(r'"(input_text\.[a-z0-9_]+)"', json.dumps(vis)) if vis else None
        return bool(text) and text.group(1) not in live and (
            heater_of(c) is not None or vis in (heater_visible(text.group(1), c.get("entity")), _heater_visible_first(text.group(1))))

    def walk(obj):
        nonlocal n
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "cards" and isinstance(v, list):
                    n += sum(1 for c in v if gone(c))
                    v[:] = [c for c in v if not (gone(c) and heater_of(c))]
                    for c in v:
                        if gone(c):
                            c.pop("visibility")
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    if home.entities:
        walk(cfg)
    return n


def heater_ids(home: Home) -> dict:
    """{heater switch: its room's status text} for every heater switch that has one."""
    return {e["entity_id"]: s for e in home.entities if _jh_tpl_switch(e) and (s := heater_status_id(home, e))}


_GENERATED_KEYS = {"type", "entity", "state_content", "grid_options", "color", "name", "tap_action", "icon_tap_action",
                   "hold_action", "visibility", "features", "features_position", "hide_state"}


def _own_heater_card(home: Home, card: dict, e) -> bool:
    """Step 722: the card is one this page writes for heater entity e (today's or an older layout's, a coloured status tile too),
    with nothing of the owner's on it: no other key, name, icon, action or condition."""
    eid = e["entity_id"]
    if card.get("type") != "tile" or set(card) - _GENERATED_KEYS:
        return False
    if heater_of(card) == eid:
        if card["color"] not in [c for c, _words in HEATER_COLOURS]:
            return False
    elif "color" in card:
        return False
    if card.get("name") not in (None, [{"type": "area"}, {"type": "text", "text": "Heater"}]):
        return False
    actions = (None, {"action": "toggle"}, {"action": "more-info"}, {"action": "more-info", "entity": eid},
               {"action": "perform-action", "perform_action": "switch.toggle", "target": {"entity_id": eid}})
    if any(card.get(k) not in actions for k in ("tap_action", "icon_tap_action", "hold_action")):
        return False
    if card.get("state_content") not in (None, ["status"]) or card.get("grid_options") not in (None, {"columns": "full"}):
        return False
    if "features" in card and card["features"] != card_for(home, e, HEATERS).get("features"):
        return False
    known = {eid, heater_status_id(home, e) if _jh_tpl_switch(e) else None}

    def own(cond) -> bool:
        if not isinstance(cond, dict):
            return False
        if cond.get("condition") in ("and", "or", "not"):
            return all(own(c) for c in cond.get("conditions") or [])
        return cond.get("condition") == "state" and cond.get("entity") in known
    return all(own(c) for c in card.get("visibility") or [])


def heater_copies(home: Home, cfg) -> int:
    """Step 722: a heater's entity that has its tile in a tab's Heaters group has no second, plain card in another of this page's
    groups on that tab (an older layout put it there). A card the owner changed, a card under the owner's own heading (or under
    none) and every card of another kind stay. Returns how many cards were removed."""
    by_eid = {e["entity_id"]: e for e in home.entities}
    rooms = home.room_entities()

    def of(card):
        return (heater_of(card) or card.get("entity")) if isinstance(card, dict) and card.get("type") == "tile" else None

    def heats(eid) -> bool:
        e = by_eid.get(eid)
        return e is not None and kind_of(home, e, _Ctx(home, rooms.get(home.area_of(e)) or [])) == HEATERS
    n = 0
    for view in (cfg or {}).get("views") or []:
        sections = view.get("sections") if isinstance(view, dict) else None
        grouped = []             # [(section, [(card, the heading above it)])]
        for s in sections if isinstance(sections, list) else []:
            if not isinstance(s, dict) or not isinstance(s.get("cards"), list):
                continue
            head, cards = None, []
            for c in s["cards"]:
                if isinstance(c, dict) and c.get("type") == "heading":
                    head = c.get("heading")
                cards.append((c, head))
            grouped.append((s, cards))
        shown = {of(c) for _s, cards in grouped for c, head in cards if head == HEATERS}
        shown = {eid for eid in shown if isinstance(eid, str) and heats(eid)}
        if not shown:
            continue
        for s, cards in grouped:
            keep = [c for c, head in cards if not (head in KINDS and head != HEATERS and of(c) in shown
                                                   and _own_heater_card(home, c, by_eid[of(c)]))]
            n += len(cards) - len(keep)
            s["cards"] = keep
    return n


def cards_for(home: Home, e, kind=None) -> list:
    """The card(s) of an entity: one, but a heater switch with a status text has one per colour (step 714)."""
    card = card_for(home, e, kind)
    status = heater_status_id(home, e) if _jh_tpl_switch(e) else None
    return heater_tiles(card, status) if status else [card]


def climate_ids(home: Home) -> set:
    return {e["entity_id"] for e in home.entities if e["entity_id"].startswith("climate.")}


def card_for(home: Home, e, kind=None):
    """A tile with Home Assistant's own (live) name, never a stored one; a slider or options where they help."""
    eid = e["entity_id"]
    if eid.startswith("camera."):
        return picture(eid, home)
    domain = eid.split(".")[0]
    card = {"type": "tile", "entity": eid}
    if domain == "button" or (domain == "select" and e.get("platform") == "tapo_control"):
        card["hide_state"] = True   # step 526: a button is "unknown" until pressed; show a plain tappable tile
    if _jh_tpl_switch(e):   # step 622: shows the status text, a press switches the helper behind it
        card["state_content"] = ["status"]
        card["tap_action"] = {"action": "toggle"}
        card["icon_tap_action"] = {"action": "toggle"}
        card["grid_options"] = {"columns": "full"}
    if domain == "climate":
        card["features"], card["icon"] = climate_features(home, e)
        card["features_position"] = "bottom"
    elif domain == "light" and home.dims(e):
        card["features"], card["features_position"] = [{"type": "light-brightness"}], "bottom"
    elif domain == "select" and kind == HEATERS:
        card["features"], card["features_position"] = [{"type": "select-options"}], "bottom"
    if domain in MEDIA_DOMAINS and kind == SWITCHES:   # a TV or speaker that is switched off at the wall: no dead tile
        card["visibility"] = [{"condition": "state", "entity": eid, "state_not": "unavailable"}]
    return card


def _cams_visibility(home: Home, section: dict) -> dict:
    """A section that shows a camera: administrators only, unless the setting says everyone."""
    if not home.cams_all and any(str(c.get("entity", "")).startswith("camera.") for c in section.get("cards", [])):
        section["visibility"] = [{"condition": "user", "users": sorted(home.admins)}]
    return section


class _Ctx:
    """What a room's entities say about each other (camera devices, sensing devices, heater devices)."""

    def __init__(self, home: Home, ents):
        self.camera_devices = {e.get("device_id") for e in ents if e["entity_id"].startswith("camera.") and e.get("device_id")}
        self.tpl_heat = any(_jh_tpl_switch(e) for e in ents)   # step 622
        self.sensing_devices = {e.get("device_id") for e in ents if e.get("device_id")
                                and e["entity_id"].split(".")[0] in ("sensor", "binary_sensor") and home.device_class(e) in CLIMATE_CLASSES}
        heat = set()
        for e in home.entities:   # the whole home: a heater's twin may be in no room
            if e.get("device_id") and (e["entity_id"].startswith("climate.") or home.is_heater(e)):
                heat |= home.twins(e["device_id"])
        for k, d in home.devices.items():   # a device labelled heater (or manual_heater), and its twins
            if {"heater", "manual_heater"} & set(d.get("labels") or ()):
                heat |= home.twins(k)
        self.heater_devices = heat


def _jh_target_slider(e) -> bool:
    """jh-heat-290 (step 290): an input_number labelled "Heating target" (heating_rooms.is_target_slider) goes in the Heaters
    section of its room (kept in step 270's kind_of at the merge, before the climate / heater test; test_step290.RoomsDashboard)."""
    eid = str(e.get("entity_id") or "")
    labels = {str(l).strip().casefold().replace(" ", "_") for l in (e.get("labels") or ())}
    return ((eid.startswith("input_number.") and "heating_target" in labels)
            or (eid.startswith("input_boolean.") and "heater_switch" in labels)      # jh-heatsw-545: a room's heater on/off switch
            or (eid.startswith("input_text.") and "heater_status" in labels))        # ... and its status text


def _jh_tpl_switch(e) -> bool:
    """Step 622: the template switch heater_tiles.py makes for a heater room (state = the room's heater switch helper, attribute status)."""
    return (str(e.get("entity_id") or "").startswith("switch.") and e.get("platform") == "template"
            and str(e.get("unique_id") or "").startswith("jh_heater_switch_"))


def kind_of(home: Home, e, ctx: _Ctx):
    """The group of an entity on a room tab; None: not shown (a camera's or a sensor's extras)."""
    eid = e["entity_id"]
    domain, dc, dev = eid.split(".")[0], home.device_class(e), e.get("device_id")
    if domain == "camera":
        return CAMERAS
    if _jh_tpl_switch(e):   # step 622: the room's heater switch with its status text
        return HEATERS
    if ctx.tpl_heat and (eid.startswith("input_boolean.") or eid.startswith("input_text.")) and _jh_target_slider(e):
        return None             # ... stands in for the two helpers behind it (the helper switch and its status text)
    if dev and dev in ctx.camera_devices:   # a camera's motion / person sensors go with its picture; its switches never
        return CAMERAS if domain == "binary_sensor" else None
    if home.is_energy(e):
        return ENERGY
    if domain == "binary_sensor" and dc in DOOR_CLASSES:
        return DOORS
    if (domain == "climate" or home.is_heater(e) or (domain in HEATER_DEVICE_DOMAINS and dev in ctx.heater_devices)
            or _jh_target_slider(e)):   # jh-heat-290: a room's heating target slider
        return HEATERS
    if domain == "light":
        return LIGHTS
    if domain in ("sensor", "binary_sensor"):
        if dc in CLIMATE_CLASSES:
            return PRESENCE
        if dev and dev in ctx.sensing_devices:   # a presence / climate sensor's other readings (light level ...): noise
            return None
        return SWITCHES
    if domain in MODE_DOMAINS:
        return MODES
    return SWITCHES


def _by_name(home: Home, e):
    return (home.name(e), e["entity_id"])


def groups_of(home: Home, ents) -> tuple:
    """(cameras, groups): cameras = [(camera entity, [its sensors])] by name; groups = {kind: [entities]} in a fixed order
    (names, never the state, so a device going offline does not reshuffle the tab)."""
    ctx = _Ctx(home, ents)
    raw = {}
    for e in ents:
        k = kind_of(home, e, ctx)
        if k:
            raw.setdefault(k, []).append(e)
    cam_list = sorted([e for e in raw.pop(CAMERAS, []) if e["entity_id"].startswith("camera.")] if CAMERAS in raw else [],
                      key=lambda e: (home.device_name(e.get("device_id")).lower(), _by_name(home, e)))
    extras = {}
    for e in [e for e in ents if kind_of(home, e, ctx) == CAMERAS and not e["entity_id"].startswith("camera.")]:
        extras.setdefault(e.get("device_id"), []).append(e)
    cams, used = [], set()
    for c in cam_list:
        dev = c.get("device_id")
        mine = [] if (dev in used or not dev) else sorted(extras.get(dev, []), key=lambda e: _by_name(home, e))
        used.add(dev)
        cams.append((c, mine))
    groups = {}
    for kind in KINDS:
        members = raw.get(kind) or []
        if kind == ENERGY:
            members = _energy_compact(home, members)
            members.sort(key=lambda e: (home.device_name(e.get("device_id")).lower(), home.device_class(e) != "power", _by_name(home, e)))
        elif kind == SWITCHES:
            members = sorted(_media_compact(home, members), key=lambda e: _by_name(home, e))
        else:
            members = sorted(members, key=lambda e: _by_name(home, e))
        if members:
            groups[kind] = members
    return cams, groups


def _energy_compact(home: Home, members) -> list:
    """Per device: its power and ONE energy meter (today's when there is one; a lifetime total only when it is the only one)."""
    by_dev, out = {}, []
    for e in members:
        (by_dev.setdefault(e.get("device_id"), []) if e.get("device_id") else out).append(e)
    for dev, es in by_dev.items():
        power = [e for e in es if home.device_class(e) == "power"]
        energy = sorted([e for e in es if home.device_class(e) != "power"],
                        key=lambda e: (not (TODAY.search(e["entity_id"]) or TODAY.search(home.name(e))), e["entity_id"]))
        out += power + energy[:1]
    return out


def _media_compact(home: Home, members) -> list:
    """One tile per media device: a TV's player, its remote and a cast player of the same name are one thing."""
    seen = {}
    media = sorted([e for e in members if e["entity_id"].split(".")[0] in MEDIA_DOMAINS],
                   key=lambda e: (e["entity_id"].split(".")[0] != "media_player", e["entity_id"]))
    for e in media:
        key = (home.device_name(e.get("device_id")) or home.name(e)).strip().casefold()
        if key not in seen:
            seen[key] = e
    return [e for e in members if e["entity_id"].split(".")[0] not in MEDIA_DOMAINS] + list(seen.values())


def _group_cards(home: Home, kind, members) -> list:
    tiles = [c for e in members for c in cards_for(home, e, kind)]
    head = heading(kind)
    conds = [t["visibility"][0] for t in tiles if t.get("visibility") and kind != HEATERS]   # step 714: one heater tile always shows
    if conds and len(conds) == len(tiles):   # every tile hides while unreachable: the heading too
        head["visibility"] = [conds[0]] if len(conds) == 1 else [{"condition": "or", "conditions": conds}]
    return [head] + tiles


def _cards_height(cards) -> float:
    """Tile rows of a list of cards in one column (a heading spans the row, tiles go two by two)."""
    h, row = 0.0, []
    for c in cards + [None]:
        if heater_of(c):   # step 714: in the place of the switch's own tile
            continue
        if c is None or c.get("type") == "heading":
            for i in range(0, len(row), 2):
                h += max(row[i:i + 2])
            row = []
            if c is not None:
                h += _H_HEAD
            continue
        row.append(_H_TILE + len(c["features"]) * (_H_FEATURE - _H_TILE) if c.get("features") else _H_TILE)
    return h


def _partition(heights, offsets) -> list:
    """Split the ordered groups into len(offsets) non-empty runs, keeping the order, so the tallest column (offset = what is
    above it, e.g. the cameras) is as short as possible. Returns the run lengths."""
    n, k = len(heights), len(offsets)
    best, best_cut = None, None
    for cut in itertools.combinations(range(1, n), k - 1):
        bounds = (0,) + cut + (n,)
        tallest = max(offsets[i] + sum(heights[bounds[i]:bounds[i + 1]]) for i in range(k))
        if best is None or tallest < best - 1e-9:
            best, best_cut = tallest, bounds
    return [best_cut[i + 1] - best_cut[i] for i in range(k)]


def layout_view(home: Home, area, ents) -> dict:
    """Step 270: one room tab (see the module text): cameras on top, then the kind groups packed in balanced columns."""
    cams, groups = groups_of(home, ents)
    blocks = [_group_cards(home, k, groups[k]) for k in KINDS if k in groups]
    heights = [_cards_height(b) for b in blocks]
    g, nc = len(blocks), len(cams)
    if g == 0:
        ncols = 2 if nc else 1
    else:
        ncols = max(min(g, 2), min(MAX_COLUMNS, g, math.ceil(sum(heights) / _TARGET)))
        if nc and ncols < 2:
            ncols = 2
        if nc >= 2 and ncols == 3:   # two or more cameras share the width evenly: two per row
            ncols = 4 if g >= 4 else 2
    sections = []
    side = 0
    if nc == 1 and ncols >= 3:       # one camera in a wide tab: it takes two columns, groups run down beside it
        side = ncols - 2
        spans = [2]
        cam_h = _H_CAM_WIDE
    else:                            # cameras over the whole width, two per row (a phone shows one under the other)
        spans = [ncols if nc == 1 else max(1, ncols // 2)] * nc
        if nc > 1 and nc % 2:
            spans[-1] = ncols
        cam_h = 0.0
    for (cam, extras), span in zip(cams, spans):
        sec = {"type": "grid", "cards": [picture(cam["entity_id"], home)] + [card_for(home, e, CAMERAS) for e in extras]}
        if span > 1:
            sec["column_span"] = span
        sections.append(_cams_visibility(home, sec))
    if g:
        bottom = ncols - side
        n_stacks = min(g, side + bottom)
        offsets = [0.0] * min(side, n_stacks) + [cam_h] * (n_stacks - min(side, n_stacks))
        runs = _partition(heights, offsets)
        n_bottom = n_stacks - min(side, n_stacks)
        i = 0
        for j, run in enumerate(runs):
            cards = [c for b in blocks[i:i + run] for c in b]
            i += run
            sec = {"type": "grid", "cards": cards}
            if j < side:
                sec["row_span"] = 2
            if j == len(runs) - 1 and j >= side and n_bottom < bottom:   # fewer groups than columns: the last fills the row
                sec["column_span"] = bottom - n_bottom + 1
            sections.append(sec)
    return {"type": "sections", "title": area["name"], "path": view_path(area["area_id"]),   # no icon: the tab shows the room name (step 574)
            "max_columns": ncols, "sections": sections}


def build(home: Home) -> dict:
    """A whole dashboard: one tab per area with something to show, in Home Assistant's area order."""
    rooms = home.room_entities()
    return {"title": TITLE, "views": [layout_view(home, a, rooms[a["area_id"]]) for a in home.areas if rooms.get(a["area_id"])]}


def fingerprint(view) -> str:
    """What JARVIS remembers of a tab it laid out: when the tab still has it, nobody changed the tab since."""
    return hashlib.sha256(json.dumps(view, sort_keys=True, ensure_ascii=True).encode()).hexdigest()[:24]


def shown_ids(home: Home, ents) -> set:
    """The entity ids the auto-layout shows for these entities (after the compact rules)."""
    cams, groups = groups_of(home, ents)
    return {c["entity_id"] for c, _ in cams} | {e["entity_id"] for _, xs in cams for e in xs} | \
           {e["entity_id"] for ms in groups.values() for e in ms}


def ids_in(obj, known) -> set:
    """Every known entity id that appears anywhere in this part of the config (cards, features, conditions...)."""
    return set(re.findall(r'"([a-z0-9_]+\.[a-z0-9_]+)"', json.dumps(obj))) & set(known)


def _all_keys(home: Home, rooms) -> set:
    return {okey(a, e) for a, es in rooms.items() for e in es}


def areas_now(home: Home) -> dict:
    """{entity registry id: area} for every entity in an area now (the memory for moves, step 185)."""
    return {(e.get("id") or e["entity_id"]): a for e in home.entities if (a := home.area_of(e))}


def _only_headings(section) -> bool:
    cards = section.get("cards") if isinstance(section, dict) else None
    return isinstance(cards, list) and all(isinstance(c, dict) and c.get("type") == "heading" for c in cards)


def _is_cam_section(s) -> bool:
    return isinstance(s, dict) and any(isinstance(c, dict) and c.get("type") == "picture-entity"
                                       and str(c.get("entity", "")).startswith("camera.") for c in s.get("cards") or [])


def place(home: Home, view, kind, cards) -> str:
    """Step 270, an owner's tab: put these cards in their kind group, never moving anything. A camera: a new camera section
    after the last one (or on top); anything else: after the last card of the group's heading (in whatever section the owner
    put it), or a new group at the end. Returns where it went."""
    secs = view.setdefault("sections", [])
    if kind == CAMERAS:
        if cards and str(cards[0].get("entity", "")).startswith("camera."):
            at = max([i + 1 for i, s in enumerate(secs) if _is_cam_section(s)] or [0])
            secs.insert(at, _cams_visibility(home, {"type": "grid", "cards": list(cards)}))
            return CAMERAS
        kind = SWITCHES if not cards else kind
    for s in secs:
        if not isinstance(s, dict) or not isinstance(s.get("cards"), list):
            continue
        cs = s["cards"]
        for i, c in enumerate(cs):
            if isinstance(c, dict) and c.get("type") == "heading" and c.get("heading") == kind:
                j = i + 1
                while j < len(cs) and not (isinstance(cs[j], dict) and cs[j].get("type") == "heading"):
                    j += 1
                cs[j:j] = list(cards)
                if "visibility" in c and not all(isinstance(x, dict) and x.get("visibility") for x in cs[i + 1:j + len(cards)]):
                    c.pop("visibility", None)   # a group that was all hidden-when-off gets a tile that is always there
                return kind
    secs.append(_cams_visibility(home, {"type": "grid", "cards": [heading(kind)] + list(cards)}))
    return kind


def move_cards(home: Home, views, seen, current, offered, auto=()) -> list:
    """Step 185 (the app leads the rooms): for every entity whose area changed since the last run (seen -> current), its
    own cards (top-level cards whose "entity" is that entity) leave the OLD room's tab and go, unchanged, to their kind group
    on the new room's tab (step 270; an auto-layout tab simply gets it at its next layout). Only real area changes count, so
    a card placed on another room's tab by hand stays where it is, and nothing else is touched. A section emptied by the
    move (only its heading left) goes too. No tab on one side: nothing moves. Returns notes."""
    by_path = {v.get("path"): v for v in views if isinstance(v, dict)}
    names = {a["area_id"]: a["name"] for a in home.areas}
    by_key = {(e.get("id") or e["entity_id"]): e for e in home.entities}
    notes = []
    for k, old in sorted(seen.items()):
        new, e = current.get(k), by_key.get(k)
        if not old or not new or old == new or e is None:
            continue
        src, dst = by_path.get(view_path(old)), by_path.get(view_path(new))
        if src is None or dst is None or src is dst or src.get("strategy") or dst.get("strategy"):
            continue
        if not isinstance(src.get("sections", []), list) or not isinstance(dst.get("sections", []), list):
            continue
        eid, cards, emptied = e["entity_id"], [], []
        for s in src.get("sections") or []:
            if not isinstance(s, dict) or not isinstance(s.get("cards"), list):
                continue
            keep = [c for c in s["cards"] if not (isinstance(c, dict) and (heater_of(c) or c.get("entity")) == eid)]
            if len(keep) != len(s["cards"]):
                cards += [c for c in s["cards"] if isinstance(c, dict) and (heater_of(c) or c.get("entity")) == eid]
                s["cards"] = keep
                emptied.append(s)
        if not cards:
            continue
        src["sections"] = [s for s in src.get("sections") or [] if not (any(s is x for x in emptied) and _only_headings(s))]
        offered.add(okey(new, e))
        if dst.get("path") in auto or '"%s"' % eid in json.dumps(dst):   # laid out anew / already there: only taken off the old tab
            notes.append("%s moved %s -> %s" % (eid, names.get(old, old), names.get(new, new)))
            continue
        kind = kind_of(home, e, _Ctx(home, (home.room_entities().get(new) or []))) or SWITCHES
        place(home, dst, kind, cards)
        notes.append("%s moved %s -> %s" % (eid, names.get(old, old), names.get(new, new)))
    return notes


def _auto_paths(home: Home, cfg, mem) -> dict:
    """{path: fingerprint} of the tabs still exactly as JARVIS laid them out (the owner's edits end auto-layout per tab)."""
    prints = dict(mem.get("layout") or {})
    out = {}
    for v in (cfg or {}).get("views") or []:
        if isinstance(v, dict) and v.get("path") in prints and prints[v["path"]] == fingerprint(v):
            out[v["path"]] = prints[v["path"]]
    return out


def _matching_auto(home: Home, cfg) -> dict:
    """Tabs that already have exactly the auto-layout (adoption or an upgrade): they join auto-layout."""
    rooms = home.room_entities()
    want = {view_path(a["area_id"]): layout_view(home, a, rooms[a["area_id"]]) for a in home.areas if rooms.get(a["area_id"])}
    return {v["path"]: fingerprint(v) for v in (cfg or {}).get("views") or []
            if isinstance(v, dict) and v.get("path") in want and v == want[v["path"]]}


def seed(home: Home, cfg) -> dict:
    """First sight of a dashboard JARVIS did not fill (adoption): remember everything in the rooms now and on the dashboard,
    add nothing."""
    rooms = home.room_entities()
    by_eid = {e["entity_id"]: e for e in home.entities}
    on_board = ids_in(cfg, by_eid)
    keys = _all_keys(home, rooms)
    for eid in on_board:   # on the dashboard but (now) filtered or in no room: never offered later either
        a = home.area_of(by_eid[eid])
        if a:
            keys.add(okey(a, by_eid[eid]))
    paths = {v.get("path") for v in (cfg.get("views") or []) if isinstance(v, dict)}
    areas = {a["area_id"] for a in home.areas if rooms.get(a["area_id"]) or view_path(a["area_id"]) in paths}
    return {"offered": sorted(keys), "areas": sorted(areas), "adopted": True, "seen_area": areas_now(home),
            "layout": _matching_auto(home, cfg), "names": _names(home), "eids": eids_now(home)}


def _names(home: Home) -> dict:
    return {a["area_id"]: a["name"] for a in home.areas}


def relayout(home: Home, cfg) -> tuple:
    """Step 270, "Arrange all tabs again": every room tab laid out afresh where it is (its address kept, the tab order kept,
    a tab that is not a room's untouched), new rooms' tabs at the end; every room tab back in auto-layout.
    Returns (cfg, {path: fingerprint})."""
    cfg = copy.deepcopy(cfg or {})
    rooms = home.room_entities()
    views = cfg.setdefault("views", [])
    prints = {}
    for a in home.areas:
        if not rooms.get(a["area_id"]):
            continue
        new = layout_view(home, a, rooms[a["area_id"]])
        idx = next((i for i, v in enumerate(views) if isinstance(v, dict) and v.get("path") == new["path"]), None)
        if idx is None:
            views.append(new)
        else:
            views[idx] = new
        prints[new["path"]] = fingerprint(new)
    return cfg, prints


def sync(home: Home, cfg, mem, fresh=False, arrange=False):
    """One run on one dashboard. cfg: the dashboard's config (None or fresh: never saved); mem: this dashboard's memory ({}
    the first time); arrange: "Arrange all tabs again". Returns (new cfg or None when unchanged, new mem, notes)."""
    mem = copy.deepcopy(mem or {})
    rooms = home.room_entities()
    if fresh or cfg is None or (not mem and not (cfg or {}).get("views")) or arrange:
        if arrange and cfg is not None and not fresh:
            out, prints = relayout(home, cfg)
            note = "arranged %d tabs" % len(prints)
        else:
            out = build(home)
            if cfg and not fresh:
                out = dict(cfg, views=out["views"])
            prints = {v["path"]: fingerprint(v) for v in out["views"]}
            note = "built %d tabs" % len(out["views"])
        new_mem = dict(mem, offered=sorted(_all_keys(home, rooms)), areas=sorted(set(mem.get("areas") or []) | set(rooms)),
                       seen_area=areas_now(home), layout=prints, names=_names(home), eids=eids_now(home),
                       climate_done=sorted(climate_ids(home)), heater_done=sorted(heater_ids(home)))
        if not arrange or fresh or cfg is None:
            new_mem["built"] = True
        return (out if out != cfg else None), new_mem, [note]
    if not mem:
        return None, seed(home, cfg), ["adopted as it is: nothing added on this first run"]
    cfg = copy.deepcopy(cfg)
    offered, areas_done = set(mem.get("offered") or []), set(mem.get("areas") or [])
    by_eid = {e["entity_id"]: e for e in home.entities}
    views = cfg.setdefault("views", [])
    auto = _auto_paths(home, cfg, mem) if "layout" in mem else _matching_auto(home, cfg)   # step 270 (an upgrade: as found)
    known = mem.get("eids")   # step 450: the Rooms cards follow a rename in the entity registry and drop what is gone
    ren = renames_since(home, known)
    notes = []
    if rename_cards(cfg, ren):
        notes.append("%d renamed entities followed" % len(ren))
    had = {(vi, sec["cards"][i].get("heading")) for vi, sec, i, count in _groups(cfg) if count}
    if drop_cards(cfg, gone_entities(home, known)):
        notes.append("cards of removed, disabled or hidden entities dropped")
    if empty_groups(cfg, had):   # step 610: an empty group heading (all its cards hidden or gone) leaves too
        notes.append("empty groups removed")
    current = areas_now(home)   # step 185: a device that changed room takes its own cards along (first time: remembered)
    notes += move_cards(home, views, mem["seen_area"], current, offered, auto) if mem.get("seen_area") is not None else []
    old_names = mem.get("names") or {}
    if twin_cards(home, cfg):   # step 302: camera cards show their fast-stream twin under the camera's own name
        notes.append("camera cards use their fast stream")
    if no_tap_cards(cfg):   # step 450: a press on a live picture opens no pop-up video
        notes.append("camera cards open nothing on a press")
    cdone = set(mem.get("climate_done") or [])
    if climate_cards(home, cfg, cdone):   # step 611: a thermostat's card shows its controls and an icon (once per entity)
        notes.append("thermostat cards show their controls")
    if plain_heaters(home, cfg):
        notes.append("a heater without a status text shows its switch again")
    hdone = set(mem.get("heater_done") or [])
    if heater_cards(home, cfg, hdone):   # step 714: a heater's tile has the colour of its status (once per switch)
        notes.append("heater tiles show the status by colour")
    if heater_copies(home, cfg):   # step 722: after the colours, so an old plain copy and its coloured tiles leave together
        notes.append("second copies of heater tiles removed")
        empty_groups(cfg, had)
    for area in home.areas:
        aid = area["area_id"]
        ents = rooms.get(aid) or []
        path = view_path(aid)
        idx = next((i for i, v in enumerate(views) if isinstance(v, dict) and v.get("path") == path), None)
        view = views[idx] if idx is not None else None
        if view is None:
            if aid in areas_done or not ents:
                continue        # a tab deleted by hand stays deleted; an empty area gets no tab
            areas_done.add(aid)
            fresh_ents = [e for e in ents if okey(aid, e) not in offered and e["entity_id"] not in ids_in(cfg, by_eid)]
            offered |= {okey(aid, e) for e in ents}
            if not fresh_ents:
                continue
            new = layout_view(home, area, fresh_ents)
            views.append(new)
            auto[path] = fingerprint(new)
            notes.append("new tab %s" % area["name"])
            continue
        areas_done.add(aid)
        if path in auto:        # step 270: JARVIS's own layout, untouched since: laid out again from the room as it is now
            offered |= {okey(aid, e) for e in ents}
            if not ents:        # the room is empty now: the tab stays as it is (the owner may delete it)
                auto[path] = fingerprint(view)
                continue
            new = layout_view(home, area, ents)
            if new != view:
                views[idx] = new
                notes.append("%s: laid out again" % area["name"])
            auto[path] = fingerprint(new)
            continue
        if view.get("strategy") or not isinstance(view.get("sections", []), list):
            continue            # a tab turned into something else: the owner's
        if old_names.get(aid) and view.get("title") == old_names[aid] and area["name"] != old_names[aid]:
            view["title"] = area["name"]   # the area was renamed: the owner's tab follows (only a title that was the old name)
            notes.append("%s: tab renamed" % area["name"])
        present = ids_in(cfg, by_eid)   # anywhere on the dashboard: a card moved to another tab is not added again
        new = [e for e in ents if e["entity_id"] not in present and okey(aid, e) not in offered]
        offered |= {okey(aid, e) for e in ents if e["entity_id"] in present}
        if not new:
            continue
        offered |= {okey(aid, e) for e in new}
        show = shown_ids(home, ents)   # the compact rules: a TV's remote twin, a lifetime total ... are not added
        ctx = _Ctx(home, ents)
        cams = {c["entity_id"]: xs for c, xs in groups_of(home, ents)[0]}
        put = []
        for e in sorted(new, key=lambda e: _by_name(home, e)):
            if e["entity_id"] not in show:
                continue
            kind = kind_of(home, e, ctx)
            if kind == CAMERAS and e["entity_id"].startswith("camera."):
                cards = [picture(e["entity_id"], home)] + [card_for(home, x, CAMERAS) for x in cams.get(e["entity_id"], [])
                                                     if x["entity_id"] not in present]
                present |= {c["entity"] for c in cards}
            elif kind == CAMERAS:
                if e["entity_id"] in present:
                    continue
                cam = next((s for s in view.get("sections") or [] if _is_cam_section(s) and any(
                    isinstance(c, dict) and by_eid.get(c.get("entity"), {}).get("device_id") == e.get("device_id")
                    for c in s.get("cards") or [])), None)
                if cam is not None:
                    cam["cards"].append(card_for(home, e, CAMERAS))
                    put.append(CAMERAS)
                    continue
                cards = [card_for(home, e, CAMERAS)]
            else:
                cards = cards_for(home, e, kind)
            put.append(place(home, view, kind, cards))
            present.add(e["entity_id"])
        if put:
            notes.append("%s: %s" % (area["name"], ", ".join(sorted(set(put)))))
    # step 681: a tab JARVIS laid out for a room that was removed from Home Assistant leaves. Only a tab that is still exactly as JARVIS
    # laid it out (its remembered fingerprint, `auto`) goes; a tab the owner made, edited or took over stays, and so does every card in it.
    # An empty list of rooms (read too early) removes nothing.
    if home.areas:
        live_areas = {a["area_id"] for a in home.areas}
        for gone_area in sorted(areas_done - live_areas):
            gone_path = view_path(gone_area)
            if gone_path not in auto:
                continue
            views[:] = [v for v in views if not (isinstance(v, dict) and v.get("path") == gone_path)]
            auto.pop(gone_path, None)
            areas_done.discard(gone_area)
            notes.append("tab of a removed room dropped")
    # forget what no longer exists (a re-used id is new again); a disabled entity too, so it is offered again once enabled
    live = {e.get("id") or e["entity_id"] for e in home.entities if not e.get("disabled_by") and not e.get("hidden_by")}
    offered = {k for k in offered if k.split("|", 1)[1] in live}
    paths = {v.get("path") for v in views if isinstance(v, dict)}
    new_mem = dict(mem, offered=sorted(offered), areas=sorted(areas_done), seen_area=current, names=_names(home),
                   layout={p: f for p, f in auto.items() if p in paths}, eids=eids_now(home),
                   climate_done=sorted(cdone | climate_ids(home)), heater_done=sorted(heater_ids(home)))
    return (cfg if notes else None), new_mem, notes


# ---- Home Assistant side
def _state(hass) -> dict:
    return hass.data.setdefault(_STATE, {})


def _opt(hass, key, default=None):
    from .optional_pages import _opt as opt
    return opt(hass, key, default)


def enabled(hass) -> bool:
    return _opt(hass, KEY, False) is True


def url_path(hass) -> str:
    try:
        return clean_url(_opt(hass, URL_KEY, None))
    except ValueError:
        return DEFAULT_URL


def panel_config(hass) -> dict:
    st = _state(hass)
    return {URL_KEY: url_path(hass), CAMS_KEY: _opt(hass, CAMS_KEY, False) is True,
            "jh_rooms_status": dict(st.get("status") or {})}


def _lovelace_dashboards(hass) -> dict:
    from .optional_extras import _lovelace_dashboards as boards
    return boards(hass)


def _lock(hass):
    import asyncio
    st = _state(hass)
    if st.get("lock") is None:
        st["lock"] = asyncio.Lock()
    return st["lock"]


def _store(hass):
    st = _state(hass)
    if st.get("store") is None:
        from homeassistant.helpers.storage import Store
        st["store"] = Store(hass, 1, STORE_KEY, private=True)
    return st["store"]


def _label_ids(obj) -> set:
    return {str(x) for x in (getattr(obj, "labels", None) or ())}


def _entry_ids(d):
    """The config entries of a device: config_entry_id on current cores (config_entries is deprecated and slow, step 571)."""
    one = getattr(d, "config_entry_id", None)
    if one is not None or hasattr(d, "config_entry_id"):
        return [one] if one else []
    return list(getattr(d, "config_entries", None) or ())


def _build_registry_view(dev_list, ent_list, private_entries):
    """Step 572 (runs in a worker thread): the device and entity dictionaries of read_home, and the label-marked heaters."""
    devices = {}
    for d in dev_list:
        entry_type = getattr(d, "entry_type", None)
        devices[d.id] = {"name": d.name, "name_by_user": d.name_by_user, "area_id": d.area_id,
                         "entry_type": getattr(entry_type, "value", entry_type),
                         "private": bool(set(_entry_ids(d)) & private_entries),
                         "labels": _label_ids(d)}
    entities, heaters = [], set()
    for e in ent_list:
        labels = _label_ids(e)
        caps = getattr(e, "capabilities", None)
        entities.append({"id": getattr(e, "id", None), "entity_id": e.entity_id, "device_id": e.device_id, "area_id": e.area_id,
                         "platform": e.platform, "unique_id": getattr(e, "unique_id", None), "hidden_by": e.hidden_by, "disabled_by": e.disabled_by,
                         "entity_category": e.entity_category, "labels": labels, "device_class": getattr(e, "device_class", None),
                         "original_device_class": getattr(e, "original_device_class", None),
                         "capabilities": dict(caps) if isinstance(caps, dict) else {}})   # step 270: a light's dimmer
        dev_labels = (devices.get(e.device_id) or {}).get("labels") or set()
        if {"heater", "manual_heater"} & (labels | dev_labels):
            heaters.add(e.entity_id)
    return devices, entities, heaters


def _build_states(state_list) -> dict:
    """Step 572 (runs in a worker thread): every state as a plain dictionary."""
    return {s.entity_id: {"state": s.state, "attributes": dict(s.attributes), "last_changed": s.last_changed.isoformat()}
            for s in state_list}


async def read_home(hass) -> Home:
    """The live picture from Home Assistant's registries and states."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    private_entries = set()
    for dom in ("mobile_app",):   # the Home Assistant app: a phone or tablet is somebody's, never on a shared page
        try:
            private_entries |= {e.entry_id for e in hass.config_entries.async_entries(dom)}
        except Exception:  # noqa: BLE001
            pass
    # step 572: the registries are only listed here (cheap); the dictionaries are built in a worker thread, so a big home never
    # stalls the event loop (a 0.7 s stall was still logged after step 571)
    dev_list = __import__(__package__ + ".integration_sync", fromlist=["jh_devices"]).jh_devices(dr.async_get(hass))   # step 206: supported iteration
    ent_list = list(er.async_get(hass).entities.values())
    devices, entities, heaters = await hass.async_add_executor_job(_build_registry_view, dev_list, ent_list, private_entries)
    try:   # the heaters JARVIS itself counts (label, name, twin plugs)
        from .conversation import _jh_heater_ids
        heaters |= set(await hass.async_add_executor_job(_jh_heater_ids, hass))   # step 571: a long sweep, off the event loop
    except Exception:  # noqa: BLE001
        pass
    states = await hass.async_add_executor_job(_build_states, hass.states.async_all())   # step 572: off the event loop
    # health / wearable readings are private like a phone (agent._jh_health_ids); unreadable: every sensor (fails closed)
    try:
        from .agent import _jh_health_ids
        private = set(await hass.async_add_executor_job(_jh_health_ids, hass))   # step 571: a long sweep, off the event loop
    except Exception:  # noqa: BLE001
        private = {e for e in states if e.split(".", 1)[0] in ("sensor", "binary_sensor")}
    areas = [{"area_id": a.id, "name": a.name, "icon": getattr(a, "icon", None)} for a in ar.async_get(hass).async_list_areas()]
    admins = {u.id for u in await hass.auth.async_get_users() if u.is_admin and u.is_active and not u.system_generated}
    return Home(areas, devices, entities, states, heaters, private, admins, cams_all=_opt(hass, CAMS_KEY, False) is True)


async def async_sync(hass, arrange=False) -> dict:
    """One run (arrange: "Arrange all tabs again", step 270). Returns the status shown in Settings: {state, url, notes}."""
    url = url_path(hass)
    if not enabled(hass):
        return {"state": "off", "url": url}
    if getattr(hass, "is_running", True) is False:   # states still coming in at start-up
        return {"state": "waiting", "url": url}
    async with _lock(hass):
        status = await _sync(hass, url, arrange)
    _state(hass)["status"] = status
    return status


async def _load_cfg(store):
    """(config, fresh): the dashboard's stored config; (None, True) for a dashboard that was never saved (ConfigNotFound)."""
    try:
        return await store.async_load(False), False
    except Exception as exc:  # noqa: BLE001 - ConfigNotFound: a new dashboard that was never saved
        if type(exc).__name__ != "ConfigNotFound":
            raise
        return None, True


async def _sync(hass, url, arrange=False) -> dict:
    if not enabled(hass):   # read again inside the lock
        return {"state": "off", "url": url}
    store = _lovelace_dashboards(hass).get(url)
    if store is None:
        return {"state": "missing", "url": url}
    cfg, fresh = await _load_cfg(store)
    if cfg is not None and (not isinstance(cfg, dict) or "strategy" in cfg):
        return {"state": "not_cards", "url": url}
    mem_store = _store(hass)
    allmem = (await mem_store.async_load()) or {}
    try:
        home = await read_home(hass)
    except ValueError:
        return {"state": "no_admin", "url": url}
    for _try in (1, 2):   # step 681: the dashboard is read again right before saving; a change the owner made meanwhile is never overwritten
        mine = {} if fresh else dict(allmem.get(url) or {})
        new_cfg, new_mem, notes = sync(home, cfg, mine, fresh=fresh, arrange=arrange is True)
        if new_cfg is None:
            break
        latest, latest_fresh = await _load_cfg(store)
        if latest == cfg and latest_fresh == fresh:
            break
        cfg, fresh = latest, latest_fresh
        if cfg is not None and (not isinstance(cfg, dict) or "strategy" in cfg):
            return {"state": "not_cards", "url": url}
    else:   # it changed again and again: nothing is written this time; the next run (5 minutes, or a change) looks again
        return {"state": "on", "url": url, "notes": ["the dashboard was changed while JARVIS worked: looked at again at the next run"],
                "auto": len(mine.get("layout") or {}), "tabs": len([v for v in ((cfg or {}).get("views") or []) if isinstance(v, dict)])}
    if new_cfg is not None:
        await store.async_save(new_cfg)
    if new_mem != (allmem.get(url) or {}):
        allmem[url] = new_mem
        await mem_store.async_save(allmem)
    if notes:
        _LOGGER.info("JARVIS Rooms dashboard: %s", "; ".join(notes))
    auto = len(new_mem.get("layout") or {})
    return {"state": "adopted" if new_mem.get("adopted") else "built" if new_mem.get("built") else "on", "url": url,
            "notes": notes[-5:], "auto": auto, "tabs": len([v for v in ((new_cfg or cfg or {}).get("views") or []) if isinstance(v, dict)])}


async def ws_rooms_sync(hass, connection, msg):
    """Administrators only: run now (after the panel switched it on or made the dashboard); relayout: "Arrange all tabs
    again" (step 270, the panel asks first: it replaces the owner's arrangement of every room tab)."""
    try:
        connection.send_result(msg["id"], await async_sync(hass, arrange=msg.get("relayout") is True))
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "rooms_failed", type(exc).__name__)


def _register(hass) -> None:
    if hass.data.get(_STATE + "_registered"):
        return
    hass.data[_STATE + "_registered"] = True
    import voluptuous as vol
    from homeassistant.components import websocket_api
    cmd = websocket_api.require_admin(websocket_api.websocket_command({vol.Required("type"): "jarvis/rooms_sync", vol.Optional("relayout"): bool})(
        websocket_api.async_response(ws_rooms_sync)))
    websocket_api.async_register_command(hass, cmd)


async def async_setup(hass, entry) -> None:
    """The command, the 5-minute run and the registry listeners (each run does nothing while the switch is off)."""
    _register(hass)
    from homeassistant.core import callback
    from homeassistant.helpers.event import async_call_later, async_track_time_interval
    st = _state(hass)

    async def run(_now=None):
        st["wait"] = None
        try:
            from .optional_pages import _entry
            if _entry(hass) is None or not enabled(hass):   # no write while JARVIS is unloaded, disabled or removed
                return
            await async_sync(hass)
        except Exception as exc:  # noqa: BLE001 - never break JARVIS
            _LOGGER.warning("JARVIS Rooms dashboard not updated: %s", type(exc).__name__)

    @callback
    def changed(_event=None):
        if not enabled(hass):
            return
        if st.get("wait"):
            st["wait"]()
        st["wait"] = async_call_later(hass, SETTLE, run)

    entry.async_on_unload(async_track_time_interval(hass, run, EVERY))

    def cancel_wait():
        wait = st.pop("wait", None)
        if wait:
            wait()
    entry.async_on_unload(cancel_wait)
    for event in ("entity_registry_updated", "device_registry_updated", "area_registry_updated"):
        entry.async_on_unload(hass.bus.async_listen(event, changed))
    if enabled(hass):   # a first run once Home Assistant has started
        if getattr(hass, "is_running", True):
            hass.async_create_background_task(run(), "jarvis rooms dashboard")
        else:
            from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
            fired = []

            async def run_started(_e=None):
                fired.append(1)
                await run()
            unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, run_started)
            entry.async_on_unload(lambda: None if fired else _safe(unsub))   # step 697: a one-time listener that ran is gone already


def _safe(unsub) -> None:
    try:
        unsub()
    except Exception:  # noqa: BLE001 - already fired
        pass
